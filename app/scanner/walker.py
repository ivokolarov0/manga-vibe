"""Library scanner: finds series and books, updates the database incrementally."""

import logging
import os
import threading
import time
from bisect import bisect_left
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from app import activity, images
from app.api.common import book_numbers, numbering
from app.db import SessionLocal
from app.i18n import N_
from app.models import Book, Library, PluginPage, Series
from app.plugins import manager as plugins
from app.scanner import archives
from app.scanner.parser import Parsed, natural_key, order_parsed, parse
from app.times import aware, now

log = logging.getLogger("mangavibe.scan")

# Synology/Windows/macOS housekeeping folders that must never become books
SKIP_DIRS = {"@eaDir", "#recycle", "#snapshot", "__MACOSX", ".AppleDouble", "@Recycle"}
KEEP_MISSING_DAYS = 30

# library_id is set when only one library is scanned, None for a full scan
status = {
    "running": False,
    "waiting": False,  # a scan starts after what holds the scanner now (scan_when_free)
    "waiting_ids": [],  # …of these library folders
    "library_id": None,
    "library": None,
    "scanning_id": None,  # the folder being read now, in a full scan too (`library` is its name)
    "current": None,
    "done": 0,
    "total": 0,
    "started_at": None,
    "finished_at": None,
    "new_books": 0,
    "errors": 0,
    # what the last scan changed, for the activity log (the series and books found, re-read, gone)
    "new_series": 0,
    "changed_books": 0,
    "missing_series": 0,
    "missing_books": 0,
}
CHANGE_COUNTS = ("new_series", "new_books", "changed_books", "missing_series", "missing_books")
# Held while the files and books of a series are read or changed: by a scan, a delete, a rescan, Optimize.
# A full scan lets it go between two series when someone waits for it (ahead_of_scan, _give_way)
_lock = threading.Lock()
_full_scan = threading.Lock()  # held by scan_all from start to end, those pauses too. Taken before _lock
_asking = 0  # how many wait in ahead_of_scan() now
_asked = threading.Condition()  # held while _asking changes
_shut = False  # no_scan() has the scanner: the database is being replaced
_replaced = 0  # how often that happened: a series id from before may be another series now
# how long a delete or rescan waits for the series that is being read (a proxy gives up on a request after 60)
WAIT_SECONDS = 50.0
_waiting: set[int] = set()  # the library folders scan_when_free() scans next
_waiting_lock = threading.Lock()  # held while _waiting and status["waiting"] change together
# What a scan added, for on_books_added (#395): the new books of series that were here before, and the books of
# new series in libraries that had series before (a new library's first scan is no news). A series' books wait
# in `_pending` [(Book, is_new_series)] until that series is saved (_keep_news), then are `_added` as plain ids
# [(book id, series id, is_new_series)]; a series rolled back drops them (_drop_news). `_settled_libs`: the
# libraries that had series when the scan started. Only one scan uses them at a time (_lock); a rescan in a full
# scan's pause puts that scan's back (_own_news).
_pending: list[tuple[Book, bool]] = []
_added: list[tuple[int, int, bool]] = []
_settled_libs: set[int] = set()


def _start_news(db: Session) -> None:
    _pending.clear()
    _added.clear()
    _settled_libs.clear()
    _settled_libs.update(lid for (lid,) in db.query(Series.library_id).distinct())


def _keep_news() -> None:
    """The series just committed: its new books are news."""
    _added.extend((b.id, b.series_id, new) for b, new in _pending if b.id is not None)
    _pending.clear()


def _drop_news() -> None:
    """The series was rolled back: its books were never added."""
    _pending.clear()


@contextmanager
def _own_news(db: Session) -> Iterator[None]:
    """News of its own for a rescan, which may run while a full scan pauses: that scan's are kept for it."""
    added, settled = _added[:], set(_settled_libs)
    _start_news(db)
    try:
        yield
    finally:
        _pending.clear()
        _added[:] = added
        _settled_libs.clear()
        _settled_libs.update(settled)


def forget_news(series_id: int) -> None:
    """The series was deleted (holding _lock): what a paused scan added to it is no news any more."""
    _added[:] = [a for a in _added if a[1] != series_id]


def forget_book_news(book_ids: Iterable[int]) -> None:
    """The same for single books."""
    gone = set(book_ids)
    _added[:] = [a for a in _added if a[0] not in gone]


def _tell_news() -> None:
    """Tell plugins what the scan added (once, after it's saved): on_books_added."""
    books = [{"book": b, "series": s, "new_series": new} for b, s, new in _added]
    _added.clear()
    _pending.clear()
    if books:
        event = {"at": now().isoformat(), "books": books}
        plugins.emit("on_books_added", event)
        from app import library_notices

        library_notices.books_added(event)  # each person's "3 new series", "12 new books" (#513)


def _scan_finished(kind: str, library_id: int | None, **more: object) -> None:
    """Tell plugins a scan ended (on_scan_finished, Plugin API 79, #486): a full one, one series' or one folder's."""
    plugins.emit("on_scan_finished", {"at": now().isoformat(), "kind": kind, "library_id": library_id, **more})


def _skip(name: str) -> bool:
    return name in SKIP_DIRS or name.startswith(".")


def book_format(name: str) -> str | None:
    """The format of a book file by its name; None for other files and hidden ones."""
    return None if name.startswith(".") else archives.ARCHIVE_FORMATS.get(Path(name).suffix.lower())


def find_books(series_path: Path) -> Iterator[tuple[Path, str]]:
    """Yield (path, format) for every book inside a series folder (recursive), or for the one file that is
    the series (#628)."""
    if series_path.is_file():
        if fmt := book_format(series_path.name):
            yield series_path, fmt
        return
    for dirpath, dirnames, filenames in os.walk(series_path):
        dirnames[:] = sorted(d for d in dirnames if not _skip(d))
        if any(archives.is_image(f) for f in filenames):
            yield Path(dirpath), "folder"
        for f in filenames:
            if fmt := book_format(f):
                yield Path(dirpath) / f, fmt


def is_series(lib: Library, path: Path) -> bool:
    """Whether there is a series at this path now: a folder, or a book file directly in the library folder when
    the folder's option says those are series (#628)."""
    if path.is_dir():
        return True
    return bool(lib.root_files and path.parent == Path(lib.root_path) and book_format(path.name) and path.is_file())


def is_file_series(db: Session, series: Series) -> bool:
    """Whether the series is one book file, not a folder (#628). From the database, so also when it's gone. (A
    folder with loose pages is a book at the series' own path too.)"""
    own = db.query(Book.id).filter(
        Book.series_id == series.id, Book.path == series.folder_path, Book.format != "folder"
    )
    return own.first() is not None


def signature(path: Path, fmt: str) -> tuple[int, float]:
    """(size, mtime) used to detect changed books."""
    if fmt != "folder":
        st = path.stat()
        return st.st_size, st.st_mtime
    size, mtime = 0, 0.0
    for e in os.scandir(path):
        if e.is_file() and archives.is_image(e.name):
            st = e.stat()
            size += st.st_size
            mtime = max(mtime, st.st_mtime)
    return size, mtime


def start_scan_in_background(lib_id: int | None = None) -> bool:
    """Scan every library, or only one when lib_id is given. False if a scan is already running (a full one, or
    one series' or folder's: they hold the lock without `running`)."""
    if status["running"] or _full_scan.locked() or _lock.locked():
        return False
    # someone pressed Scan (or added a folder): logged as theirs, and its end too. The app's own scans
    # (at start, every few hours) only log their end, when they changed something
    by = activity.in_request()
    if by:
        activity.log("scan.started", _library_name(lib_id), target=("folder", lib_id) if lib_id else None)
    threading.Thread(target=scan_all, args=(lib_id, by), daemon=True, name="scanner").start()
    return True


def scan_when_free(lib_id: int) -> None:
    """Scan one library folder in the background, after the scan that runs now if there is one: a setting that
    changes what it finds was changed (and committed)."""
    with _waiting_lock:
        if lib_id in _waiting:
            return  # that scan hasn't looked at the folder's settings yet
        _waiting.add(lib_id)
        status.update(waiting=True, waiting_ids=sorted(_waiting))
    by = activity.in_request()
    if by:
        activity.log("scan.started", _library_name(lib_id), target=("folder", lib_id))
    threading.Thread(target=scan_all, args=(lib_id, by, True), daemon=True, name="scanner").start()


def _counts() -> dict:
    """The scan's counts, to put back after a scan of one series (they describe the last full scan)."""
    return {k: status[k] for k in (*CHANGE_COUNTS, "errors")}


def _library_name(lib_id: int | None) -> str:
    """The folder's path, or "" for every folder."""
    if lib_id is None:
        return ""
    with SessionLocal() as db:
        lib = db.get(Library, lib_id)
        return lib.root_path if lib else ""


def scan_all(lib_id: int | None = None, by_person: bool = False, wait: bool = False) -> None:
    """Scan every library folder, or one. While another scan runs: nothing, or with `wait` (scan_when_free)
    after it."""
    if not _full_scan.acquire(blocking=wait):
        return
    if not _lock.acquire(blocking=wait):
        _full_scan.release()
        return
    started = time.monotonic()
    ok = False
    try:
        status.update(
            running=True,
            library_id=lib_id,
            library=None,
            scanning_id=lib_id,
            started_at=now().isoformat(),
            finished_at=None,
            done=0,
            total=0,
            errors=0,
            **dict.fromkeys(CHANGE_COUNTS, 0),
        )
        if wait and lib_id is not None:  # before the folder's settings are read: a later change scans again
            with _waiting_lock:
                _waiting.discard(lib_id)
                status.update(waiting=bool(_waiting), waiting_ids=sorted(_waiting))
        db = SessionLocal()
        try:
            _start_news(db)
            libs = db.query(Library)
            if lib_id is not None:
                libs = libs.filter(Library.id == lib_id)
            checked: dict[int, str] = {}
            missing: set[int] = set()
            for lib in libs.all():
                checked[lib.id] = lib.name
                if not Path(lib.root_path).is_dir():
                    missing.add(lib.id)
                # the option was just switched on, for this scan or (a full one that got here first) the next: the
                # files it makes series were there all along
                scan_library(db, lib, files_are_news=not (wait or lib.id in _waiting))
            from app import library_notices

            # a folder that isn't there: the admins (#513); all libraries scanned: a removed one's is taken back
            library_notices.folders_checked(db, checked, missing, everything=lib_id is None)
        finally:
            db.close()
        _tell_news()
        ok = True
    except Exception:
        log.exception("Scan failed")
    finally:
        _added.clear()
        # this scan's counts, before another scan can start and change them
        summary = {**_counts(), "series": status["total"], "seconds": round(time.monotonic() - started)}
        status.update(running=False, current=None, finished_at=now().isoformat())
        _full_scan.release()
        _lock.release()
    if by_person or any(summary[k] for k in CHANGE_COUNTS):
        activity.log(
            "scan.finished", _library_name(lib_id), target=("folder", lib_id) if lib_id else None, details=summary
        )
    _scan_finished("full", lib_id, ok=ok, **summary)  # every scan, whether it changed something or not
    from app import db as database, library_notices

    # a failed scan: the admins; a good one of every library takes that back (one library's doesn't redo it) (#513)
    if not ok or lib_id is None:
        library_notices.scan_ended(ok)
    if ok:  # a failed scan read part of the library: its rows aren't what's there
        with database.SessionLocal() as s:
            library_notices.attention_news(s)  # new unreadable files, duplicates...: the admins (#513)

    database.refresh_stats()  # the library may have grown a lot: the query planner's numbers again
    try:
        from app.metadata import worker

        worker.enqueue_unmatched()  # new series get metadata in the background
    except Exception:
        log.exception("Could not queue metadata matching")


def _give_way(db: Session) -> None:
    """Between two series of a full scan: let the deletes and rescans that wait (ahead_of_scan) go first."""
    if not _asking:
        return
    db.commit()  # everything is saved already: this ends the transaction
    _lock.release()
    try:
        with _asked:
            _asked.wait_for(lambda: _asking == 0)  # each of them has had the lock, or gave up
    finally:
        _lock.acquire()  # once the last of them is done
    for row in list(db):  # they may have changed what this session read
        if not isinstance(row, Library):
            db.expire(row)


def scan_library(db: Session, lib: Library, files_are_news: bool = True) -> None:
    """files_are_news=False: new series that are one file (#628) aren't told about (on_books_added)."""
    root = Path(lib.root_path)
    status.update(library=lib.name, scanning_id=lib.id)
    if not root.is_dir():
        # don't mark anything missing: the share may just be unmounted for a moment
        log.warning("Library folder %s not found; is it mounted in the container?", root)
        return
    t0 = time.time()
    files_too = lib.root_files  # each book file in the folder is a series too (#628)
    entries = sorted(
        (
            e
            for e in os.scandir(root)
            if not _skip(e.name) and (e.is_dir() or (files_too and book_format(e.name) and e.is_file()))
        ),
        key=lambda e: natural_key(e.name),
    )
    status["total"] += len(entries)
    seen = set()
    paths = dict(db.query(Series.id, Series.folder_path).filter(Series.library_id == lib.id).tuples())
    reparse = _parser_switched(db, lib)
    for entry in entries:
        _give_way(db)
        status["current"] = entry.name
        path = Path(entry.path)
        try:
            if is_series(lib, path):
                s = scan_series(db, lib, path, reparse=reparse, news=files_are_news or path.is_dir())
                if s is not None:
                    seen.add(s.id)
                db.commit()
                _keep_news()
            elif not root.is_dir():  # unmounted meanwhile: the rest isn't gone
                log.warning("Library folder %s went away during its scan", root)
                return
            # else deleted since it was listed: not seen, so its series is hidden below
        except Exception:
            db.rollback()
            _drop_news()
            status["errors"] += 1
            log.exception("Failed to scan series %s", entry.path)
        status["done"] += 1

    for s in db.query(Series).filter(Series.library_id == lib.id):
        if s.id not in seen and s.missing_since is None:
            if paths.get(s.id, s.folder_path) != s.folder_path and is_series(lib, Path(s.folder_path)):
                continue  # got this path in a pause of the scan (Optimize made its .cbr a .cbz)
            s.missing_since = now()
            status["missing_series"] += 1
    gone = _purge_missing(db, lib.id)
    _parser_done(db, lib)
    db.commit()
    _remove_purged_files(*gone)
    log.info("Scanned library %s: %d series in %.1fs", lib.name, len(entries), time.time() - t0)


PARSER_USED = "jobs:scanner:parser-used"  # {library id: "plugin@version"} that read its books' numbers


def _parser_now() -> str:
    p = plugins.provider_of("scanner:parser") or plugins.builtin_for("scanner:parser")
    return f"{p.id}@{p.version}" if p else ""


def _parser_switched(db: Session, lib: Library) -> bool:
    """True when another plugin (or version) does the scanner:parser job than the one that read this
    library's books (#210): the scan reads every book's numbers again."""
    from app.db import get_setting

    before = (get_setting(db, PARSER_USED, {}) or {}).get(str(lib.id))
    if before is not None and before != _parser_now():
        log.info(
            "The file name parser is %s now (was %s): reading the numbers of %s again", _parser_now(), before, lib.name
        )
        return True
    return False


def _parser_done(db: Session, lib: Library) -> None:
    """Remember the parser that read this library (after its scan, so one cut short reads them again)."""
    from app.db import get_setting, set_setting

    used = dict(get_setting(db, PARSER_USED, {}) or {})
    if used.get(str(lib.id)) != _parser_now():
        set_setting(db, PARSER_USED, {**used, str(lib.id): _parser_now()})


# A series' new books count as an update (books_added_at) once it has been here this long: the books of a
# folder still being copied in, found by the scans right after the first, are part of adding it
JUST_ADDED = timedelta(hours=1)


def _settled(series: Series) -> bool:
    added = series.added_at
    if added is None:
        return False
    return now() - aware(added) > JUST_ADDED


def scan_series(
    db: Session, lib: Library, folder: Path, recheck_errors: bool = True, reparse: bool = False, news: bool = True
) -> Series | None:
    """`folder`: the series' folder, or the one file it is (#628).
    recheck_errors=False leaves unchanged broken books alone (scans after a change, see scan_folder).
    reparse: read the numbers of unchanged books again too (the parser plugin was switched).
    news=False: a new series isn't told about (on_books_added)."""
    path_str = str(folder)
    series = db.query(Series).filter_by(folder_path=path_str).one_or_none()
    book_paths = list(find_books(folder))
    if series is None and not book_paths:
        return None  # empty folder: not a series (yet)
    is_new = series is None  # its first books are part of adding it, not an update
    if series is None:
        name = folder.stem if folder.is_file() else folder.name
        series = Series(library_id=lib.id, folder_path=path_str, folder_name=name, sort_title=name.lower())
        db.add(series)
        db.flush()
        status["new_series"] += 1
        log.info("New series: %s", name)
    series.missing_since = None

    existing = {b.path: b for b in series.books}
    found = set()
    changed = False
    for path, fmt in book_paths:
        key = str(path)
        found.add(key)
        try:
            size, mtime = signature(path, fmt)
        except OSError:
            continue
        book = existing.get(key)
        if (
            book
            and book.file_size == size
            and book.mtime == mtime
            and book.missing_since is None
            and (book.error is None or not recheck_errors or archives.not_yet_supported(book.format, book.error))
        ):
            if reparse:
                before = (book.volume, book.chapter, book.chapter_end, book.extra, book.extra_index, book.revision)
                _parse_name(db, series, book, path)
                changed |= before != (
                    book.volume,
                    book.chapter,
                    book.chapter_end,
                    book.extra,
                    book.extra_index,
                    book.revision,
                )
            if book.thumbnail_path and not Path(book.thumbnail_path).is_file():
                _make_thumbnail(book, path)  # the cache was cleared, or only part of a backup put back
            continue  # unchanged; damaged books are re-checked on every scan, light novels aren't
        if book is None:
            book = Book(series_id=series.id, path=key, file_name=path.name, format=fmt)
            db.add(book)
            series.books.append(book)
            status["new_books"] += 1
            if not is_new and _settled(series):
                series.books_added_at = now()  # Home's Recently updated (#291)
                _pending.append((book, False))  # news for plugins once the series is saved (#395)
            elif is_new and news and lib.id in _settled_libs:
                _pending.append((book, True))  # a new series in a library that was here before
        elif book.mtime != -1 and (book.file_size, book.mtime) != (size, mtime):
            status["changed_books"] += 1  # the file changed (not a forced re-read, not a broken one re-checked)
        before = (book.file_size, book.mtime, book.missing_since, book.error, book.page_count, book.format)
        if book.id is not None and before[1] != -1 and (book.file_size, book.mtime) != (size, mtime):
            # the file was replaced: what plugins saved per page (e.g. translations) belongs to the old one.
            # mtime -1 is a forced re-read of an unchanged file (see below), which keeps them.
            db.query(PluginPage).filter_by(book_id=book.id).delete(synchronize_session=False)
        book.missing_since = None
        book.file_size, book.mtime = size, mtime
        db.flush()  # need book.id for thumbnail file names
        _read_book(db, series, book, path)
        if before != (size, mtime, None, book.error, book.page_count, book.format):
            changed = True  # a re-checked broken file that is still broken changes nothing

    for key, book in existing.items():
        if key not in found and book.missing_since is None:
            book.missing_since = now()
            status["missing_books"] += 1
            changed = True

    if changed or any(b.sort_index == 0 for b in series.books):
        apply_order(series)
        series.updated_at = now()
        plugins.run_hook(db, "on_series_scanned", series, active_books(series))
    return series


def _parse_name(db: Session, series: Series, book: Book, path: Path) -> None:
    """The book's numbers from its file name (the scanner:parser job), then on_book_scanned's fixes."""
    p = parse(path.name, series.folder_name)
    plugins.run_hook(db, "on_book_scanned", book, p)
    book.volume, book.chapter, book.chapter_end = p.volume, p.chapter, p.chapter_end
    book.extra, book.extra_index, book.revision = p.extra, p.extra_index, p.version


def _read_book(db: Session, series: Series, book: Book, path: Path) -> None:
    """Count pages, make a thumbnail, parse the filename, run plugin hooks."""
    _parse_name(db, series, book, path)

    book.error = None
    book.thumbnail_path = None
    book.format = archives.sniff(path, book.format) or book.format  # a ZIP named .rar still opens as ZIP
    if book.format not in archives.SUPPORTED:
        book.error = f"{(book.format or 'unknown').upper()} files are not supported yet (coming in a later version)"
        book.page_count = 0
        return
    try:
        pages = archives.list_pages(str(path), book.format)
    except archives.TextBook as e:
        # a light novel: its sections count as pages, a plugin's reader shows it (Plugin API 14)
        book.format, book.page_count = archives.TEXT_BOOK, len(e.sections)
        _make_thumbnail(book, path)
        return
    except archives.ArchiveError as e:
        book.error, book.page_count = str(e), 0
        status["errors"] += 1
        log.warning("Unreadable book %s: %s", path, e)
        return
    except Exception as e:  # noqa: BLE001 - a file of any format: whatever fails is the book's error, not the scan's
        book.error, book.page_count = f"Could not read file: {type(e).__name__}: {e}", 0
        status["errors"] += 1
        log.warning("Unreadable book %s: %s", path, e)
        return
    book.page_count = len(pages)
    _make_thumbnail(book, path)


def _make_thumbnail(book: Book, path: Path) -> None:
    """The book's thumbnail, from its cover (a light novel) or first page. Its format and page_count are known."""
    if book.format == archives.TEXT_BOOK:
        try:
            if cover := archives.epub_cover(str(path)):
                book.thumbnail_path = images.make_thumbnail(cover, book.id)
        except Exception as e:  # noqa: BLE001 - a cover Pillow can't read: the book just has no thumbnail
            log.info("No thumbnail from the cover of %s: %s", path.name, e)
        return
    # from the first page that decodes; one broken image must not break the book
    for i in range(min(5, book.page_count)):
        try:
            data, _ = archives.read_page(str(path), book.format, i)
            book.thumbnail_path = images.make_thumbnail(data, book.id)
            break
        except Exception as e:  # noqa: BLE001 - a page that doesn't decode: try the next one
            log.info("No thumbnail from page %d of %s: %s", i + 1, path.name, e)


def active_books(series: Series) -> list[Book]:
    return [b for b in series.books if b.missing_since is None]


def to_parsed(book: Book) -> Parsed:
    """Parsed values for ordering, with the owner's overrides applied."""
    return Parsed(
        name=book.file_name,
        volume=book.eff_volume,
        chapter=book.eff_chapter,
        chapter_end=book.eff_chapter_end,
        version=book.revision,
        extra=book.eff_extra,
        extra_index=book.extra_index,
        ref=book,
    )


def _book(p: Parsed) -> Book:
    """The Book a to_parsed() item stands for."""
    assert isinstance(p.ref, Book)
    return p.ref


def _follows(a: Book, b: Book) -> bool:
    """Whether b belongs at a's parsed place or before it. Files with the same numbers (another revision,
    the same book under a new name) share that place."""
    ka, kb = to_parsed(a).sort_key(), to_parsed(b).sort_key()
    return kb <= ka or (ka[0] == 0 and ka[:4] == kb[:4])


def _anchor(series: Series, kept: list[Book], book: Book) -> int:
    """The id of the book in `kept` (in parsed order) that a book placed by hand comes right after now, 0
    for the start: the one it was put behind, or what stands in for that one while it isn't there."""
    here = {b.id for b in kept}
    known = {b.id: b for b in series.books}  # missing files and older revisions too
    at, seen = book.sort_override, {book.id}
    while at:
        if at in here:
            return at
        behind = known.get(at)
        if behind is None or at in seen:
            behind = book  # nothing left to go by: its own parsed place
        elif behind.sort_override is not None:  # placed by hand too, and not here: what it was behind
            seen.add(at)
            at = behind.sort_override
            continue
        # not here (e.g. missing): where it would be
        return next((b.id for b in reversed(kept) if b.sort_override is None and _follows(behind, b)), 0)
    return 0


def _leads_to(series: Series, start: int | None, book: Book) -> bool:
    """Whether a book put behind `start` would be behind `book`, through the books placed by hand between."""
    known = {b.id: b for b in series.books}
    at, seen = start, set()
    while at and at not in seen:
        if at == book.id:
            return True
        seen.add(at)
        at = known[at].sort_override if at in known else None
    return False


def _with_placed(series: Series, kept: list[Book]) -> list[Book]:
    """The books in parsed order, with the ones the owner placed by hand (#530) moved to right after the
    book each was put behind (`sort_override`: that book's id, 0 for the start). A neighbour and not a
    number, so books found later go to their parsed place without pushing the placed ones off theirs."""
    placed = [b for b in kept if b.sort_override is not None]
    if not placed:
        return kept
    auto = [b for b in kept if b.sort_override is None]
    after: dict[int, list[Book]] = {}
    for b in sorted(placed, key=lambda b: (b.sort_index, b.id), reverse=True):
        after.setdefault(_anchor(series, kept, b), []).append(b)
    out: list[Book] = []
    todo = [*reversed(auto), *after.pop(0, [])]  # a stack: the next book is the last
    while todo:
        b = todo.pop()
        out.append(b)
        todo += after.pop(b.id, [])
    return out + [b for left in after.values() for b in left]  # a loop (never made here) loses no book


def _in_order(books: list[Book], rank: dict[int, int]) -> set[int]:
    """The ids of the most books that are already in parsed order (`rank`) among themselves (the longest
    rising run): the others are the ones that were moved."""
    ends: list[int] = []  # the lowest rank a run of each length ends with
    tails: list[int] = []  # and that book's place in the list
    before: list[int] = []
    for i, b in enumerate(books):
        n = bisect_left(ends, rank[b.id])
        before.append(tails[n - 1] if n else -1)
        ends[n : n + 1], tails[n : n + 1] = [rank[b.id]], [i]
    keep, i = set(), tails[-1] if tails else -1
    while i >= 0:
        keep.add(books[i].id)
        i = before[i]
    return keep


class OrderChanged(Exception):
    """The list of books to reorder isn't the series' books (any more)."""


def place_books(series: Series, ids: list[int], moved: Iterable[int] = ()) -> int:
    """Put the series' books in this order by hand (#530): `ids` are all of them, `moved` the ones the
    owner moved. Only those are kept as placed, and any other the parsed order can't explain. Older
    revisions in `ids` are left out: they have no place. Returns how many books were newly placed or moved."""
    parsed = _kept(series)
    kept = {b.id: b for b in parsed}
    all_ids, moved = {b.id for b in active_books(series)}, set(moved)
    order = [kept[i] for i in ids if i in kept]
    if len(order) != len(kept) or len(set(ids)) != len(ids) or not set(ids) <= all_ids or not moved <= set(kept):
        raise OrderChanged
    now = _with_placed(series, parsed)
    if order == now:
        return 0
    # moved and put back, while others did move: it's where it was among the books nobody moved
    moved = {i for i in moved if _rank(now, i, moved) != _rank(order, i, moved) or kept[i].sort_override is not None}
    auto = [b for b in order if b.sort_override is None and b.id not in moved]
    moved |= {b.id for b in auto} - _in_order(auto, {i: n for n, i in enumerate(kept)})
    was = {b.id: b.sort_override for b in order}
    behind = 0
    for b in order:
        if b.sort_override is not None or b.id in moved:
            b.sort_override = behind
        behind = b.id
    # one that wasn't moved stays behind a book that isn't here now (e.g. missing) where that gives the same
    # order, so it's right again when that book comes back
    for b in order:
        old, new = was[b.id], b.sort_override
        if old and old not in kept and b.id not in moved and not _leads_to(series, old, b):
            b.sort_override = old
            if _with_placed(series, parsed) != order:
                b.sort_override = new
    apply_order(series)
    return len(moved)


def _rank(order: list[Book], book_id: int, moved: set[int]) -> int:
    """How many of the books that weren't moved come before this one."""
    ids = [b.id for b in order]
    return sum(1 for i in ids[: ids.index(book_id)] if i not in moved)


def unplace_books(series: Series, book: Book | None = None) -> int:
    """Take back the place given by hand, of one book or of all (#530): back to the parsed one. Returns
    how many had one."""
    gone = [b for b in series.books if b.sort_override is not None and (book is None or b.id == book.id)]
    if book is not None and gone:
        for b in series.books:
            if b.sort_override == book.id:
                b.sort_override = book.sort_override  # the one placed behind it stays where it is
    for b in gone:
        b.sort_override = None
    apply_order(series)
    return len(gone)


def _keep_places(series: Series, gone: set[int]) -> None:
    """Before these missing books are deleted for good: the books placed behind one of them are placed
    behind the book that's before them now."""
    kept = _kept(series)
    here = {b.id for b in kept}
    # the ones that aren't here themselves (missing for a while, an older revision): behind what stands in
    # for the deleted one. Worked out first, while every place is still as it was
    away = [b for b in series.books if b.sort_override in gone and b.id not in here and b.id not in gone]
    for b, at in [(b, _anchor(series, kept, b)) for b in away]:
        b.sort_override = at
    behind = 0
    for b in sorted(kept, key=lambda b: b.sort_index):
        if b.sort_override in gone:
            b.sort_override = behind
        behind = b.id


def hand_over_place(series: Series, old: Book, new: Book) -> None:
    """Before `old` is deleted: `new`, an older revision of it that shows again then, takes its place in the order by
    hand, and the books placed behind it."""
    if any(b.sort_override == new.id for b in series.books):  # from when it showed: where those are now
        _keep_places(series, {new.id})
    for b in series.books:
        if b.sort_override == old.id:
            b.sort_override = new.id
    new.sort_override, new.sort_index = old.sort_override, old.sort_index


def _kept(series: Series) -> list[Book]:
    """The series' books in parsed order, without older revisions."""
    return [_book(p) for p in order_parsed([to_parsed(b) for b in active_books(series)])[0]]


def older_revisions(books: Iterable[Book]) -> set[int]:
    """The ids of the books that a newer revision among these replaces: they have no place in the order."""
    return {_book(p).id for p in order_parsed([to_parsed(b) for b in books])[1]}


def _hand_on_places(series: Series, kept: list[Parsed]) -> None:
    """A new file of a book placed by hand (a newer revision, or the same one under another name when the old
    file is gone) takes over its place, and the books placed behind it."""
    # sort_index 0: only just found. Numbers changed by hand don't make two books one
    found = [p for p in kept if not _book(p).sort_index and _book(p).sort_override is None]
    here = {_book(p).id for p in kept}
    if not found:
        return
    olds = [to_parsed(b) for b in series.books if b.sort_override is not None and b.id not in here]
    for p in sorted(olds, key=lambda p: p.version, reverse=True):
        old = _book(p)
        same = (k for k in found if k.group_key() == p.group_key() and k.version >= p.version)
        new = next((_book(k) for k in same if _book(k).sort_override is None), None)
        if new is None or _leads_to(series, old.sort_override, new):
            continue
        new.sort_override, old.sort_override = old.sort_override, None
        for b in series.books:
            if b.sort_override == old.id:
                b.sort_override = new.id


def apply_order(series: Series) -> None:
    """Compute sort_index, hidden and duplicate flags for all books of a series."""
    books = active_books(series)
    parsed, skipped, dups = order_parsed([to_parsed(b) for b in books])
    _hand_on_places(series, parsed)
    kept = _with_placed(series, [_book(p) for p in parsed])  # the owner's own order wins
    dup_ids = {_book(p).id for group in dups for p in group}
    for i, b in enumerate(kept, start=1):
        b.sort_index = i
        b.hidden = b.hidden_by_owner
    for i, p in enumerate(skipped, start=len(kept) + 1):
        _book(p).sort_index = i
        _book(p).hidden = True  # older revision
    for b in books:
        b.duplicate_flag = b.id in dup_ids
    series.has_duplicates = bool(dup_ids)
    series.numbering = numbering(books)  # hidden books are left out by numbering()


def fill_numbering(db: Session) -> None:
    """Store numbering() for the series that don't have it yet (all of them, after the upgrade
    that added it). Reads only the books' number columns, in batches."""
    todo = [sid for (sid,) in db.query(Series.id).filter(Series.numbering.is_(None))]
    for i in range(0, len(todo), 500):
        ids = todo[i : i + 500]
        books = book_numbers(db, Book.series_id.in_(ids))
        for sid in ids:
            db.query(Series).filter(Series.id == sid).update(
                {Series.numbering: numbering(books.get(sid, []))}, synchronize_session=False
            )
        db.commit()
    if todo:
        log.info("Worked out the numbering of %d series", len(todo))


class Busy(Exception):
    pass


SCAN_READS = N_("The library scan is still reading a big series. Try again in a minute.")
FILES_CHANGE = N_("Another series is being deleted, rescanned or changed. Try again in a minute.")
IMPORTING = N_("A backup is being imported. Reload the page when it has finished.")


def _get_ahead() -> None:
    """Take _lock for ahead_of_scan(), or raise Busy: after WAIT_SECONDS, and at once when no_scan() gets the
    scanner first. What was asked for is about the database from before it, and it may wait for this thread."""
    replaced, deadline = _replaced, time.monotonic() + WAIT_SECONDS
    while True:
        if _shut or _replaced != replaced:
            raise Busy(IMPORTING)
        left = deadline - time.monotonic()
        if left <= 0:
            raise Busy(SCAN_READS if status["running"] else FILES_CHANGE)
        if _lock.acquire(timeout=min(left, 0.5)):
            if _replaced == replaced:
                return
            _lock.release()


@contextmanager
def ahead_of_scan() -> Iterator[None]:
    """Hold the scanner's lock for what someone asked for (a delete, a rescan). A full scan doesn't have to end
    first: it pauses after the series it's reading. Raises Busy when that takes over WAIT_SECONDS, or when a
    backup is imported meanwhile."""
    global _asking
    with _asked:
        _asking += 1
    try:
        _get_ahead()
    finally:
        with _asked:
            _asking -= 1
            _asked.notify_all()
    try:
        yield
    finally:
        _lock.release()


@contextmanager
def no_scan(timeout: float) -> Iterator[None]:
    """Keep every scan, delete and rescan out, e.g. while the database is replaced: unlike ahead_of_scan() never
    in the middle of a full scan. Raises Busy when one is still running after `timeout` seconds. The deletes and
    rescans that wait are refused: see _get_ahead()."""
    global _shut, _replaced
    if not _full_scan.acquire(timeout=timeout):
        raise Busy(N_("A library scan is running. Try again when it has finished."))
    try:
        if not _lock.acquire(timeout=timeout):
            raise Busy(FILES_CHANGE)
        _shut = True
        _replaced += 1
        try:
            yield
        finally:
            _shut = False
            _lock.release()
    finally:
        _full_scan.release()


def rescan_series(series_id: int) -> dict:
    """Re-read every file of one series (ignores 'unchanged'), re-parse and re-order it."""
    with ahead_of_scan():
        lib_id, result = _rescan(series_id)
    _scan_finished("series", lib_id, series_id=series_id, **result)  # once the scanner is free again
    return result


def _rescan(series_id: int) -> tuple[int, dict]:
    """rescan_series' work, holding the scanner's lock: (the library's id, the result)."""
    db = SessionLocal()
    try:
        series = db.get(Series, series_id)
        if series is None:
            raise KeyError(series_id)
        folder = Path(series.folder_path)
        lib = db.get_one(Library, series.library_id)  # a library's series go with it
        if not is_series(lib, folder):
            if not Path(lib.root_path).is_dir():
                # the whole share is gone (e.g. not mounted): don't hide anything
                raise FileNotFoundError(f"Library folder not found: {lib.root_path}")
            # the series' folder (or file) was deleted: hide it now, like a full scan would
            if series.missing_since is None:
                series.missing_since = now()
            db.commit()
            gone = {"removed": True, "books": 0, "errors": 0}
            if folder.is_file():  # the file is there, but files aren't series any more (#628)
                gone["option_off"] = True
            return lib.id, gone
        for b in series.books:
            b.mtime = -1  # forces each file to be opened and parsed again
        archives._pages_cached.cache_clear()
        before = _counts()  # the last full scan's counts must not change
        with _own_news(db):  # files dropped in before Rescan are news too (#395)
            try:
                scan_series(db, lib, folder)
            finally:
                status.update(before)
            apply_order(series)
            db.commit()
            _keep_news()
            _tell_news()
        books = active_books(series)
        return lib.id, {"removed": False, "books": len(books), "errors": sum(1 for b in books if b.error)}
    finally:
        db.close()


def scan_folder(lib_id: int, folder: Path) -> bool:
    """Scan one series folder of a library after its files changed (app/scanner/watcher.py), or a file directly
    in the library folder, which is only looked at when the folder's option makes it a series (#628). Like a
    full scan, only new and changed files are opened. A deleted folder or file hides its series. Raises Busy
    while another scan is running; returns True when a new series was added."""
    if not _lock.acquire(blocking=False):
        raise Busy("A library scan is running")
    if _full_scan.locked():  # it only paused for a delete or rescan, and gets to this folder by itself
        _lock.release()
        raise Busy("A library scan is running")
    new = False
    try:
        with SessionLocal() as db:
            lib = db.get(Library, lib_id)
            if lib is None or not Path(lib.root_path).is_dir():
                return False  # folder removed from the app, or the share isn't mounted: change nothing
            counts = _counts()  # they describe the last full scan
            _start_news(db)
            try:
                if is_series(lib, folder):
                    known = db.query(Series.id).filter_by(folder_path=str(folder)).first() is not None
                    # broken books aren't reopened: on Windows reading a file is a change too, and
                    # each reopen would start the next scan
                    new = scan_series(db, lib, folder, recheck_errors=False) is not None and not known
                else:
                    series = db.query(Series).filter_by(folder_path=str(folder)).one_or_none()
                    if series is not None and series.missing_since is None:
                        series.missing_since = now()
                db.commit()
                _keep_news()
                _tell_news()
            finally:
                status.update(counts)
    finally:
        _added.clear()
        _lock.release()
    _scan_finished("folder", lib_id, folder=str(folder), new_series=new)
    if new:
        from app.metadata import worker

        worker.enqueue_unmatched()
    return new


def _purge_missing(db: Session, lib_id: int) -> tuple[dict[int, list[int]], list[int]]:
    """Delete books and series of this library that have been missing for too long. Returns what
    to remove from /data once that is committed: {series_id: [book ids]} of deleted series, and
    the ids of books deleted from series that stay."""
    from app.scanner.deleting import forget

    cutoff = now() - timedelta(days=KEEP_MISSING_DAYS)
    gone_series: dict[int, list[int]] = {}
    gone_books: list[int] = []
    going: dict[int, list[Book]] = {}  # {series_id: books} of the series that stay
    for s in db.query(Series).filter(Series.library_id == lib_id, Series.missing_since.is_not(None)):
        if s.missing_since is not None and aware(s.missing_since) < cutoff:
            gone_series[s.id] = [b.id for b in s.books]
            forget(db, s.id, gone_series[s.id])
            db.delete(s)  # its books go with it
    for b in (
        db.query(Book)
        .join(Series, Book.series_id == Series.id)
        .filter(Series.library_id == lib_id, Book.missing_since.is_not(None))
    ):
        if b.series_id not in gone_series and b.missing_since is not None and aware(b.missing_since) < cutoff:
            going.setdefault(b.series_id, []).append(b)
    for sid, books in going.items():
        ids = [b.id for b in books]
        _keep_places(db.get_one(Series, sid), set(ids))
        gone_books += ids
        for b in books:
            db.delete(b)
    return gone_series, gone_books


def _remove_purged_files(gone_series: dict[int, list[int]], gone_books: list[int]) -> None:
    """Posters, thumbnails and cached pages of what _purge_missing() deleted: they stayed in /data."""
    from app.scanner.deleting import remove_cached_books, remove_cached_files

    for sid, book_ids in gone_series.items():
        remove_cached_files(sid, book_ids)
    remove_cached_books(gone_books)
    if gone_series or gone_books:
        log.info(
            "Removed %d series and %d books missing for over %d days",
            len(gone_series),
            len(gone_books),
            KEEP_MISSING_DAYS,
        )


def ensure_libraries(db: Session, paths: Iterable[str]) -> None:
    """Add LIBRARY_PATHS as library folders (existing ones are kept, ones the owner removed stay
    removed). Plugins see them in on_start (e.g. libraries: every folder gets one)."""
    from app.db import get_setting

    removed = set(get_setting(db, "removed_libraries", []) or [])
    for p in paths:
        root = str(Path(p))
        if root in removed:
            continue
        if not db.query(Library).filter_by(root_path=root).one_or_none():
            db.add(Library(name=Path(root).name or root, root_path=root))
            log.info("Added library folder %s", root)
    db.commit()
