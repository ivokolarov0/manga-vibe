"""New books (built-in plugin, issue #395): what turned up in the library, as a feed, and as a message.

It hears each scan's news (on_books_added, Plugin API 61: new books of series that were here before, new
series in libraries that were here before; never a new library's first scan) and keeps it in a table of its
own, `new_book`, for KEEP_DAYS days.

- The feed, a page of its own (#/p/new-books, everyone's; listed in Settings → My reading too, issue #434): by
  day ("Today: One Piece, Ch 1101 – Ch 1105"), for the series you follow (reading, planned, on hold or a
  favorite) or every series you can see.
  What came since you last looked is counted on the Sidebar's entry, and Home has a "New for you" row.
- Notifications (the plugin's settings, admins): one message per scan to ntfy, a Discord webhook and an
  Apprise API server (all of them that are filled in), about every series or only the ones someone reads. The
  addresses are secrets: never shown again, and the activity log only says they changed.

Its API, at /api/plugins/new-books/api/:
- GET feed?scope=mine|all&tz=: {days: [{date, groups: [{series, title, poster, books, new_series}]}], unseen}
- GET unseen: how many new books in your series since you last looked
- POST seen: you looked now
- GET behind: the series you follow with more chapters out than the library has, by the Official chapters
  plugin's counts (its own repo; nothing without it): {series: [{series, title, out, have, behind, ...}]}
"""

from collections import OrderedDict
from collections.abc import Iterable
from datetime import datetime, timedelta, tzinfo, UTC
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy import Boolean, Column, DateTime, Index, Integer, MetaData, Row, Table, delete, select
from sqlalchemy.orm import Session

from app import users
from app.plugins import Action, ActionResult, Context, HomeSection, Page, Plugin, Screenshot, SettingDef
from app.plugins.sdk import (
    N_,
    Book,
    PluginSeriesData,
    Route,
    Series,
    SeriesRead,
    book_label,
    display_title,
    has_table,
    http,
    numberings,
    poster_version,
    t,
    title_lang,
    visible_series,
)
from app.plugins.web import plugin_ctx

HERE = Path(__file__).parent
ID = "new-books"
KEEP_DAYS = 90
FOLLOWED = ("reading", "plan_to_read", "on_hold")  # with favorites: the series someone follows

metadata = MetaData()
table = Table(
    "new_book",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("book_id", Integer, nullable=False),
    Column("series_id", Integer, nullable=False),
    Column("new_series", Boolean, nullable=False, default=False),
    Column("added_at", DateTime, nullable=False),  # UTC
    Index("ix_new_book_added", "added_at"),
)
seen = Table(
    "new_book_seen",
    metadata,
    Column("user_id", Integer, primary_key=True),
    Column("seen_at", DateTime, nullable=False),
)
T = table.c
router = APIRouter(route_class=Route)


def _read(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


def ensure_tables(db: Session) -> None:
    metadata.create_all(db.get_bind(), checkfirst=True)


def _utc(iso: str) -> datetime:
    at = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (at.astimezone(UTC) if at.tzinfo else at).replace(tzinfo=None)


def record(db: Session, event: dict) -> list[dict]:
    """Keep a scan's news (not committed); the rows it added."""
    at = _utc(event["at"])
    rows = [
        {"book_id": b["book"], "series_id": b["series"], "new_series": bool(b.get("new_series")), "added_at": at}
        for b in event.get("books") or []
    ]
    if rows:
        db.execute(table.insert(), rows)
    db.execute(delete(table).where(T.added_at < at - timedelta(days=KEEP_DAYS)))
    return rows


def follows(s: Series, started: set) -> bool:
    """Does the current person follow this series (reading, planned, on hold, a favorite, or started it:
    `started`, the ids of the series they've read in)?"""
    if s.favorite or s.reading_status in FOLLOWED:
        return True
    if s.reading_status in ("completed", "dropped"):
        return False
    return s.id in started


def _entries(
    db: Session, request: Request, scope: str, since: datetime | None = None
) -> list[tuple[Row, Series, Book]]:
    """[(row, Series, Book)] of the kept news this request may see, newest first: of the series the person
    follows (scope "mine") or all."""
    q = select(table).order_by(T.added_at.desc(), T.id)
    if since is not None:
        q = q.where(T.added_at > since)
    rows = db.execute(q).all()
    if not rows:
        return []
    series = {
        s.id: s
        for s in db.query(Series).filter(
            Series.id.in_({r.series_id for r in rows}), Series.missing_since.is_(None), *visible_series(db, request)
        )
    }
    books = {
        b.id: b
        for b in db.query(Book).filter(
            Book.id.in_({r.book_id for r in rows}), Book.missing_since.is_(None), Book.hidden.is_(False)
        )
    }
    if scope == "mine":
        started = {
            sid
            for (sid,) in db.query(SeriesRead.series_id).filter(
                SeriesRead.user_id == users.current_id(),
                SeriesRead.series_id.in_(list(series)),
                (SeriesRead.started + SeriesRead.done) > 0,
            )
        }  # one query for them all
        series = {k: s for k, s in series.items() if follows(s, started)}
    # the book still in that series (a purged book's id can come back on another one)
    return [
        (r, series[r.series_id], books[r.book_id])
        for r in rows
        if r.series_id in series and r.book_id in books and books[r.book_id].series_id == r.series_id
    ]


def books_text(books: Iterable[Book]) -> str:
    """The books of one series, in reading order: "Vol 3", or "Ch 1101 – Ch 1105 (5)"."""
    books = sorted(books, key=lambda b: b.sort_index or 0)
    if len(books) == 1:
        return book_label(books[0])
    return f"{book_label(books[0])} – {book_label(books[-1])} ({len(books)})"


def _zone(tz: str | None) -> tzinfo:
    try:
        return ZoneInfo(tz) if tz else UTC
    except Exception:  # noqa: BLE001 - an unknown name: UTC
        return UTC


def _seen_at(db: Session) -> datetime | None:
    row = db.execute(select(seen.c.seen_at).where(seen.c.user_id == users.current_id())).first()
    return row[0] if row else None


@router.get("/feed")
def feed(
    request: Request,
    scope: str = Query("mine", pattern="^(mine|all)$"),
    tz: str | None = Query(None, max_length=60),
    ctx: Context = Depends(plugin_ctx),
) -> dict:
    """The news by day (in the person's time zone), each day's series with their new books."""
    zone, lang = _zone(tz), title_lang(ctx.db)
    at = datetime.now(UTC).replace(tzinfo=None)  # what POST seen marks as seen: up to here
    days: OrderedDict[str, OrderedDict[int, dict]] = OrderedDict()
    for r, s, b in _entries(ctx.db, request, scope):
        day = r.added_at.replace(tzinfo=UTC).astimezone(zone).date().isoformat()
        group = days.setdefault(day, OrderedDict()).setdefault(
            s.id,
            {
                "series": s.id,
                "title": display_title(s, lang),
                "poster": f"/api/series/{s.id}/poster?size=sm&v={poster_version(s)}",
                "books": [],
                "new_series": False,
            },
        )
        group["books"].append(b)
        group["new_series"] = group["new_series"] or r.new_series
    out = [
        {
            "date": d,
            "groups": [
                {
                    **g,
                    "count": len(g["books"]),
                    "books": books_text(g["books"]),
                    "first": sorted(g["books"], key=lambda b: b.sort_index or 0)[0].id,
                }
                for g in groups.values()
            ],
        }
        for d, groups in days.items()
    ]
    return {"days": out, "unseen": _unseen(ctx, request), "scope": scope, "at": at.replace(tzinfo=UTC).isoformat()}


# ---------------------------------------------------------------- you're behind (#395)

OFFICIAL = "official-chapters"  # the Official chapters plugin (its own repo): its count, per series


def official_on() -> bool:
    """Is the Official chapters plugin on now? Its saved counts stay when it's switched off or removed."""
    from app.plugins import manager

    return any(p.id == OFFICIAL for p in manager.enabled())


def behind(db: Session, request: Request, scope: str = "mine") -> list[dict]:
    """The series with more chapters out than the library has, the most behind first (of the ones the person
    follows, or all they can see): {series, title, poster, out, have, behind, source, url}. "Out" is the
    Official chapters plugin's count (it keeps {"best": {chapters, source, url}} as its series data "last"),
    used only while that plugin is on; "have" the last whole chapter here. Series without chapter files
    (only volumes) can't be compared and are left out."""
    if not official_on():
        return []
    rows = (
        db.query(PluginSeriesData.series_id, PluginSeriesData.value)
        .filter(PluginSeriesData.plugin == OFFICIAL, PluginSeriesData.key == "last")
        .all()
    )
    out_of: dict[int, tuple[int, dict]] = {}
    for sid, value in rows:  # another plugin's data: anything unexpected is skipped, not an error
        best = value.get("best") if isinstance(value, dict) else None
        if not isinstance(best, dict) or best.get("chapters") is None:
            continue
        try:
            n = int(float(best["chapters"]))
        except (TypeError, ValueError, OverflowError):
            continue
        if n > 0:
            out_of[sid] = (n, best)
    if not out_of:
        return []
    series = {
        s.id: s
        for s in db.query(Series).filter(
            Series.id.in_(list(out_of)), Series.missing_since.is_(None), *visible_series(db, request)
        )
    }
    if scope == "mine":
        started = {
            sid
            for (sid,) in db.query(SeriesRead.series_id).filter(
                SeriesRead.user_id == users.current_id(),
                SeriesRead.series_id.in_(list(series)),
                (SeriesRead.started + SeriesRead.done) > 0,
            )
        }
        series = {k: s for k, s in series.items() if follows(s, started)}
    nums, lang = numberings(db, list(series.values())), title_lang(db)
    out: list[dict] = []
    for sid, s in series.items():
        # every chapter the chapter files cover (volumes plus loose chapters after them count too)
        runs = (nums.get(sid) or {}).get("chapters") or []
        if not runs:
            continue
        have = int(runs[-1][1])
        n, best = out_of[sid]
        if n > have:
            url = str(best.get("url") or "")
            out.append(
                {
                    "series": sid,
                    "title": display_title(s, lang),
                    "poster": f"/api/series/{sid}/poster?size=sm&v={poster_version(s)}",
                    "out": n,
                    "have": have,
                    "behind": n - have,
                    "source": str(best.get("source") or "") or None,
                    "url": url if url.startswith(("https://", "http://")) else None,
                }
            )
    out.sort(key=lambda x: (-x["behind"], x["title"].lower()))
    return out


@router.get("/behind")
def get_behind(
    request: Request, scope: str = Query("mine", pattern="^(mine|all)$"), ctx: Context = Depends(plugin_ctx)
) -> dict:
    """The series (you follow, or all) with chapters out that the library doesn't have (Official chapters' counts)."""
    return {"series": behind(ctx.db, request, scope)}


def _unseen(ctx: Context, request: Request) -> int:
    since = _seen_at(ctx.db)
    return (
        len(_entries(ctx.db, request, "mine", since))
        if since is not None
        else len(_entries(ctx.db, request, "mine", datetime.now(UTC).replace(tzinfo=None) - timedelta(days=7)))
    )


@router.get("/unseen")
def unseen(request: Request, ctx: Context = Depends(plugin_ctx)) -> dict:
    return {"unseen": _unseen(ctx, request)}


class Seen(BaseModel):
    at: str | None = None  # the feed's time (GET feed's `at`): what came after it isn't seen yet


@router.post("/seen")
def mark_seen(body: Seen | None = None, ctx: Context = Depends(plugin_ctx)) -> dict:
    now = datetime.now(UTC).replace(tzinfo=None)
    if body is not None and body.at:
        try:
            now = min(now, _utc(body.at))
        except ValueError:
            pass
    uid = users.current_id()
    before = _seen_at(ctx.db)
    if before is not None and before >= now:
        return {"ok": True}  # never back in time
    if ctx.db.execute(select(seen.c.user_id).where(seen.c.user_id == uid)).first():
        ctx.db.execute(seen.update().where(seen.c.user_id == uid).values(seen_at=now))
    else:
        ctx.db.execute(seen.insert().values(user_id=uid, seen_at=now))
    ctx.db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- notifications


def message(db: Session, rows: list[dict], only_read: bool) -> tuple[str, str] | None:
    """(title, body) for a scan's news, or None (nothing to say): one line per series."""
    series_ids = {r["series_id"] for r in rows}
    if only_read:
        read = {
            sid
            for (sid,) in db.query(SeriesRead.series_id)
            .filter(SeriesRead.series_id.in_(series_ids), (SeriesRead.started + SeriesRead.done) > 0)
            .distinct()
        }
        rows = [r for r in rows if r["series_id"] in read]
    if not rows:
        return None
    lang = title_lang(db)
    series = {s.id: s for s in db.query(Series).filter(Series.id.in_({r["series_id"] for r in rows}))}
    books = {b.id: b for b in db.query(Book).filter(Book.id.in_({r["book_id"] for r in rows}))}
    by: OrderedDict[int, dict] = OrderedDict()
    for r in rows:
        if r["series_id"] in series and r["book_id"] in books and books[r["book_id"]].series_id == r["series_id"]:
            by.setdefault(r["series_id"], {"books": [], "new": r["new_series"]})["books"].append(books[r["book_id"]])
    if not by:
        return None
    lines: list[str] = []
    for sid, g in by.items():
        name = display_title(series[sid], lang)
        lines.append(t("New series: {title}", title=name) if g["new"] else f"{name}: {books_text(g['books'])}")
    n = sum(len(g["books"]) for g in by.values())
    return t("MangaVibe: {n} new books", n=n) if n != 1 else t("MangaVibe: a new book"), "\n".join(lines)


def send(ctx: Context, title: str, body: str) -> list[str]:
    """Send to every target that's set; what failed (no addresses: they're secret)."""
    failed: list[str] = []
    targets = [
        ("ntfy", ctx.setting("ntfy_url")),
        ("Discord", ctx.setting("discord_webhook")),
        ("Apprise", ctx.setting("apprise_url")),
    ]
    for name, setting in targets:
        url = (setting or "").strip()
        if not url:
            continue
        try:
            # one try each: a message isn't worth waiting for a server that's down
            if name == "ntfy":  # the title as a parameter: a header can't hold every language's letters
                http.request("POST", url, retries=0, content=body.encode(), params={"title": title, "tags": "books"})
            elif name == "Discord":
                http.request("POST", url, retries=0, json={"content": f"**{title}**\n{body}"[:2000]})
            else:  # an Apprise API server's /notify (or /notify/<key>) address
                http.request("POST", url, retries=0, json={"title": title, "body": body})
        except Exception as e:  # noqa: BLE001 - one target down mustn't stop the others
            ctx.log.warning("New books: the %s message wasn't sent (%s)", name, type(e).__name__)
            failed.append(name)
    return failed


def _send_job(ctx: Context, title: str, body: str) -> None:
    send(ctx, title, body)


class NewBooks(Plugin):
    id = ID
    category = "library"
    name = "New books"
    version = "1.0"
    description = (
        "What turned up in your library: a feed by day for the series you follow (with a Home row), "
        "and a message per scan to ntfy, Discord or Apprise if you like. Built in."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/home.webp",
            N_("Home: New for you, the books that turned up for the series you follow"),
            [{"x": 20.47, "y": 52.34, "w": 77.5, "h": 43.86}],
        ),
        Screenshot(
            "shots/feed.webp",
            N_("New books: a feed by day, and messages to ntfy, Discord or Apprise if you like"),
            [{"x": 20.47, "y": 8.12, "w": 77.5, "h": 61.44}],
        ),
    ]
    permissions = [
        "Keeps the last 90 days of new books in MangaVibe's database",
        "Sends a message to the ntfy, Discord or Apprise addresses you give, and nowhere else",
    ]
    settings_fields = [
        SettingDef(
            "ntfy_url",
            N_("ntfy topic address"),
            secret=True,
            help=N_("e.g. https://ntfy.sh/my-manga (your server and topic). Empty: no ntfy message"),
        ),
        SettingDef(
            "discord_webhook",
            N_("Discord webhook"),
            secret=True,
            help=N_("The webhook address from a Discord channel's settings → Integrations"),
        ),
        SettingDef(
            "apprise_url",
            N_("Apprise API address"),
            secret=True,
            help=N_(
                "An Apprise API server's notify address, e.g. http://apprise:8000/notify/manga: "
                "it passes the message on to the services set up there"
            ),
        ),
        SettingDef(
            "notify_about",
            N_("Messages about"),
            default="all",
            options=[("all", N_("Every series")), ("read", N_("Series someone reads"))],
        ),
    ]
    global_actions = [Action("test", N_("Send a test message"))]
    home_sections = [HomeSection("new", N_("New for you"), see_all="#/p/new-books")]
    pages = [Page("new-books", N_("New books"), icon="download", category="reading")]
    router = router
    js = _read("new_books.js")
    css = _read("new_books.css")
    html = {"page:new-books": _read("page.html"), "nav-items": (_read("nav.html"), 50)}

    def on_start(self, ctx: Context, /) -> None:
        ensure_tables(ctx.db)

    def on_user_removed(self, ctx: Context, user_id: int, /) -> None:
        """A removed account's "seen until" goes; nothing to do before the plugin first ran."""
        if has_table(ctx.db, seen.name):
            ctx.db.execute(delete(seen).where(seen.c.user_id == user_id))

    def on_books_added(self, ctx: Context, event: dict, /) -> None:
        rows = record(ctx.db, event)
        ctx.db.commit()
        msg = message(ctx.db, rows, ctx.setting("notify_about") == "read")
        if msg:
            # in a thread of its own: a target that's down mustn't hold up other plugins' events
            ctx.run_in_thread(_send_job, *msg)

    def run_global_action(self, ctx: Context, key: str, /) -> ActionResult:
        if key != "test":
            return None
        if not any((ctx.setting(k) or "").strip() for k in ("ntfy_url", "discord_webhook", "apprise_url")):
            return t("Fill in an ntfy, Discord or Apprise address first")
        failed = send(ctx, t("MangaVibe: a test message"), t("New books will be told here."))
        return t("Not sent to: {targets}", targets=", ".join(failed)) if failed else t("Sent")

    def home_section(self, ctx: Context, request: Request, key: str, limit: int, /) -> list:
        """The series you follow with new books, the newest first."""
        out: list[Series] = []
        seen_ids: set[int] = set()
        for _, s, _b in _entries(ctx.db, request, "mine"):
            if s.id not in seen_ids:
                seen_ids.add(s.id)
                out.append(s)
            if len(out) >= limit:
                break
        return out
