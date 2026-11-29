"""A book's own spine picture on the shelf (issue #337, step 3).

Uploaded by the owner, one per book (never one for a whole series). It goes through the posters'
checks (app/posters.py: a real image of a normal format, size limits) and is re-encoded to WebP, at
most MAX_HEIGHT tall; the original bytes are never kept. The file is covers/spine-<book id>.webp, so a
backup carries it with the posters. book.spine_picture keeps its shape (`ratio`, width / height: the
spine is as wide as the picture says) and a version for the browser's cache."""
import os
import time

from PIL import Image, ImageOps

from app import config
from app.i18n import N_
from app.posters import PosterError, _decode

MAX_HEIGHT = 900
# a spine is tall and thin; a picture outside this isn't one (a cover, a whole shelf photo...)
MIN_RATIO, MAX_RATIO = 0.03, 0.5


class SpineError(Exception):
    """Plain-English reason an image can't be a spine picture."""


def path_of(book_id) -> "os.PathLike":
    return config.COVERS_DIR / f"spine-{int(book_id)}.webp"


def save_spine_bytes(book, data: bytes):
    """Validate, re-encode and store `data` as the spine picture of `book`."""
    try:
        im = _decode(data)
    except PosterError as e:
        raise SpineError(str(e))
    try:
        im.seek(0)  # animated GIF/WebP: first frame
    except EOFError:
        pass
    im = ImageOps.exif_transpose(im).convert("RGB")
    ratio = im.width / im.height
    if not MIN_RATIO <= ratio <= MAX_RATIO:
        raise SpineError(N_("That doesn't look like a spine: use a tall, narrow picture of the book's back"))
    if im.height > MAX_HEIGHT:
        im = im.resize((max(1, round(im.width * MAX_HEIGHT / im.height)), MAX_HEIGHT), Image.LANCZOS)
    config.COVERS_DIR.mkdir(parents=True, exist_ok=True)
    path = path_of(book.id)
    tmp = path.with_suffix(".tmp")
    im.save(tmp, "WEBP", quality=86)  # write then rename: a failed save never leaves half a file
    os.replace(tmp, path)
    book.spine_picture = {"ratio": round(im.width / im.height, 4), "v": int(time.time())}


def remove_spine(book):
    path_of(book.id).unlink(missing_ok=True)
    book.spine_picture = None


def remove_spine_files(book_ids):
    for b in book_ids:
        path_of(b).unlink(missing_ok=True)
