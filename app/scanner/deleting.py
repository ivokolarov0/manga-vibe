"""Deleting a series: its folder on the drive, then everything the app keeps about it.

This is the only place the app removes the owner's files (besides the Optimize plugin, which
replaces books with smaller ones), and only when the owner asks for one series. It refuses anything
that isn't a series folder directly inside a library folder, and it needs the manga folder mounted
read-write (a `:ro` mount makes deleting impossible on purpose). A series that is one book file in the
library folder (#628) loses exactly that file.
"""

import logging
import os
import shutil
import stat
from collections.abc import Callable, Iterable
from pathlib import Path

from sqlalchemy.orm import Session

from app import activity, config
from app.db import SessionLocal, get_setting, set_setting
from app.models import Library, Series
from app.plugins import manager as plugins
from app.scanner import walker

log = logging.getLogger("mangavibe.delete")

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


def series_folder(db: Session, series: Series) -> Path:
    """The folder to delete (or the one file the series is), or raise CannotDelete."""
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
    if read_only_mount(folder):
        raise CannotDelete(READ_ONLY)
    # deleting a file takes write access to the folder it's in, not to the file
    if not (os.access(root, os.W_OK) and (one_file or os.access(folder, os.W_OK))):
        raise CannotDelete(NO_PERMISSION)
    return folder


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
    # the system's reason ("Permission denied"); the exception's own text has the full path in it
    errors.append(f"{Path(path).name}: {getattr(exc, 'strerror', None) or type(exc).__name__}")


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
    from app.spines import remove_spine_files

    remove_spine_files(book_ids)
    for b in book_ids:
        (config.THUMBS_DIR / f"{b}.webp").unlink(missing_ok=True)
        shutil.rmtree(config.PAGES_DIR / str(b), ignore_errors=True)
