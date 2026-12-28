"""The owner's picks in Needs attention ("Use" on a candidate), matched one after another in the order they were
pressed (#666). A queue and a thread of their own beside the worker's (worker.py): a pick doesn't wait for automatic
matching, nor for its pause while no source answers, and Stop there doesn't drop it.

A pick leaves the queue once its series is matched, or needn't be (deleted, ignored or matched by hand meanwhile). One
that failed stays, with the reason, until it's tried again or cancelled. Kept in memory: a restart forgets them, and
their series are still in Needs attention."""

import logging
import threading
import time
from collections import deque
from collections.abc import Mapping
from contextvars import Context, copy_context
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from sqlalchemy.orm import Session

from app import activity
from app.db import SessionLocal
from app.i18n import t
from app.metadata import service
from app.models import Series

log = logging.getLogger("mangavibe.metadata")


@dataclass(eq=False)
class Pick:
    id: int
    series_id: int
    added_at: datetime  # the series' own: another one may get the id of a series that's deleted
    provider: str
    provider_id: str
    state: Literal["waiting", "matching", "failed"] = "waiting"
    error: str = ""  # why it failed, in the language of who picked it
    title: str = ""  # the series', once it's matched
    # who picked it, for the activity log, and their language
    context: Context = field(default_factory=copy_context)

    def info(self) -> dict:
        return {k: getattr(self, k) for k in ("id", "series_id", "provider", "provider_id", "state", "error")}


_picks: dict[int, Pick] = {}  # by series, in the order they were pressed
_matched: deque[Pick] = deque(maxlen=200)  # the last ones done, so the page can say so
_cond = threading.Condition()  # held while these change; never while waiting for the database
busy = threading.Lock()  # held while a pick is matched; an import (app/backup.py) waits for it
STARTED = int(time.time() * 1000)  # a pick with a lower id is from before a restart, which forgot it
_revision = STARTED  # counts the changes, and gives the picks their ids; from the time, so it's higher after a restart


def _changed() -> int:
    """Call it holding _cond."""
    global _revision
    _revision += 1
    return _revision


def add(series: Series, provider: str, provider_id: str) -> bool:
    """Queue a pick, last. False when the series has one waiting or being matched already."""
    sid, added_at = series.id, series.added_at
    with _cond:
        there = _picks.get(sid)
        if there and there.state != "failed" and there.added_at == added_at:
            return False
        _picks.pop(sid, None)  # tried again: at the end
        _picks[sid] = Pick(_changed(), sid, added_at, provider, provider_id)
        _cond.notify()
        return True


def cancel(series_id: int) -> bool:
    """Take out a pick that waits or has failed; one being matched is finished."""
    with _cond:
        there = _picks.get(series_id)
        if there is None or there.state == "matching":
            return False
        del _picks[series_id]
        _changed()
        return True


def forget(series_id: int) -> None:
    """The series was deleted, or the owner decided something else for it (Fix match, Don't match): its pick doesn't
    count any more, also when it's being matched, unless it's being written already."""
    with _cond:
        if _picks.pop(series_id, None):
            _changed()


def clear() -> None:
    """An import replaced the database: the ids mean other series now."""
    with _cond:
        _picks.clear()
        _matched.clear()
        _changed()


def series_ids() -> set[int]:
    """The series listed() may be about."""
    with _cond:
        return {p.series_id for p in (*_picks.values(), *_matched)}


def listed(series: Mapping[int, datetime]) -> dict:
    """The queue, of these series only ({id: added_at}): `picks` in order, `matched` the last ones done ({id, title}),
    `revision` higher the newer the answer is, `since` the lowest id a pick can have that wasn't forgotten."""

    def is_in(p: Pick) -> bool:
        return series.get(p.series_id) == p.added_at

    with _cond:
        return {
            "revision": _revision,
            "since": STARTED,
            "picks": [p.info() for p in _picks.values() if is_in(p)],
            "matched": [{"id": p.id, "title": p.title} for p in _matched if is_in(p)],
        }


def _is_current(pick: Pick) -> bool:
    with _cond:
        return _picks.get(pick.series_id) is pick


def _take() -> Pick:
    """The next pick that waits, as soon as there is one."""
    with _cond:
        while True:
            for p in _picks.values():
                if p.state == "waiting":
                    p.state = "matching"
                    _changed()
                    return p
            _cond.wait()


def _handle(pick: Pick) -> None:
    with busy:
        # an import may have cleared it while this waited
        error = pick.context.run(_match, pick) if _is_current(pick) else ""
        with _cond:
            if pick.title:
                _matched.append(pick)
                _changed()
            if _picks.get(pick.series_id) is not pick:
                return
            if error:
                pick.state, pick.error = "failed", error
            else:
                del _picks[pick.series_id]
            _changed()


def _match(pick: Pick) -> str:
    """Match the pick's series (then it has a `title`). Why it failed, or "" (also when there was nothing to do any
    more)."""
    from app.api.edit import keep_poster_files

    with SessionLocal() as db:

        def still_wanted(db: Session, series: Series) -> bool:
            if series.added_at != pick.added_at or not _is_current(pick):
                return False
            keep_poster_files(db, series)  # now, not before the network: automatic matching may have made one since
            return True

        try:
            s = db.get(Series, pick.series_id)
            if s is None or s.added_at != pick.added_at or s.match_status == "ignored":
                return ""
            if not service.manual_match(db, s, pick.provider, pick.provider_id, still_wanted=still_wanted):
                db.rollback()
                return ""
            db.commit()
        except service.http.ProviderError as e:
            db.rollback()
            return t("Provider unavailable: {error}", error=e)
        except ValueError as e:  # e.g. the source was switched off meanwhile
            db.rollback()
            return str(e)
        except Exception:
            db.rollback()
            log.exception("Matching series %s with %s %s failed", pick.series_id, pick.provider, pick.provider_id)
            return t("Something went wrong. MangaVibe's log says what.")
        title = s.title_english or s.title_romaji
        pick.title = title or s.folder_name
        activity.log(
            "metadata.matched",
            s.folder_name,
            target=("series", s.id),
            details={"provider": pick.provider, "id": pick.provider_id, "url": None, "title": title},
        )
    return ""


def _run() -> None:
    while True:
        pick = _take()
        try:
            _handle(pick)
        except Exception:  # the thread goes on with the next one
            log.exception("The pick for series %s failed", pick.series_id)
            forget(pick.series_id)


def start() -> None:
    threading.Thread(target=_run, daemon=True, name="metadata-picks").start()
