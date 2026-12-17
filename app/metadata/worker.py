"""Background metadata worker: one thread, a queue, retries when providers are down."""

import logging
import queue
import threading
import time
from datetime import datetime, timedelta, UTC

from app.db import SessionLocal, get_setting
from app.metadata import service
from app.models import Series

log = logging.getLogger("mangavibe.metadata")

RETRY_MINUTES = 30
REFRESH_DAYS = 7

_q: "queue.Queue[tuple[str, int]]" = queue.Queue()
_pending: set[tuple[str, int]] = set()
_lock = threading.Lock()
status = {
    "queued": 0,
    "current": None,
    "done": 0,
    "matched": 0,
    "failed": 0,
    "providers_down_until": None,
    # the current run of work (e.g. 2000 new series), for a progress bar: series handled
    # since the queue was last empty, and when that run started (unix time)
    "batch_done": 0,
    "batch_started": None,
}


def enqueue(kind: str, series_id: int) -> None:
    with _lock:
        if (kind, series_id) in _pending:
            return
        _pending.add((kind, series_id))
        if status["current"] is None and _q.empty():  # idle: a new run starts
            status["batch_done"], status["batch_started"] = 0, time.time()
    _q.put((kind, series_id))
    status["queued"] = _q.qsize()


def enqueue_unmatched() -> None:
    """Queue every series that was never matched (called after scans and on startup)."""
    with SessionLocal() as db:
        if not get_setting(db, "auto_match", True):
            return
        ids = [
            sid
            for (sid,) in db.query(Series.id).filter(Series.match_status == "unmatched", Series.missing_since.is_(None))
        ]
    for sid in ids:
        enqueue("match", sid)
    if ids:
        log.info("Queued %d series for metadata matching", len(ids))


def enqueue_stale_releasing() -> None:
    cutoff = datetime.now(UTC) - timedelta(days=REFRESH_DAYS)
    with SessionLocal() as db:
        rows = (
            db.query(Series.id, Series.matched_at)
            .filter(Series.publication_status == "RELEASING", Series.metadata_source.is_not(None))
            .all()
        )
    for sid, at in rows:
        if at is None or (at if at.tzinfo else at.replace(tzinfo=UTC)) < cutoff:
            enqueue("refresh", sid)


def _run() -> None:
    service.http.run_in_background()  # the owner's own searches and matches go first
    while True:
        kind, sid = _q.get()
        with _lock:
            _pending.discard((kind, sid))
            generation = _generation
        status["queued"] = _q.qsize()
        if _handle(kind, sid, generation) == "down":
            _pause(kind, sid)


busy = threading.Lock()  # held while a job runs; an import (app/backup.py) waits for it
# bumped by clear(): a job taken from the queue before it (and waiting for `busy` while an import ran)
# holds an id of the old database, so it's dropped
_generation = 0


def clear() -> None:
    """Forget everything queued (an import replaced the database: the ids point at other series)."""
    global _generation
    with _lock:
        _generation += 1
        while True:
            try:
                _q.get_nowait()
            except queue.Empty:
                break
        _pending.clear()
    status["queued"] = 0


def _handle(kind: str, sid: int, generation: int | None = None) -> str | None:
    """Do one queued job. "down" when no provider could be reached."""
    with busy:
        if generation is not None and generation != _generation:
            return None  # queued before an import: the id now means another series
        return _handle_now(kind, sid)


def _handle_now(kind: str, sid: int) -> str | None:
    db = SessionLocal()
    try:
        s = db.get(Series, sid)
        if s is None:
            return None
        status["current"] = s.folder_name
        if kind == "match":
            if s.match_status != "unmatched":
                return None  # matched by hand meanwhile, or ignored
            ok = service.auto_match(db, s)
            status["matched" if ok else "failed"] += 1
        elif kind == "refresh":
            service.refresh(db, s)
        elif kind == "upgrade":
            service.upgrade_to_primary(db, s)
        elif kind == "editions":
            service.fill_editions(db, s)
        db.commit()
        status["done"] += 1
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


_resume = threading.Event()  # set to end a pause early (tests)


def _pause(kind: str, sid: int) -> None:
    """No provider answered: put the series back and wait before trying anything again. The worker
    is the only thread doing this work, so while it waits, everything queued meanwhile (e.g. after
    a scan) just stays in the queue, once each, instead of failing and starting pauses of its own."""
    enqueue(kind, sid)
    until = datetime.now(UTC) + timedelta(minutes=RETRY_MINUTES)
    status["providers_down_until"] = until.isoformat()
    log.warning("No metadata provider reachable; retrying in %d minutes", RETRY_MINUTES)
    _resume.wait(RETRY_MINUTES * 60)
    _resume.clear()
    status["providers_down_until"] = None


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
