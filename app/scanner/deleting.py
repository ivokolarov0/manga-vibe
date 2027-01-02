"""Deleting a series: its folder on the drive, then everything the app keeps about it. Or only some of its books
(#694): their files, then what the app keeps about them.

This is the only place the app removes the owner's files (besides the Optimize plugin, which
replaces books with smaller ones), and only when the owner asks for one series or its books. It refuses
anything that isn't a series folder directly inside a library folder, or a book in one, and it needs the manga
folder mounted read-write (a `:ro` mount makes deleting impossible on purpose). A series that is one book file in
the library folder (#628) loses exactly that file.
"""

import logging
import os
import shutil
import stat
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path

from sqlalchemy.orm import Session

from app import activity, config
from app.db import SessionLocal, get_setting, set_setting
from app.i18n import t
from app.models import Book, Library, PluginPage, Progress, Series
from app.plugins import manager as plugins
from app.scanner import archives, walker
from app.times import now

log = logging.getLogger("mangavibe.delete")

# what may stay behind in a book's own folder once its pages are gone, besides hidden files: it goes with them
LEFTOVERS = {"thumbs.db", "desktop.ini", "comicinfo.xml"}
MAX_LOGGED = 20  # files named in one activity entry

READ_ONLY = (
    "The manga folder is mounted read-only, so MangaVibe can't delete files. To allow it, "
    "remove `:ro` from the manga folder in the container's settings (on a Synology, untick "
    "Read-only) and recreate the container."
)
NO_PERMISSION = (
    "MangaVibe's user can't delete files in this folder. Give it write access to the manga "
    "folder, or set PUID/PGID to the user that owns it, and restart the container."
)


def read_only_mount(path: str | os.PathLike[str]) -> bool:
    """True when the folder is on a read-only mount (Linux: the container's `:ro`)."""
    try:
        return bool(os.statvfs(path).f_flag & os.ST_RDONLY)
    except (AttributeError, OSError):  # Windows has no statvfs
        return False


_read_only_mount = read_only_mount  # its old name, which plugins imported before the SDK had it (Plugin API 68)


class CannotDelete(Exception):
    """Why this series' folder can't be deleted, in words the owner can act on."""


class AllBooks(CannotDelete):
    """They're all the books the series has: deleting the series is what's meant, so none is left empty."""


def series_folder(db: Session, series: Series) -> Path:
    """The folder to delete (or the one file the series is), or raise CannotDelete."""
    folder, root, one_file = _place(db, series)
    if read_only_mount(folder):
        raise CannotDelete(READ_ONLY)
    # deleting a file takes write access to the folder it's in, not to the file
    if not (os.access(root, os.W_OK) and (one_file or os.access(folder, os.W_OK))):
        raise CannotDelete(NO_PERMISSION)
    return folder


def _place(db: Session, series: Series) -> tuple[Path, Path, bool]:
    """(the series' folder or file, its library folder, whether it's a file), or raise CannotDelete when it isn't a
    real one directly inside the library folder."""
    lib = db.get(Library, series.library_id)
    if lib is None:
        raise CannotDelete("This series' library folder was removed from MangaVibe.")
    raw = Path(series.folder_path)
    one_file = walker.is_file_series(db, series)
    if raw.is_symlink():
        if one_file:
            raise CannotDelete("The series' file is a link to another place. Delete it by hand.")
        raise CannotDelete("The series folder is a link to another place. Delete it by hand.")
    if not (raw.is_file() if one_file else raw.is_dir()):
        if one_file:
            raise CannotDelete("The series' file isn't there any more. Use Rescan this series to remove it.")
        raise CannotDelete("The series folder isn't there any more. Use Rescan this series to remove it.")
    folder, root = raw.resolve(), Path(lib.root_path).resolve()
    if folder.parent != root:  # series are always directly inside a library folder
        raise CannotDelete("Only a series folder directly inside a library folder can be deleted.")
    return folder, root, one_file


def _remove(path: Path) -> list[str]:
    """Delete the series folder with everything in it, or the one file. Returns what went wrong."""
    errors: list[str] = []
    if path.is_dir():
        shutil.rmtree(path, onexc=lambda f, p, e: _collect(errors, f, p, e))
        return errors
    try:
        os.unlink(path)
    except OSError as e:
        _collect(errors, os.unlink, str(path), e)
    return errors


def _size(folder: Path) -> tuple[int, int]:
    if folder.is_file():
        return 1, folder.stat().st_size
    files = size = 0
    for dirpath, _, filenames in os.walk(folder):
        for f in filenames:
            files += 1
            try:
                size += os.lstat(os.path.join(dirpath, f)).st_size
            except OSError:
                pass
    return files, size


def info(db: Session, series: Series) -> dict:
    """What the confirmation shows: the folder (is_file: the one file the series is), its files and size, and
    whether it can be deleted."""
    out = {
        "folder": series.folder_path,
        "is_file": walker.is_file_series(db, series),
        "files": 0,
        "size": 0,
        "can_delete": True,
        "reason": None,
    }
    try:
        folder = series_folder(db, series)
    except CannotDelete as e:
        out.update(can_delete=False, reason=str(e))
        if Path(series.folder_path).exists():
            out["files"], out["size"] = _size(Path(series.folder_path))
        return out
    out["files"], out["size"] = _size(folder)
    return out


def delete_series(series_id: int) -> dict:
    """Delete the series' folder (or its one file), then the series from the database.
    Returns {"deleted": True} or, when some files couldn't be removed, {"deleted": False, "left": n,
    "error": "..."}: the series then stays, rescanned, so what is left still shows up. A library scan pauses
    for it; raises walker.Busy when the series being read takes too long."""
    rescanned: tuple[int, dict] | None = None
    try:
        with walker.ahead_of_scan(), SessionLocal() as db:
            series = db.get(Series, series_id)
            if series is None:
                raise KeyError(series_id)
            folder = series_folder(db, series)
            name = series.folder_name
            where = {"file" if folder.is_file() else "folder": str(folder)}  # for the activity log
            # plugins see the series (and their own data for it) one last time
            plugins.run_hook(db, "on_series_deleted", series)
            db.commit()
            errors = _remove(folder)
            if folder.exists():
                left, _ = _size(folder)
                log.warning("Deleting %s left %d files: %s", folder, left, errors[0] if errors else "?")
                activity.log(
                    "series.deleted",
                    name,
                    target=("series", series_id),
                    details={**where, "partly": True, "files_left": left},
                )
                try:  # still holding the lock: a paused scan would be waited for a second time
                    rescanned = walker._rescan(series_id)
                except Exception:
                    log.exception("Rescan after a partial delete failed")
                return {
                    "deleted": False,
                    "left": left,
                    "error": errors[0] if errors else "Some files could not be deleted.",
                }
            book_ids = [b.id for b in series.books]
            forget(db, series_id, book_ids)
            db.delete(series)  # books, progress, tags, links and plugin data go with it (ON DELETE CASCADE)
            db.commit()
            walker.forget_news(series_id)
            remove_cached_files(series_id, book_ids)
            log.info("Deleted series %s and its files (%s)", name, folder)
            activity.log(
                "series.deleted",
                name,
                target=("series", series_id),
                details={**where, "books": len(book_ids)},
            )
            return {"deleted": True}
    finally:
        if rescanned is not None:  # the plugins hear of it once the scanner is free again
            walker._scan_finished("series", rescanned[0], series_id=series_id, **rescanned[1])


# ---- some of a series' books (#694) ----


def _picked(db: Session, series_id: int, book_ids: Iterable[int]) -> tuple[Series, list[Book]]:
    """The series and these books of it, in reading order. KeyError when one isn't there (any more)."""
    series = db.get(Series, series_id)
    if series is None:
        raise KeyError(series_id)
    ids = set(book_ids)
    books = [b for b in walker.active_books(series) if b.id in ids]
    if not ids or len(books) != len(ids):
        raise KeyError(series_id)
    return series, sorted(books, key=lambda b: (b.sort_index, b.id))


def _check_books(db: Session, series: Series, books: Sequence[Book]) -> None:
    """CannotDelete when one of these books can't be deleted."""
    if len(books) == len(walker.active_books(series)):
        raise AllBooks(t("These are all the files of this series. Delete the series instead, so it isn't left empty."))
    _place(db, series)
    for b in books:
        path = _book_path(series, b)
        if not path.exists():
            continue  # gone already: only what the app keeps about it is left to delete
        if path.is_dir() != (b.format == "folder"):
            raise CannotDelete(t("{file} has changed. Rescan the series first.", file=b.file_name))
        parent = path if path.is_dir() else path.parent  # where its files are
        if read_only_mount(parent):
            raise CannotDelete(READ_ONLY)
        if not os.access(parent, os.W_OK):
            raise CannotDelete(NO_PERMISSION)


def _book_path(series: Series, book: Book) -> Path:
    """The book's file or folder, or raise CannotDelete when it isn't really inside the series' folder."""
    at, path = Path(series.folder_path), Path(book.path)
    parts = path.relative_to(at).parts if path.is_relative_to(at) else ("..",)
    if ".." in parts:
        raise CannotDelete(t("{file} isn't in the series' folder. Delete it by hand.", file=book.file_name))
    for part in parts:
        at /= part
        if at.is_symlink() or at.is_junction():
            raise CannotDelete(t("{file} is a link to another place. Delete it by hand.", file=book.file_name))
    return path


def _page_files(folder: Path) -> list[Path]:
    """The pictures directly in this folder: the book it is. Other books may be in there too, above all in the
    series' own folder (loose pages)."""
    with os.scandir(folder) as found:
        return [Path(e.path) for e in found if e.is_file() and archives.is_image(e.name)]


def books_info(db: Session, series_id: int, book_ids: Iterable[int]) -> dict:
    """What the confirmation shows: each file with its size, and whether they can be deleted. `all_books`: they're
    all the series has, so Delete series is offered instead. `pages`: how many pictures go when the book is a
    folder, else None; `loose`: they're directly in the series' folder, which stays. `has_copy`: another
    file of the same chapter stays; `progress_to`: its name, when it gets someone's reading progress."""
    series, books = _picked(db, series_id, book_ids)
    out: dict = {"files": [], "size": 0, "can_delete": True, "reason": None, "all_books": False}
    try:
        _check_books(db, series, books)
    except CannotDelete as e:
        out.update(can_delete=False, reason=str(e), all_books=isinstance(e, AllBooks))
    stay = [b for b in walker.active_books(series) if b not in books]
    for b in books:
        to = _copy_of(b, stay)
        pages = None
        if b.format == "folder":
            try:
                pages = len(_page_files(Path(b.path)))
            except OSError:  # gone, or can't be read
                pages = 0
        out["files"].append(
            {
                "book_id": b.id,
                "file": b.file_name,
                "path": b.path,
                "size": b.file_size,
                "pages": pages,
                "loose": b.path == series.folder_path,
                "has_copy": to is not None,
                "progress_to": to.file_name if to and any(True for _ in _further(db, b, to)) else None,
            }
        )
        out["size"] += b.file_size
    return out


def delete_books(series_id: int, book_ids: Iterable[int]) -> dict:
    """Delete these books' files, then the books from the database; the series stays, in order again. Returns
    {"deleted": [ids], "left": n, "error": "..."}: the `left` ones couldn't be removed and stay in the library.
    Raises CannotDelete (nothing is touched then), KeyError when one of them is gone, and walker.Busy."""
    rescanned: tuple[int, dict] | None = None
    try:
        with walker.ahead_of_scan(), SessionLocal() as db:
            series, books = _picked(db, series_id, book_ids)
            _check_books(db, series, books)
            gone: list[Book] = []
            errors: list[str] = []
            partly: list[Book] = []  # a folder that lost some of its pages
            for b in books:
                try:
                    wrong, some = _remove_book(series, b)
                except OSError as e:  # it can't be looked at: the ones before it are gone all the same
                    wrong, some = [_why(b.file_name, e)], False
                errors += wrong[:1]
                if not wrong:
                    gone.append(b)
                elif some:
                    partly.append(b)
            _remove_empty(series, gone)
            ids = [b.id for b in gone]
            paths = [b.path for b in gone]
            if gone:
                _forget_books(db, series, gone)
                db.commit()
                walker.forget_book_news(ids)
                remove_cached_books(ids)
                archives._pages_cached.cache_clear()  # by path: another file may get the same one
                log.info("Deleted %d books of %s: %s", len(ids), series.folder_name, ", ".join(paths))
                _log_books(series, paths)
            if errors:
                log.warning("Deleting %d books of %s failed: %s", len(errors), series.folder_name, errors[0])
            if partly:
                _log_books(series, [b.path for b in partly], partly=True)
                # what plugins saved per page (e.g. translations) is about other pages now; the rescan would keep it
                db.query(PluginPage).filter(PluginPage.book_id.in_([b.id for b in partly])).delete(
                    synchronize_session=False
                )
                db.commit()
                try:  # still holding the lock, as in delete_series()
                    rescanned = walker._rescan(series_id)
                except Exception:
                    log.exception("Rescan after a partial delete failed")
            return {"deleted": ids, "left": len(errors), "error": errors[0] if errors else None}
    finally:
        if rescanned is not None:
            walker._scan_finished("series", rescanned[0], series_id=series_id, **rescanned[1])


def _log_books(series: Series, paths: Sequence[str], partly: bool = False) -> None:
    details: dict = {"file": paths[0]} if len(paths) == 1 else {"count": len(paths), "files": list(paths[:MAX_LOGGED])}
    if partly:
        details["partly"] = True
    activity.log("books.deleted", series.folder_name, target=("series", series.id), details=details)


def _remove_book(series: Series, book: Book) -> tuple[list[str], bool]:
    """Delete the book's file, or its folder's pages. Returns (what went wrong, whether something was deleted).
    OSError when it can't be looked at."""
    path = Path(book.path)
    try:
        path.lstat()
    except FileNotFoundError:
        if not Path(series.folder_path).is_dir():
            raise  # the share went away meanwhile: the file may well be there
        return [], False
    if not path.is_dir():
        errors = _remove(path)
        return errors, not errors
    errors, pages = [], _page_files(path)
    for p in pages:
        errors += _remove(p)
    return errors, len(errors) < len(pages)


def _remove_empty(series: Series, gone: Iterable[Book]) -> None:
    """The folders whose pages were deleted, each unless something else than LEFTOVERS is still in it. The innermost
    first: one may be in another."""
    folders = [Path(b.path) for b in gone if b.format == "folder" and b.path != series.folder_path]
    for folder in sorted(folders, key=lambda p: len(p.parts), reverse=True):
        try:
            left = list(folder.iterdir())
            if all(_is_leftover(p) for p in left):
                for p in left:
                    _remove(p)
                folder.rmdir()
        except FileNotFoundError:
            pass  # it was gone already
        except OSError as e:  # the book is gone all the same; an empty folder is no book
            log.info("The folder %s stays: %s", folder, e)


def _is_leftover(path: Path) -> bool:
    if path.is_dir():
        return path.name in walker.SKIP_DIRS
    return path.name.startswith(".") or path.name.lower() in LEFTOVERS


def _forget_books(db: Session, series: Series, gone: Sequence[Book]) -> None:
    """Take these books, whose files are gone, out of the database, and work out the series again: its order,
    numbers, duplicates. Not committed."""
    ids = {b.id for b in gone}
    stay = [b for b in walker.active_books(series) if b.id not in ids]
    back: set[int] = set()  # older revisions that show again
    for b in gone:  # in reading order: the revision that showed comes before the ones it replaced
        if to := _copy_of(b, stay):
            _move_progress(db, b, to)
            if to.revision < b.revision and to.id not in back:
                back.add(to.id)
                walker.hand_over_place(series, b, to)
        plugins.book_deleted(db, b, series)
    for b in gone:
        b.missing_since = now()  # so the order is worked out without them
    walker._keep_places(series, ids)
    ignored = get_setting(db, "attention_ignored", []) or []
    errs = {f"err:{i}" for i in ids}
    if errs & set(ignored):
        set_setting(db, "attention_ignored", [k for k in ignored if k not in errs])
    for b in gone:
        db.delete(b)  # bookmarks, progress and plugins' pages go with it (ON DELETE CASCADE)
    db.flush()
    db.expire(series, ["books"])
    walker.apply_order(series)
    series.updated_at = now()
    plugins.run_hook(db, "on_series_scanned", series, walker.active_books(series))


def _copy_of(book: Book, stay: Iterable[Book]) -> Book | None:
    """Of the books that stay, the one with the same chapter (a duplicate, or another revision) that is read instead."""
    key = walker.to_parsed(book).group_key()
    if key[0] == "file":  # an extra, or without a number: no other file is the same
        return None
    same = [b for b in stay if walker.to_parsed(b).group_key() == key]
    # the newest revision first: the others don't show beside it
    return min(same, key=lambda b: (-b.revision, b.error is not None, b.hidden_by_owner, b.sort_index), default=None)


def _further(db: Session, book: Book, to: Book) -> Iterator[tuple[Progress, Progress | None]]:
    """(the progress in `book`, the same person's in `to`) of everyone who read `book` further."""
    theirs = {p.user_id: p for p in db.query(Progress).filter(Progress.book_id == to.id)}
    for p in db.query(Progress).filter(Progress.book_id == book.id).all():
        own = theirs.get(p.user_id)
        if (p.completed, p.page) > ((own.completed, own.page) if own else (False, 0)):
            yield p, own


def _move_progress(db: Session, book: Book, to: Book) -> None:
    """So a chapter doesn't become unread because the copy that was read is the one deleted."""
    for p, theirs in _further(db, book, to):
        own = theirs or Progress(user_id=p.user_id, book_id=to.id)
        db.add(own)
        own.completed = p.completed
        own.page = min(p.page, max(0, to.page_count - 1))
        own.updated_at, own.device = p.updated_at, p.device
    db.flush()  # another copy of it may be deleted too


def _collect(errors: list[str], func: Callable[[str], object], path: str, exc: BaseException) -> None:
    """rmtree error handler, for a series that is one file too: a file marked read-only (common on Windows
    shares) is made writable and tried once more; anything else is noted and the rest of the folder is still
    deleted."""
    if isinstance(exc, PermissionError):
        try:
            os.chmod(path, stat.S_IREAD | stat.S_IWRITE | (stat.S_IEXEC if os.path.isdir(path) else 0))
            func(path)
            return
        except OSError as e:
            exc = e
    errors.append(_why(Path(path).name, exc))


def _why(name: str, exc: BaseException) -> str:
    """The system's reason ("Permission denied"); the exception's own text has the full path in it."""
    return f"{name}: {getattr(exc, 'strerror', None) or type(exc).__name__}"


def forget(db: Session, series_id: int, book_ids: Iterable[int]) -> None:
    """Drop the series' rows from the Needs attention ignore list (they would never match again)."""
    keys = set(get_setting(db, "attention_ignored", []) or [])
    sid, books = str(series_id), {f"err:{b}" for b in book_ids}

    def belongs(k: str) -> bool:
        kind, _, rest = k.partition(":")
        if kind in ("dup", "gap"):
            return rest.split(":")[0] == sid
        if kind == "same":
            return sid in rest.split("-")  # a hashed key (a big group) can't be read; it's left
        return k in books

    kept = {k for k in keys if not belongs(k)}
    if kept != keys:
        set_setting(db, "attention_ignored", sorted(kept))


def remove_cached_files(series_id: int, book_ids: list[int]) -> None:
    """The poster, book thumbnails and resized pages the app made in /data, and its pick in Needs attention."""
    from app.metadata import picks

    picks.forget(series_id)
    for p in (config.COVERS_DIR / f"{series_id}.jpg", config.COVERS_DIR / f"{series_id}_sm.webp"):
        p.unlink(missing_ok=True)
    remove_cached_books(book_ids)


def remove_cached_books(book_ids: Sequence[int]) -> None:
    """The thumbnails, spine and cover pictures and resized pages of these books in /data."""
    from app.spines import remove_spine_files

    remove_spine_files(book_ids)
    for b in book_ids:
        (config.THUMBS_DIR / f"{b}.webp").unlink(missing_ok=True)
        shutil.rmtree(config.PAGES_DIR / str(b), ignore_errors=True)
