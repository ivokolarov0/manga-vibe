"""Thumbnails, resized pages and the size-limited page cache."""
import hashlib
import io
import logging
import os
import threading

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
# page is looked at shrunk to CROP_SAMPLE px on its long side (averaging, so specks of noise fade out).
CROP_TOLERANCE = 40
CROP_MAX = 0.3
CROP_SAMPLE = 600
CROP_MODES = ("all", "sides")  # sides: left and right only (vertical mode: panels running on stay joined)


def _border(lines) -> int:
    """How many of `lines` (rows or columns of grey bytes), from the first on, are a plain border: all
    near-white, or all near-black, the same as the first one."""
    lo, hi = 255 - CROP_TOLERANCE, CROP_TOLERANCE
    if min(lines[0]) >= lo:
        plain = lambda line: min(line) >= lo  # noqa: E731
    elif max(lines[0]) <= hi:
        plain = lambda line: max(line) <= hi  # noqa: E731
    else:
        return 0
    n = 0
    for line in lines:
        if not plain(line):
            break
        n += 1
    return n


def border_box(im: Image.Image, mode: str = "all"):
    """(left, top, right, bottom) of `im` without its plain white or black borders: the box to crop
    to. The whole picture when there's nothing to crop. Never cuts into the art: it stops at the first
    row or column with something in it, and leaves a side alone that would lose more than CROP_MAX."""
    g = im.convert("L")
    scale = min(1.0, CROP_SAMPLE / max(g.size))
    if scale < 1:
        g = g.resize((max(1, round(g.width * scale)), max(1, round(g.height * scale))), Image.BOX)
    w, h = g.size
    data = g.tobytes()
    rows = [data[y * w:(y + 1) * w] for y in range(h)]
    cols = [data[x::w] for x in range(w)]

    def cut(lines):
        n = _border(lines)
        # all plain (a blank page), or too much: leave the side as it is
        return 0 if n >= len(lines) or n > len(lines) * CROP_MAX else n

    left, right = cut(cols), cut(cols[::-1])
    top, bottom = (cut(rows), cut(rows[::-1])) if mode == "all" else (0, 0)
    W, H = im.size
    # back to the picture's own pixels; a shrunk pixel that is part border, part art is kept
    box = (int(left / scale), int(top / scale), min(W, round((w - right) / scale)), min(H, round((h - bottom) / scale)))
    return box if box[0] < box[2] and box[1] < box[3] else (0, 0, W, H)


def resize(data: bytes, width: int, quality=82, crop: str | None = None) -> bytes:
    """Shrink to `width` (never enlarge) and return WebP bytes. crop: "all" or "sides" first cuts the
    page's plain borders off (border_box)."""
    with _resize_slots, Image.open(io.BytesIO(data)) as im:
        if im.format == "JPEG" and im.width > width:
            # decode JPEGs at 1/2, 1/4 or 1/8 size directly: far less memory and CPU. A cropped page
            # is at most 40% narrower afterwards (CROP_MAX a side), so it's decoded big enough for that
            want = width / (1 - 2 * CROP_MAX) if crop else width
            im.draft("RGB", (round(want), round(im.height * want / im.width)))
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "RGBA", "L"):
            im = im.convert("RGBA" if "transparency" in im.info else "RGB")
        if crop in CROP_MODES:
            box = border_box(im, crop)
            if box != (0, 0, *im.size):
                im = im.crop(box)
        if im.width > width:
            im = im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)
        out = io.BytesIO()
        # method 2 encodes about twice as fast as Pillow's default 4, for files <1% bigger
        im.save(out, "WEBP", quality=quality, method=2)
        return out.getvalue()


def make_thumbnail(data: bytes, book_id: int):
    path = config.THUMBS_DIR / f"{book_id}.webp"
    path.write_bytes(resize(data, THUMB_WIDTH, quality=75))
    return str(path)


def cached_resized_page(book_id: int, index: int, width: int, mtime: float, load, crop: str | None = None):
    """Return resized page bytes, from the cache when possible. `load()` gives original bytes. A
    cropped page (crop: "all" / "sides") is cached on its own, so the border is found only once."""
    global _writes_since_trim
    key = hashlib.sha1(f"{book_id}:{mtime}".encode()).hexdigest()[:10]
    suffix = f"_c{crop}" if crop in CROP_MODES else ""
    path = config.PAGES_DIR / str(book_id) / f"{key}_{index}_{width}{suffix}.webp"
    try:
        os.utime(path)  # mark as recently used for LRU trimming (touch() would create an empty file)
        return path.read_bytes()
    except FileNotFoundError:
        pass  # not made yet, or trimmed just now: make it
    data = resize(load(), width, crop=crop)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    with _cache_lock:
        _writes_since_trim += 1
        trim = _writes_since_trim >= 200
        if trim:
            _writes_since_trim = 0
    if trim:
        threading.Thread(target=trim_page_cache, daemon=True).start()
    return data


_trimming = threading.Lock()


def trim_page_cache():
    """Delete least recently used cached pages until under CACHE_MAX_GB. One trim at a time."""
    if not _trimming.acquire(blocking=False):
        return
    try:
        _trim()
    finally:
        _trimming.release()


def _trim():
    limit = config.CACHE_MAX_GB * 1024 ** 3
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
    log.info("Page cache trimmed to %.1f GB", total / 1024 ** 3)
