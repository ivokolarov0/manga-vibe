"""Background metadata worker: one thread, a queue, retries when providers are down."""

import logging
import queue
import threading
import time
from collections.abc import Iterable
from datetime import timedelta

from sqlalchemy import ColumnElement

from app.db import SessionLocal, get_setting
from app.metadata import service
from app.models import Series
from app.times import aware, now

log = logging.getLogger("mangavibe.metadata")

RETRY_MINUTES = 30
REFRESH_DAYS = 7

_q: "queue.Queue[tuple[str, int]]" = queue.Queue()
_pending: set[tuple[str, int]] = set()
_working: tuple[str, int] | None = None  # the job taken from the queue, until it's done
_lock = threading.Lock()
status = {
    "queued": 0,
    "current": None,
    "done": 0,
    "matched": 0,
    "failed": 0,
    "providers_down_until": None,
    # searches in one source that's down (_put_off): {"sources": [provider ids], "until": when they're tried again}
    "put_off": None,
    # why sources didn't want to do the owner's last Search again (http.SearchRefused), each reason once
    "refused": [],
    # the current run of work (e.g. 2000 new series), for a progress bar: series handled
    # since the queue was last empty, and when that run started (unix time)
    "batch_done": 0,
    "batch_started": None,
}
MAX_REASONS = 3  # the most of status["refused"]: a plugin may word it differently for each series
# series a Search again found waiting as a "match" job already: that job's refusals are told to the owner too
_asked: set[int] = set()
_logged: set[str] = set()  # the reasons logged since the last scan or Search again


def enqueue(kind: str, series_id: int, generation: int | None = None) -> None:
    """Queue a job, once. `generation`: only if nothing was cleared (see clear()) since that one."""
    with _lock:
        if generation is not None and generation != _generation:
            return
        if (kind, series_id) in _pending:
            return
        _pending.add((kind, series_id))
        if status["current"] is None and _q.empty():  # idle: a new run starts
            status["batch_done"], status["batch_started"] = 0, time.time()
        _q.put((kind, series_id))
        status["queued"] = _q.qsize()


def enqueue_unmatched() -> None:
    """Queue every series that was never matched (called after scans and on startup), but not those whose
    library uses no metadata source."""
    with SessionLocal() as db:
        if not get_setting(db, "auto_match", True):
            return
        rows = db.query(Series).filter(Series.match_status == "unmatched", Series.missing_since.is_(None))
        ids = [s.id for s in rows if service.uses(db, s)]
    with _lock:
        _logged.clear()
        if not _pending and _working is None:  # no Search again under way: what the last one said is old
            status["refused"] = []
    for sid in ids:
        enqueue("match", sid)
    if ids:
        log.info("Queued %d series for metadata matching", len(ids))


SEARCH_AGAIN = "search-again"  # the job's kind; with one source only: "search-again:<provider id>"


class SourceNotUsed(Exception):
    """There are series without a match, but none of their libraries uses the source(s) asked for."""


def enqueue_search_again(
    provider: str | None = None, conditions: Iterable[ColumnElement[bool]] = ()
) -> tuple[int, int]:
    """Queue every series without a match, also those searched before without a confident one (the owner
    asked, #626: whatever "Find metadata automatically" says). They keep their status until they're searched,
    so they stay in Needs attention, also when the app restarts midway. `provider`: search only this source,
    else all of them in their order. `conditions` (SQL, on Series): only these series, e.g. one library's.
    A series whose library doesn't use the source is left out; SourceNotUsed when that leaves none.
    Returns (queued now, waiting in the queue already)."""
    kind = f"{SEARCH_AGAIN}:{provider}" if provider else SEARCH_AGAIN
    with SessionLocal() as db:
        found = (
            db.query(Series)
            .filter(Series.match_status.in_(service.SEARCHABLE), Series.missing_since.is_(None), *conditions)
            .order_by(Series.id)
            .all()
        )
        rows = [(s.id, s.match_status) for s in found if service.uses(db, s, provider)]
    if found and not rows:
        raise SourceNotUsed()
    with _lock:
        waiting = _pending | _put_off | ({_working} if _working else set())
        # here, not as each job is queued: a refusal takes no time, so the first ones are done before the last
        # is queued. Also while other work is running: the owner may have changed the setting it was about
        status["refused"] = []
        _logged.clear()
        if provider is None:
            _asked.update(sid for sid, _ in rows if ("match", sid) in waiting)
    # a "match" job searches an unmatched series in all sources just the same (a failed one it would skip)
    ids = [
        sid
        for sid, match_status in rows
        if (kind, sid) not in waiting
        and not (provider is None and match_status == "unmatched" and ("match", sid) in waiting)
    ]
    for sid in ids:
        enqueue(kind, sid)
    if ids:
        log.info("Queued %d series to search their metadata again", len(ids))
    return len(ids), len(rows) - len(ids)


def enqueue_stale_releasing() -> None:
    cutoff = now() - timedelta(days=REFRESH_DAYS)
    with SessionLocal() as db:
        rows = (
            db.query(Series.id, Series.matched_at)
            .filter(Series.publication_status == "RELEASING", Series.metadata_source.is_not(None))
            .all()
        )
    for sid, at in rows:
        if at is None or aware(at) < cutoff:
            enqueue("refresh", sid)


def _run() -> None:
    global _working
    service.http.run_in_background()  # the owner's own searches and matches go first
    while True:
        kind, sid = _q.get()
        with _lock:
            _pending.discard((kind, sid))
            _working = (kind, sid)
            generation = _generation
        status["queued"] = _q.qsize()
        result = _handle(kind, sid, generation)
        with _lock:
            _working = None
        if result == "down":
            if kind.startswith(f"{SEARCH_AGAIN}:"):
                _put_off_job(kind, sid, generation)
            else:
                _pause(kind, sid, generation)


busy = threading.Lock()  # held while a job runs; an import (app/backup.py) waits for it
# bumped by clear(): a job taken from the queue before it is dropped if it hasn't begun (it waited for `busy`
# while an import ran, so it holds an id of the old database), and isn't put back when no source answered
_generation = 0


def stop() -> int:
    """The owner stops the work: nothing queued or put off is done, and a pause ends. The series being worked on
    is finished, so nothing is left half written. The series keep their status; what queues them (a scan, Search
    again) can do so again. Returns how many jobs were dropped."""
    dropped = clear()
    with _lock:
        if status["providers_down_until"]:
            status["providers_down_until"] = None
            _resume.set()
    if dropped:
        log.info("Metadata work stopped: %d jobs dropped", dropped)
    return dropped


def clear() -> int:
    """Forget everything queued (an import replaced the database: the ids point at other series; or stop()).
    Returns how many jobs that were."""
    global _generation
    with _lock:
        _generation += 1
        dropped = len(_pending | _put_off)
        while True:
            try:
                _q.get_nowait()
            except queue.Empty:
                break
        _pending.clear()
        _put_off.clear()
        status["put_off"] = None
        status["refused"] = []
        _asked.clear()
        status["queued"] = 0
    return dropped


def _note_refused(kind: str, sid: int, reasons: list[str]) -> None:
    """Log why sources didn't want this search, once each, and tell the owner if they asked for it."""
    with _lock:
        for reason in dict.fromkeys(reasons):
            if reason not in _logged:
                _logged.add(reason)
                log.warning("A metadata source didn't search: %s", reason)
            told = status["refused"]
            asked = kind.partition(":")[0] == SEARCH_AGAIN or sid in _asked
            if asked and reason not in told and len(told) < MAX_REASONS:
                status["refused"] = [*told, reason]


def _handle(kind: str, sid: int, generation: int | None = None) -> str | None:
    """Do one queued job. "down" when no provider could be reached."""
    with busy:
        if generation is not None and generation != _generation:
            return None  # stopped, or queued before an import: the id now means another series
        return _handle_now(kind, sid)


def _handle_now(kind: str, sid: int) -> str | None:
    refused: list[str] = []
    result = _do(kind, sid, refused)
    if refused:
        _note_refused(kind, sid, refused)
    if kind == "match" and result != "down":  # one that's down is put back, and still asked for
        with _lock:
            _asked.discard(sid)
    return result


def _do(kind: str, sid: int, refused: list[str]) -> str | None:
    """_handle_now()'s work; `refused` gets the reasons of the sources that didn't want to search."""
    db = SessionLocal()
    try:
        s = db.get(Series, sid)
        if s is None:
            return None
        status["current"] = s.folder_name
        if kind == "match":
            if s.match_status != "unmatched":
                return None  # matched by hand meanwhile, or ignored
            ok = service.auto_match(db, s, refused=refused)
            if ok is not None:
                status["matched" if ok else "failed"] += 1
        elif kind.partition(":")[0] == SEARCH_AGAIN:
            only = kind.partition(":")[2] or None
            if s.match_status not in service.SEARCHABLE or s.missing_since is not None:
                return None  # matched meanwhile, ignored, or its folder went missing
            if only and service.provider(only) is None:
                return None  # the source was switched off meanwhile
            ok = service.auto_match(db, s, only, refused)
            if ok is not None:
                status["matched" if ok else "failed"] += 1
        elif kind == "refresh":
            service.refresh(db, s)
        elif kind == "upgrade":
            service.upgrade_to_primary(db, s)
        elif kind == "editions":
            service.fill_editions(db, s)
        db.commit()
        status["done"] += 1
    except service.AllProvidersRefused:
        db.rollback()  # the series keeps its status; the next scan or Search again asks once more
    except service.AllProvidersDown:
        db.rollback()
        return "down"
    except service.http.ProviderError as e:
        db.rollback()  # refresh/upgrade while the provider is down: the next cycle tries again
        log.warning("Metadata %s for series %s skipped: %s", kind, sid, e)
    except Exception:
        db.rollback()
        log.exception("Metadata %s failed for series %s", kind, sid)
    finally:
        db.close()
        status["batch_done"] += 1
        status["current"] = None
    return None


_resume = threading.Event()  # set to end a pause early (stop())


def _pause(kind: str, sid: int, generation: int | None = None) -> None:
    """No provider answered: put the series back and wait before trying anything again. The worker
    is the only thread doing this work, so while it waits, everything queued meanwhile (e.g. after
    a scan) just stays in the queue, once each, instead of failing and starting pauses of its own."""
    with _lock:
        if generation is not None and generation != _generation:
            return  # stopped (or an import) while it was searched
        _resume.clear()
        status["providers_down_until"] = (now() + timedelta(minutes=RETRY_MINUTES)).isoformat()
    enqueue(kind, sid, generation)
    log.warning("No metadata provider reachable; retrying in %d minutes", RETRY_MINUTES)
    _resume.wait(RETRY_MINUTES * 60)
    status["providers_down_until"] = None


# searches in one source that couldn't be reached: they wait here, not in the queue, so the rest goes on
_put_off: set[tuple[str, int]] = set()


def _put_off_job(kind: str, sid: int, generation: int) -> None:
    """The one source of this search is down: try it again later. The other sources may well answer, so
    this isn't a pause. The first one put off starts the wait for all of them."""
    with _lock:
        if generation != _generation:
            return  # stopped, or an import came in between: the id means another series now
        _put_off.add((kind, sid))
        sources = sorted({k.partition(":")[2] for k, _ in _put_off})
        if status["put_off"]:
            status["put_off"] = {**status["put_off"], "sources": sources}
            return
        until = now() + timedelta(minutes=RETRY_MINUTES)
        status["put_off"] = {"sources": sources, "until": until.isoformat()}
    log.warning("%s not reachable; its searches are tried again in %d minutes", ", ".join(sources), RETRY_MINUTES)
    timer = threading.Timer(RETRY_MINUTES * 60, _take_up, (generation,))
    timer.daemon = True
    timer.start()


def _take_up(generation: int) -> None:
    """Queue the searches that were put off."""
    with _lock:
        if generation != _generation:
            return  # forgotten by clear(); newer ones have a wait of their own
        jobs = sorted(_put_off)
        _put_off.clear()
        status["put_off"] = None
    for kind, sid in jobs:
        enqueue(kind, sid)


def enqueue_upgrades() -> None:
    with SessionLocal() as db:
        rows = db.query(Series.id, Series.metadata_source).filter(Series.match_status == "auto").all()
    for sid, src in rows:
        if src and src.get("retry_primary"):
            enqueue("upgrade", sid)


def enqueue_missing_editions() -> None:
    """Matched series without the MangaUpdates editions list (matched before it was stored)."""
    with SessionLocal() as db:
        ids = [
            sid
            for (sid,) in db.query(Series.id).filter(
                Series.editions.is_(None), Series.has_external_id("mangaupdates"), Series.missing_since.is_(None)
            )
        ]
    for sid in ids:
        enqueue("editions", sid)


def _periodic() -> None:
    """Every 6 hours: refresh stale RELEASING series, retry AniList for fallback matches."""
    while True:
        time.sleep(6 * 3600)
        try:
            enqueue_stale_releasing()
            enqueue_upgrades()
        except Exception:
            log.exception("Scheduled metadata refresh failed")


def start() -> None:
    threading.Thread(target=_run, daemon=True, name="metadata").start()
    threading.Thread(target=_periodic, daemon=True, name="metadata-periodic").start()
    enqueue_unmatched()
    enqueue_upgrades()
    enqueue_missing_editions()
