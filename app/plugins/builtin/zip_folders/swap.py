"""Zip folders: one folder of loose images becomes one .cbz, and the folder goes. All it does to the owner's files.

There is a whole copy of the book in plain sight at every moment, whenever the power goes or the drive does:
1. Every file goes as it is, byte for byte, into a hidden file the scanner skips, which is flushed to the drive and
   read back (each file's checksum, the sizes, the pages and their order). The images aren't touched.
2. Holding the scanner's lock, a note of what is being swapped is written (a file in the plugin's data folder, flushed:
   the database may forget its newest commits in a power cut), the .cbz gets its name, and the book's row is saved with
   its new path, flushed too. The next scan finds the book unchanged: reading progress, manual numbers and plugins'
   per-page data stay, since the pages are the same.
3. Only then the images are deleted: the ones in the note that are still the same file. Then the folder, if nothing
   else is in it, and the note. When not even the first one can be deleted, the swap is undone.

A note that is still there says a swap was cut short. _settle() finishes or undoes it, whichever keeps a whole copy, and
deletes nothing when neither copy is whole. Each folder has a note of its own, so one that can't be settled now (its
library isn't mounted) keeps waiting while others are zipped.

Where the .cbz goes (target_of): "Series/Chapter 1/*.jpg" becomes "Series/Chapter 1.cbz" and the series' folder stays.
Images right in the series' own folder become "Series.cbz" in its place where files in the library folder are series
(#628), else "Series/Series.cbz": without the folder it wouldn't be a series any more. A folder with other books or
folders in it stays as it is, e.g. a series' folder with a cover next to its chapters.
"""

import json
import logging
import os
import shutil
import stat
import struct
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple

from sqlalchemy.orm import Session

from app import config
from app.plugins.sdk import (
    N_,
    Book,
    Library,
    Progress,
    ScanBusy,
    Series,
    SessionLocal,
    natural_key,
    plugin_works_on,
    raise_progress,
    read_only_mount,
)
from app.scanner import archives, deleting, walker

log = logging.getLogger("mangavibe.plugin.zip-folders")

ID = "zip-folders"
TEMP = ".mvzip-"  # hidden: scans and the folder watcher skip names starting with a dot
# what computers leave in folders: not worth keeping, and it goes with the folder
JUNK_FILES = {"thumbs.db", ".ds_store", "desktop.ini"}
JUNK_FOLDERS = {"@eadir", "__macosx", ".appledouble"}
type Stop = Callable[[], bool]  # whether to stop now
type Files = dict[str, tuple[int, int]]  # name -> (size, time changed)
# what is being swapped: {"book": id, "root": the library folder, "folder", "target", "temp", "files": Files, "cbz": the
# .cbz's own (size, time changed)}
type Note = dict[str, Any]
# what reading a .cbz that isn't there, is damaged or was made by something else raises. Not every OSError: a drive that
# can't say is no answer
NOT_A_CBZ = (
    FileNotFoundError,
    NotADirectoryError,
    zipfile.BadZipFile,
    zlib.error,
    struct.error,
    EOFError,
    RuntimeError,  # a password; NotImplementedError: a compression Python doesn't know
    ValueError,  # a name that isn't text
)
SETTLE_AGAIN = 3600  # seconds until a swap that couldn't be settled is tried again: each time the whole .cbz is read

READ_ONLY = N_(
    "The manga folder is mounted read-only, so MangaVibe can't change files. To allow it, "
    "remove `:ro` from the manga folder in the container's settings and recreate the container."
)
NO_PERMISSION = N_(
    "MangaVibe's user can't write in this folder. Give it write access to the manga folder, "
    "or set PUID/PGID to the user that owns it, and restart the container."
)
NO_SPACE = N_("Not enough free space on the drive for the new file")
CHANGED = N_("Its files changed since the last scan. It can be zipped after the next one.")
TAKEN = N_("There is a file with the new name already")
INSIDE = N_("It has other folders or books in it")
LINKS = N_("It has links to other files in it")
NOT_SAME = N_("The new file didn't read back correctly, so the folder was kept")
NO_DELETE = N_("Its images can't be deleted, so the folder was kept. Does MangaVibe's user have the right to?")
UNSETTLED = N_("Zipping it was interrupted, and that isn't cleared up yet. MangaVibe tries again by itself.")


class Zipped(NamedTuple):
    files: int  # how many files fewer there are
    stuck: int  # images that couldn't be deleted yet: recover() tries again


class Skip(Exception):
    """Why a folder is left as it is, in words for the owner."""


class Later(Skip):
    """Not now, but nothing is wrong with the folder: it isn't counted as one that can't be zipped."""


class Blocked(Later):
    """Nothing in its library can be written (read-only, drive full): the library's others don't need to be tried."""


class Away(Exception):
    """The library folder can't be reached, so nothing can be said about what's in it."""


# ---------------------------------------------------------------- before the swap: nothing changes


def target_of(path: str, series_folder: str, root_files: bool) -> Path:
    """Where the folder's .cbz goes."""
    folder = Path(path)
    name = f"{folder.name}.cbz"  # not with_suffix(): "Chapter 1.5" has none
    return folder / name if path == series_folder and not root_files else folder.parent / name


def _junk(name: str) -> bool:
    """Also our own unfinished .cbz: it's written in the folder when that is the series' (target_of())."""
    return name.lower() in JUNK_FILES or name.startswith(("._", TEMP))


def files_of(folder: Path) -> Files:
    """The files to zip. Skip when there's something in the folder that can't go in."""
    files: Files = {}
    with os.scandir(folder) as entries:
        for e in entries:
            if e.is_symlink():
                raise Skip(LINKS)
            if e.is_dir():
                if e.name.lower() not in JUNK_FOLDERS:
                    raise Skip(INSIDE)
            elif not _junk(e.name):
                if walker.book_format(e.name):
                    raise Skip(INSIDE)
                files[e.name] = _sign(Path(e.path))
    return files


def _sign(path: Path) -> tuple[int, int]:
    st = os.stat(path)  # not DirEntry.stat(): on Windows that one may be older than what's in the file
    return st.st_size, st.st_mtime_ns


def _writable(book_id: int, folder: Path, target: Path) -> None:
    """Skip or Blocked when files can't be made and deleted here. Tried with an empty one: os.access() doesn't know
    a NAS' own rules, e.g. the right to add files but not to delete them."""
    for place in {folder, target.parent}:
        if read_only_mount(place):
            raise Blocked(READ_ONLY)
        probe = place / f"{TEMP}{book_id}.probe"
        try:
            probe.touch()
        except OSError as e:
            raise Skip(NO_PERMISSION) from e
        try:
            _retry(os.unlink, probe)
        except OSError as e:
            raise Skip(NO_DELETE) from e


def _write(folder: Path, files: Files, temp: Path, should_stop: Stop) -> None:
    """Write the .cbz and read it back. Raises Skip when it isn't exactly what's in the folder."""
    with open(temp, "wb") as out:
        with zipfile.ZipFile(out, "w") as z:
            for name in sorted(files, key=natural_key):
                if should_stop():
                    raise Later("Stopped")
                info = zipfile.ZipInfo.from_file(folder / name, name, strict_timestamps=False)
                # pictures don't compress further; the rest (ComicInfo.xml...) does
                info.compress_type = zipfile.ZIP_STORED if archives.is_image(name) else zipfile.ZIP_DEFLATED
                with open(folder / name, "rb") as src, z.open(info, "w") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
        out.flush()
        os.fsync(out.fileno())  # on the drive, not only in memory, before the images go
    if not _holds(temp, files) or archives.list_pages(str(temp), "zip") != archives.list_pages(str(folder), "folder"):
        raise Skip(NOT_SAME)


def _holds(path: Path, files: Files, read: bool = True) -> bool:
    """Whether there's a .cbz here with exactly these files; `read`: each one is read, and its checksum right. An
    OSError when the drive can't say."""
    try:
        with zipfile.ZipFile(path) as z:
            sizes = {i.filename: i.file_size for i in z.infolist()}
            return sizes == {name: size for name, (size, _) in files.items()} and (not read or z.testzip() is None)
    except NOT_A_CBZ:
        return False


def _check_free(db: Session, book: Book, target: Path) -> None:
    """Skip when the new name is taken: on the drive, or by a book or series that's gone but may come back."""
    if target.exists() or _taken(db, book, target):
        raise Skip(TAKEN)


def _taken(db: Session, book: Book, path: Path) -> bool:
    """Whether another book or series has this path."""
    return bool(
        db.query(Book.id).filter(Book.path == str(path), Book.id != book.id).first()
        or db.query(Series.id).filter(Series.folder_path == str(path), Series.id != book.series_id).first()
    )


def zip_book(book_id: int, should_stop: Stop = lambda: False) -> Zipped:
    """Zip one book's folder and remove the folder. Skip says why not."""
    with SessionLocal() as db:  # closed while the .cbz is written, which can take a while
        book = db.get(Book, book_id)
        if book is None or book.format != "folder" or book.missing_since is not None:
            raise Later("Not a folder any more")
        if not plugin_works_on(db, ID, book.series_id):
            raise Later("Switched off for its library")
        if _note_path(book_id).exists():
            raise Skip(UNSETTLED)
        lib = db.get_one(Library, book.series.library_id)
        root, folder = Path(lib.root_path), Path(book.path)
        target = target_of(book.path, book.series.folder_path, bool(lib.root_files))
        if not folder.is_dir():
            raise Later(CHANGED)
        files = files_of(folder)
        if not files or walker.signature(folder, "folder") != (book.file_size, book.mtime):
            raise Later(CHANGED)  # e.g. still being copied in
        _check_free(db, book, target)
    _writable(book_id, folder, target)
    if shutil.disk_usage(target.parent).free < sum(size for size, _ in files.values()) * 1.05:
        raise Blocked(NO_SPACE)
    temp = target.parent / f"{TEMP}{book_id}.tmp"
    note: Note = {
        "book": book_id,
        "root": str(root),
        "folder": str(folder),
        "target": str(target),
        "temp": str(temp),
        "files": files,
    }
    started = _notes() / f"writing-{book_id}.json"
    _write_json(started, {"root": str(root), "temp": str(temp)})
    try:
        _write(folder, files, temp, should_stop)
        note["cbz"] = _sign(temp)
        with walker.ahead_of_scan():  # a full scan pauses; nothing reads the folder halfway
            if should_stop():
                raise Later("Stopped")
            stuck = _swap(note)
    finally:
        if not _note_path(book_id).exists():  # else it may be needed: recover() removes it when that's settled
            try:
                temp.unlink(missing_ok=True)
                started.unlink(missing_ok=True)
            except OSError as e:  # the drive went away: recover() removes it
                log.info("Could not remove %s: %s", temp, e)
    shutil.rmtree(config.PAGES_DIR / str(book_id), ignore_errors=True)  # cached pages of the folder
    archives._pages_cached.cache_clear()
    return Zipped(max(0, len(files) - 1 - stuck), stuck)


# ---------------------------------------------------------------- the swap, holding the scanner's lock


def _swap(note: Note) -> int:
    """Returns how many images couldn't be deleted yet."""
    folder, target, files = Path(note["folder"]), Path(note["target"]), note["files"]
    with _flushed_session() as db:
        book = db.get(Book, note["book"])
        if book is None or book.path != str(folder) or not folder.is_dir() or files_of(folder) != files:
            raise Later(CHANGED)
        _check_free(db, book, target)
        _write_note(note)
        try:
            _place(Path(note["temp"]), target)
            _flush_folder(target.parent)
            _move_row(db, book, folder, target)
            db.commit()  # from here on the .cbz is the book
            if not _holds(target, files, read=False):
                raise OSError(f"{target} isn't there after all")
        except Exception:
            db.rollback()
            try:
                _settle(note)
            except Exception as e:  # noqa: BLE001 - the note stays, so recover() tries again; the first error counts
                log.warning("Zipping %s failed, and it couldn't be undone yet: %s", folder, e)
            raise
    try:
        stuck = _delete(folder, target, files)
        _reach(Path(note["root"]))  # else they only seem to be deleted
    except (OSError, Away) as e:
        log.warning("%s was zipped, but its images can't be deleted: %s", folder, e)
        try:
            if _settle(note, undo=True):
                return 0
        except Exception as e2:  # noqa: BLE001 - the note stays, so recover() tries again
            log.warning("Zipping %s couldn't be undone yet: %s", folder, e2)
            with SessionLocal() as db:
                book = db.get(Book, note["book"])
                if book is None or book.path != str(folder):
                    return len(files)  # the .cbz is the book, with all its images next to it
        raise Skip(NO_DELETE) from e
    if stuck:
        log.warning("%s was zipped, but %d of its images couldn't be deleted yet", folder, stuck)
    else:
        _drop_note(note)
    return stuck


def _place(temp: Path, target: Path) -> None:
    """Give the .cbz its name, but never in place of a file that got there first (a download that just ended)."""
    try:
        if os.name == "nt":
            _retry(os.rename, temp, target)  # refuses by itself; elsewhere a rename replaces
        else:
            os.link(temp, target)  # the hidden name goes with the temp file
    except FileExistsError as e:
        raise Skip(TAKEN) from e
    except OSError:
        if os.name == "nt":
            raise
        if target.exists():
            raise Skip(TAKEN) from None
        os.replace(temp, target)  # no hard links here (exFAT, some shares)


def _settle(note: Note, undo: bool = False) -> bool:
    """Finish or undo a swap that was cut short, by what is on the drive. True when it's finished. Raises Away or an
    OSError when that can't be seen or done: the note stays then. Images are only deleted with a .cbz that was read and
    has them all, and the .cbz only with every image in the folder. `undo`: rather back to the folder, if it's whole."""
    root, folder, target = Path(note["root"]), Path(note["folder"]), Path(note["target"])
    files: Files = {name: (size, at) for name, (size, at) in note["files"].items()}
    _reach(root)
    whole_folder = _left(folder, files) == set(files)
    whole_cbz = _holds(target, files)
    temp = Path(note["temp"])
    if not whole_folder and not whole_cbz and not target.exists() and _holds(temp, files):
        _place(temp, target)  # the drive kept the deletions but forgot the new name: this is the only whole copy
        _flush_folder(target.parent)
        whole_cbz = _holds(target, files)
    ours = target.is_file() and _sign(target) == tuple(note["cbz"])  # also when it's damaged
    _reach(root)  # it may have gone meanwhile, and then the files only seemed to be missing
    with _flushed_session() as db:
        book = db.get(Book, note["book"])
        # an imported backup: the id is another book's now
        at = book.path if book is not None and book.path in (str(folder), str(target)) else ""
        finish = whole_cbz and (at == str(target) or not whole_folder) and not (undo and whole_folder)
        if finish:
            if book is not None and at == str(folder):
                _move_back_in(db, book, folder, target)
            elif book is not None and at:
                _take_over(db, book, folder)
            if stuck := _delete(folder, target, files):
                raise OSError(f"{stuck} images of {folder} can't be deleted")
            log.info("Zipping %s was interrupted: it's finished now", folder)
        elif whole_folder and at == str(target) and not ours and not whole_cbz and _opens(target):
            left_alone.append(str(folder))  # the .cbz was changed since it was made
        elif whole_folder:
            if book is not None and at == str(target):
                _move_back_in(db, book, target, folder)
            if whole_cbz or ours:
                if book is not None and at == str(folder):
                    _take_over(db, book, target)
                _retry(os.unlink, target)
            log.info("Zipping %s was interrupted: it's a folder as before", folder)
        elif _holds(temp, files) and not _opens(target):
            raise OSError(f"{target} can't be read, and {temp} is the only whole copy: both are kept")
        elif _left(folder, files):
            left_alone.append(str(folder))
    if str(folder) in left_alone:
        log.warning("Zipping %s was interrupted, and its files were changed since: they're left alone", folder)
    if whole_cbz or whole_folder:
        temp.unlink(missing_ok=True)
    _reach(root)
    _drop_note(note)
    return finish


def _opens(path: Path) -> bool:
    """Whether it's a .cbz that can be read, whatever is in it."""
    try:
        with zipfile.ZipFile(path) as z:
            return z.testzip() is None
    except NOT_A_CBZ:
        return False


def _move_back_in(db: Session, book: Book, old: Path, new: Path) -> None:
    """Move the book's row to where its files turned out to be, and commit. An OSError when that path is someone
    else's: then nothing may be deleted either."""
    _take_over(db, book, new, old)


def _take_over(db: Session, book: Book, path: Path, moved_from: Path | None = None) -> None:
    """A scan that came before the swap was settled has made a new book (or series) of the other copy, at `path`: it
    goes, and the reading done in it since comes along. `path` was free when the swap began, so nothing else is there.
    `moved_from`: our book moves from there to `path`. Committed."""
    reading: list[tuple[int, int, bool]] = []
    gone: list[tuple[int, int]] = []  # (book, its series if that went too, else 0)
    for other in db.query(Book).filter(Book.path == str(path), Book.id != book.id).all():
        reading += [(p.user_id, p.page, p.completed) for p in db.query(Progress).filter(Progress.book_id == other.id)]
        theirs = other.series
        made = theirs.id != book.series_id and theirs.folder_path == str(path)
        if made and moved_from is not None:  # our series gets its folder, so what was added there since is ours too
            for b in [b for b in theirs.books if b.id != other.id]:
                b.series, b.sort_index = book.series, 0  # the next scan puts them in order
            db.flush()
        if made and len(theirs.books) == 1:
            deleting.forget(db, theirs.id, [other.id])
            gone.append((other.id, theirs.id))
            db.delete(theirs)  # its book goes with it
        else:
            gone.append((other.id, 0))
            db.delete(other)
    db.flush()  # the path is free before our row takes it
    if moved_from is not None:
        if _taken(db, book, path):
            db.rollback()
            raise OSError(f"{path} is another book's now")
        _move_row(db, book, moved_from, path)
    for user_id, page, completed in reading:
        raise_progress(db, user_id, book, page, completed)
    db.commit()
    walker.forget_book_news([book_id for book_id, _ in gone])
    for book_id, series_id in gone:
        if series_id:
            deleting.remove_cached_files(series_id, [book_id])
        else:
            deleting.remove_cached_books([book_id])


def _reach(root: Path) -> None:
    """Away when the library folder isn't there, or is empty as the folder of a share that isn't mounted."""
    try:
        with os.scandir(root) as entries:
            if next(entries, None) is not None:
                return
    except OSError as e:
        raise Away(str(e)) from e
    raise Away(f"{root} is empty")


def _left(folder: Path, files: Files) -> set[str]:
    """Which of the files are still in the folder as they were."""
    left = set()
    for name, sign in files.items():
        try:
            if _sign(folder / name) == sign:
                left.add(name)
        except (FileNotFoundError, NotADirectoryError):
            continue
    return left


def _move_row(db: Session, book: Book, old: Path, new: Path) -> None:
    """The book is at `new` now, its .cbz or its folder. Not committed."""
    if book.series.folder_path == str(old) and new.parent != old:
        book.series.folder_path = str(new)  # the series is this one file (#628), or its folder again
    book.path, book.file_name, book.format = str(new), new.name, "folder" if new.is_dir() else "zip"
    book.file_size, book.mtime = walker.signature(new, book.format)
    book.page_count = len(archives.list_pages(str(new), book.format))  # a scan may have seen half of an old folder
    book.missing_since = book.series.missing_since = None  # a scan in between didn't find it


def _delete(folder: Path, target: Path, files: Files) -> int:
    """Delete the images that are in the .cbz now, and their folder when nothing else is in it. Returns how many
    couldn't be; an OSError when that was the very first one, so nothing changed."""
    deleted = stuck = 0
    for name in sorted(_left(folder, files), key=natural_key):
        try:
            _unlink(folder / name)
            deleted += 1
        except OSError:
            if not deleted:
                raise
            stuck += 1
    if stuck or target.parent == folder or not folder.is_dir():
        return stuck  # or it's the series' own folder, with its .cbz in it
    try:
        with os.scandir(folder) as entries:
            rest = list(entries)
        if all(e.name.lower() in JUNK_FOLDERS if e.is_dir(follow_symlinks=False) else _junk(e.name) for e in rest):
            for e in rest:
                shutil.rmtree(e.path) if e.is_dir(follow_symlinks=False) else os.unlink(e.path)
            folder.rmdir()
    except OSError as e:  # e.g. Synology's @eaDir is another user's: a folder without images is no book
        log.info("%s was zipped, but its folder couldn't be removed: %s", folder, e)
    return 0


def _unlink(path: Path) -> None:
    if os.name == "nt" and not os.stat(path).st_mode & stat.S_IWRITE:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)  # marked read-only, as Delete series does it
    _retry(os.unlink, path)


def _retry(fn: Callable[..., object], *args: object) -> None:
    """fn(*args), waiting a moment while Windows still has the file open (a page being read)."""
    for _ in range(4 if os.name == "nt" else 0):
        try:
            fn(*args)
            return
        except PermissionError:
            time.sleep(0.5)
    fn(*args)


# ---------------------------------------------------------------- what has to be on the drive at once


@contextmanager
def _flushed_session() -> Iterator[Session]:
    """A session whose commits are on the drive when they return. The app's others may be lost in a power cut
    (synchronous=NORMAL): fine for a reading place, not for where a book is once its images are deleted."""
    with SessionLocal() as db:
        engine = db.get_bind().engine
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA synchronous=FULL")
        conn.commit()
        try:
            with SessionLocal(bind=conn) as db:
                yield db
        finally:
            conn.rollback()
            conn.exec_driver_sql("PRAGMA synchronous=NORMAL")  # as app/db.py has it, for who gets it next
            conn.commit()


def _flush_folder(folder: Path) -> None:
    """A new name in a folder is on the drive only once the folder is flushed. Windows and some shares can't."""
    if os.name == "nt":
        return
    try:
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as e:
        log.debug("Could not flush %s: %s", folder, e)


def _notes() -> Path:
    return config.PLUGIN_DATA_DIR / ID


def _note_path(book_id: int) -> Path:
    return _notes() / f"swap-{book_id}.json"


def _write_note(note: Note) -> None:
    _write_json(_note_path(note["book"]), note)


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)
    _flush_folder(path.parent)


def _drop_note(note: Note) -> None:
    _note_path(note["book"]).unlink(missing_ok=True)


def book_deleted(book: Book) -> None:
    """The owner deleted this book: an interrupted swap of it isn't settled any more, which could bring it back from
    the hidden .cbz."""
    path = _note_path(book.id)
    try:
        note = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    if book.path not in (note["folder"], note["target"]):
        return  # an imported backup: the id is another book's now
    Path(note["temp"]).unlink(missing_ok=True)
    _drop_note(note)


def unsettled() -> list[Path]:
    """The notes of the swaps that were cut short."""
    return sorted(_notes().glob("swap-*.json"))


def unfinished() -> list[Path]:
    """What says where the .cbz files are that were being written when the app was stopped."""
    return sorted(_notes().glob("writing-*.json"))


_not_before: dict[str, float] = {}  # a note that couldn't be settled -> when it's tried again (monotonic)
left_alone: list[
    str
] = []  # folders whose files were changed before their swap was settled: the owner is told (core.py)


def recover() -> None:
    """Settle the swaps that were cut short, and remove .cbz files that were only half written. What can't be now keeps
    its note. ScanBusy when the scanner is. Only from the one thread that zips."""
    _settle_all()  # first: a hidden .cbz may be the only whole copy
    for path in unfinished():
        if (_notes() / path.name.replace("writing-", "swap-")).exists():
            continue
        try:
            started = json.loads(path.read_text(encoding="utf-8"))
            _reach(Path(started["root"]))
            Path(started["temp"]).unlink(missing_ok=True)
            path.unlink()
        except Away as e:
            log.info("A half written .cbz waits for its library: %s", e)
        except Exception:
            log.exception("Could not remove a half written .cbz (%s)", path.name)


def _settle_all() -> None:
    for path in unsettled():
        if time.monotonic() < _not_before.get(path.name, 0):
            continue
        try:
            note = json.loads(path.read_text(encoding="utf-8"))
            with walker.ahead_of_scan():
                _settle(note)
            _not_before.pop(path.name, None)
        except ScanBusy:
            raise
        except Away as e:
            log.info("An interrupted folder waits for its library: %s", e)
        except Exception:
            _not_before[path.name] = time.monotonic() + SETTLE_AGAIN
            log.exception("Could not clear up an interrupted folder (%s)", path.name)
