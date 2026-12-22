"""Thumbnails, resized pages and the size-limited page cache."""

import hashlib
import io
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from app import config

log = logging.getLogger("mangavibe")

try:  # JPEG XL pages: Pillow can't read them by itself. Browsers mostly can't either, so they are
    import pillow_jxl  # noqa: F401  (registers the format)   sent to the reader as WebP.
except ImportError:  # an older image before its new packages are installed
    log.warning("pillow-jxl-plugin is missing: JPEG XL pages can't be shown")
THUMB_WIDTH = 300
_cache_lock = threading.Lock()
_writes_since_trim = 0
# A decoded page can take tens of MB (long webtoon strips far more). The reader asks for the page
# plus several preloads at once, so only this many are decoded at the same time; the rest wait.
_resize_slots = threading.BoundedSemaphore(2)


# Crop borders (#397): a border is rows or columns, from an edge in, that are all near-white or all
# near-black. CROP_TOLERANCE is how far from pure white/black still counts (scan noise, JPEG artefacts);
# a side losing more than CROP_MAX of the page is left whole (likely a dark page, not a border). The
# page is looked at shrunk to CROP_SAMPLE px on its long side: big enough that a 1 px frame line still
# stands out after averaging. Specks of scan noise are let through by count instead: a line may have
# CROP_SPECKS of its pixels off-colour and still be border (a page number or a frame line has more).
CROP_TOLERANCE = 40
CROP_MAX = 0.3
CROP_SAMPLE = 1200
CROP_SPECKS = 0.005
CROP_MODES = ("all", "sides")  # sides: left and right only (vertical mode: panels running on stay joined)
_WHITE = bytes(range(255 - CROP_TOLERANCE, 256))  # the grey values that count as near-white
_BLACK = bytes(range(CROP_TOLERANCE + 1))  # ... and as near-black


def _border(lines: list[bytes]) -> int:
    """How many of `lines` (rows or columns of grey bytes), from the first on, are a plain border: all
    near-white, or all near-black, the same as the first one (but for a few specks)."""

    def specks(line: bytes, plain: bytes) -> int:  # the pixels that aren't plain (counted in C: the plain ones deleted)
        return len(line.translate(None, plain))

    allowed = int(len(lines[0]) * CROP_SPECKS)
    plain = next((p for p in (_WHITE, _BLACK) if specks(lines[0], p) <= allowed), None)
    if plain is None:
        return 0
    n = 0
    for line in lines:
        if specks(line, plain) > allowed:
            break
        n += 1
    return n


def border_box(im: Image.Image, mode: str = "all") -> tuple[int, int, int, int]:
    """(left, top, right, bottom) of `im` without its plain white or black borders: the box to crop
    to. The whole picture when there's nothing to crop. Never cuts into the art: it stops at the first
    row or column with something in it, and leaves a side alone that would lose more than CROP_MAX."""
    g = im.convert("L")
    scale = min(1.0, CROP_SAMPLE / max(g.size))
    if scale < 1:
        g = g.resize((max(1, round(g.width * scale)), max(1, round(g.height * scale))), Image.Resampling.BOX)
    w, h = g.size
    data = g.tobytes()
    rows = [data[y * w : (y + 1) * w] for y in range(h)]
    cols = [data[x::w] for x in range(w)]

    def cut(lines: list[bytes]) -> int:
        n = _border(lines)
        # all plain (a blank page), or too much: leave the side as it is
        return 0 if n >= len(lines) or n > len(lines) * CROP_MAX else n

    W, H = im.size

    def back(n: int, size: int, full: int) -> int:  # n sample pixels cut from the far edge, in the picture's own pixels
        return full if n == 0 else min(full, round((size - n) / scale))

    left, right = cut(cols), cut(cols[::-1])
    top, bottom = (cut(rows), cut(rows[::-1])) if mode == "all" else (0, 0)
    # back to the picture's own pixels; a shrunk pixel that is part border, part art is kept
    box = (int(left / scale), int(top / scale), back(right, w, W), back(bottom, h, H))
    # an upright page cut down to wider than tall would pass for a double page in the reader (two pages
    # side by side show those alone): keep its top and bottom then
    if W <= H and box[2] - box[0] > box[3] - box[1]:
        box = (box[0], 0, box[2], H)
    return box if box[0] < box[2] and box[1] < box[3] else (0, 0, W, H)


HALVES = ("left", "right")  # Wide pages: Split in two (#398), the half of a double page to show


@dataclass(frozen=True)
class PageView:
    """How the reader wants a page besides its width: crop ("all" / "sides", #397), half ("left" /
    "right": one half of a double page, #398) and turn (a wide page turned a quarter clockwise to fit
    an upright screen, #398). Done in that order: the borders of the whole spread first."""

    crop: str | None = None
    half: str | None = None
    turn: bool = False

    @property
    def suffix(self) -> str:
        """Its part of the cached page's file name ("" for the plain page)."""
        return (
            (f"_c{self.crop}" if self.crop in CROP_MODES else "")
            + (f"_h{self.half}" if self.half in HALVES else "")
            + ("_t" if self.turn else "")
        )


PLAIN = PageView()


def resize(data: bytes, width: int, quality: int = 82, crop: str | None = None, view: PageView = PLAIN) -> bytes:
    """Shrink to `width` (never enlarge) and return WebP bytes. crop (or view.crop): "all" or "sides"
    first cuts the page's plain borders off (border_box); then view.half keeps that half, view.turn
    turns it a quarter clockwise. The width is the result's."""
    if crop:
        view = PageView(crop, view.half, view.turn)
    with _resize_slots, Image.open(io.BytesIO(data)) as opened:
        # decode JPEGs at 1/2, 1/4 or 1/8 size directly: far less memory and CPU. Decoded big enough
        # for what comes after: a cropped page is at most 40% narrower (CROP_MAX a side), a half is
        # half as wide, a turned page is as wide as the page was tall
        want = width / (1 - 2 * CROP_MAX) if view.crop else width
        want *= (2 if view.half else 1) * (opened.width / opened.height if view.turn else 1)
        if opened.format == "JPEG" and opened.width > want:
            opened.draft("RGB", (round(want), round(opened.height * want / opened.width)))
        im = ImageOps.exif_transpose(opened)
        if im.mode not in ("RGB", "RGBA", "L"):
            im = im.convert("RGBA" if "transparency" in im.info else "RGB")
        if view.crop in CROP_MODES:
            box = border_box(im, view.crop)
            if box != (0, 0, *im.size):
                im = im.crop(box)
        if view.half in HALVES:
            mid = im.width // 2
            im = im.crop((0, 0, mid, im.height) if view.half == "left" else (mid, 0, im.width, im.height))
        if view.turn:
            im = im.transpose(Image.Transpose.ROTATE_270)  # a quarter clockwise
        if im.width > width:
            im = im.resize((width, round(im.height * width / im.width)), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        # method 2 encodes about twice as fast as Pillow's default 4, for files <1% bigger
        im.save(out, "WEBP", quality=quality, method=2)
        return out.getvalue()


def _write(path: Path, data: bytes) -> None:
    """Put a picture in place, written then renamed: nobody is ever served half of one. The temporary file has
    a name of its own, so two requests making the same picture don't share it."""
    tmp = path.with_name(f"{path.stem}-{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        for wait in (0.05, 0.1, 0.2, 0.4):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:  # Windows: someone is reading the old one right now
                time.sleep(wait)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def make_thumbnail(data: bytes, book_id: int) -> str:
    path = config.THUMBS_DIR / f"{book_id}.webp"
    _write(path, resize(data, THUMB_WIDTH, quality=75))
    return str(path)


def cached_resized_page(
    book_id: int, index: int, width: int, mtime: float, load: Callable[[], bytes], view: PageView = PLAIN
) -> bytes:
    """Return resized page bytes, from the cache when possible. `load()` gives original bytes. A page
    with a view (cropped, a half, turned) is cached on its own, so a border is found only once. width
    0 with a view: the page that way at its own size, for a big zoom (kept sharper: quality 90)."""
    global _writes_since_trim
    key = hashlib.sha1(f"{book_id}:{mtime}".encode()).hexdigest()[:10]
    path = config.PAGES_DIR / str(book_id) / f"{key}_{index}_{width}{view.suffix}.webp"
    try:
        os.utime(path)  # mark as recently used for LRU trimming (touch() would create an empty file)
        return path.read_bytes()
    except FileNotFoundError:
        pass  # not made yet, or trimmed just now: make it
    data = resize(load(), width, view=view) if width else resize(load(), 1 << 20, quality=90, view=view)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, data)
    except OSError as e:  # a full disk: the page can still be read, it's only made again next time
        log.warning("Couldn't keep page %d of book %s in the cache: %s", index + 1, book_id, e)
        return data
    with _cache_lock:
        _writes_since_trim += 1
        trim = _writes_since_trim >= 200
        if trim:
            _writes_since_trim = 0
    if trim:
        threading.Thread(target=trim_page_cache, daemon=True).start()
    return data


_trimming = threading.Lock()


def trim_page_cache() -> None:
    """Delete least recently used cached pages until under CACHE_MAX_GB. One trim at a time."""
    if not _trimming.acquire(blocking=False):
        return
    try:
        _trim()
    finally:
        _trimming.release()


def _trim() -> None:
    limit = config.CACHE_MAX_GB * 1024**3
    files = []
    for p in config.PAGES_DIR.rglob("*.webp"):
        try:
            st = p.stat()
        except FileNotFoundError:  # a book's pages deleted meanwhile
            continue
        files.append((st.st_mtime, st.st_size, p))
    total = sum(f[1] for f in files)
    if total <= limit:
        return
    for _, size, p in sorted(files):
        try:
            p.unlink()
        except OSError:
            continue
        total -= size
        if total <= limit * 0.9:
            break
    log.info("Page cache trimmed to %.1f GB", total / 1024**3)
