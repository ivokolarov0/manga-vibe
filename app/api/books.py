"""Book info, page images, thumbnails, reading progress and plugin overlays."""

import contextlib
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, TypeGuard

import anyio
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app import images, spines, users
from app.posters import MAX_UPLOAD
from app.i18n import t
from app.api.common import (
    IMMUTABLE,
    Route,
    book_dict,
    book_error,
    book_label,
    check_book_number,
    continue_target,
    display_title,
    emit_reading_events,
    ensure_inside_library,
    error_text,
    get_or_404,
    my_progress,
    neighbours,
    next_unread,
    retry_on_conflict,
    status_of,
    title_lang,
)
from app.users import manage
from app.db import SessionLocal, get_db
from app.direction import reading_direction
from app.models import Book, OverlayHidden, Progress, Series
from app.plugins import Box, Context, Overlay, Plugin, action_result, implements, manager as plugins
from app.scanner import archives
from app.scanner.walker import apply_order
from app.times import aware, now

router = APIRouter(prefix="/api/books", route_class=Route)
log = logging.getLogger("mangavibe.plugins")


def _neighbour_label(db: Session, other: Book, book: Book) -> str:
    """The next or previous book's label; from another series (a reading list), with the series' title."""
    label = book_dict(other)["label"]
    if other.series_id == book.series_id:
        return label
    return f"{display_title(db.get_one(Series, other.series_id), title_lang(db))} · {label}"


@router.get("/{book_id}")
def get_book(book_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    """The book, for the reader. Its next and previous book are the series' (in reading order), unless a
    plugin's book_neighbours() says otherwise for the reader's query (e.g. ?list=5, a reading list: then
    `keep` is the query to keep on those books' addresses and `follows` what it follows)."""
    b = get_or_404(db, Book, book_id)
    s = db.get_one(Series, b.series_id)
    other = plugins.book_neighbours(db, b, request) if request.query_params else None
    if other:
        nxt, prev = other.get("next"), other.get("prev")
    else:
        prev, nxt = neighbours(db, b)
    p = db.query(Progress).filter_by(book_id=b.id, user_id=users.current_id()).one_or_none()
    latest = _latest_in_series(db, b.series_id)
    after, after_page = next_unread(db, b)
    going_on, going_on_page = continue_target(db, b.series_id)
    off = plugins.off_for(db, [b.series_id]).get(b.series_id, set())  # the ones off for its library (#649)
    here = [p for p in plugins.enabled() if p.id not in off]
    return {
        **book_dict(b, p),
        "series_title": display_title(s, title_lang(db)),
        # the newest place saved in the series: the reader sends it back with its saves (#430)
        "read_at": _read_at(latest),
        # where Continue goes once this book is finished, None: nowhere (the pages behind the reader show it
        # as soon as the reader closes, #643)
        "after": {
            "book_id": after.id,
            "page": after_page,
            "label": book_label(after),
            "page_count": after.page_count,
        }
        if after
        else None,
        # where Continue goes in the series now, None: all is read. A Continue link may be from a page that's out
        # of date: the reader opens this place instead (#644)
        "continue": {"book_id": going_on.id, "page": going_on_page} if going_on else None,
        "reader_mode": reading_direction(db, s)[0],  # the series' own, or worked out (app/direction.py)
        # two pages side by side (#276): printed right to left (Japanese manga, and when it isn't known)
        # or left to right (Korean and Chinese books). The reader can swap it per series.
        "right_to_left": (s.country_of_origin or "JP").upper() == "JP",
        "next": {"id": nxt.id, "label": _neighbour_label(db, nxt, b)} if nxt else None,
        "prev": {"id": prev.id, "label": _neighbour_label(db, prev, b)} if prev else None,
        # a plugin's order (Plugin API 59, book_neighbours): the query to keep, and what it follows
        "keep": (other or {}).get("keep") or "",
        "follows": (other or {}).get("label") or "",
        # reader toggles for plugins that draw over pages, and their buttons for this book
        "overlays": [
            {"plugin": p.id, "name": t(p.name or p.id), "label": t(p.overlay_label)} for p in overlay_plugins(here)
        ],
        "plugins_off": sorted(off),  # for scripts (MangaVibe.worksOn)
        "hidden_boxes": db.query(OverlayHidden).filter_by(book_id=b.id).count(),
        # the plugin whose reader shows this book (e.g. a light novel), or None: the page reader
        "reader": (r.id if (r := plugins.reader_for(b.format)) else None),
        # who draws its pages (the reader:images job, #211): the plugin doing it, then the built-in one
        "image_readers": [p.id for p in plugins.doing("reader:images")] or ["image-reader"],
        "actions": [
            {
                "plugin": p.id,
                "name": t(p.name or p.id),
                "key": a.key,
                "label": t(a.label),
                "confirm": t(a.confirm) if a.confirm else a.confirm,
            }
            for p in here
            for a in p.book_actions
        ],
    }


def overlay_plugins(found: list[Plugin]) -> list[Plugin]:
    """The ones that draw over pages, of these plugins (the ones on for the book: enabled_for())."""
    return [p for p in found if p.overlay_label and implements(p, "page_overlay")]


def _box_dict(b: Box | dict) -> dict:
    if isinstance(b, dict):
        b = Box(**{k: b[k] for k in ("x", "y", "w", "h", "text", "title", "cls") if k in b})
    clamp = lambda v: max(0.0, min(1.0, float(v)))
    x, y = clamp(b.x), clamp(b.y)
    return {
        "id": f"{x:.3f},{y:.3f}",  # where it is: what the owner's "hide" remembers
        "x": x,
        "y": y,
        "w": clamp(b.w),
        "h": clamp(b.h),
        "text": str(b.text or ""),
        "title": str(b.title or ""),
        "cls": str(b.cls or ""),
    }


@router.get("/{book_id}/overlays/{n}")
def page_overlays(
    book_id: int, n: int, plugins_: str = Query("", alias="plugins"), db: Session = Depends(get_db)
) -> dict:
    """What the plugins draw over page n. `plugins` (comma-separated ids) limits it to the
    overlays the reader has switched on. A plugin that fails gives a layer with only a message."""
    b = get_or_404(db, Book, book_id)
    if not 0 <= n < b.page_count:
        raise HTTPException(404, "No such page")
    wanted = {x for x in plugins_.split(",") if x}
    hidden = {(h.plugin, h.box) for h in db.query(OverlayHidden).filter_by(book_id=b.id, page=n)}
    layers: list[dict] = []
    for p in overlay_plugins(plugins.enabled_for(db, b.series_id)):
        if wanted and p.id not in wanted:
            continue
        try:
            result = p.page_overlay(Context(p, db), b, n)
            db.commit()
        except Exception as e:
            db.rollback()
            log.exception("Plugin %s failed in page_overlay", p.id)
            result = Overlay(message=f"{p.name or p.id} failed: {type(e).__name__}")
        if result is None:
            continue
        try:
            boxes = [_box_dict(x) for x in result.boxes]
        except (TypeError, ValueError, KeyError, AttributeError):
            log.exception("Plugin %s returned a broken box", p.id)
            boxes = []
        for box in boxes:
            box["hidden"] = (p.id, box["id"]) in hidden
        layers.append(
            {
                "plugin": p.id,
                "pending": bool(result.pending),
                "message": str(result.message or ""),
                "note": str(getattr(result, "note", "") or ""),
                "speech": str(getattr(result, "speech", "") or ""),
                "boxes": boxes,
            }
        )
    return {"page": n, "layers": layers}


class HideBody(BaseModel):
    plugin: str
    box: str
    hidden: bool = True


@router.put("/{book_id}/overlays/{n}/hidden")
def hide_box(book_id: int, n: int, body: HideBody, db: Session = Depends(get_db)) -> dict:
    """Hide (or show again) one overlay box on page n. Returns how many are hidden in the book."""
    b = get_or_404(db, Book, book_id)
    if not 0 <= n < b.page_count:
        raise HTTPException(404, "No such page")
    row = db.query(OverlayHidden).filter_by(book_id=b.id, plugin=body.plugin, page=n, box=body.box).one_or_none()
    if body.hidden and row is None:
        db.add(OverlayHidden(book_id=b.id, plugin=body.plugin, page=n, box=body.box))
    elif not body.hidden and row is not None:
        db.delete(row)
    db.commit()
    return {"hidden_boxes": db.query(OverlayHidden).filter_by(book_id=b.id).count()}


@router.delete("/{book_id}/overlays/hidden")
def show_hidden_boxes(book_id: int, db: Session = Depends(get_db)) -> dict:
    """Show every hidden box of the book again."""
    b = get_or_404(db, Book, book_id)
    count = db.query(OverlayHidden).filter_by(book_id=b.id).delete()
    db.commit()
    return {"shown": count, "hidden_boxes": 0}


@router.post("/{book_id}/actions/{plugin_id}/{action_key}", dependencies=[manage])
def run_book_action(book_id: int, plugin_id: str, action_key: str, db: Session = Depends(get_db)) -> dict:
    b = get_or_404(db, Book, book_id)
    p = plugins.get_for(db, plugin_id, b.series_id)
    if p is None or action_key not in {a.key for a in p.book_actions}:
        raise HTTPException(404, "Action not found")
    try:
        result = p.run_book_action(Context(p, db), action_key, b)
        db.commit()
    except Exception as e:
        db.rollback()
        log.exception("Plugin %s failed in run_book_action(%r)", p.id, action_key)
        raise HTTPException(500, t("Plugin error: {error}", error=error_text(e))) from None
    return action_result(result)


@router.get("/{book_id}/thumbnail")
def thumbnail(
    book_id: int, db: Session = Depends(get_db, scope="function")
) -> FileResponse:  # closed before the file is sent
    b = get_or_404(db, Book, book_id)
    if not b.thumbnail_path or not Path(b.thumbnail_path).is_file():  # a lost file: the next scan makes it again
        raise HTTPException(404, "No thumbnail")
    return FileResponse(b.thumbnail_path, headers={"Cache-Control": IMMUTABLE})


# ---------------------------------------------------------------- a book's own pictures on the shelf
# (app/spines.py; kind: one of its KINDS)


def _shelf_picture(db: Session, book_id: int, kind: str) -> FileResponse:
    b = get_or_404(db, Book, book_id)
    path = spines.path_of(b.id, kind)
    if not spines.picture_of(b, kind) or not path.is_file():
        raise HTTPException(404, spines.KINDS[kind]["none"])
    return FileResponse(path, media_type="image/webp", headers={"Cache-Control": IMMUTABLE})


def _save_shelf_picture(db: Session, book_id: int, kind: str, file: UploadFile) -> dict:
    b = get_or_404(db, Book, book_id)
    data = file.file.read(MAX_UPLOAD + 1)  # never read more than the limit into memory
    try:
        spines.save_spine_bytes(b, data, kind)
    except spines.SpineError as e:
        raise HTTPException(400, str(e)) from None
    db.commit()
    return {"ok": True, f"{kind}_picture": spines.picture_of(b, kind)}


def _remove_shelf_picture(db: Session, book_id: int, kind: str) -> dict:
    b = get_or_404(db, Book, book_id)
    spines.remove_spine(b, kind)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- the shelf's spine (#337, step 3)


@router.get("/{book_id}/spine")
def spine_picture(book_id: int, db: Session = Depends(get_db, scope="function")) -> FileResponse:
    """The book's own spine picture (app/spines.py); 404 when it has none."""
    return _shelf_picture(db, book_id, "spine")


@router.post("/{book_id}/spine", dependencies=[manage])
def upload_spine(book_id: int, file: UploadFile = File(...), db: Session = Depends(get_db)) -> dict:
    """A picture of the book's spine, for the shelf: checked and re-encoded, the original isn't kept."""
    return _save_shelf_picture(db, book_id, "spine", file)


@router.delete("/{book_id}/spine", dependencies=[manage])
def delete_spine(book_id: int, db: Session = Depends(get_db)) -> dict:
    return _remove_shelf_picture(db, book_id, "spine")


class SpineFrom(BaseModel):
    spine_from: Literal["volume", "series"] | None  # None: as the series says


@router.patch("/{book_id}/spine", dependencies=[manage])
def set_spine_from(book_id: int, body: SpineFrom, db: Session = Depends(get_db)) -> dict:
    """Which cover the book's spine is cut from when it has no picture of its own."""
    b = get_or_404(db, Book, book_id)
    b.spine_from = body.spine_from
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- the book's front on the shelf (#351, step 3)
# the same as its spine, a choice of its own: an upright picture of the front, or which cover it shows


@router.get("/{book_id}/cover")
def cover_picture(book_id: int, db: Session = Depends(get_db, scope="function")) -> FileResponse:
    """The book's own cover picture for the shelf (app/spines.py); 404 when it has none. Not the
    thumbnail: that's the first page."""
    return _shelf_picture(db, book_id, "cover")


@router.post("/{book_id}/cover", dependencies=[manage])
def upload_cover(book_id: int, file: UploadFile = File(...), db: Session = Depends(get_db)) -> dict:
    """A picture of the book's front, for the shelf: checked and re-encoded, the original isn't kept."""
    return _save_shelf_picture(db, book_id, "cover", file)


@router.delete("/{book_id}/cover", dependencies=[manage])
def delete_cover(book_id: int, db: Session = Depends(get_db)) -> dict:
    return _remove_shelf_picture(db, book_id, "cover")


class CoverFrom(BaseModel):
    cover_from: Literal["volume", "series"] | None  # None: as the series says


@router.patch("/{book_id}/cover", dependencies=[manage])
def set_cover_from(book_id: int, body: CoverFrom, db: Session = Depends(get_db)) -> dict:
    """Which cover the book's front shows when it has no picture of its own."""
    b = get_or_404(db, Book, book_id)
    b.cover_from = body.cover_from
    db.commit()
    return {"ok": True}


# Pages are read and resized by at most this many threads at once. A request waiting for one of them
# waits in the event loop, not on one of the web server's 40 worker threads: a long vertical strip
# asks for dozens of pages at once, and those used to take every thread (and before that every
# database connection) and froze the rest of the app until they were done.
PAGE_THREADS = anyio.CapacityLimiter(4)
# Small pictures of pages (All pages on the series page, the reader's page grid) are asked for a hundred at a
# time. At most this many of them are in line for a page thread, so the page being read waits for one or two
# of them at most, not for all. They take this first, then a page thread.
SMALL_PICTURES = anyio.CapacityLimiter(3)
SMALL_WIDTH = 200  # up to this wide: THUMB_W in js/reader.js


def _page_source(book_id: int) -> tuple[int, str, str, float]:
    """(id, path, format, mtime) of a readable book, with its own short database session."""
    with SessionLocal() as db:
        b = get_or_404(db, Book, book_id)
        path = str(ensure_inside_library(db, b.path))
        if b.error:
            raise HTTPException(409, book_error(b))
        return b.id, path, b.format, b.mtime


def _page_bytes(
    book_id: int, path: str, fmt: str, mtime: float, n: int, w: int | None, view: images.PageView = images.PLAIN
) -> tuple[bytes, str]:
    """(bytes, mime) of page n, resized to width w when given; with a view (images.PageView: cropped,
    a half, turned), made that way, at width w or, without one, at the page's own size."""
    if w or view != images.PLAIN:
        return images.cached_resized_page(
            book_id, n, w or 0, mtime, lambda: archives.read_page(path, fmt, n)[0], view
        ), "image/webp"
    data, mime = archives.read_page(path, fmt, n)
    if mime not in archives.WEB_MIME:  # e.g. TIFF, JPEG XL: browsers can't show it, convert
        data, mime = images.resize(data, 100_000), "image/webp"
    return data, mime


@router.get("/{book_id}/pages/{n}")
async def page(
    book_id: int,
    n: int,
    request: Request,
    w: int | None = None,
    crop: Literal["all", "sides"] | None = None,
    half: Literal["left", "right"] | None = None,
    turn: bool = False,
) -> Response:
    """Page n of the book. w: resized to that width (WebP). crop: the page's plain white or black
    borders cut off first, all four sides or only left and right (the reader's Crop borders, #397).
    half: only that half of a double page; turn: turned a quarter clockwise (the reader's Wide pages,
    #398). With any of those and no w, the page that way at its own size. Without, always whole."""
    bid, path, fmt, mtime = await run_in_threadpool(_page_source, book_id)
    view = images.PageView(crop, half, turn)
    etag = f'"{bid}-{int(mtime)}-{n}-{w or 0}{view.suffix}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304)
    if w:
        w = max(200, min(w, 4000))
    try:
        async with SMALL_PICTURES if w and w <= SMALL_WIDTH else contextlib.nullcontext(), PAGE_THREADS:
            # the reader stops loading pages it no longer needs (preloads after a jump): one that
            # waited here for its turn while the browser let it go isn't read and resized for nobody
            if await request.is_disconnected():
                return Response(status_code=499)
            data, mime = await anyio.to_thread.run_sync(_page_bytes, bid, path, fmt, mtime, n, w, view)
    except archives.ArchiveError as e:
        raise HTTPException(409, str(e)) from None
    except IndexError:
        raise HTTPException(404, "No such page") from None
    except FileNotFoundError:
        raise HTTPException(404, "File is missing (moved or share not mounted?)") from None
    return Response(data, media_type=mime, headers={"Cache-Control": IMMUTABLE, "ETag": etag})


class ProgressBody(BaseModel):
    page: int
    completed: bool | None = None
    # the reader saving the place being read (a page read, #394), not a Read / Unread button. A save
    # without it and without `completed` counts as the reader's too (older pages and scripts)
    reader: bool = False
    # only forward (#406: reading saved offline, sent when back online): a page that isn't further than the
    # one saved, or a book read already, changes nothing, so reading done meanwhile elsewhere stays
    only_forward: bool = False
    # reading on several devices (#430): the reader that saves (a random id per browser tab or app), and the newest
    # place in the series it knows of (read_at, then its own saves' updated_at). A page behind where another
    # device read on to meanwhile is refused (kept: true, and moved: where): that device was left open on an
    # old page (_further_elsewhere).
    device: str | None = Field(None, max_length=64)
    since: str | None = Field(None, max_length=64)


def _stamp(d: datetime | None) -> str | None:
    u = aware(d)
    return u.isoformat() if u else None


def _since(value: str | None) -> datetime | None:
    """The time a reader sent back (one of _stamp's), or None (none, or not a time)."""
    try:
        return aware(datetime.fromisoformat(value)) if value else None
    except ValueError:
        return None


def _latest_in_series(db: Session, series_id: int) -> Progress | None:
    """The current user's place saved last in the series, in a book that can be read (as Continue's)."""
    return (
        db.query(Progress)
        .join(Book, Book.id == Progress.book_id)
        .filter(
            Book.series_id == series_id,
            my_progress(),
            Book.missing_since.is_(None),
            Book.hidden.is_(False),
            Book.error.is_(None),
        )
        .order_by(Progress.updated_at.desc())
        .first()
    )


def _further_elsewhere(
    db: Session,
    b: Book,
    page: int,
    since: datetime | None,
    device: str | None,
    p: Progress | None,
    latest: Progress | None,
) -> dict | None:
    """Where another device read on to, past page `page` of book b, after `since` (the newest place this
    reader knew of; None: nothing) (#430): {book_id, label, page} to continue at, or None. Only forward:
    further in this book, or on in a later one. A save from no device (offline reading sent later, a Read
    button) counts as another device's. The reader goes there when it's back on screen, and its saves of
    an older page are refused meanwhile (the same rule, so the two never disagree)."""

    def elsewhere(row: Progress | None) -> TypeGuard[Progress]:
        if row is None or row.device == device:
            return False
        saved = aware(row.updated_at)
        return since is None or (saved is not None and saved > since)

    def at(book: Book, pg: int) -> dict:
        return {"book_id": book.id, "label": book_label(book), "page": pg}

    def finished(row: Progress) -> bool:
        """Read to the end, or marked read; not a finished book read again from a page. A text book's reader
        says when it's read, from any section (its last is long): read is finished there."""
        return row.completed and (row.page >= b.page_count - 1 or row.device is None or b.format == archives.TEXT_BOOK)

    if elsewhere(latest) and (latest.book_id != b.id or finished(latest)):
        # read last in another book, or finished this one: where Continue goes, if it's on from here
        target, pg = continue_target(db, b.series_id)
        if target is not None and target.id != b.id and (target.sort_index, target.id) > (b.sort_index, b.id):
            return at(target, pg)
        if latest.book_id == b.id:
            # finished this book, with nothing after it to go on to (the last one): an older page here
            # doesn't turn it back into a re-read at that page. Go to its end instead.
            end = max(latest.page, b.page_count - 1, 0)
            if page < end:
                return at(b, end)
    if elsewhere(p) and not finished(p) and p.page > page:
        return at(b, p.page)  # further in this book
    return None


def _read_at(latest: Progress | None) -> str | None:
    return _stamp(latest.updated_at) if latest else None


def _progress_out(p: Progress | None, **extra: Any) -> dict:
    return {
        "page": p.page if p else 0,
        "completed": bool(p and p.completed),
        "updated_at": _stamp(p.updated_at) if p else None,
        **extra,
    }


@router.get("/{book_id}/progress")
def get_progress(
    book_id: int,
    since: str | None = None,
    page: int | None = None,
    device: str | None = None,
    db: Session = Depends(get_db),
) -> dict:
    """The place saved in the book. With `page` (the reader, back on screen, #430): also `read_at`, the
    newest place saved in the series, and `moved`, where another device read on to after `since`, or None."""
    b = get_or_404(db, Book, book_id)
    p = db.query(Progress).filter_by(book_id=book_id, user_id=users.current_id()).one_or_none()
    if page is None:
        return _progress_out(p)
    latest = _latest_in_series(db, b.series_id)
    return _progress_out(
        p, read_at=_read_at(latest), moved=_further_elsewhere(db, b, page, _since(since), device, p, latest)
    )


@router.put("/{book_id}/progress")
@retry_on_conflict
def put_progress(book_id: int, body: ProgressBody, db: Session = Depends(get_db)) -> dict:
    b = get_or_404(db, Book, book_id)
    page = max(0, min(body.page, max(b.page_count - 1, 0)))
    p = db.query(Progress).filter_by(book_id=book_id, user_id=users.current_id()).one_or_none()
    if body.device and body.completed is None:
        latest = _latest_in_series(db, b.series_id)
        moved = _further_elsewhere(db, b, page, _since(body.since), body.device, p, latest)
        if moved:
            # another device read further after this one last knew: keep its place, say where (#430)
            return _progress_out(p, saved=False, kept=True, moved=moved, read_at=_read_at(latest))
    if body.only_forward and p is not None and (p.completed or (p.page >= page and not body.completed)):
        return _progress_out(p, saved=False)  # further already (read on another device)
    series = db.get_one(Series, b.series_id)
    old_status = status_of(db, series)
    if body.completed is False and page == 0:
        # "mark unread": forget the book entirely, so Continue doesn't jump to it
        if p is not None:
            db.delete(p)
            db.flush()
            # nothing left read in the series: drop it from Continue reading
            others = (
                db.query(Progress.id)
                .join(Book, Book.id == Progress.book_id)
                .filter(Book.series_id == b.series_id, my_progress())
                .first()
            )
            if others is None:
                series.last_read_at = None
            db.commit()
            emit_reading_events(db, series, old_status)
        # read_at: the newest place left in the series, for the reader's `since` (#430)
        return _progress_out(None, saved=True, read_at=_read_at(_latest_in_series(db, b.series_id)))
    completed = p.completed if p is not None else False
    if body.completed is not None:
        completed = body.completed
    elif b.page_count and page >= b.page_count - 1 and b.format != archives.TEXT_BOOK:
        # reaching the last page marks the book read. A text book's last section is long: its reader
        # says when it's read (completed: true)
        completed = True
    if p is not None and p.page == page and bool(p.completed) == completed:
        # nothing changes (a book opened, or a reader moved to the page another device is on): whose place
        # it is and when it was read stay as they are, or the device that's really reading would be taken
        # for one that's behind (#430)
        return _progress_out(p, saved=True)
    started, was_completed = p is None, bool(p and p.completed)
    if body.completed is None and page != (p.page if p else 0) and series.reading_status == "dropped":
        # reading on in a dropped series (the reader turning a page; not opening it, not marking books
        # read) picks it back up: Reading again, so it's on Continue reading again
        series.reading_status = "reading"
    previous = None if p is None else p.page
    if p is None:
        p = Progress(book_id=book_id, user_id=users.current_id())
        db.add(p)
    p.page = page
    p.completed = completed
    p.updated_at = now()
    p.device = body.device
    series.last_read_at = p.updated_at
    db.commit()
    emit_reading_events(
        db,
        series,
        old_status,
        started=[b.id] if started else [],
        completed=[b.id] if p.completed and not was_completed else [],
    )
    if body.reader or body.completed is None:  # the reader's save, not a Read / Unread button (#394)
        volume = b.override_volume if b.override_volume is not None else b.volume
        chapter = b.override_chapter if b.override_chapter is not None else b.chapter
        plugins.emit(
            "on_page_read",
            {
                "at": p.updated_at.isoformat(),
                "user_id": users.current_id(),
                "book_id": b.id,
                "series_id": b.series_id,
                "page": page,
                "previous": previous,
                "pages": b.page_count,
                "completed": bool(p.completed and not was_completed),
                "kind": "volume" if volume is not None and chapter is None else "chapter",
            },
        )
    return _progress_out(p, saved=True)


class BookOverride(BaseModel):
    """Manual values for one file. Missing fields are left alone; reset=true clears everything."""

    volume: float | None = None
    chapter: float | None = None
    chapter_end: float | None = None
    extra: bool | None = None
    hidden: bool | None = None
    reset: bool = False


@router.patch("/{book_id}", dependencies=[manage])
def patch_book(book_id: int, body: BookOverride, db: Session = Depends(get_db)) -> dict:
    """Set the volume/chapter (or chapter range) of a file by hand, mark it extra or hidden.
    Stored in the database only: the file is never renamed. Survives rescans."""
    b = get_or_404(db, Book, book_id)
    if body.reset:
        b.override_volume = b.override_chapter = b.override_chapter_end = b.override_extra = None
        b.hidden_by_owner = False
    else:
        fields = body.model_fields_set
        check_book_number("volume", body.volume)
        check_book_number("chapter", body.chapter)
        check_book_number("chapter", body.chapter_end)
        if body.chapter_end is not None and body.chapter is None and "chapter" not in fields:
            raise HTTPException(400, "Give the first chapter of the range too")
        if body.chapter is not None and body.chapter_end is not None and body.chapter_end < body.chapter:
            raise HTTPException(400, "The last chapter must be after the first one")
        if "volume" in fields:
            b.override_volume = body.volume
        if "chapter" in fields:
            b.override_chapter = body.chapter
            b.override_chapter_end = body.chapter_end if body.chapter is not None else None
        if "extra" in fields:
            b.override_extra = body.extra
        if "hidden" in fields:
            b.hidden_by_owner = bool(body.hidden)
    series = db.get_one(Series, b.series_id)
    apply_order(series)  # re-sort the series with the new numbers
    db.commit()
    p = db.query(Progress).filter_by(book_id=b.id, user_id=users.current_id()).one_or_none()
    return book_dict(b, p)
