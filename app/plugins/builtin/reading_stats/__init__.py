"""Reading stats (built-in plugin, issue #394): how much each person reads, on a page of its own (#/p/stats,
everyone's, issue #434; listed in Settings → My reading, and on a wide screen an entry in the Sidebar's column).

It keeps reading sessions from the pages people read (on_page_read, Plugin API 58) in a table of its own
(store.py), so stats start when it's switched on; the page says since when. Switched off, nothing is
kept. Everyone sees their own; admins can also pick an account, or everyone together.

Its API, at /api/plugins/reading-stats/api/ (tz: the person's IANA time zone, for days, weeks and years;
user: an account id or "all", admins only; left out: your own):
- GET summary?tz=&user=: totals for today, this week (from Monday), this month, this year and all time
  (seconds, pages, chapters, volumes, sessions), the calendar of the last 53 weeks (days with reading),
  the current and longest streak, the years with stats, and the most read series, genres, tags and
  authors (all time)
- GET year?year=&tz=&user=: a year in review: its totals, the days with reading, each month, the busiest
  month, the series started and finished, the most read series and genres
- GET people: the accounts with stats (admins only)
- DELETE mine: clear your own stats
"""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import users
from app.plugins import Context, Page, Plugin, Screenshot, manager
from app.plugins.sdk import (
    N_,
    Route,
    Series,
    SeriesRead,
    SeriesTag,
    SeriesTotal,
    Tag,
    creators,
    display_title,
    poster_version,
    title_lang,
)
from app.plugins.web import plugin_ctx

from . import store

HERE = Path(__file__).parent
router = APIRouter(route_class=Route)
TOP = 10


def _read(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


def _who(user: str | None) -> int | None:
    """Whose stats: None for everyone, else an account id. Only admins may ask for someone else's."""
    me = users.current_id()
    if user in (None, "", "me", str(me)):
        return me
    if not users.current().can_manage:
        raise HTTPException(403, "Only an admin can see other people's stats")
    if user == "all":
        return None
    if not user.isdigit():
        raise HTTPException(400, "user: an account id, or all")
    return int(user)


def _tops(db: Session, totals: dict) -> dict:
    """The most read series, genres, tags and authors in `totals` ({series id: totals}), by time read
    (then pages). Series no longer in the library are left out."""
    weight = {sid: (t["seconds"], t["pages"]) for sid, t in totals.items()}
    found = {s.id: s for s in db.query(Series).filter(Series.id.in_(list(totals)))} if totals else {}
    lang = title_lang(db)
    series = sorted((sid for sid in totals if sid in found), key=lambda sid: weight[sid], reverse=True)
    out = {
        "series": [
            {
                "id": sid,
                "title": display_title(found[sid], lang),
                "poster": f"/api/series/{sid}/poster?size=sm&v={poster_version(found[sid])}",
                "seconds": round(totals[sid]["seconds"]),
                "pages": totals[sid]["pages"],
            }
            for sid in series[:TOP]
        ]
    }
    names: dict[str, dict[str, list]] = {"genre": {}, "tag": {}, "author": {}}

    def add(kind: str, name: str, sid: int) -> None:
        w = names[kind].setdefault(name, [0.0, 0])
        w[0] += weight[sid][0]
        w[1] += weight[sid][1]

    if found:
        for sid, name, kind in (
            db.query(SeriesTag.series_id, Tag.name, Tag.kind)
            .join(Tag, Tag.id == SeriesTag.tag_id)
            .filter(SeriesTag.series_id.in_(list(found)), SeriesTag.is_spoiler.is_(False))
        ):
            add("genre" if kind == "genre" else "tag", name, sid)
        for sid, s in found.items():
            for c in creators(s.authors):
                add("author", c["name"], sid)
    for kind, key in (("genre", "genres"), ("tag", "tags"), ("author", "authors")):
        best = sorted(names[kind].items(), key=lambda kv: (kv[1][0], kv[1][1]), reverse=True)[:TOP]
        out[key] = [{"name": n, "seconds": round(w[0]), "pages": w[1]} for n, w in best]
    return out


@router.get("/summary")
def summary(
    tz: str | None = Query(None, max_length=60), user: str | None = None, ctx: Context = Depends(plugin_ctx)
) -> dict:
    who = _who(user)
    out = store.summary(ctx.db, who, store.zone(tz))
    out["top"] = _tops(ctx.db, store.series_totals(ctx.db, who))
    out["user"] = "all" if who is None else who
    return out


@router.get("/year")
def year_in_review(
    year: int = Query(..., ge=1970, le=9998),
    tz: str | None = Query(None, max_length=60),
    user: str | None = None,
    ctx: Context = Depends(plugin_ctx),
) -> dict:
    who, zone = _who(user), store.zone(tz)
    db = ctx.db
    start, end = store.year_bounds(year, zone)
    totals = store.series_totals(db, who, start, end, zone, year)
    months, days = store.months(db, who, year, zone)
    sums = {k: sum(t[k] for t in totals.values()) for k in ("seconds", "pages", "chapters", "volumes", "sessions")}
    busiest = max(months, key=lambda m: m["seconds"]) if any(m["seconds"] for m in months) else None
    lang = title_lang(db)
    found = {s.id: s for s in db.query(Series).filter(Series.id.in_(list(totals)))} if totals else {}

    def card(sid: int) -> dict:
        s = found[sid]
        return {
            "id": sid,
            "title": display_title(s, lang),
            "poster": f"/api/series/{sid}/poster?size=sm&v={poster_version(s)}",
        }

    firsts = store.first_sessions(db, who)
    started = [sid for sid in totals if sid in found and start <= firsts.get(sid, end) < end]
    finished = None  # with everyone together, "finished" means nothing
    if who is not None:
        # every book that isn't an extra read now, and the last one finished in this year (so a series
        # read over two years is finished in the second)
        done = {
            sid
            for (sid,) in db.execute(
                select(SeriesRead.series_id)
                .join(SeriesTotal, SeriesTotal.series_id == SeriesRead.series_id)
                .where(
                    SeriesRead.user_id == who,
                    SeriesTotal.main > 0,
                    SeriesRead.done_main >= SeriesTotal.main,
                    SeriesRead.series_id.in_(list(totals)),
                )
            )
        }
        last = store.last_finished(db, who)
        finished = [
            card(sid) for sid in totals if sid in done and sid in found and sid in last and start <= last[sid] < end
        ]
    tops = _tops(db, totals)
    return {
        "year": year,
        **{k: round(v) if k == "seconds" else v for k, v in sums.items()},
        "days": days,
        "months": months,
        "busiest_month": busiest,
        "started": [card(sid) for sid in sorted(started, key=lambda s: firsts[s])],
        "finished": finished,
        "top_series": tops["series"],
        "top_genres": tops["genres"],
        "user": "all" if who is None else who,
    }


@router.get("/people")
def people(ctx: Context = Depends(plugin_ctx)) -> list[dict]:
    """The accounts with stats, for the page's picker (admins only)."""
    if not users.current().can_manage:
        raise HTTPException(403, "Only an admin can see other people's stats")
    out: list[dict] = []
    for uid in store.people(ctx.db):
        u = manager.find_user(ctx.db, uid)
        if u is not None:
            out.append({"id": uid, "name": u.name})
    return out


@router.delete("/mine")
def clear_mine(ctx: Context = Depends(plugin_ctx)) -> dict:
    gone = store.clear(ctx.db, users.current_id())
    ctx.db.commit()
    return {"removed": gone}


class ReadingStats(Plugin):
    id = "reading-stats"
    category = "library"
    name = "Reading stats"
    version = "1.0"
    description = (
        "How much you read: time, pages, chapters and volumes by day, week, month and year, a "
        "calendar, streaks, your most read series, genres and authors, and a year in review. "
        "Counts from when it's switched on. Built in."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/stats.webp",
            N_("Reading stats: time, pages and chapters by day, week, month and year, streaks and your most read"),
            [{"x": 20.47, "y": 0.0, "w": 77.5, "h": 100.0}],
        ),
    ]
    permissions = [
        "Keeps when and how much each person reads in MangaVibe's database; connects to nothing",
        "Adds a Reading stats page (admins also see everyone's)",
    ]
    pages = [Page("stats", N_("Reading stats"), icon="list", category="reading")]
    router = router
    js = _read("stats.js")
    css = _read("stats.css")
    html = {"page:stats": _read("page.html"), "nav-items": (_read("nav.html"), 60)}

    def on_start(self, ctx: Context, /) -> None:
        store.ensure_table(ctx.db)

    def on_user_removed(self, ctx: Context, user_id: int, /) -> None:
        store.forget_user(ctx.db, user_id)

    def on_page_read(self, ctx: Context, event: dict, /) -> None:
        store.record(ctx.db, event)
