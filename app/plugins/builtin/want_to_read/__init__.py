"""Want to read (built-in plugin, issue #396): a list of series you don't have yet.

Add one from a recommendation (the recommendations plugin's cards have a Want to read button while this
plugin is on), or from its page (#/p/want, issue #434; Settings → My reading lists it), which searches AniList
and MangaBaka by name or link. Each
entry keeps what the page shows (title, cover address, author, status, volumes and chapters, its address
and its ids), so the list works without asking the sites again.

When the series turns up in the library (a series here matched to the same AniList, MangaBaka or MAL id)
it leaves the list by itself and becomes Plan to read for you, unless you already have a status or started
it; the page says so once. Checked whenever your list loads. Per person (with accounts); in backups with the
database (the plugin's table, `want_to_read`).

Its API, at /api/plugins/want-to-read/api/:
- GET items?sort=added|title: your list, and `arrived`: the ones that just turned up in the library
- POST items {title, cover, status, volumes, chapters, url, site, ids, authors}: add one (once: an entry
  with one of the same ids is the same series)
- DELETE items/<id>
- GET search?q=<words or an AniList / MangaBaka address>: series found, each with `have` (in your library:
  its id) and `wanted`
- GET export.csv: the list as a CSV file
"""

import csv
import hashlib
import io
import logging
import re
from collections.abc import Iterable
from datetime import datetime, UTC
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import JSON, Column, DateTime, Index, Integer, MetaData, Row, String, Table, delete, select
from sqlalchemy.orm import Session

from app import users
from app.plugins import Context, Page, Plugin, Screenshot, manager
from app.plugins.sdk import (
    N_,
    Route,
    Series,
    SeriesExternalId,
    SeriesRead,
    content_rating,
    creators,
    get_setting,
    has_table,
    http,
    t,
    title_lang,
    visible_series,
)
from app.plugins.web import plugin_ctx

log = logging.getLogger("mangavibe.plugins")

HERE = Path(__file__).parent
ID = "want-to-read"
ID_LIMITS = "content-limits"  # the Content rating limits plugin (#404): its accounts' limits apply to search
SITES = ("anilist", "mangabaka", "mal")  # the ids an entry is matched to the library by
PROVIDERS = ("anilist", "mangabaka")  # searched, in this order

metadata = MetaData()
table = Table(
    "want_to_read",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", Integer, nullable=False),
    Column("title", JSON, nullable=False),  # {english, romaji, native}
    Column("cover", String),  # the cover's address on the site
    Column("authors", String),
    Column("status", String),  # publication status: FINISHED, RELEASING...
    Column("volumes", Integer),
    Column("chapters", Integer),
    Column("url", String),
    Column("site", String),  # AniList, MangaBaka
    Column("ids", JSON, nullable=False),  # {"anilist": "30013", "mangabaka": "123", "mal": "2"}
    Column("added_at", DateTime, nullable=False),
    Index("ix_want_to_read_user", "user_id", "added_at"),
)
T = table.c
router = APIRouter(route_class=Route)


def _read(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


def ensure_table(db: Session) -> None:
    metadata.create_all(db.get_bind(), checkfirst=True)


def forget_user(db: Session, user_id: int) -> None:
    """A removed account's list goes (on_user_removed); nothing to do before the plugin first ran."""
    if has_table(db, table.name):
        db.execute(delete(table).where(table.c.user_id == user_id))


def clean_ids(ids: dict | None) -> dict[str, str]:
    """{site: id as text} for the sites the list matches by, from {"anilist": 1}, {"anilist_id": 1}..."""
    out: dict[str, str] = {}
    for k, v in (ids or {}).items():
        site = str(k).removesuffix("_id")
        if site in SITES and v not in (None, "") and str(v).strip().isdigit():
            out[site] = str(v).strip()
    return out


def title_of(title: dict, lang: str) -> str:
    title = title or {}
    order = {
        "english": ("english", "romaji", "native"),
        "romaji": ("romaji", "english", "native"),
        "native": ("native", "romaji", "english"),
    }.get(lang, ("english", "romaji", "native"))
    return next((title[k] for k in order if title.get(k)), "?")


def _in_library(db: Session, request: Request, ids_list: Iterable[dict[str, str]]) -> dict[tuple[str, str], int]:
    """{(site, id): series id} of the series in the library (that this request may see) with these ids."""
    wanted = {(s, v) for ids in ids_list for s, v in ids.items()}
    if not wanted:
        return {}
    rows = (
        db.query(SeriesExternalId.site, SeriesExternalId.value, Series.id)
        .join(Series, Series.id == SeriesExternalId.series_id)
        .filter(
            SeriesExternalId.site.in_(list({s for s, _ in wanted})),
            SeriesExternalId.value.in_(list({v for _, v in wanted})),
            Series.missing_since.is_(None),
            *visible_series(db, request),
        )
    )
    return {(site, value): sid for site, value, sid in rows if (site, value) in wanted}


def _found(have: dict[tuple[str, str], int], ids: dict[str, str]) -> int | None:
    return next((have[(s, v)] for s, v in ids.items() if (s, v) in have), None)


def _row(r: Row, lang: str) -> dict:
    return {
        "id": r.id,
        "title": title_of(r.title, lang),
        "titles": r.title,
        "cover": r.cover,
        "shown_cover": cover_url(r.cover),
        "authors": r.authors,
        "status": r.status,
        "volumes": r.volumes,
        "chapters": r.chapters,
        "url": r.url,
        "site": r.site,
        "ids": r.ids,
        "added_at": r.added_at.replace(tzinfo=UTC).isoformat(),
    }


def arrivals(ctx: Context, request: Request) -> list[dict]:
    """The person's entries that turned up in the library: taken off the list, and Plan to read for them
    unless they already have a status or started it. Not committed."""
    db, uid = ctx.db, users.current_id()
    rows = db.execute(select(table).where(T.user_id == uid)).all()
    have = _in_library(db, request, [r.ids for r in rows])
    out: list[dict] = []
    lang = title_lang(db)
    for r in rows:
        sid = _found(have, r.ids)
        if sid is None:
            continue
        # taken off first: of two loads at once, only the one that really took it off says so
        if db.execute(delete(table).where(T.id == r.id).returning(T.id)).first() is None:
            continue
        s = db.get_one(Series, sid)
        read = db.query(SeriesRead).filter_by(user_id=uid, series_id=sid).one_or_none()
        if s.reading_status is None and not (read and (read.done or read.started)):
            s.reading_status = "plan_to_read"  # the current person's (SeriesState)
        out.append({"title": title_of(r.title, lang), "series": sid})
    return out


@router.get("/items")
def items(
    request: Request, sort: str = Query("added", pattern="^(added|title)$"), ctx: Context = Depends(plugin_ctx)
) -> dict:
    arrived = arrivals(ctx, request)
    ctx.db.commit()
    lang = title_lang(ctx.db)
    rows = [_row(r, lang) for r in ctx.db.execute(select(table).where(T.user_id == users.current_id()))]
    rows.sort(
        key=(lambda x: x["title"].lower()) if sort == "title" else (lambda x: x["added_at"]), reverse=sort == "added"
    )
    return {"items": rows, "arrived": arrived}


class Entry(BaseModel):
    title: dict
    cover: str | None = Field(None, max_length=2000)
    authors: str | None = Field(None, max_length=500)
    status: str | None = Field(None, max_length=40)
    volumes: int | None = None
    chapters: int | None = None
    url: str | None = Field(None, max_length=2000)
    site: str | None = Field(None, max_length=40)
    ids: dict


@router.post("/items")
def add(body: Entry, request: Request, ctx: Context = Depends(plugin_ctx)) -> dict:
    ids = clean_ids(body.ids)
    if not ids:
        raise HTTPException(400, "A series to want needs its AniList or MangaBaka id")
    title = {k: str(v)[:300] for k, v in (body.title or {}).items() if k in ("english", "romaji", "native") and v}
    if not title:
        raise HTTPException(400, "A series to want needs a title")
    for u in (body.cover, body.url):
        if u and not re.match(r"^https?://", u):
            raise HTTPException(400, "Only web addresses")
    uid = users.current_id()
    for r in ctx.db.execute(select(table).where(T.user_id == uid)):
        if set(r.ids.items()) & set(ids.items()):
            return _row(r, title_lang(ctx.db))  # already on the list
    if _found(_in_library(ctx.db, request, [ids]), ids) is not None:
        raise HTTPException(409, "It's in your library already")
    new = ctx.db.execute(
        table.insert()
        .values(
            user_id=uid,
            title=title,
            cover=body.cover,
            authors=body.authors,
            status=body.status,
            volumes=body.volumes,
            chapters=body.chapters,
            url=body.url,
            site=body.site,
            ids=ids,
            added_at=datetime.now(UTC).replace(tzinfo=None),
        )
        .returning(T.id)
    ).scalar_one()
    ctx.db.commit()
    return _row(ctx.db.execute(select(table).where(T.id == new)).one(), title_lang(ctx.db))


@router.delete("/items/{item_id}")
def remove(item_id: int, ctx: Context = Depends(plugin_ctx)) -> dict:
    n = len(ctx.db.execute(delete(table).where(T.id == item_id, T.user_id == users.current_id()).returning(T.id)).all())
    ctx.db.commit()
    if not n:
        raise HTTPException(404, "Not on your list")
    return {"ok": True}


def _from_data(
    d: dict | None, pid: str, site: str, provider_id: str, url: str | None, cover: str | None = None
) -> dict:
    """A search result from a provider's normalized series data (what fetch() gives, a candidate's data).
    The data's own ids win over the one asked for (MangaBaka gives the entry a merged one went into)."""
    d = d or {}
    tag_names = list(d.get("genres") or []) + [x.get("name") for x in d.get("tags") or [] if isinstance(x, dict)]
    rating = content_rating.rate(True, (d.get("extra") or {}).get("content_rating"), tag_names)
    # the writers and artists, not the translators and letterers a site also lists
    authors = ", ".join(c["name"] for c in creators(d.get("authors") or []))
    return {
        "title": {"english": d.get("title_english"), "romaji": d.get("title_romaji"), "native": d.get("title_native")},
        "cover": cover or d.get("cover_url"),
        "authors": authors or None,
        "status": d.get("publication_status"),
        "year": d.get("start_year"),
        "volumes": d.get("volumes_total"),
        "chapters": d.get("chapters_total"),
        "url": url,
        "site": site,
        "rating": rating,
        "ids": clean_ids({pid: provider_id, **(d.get("ids") or {})}),
    }


def _limit(db: Session) -> list[str] | None:
    """The content ratings the current account may see (#404: the Content rating limits plugin), or None:
    any."""
    if users.current().can_manage or ID_LIMITS not in {p.id for p in manager.enabled()}:
        return None
    rule = (get_setting(db, "content_limits", {}) or {}).get(str(users.current_id()))
    if not rule or rule.get("max") not in content_rating.RATINGS:
        return None
    return content_rating.allowed(rule["max"])


def cover_url(url: str | None) -> str | None:
    """The address the page shows a cover from: this server's copy (cover below), not the site's."""
    return f"/api/plugins/{ID}/api/cover?u={quote(url, safe='')}" if url else None


@router.get("/search")
def search(
    request: Request, q: str = Query(..., min_length=1, max_length=300), ctx: Context = Depends(plugin_ctx)
) -> dict:
    """Series on AniList and MangaBaka for words, or the one an address of theirs names."""
    found: list[dict] = []
    errors: list[str] = []
    q = q.strip()
    on = {p.id: p for p in manager.enabled()}  # not one switched off or blocked
    for pid in PROVIDERS:
        p = on.get(pid)
        if p is None:
            continue
        pctx, site = Context(p, ctx.db), p.name or pid
        try:
            if q.startswith(("http://", "https://")):  # an address: only the site it's of
                pid_of = p.id_from_url(q)
                if pid_of:
                    found.append(_from_data(p.fetch(pctx, pid_of), pid, site, pid_of, q))
                continue
            found += [_from_data(c.data, pid, site, c.provider_id, c.url, c.cover_url) for c in p.search(pctx, q)[:10]]
        except http.ProviderError as e:
            errors.append(e.message)
        except (KeyError, TypeError, ValueError, AttributeError):
            log.exception("Searching %s failed", site)
            errors.append(t("{site}: an answer of an unexpected shape", site=site))
    # the same series from both sites: once, with the ids both know (so it's found in the library by either)
    merged: list[dict] = []
    for f in found:
        if not f["ids"]:
            continue
        twin = next((m for m in merged if set(m["ids"].items()) & set(f["ids"].items())), None)
        if twin is None:
            merged.append(f)
        else:
            twin["ids"] = {**f["ids"], **twin["ids"]}
            twin["rating"] = content_rating.strictest(twin["rating"], f["rating"])
    allowed = _limit(ctx.db)
    have = _in_library(ctx.db, request, [f["ids"] for f in merged])
    wanted = [r.ids for r in ctx.db.execute(select(table.c.ids).where(T.user_id == users.current_id()))]
    lang = title_lang(ctx.db)
    out: list[dict] = []
    for f in merged:
        if allowed is not None and f["rating"] not in allowed:
            continue  # above this account's content limit (#404)
        f["have"] = _found(have, f["ids"])
        f["shown_cover"] = cover_url(f["cover"])
        f["wanted"] = any(set(w.items()) & set(f["ids"].items()) for w in wanted)
        f["shown"] = title_of(f["title"], lang)
        out.append(f)
    return {"results": out, "errors": errors}


COVER_HOSTS = ("anilist.co", "mangabaka.dev", "mangabaka.org")  # only these sites' pictures
IMAGE_TYPES = {
    b"\xff\xd8\xff": ("image/jpeg", ".jpg"),
    b"\x89PNG": ("image/png", ".png"),
    b"GIF8": ("image/gif", ".gif"),
    b"RIFF": ("image/webp", ".webp"),
}


@router.get("/cover")
def cover(u: str = Query(..., max_length=2000), ctx: Context = Depends(plugin_ctx)) -> FileResponse:
    """A cover from AniList's or MangaBaka's image server, through this server: downloaded once, then
    kept, so the browser only ever talks to MangaVibe (as the recommendations' covers)."""
    host = urlparse(u).hostname or ""
    if not u.startswith("https://") or not any(host == h or host.endswith("." + h) for h in COVER_HOSTS):
        raise HTTPException(404, "No cover")
    folder = ctx.cache_dir / "covers"
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha1(u.encode()).hexdigest()
    path = next((p for p in folder.glob(name + ".*")), None)
    if path is None:
        try:
            data = ctx.http.get_bytes(u, retries=1)
        except ctx.http.ProviderError:
            raise HTTPException(404, "No cover") from None
        kind = next((v for start, v in IMAGE_TYPES.items() if data.startswith(start)), None)
        if kind is None:
            raise HTTPException(404, "No cover")
        path = folder / (name + kind[1])
        part = path.with_name(path.name + ".part")
        part.write_bytes(data)
        part.replace(path)
    media = next(v[0] for v in IMAGE_TYPES.values() if v[1] == path.suffix)
    return FileResponse(path, media_type=media, headers={"Cache-Control": "public, max-age=604800"})


def _cell(v: object) -> str:
    """A CSV cell that a spreadsheet can't take for a formula (text from other sites)."""
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


@router.get("/export.csv")
def export(ctx: Context = Depends(plugin_ctx)) -> StreamingResponse:
    lang = title_lang(ctx.db)
    rows = [
        _row(r, lang) for r in ctx.db.execute(select(table).where(T.user_id == users.current_id()).order_by(T.added_at))
    ]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([t("Title"), t("Author"), t("Status"), t("Volumes"), t("Chapters"), t("Address"), t("Added")])
    for r in rows:
        w.writerow(
            [
                _cell(x)
                for x in (
                    r["title"],
                    r["authors"],
                    r["status"],
                    r["volumes"],
                    r["chapters"],
                    r["url"],
                    r["added_at"][:10],
                )
            ]
        )
    data = "﻿" + buf.getvalue()  # a BOM, so spreadsheet programs read the accents right
    return StreamingResponse(
        iter([data]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="want-to-read.csv"', "Cache-Control": "no-store"},
    )


class WantToRead(Plugin):
    id = ID
    category = "library"
    name = "Want to read"
    version = "1.0"
    description = (
        "A list of series you don't have yet: from recommendations, or found on AniList and MangaBaka. "
        "One that turns up in your library leaves the list and becomes Plan to read. Built in."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/list.webp",
            N_("Want to read: series you don't have yet, from recommendations or found on AniList and MangaBaka"),
            [{"x": 20.47, "y": 8.12, "w": 77.5, "h": 61.75}],
        ),
    ]
    permissions = [
        "Keeps your list in MangaVibe's database",
        "Searches AniList and MangaBaka when you look for a series to add",
    ]
    pages = [Page("want", N_("Want to read"), icon="bookmark", category="reading")]
    router = router
    js = _read("want.js")
    css = _read("want.css")
    html = {"page:want": _read("page.html")}

    def on_start(self, ctx: Context, /) -> None:
        ensure_table(ctx.db)

    def on_user_removed(self, ctx: Context, user_id: int, /) -> None:
        forget_user(ctx.db, user_id)
