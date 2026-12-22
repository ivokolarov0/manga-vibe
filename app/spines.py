"""A book's own pictures on the shelf: its spine (issue #337, step 3) and its cover, the book's front
(issue #351, step 3).

Uploaded by the owner, one per book (never one for a whole series). It goes through the posters'
checks (app/posters.py: a real image of a normal format, size limits) and is re-encoded to WebP, at
most MAX_HEIGHT tall; the original bytes are never kept. The file is covers/<kind>-<book id>.webp, so a
backup carries it with the posters. book.spine_picture / book.cover_picture keep its shape (`ratio`,
width / height: a spine is as wide as the picture says) and a version for the browser's cache."""

import logging
import os
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path

from PIL import Image, ImageOps

from app import config
from app.i18n import N_
from app.models import Book
from app.posters import PosterError, _decode

log = logging.getLogger("mangavibe.spines")
MAX_HEIGHT = 900
# a spine is tall and thin; a picture outside this isn't one (a cover, a whole shelf photo...). Kept
# within what the shelf draws (js/bookcase.js thickness(): 25–175 px wide on a 490 px tall spine; other
# heights scale both, so the shapes it takes are the same)
MIN_RATIO, MAX_RATIO = 0.05, 0.35
# each kind of picture: the Book column it's noted in, the shapes it may have (width / height), and why
# another shape is refused; and what's said when a book has none. A cover is upright, about 0.7 (it fills the
# front, cropped to fit); a strip or a landscape photo isn't one
KINDS = {
    "spine": {
        "attr": "spine_picture",
        "ratio": (MIN_RATIO, MAX_RATIO),
        "bad": N_("That doesn't look like a spine: use a tall, narrow picture of the book's back"),
        "none": N_("No spine picture"),
    },
    "cover": {
        "attr": "cover_picture",
        "ratio": (0.4, 1.1),
        "bad": N_("That doesn't look like a cover: use an upright picture of the book's front"),
        "none": N_("No cover picture"),
    },
}


class SpineError(Exception):
    """Plain-English reason an image can't be a spine or cover picture."""


def path_of(book_id: int, kind: str = "spine") -> Path:
    return config.COVERS_DIR / f"{kind}-{int(book_id)}.webp"


def picture_of(book: Book, kind: str) -> dict | None:
    """What the book's row says of its picture ({ratio, v}); None when it has none."""
    return getattr(book, KINDS[kind]["attr"])


def save_spine_bytes(book: Book, data: bytes, kind: str = "spine") -> None:
    """Validate, re-encode and store `data` as the spine (or the cover) picture of `book`."""
    k = KINDS[kind]
    try:
        im = _decode(data)
    except PosterError as e:
        raise SpineError(str(e)) from e
    try:
        im.seek(0)  # animated GIF/WebP: first frame
    except EOFError:
        pass
    im = ImageOps.exif_transpose(im).convert("RGB")
    ratio = im.width / im.height
    lo, hi = k["ratio"]
    if not lo <= ratio <= hi:
        raise SpineError(k["bad"])
    if im.height > MAX_HEIGHT:
        im = im.resize((max(1, round(im.width * MAX_HEIGHT / im.height)), MAX_HEIGHT), Image.Resampling.LANCZOS)
    path = path_of(book.id, kind)
    tmp = None
    try:
        config.COVERS_DIR.mkdir(parents=True, exist_ok=True)
        # write then rename: a failed save never leaves half a file. A name of its own, so two uploads for
        # the same book at once don't share it
        fd, tmp = tempfile.mkstemp(dir=config.COVERS_DIR, prefix=f"{kind}-{int(book.id)}-", suffix=".tmp")
        with os.fdopen(fd, "wb") as f:
            im.save(f, "WEBP", quality=86)
        os.replace(tmp, path)
    except OSError as e:
        if tmp:
            Path(tmp).unlink(missing_ok=True)
        log.warning("Couldn't save the %s picture of book %s: %s", kind, book.id, e)
        raise SpineError(N_("The picture couldn't be saved on the server")) from e
    # a new version every time, also for two uploads within a second (the picture is cached for a year).
    # In milliseconds: a picture removed and uploaded again has no old version to count on
    old = (picture_of(book, kind) or {}).get("v") or 0
    setattr(book, k["attr"], {"ratio": round(im.width / im.height, 4), "v": max(int(time.time() * 1000), int(old) + 1)})


def remove_spine(book: Book, kind: str = "spine") -> None:
    path_of(book.id, kind).unlink(missing_ok=True)
    setattr(book, KINDS[kind]["attr"], None)


def remove_spine_files(book_ids: Iterable[int]) -> None:
    """Every picture of these books (they're gone)."""
    for b in book_ids:
        for kind in KINDS:
            path_of(b, kind).unlink(missing_ok=True)
