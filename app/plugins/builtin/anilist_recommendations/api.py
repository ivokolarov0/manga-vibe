"""The plugin's API, at /api/plugins/anilist-recommendations/api/...: a series' recommendations, ready
to show (/series/<id>), and the covers saved on the server (/covers/<row key>?series=<id>)."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import selectinload

from app.plugins import Context
from app.plugins.sdk import Route, Series, display_title, get_setting, poster_version, title_lang, visible_series
from app.plugins.web import plugin_ctx

from . import core

router = APIRouter(route_class=Route)
COVER_CACHE = "public, max-age=2592000"  # a month: a cover's file never changes under its name
# how a row is found in the library, in this order: the key in a row's ids, and the site (series.ids)
ID_FIELDS = {"anilist_id": "anilist", "mal_id": "mal", "mangaupdates_id": "mangaupdates", "mangabaka_id": "mangabaka"}


def _series(ctx: Context, request: Request, series_id: int) -> Series:
    """The series, if the person asking may see it (e.g. not in a locked library)."""
    s = (
        ctx.db.query(Series)
        .filter(Series.id == series_id, Series.missing_since.is_(None), *visible_series(ctx.db, request))
        .one_or_none()
    )
    if s is None:
        raise HTTPException(404, "Series not found")
    return s


def _number(ctx: Context, key: str, fallback: int) -> int:
    try:
        return int(ctx.setting(key))
    except (TypeError, ValueError):
        return fallback


def _use_mb(ctx: Context) -> bool:
    return ctx.setting("mangabaka") != "off"


def _is_self(s: Series, mb_id: object, row: dict) -> bool:
    ids, al, mal = row["ids"], core.site_id(s, "anilist"), core.site_id(s, "mal")
    return bool(
        (al and ids.get("anilist_id") == al)
        or (mb_id and ids.get("mangabaka_id") == mb_id)
        or (mal and ids.get("mal_id") == mal)
    )


type Have = dict[tuple[str, str | None], Series]  # (id field, value): the series here


def _in_library(ctx: Context, request: Request, rows: list[dict]) -> Have:
    """{(id field, value): Series} for the rows' series that are in the library (and may be seen)."""
    have: Have = {}
    for field, site in ID_FIELDS.items():
        values = {str(r["ids"][field]) for r in rows if r["ids"].get(field)}
        if not values:
            continue
        found = (
            ctx.db.query(Series)
            .options(selectinload(Series.external_ids))  # one query for their ids
            .filter(
                Series.has_external_id(site, values), Series.missing_since.is_(None), *visible_series(ctx.db, request)
            )
            .order_by(Series.id)
        )
        for x in found:
            have.setdefault((field, x.external_id(site)), x)  # two folders of one series: the first
    return have


def _local(have: Have, row: dict) -> Series | None:
    return next(
        (have[(f, str(row["ids"][f]))] for f in ID_FIELDS if row["ids"].get(f) and (f, str(row["ids"][f])) in have),
        None,
    )


@router.get("/series/{series_id}")
def for_series(series_id: int, request: Request, ctx: Context = Depends(plugin_ctx)) -> dict:
    """The series' recommendations: {items: [...], readers: [...]}, each row {id, title, format, country,
    year, status, volumes, chapters, cover, href, local, site, sites}: status is the publication status
    (FINISHED, RELEASING, ...), volumes and chapters what's out (None when unknown); site is the one the
    link opens, sites all that named it. items is "If you liked this" (AniList's recommendations and
    MangaBaka's similar series, combined), readers is MangaBaka's "Readers also like". Series in the
    library link to their page here (local, with their own poster), the others to the site that named
    them. Not found on either site: nothing."""
    s = _series(ctx, request, series_id)
    days, count = _number(ctx, "days", 7), _number(ctx, "count", 10)
    adult = get_setting(ctx.db, "include_adult", False)
    mb = core.mangabaka(ctx, s, days) if _use_mb(ctx) else {"id": None}
    liked, readers = core.rows(core.recommendations(ctx, s, days), mb)

    def allowed(rows: list[dict]) -> list[dict]:
        return [r for r in rows if (adult or not r["adult"]) and not _is_self(s, mb.get("id"), r)]

    items, readers = allowed(liked), allowed(readers)
    have = _in_library(ctx, request, items + readers)

    def keep(rows: list[dict]) -> list[dict]:
        """Up to `count`; a library series once (and never this one), even when the sites name it by
        different ids."""
        out: list[dict] = []
        seen = {s.id}
        for r in rows:
            local = _local(have, r)
            if local is not None:
                if local.id in seen:
                    continue
                seen.add(local.id)
            out.append(r)
        return out[:count]

    items, readers = keep(items), keep(readers)
    lang, hotlink = title_lang(ctx.db), ctx.setting("covers") == "hotlink"

    def show(r: dict) -> dict:
        row = {
            "id": r["key"],
            "format": r["format"],
            "country": r.get("country"),
            "year": r["year"],
            "site": r["sites"][0],
            "sites": r["sites"],
            "status": r.get("status"),
            "volumes": r.get("volumes"),
            "chapters": r.get("chapters"),
        }
        local = _local(have, r)
        if local:
            # what its own series page says, where it knows
            if local.publication_status and local.publication_status != "UNKNOWN":
                row["status"] = local.publication_status
            row["volumes"] = local.volumes_total or row["volumes"]
            row["chapters"] = local.chapters_total or row["chapters"]
            row.update(
                title=display_title(local, lang),
                href=f"#/series/{local.id}",
                local=True,
                cover=f"/api/series/{local.id}/poster?size=sm&v={poster_version(local)}",
            )
        else:
            cover = r["cover"] if hotlink else f"/api/plugins/{ctx.plugin.id}/api/covers/{r['key']}?series={s.id}"
            row.update(
                title=core.title(r, lang),
                href=r["url"],
                local=False,
                cover=cover if r["cover"] else None,
                # for Want to read (#396): its ids and titles, and the cover's address on the site
                ids=r["ids"],
                titles=r["title"],
                site_cover=r["cover"],
            )
        return row

    return {"items": [show(r) for r in items], "readers": [show(r) for r in readers]}


@router.get("/covers/{key}")
def cover(key: str, series: int, request: Request, ctx: Context = Depends(plugin_ctx)) -> FileResponse:
    """A recommended series' cover, from AniList or MangaBaka the first time, then from the server's own copy."""
    if not core.ROW_KEY.fullmatch(key):
        raise HTTPException(404, "No cover")
    path = core.saved_cover(ctx, key)
    if path is None:
        s = _series(ctx, request, series)  # only covers of what that series recommends
        row = next((r for r in core.saved_rows(ctx, s, _use_mb(ctx)) if r["key"] == key and r.get("cover")), None)
        path = core.save_cover(ctx, key, row["cover"]) if row else None
    if path is None:
        raise HTTPException(404, "No cover")
    return FileResponse(path, media_type=core.MEDIA_TYPES[path.suffix], headers={"Cache-Control": COVER_CACHE})
