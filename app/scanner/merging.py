"""Putting several series in one folder, so they become one series (Needs attention → Same match): a series split
over two folders or files, each matched to the same entry.

Each one's folder (or its one book file, #628) is moved as it is into the new folder, and nothing is copied or
deleted. The database follows in the same step, so the books keep their ids, and with them their reading progress,
bookmarks and thumbnails: to a scan, moved files would be new books. One of the series stays (keeper()) with its
metadata, and the others' rows go.
"""

import errno
import logging
import os
import re
import time
from collections.abc import Iterable, Sequence
from pathlib import Path

from sqlalchemy.orm import Session

from app import activity
from app.api.common import display_title, title_lang
from app.db import SessionLocal
from app.i18n import t
from app.metadata.creators import creators, role_parts
from app.models import (
    Book,
    Library,
    PluginField,
    PluginSeriesData,
    Series,
    SeriesRead,
    SeriesState,
    SeriesTag,
    SeriesTotal,
    Shelf,
    Tag,
)
from app.plugins import manager as plugins
from app.scanner import archives, walker
from app.scanner.deleting import forget, read_only_mount, remove_cached_files
from app.times import now

log = logging.getLogger("mangavibe.merge")

BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')  # not in a name on Windows or a network share
WINDOWS_NAMES = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.I)
MAX_BYTES = 200  # of a folder's name: most file systems take 255


class CannotMerge(Exception):
    """Why these series can't be put in one folder, in the words of the person asking."""


def plain_name(text: str) -> str:
    """`text` as a folder name, without what a file system refuses: "Re:Zero / Ex?" -> "Re-Zero - Ex"."""
    text = re.sub(r"\s*:\s+", " - ", text)
    text = re.sub(r"[:/\\|]", "-", text).replace('"', "'")
    text = " ".join(BAD_CHARS.sub("", text).split())
    while len(text.encode()) > MAX_BYTES:
        text = text[:-1]
    return text.strip(" .")


def check_name(name: str) -> str:
    """The name typed, without spaces around it, or CannotMerge: one that can't be a series' folder."""
    name = name.strip()
    if not name:
        raise CannotMerge(t("Type a name for the folder."))
    if BAD_CHARS.search(name):
        raise CannotMerge(
            t("A folder's name can't have any of these in it: {characters}", characters='< > : " / \\ | ? *')
        )
    if name.endswith(".") or WINDOWS_NAMES.fullmatch(name) or walker._skip(name):
        raise CannotMerge(t("A series' folder can't have this name. Pick another one."))
    if len(name.encode()) > MAX_BYTES:
        raise CannotMerge(t("This name is too long for a folder."))
    return name


def keeper(series: Sequence[Series]) -> Series:
    """The one that stays, with its metadata and in its library folder: matched by hand before matched by itself, then
    the one with the most books."""
    return max(series, key=lambda s: (s.match_status == "manual", s.match_status == "auto", len(s.books), -s.id))


def suggested_name(db: Session, series: Series) -> str:
    """ "[author] title" of the entry it's matched to, in lower case as the authors are kept; only the title when
    nobody knows who wrote it."""
    people = creators(series.authors)
    wrote = [p for p in people if "story" in role_parts(p["roles"])] or people
    title = plain_name(display_title(series, title_lang(db)))
    author = plain_name(wrote[0]["name"]) if wrote else ""
    return plain_name((f"[{author}] {title}" if author else title).lower())


def _load(db: Session, ids: Iterable[int]) -> list[Series]:
    out: list[Series] = []
    for sid in dict.fromkeys(ids):
        s = db.get(Series, sid)
        if s is None:
            raise KeyError(sid)
        out.append(s)
    if len(out) < 2:
        raise CannotMerge(t("It takes at least two series to put them in one folder."))
    return out


def _check(db: Session, series: Iterable[Series], root: Path) -> None:
    """CannotMerge when one of them can't be moved into a folder in `root`."""
    if not root.is_dir():
        raise CannotMerge(t("The library folder {folder} isn't there.", folder=root))
    for s in series:
        path, lib = Path(s.folder_path), db.get_one(Library, s.library_id)
        if path.is_symlink():
            raise CannotMerge(t("{path} is a link to another place. Move it by hand.", path=path))
        if not path.exists():
            raise CannotMerge(t("{path} isn't there any more. Rescan the series first.", path=path))
        if path.resolve().parent != Path(lib.root_path).resolve():
            raise CannotMerge(t("{path} isn't directly inside a library folder. Move it by hand.", path=path))
        if path.stat().st_dev != root.stat().st_dev:
            raise CannotMerge(_other_drive(path))
    if any(read_only_mount(p) for p in {root, *(Path(s.folder_path).parent for s in series)}):
        raise CannotMerge(
            t(
                "The manga folder is mounted read-only, so MangaVibe can't move files. To allow it, remove `:ro` from "
                "the manga folder in the container's settings (on a Synology, untick Read-only) and recreate the "
                "container."
            )
        )


def _other_drive(path: Path) -> str:
    return t("{path} is on another drive, or in a folder mounted by itself. Move it by hand.", path=path)


def info(db: Session, ids: Iterable[int]) -> dict:
    """What the dialog shows: the name to start with, the library folder it will be in, and whether it can be done."""
    series = _load(db, ids)
    stays = keeper(series)
    root = db.get_one(Library, stays.library_id).root_path
    out = {"name": suggested_name(db, stays), "root": root, "can_merge": True, "reason": None}
    try:
        _check(db, series, Path(root))
    except CannotMerge as e:
        out.update(can_merge=False, reason=str(e))
    return out


def merge_series(ids: Sequence[int], name: str) -> dict:
    """Move these series into the folder `name` in the library folder of the one that stays. The name may be one of
    their own folders' (there): the others are moved into that one. Returns {"id", "folder", "moved"}. Raises
    CannotMerge (then everything is where it was), KeyError for a series that's gone, and walker.Busy."""
    name = check_name(name)
    with walker.ahead_of_scan(), SessionLocal() as db:
        series = _load(db, ids)
        stays = keeper(series)
        lib = db.get_one(Library, stays.library_id)
        root = Path(lib.root_path)
        _check(db, series, root)
        target, there = _target(db, series, root, name)
        moves = _plan(db, [s for s in series if s is not there], target)
        names = [s.folder_name for s in series]
        _move(target, list(moves.values()), make=there is None)
        try:
            _rows(db, series, stays, target, moves)
            db.commit()
        except BaseException:
            db.rollback()
            _put_back(target, list(moves.values()), made=there is None)
            raise
        for sid in set(ids) - {stays.id}:
            walker.forget_news(sid)
            remove_cached_files(sid, [])  # its poster; the books' own pictures stay with them
        archives._pages_cached.cache_clear()  # by path
        result = _read_again(db, lib, stays.id, target)
        log.info("Put %s in %s", ", ".join(names), target)
        activity.log(
            "series.merged",
            target.name,
            target=("series", stays.id),
            details={"folder": str(target), "series": names, "count": len(names)},
        )
        answer = {"id": stays.id, "folder": str(target), "moved": len(moves)}
        lib_id = lib.id
    walker._scan_finished("series", lib_id, series_id=answer["id"], **result)  # once the scanner is free again
    return answer


def _target(db: Session, series: Iterable[Series], root: Path, name: str) -> tuple[Path, Series | None]:
    """(the folder to move them into, the series whose own folder that is, if it's one's)."""
    inside = os.path.normpath(os.path.join(root, name))
    # check_name() lets no such name through; here too, as files are moved there
    if not inside.startswith(os.path.join(os.path.normpath(root), "")):
        raise CannotMerge(t("A series' folder can't have this name. Pick another one."))
    target = Path(inside)
    if target.exists():  # samefile: on Windows "one piece" is "One Piece"
        own = next((s for s in series if os.path.samefile(s.folder_path, target)), None)
        if own is None or not target.is_dir():
            raise CannotMerge(t("There is a “{name}” in {folder} already. Pick another name.", name=name, folder=root))
        return Path(own.folder_path), own
    ids = [s.id for s in series]
    if db.query(Series.id).filter(Series.folder_path == str(target), Series.id.not_in(ids)).first():
        # one whose folder is gone, kept for a while in case it comes back
        raise CannotMerge(t("Another series was in “{name}” until lately. Pick another name.", name=name))
    return target, None


def _plan(db: Session, series: Iterable[Series], target: Path) -> dict[int, tuple[Path, Path]]:
    """{series id: (where it is, where it goes)}. Two with the same name (of two library folders): the second gets
    a number."""
    out: dict[int, tuple[Path, Path]] = {}
    used: set[str] = set()
    for s in series:
        old = Path(s.folder_path)
        stem, suffix = (old.stem, old.suffix) if old.is_file() else (old.name, "")
        new, n = target / old.name, 1
        while new.name.lower() in used or new.exists() or _known(db, new):
            n += 1
            new = target / f"{stem} ({n}){suffix}"
        used.add(new.name.lower())
        out[s.id] = (old, new)
    return out


def _known(db: Session, path: Path) -> bool:
    """Whether a book is or was at this path or in it (one that's missing keeps its row for a while)."""
    inside = Book.path.startswith(f"{path}{os.sep}", autoescape=True)
    return db.query(Book.id).filter((Book.path == str(path)) | inside).first() is not None


def _rename(old: Path, new: Path) -> None:
    """Move it, waiting a moment while Windows still has one of its files open (a page being read)."""
    for left in range(3 if os.name == "nt" else 0, -1, -1):
        try:
            return os.rename(old, new)
        except PermissionError:
            if not left:
                raise
            time.sleep(0.5)


def _move(target: Path, moves: Sequence[tuple[Path, Path]], make: bool) -> None:
    """Make the folder and move them in. When one can't be moved, the ones before it go back: CannotMerge."""
    try:
        if make:
            target.mkdir()
    except OSError as e:
        raise CannotMerge(_why(e, target)) from e
    for i, (old, new) in enumerate(moves):
        try:
            _rename(old, new)
        except OSError as e:
            log.warning("Moving %s to %s failed: %s", old, new, e)
            _put_back(target, moves[:i], made=make)
            raise CannotMerge(_why(e, old)) from e


def _put_back(target: Path, moves: Sequence[tuple[Path, Path]], made: bool) -> None:
    for old, new in reversed(moves):
        try:
            _rename(new, old)
        except OSError:
            log.exception("%s couldn't be moved back to %s", new, old)
    if made:
        try:
            target.rmdir()
        except OSError:
            log.exception("%s couldn't be removed again", target)


def _why(e: OSError, path: Path) -> str:
    if e.errno == errno.EXDEV:
        return _other_drive(path)
    if isinstance(e, PermissionError):
        return t(
            "MangaVibe can't move {path}: one of its files is open, or MangaVibe's user can't write in the manga "
            "folder (PUID/PGID).",
            path=path,
        )
    return t("{path} couldn't be moved: {error}", path=path, error=e.strerror or type(e).__name__)


def _rows(
    db: Session, series: Sequence[Series], stays: Series, target: Path, moves: dict[int, tuple[Path, Path]]
) -> None:
    """The database after the move, not committed: every book under `stays`, and the other series gone."""
    others = [s for s in series if s is not stays]
    gone = [s.id for s in others]
    for s in others:
        plugins.series_merged(db, s, stays)  # both are still as they were
    db.flush()
    _own(db, stays.id, gone)
    for s in others:  # after that: what a plugin clears here is only what wasn't taken over
        plugins.run_hook(db, "on_series_deleted", s)
    db.flush()
    # placed by hand at the start of a series that goes (0): not at the start of them all, so to its own place
    db.query(Book).filter(Book.series_id.in_(gone), Book.sort_override == 0).update(
        {Book.sort_override: None}, synchronize_session=False
    )
    for s in series:
        move = moves.get(s.id)
        for bid, path in db.query(Book.id, Book.path).filter(Book.series_id == s.id).all():
            values: dict = {Book.series_id: stays.id}
            if move and (path == str(move[0]) or path.startswith(f"{move[0]}{os.sep}")):
                new = f"{move[1]}{path[len(str(move[0])) :]}"
                values.update({Book.path: new, Book.file_name: Path(new).name})
            db.query(Book).filter(Book.id == bid).update(values, synchronize_session=False)
    for sid in gone:
        forget(db, sid, [])
    db.query(Shelf).filter(Shelf.picture_series_id.in_(gone)).update(
        {Shelf.picture_series_id: stays.id}, synchronize_session=False
    )
    db.flush()
    # before `stays` gets the folder, which may be one of theirs (folder_path is unique). What's left about them goes
    # too (ON DELETE CASCADE)
    for s in others:
        db.expunge(s)
    db.query(Series).filter(Series.id.in_(gone)).delete(synchronize_session=False)
    db.expire_all()
    stays.folder_path, stays.folder_name = str(target), target.name
    if not (stays.title_romaji or stays.title_english):  # it's sorted by its folder's name
        stays.sort_title = target.name.lower()
    db.flush()


def _own(db: Session, stays: int, gone: list[int]) -> None:
    """What people and plugins gave the series that go, where the one that stays has none: favorites, statuses, custom
    tags, plugins' values."""
    statuses = _statuses(db, [stays, *gone])
    mine = {x.user_id: x for x in db.query(SeriesState).filter(SeriesState.series_id == stays)}
    for x in db.query(SeriesState).filter(SeriesState.series_id.in_(gone)).order_by(SeriesState.series_id).all():
        if (own := mine.get(x.user_id)) is None:
            own = mine[x.user_id] = SeriesState(user_id=x.user_id, series_id=stays, favorite=False)
            db.add(own)
        own.favorite = own.favorite or x.favorite
        own.book_view = own.book_view or x.book_view
        if x.last_read_at and (own.last_read_at is None or x.last_read_at > own.last_read_at):
            own.last_read_at = x.last_read_at
    for user_id, own in mine.items():
        own.reading_status = statuses.get(user_id)
    has = {tid for (tid,) in db.query(SeriesTag.tag_id).filter(SeriesTag.series_id == stays)}
    custom = db.query(SeriesTag.tag_id).join(Tag, Tag.id == SeriesTag.tag_id).filter(Tag.kind == "custom")
    for (tid,) in custom.filter(SeriesTag.series_id.in_(gone)).distinct().all():
        if tid not in has:
            db.add(SeriesTag(series_id=stays, tag_id=tid))
    for model in (PluginSeriesData, PluginField):
        kept = {(p, k) for p, k in db.query(model.plugin, model.key).filter(model.series_id == stays)}
        for row in db.query(model).filter(model.series_id.in_(gone)).order_by(model.series_id).all():
            if (row.plugin, row.key) not in kept:
                kept.add((row.plugin, row.key))
                row.series_id = stays
    db.flush()


def _statuses(db: Session, ids: Sequence[int]) -> dict[int, str]:
    """{user id: the status by hand the merged series keeps}. Only one that's true of all they have begun, as their
    reading or a status by hand says: on hold here and half read there is worked out from the books again (no status),
    and completed has to be so for every one of the series."""
    said: dict[int, dict[int, str]] = {}  # user -> series -> status
    main = {x.series_id: x.main for x in db.query(SeriesTotal).filter(SeriesTotal.series_id.in_(ids))}
    for r in db.query(SeriesRead).filter(SeriesRead.series_id.in_(ids)):
        if r.done or r.started:
            all_read = main.get(r.series_id) and r.done_main == main[r.series_id]
            said.setdefault(r.user_id, {})[r.series_id] = "completed" if all_read else "reading"
    by_hand: set[int] = set()
    for x in db.query(SeriesState).filter(SeriesState.series_id.in_(ids), SeriesState.reading_status.is_not(None)):
        if x.reading_status:
            by_hand.add(x.user_id)
            said.setdefault(x.user_id, {})[x.series_id] = x.reading_status
    out: dict[int, str] = {}
    for user_id in by_hand:
        mine = said[user_id]
        status = next(iter(mine.values()))
        if set(mine.values()) == {status} and (status != "completed" or len(mine) == len(ids)):
            out[user_id] = status
    return out


def _read_again(db: Session, lib: Library, series_id: int, target: Path) -> dict:
    """The books' numbers and order again, now that they're one series (the folder's name says which numbers in the
    files' names are the title's). The files didn't change, so none is opened. Holds the scanner's lock."""
    counts = walker._counts()  # the last full scan's must not change
    with walker._own_news(db):
        try:
            stays = db.get_one(Series, series_id)
            before = stays.updated_at
            walker.scan_series(db, lib, target, recheck_errors=False, reparse=True)
            if stays.updated_at == before:  # it saw no change, but its books are others now: what it does after one
                walker.apply_order(stays)
                stays.updated_at = now()
                plugins.run_hook(db, "on_series_scanned", stays, walker.active_books(stays))
            db.commit()
            walker._keep_news()
            walker._tell_news()
        except Exception:  # they're moved and saved: the next scan does this
            db.rollback()
            log.exception("Reading %s after the move failed", target)
            stays = db.get_one(Series, series_id)
        finally:
            walker.status.update(counts)
    books = walker.active_books(stays)
    return {"removed": False, "books": len(books), "errors": sum(1 for b in books if b.error)}
