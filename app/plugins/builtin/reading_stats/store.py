"""The Reading stats plugin's table, `reading_session`, and the numbers worked out from it (#394).

A session is someone reading one book without a break: it starts with a page read (on_page_read) and
goes on while the next one comes within IDLE seconds. Its time is the time between those pages, so a
break longer than IDLE (the phone put down) is cut out and starts a new session. The time spent on the
last page of a session isn't known (nothing comes after it), so it isn't counted.

Pages read are the pages gone forward. A jump with the slider isn't reading: a save counts at most
TURN_SLACK pages + one per JUMP_PACE seconds since the last one (the reader saves 0.7 s after the last
turn, so a few quick turns come as one save).

A session with nothing in it (a book opened and closed again) is kept, so the next page goes on from it,
but it doesn't count anywhere: not as a day read, a session or a series started (REAL).

The plugin's own table, made when the plugin starts. It keeps the ids of the book and series as they
were (no foreign keys), so a deleted book's reading still counts in the totals.
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime, timedelta, tzinfo, UTC
from zoneinfo import ZoneInfo

from sqlalchemy import (
    Column,
    CursorResult,
    DateTime,
    Float,
    Index,
    Integer,
    MetaData,
    Row,
    Select,
    Table,
    delete,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.plugins.sdk import has_table

IDLE = 300  # seconds without a page before a session ends (and the gap isn't counted)
JUMP_PACE = 1  # seconds per page at most a save counts as read (a slider jump isn't reading) ...
TURN_SLACK = 2  # ... plus these (quick turns that came as one save)
DAYS = 371  # the calendar: 53 weeks

metadata = MetaData()
table = Table(
    "reading_session",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", Integer, nullable=False),
    Column("book_id", Integer, nullable=False),
    Column("series_id", Integer, nullable=False),
    Column("started_at", DateTime, nullable=False),  # UTC
    Column("ended_at", DateTime, nullable=False),  # UTC: the last page read
    Column("seconds", Float, nullable=False, default=0),
    Column("pages", Integer, nullable=False, default=0),
    Column("first_page", Integer, nullable=False, default=0),
    Column("last_page", Integer, nullable=False, default=0),
    Column("chapters", Integer, nullable=False, default=0),  # books finished in it: chapters
    Column("volumes", Integer, nullable=False, default=0),  # ... and volumes
    Index("ix_reading_session_user_end", "user_id", "ended_at"),
    Index("ix_reading_session_user_book", "user_id", "book_id", "ended_at"),
    Index("ix_reading_session_start", "started_at"),
)
T = table.c
# a session that counts: some time, a page or a book finished in it
REAL = or_(T.seconds > 0, T.pages > 0, T.chapters > 0, T.volumes > 0)


def ensure_table(db: Session) -> None:
    metadata.create_all(db.get_bind(), checkfirst=True)


def forget_user(db: Session, user_id: int) -> None:
    """A removed account's sessions go (on_user_removed); nothing to do before the plugin first ran."""
    if has_table(db, table.name):
        db.execute(delete(table).where(table.c.user_id == user_id))


def _utc(iso: str) -> datetime:
    """An ISO time as naive UTC (how the table keeps it)."""
    at = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (at.astimezone(UTC) if at.tzinfo else at).replace(tzinfo=None)


def record(db: Session, ev: dict) -> None:
    """One page read (the on_page_read event). Not committed."""
    try:
        _record(db, ev)
    except OperationalError:  # no table (dropped, the database replaced): make it and try once more
        db.rollback()
        ensure_table(db)
        _record(db, ev)


def _record(db: Session, ev: dict) -> None:
    at, uid, book = _utc(ev["at"]), ev["user_id"], ev["book_id"]
    page, previous = int(ev["page"]), ev.get("previous")
    forward = max(0, page - previous) if previous is not None else 0
    done = {"chapters": 0, "volumes": 0}
    if ev.get("completed"):
        done["volumes" if ev.get("kind") == "volume" else "chapters"] = 1
    idle = timedelta(seconds=IDLE)
    # the session this page goes on: the same book, its last page at most IDLE before (or, for a page that
    # comes late, around it: never one read days after)
    last = db.execute(
        select(table)
        .where(T.user_id == uid, T.book_id == book, T.ended_at >= at - idle, T.started_at <= at + idle)
        .order_by(T.ended_at.desc())
        .limit(1)
    ).first()
    if last is None:
        db.execute(
            table.insert().values(
                user_id=uid,
                book_id=book,
                series_id=ev["series_id"],
                started_at=at,
                ended_at=at,
                seconds=0,
                pages=min(forward, 1),
                first_page=page,
                last_page=page,
                **done,
            )
        )
        return
    gap = max(0.0, (at - last.ended_at).total_seconds())
    pages = min(forward, TURN_SLACK + int(gap // JUMP_PACE))
    db.execute(
        update(table)
        .where(T.id == last.id)
        .values(
            ended_at=max(at, last.ended_at),
            seconds=T.seconds + gap,
            pages=T.pages + pages,
            last_page=page,
            chapters=T.chapters + done["chapters"],
            volumes=T.volumes + done["volumes"],
        )
    )


def clear(db: Session, user_id: int) -> int:
    """Remove someone's sessions. Not committed."""
    done = db.execute(delete(table).where(T.user_id == user_id))
    assert isinstance(done, CursorResult)  # a DELETE's result (typed as a plain Result) counts its rows
    return done.rowcount


# ---------------------------------------------------------------- reading the numbers


def zone(tz: str | None) -> tzinfo:
    """The time zone named, or UTC for none or one that isn't known (any error: a folder's name, …)."""
    try:
        return ZoneInfo(tz) if tz else UTC
    except Exception:  # noqa: BLE001 - ZoneInfoNotFoundError, ValueError, OSError on Windows
        return UTC


def _who[S: Select](q: S, user: int | None) -> S:
    """The sessions that count, of one user (an id) or everyone (None)."""
    q = q.where(REAL)
    return q.where(T.user_id == user) if user is not None else q


def _sessions(
    db: Session, user: int | None, since_utc: datetime | None = None, until_utc: datetime | None = None
) -> Sequence[Row]:
    q = _who(select(table), user)
    if since_utc:
        q = q.where(T.started_at >= since_utc)
    if until_utc:
        q = q.where(T.started_at < until_utc)
    return db.execute(q).all()


def _local_day(at: datetime, tz: tzinfo) -> date:
    return at.replace(tzinfo=UTC).astimezone(tz).date()


def _empty() -> dict:
    return {"seconds": 0.0, "pages": 0, "chapters": 0, "volumes": 0, "sessions": 0}


def _add(total: dict, s: Row) -> None:
    total["seconds"] += s.seconds
    total["pages"] += s.pages
    total["chapters"] += s.chapters
    total["volumes"] += s.volumes
    total["sessions"] += 1


def _round(total: dict) -> dict:
    return {**total, "seconds": round(total["seconds"])}


def streaks(days: set[date], today: date) -> dict:
    """The current streak (days in a row with reading up to today, or up to yesterday when today has
    none yet) and the longest one."""
    current, d = 0, today if today in days else today - timedelta(days=1)
    while d in days:
        current += 1
        d -= timedelta(days=1)
    longest, run = 0, 0
    prev: date | None = None
    for d in sorted(days):
        run = run + 1 if prev is not None and d - prev == timedelta(days=1) else 1
        longest = max(longest, run)
        prev = d
    return {"current": current, "longest": longest}


def summary(db: Session, user: int | None, tz: tzinfo, now: datetime | None = None) -> dict:
    """Totals for today, this week (from Monday), this month, this year and all time; the calendar (a
    day per entry with reading, the last DAYS days); the streaks; since when there are stats."""
    now = now or datetime.now(UTC)
    today = now.astimezone(tz).date()
    first = db.execute(_who(select(func.min(T.started_at)), user)).scalar()
    starts = {
        "today": today,
        "week": today - timedelta(days=today.weekday()),
        "month": today.replace(day=1),
        "year": today.replace(month=1, day=1),
    }
    oldest = min(*starts.values(), today - timedelta(days=DAYS))
    since = datetime.combine(oldest - timedelta(days=1), datetime.min.time())  # a day early: time zones
    periods = {k: _empty() for k in starts}
    by_day: defaultdict[date, dict] = defaultdict(lambda: {"seconds": 0.0, "pages": 0})
    for s in _sessions(db, user, since_utc=since):
        day = _local_day(s.started_at, tz)
        if day < oldest or day > today:
            continue
        for k, start in starts.items():
            if day >= start:
                _add(periods[k], s)
        by_day[day]["seconds"] += s.seconds
        by_day[day]["pages"] += s.pages
    total = db.execute(
        _who(
            select(
                func.coalesce(func.sum(T.seconds), 0),
                func.coalesce(func.sum(T.pages), 0),
                func.coalesce(func.sum(T.chapters), 0),
                func.coalesce(func.sum(T.volumes), 0),
                func.count(T.id),
            ),
            user,
        )
    ).one()
    periods["all"] = {
        "seconds": round(total[0]),
        "pages": total[1],
        "chapters": total[2],
        "volumes": total[3],
        "sessions": total[4],
    }
    # every day with reading, for the streaks and the years: the minutes sessions started in (far fewer
    # than the sessions, and exact for any time zone)
    minutes = db.execute(_who(select(func.strftime("%Y-%m-%d %H:%M", T.started_at)).distinct(), user)).scalars()
    all_days = {_local_day(datetime.strptime(m, "%Y-%m-%d %H:%M"), tz) for m in minutes if m}
    calendar_start = today - timedelta(days=DAYS - 1)
    return {
        "since": first.replace(tzinfo=UTC).isoformat() if first else None,
        "today": today.isoformat(),
        "periods": {k: _round(v) for k, v in periods.items()},
        "days": [
            {"date": d.isoformat(), "seconds": round(v["seconds"]), "pages": v["pages"]}
            for d, v in sorted(by_day.items())
            if d >= calendar_start and (v["seconds"] or v["pages"])
        ],
        "streak": streaks({d for d in all_days if d <= today}, today),
        "years": sorted({d.year for d in all_days}, reverse=True),
    }


def series_totals(
    db: Session,
    user: int | None,
    since_utc: datetime | None = None,
    until_utc: datetime | None = None,
    tz: tzinfo = UTC,
    year: int | None = None,
) -> dict[int, dict]:
    """{series id: {seconds, pages, chapters, volumes, sessions, first}} (first: the first session's UTC
    time). All time (no bounds): added up by the database."""
    if since_utc is None and until_utc is None and year is None:
        q = _who(
            select(
                T.series_id,
                func.sum(T.seconds),
                func.sum(T.pages),
                func.sum(T.chapters),
                func.sum(T.volumes),
                func.count(T.id),
                func.min(T.started_at),
            ).group_by(T.series_id),
            user,
        )
        return {
            sid: {
                "seconds": sec or 0.0,
                "pages": pg or 0,
                "chapters": ch or 0,
                "volumes": vol or 0,
                "sessions": n,
                "first": first,
            }
            for sid, sec, pg, ch, vol, n, first in db.execute(q)
        }
    out: dict[int, dict] = {}
    for s in _sessions(db, user, since_utc, until_utc):
        if year is not None and _local_day(s.started_at, tz).year != year:
            continue
        t = out.setdefault(s.series_id, {**_empty(), "first": s.started_at})
        _add(t, s)
        t["first"] = min(t["first"], s.started_at)
    return out


def first_sessions(db: Session, user: int | None) -> dict[int, datetime]:
    """{series id: the UTC time someone first read in it} (with everyone: anyone)."""
    q = _who(select(T.series_id, func.min(T.started_at)).group_by(T.series_id), user)
    return dict(db.execute(q).all())


def last_finished(db: Session, user: int | None) -> dict[int, datetime]:
    """{series id: the UTC time someone last finished a book in it}."""
    q = _who(
        select(T.series_id, func.max(T.ended_at)).where(or_(T.chapters > 0, T.volumes > 0)).group_by(T.series_id), user
    )
    return dict(db.execute(q).all())


def year_bounds(year: int, tz: tzinfo) -> tuple[datetime, datetime]:
    """The UTC times a local calendar year starts and ends (naive)."""

    def utc(d: date) -> datetime:
        return datetime.combine(d, datetime.min.time(), tz).astimezone(UTC).replace(tzinfo=None)

    return utc(date(year, 1, 1)), utc(date(year + 1, 1, 1))


def months(db: Session, user: int | None, year: int, tz: tzinfo) -> tuple[list[dict], int]:
    """Twelve entries: the time and pages of each month of the year; and how many days had reading."""
    start, end = year_bounds(year, tz)
    out = [{"month": m, "seconds": 0.0, "pages": 0} for m in range(1, 13)]
    days: set[date] = set()
    for s in _sessions(db, user, start, end):
        day = _local_day(s.started_at, tz)
        if day.year != year:
            continue
        out[day.month - 1]["seconds"] += s.seconds
        out[day.month - 1]["pages"] += s.pages
        days.add(day)
    return [{**m, "seconds": round(m["seconds"])} for m in out], len(days)


def people(db: Session) -> list[int]:
    """The accounts that have stats."""
    return [u for (u,) in db.execute(select(T.user_id).distinct().order_by(T.user_id))]
