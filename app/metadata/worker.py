"""Background metadata worker: one thread, a queue, retries when providers are down."""

import logging
import queue
import threading
import time
from collections.abc import Iterable
from datetime import timedelta
from itertools import groupby
from typing import Literal

from sqlalchemy import ColumnElement
from sqlalchemy.orm import selectinload

from app.db import SessionLocal, get_setting, set_setting
from app.metadata import service
from app.models import Series, SeriesSource
from app.times import aware, now

log = logging.getLogger("mangavibe.metadata")

MATCHED = ("auto", "manual")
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


# ---- the queue outlives a restart, e.g. an update in the middle of a Search again of thousands of series ----
QUEUE_KEY = "metadata_queue"  # the setting: {"jobs": [[kind, [series ids]]], "done", "seconds"}, or null
SAVE_SECONDS = 30  # how often it's saved while there's work; what was done since then is only asked for once more
_saving = threading.Lock()  # one after another, so an older state never replaces a newer one
_saved_at = 0.0
_is_saved = False  # whether there's something in the setting


def _left() -> dict | None:
    """What's still to do, with how far the progress bar is; None when that's nothing. Automatic matching is only in it
    for the bar: every start queues that by itself, unless the owner turned it off meanwhile. So are upgrades, editions
    and refreshes, which aren't in it at all."""
    with _lock:
        with _q.mutex:
            waiting = list(_q.queue)
        # _pending: one just taken from the queue, that isn't in _working yet
        # not the one clear() found being worked on: it's finished, but it isn't wanted any more
        jobs: list[tuple[str, int]] = [_working] if _working and _working is not _dropped else []
        jobs += [*waiting, *sorted(_pending), *sorted(_put_off)]
        # one the owner's Search again found waiting as a "match" job is theirs
        jobs = [(SEARCH_AGAIN, sid) if kind == "match" and sid in _asked else (kind, sid) for kind, sid in jobs]
        kept = [j for j in dict.fromkeys(jobs) if j[0].partition(":")[0] in (SEARCH_AGAIN, LOOK_UP)]
        matching = any(kind == "match" for kind, _ in jobs)
        done, started = status["batch_done"], status["batch_started"] or time.time()
    if not kept and not matching:
        return None
    runs = [[kind, [sid for _, sid in same]] for kind, same in groupby(kept, key=lambda j: j[0])]
    return {"jobs": runs, "done": done, "seconds": round(time.time() - started)}


def save_queue(generation: int | None = None) -> None:
    """Keep what's still to do for the next start. A failure is only logged: the work itself goes on. `generation`: only
    if nothing was cleared since that one (an import: the ids mean other series now)."""
    global _saved_at, _is_saved
    with _saving:
        if generation is not None and generation != _generation:
            return
        _saved_at = time.monotonic()
        left = _left()
        if left is None and not _is_saved:
            return
        try:
            with SessionLocal() as db:
                set_setting(db, QUEUE_KEY, left)
                db.commit()
            _is_saved = left is not None
        except Exception:
            log.exception("Could not save the metadata queue")


def _save_now_and_then(generation: int) -> None:
    if _q.empty() or time.monotonic() - _saved_at >= SAVE_SECONDS:
        with busy:  # not into a database that's just being replaced (an import)
            save_queue(generation)


def restore_queue() -> None:
    """Go on with what the last run had left, and with automatic matching. Called before the worker starts."""
    done, seconds = _restore()
    enqueue_unmatched()
    if done and not _q.empty():  # the progress bar goes on where it was; the time the app was off doesn't count
        status["batch_done"], status["batch_started"] = done, time.time() - seconds


def _restore() -> tuple[int, float]:
    """Queue the saved jobs. (how many the last run had done, in how many seconds)"""
    global _is_saved
    with SessionLocal() as db:
        left = get_setting(db, QUEUE_KEY)
    if not left:
        return 0, 0
    _is_saved = True
    try:
        jobs = [(str(kind), int(sid)) for kind, ids in left["jobs"] for sid in ids]
        done, seconds = int(left["done"]), float(left["seconds"])
    except (KeyError, TypeError, ValueError):
        log.warning("The saved metadata queue can't be read, so it's left out")
        return 0, 0
    for kind, sid in jobs:
        enqueue(kind, sid)
    if jobs:
        log.info("Going on with the metadata of %d series from before the restart", len(jobs))
    return done, seconds


def enqueue_unmatched() -> None:
    """Queue every series that was never matched (called after scans and on startup), but not those whose
    library uses no metadata source."""
    with SessionLocal() as db:
        if not get_setting(db, "auto_match", True):
            return
        rows = db.query(Series).filter(Series.match_status == "unmatched", Series.missing_since.is_(None))
        _held = service.keep_loaded(db)
        ids = [s.id for s in rows if service.uses(db, s)]
    with _lock:
        _logged.clear()
        if not _pending and _working is None:  # no Search again under way: what the last one said is old
            status["refused"] = []
        # a Search again in all sources does the same for them
        waiting = {sid for kind, sid in _pending | _put_off if kind == SEARCH_AGAIN}
    ids = [sid for sid in ids if sid not in waiting]
    for sid in ids:
        enqueue("match", sid)
    if ids:
        log.info("Queued %d series for metadata matching", len(ids))


SEARCH_AGAIN = "search-again"  # the job's kind; in some sources only: "search-again:<provider id>,<another>"
LOOK_UP = "look-up"  # the same for a series that has a match, which it keeps; also "look-up:<provider id>,<another>"

# the series of a Search again: without a match; those and the matched ones a source gave nothing for yet; all
Which = Literal["unmatched", "missing", "all"]


def _ids(text: str) -> frozenset[str] | None:
    return frozenset(text.split(",")) if text else None


def _picked(kind: str) -> frozenset[str] | None:
    """The ids of the sources a job names; None when it's for all of them."""
    return _ids(kind.partition(":")[2].partition("/")[0])


def _adding(kind: str) -> frozenset[str] | None:
    """The ids of the sources that add to a match a search finds, None for all: the ones it searches, unless it's one
    for later (_for_later())."""
    ids, later, add = kind.partition(":")[2].partition("/")
    return _ids(add if later else ids)


def _for_later(kind: str, down: str) -> str:
    """The search to do later for the sources that were `down` (ids, with commas) in this one. The others had no match,
    so they aren't searched again, but they still add to one: "search-again:<down>/<all it was for; none: every one>".
    A single job, so the sources are tried in the owner's order."""
    return f"{SEARCH_AGAIN}:{down}/{','.join(sorted(_adding(kind) or ()))}"


class SourceNotUsed(Exception):
    """There are such series, but none of their libraries uses the source(s) asked for."""


def enqueue_search_again(
    only: frozenset[str] | None = None,
    conditions: Iterable[ColumnElement[bool]] = (),
    which: Which = "unmatched",
) -> tuple[int, int, int]:
    """Queue every series without a match, also those searched before without a confident one (the owner
    asked, #626: whatever "Find metadata automatically" says). They keep their status until they're searched,
    so they stay in Needs attention, also when the app restarts midway. `only`: search just these sources,
    else all of them in their order. `conditions` (SQL, on Series): only these series, e.g. one library's.
    A series whose library uses none of the sources is left out; SourceNotUsed when that leaves none.
    `which`: "missing" and "all" take matched series too. They keep their match, the sources only add to it.
    Returns (queued now, waiting in the queue already, left out as the sources in `only` can only be added to them by
    hand)."""
    generation = _generation  # an import from here on: the ids are another database's
    picked = ":" + ",".join(sorted(only)) if only else ""
    statuses = service.SEARCHABLE if which == "unmatched" else (*service.SEARCHABLE, *MATCHED)
    with SessionLocal() as db:
        query = (
            db.query(Series)
            .filter(Series.match_status.in_(statuses), Series.missing_since.is_(None), *conditions)
            .order_by(Series.id)
        )
        if which != "unmatched":  # for can_look_up(); not what each source gave, which is a lot
            ids_only = selectinload(Series.source_rows).load_only(SeriesSource.source, SeriesSource.item_id)
            query = query.options(ids_only, selectinload(Series.external_ids))
        _held = service.keep_loaded(db)
        found = query.all()
        used = [s for s in found if service.uses(db, s, only)]
        rows = [
            (s.id, s.match_status, (LOOK_UP if s.match_status in MATCHED else SEARCH_AGAIN) + picked)
            for s in used
            if s.match_status not in MATCHED or service.can_look_up(db, s, only, which == "missing")
        ]
        taken = {sid for sid, _, _ in rows}
        by_hand = sum(s.id not in taken and service.only_by_hand(db, s, only) for s in used) if only else 0
    if found and not used:
        raise SourceNotUsed()
    with _lock:
        waiting = _pending | _put_off | ({_working} if _working else set())
        # here, not as each job is queued: a refusal takes no time, so the first ones are done before the last
        # is queued. Also while other work is running: the owner may have changed the setting it was about
        status["refused"] = []
        _logged.clear()
        if not only:
            _asked.update(sid for sid, _, _ in rows if ("match", sid) in waiting)
    # a "match" job searches an unmatched series in all sources just the same (a failed one it would skip)
    jobs = [
        (kind, sid)
        for sid, match_status, kind in rows
        if (kind, sid) not in waiting and not (not only and match_status == "unmatched" and ("match", sid) in waiting)
    ]
    for kind, sid in jobs:
        enqueue(kind, sid, generation)
    if jobs:
        log.info("Queued %d series to search their metadata again", len(jobs))
    if rows:
        save_queue(generation)
    return len(jobs), len(rows) - len(jobs), by_hand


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
        if result and result.startswith("down:"):
            _put_off_job(kind, sid, generation, result.partition(":")[2])
        elif result and result.startswith("later:"):
            for pid in result.partition(":")[2].split(","):
                _put_off_job(f"{LOOK_UP}:{pid}", sid, generation)
        elif result and result.startswith("search-later:"):
            down = result.partition(":")[2]
            _put_off_job(_for_later(kind, down), sid, generation, down)
        elif result == "down":
            _pause(kind, sid, generation)
        _save_now_and_then(generation)


busy = threading.Lock()  # held while a job runs; an import (app/backup.py) waits for it
# bumped by clear(): a job taken from the queue before it is dropped if it hasn't begun (it waited for `busy`
# while an import ran, so it holds an id of the old database), and isn't put back when no source answered
_generation = 0
_dropped: tuple[str, int] | None = None  # the job (this very tuple) that was being worked on then


def stop() -> int:
    """The owner stops the work: nothing queued or put off is done, and a pause ends. The series being worked on
    is finished, so nothing is left half written. The series keep their status; what queues them (a scan, Search
    again) can do so again. Returns how many jobs were dropped."""
    dropped = clear()
    save_queue()  # not again after a restart either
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
    global _generation, _dropped
    with _saving, _lock:  # a save under way is done first: an import then takes out what it wrote
        _generation += 1
        _dropped = _working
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
            asked = kind.partition(":")[0] in (SEARCH_AGAIN, LOOK_UP) or sid in _asked
            if asked and reason not in told and len(told) < MAX_REASONS:
                status["refused"] = [*told, reason]


def _handle(kind: str, sid: int, generation: int | None = None) -> str | None:
    """Do one queued job. "down" when no provider could be reached, "down:<provider ids>" when it was ones that the
    job can't do without; "later:<provider ids>" when it's done, but for these sources;
    "search-later:<provider ids>" the same for a series that has no match yet."""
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
    later: list[str] = []
    down: list[str] = []
    unmatched = False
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
            search = _picked(kind)
            if s.match_status not in service.SEARCHABLE or s.missing_since is not None:
                return None  # matched meanwhile, ignored, or its folder went missing
            if search and not any(service.provider(pid) for pid in search):
                return None  # the sources were switched off meanwhile
            ok = service.auto_match(db, s, _adding(kind), refused, down, search)
            if ok is not None:
                unmatched = not ok
                later = sorted(set(down))  # the owner asked for these, so they're asked later
                status["matched" if ok else "failed"] += 1
        elif kind.partition(":")[0] == LOOK_UP:
            only = _picked(kind)
            if s.match_status not in MATCHED or s.missing_since is not None:
                return None  # unmatched or ignored meanwhile, or its folder went missing
            if not service.uses(db, s, only) or not service.can_look_up(db, s, only):
                return None  # a source was switched off or taken away meanwhile
            later = service.look_up(db, s, only, refused)
        elif kind == "refresh":
            service.refresh(db, s)
        elif kind == "upgrade":
            service.upgrade_to_primary(db, s)
        elif kind == "editions":
            service.fill_editions(db, s)
        db.commit()
        status["done"] += 1
        if later:
            return ("search-later:" if unmatched else "later:") + ",".join(later)
    except service.AllProvidersRefused:
        db.rollback()  # the series keeps its status; the next scan or Search again asks once more
    except service.AllProvidersDown:
        db.rollback()
        return "down:" + ",".join(sorted(set(down))) if _picked(kind) and down else "down"
    except service.SourceDown as e:
        db.rollback()
        return f"down:{e.pid}"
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
    save_queue(generation)  # it's a long wait
    log.warning("No metadata provider reachable; retrying in %d minutes", RETRY_MINUTES)
    _resume.wait(RETRY_MINUTES * 60)
    status["providers_down_until"] = None


# searches in picked sources that couldn't be reached: they wait here, not in the queue, so the rest goes on
_put_off: set[tuple[str, int]] = set()


def _put_off_job(kind: str, sid: int, generation: int, source: str | None = None) -> None:
    """The source of this search (`source`, or several with commas; else the ones the kind names) is down: try it
    again later. The other sources may well answer, so this isn't a pause. The first one put off starts the wait
    for all of them."""
    with _lock:
        if generation != _generation:
            return  # stopped, or an import came in between: the id means another series now
        _put_off.add((kind, sid))
        before = status["put_off"]["sources"] if status["put_off"] else []
        sources = sorted({*before, *(_ids(source or "") or _picked(kind) or ())})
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
        rows = db.query(Series).filter(
            Series.editions.is_(None), Series.has_external_id("mangaupdates"), Series.missing_since.is_(None)
        )
        _held = service.keep_loaded(db)
        # not those of a library that doesn't use MangaUpdates: nothing is asked for them, at every start again
        ids = [s.id for s in rows if service.uses(db, s, frozenset({"mangaupdates"}))]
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
    restore_queue()
    threading.Thread(target=_run, daemon=True, name="metadata").start()
    threading.Thread(target=_periodic, daemon=True, name="metadata-periodic").start()
    enqueue_upgrades()
    enqueue_missing_editions()
