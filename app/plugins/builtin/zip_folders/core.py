"""Zip folders: which folders can be zipped, the queue they wait in, and zipping new ones by itself. What happens to the
files is in swap.py.
"""

import logging
import os
import threading
import time
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any, NamedTuple

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, aliased

from app.plugins import Context
from app.plugins.sdk import (
    N_,
    Book,
    Library,
    Nn_,
    ScanBusy,
    Series,
    SessionLocal,
    get_setting,
    plugin_series,
    set_setting,
)

from . import swap
from .swap import ID, Stop

log = logging.getLogger("mangavibe.plugin.zip-folders")

QUEUE_KEY, FAILED_KEY, TOTALS_KEY = (
    "zip_folders_queue",  # [book ids] waiting
    "zip_folders_failed",  # {book id: [size, mtime, why, when]}: what couldn't be zipped as it was then
    "zip_folders_totals",  # {"folders", "files"} zipped so far
)
SAVE_SECONDS = 30  # how often these are saved while there's work: with thousands of folders they're big
TRY_AGAIN = 5.0  # seconds until something is tried again after the scanner was busy, or the database failed
TRIES = 3  # a folder that keeps failing on the database
RETRY_AFTER = 24 * 3600  # seconds until "by itself" tries a folder that couldn't be zipped again

BROKE = N_("Something went wrong. MangaVibe's log says what.")


# ---------------------------------------------------------------- what can be zipped


class Row(NamedTuple):
    """A folder that can be zipped."""

    id: int
    series_id: int
    library: int  # the library folder
    path: str
    pages: int
    size: int
    mtime: float
    target: str


def zippable(db: Session, *conditions: ColumnElement[bool]) -> list[Row]:
    """The folders that can be zipped, of the series that match (SQL on Series), by title. From what the scanner
    found, so the drive isn't read."""
    here = [Series.missing_since.is_(None), *plugin_series(db, ID), *conditions]
    good = [Book.missing_since.is_(None), Book.error.is_(None)]
    # by another name: conditions look up the series' library folder in a query of their own (in_library(), a locked
    # library, the plugin off for one), which SQLAlchemy would take for this one
    place = aliased(Library)
    rows = (
        db.query(
            Book.id,
            Book.series_id,
            place.id,
            Book.path,
            Book.page_count,
            Book.file_size,
            Book.mtime,
            Series.folder_path,
            place.root_files,
        )
        .join(Series, Book.series_id == Series.id)
        .join(place, Series.library_id == place.id)
        .filter(Book.format == "folder", *good, *here)
        .order_by(Series.sort_title, Series.id, Book.sort_index, Book.id)
        .all()
    )
    # the folders with another book somewhere in them, by series
    above: dict[int, set[str]] = defaultdict(set)
    with_folders = db.query(Book.series_id).filter(Book.format == "folder", *good)
    for sid, path in db.query(Book.series_id, Book.path).filter(
        Book.missing_since.is_(None), Book.series_id.in_(with_folders)
    ):
        while (path := os.path.dirname(path)) not in above[sid] and path != os.path.dirname(path):
            above[sid].add(path)
    return [
        Row(bid, sid, lib, path, pages, size, mtime, str(swap.target_of(path, own, bool(root_files))))
        for bid, sid, lib, path, pages, size, mtime, own, root_files in rows
        if path not in above[sid]
    ]


def in_library(shelf_id: int) -> ColumnElement[bool]:
    """SQL on Series: it shows in this library, the one it was moved to, else its folder's."""
    folders = select(Library.shelf_id).where(Library.id == Series.library_id).scalar_subquery()
    return func.coalesce(Series.shelf_id, folders) == shelf_id


# ---------------------------------------------------------------- the queue


_lock = threading.RLock()
_queue: dict[int, None] = {}  # book ids, in order, each once
_failed: dict[str, list] = {}  # FAILED_KEY
_blocked: dict[int, tuple[str, float]] = {}  # {library folder: (why it can't be written, when)}
totals = {"folders": 0, "files": 0}  # TOTALS_KEY
state: dict[str, Any] = {
    "thread": None,
    "again": None,  # the ctx to start a new thread with, when one was asked for while the last one was ending
    "cancel": False,
    "stops": 0,  # how often it was stopped: what was being looked up for the queue then isn't wanted any more
    "current": "",  # the folder being zipped
    "done": 0,  # of this run: folders zipped
    "files": 0,  # files fewer
    "failed": 0,
    "later": 0,  # changed since the last scan
    "stuck": 0,  # zipped, but some of their images couldn't be deleted yet
    "total": 0,
    "blocked": "",  # why a library's folders were left out
    "blocked_in": set(),  # those libraries (Library ids)
    "news": False,  # whether something went otherwise than the last time: else there's nothing to tell
}


def running() -> bool:
    return state["thread"] is not None


def waiting() -> set[int]:
    with _lock:
        return set(_queue) if running() else set()


def _save() -> None:
    """Keep the queue and the results. A failure is only logged: the work itself goes on."""
    try:
        with _lock, SessionLocal() as db:
            set_setting(db, QUEUE_KEY, list(_queue))
            set_setting(db, FAILED_KEY, dict(_failed))
            set_setting(db, TOTALS_KEY, dict(totals))
            db.commit()
    except SQLAlchemyError:
        log.exception("Could not save the queue of folders to zip")


def _new_run(total: int = 0) -> None:
    state.update(done=0, files=0, failed=0, later=0, stuck=0, total=total, blocked="", blocked_in=set(), news=False)


def add(ctx: Context, book_ids: Iterable[int], stops: int | None = None) -> int:
    """Queue folders and start. Returns how many weren't queued yet. `stops`: only if it wasn't stopped since."""
    with _lock:
        if stops is not None and stops != state["stops"]:
            return 0
        if not running():
            _new_run(len(_queue))
        new = [i for i in dict.fromkeys(book_ids) if i not in _queue]
        _queue.update(dict.fromkeys(new))
        state["total"] += len(new)
        if _queue:
            start(ctx)
    if new:
        _save()
    return len(new)


def load(ctx: Context) -> None:
    """Go on with what was left at the last stop of the app (on_start)."""
    with _lock:
        _queue.clear()
        _queue.update(dict.fromkeys(get_setting(ctx.db, QUEUE_KEY, []) or []))
        _failed.clear()
        _failed.update(get_setting(ctx.db, FAILED_KEY, {}) or {})
        totals.update({"folders": 0, "files": 0} | (get_setting(ctx.db, TOTALS_KEY, {}) or {}))
        _new_run(len(_queue))
        if _queue or swap.unsettled() or swap.unfinished():
            start(ctx)


def start(ctx: Context) -> None:
    with _lock:
        if running():
            state["again"] = ctx  # it may be past its last look at the queue
            return
        state["cancel"] = False
        state["thread"] = ctx.run_in_thread(_work)


def stop() -> None:
    """Nothing more is zipped; the folder being written is left as it was."""
    with _lock:
        state["cancel"] = True
        state["stops"] += 1
        _queue.clear()
        _seen.clear()
    _save()


def _work(ctx: Context) -> None:
    should_stop = lambda: state["cancel"] or ctx.should_stop()
    saved, settled, tries = time.monotonic(), False, 0
    try:
        while not should_stop():
            with _lock:
                book_id = next(iter(_queue), None)
            try:
                if not settled:
                    swap.recover()
                    _tell_left_alone(ctx)
                    settled = True
                    continue
                if book_id is None:
                    break
                _one(book_id, should_stop)
            except ScanBusy:  # a series is being deleted or read again: this one is still first
                _wait(TRY_AGAIN, should_stop)
                continue
            except Exception as e:  # noqa: BLE001 - mostly the database, busy with a long write elsewhere
                log.warning("Zipping folders failed, trying again: %s: %s", type(e).__name__, e)
                tries += 1
                if tries < TRIES:
                    _wait(TRY_AGAIN, should_stop)
                    continue
                if not settled:  # the interrupted ones keep their notes: the others don't wait for them
                    settled, tries = True, 0
                    continue
                with _lock:
                    state["failed"] += 1
            if should_stop():
                break  # the app is stopping: it's still in the saved queue
            tries = 0
            with _lock:
                if book_id is not None:
                    _queue.pop(book_id, None)
            if time.monotonic() - saved > SAVE_SECONDS:
                saved = time.monotonic()
                _save()
    finally:
        _end(ctx)


def _end(ctx: Context) -> None:
    _save()
    try:
        if not ctx.should_stop():
            _tell(ctx)
    except Exception:
        log.exception("Could not tell how zipping folders went")
    with _lock:
        again, state["again"], state["thread"], state["current"] = state["again"], None, None, ""
        if again is not None and _queue:
            _new_run(len(_queue))
            start(again)


def _wait(seconds: float, should_stop: Stop) -> None:
    until = time.monotonic() + seconds
    while time.monotonic() < until and not should_stop():
        time.sleep(0.1)


def _one(book_id: int, should_stop: Stop) -> None:
    """Zip one queued folder and note how it went. Database errors are the caller's, who tries again."""
    with SessionLocal() as db:
        book = db.get(Book, book_id)
        if book is None:
            return
        library = book.series.library_id
        was = [book.file_size, book.mtime]
        state["current"] = Path(book.path).name
    if library in state["blocked_in"]:
        return
    why, zipped = "", swap.Zipped(0, 0)
    try:
        zipped = swap.zip_book(book_id, should_stop)
    except (ScanBusy, SQLAlchemyError):
        raise
    except swap.Blocked as e:
        log.warning("Folders of library folder %d can't be zipped: %s", library, e)
        state["blocked_in"].add(library)
        state["blocked"] = state["blocked"] or str(e)
        state["news"] |= _blocked.get(library, ("", 0))[0] != str(e)
        _blocked[library] = (str(e), time.time())
        return
    except swap.Later as e:
        log.info("Folder of book %d not zipped now: %s", book_id, e)
        if str(e) == swap.CHANGED:
            state["later"] += 1
        return
    except swap.Skip as e:
        why = str(e)
    except Exception:
        log.exception("Zipping the folder of book %d failed", book_id)
        why = BROKE
    with _lock:
        if why:
            state["failed"] += 1
            state["news"] |= _failed.get(str(book_id), [])[:3] != [*was, why]
            _failed[str(book_id)] = [*was, why, time.time()]
            return
        state.update(done=state["done"] + 1, files=state["files"] + zipped.files, news=True)
        state["stuck"] += bool(zipped.stuck)
        _failed.pop(str(book_id), None)
        _blocked.pop(library, None)
        totals["folders"] += 1
        totals["files"] += zipped.files


def failures(rows: Iterable[Row], since: float = 0) -> dict[int, str]:
    """Why folders couldn't be zipped, for the ones that didn't change since. `since`: only failures after then."""
    out = {}
    with _lock:
        for r in rows:
            f = _failed.get(str(r.id))
            if f and f[:2] == [r.size, r.mtime] and f[3] >= since:
                out[r.id] = f[2]
    return out


def _tell(ctx: Context) -> None:
    """A notification when many were zipped, or some couldn't be (one zipped by hand is seen on the page). Not when it
    went as the last time: "by itself" would say every day that the drive is still full."""
    trouble = state["blocked"] or state["failed"] or state["stuck"]
    if not state["news"] or (state["done"] < 2 and not trouble):
        return
    values = {"n": state["done"], "failed": state["failed"]}
    body = state["blocked"]
    if not body and state["failed"]:
        body = N_("Couldn't be zipped: {failed}. The page says why.")
    elif not body and state["stuck"]:
        body = N_("Some of their images couldn't be deleted yet. MangaVibe tries again by itself.")
    title = (
        Nn_("{n} folder was zipped", "{n} folders were zipped") if state["done"] else N_("No folder could be zipped")
    )
    ctx.notify("library", title, body, "#/p/zip-folders", key="done", values=values)
    ctx.db.commit()


def _tell_left_alone(ctx: Context) -> None:
    """Folders that still have images next to their .cbz, and nobody but the owner can say which to keep."""
    for folder in list(swap.left_alone):
        ctx.notify(
            "problems",
            N_("{name} has both a folder and a .cbz"),
            N_("Zipping it was interrupted, and its files were changed since, so nothing was deleted: {folder}"),
            "#/settings/attention",
            key=f"left:{folder}"[:200],
            values={"name": Path(folder).name, "folder": folder},
        )
        ctx.db.commit()
        swap.left_alone.remove(folder)


# ---------------------------------------------------------------- by itself


_seen: dict[int, tuple[int, float]] = {}  # the folders of the last look: {book id: (size, mtime)}


def look(ctx: Context) -> None:
    """ctx.every()'s job. First what's left over: an interrupted folder whose library is back. Then, with "by itself"
    on, queue the folders that are the same as at the last look, so one that is still being copied in isn't touched.
    One that couldn't be zipped is tried again after a day, and so is a library that couldn't be written: the cause
    may be gone."""
    with _lock:
        stops = state["stops"]
        if not running() and (_queue or swap.unsettled() or swap.unfinished()):
            _new_run(len(_queue))
            start(ctx)
    if not ctx.settings.get("auto"):
        _seen.clear()
        return
    rows = zippable(ctx.db)
    since = time.time() - RETRY_AFTER
    bad = failures(rows, since)
    blocked = {library for library, (_, at) in _blocked.items() if at >= since}
    now = {r.id: (r.size, r.mtime) for r in rows if r.id not in bad and r.library not in blocked}
    with _lock:
        if stops != state["stops"]:
            return  # stopped meanwhile
        here = {str(r.id) for r in rows}
        for gone in [k for k in _failed if k not in here]:
            del _failed[gone]
        ready = [i for i, sign in now.items() if _seen.get(i) == sign]
        _seen.clear()
        _seen.update(now)
    if ready:
        add(ctx, ready, stops)
