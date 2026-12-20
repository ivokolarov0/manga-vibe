"""Release calendar (built-in plugin, issue #403): upcoming chapters of the series you read, and the ones out
lately that the library doesn't have yet.

No site gives future dates for manga (AniList has schedules only for anime; MangaBaka has none), so the
dates come from MangaUpdates' release lists (scanlation and official), and the next one is an estimate from
how often chapters came lately (cadence.py), always shown as one.

- A thread of its own (run_in_thread), 5 minutes after the start and then every hour: each series with a
  MangaUpdates id (from metadata matching) that isn't finished or cancelled, asked again after a day if
  someone follows it (reading, planned, on hold, a favorite or started), after a week if not. The requests
  give way to the owner's own searches (metadata.http's background share). Kept in two tables of its own:
  `release` (the latest releases of each series, RELEASES_KEPT) and `release_series` (when it was asked,
  the estimate).
- Releases, a page of its own (#/p/releases, everyone's, issue #434; Settings → My reading lists it):
  Coming up (by day, list or month) and Out lately (with "not in your library" for chapters or volumes
  past the last one here); series you follow, favorites or all, of the libraries you can see. Home has a
  "Coming up" row.

Its API, at /api/plugins/release-calendar/api/:
- GET releases?scope=mine|favorites|all&days=60&back=30: {upcoming: [...], recent: [...], checked, waiting}
"""

import threading
import time
from collections.abc import Collection
from datetime import date, datetime, timedelta, UTC
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import Column, Date, DateTime, Float, Index, Integer, MetaData, Row, String, Table, delete, select
from sqlalchemy.orm import Session

from app import users
from app.plugins import Action, ActionResult, Context, HomeSection, Page, Plugin, Screenshot
from app.plugins.sdk import (
    N_,
    Route,
    Series,
    SeriesExternalId,
    SeriesRead,
    SeriesState,
    display_title,
    http,
    numberings,
    poster_version,
    t,
    title_lang,
    tn,
    visible_series,
)
from app.plugins.web import plugin_ctx

from . import cadence

HERE = Path(__file__).parent
ID = "release-calendar"
FOLLOWED = ("reading", "plan_to_read", "on_hold")  # with favorites and started ones: the series someone follows
DONE = ("FINISHED", "CANCELLED")  # publication statuses with nothing more to come
FOLLOWED_EVERY = timedelta(days=1)  # how often a followed series is asked again
OTHERS_EVERY = timedelta(days=7)  # ... and one nobody follows
START_DELAY = 300  # seconds after the start before the first round
ROUND_EVERY = 3600  # seconds between rounds
RELEASES_KEPT = 40  # per series: MangaUpdates' first page

metadata = MetaData()
release = Table(
    "release",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("series_id", Integer, nullable=False),
    Column("chapter", String),  # as MangaUpdates writes it: "1201", "10-12", "Extra"
    Column("volume", String),
    Column("groups", String, nullable=False, default=""),
    Column("date", Date, nullable=False),
    Index("ix_release_series", "series_id"),
    Index("ix_release_date", "date"),
)
release_series = Table(
    "release_series",
    metadata,
    Column("series_id", Integer, primary_key=True),
    Column("mu_id", String, nullable=False),
    Column("checked_at", DateTime, nullable=False),  # UTC
    Column("next_date", Date),  # the estimate; None: none (too few releases, or a break)
    Column("next_chapter", Integer),
    Column("every", Float),  # the usual days between chapters
)
router = APIRouter(route_class=Route)


def _read(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


def ensure_tables(db: Session) -> None:
    metadata.create_all(db.get_bind(), checkfirst=True)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# ---------------------------------------------------------------- asking MangaUpdates


def followed_ids(db: Session) -> set[int]:
    """The series anyone follows: reading, planned or on hold, a favorite, or read in (every account's)."""
    out = {
        sid
        for (sid,) in db.query(SeriesState.series_id).filter(
            (SeriesState.favorite.is_(True)) | SeriesState.reading_status.in_(FOLLOWED)
        )
    }
    out |= {sid for (sid,) in db.query(SeriesRead.series_id).filter((SeriesRead.started + SeriesRead.done) > 0)}
    return out


def checked_series(db: Session) -> list[tuple[int, str]]:
    """[(series id, MangaUpdates id)] of the series the plugin looks after: matched on MangaUpdates, here, and
    not finished or cancelled."""
    q = (
        db.query(Series.id, SeriesExternalId.value)
        .join(SeriesExternalId, SeriesExternalId.series_id == Series.id)
        .filter(
            SeriesExternalId.site == "mangaupdates",
            Series.missing_since.is_(None),
            Series.publication_status.not_in(DONE),
        )
    )
    return [(sid, mu) for sid, mu in q]


def prune(db: Session) -> int:
    """Forget the series it doesn't look after any more (finished, unmatched, gone, deleted): their releases
    and estimates would otherwise stay on the page for ever. Not committed; how many went."""
    keep = {sid for sid, _ in checked_series(db)}
    gone = [r.series_id for r in db.execute(select(release_series.c.series_id)).all() if r.series_id not in keep]
    gone += [
        r.series_id
        for r in db.execute(select(release.c.series_id).distinct()).all()
        if r.series_id not in keep and r.series_id not in gone
    ]
    for i in range(0, len(gone), 500):
        part = gone[i : i + 500]
        db.execute(delete(release).where(release.c.series_id.in_(part)))
        db.execute(delete(release_series).where(release_series.c.series_id.in_(part)))
    return len(gone)


def due(db: Session, now: datetime | None = None) -> list[tuple[int, str]]:
    """[(series id, MangaUpdates id)] to ask now, the ones followed first: never asked, or asked long enough
    ago; finished, cancelled and missing series never."""
    now = now or _now()
    rows = checked_series(db)
    checked = {r.series_id: (r.checked_at, r.mu_id) for r in db.execute(select(release_series)).all()}
    followed = followed_ids(db)
    out: list[tuple[bool, datetime, int, str]] = []
    for sid, mu in rows:
        at, was = checked.get(sid, (None, None))
        every = FOLLOWED_EVERY if sid in followed else OTHERS_EVERY
        if at is None or was != mu or at < now - every:
            out.append((sid not in followed, at or datetime.min, sid, mu))
    return [(sid, mu) for _, _, sid, mu in sorted(out)]


def store(db: Session, series_id: int, mu_id: str, rows: list[dict], today: date) -> None:
    """Keep one series' releases and its estimate (not committed)."""
    db.execute(delete(release).where(release.c.series_id == series_id))
    if rows:
        db.execute(
            release.insert(),
            [
                {
                    "series_id": series_id,
                    "chapter": r["chapter"],
                    "volume": r["volume"],
                    "groups": r["groups"],
                    "date": r["date"],
                }
                for r in rows[:RELEASES_KEPT]
            ],
        )
    guess = cadence.estimate(rows, today)
    values = {
        "mu_id": mu_id,
        "checked_at": _now(),
        "next_date": guess and guess["date"],
        "next_chapter": guess and guess["chapter"],
        "every": guess and guess["every"],
    }
    if db.execute(select(release_series.c.series_id).where(release_series.c.series_id == series_id)).first():
        db.execute(release_series.update().where(release_series.c.series_id == series_id).values(**values))
    else:
        db.execute(release_series.insert().values(series_id=series_id, **values))


def check(ctx: Context, series_id: int, mu_id: str) -> bool:
    """Ask MangaUpdates about one series and keep the answer; False when it couldn't be reached."""
    try:
        rows = cadence.releases(http, mu_id)
    except http.ProviderError as e:
        if e.status == 404:  # no such series any more: kept as one without releases (asked again like the rest)
            rows = []
        else:
            ctx.log.info("Release calendar: MangaUpdates didn't answer (%s)", e)
            return False
    store(ctx.db, series_id, mu_id, rows, date.today())
    ctx.db.commit()
    return True


def round_(ctx: Context) -> int:
    """One round: every series that's due, until the plugin stops or MangaUpdates stops answering."""
    prune(ctx.db)
    ctx.db.commit()
    done = 0
    for sid, mu in due(ctx.db):
        if ctx.should_stop() or not check(ctx, sid, mu):
            break
        done += 1
    return done


_wake = threading.Event()  # "Check for releases now": the next round starts at once


def _loop(ctx: Context, delay: float) -> None:
    http.run_in_background()  # the owner's own searches and matches go first
    until = time.monotonic() + delay
    while not ctx.should_stop():
        if time.monotonic() >= until or _wake.is_set():
            _wake.clear()
            try:
                n = round_(ctx)
                if n:
                    ctx.log.info("Release calendar: checked %d series", n)
            except Exception:  # e.g. the database is busy: next round
                ctx.db.rollback()
                ctx.log.exception("Release calendar: a round failed")
            until = time.monotonic() + ROUND_EVERY
        time.sleep(1)  # short: stopping (a backup import waits for it) mustn't wait long


# ---------------------------------------------------------------- what a person sees


def _series(db: Session, request: Request, scope: str, ids: Collection[int]) -> dict[int, Series]:
    """{id: Series} of these ids this request may see, narrowed to the scope: "mine" (followed by the person),
    "favorites" or "all"."""
    if not ids:
        return {}
    found = {
        s.id: s
        for s in db.query(Series).filter(
            Series.id.in_(ids), Series.missing_since.is_(None), *visible_series(db, request)
        )
    }
    if scope == "all":
        return found
    # the person's own (favorite, reading status) of these series, in one query
    uid = users.current_id()
    own = {
        r.series_id: (r.favorite, r.reading_status)
        for r in db.query(SeriesState.series_id, SeriesState.favorite, SeriesState.reading_status).filter(
            SeriesState.user_id == uid, SeriesState.series_id.in_(list(found))
        )
    }
    if scope == "favorites":
        return {k: s for k, s in found.items() if own.get(k, (False, None))[0]}
    started = {
        sid
        for (sid,) in db.query(SeriesRead.series_id).filter(
            SeriesRead.user_id == uid, SeriesRead.series_id.in_(list(found)), (SeriesRead.started + SeriesRead.done) > 0
        )
    }
    out: dict[int, Series] = {}
    for k, s in found.items():
        fav, status = own.get(k, (False, None))
        if fav or status in FOLLOWED or (status not in ("completed", "dropped") and k in started):
            out[k] = s
    return out


def _card(s: Series, lang: str) -> dict:
    return {
        "series": s.id,
        "title": display_title(s, lang),
        "poster": f"/api/series/{s.id}/poster?size=sm&v={poster_version(s)}",
    }


def _have(num: dict, chapter: str | None, volume: str | None) -> bool | None:
    """Is this release here? True / False by the series' numbering (the last chapter or volume here), None
    when it can't be told (the library counts in the other unit, or no number)."""
    c, v = cadence.number(chapter), cadence.number(volume)
    if c is not None and num.get("unit") == "chapter":
        runs = num.get("chapters") or []
        return bool(runs) and c <= runs[-1][1]
    if v is not None and num.get("unit") == "volume":
        have = num.get("have") or []
        return bool(have) and v <= have[-1][1]
    return None


def upcoming(db: Session, request: Request, scope: str, days: int, today: date | None = None) -> list[dict]:
    """The estimated next chapters in the next `days` days, the soonest first. An estimate that passed before
    its series was asked again moves on by its usual gap (no release yet: the next one is later)."""
    today = today or date.today()
    rows: list[tuple[date, Row]] = []
    for r in db.execute(select(release_series).where(release_series.c.next_date.is_not(None))).all():
        day = cadence.roll(r.next_date, r.every, today)
        if day <= today + timedelta(days=days):
            rows.append((day, r))
    rows.sort(key=lambda x: (x[0], x[1].series_id))
    series, lang = _series(db, request, scope, [r.series_id for _, r in rows]), title_lang(db)
    return [
        {
            **_card(series[r.series_id], lang),
            "date": day.isoformat(),
            "chapter": r.next_chapter,
            "every": round(r.every, 1) if r.every else None,
            "estimate": True,
        }
        for day, r in rows
        if r.series_id in series
    ]


def recent(db: Session, request: Request, scope: str, back: int, today: date | None = None) -> list[dict]:
    """The releases of the last `back` days, newest first, one row per series and day (several groups or
    chapters on one day together)."""
    today = today or date.today()
    rows = db.execute(
        select(release)
        .where(release.c.date >= today - timedelta(days=back), release.c.date <= today)
        .order_by(release.c.date.desc(), release.c.id)
    ).all()
    series, lang = _series(db, request, scope, list({r.series_id for r in rows})), title_lang(db)
    nums = numberings(db, list(series.values()))
    out: list[dict] = []
    by: dict[tuple[int, date], dict] = {}
    for r in rows:
        s = series.get(r.series_id)
        if s is None:
            continue
        key = (r.series_id, r.date)
        if key not in by:
            by[key] = {
                **_card(s, lang),
                "date": r.date.isoformat(),
                "chapters": [],
                "volumes": [],
                "groups": [],
                "have": True,
                "_known": False,
            }
            out.append(by[key])
        e = by[key]
        for field, value in (("chapters", r.chapter), ("volumes", r.volume)):
            if value and value not in e[field]:
                e[field].append(value)
        for g in (r.groups or "").split(", "):
            if g and g not in e["groups"]:
                e["groups"].append(g)
        have = _have(nums.get(s.id) or {}, r.chapter, r.volume)
        if have is not None:
            e["_known"] = True
            e["have"] = e["have"] and have
    for e in out:
        e["have"] = e["have"] if e.pop("_known") else None
        e["chapters"].sort(key=lambda x: cadence.number(x) or 0)
        e["volumes"].sort(key=lambda x: cadence.number(x) or 0)
    return out


@router.get("/releases")
def releases(
    request: Request,
    scope: str = Query("mine", pattern="^(mine|favorites|all)$"),
    days: int = Query(60, ge=1, le=366),
    back: int = Query(30, ge=0, le=366),
    ctx: Context = Depends(plugin_ctx),
) -> dict:
    """Coming up in the next `days` days (estimates) and out in the last `back` days, of the series this
    person follows (scope "mine"), their favorites or all they can see."""
    db = ctx.db
    known = db.execute(select(release_series.c.series_id).limit(1)).first() is not None
    # how many wait for their first answer: only said while none came yet
    waiting = 0 if known else len(checked_series(db))
    return {
        "upcoming": upcoming(db, request, scope, days),
        "recent": recent(db, request, scope, back),
        "scope": scope,
        "checked": known,
        "waiting": waiting,
        "today": date.today().isoformat(),
    }


def when(day: date, today: date) -> str:
    """ "today", "tomorrow", "in 3 days" in the person's language (Home's tiles are written on the server)."""
    n = (day - today).days  # never in the past: upcoming() moves passed estimates on
    if n <= 0:
        return t("Today")
    if n == 1:
        return t("Tomorrow")
    return tn("in {n} day", "in {n} days", n)


class ReleaseCalendar(Plugin):
    id = ID
    category = "library"
    name = "Release calendar"
    version = "1.0"
    description = (
        "Upcoming chapters of the series you read, estimated from MangaUpdates' recent releases, "
        "and the ones out lately that your library doesn't have yet. Built in."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/releases.webp",
            N_("Releases: the chapters coming up for the series you read, and the ones out lately"),
            [{"x": 20.47, "y": 0.0, "w": 77.5, "h": 100.0}],
        ),
        Screenshot(
            "shots/home.webp",
            N_("Home: Coming up"),
            [{"x": 20.47, "y": 28.1, "w": 77.5, "h": 43.86}],
        ),
    ]
    permissions = [
        "Connects to api.mangaupdates.com for the series matched there (about once a day each)",
        "Keeps each series' latest releases in MangaVibe's database",
    ]
    global_actions = [Action("check", N_("Check for releases now"))]
    home_sections = [HomeSection("coming", N_("Coming up"), kind="tiles", see_all="#/p/releases", order=45)]
    pages = [Page("releases", N_("Releases"), icon="calendar", category="reading")]
    router = router
    js = _read("releases.js")
    css = _read("releases.css")
    html = {"page:releases": _read("page.html")}

    def on_start(self, ctx: Context, /) -> None:
        ensure_tables(ctx.db)
        ctx.run_in_thread(_loop, START_DELAY)

    def on_series_deleted(self, ctx: Context, series: Series, /) -> None:
        # its id may come back on a new series: that one mustn't show these
        ctx.db.execute(delete(release).where(release.c.series_id == series.id))
        ctx.db.execute(delete(release_series).where(release_series.c.series_id == series.id))

    def run_global_action(self, ctx: Context, key: str, /) -> ActionResult:
        if key != "check":
            return None
        todo = len(due(ctx.db))
        if not todo:
            return t("Every series is up to date")
        _wake.set()
        return tn("Checking {n} series in the background", "Checking {n} series in the background", todo)

    def home_section(self, ctx: Context, request: Request, key: str, limit: int, /) -> list:
        """The next releases of the series you follow, the soonest first."""
        today = date.today()
        out: list[dict] = []
        for r in upcoming(ctx.db, request, "mine", 14, today)[:limit]:
            parts = [t("Ch {n}", n=r["chapter"])] if r["chapter"] else []
            parts.append(when(date.fromisoformat(r["date"]), today))
            out.append(
                {
                    "id": r["series"],
                    "title": r["title"],
                    "subtitle": " · ".join(parts),
                    "image": r["poster"].replace("size=sm&", ""),
                    "href": f"#/series/{r['series']}",
                }
            )
        return out
