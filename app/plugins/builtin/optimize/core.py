"""Optimize: converts a book's PNG, JPEG, BMP and TIFF pages to JPEG XL (or AVIF, WebP), lossy, to
make the files smaller. The owner starts it for one series or for every series.

The only part of the app besides Delete series that changes the owner's files, so it is careful:
- A book is converted into a new file next to the old one (a hidden `.mvopt-…` name, which scans and
  the folder watcher skip). It replaces the old file only once every page decoded, the page count
  and order are the same and the old file didn't change meanwhile. No copy is kept.
- A page that gets less than KEEP_BELOW smaller stays as it is (no quality lost for nothing). Pages
  already in a modern format, nested archives, EPUB and PDF are left alone.
- RAR and 7z can't be written: they become a .cbz with the same name.
- The swap holds the scanner's lock and updates the book's row (path, size, mtime) at once, so the
  next scan sees nothing new: reading progress, manual numbers and plugins' per-page data (e.g.
  translations) stay, since the pages are the same pages in the same order.
"""

import io
import logging
import os
import shutil
import threading
import time
import warnings
import zipfile
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple, cast

from PIL import Image, ImageChops, ImageCms, ImageOps
from sqlalchemy import Row, func
from sqlalchemy.orm import Session, aliased

from app import config
from app.plugins import Context, PluginManager
from app.plugins.builtin.optimize import notices
from app.plugins.sdk import (
    N_,
    Book,
    Library,
    Series,
    SessionLocal,
    get_setting,
    natural_key,
    read_only_mount,
    set_setting,
)
from app.scanner import archives, walker


log = logging.getLogger("mangavibe.plugin.optimize")
type Stop = Callable[[], bool]  # whether to stop now
# what optimize_book made, for swap_in: {"pages": {old name: (temp, new name)}, "path", "format": "folder"} or
# {"temp", "path", "format": "zip"}
type Result = dict[str, Any]
# what the owner started with one press of a button, kept until its last series is done (new_job)
type Job = dict[str, Any]

FORMATS = {"jxl": ("JXL", ".jxl"), "avif": ("AVIF", ".avif"), "webp": ("WEBP", ".webp")}
QUALITY = {  # each encoder's own scale: these give pages of about the same look
    "jxl": {"high": 92, "normal": 85, "small": 75},
    "avif": {"high": 80, "normal": 65, "small": 50},
    "webp": {"high": 92, "normal": 85, "small": 75},
}
CONVERT = {".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".bmp", ".tif", ".tiff"}
BOOK_FORMATS = {"zip", "rar", "7z", "folder"}
KEEP_BELOW = 0.9  # a converted page is used only if it's under 90% of the original's size
TEMP = ".mvopt-"  # hidden: the scanner and the folder watcher skip names starting with a dot
QUEUE_KEY, JOBS_KEY, TOTALS_KEY = "optimize_queue", "optimize_jobs", "optimize_totals"
TRY_AGAIN = 5.0  # seconds until the queue is tried again after a database error
THREADS = max(1, (os.cpu_count() or 2) // 2)  # leave the rest for reading

# why nothing can be written (Blocked); also the text of the notification at the end
READ_ONLY = N_(
    "The manga folder is mounted read-only, so MangaVibe can't change files. To allow it, "
    "remove `:ro` from the manga folder in the container's settings and recreate the container."
)
NO_PERMISSION = N_(
    "MangaVibe's user can't write in this folder. Give it write access to the manga folder, "
    "or set PUID/PGID to the user that owns it, and restart the container."
)
NO_SPACE = N_("Not enough free space on the drive for the new file")
OFF = N_("Optimize was switched off for the library, so the rest stayed as it was")  # Settings → Libraries (#649)
BROKE = N_("Something went wrong. MangaVibe's log says what.")  # an error of our own, not the folder's

# what the worker is doing, for status() and the badges; one worker at a time
state: dict[str, Any] = {
    "thread": None,
    "series": None,
    "series_id": None,
    "book_id": None,
    "book": 0,
    "books": 0,
    "counted": {},  # the series' books done so far: {book id: its record}, changed under _queue_lock (_count)
    "stop": False,
    "restart": False,
    "starter": None,
}
_state_lock = threading.Lock()
_queue_lock = threading.Lock()


class Skip(Exception):
    """Why a book is left as it is, in words for the owner."""


class Blocked(Skip):
    """Nothing in this folder can be changed right now (read-only, no permission, drive full). Not
    remembered as the book's result: once the owner fixes it, the books are tried again."""


# ---------------------------------------------------------------- one page


def _prepare(im: Image.Image) -> Image.Image | None:
    """The page as it looks (EXIF rotation applied), in a mode the encoders take. Colours with an
    embedded profile (Adobe RGB, CMYK…) become sRGB, since the new file has no profile. Grey pages
    saved as colour (most scans) become grey, and an alpha channel nothing uses is dropped. None:
    leave the page alone (16-bit and float images, a profile that can't be read)."""
    icc = im.info.get("icc_profile")
    im = ImageOps.exif_transpose(im)
    if im.mode in ("I", "I;16", "I;16B", "I;16L", "F"):
        return None
    if icc:
        alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
        try:
            if im.mode not in ("RGB", "RGBA", "L", "CMYK"):
                im = im.convert("RGBA" if alpha else "RGB")
            converted = ImageCms.profileToProfile(
                im,
                ImageCms.ImageCmsProfile(io.BytesIO(icc)),
                ImageCms.createProfile("sRGB"),
                outputMode="RGBA" if alpha and im.mode == "RGBA" else "RGB",
            )
            if converted is None:  # only with inPlace=True, which this isn't
                return None
            im = converted
        except Exception as e:  # noqa: BLE001 - a broken or unusual profile: keep the page rather than guess
            log.info("Page not converted: its colour profile can't be used (%s)", e)
            return None
    if im.mode not in ("RGB", "RGBA", "L", "LA"):
        im = im.convert("RGBA" if "transparency" in im.info else "RGB")
    if im.mode in ("RGBA", "LA") and im.getchannel("A").getextrema() == (255, 255):
        im = im.convert(im.mode[:-1])
    if im.mode == "RGB":
        # every pixel, not a thumbnail: a small coloured title must not be averaged away
        r, g, b = im.split()
        if max(_most_apart(r, g), _most_apart(g, b), _most_apart(r, b)) <= 8:
            im = im.convert("L")
    return im


def _most_apart(a: Image.Image, b: Image.Image) -> int:
    """How far apart two colour channels (mode L) are at the pixel where they differ most."""
    # (low, high) for a one-channel image; a tuple of such pairs only for images of several channels
    _, high = cast("tuple[int, int]", ImageChops.difference(a, b).getextrema())
    return high


def convert_page(data: bytes, fmt: str, quality: int) -> bytes | None:
    """The page in the new format, or None when it doesn't get at least 10% smaller (or can't be
    converted, e.g. a WebP over 16383 pixels). The result has been decoded once to check it."""
    try:
        with Image.open(io.BytesIO(data)) as src:
            if getattr(src, "n_frames", 1) > 1:
                return None  # animated
            src.load()
            im = _prepare(src)
            if im is None:
                return None
            out = io.BytesIO()
            name, _ = FORMATS[fmt]
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                if fmt == "jxl":
                    im.save(out, name, quality=quality, effort=7, lossless_jpeg=False, num_threads=THREADS)
                elif fmt == "avif":
                    im.save(out, name, quality=quality, speed=6, max_threads=THREADS)
                else:
                    im.save(out, name, quality=quality, method=5)
            size = im.size
    except Exception as e:  # noqa: BLE001 - Pillow's decoders and encoders on any page: keep it as it is
        log.info("Page not converted: %s: %s", type(e).__name__, e)
        return None
    new = out.getvalue()
    if len(new) >= len(data) * KEEP_BELOW:
        return None
    with Image.open(io.BytesIO(new)) as check:  # a page that doesn't decode is never written
        check.load()
        if check.size != size:
            return None
    return new


def _convertible(name: str, fmt: str) -> bool:
    ext = PurePosixPath(name.replace("\\", "/")).suffix.lower()
    return ext in CONVERT and ext != FORMATS[fmt][1]


def _renamed(name: str, fmt: str) -> str:
    p = name.rsplit(".", 1)[0]
    return p + FORMATS[fmt][1]


# ---------------------------------------------------------------- one book


def candidate(book: Book | Row) -> bool:
    """True when the book (or a row with its format, error and missing_since) is of a kind this can optimize
    (its pages decide the rest)."""
    return book.format in BOOK_FORMATS and not book.error and book.missing_since is None


def writable(folder: Path) -> None:
    """Raise Blocked when files in this folder can't be replaced."""
    if read_only_mount(folder):
        raise Blocked(READ_ONLY)
    if not os.access(folder, os.W_OK):
        raise Blocked(NO_PERMISSION)


def folder_of(series: Series) -> Path:
    """The folder the series' files are in: its own, or the library folder for a series that is one file (#628)."""
    path = Path(series.folder_path)
    return path.parent if path.is_file() else path


def _plan(book: Book, fmt: str) -> tuple[list[str], dict[str, str]]:
    """(pages, {old name: new name}) for the pages that may be converted. Raises Skip."""
    try:
        pages = archives.list_pages(book.path, book.format)
    except archives.ArchiveError as e:
        raise Skip(str(e)) from e
    if any(archives.NESTED in p for p in pages):
        raise Skip("It has archives inside it")
    entries = pages if book.format == "folder" else archives.list_entries(book.path, book.format)
    taken = {e.lower() for e in entries}
    names: dict[str, str] = {}
    for p in pages:
        if _convertible(p, fmt):
            new = _renamed(p, fmt)
            if new.lower() not in taken:  # "001.png" and "001.jpg" can't both become "001.jxl"
                names[p] = new
                taken.add(new.lower())
    if not names:
        raise Skip("Nothing to convert")
    order = [names.get(p, p) for p in pages]
    if sorted(order, key=natural_key) != order:  # a new extension must not move a page
        raise Skip("The new page names would change the page order")
    return pages, names


def optimize_book(
    book: Book, fmt: str, quality: int, should_stop: Stop = lambda: False
) -> tuple[Result, tuple[int, float]]:
    """Convert one book into hidden file(s) next to the old one. Returns (result, the old file's
    signature) for swap_in(), which puts it in place; raises Skip when there's nothing to do."""
    path = Path(book.path)
    writable(path.parent if book.format != "folder" else path)
    pages, names = _plan(book, fmt)
    before = walker.signature(path, book.format)
    # an archive is written whole; a folder's converted pages all wait as hidden files until the swap
    need = before[0] * 1.1 if book.format != "folder" else sum((path / p).stat().st_size for p in names)
    if shutil.disk_usage(path if book.format == "folder" else path.parent).free < need:
        raise Blocked(NO_SPACE)

    if book.format == "folder":
        return _convert_folder(path, names, fmt, quality, should_stop), before
    return _convert_archive(book, path, pages, names, fmt, quality, should_stop), before


def _convert_folder(folder: Path, names: dict[str, str], fmt: str, quality: int, should_stop: Stop) -> Result:
    """Each converted page as a hidden file in the folder: {old name: (hidden temp, new name)}."""
    done: dict[str, tuple[Path, str]] = {}
    try:
        for old, new in names.items():
            if should_stop():
                raise Skip("Stopped")
            out = convert_page((folder / old).read_bytes(), fmt, quality)
            if out is None:
                continue
            temp = folder / f"{TEMP}{new}"
            temp.write_bytes(out)
            done[old] = (temp, new)
    except BaseException:
        for temp, _ in done.values():
            temp.unlink(missing_ok=True)
        raise
    if not done:
        raise Skip("No page got smaller")
    return {"pages": done, "path": folder, "format": "folder"}


def _convert_archive(
    book: Book, path: Path, pages: list[str], names: dict[str, str], fmt: str, quality: int, should_stop: Stop
) -> Result:
    """The whole book as a new hidden .cbz next to the old file."""
    target = path if book.format == "zip" else path.with_suffix(".cbz")
    if target != path and target.exists():
        raise Skip(f"{target.name} is there already")
    temp = path.parent / f"{TEMP}{target.name}"
    page_set, converted = set(pages), 0
    try:
        with zipfile.ZipFile(temp, "w") as z:
            for name in archives.list_entries(str(path), book.format):
                if should_stop():
                    raise Skip("Stopped")
                data = archives.read_entry(str(path), book.format, name)
                out = convert_page(data, fmt, quality) if name in names else None
                if out is not None:
                    z.writestr(names[name], out, zipfile.ZIP_STORED)  # pictures don't compress further
                    converted += 1
                elif name in page_set:
                    z.writestr(name, data, zipfile.ZIP_STORED)
                else:
                    z.writestr(name, data, zipfile.ZIP_DEFLATED)  # e.g. ComicInfo.xml
                if out is None and name in names:
                    names = {k: v for k, v in names.items() if k != name}  # kept as it was
        if not converted:
            raise Skip("No page got smaller")
        with zipfile.ZipFile(temp) as z:  # read back what was written
            if z.testzip() is not None:
                raise Skip("The new file didn't read back correctly")
            written = sorted((n for n in z.namelist() if archives.is_image(n)), key=natural_key)
        if written != [names.get(p, p) for p in pages]:
            raise Skip("The new file doesn't have the same pages")
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return {"temp": temp, "path": target, "format": "zip"}


def swap_in(
    db: Session, book: Book, result: Result, before: tuple[int, float], should_stop: Stop = lambda: False
) -> tuple[int, int]:
    """Put the converted file(s) in place of the old ones and update the book's row, holding the
    scanner's lock so no scan reads the book halfway. Returns (bytes before, bytes after)."""
    while not walker._lock.acquire(timeout=5):  # a full scan is running: wait for it
        if should_stop():
            _discard(result)
            raise Skip("Stopped")
    try:
        if should_stop():  # the last moment the old file is still there
            _discard(result)
            raise Skip("Stopped")
        old, series = Path(book.path), book.series
        one_file = result["format"] != "folder" and series.folder_path == book.path  # the series is this file (#628)
        try:
            same = walker.signature(old, book.format) == before
        except OSError:
            same = False
        if not same:
            _discard(result)
            raise Skip("The file changed while it was being converted")
        if (
            one_file
            and db.query(Series.id).filter(Series.folder_path == str(result["path"]), Series.id != series.id).first()
        ):  # one whose file is gone, kept for a while in case it comes back
            _discard(result)
            raise Skip(f"Another series was {result['path'].name}")
        if result["format"] == "folder":
            _swap_pages(db, book, old, result)
        else:
            new_path = result["path"]
            _retry(os.replace, result["temp"], new_path)
            if new_path != old:
                try:
                    _retry(old.unlink)  # the .cbr/.cb7 the .cbz replaces
                except OSError:
                    new_path.unlink(missing_ok=True)  # never leave the book there twice
                    raise
        new_path = result["path"]
        book.path, book.file_name, book.format = str(new_path), new_path.name, result["format"]
        book.file_size, book.mtime = walker.signature(new_path, book.format)
        if one_file:
            series.folder_path = str(new_path)  # its .cbr may be a .cbz now: still the same series
        db.commit()  # the scan that the change starts finds the book unchanged
    finally:
        walker._lock.release()
    shutil.rmtree(config.PAGES_DIR / str(book.id), ignore_errors=True)  # cached pages of the old file
    archives._pages_cached.cache_clear()
    return before[0], book.file_size  # the whole book (for a folder: all its pages)


def _swap_pages(db: Session, book: Book, folder: Path, result: Result) -> None:
    """A folder book: each new page in, then its old one out. A page whose old file can't be removed
    loses its new one again, so no page is ever there twice. If that happens after some pages were
    swapped, the book's row is updated to the folder as it is (those pages stay converted)."""
    moved = 0
    try:
        for name, (temp, new) in result["pages"].items():
            _retry(os.replace, temp, folder / new)
            try:
                _retry((folder / name).unlink)
            except OSError:
                (folder / new).unlink(missing_ok=True)
                raise
            moved += 1
    except OSError as e:
        if moved:
            book.file_size, book.mtime = walker.signature(folder, "folder")
            db.commit()
        raise Skip(f"{moved} of {len(result['pages'])} pages were replaced; one couldn't be ({e})") from e
    finally:
        _discard(result)  # whatever wasn't moved in


def _retry(fn: Callable[..., object], *args: object, tries: int = 5) -> None:
    """fn(*args), waiting a moment if Windows still has the file open (a page being read)."""
    for i in range(tries):
        try:
            fn(*args)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(1)


def _discard(result: Result) -> None:
    if result["format"] == "folder":
        for temp, _ in result["pages"].values():
            temp.unlink(missing_ok=True)
    else:
        result["temp"].unlink(missing_ok=True)


def clean_leftovers(path: Path) -> None:
    """Hidden files a crash left behind in a series folder, or of the one file that is the series (#628)."""
    if path.is_file():
        for name in {path.name, path.with_suffix(".cbz").name}:
            (path.parent / f"{TEMP}{name}").unlink(missing_ok=True)
        return
    for dirpath, _, files in os.walk(path):
        for f in files:
            if f.startswith(TEMP):
                Path(dirpath, f).unlink(missing_ok=True)


# ---------------------------------------------------------------- the queue


def records(ctx: Context, series: Series | int) -> dict[str, dict]:
    """{book id: what happened to it} for a series: {"size", "mtime", "before", "after"} or "error"."""
    return ctx.get_series_data(series, "books", {}) or {}


def todo(book: Book | Row, rec: dict | None, retry: bool = False) -> bool:
    """Whether a book still needs optimizing: never tried at its current file, or it failed and the
    owner asks again (retry). A book that was optimized or had nothing to convert is done."""
    if not candidate(book):
        return False
    if rec is None or rec.get("size") != book.file_size or rec.get("mtime") != book.mtime:
        return True
    return retry and "error" in rec


def queue() -> list[int]:
    """The series ids waiting, read fresh (not from a long-lived session's cache)."""
    with SessionLocal() as db:
        return list(get_setting(db, QUEUE_KEY, []) or [])


def _edit_queue(
    change: Callable[[list[int], list[Job]], tuple[list[int], list[Job]]], counted: dict[int, dict] | None = None
) -> None:
    """Change the queue and the jobs in one step: the worker and the buttons both change them, so each
    reads them fresh and writes them back under one lock (no change of the other is lost). `counted`:
    state["counted"] from then on, set only once the change is saved."""
    with _queue_lock, SessionLocal() as db:
        # copies: a value changed in place isn't seen as changed, so it wouldn't be saved
        q, jobs = change(list(get_setting(db, QUEUE_KEY, []) or []), deepcopy(get_setting(db, JOBS_KEY, []) or []))
        set_setting(db, QUEUE_KEY, q)
        set_setting(db, JOBS_KEY, jobs)
        db.commit()
        if counted is not None:
            state["counted"] = counted


def _keep_trying[T](step: Callable[[], T], should_stop: Stop) -> T | None:
    """step(), again every few seconds while the database refuses it (e.g. locked by a long write elsewhere): the
    worker mustn't end with series still queued. None when it's stopped before that works."""
    while True:
        try:
            return step()
        except Exception as e:  # noqa: BLE001 - whatever it is, the queue is still there to go on with
            log.warning("Optimize can't use its queue, trying again: %s: %s", type(e).__name__, e)
        until = time.monotonic() + TRY_AGAIN
        while time.monotonic() < until:
            if should_stop():
                return None
            time.sleep(0.1)


def new_job(kind: str, target: int | None = None, name: str = "", blocked: str = "") -> Job:
    """One press of a button, for the notification at its end. `kind`: "series" (`target` its id), "library"
    (its id) or "all"; `name`: the series' or library's; `blocked`: why some series were left out from the start."""
    return {
        "kind": kind,
        "target": target,
        "name": name,
        "left": [],  # its series that aren't done yet
        "books": 0,  # made smaller
        "saved": 0,  # bytes
        "failed": [],  # ids of the books that couldn't be: one that's retried (also after a restart) counts once
        "blocked": blocked,  # why nothing could be written, the first reason
    }


def add_to_queue(series_ids: list[int], job: Job, first: bool = False) -> int:
    """Queue series (first: before the others) for `job`. Returns how many weren't queued yet. When all of
    them were, there's a new job only for a series' own button: it gets its notification although Optimize
    all would come to it too."""
    added: list[int] = []

    def change(q: list[int], jobs: list[Job]) -> tuple[list[int], list[Job]]:
        added.extend(s for s in series_ids if s not in q)
        mine = next((j for j in jobs if (j["kind"], j["target"]) == (job["kind"], job["target"])), None)
        if mine is None and (added or job["kind"] == "series"):
            mine = job
            jobs.append(mine)
            if job["kind"] == "series" and state["series_id"] == job["target"]:
                for book_id, rec in state["counted"].items():  # Optimize all did some of its books already
                    _add(mine, book_id, rec)
        if mine is not None:  # pressed again while it runs: still one job, one notification
            mine["left"] += [s for s in series_ids if s not in mine["left"]]
            mine["blocked"] = mine["blocked"] or job["blocked"]
        if first:
            return list(series_ids) + [s for s in q if s not in series_ids], jobs
        return q + added, jobs

    _edit_queue(change)
    return len(added)


def asked_for(db: Session, series_id: int) -> bool:
    """Whether the series was started with its own button and isn't done (not one Optimize all will come to:
    its button still works, and puts it first)."""
    return any(j["kind"] == "series" and series_id in j["left"] for j in get_setting(db, JOBS_KEY, []) or [])


def _add(job: Job, book_id: int, rec: dict) -> None:
    """Add what happened to a book to a job."""
    job["failed"] = [b for b in job["failed"] if b != book_id]
    if "error" in rec:
        job["failed"].append(book_id)
    elif rec["before"] != rec["after"]:
        job["books"] += 1
        job["saved"] += rec["before"] - rec["after"]


def _count(series_id: int, book_id: int, rec: dict) -> None:
    """Add what happened to a book to the jobs its series is in, and keep it for one that starts meanwhile."""

    def change(q: list[int], jobs: list[Job]) -> tuple[list[int], list[Job]]:
        for j in jobs:
            if series_id in j["left"]:
                _add(j, book_id, rec)
        return q, jobs

    _edit_queue(change, counted=state["counted"] | {book_id: rec})


def _finish(series_id: int, blocked: str) -> list[Job]:
    """Take the series off the queue and its jobs. Returns the jobs that are done with it."""
    done: list[Job] = []

    def change(q: list[int], jobs: list[Job]) -> tuple[list[int], list[Job]]:
        for j in jobs:
            if series_id in j["left"]:
                j["left"].remove(series_id)
                j["blocked"] = j["blocked"] or blocked
                if not j["left"]:
                    done.append(j)
        return [s for s in q if s != series_id], [j for j in jobs if j["left"]]

    _edit_queue(change, counted={})
    return done


def totals(db: Session) -> dict[str, int]:
    return get_setting(db, TOTALS_KEY, {"books": 0, "before": 0, "after": 0}) or {}


def series_to_optimize(db: Session, shelf_id: int | None = None) -> list[int]:
    """Ids of series with books that may still be optimized (not done at their current file), in
    title order; with `shelf_id` only that library's (a Shelf). Not the ones of libraries Optimize is off for
    (#649). A few queries, however big the library."""
    from app.plugins.sdk import PluginSeriesData, plugin_series

    recs = dict(
        db.query(PluginSeriesData.series_id, PluginSeriesData.value).filter(
            PluginSeriesData.plugin == "optimize", PluginSeriesData.key == "books"
        )
    )
    rows = (
        db.query(Book.id, Book.series_id, Book.format, Book.error, Book.missing_since, Book.file_size, Book.mtime)
        .join(Series, Book.series_id == Series.id)
        .filter(Series.missing_since.is_(None), *plugin_series(db, "optimize"))
        .order_by(Series.sort_title, Series.id)
    )
    if shelf_id is not None:  # the library a series shows in: the one it was moved to, else its folder's
        # by another name: plugin_series() looks up the series' folder in a query of its own, which SQLAlchemy would
        # take for this one
        place = aliased(Library)
        rows = rows.join(place, Series.library_id == place.id).filter(
            func.coalesce(Series.shelf_id, place.shelf_id) == shelf_id
        )
    out: list[int] = []
    seen: set[int] = set()
    for b in rows:
        series_recs = recs.get(b.series_id)
        if b.series_id not in seen and todo(b, series_recs.get(str(b.id)) if isinstance(series_recs, dict) else None):
            seen.add(b.series_id)
            out.append(b.series_id)
    return out


def start(plugin_ctx: Context) -> None:
    """Start the worker. One that is still running may be past its last look at the queue, or
    stopping (Stop, Reload plugins): it starts a new one for the queue when it ends."""
    with _state_lock:
        state["starter"] = plugin_ctx
        t = state["thread"]
        if t is not None and t.is_alive():
            state["restart"] = True
            return
        state["stop"] = False
        state["thread"] = plugin_ctx.run_in_thread(_work)


def stop() -> None:
    with _state_lock:
        state["stop"], state["restart"] = True, False
    _edit_queue(lambda q, jobs: ([], []))  # the jobs too: the owner stopped them, so nothing to tell


def running() -> bool:
    t = state["thread"]
    return t is not None and t.is_alive()


def _work(ctx: Context) -> None:
    should_stop = lambda: state["stop"] or ctx.should_stop()
    try:
        while not should_stop():
            q = _keep_trying(queue, should_stop)
            if not q:
                break
            sid = q[0]
            try:
                outcome = _optimize_series(ctx, sid, should_stop)
            except Exception as e:
                ctx.db.rollback()
                if _keep_trying(lambda sid=sid: _gone(sid), should_stop):  # its rows went while it was worked on
                    log.info("Series %s went while it was being optimized (%s)", sid, type(e).__name__)
                else:
                    log.exception("Optimizing series %s failed", sid)
                outcome = Outcome(blocked=BROKE)
            if should_stop():
                break
            if outcome.again:
                continue
            # deleted or hidden, before it or meanwhile: nothing went wrong with it, and there's nothing to link to
            gone = _keep_trying(lambda sid=sid: _gone(sid), should_stop)
            if gone is None:  # stopped
                break
            blocked = "" if gone else outcome.blocked
            done = _keep_trying(lambda sid=sid, blocked=blocked: _finish(sid, blocked), should_stop)
            for job in done or []:
                if not (gone and job["kind"] == "series"):
                    notices.send(ctx, job)
    finally:
        with _queue_lock:
            state.update(series=None, series_id=None, book_id=None, book=0, books=0, counted={})
        with _state_lock:
            starter, restart = state.get("starter"), state["restart"]
            state["restart"] = False
            # the plugin object that asked must still be the one switched on (not reloaded or off)
            if restart and starter is not None and plugins_manager().get("optimize") is starter.plugin:
                state["stop"] = False
                state["thread"] = starter.run_in_thread(_work)


def plugins_manager() -> PluginManager:
    from app.plugins import manager

    return manager


class Outcome(NamedTuple):
    """How a series went, once it wasn't stopped."""

    again: bool = False  # the owner asked for it again while it ran (to retry failed books): do it once more
    blocked: str = ""  # why its (other) books weren't done: they couldn't be written, or Optimize is off for them


def _gone(series_id: int) -> bool:
    """Whether the series was deleted or hidden (its folder is gone), read fresh."""
    with SessionLocal() as db:
        return not db.query(Series.id).filter(Series.id == series_id, Series.missing_since.is_(None)).first()


def _optimize_series(ctx: Context, series_id: int, should_stop: Stop) -> Outcome:
    """Optimize the series' books that need it."""
    from app.plugins.builtin.optimize import settings_of
    from app.plugins.sdk import plugin_works_on

    series = ctx.db.get(Series, series_id)
    if series is None or series.missing_since is not None:  # hidden since it was queued: its files stay as they are
        return Outcome()

    def off() -> bool:
        """Whether Optimize was switched off for its library (#649), read fresh: also while a book is converted."""
        with SessionLocal() as db:
            return not plugin_works_on(db, "optimize", series_id)

    if off():
        ctx.set_series_data(series, "retry", None)
        ctx.db.commit()
        return Outcome(blocked=OFF)
    fmt, quality = settings_of(ctx)
    clean_leftovers(Path(series.folder_path))
    recs = records(ctx, series)
    retry = bool(ctx.get_series_data(series, "retry"))  # "Optimize this series" retries failed books
    books = [b for b in series.books if todo(b, recs.get(str(b.id)), retry)]
    books.sort(key=lambda b: b.sort_index)
    with _queue_lock:  # add_to_queue reads which series it is and what's counted together
        if state["series_id"] != series.id:  # else once more (Outcome.again)
            state["counted"] = {}
        state.update(series=series.folder_name, series_id=series.id, books=len(books), book=0)
    blocked = ""
    for i, book in enumerate(books, start=1):
        if should_stop():
            return Outcome()
        state.update(book=i, book_id=book.id)
        try:
            rec = _optimize_one(ctx, book, fmt, quality, lambda: should_stop() or off())
        except Blocked as e:  # read-only, no permission, drive full: the other books won't do better
            blocked = str(e)
            break
        if rec is None and not should_stop():  # off for its library now: this book and the others stay as they are
            blocked = OFF
            break
        if rec is None:  # stopped: try it again next time
            return Outcome()
        recs[str(book.id)] = rec
        ctx.set_series_data(series, "books", dict(recs))
        ctx.db.commit()
        _keep_trying(lambda book_id=book.id, rec=rec: _count(series_id, book_id, rec), should_stop)
    ctx.db.commit()  # a fresh read: the button may have asked again meanwhile
    if ctx.get_series_data(series, "retry") and not retry:
        return Outcome(again=True)
    ctx.set_series_data(series, "retry", None)
    ctx.db.commit()
    return Outcome(blocked=blocked)


def _optimize_one(ctx: Context, book: Book, fmt: str, quality: int, should_stop: Stop) -> dict | None:
    """Optimize a book and say what happened, as its record. None when it was stopped. Raises Blocked when
    nothing can be written there now (not remembered, so it's tried again later)."""
    t0 = time.monotonic()
    try:
        result, before = optimize_book(book, fmt, quality, should_stop)
        old, new = swap_in(ctx.db, book, result, before, should_stop)
    except Blocked as e:
        ctx.db.rollback()
        log.warning("Not optimized: %s: %s", book.path, e)
        raise
    except Skip as e:
        if str(e) == "Stopped":
            return None
        ctx.db.rollback()
        ctx.db.refresh(book)
        if str(e) in ("Nothing to convert", "No page got smaller"):
            return {
                "size": book.file_size,
                "mtime": book.mtime,
                "before": book.file_size or 0,
                "after": book.file_size or 0,
            }
        log.info("Not optimized: %s: %s", book.path, e)
        return {"size": book.file_size, "mtime": book.mtime, "error": str(e)}
    except Exception as e:
        ctx.db.rollback()
        log.exception("Optimizing %s failed", book.path)
        return {"size": book.file_size, "mtime": book.mtime, "error": f"{type(e).__name__}: {e}"}
    t = totals(ctx.db)
    set_setting(
        ctx.db,
        TOTALS_KEY,
        {"books": t.get("books", 0) + 1, "before": t.get("before", 0) + old, "after": t.get("after", 0) + new},
    )
    size = notices.size
    log.info("Optimized %s: %s -> %s in %.0fs", book.file_name, size(old), size(new), time.monotonic() - t0)
    return {"size": book.file_size, "mtime": book.mtime, "before": old, "after": new}
