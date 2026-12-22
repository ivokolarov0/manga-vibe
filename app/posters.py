"""Series posters: uploaded, taken from a book page, or downloaded from a provider.

Every poster, whatever its source, goes through save_poster_bytes():
- the bytes must decode as a real image (Pillow), of a normal picture format;
- size limits: MAX_UPLOAD bytes, MAX_PIXELS pixels (stops "decompression bombs");
- the picture is re-encoded to a fresh JPEG (big) and WebP (small). The original bytes, their
  metadata (EXIF, comments) and anything hidden in them are never stored or served;
- the file name is always covers/<series id>.jpg, never something the browser sent.
"""

import io
import os
from pathlib import Path

from PIL import Image, ImageOps

from app import config, images  # noqa: F401  (images registers JPEG XL)
from app.models import Series

MAX_UPLOAD = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000  # e.g. 5000 x 8000
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP", "AVIF", "MPO", "JXL"}
BIG_WIDTH, SMALL_BOX = 600, (300, 450)


class PosterError(Exception):
    """Plain-English reason an image can't be used as a poster."""


def _decode(data: bytes) -> Image.Image:
    if not data:
        raise PosterError("The file is empty")
    if len(data) > MAX_UPLOAD:
        raise PosterError(f"The image is larger than {MAX_UPLOAD // 1024 // 1024} MB")
    try:
        im = Image.open(io.BytesIO(data))  # reads only the header
    except Exception as e:
        raise PosterError("That file is not an image (JPEG, PNG, WebP, GIF, AVIF or JPEG XL)") from e
    if im.format not in ALLOWED_FORMATS:
        raise PosterError(f"{im.format} images can't be used; use JPEG, PNG, WebP, GIF, AVIF or JPEG XL")
    if im.width * im.height > MAX_PIXELS or im.width < 16 or im.height < 16:
        raise PosterError("The image size is out of range")
    try:
        im.load()  # now decode the pixels; broken files fail here
    except Exception as e:
        raise PosterError("The image is damaged and can't be read") from e
    return im


def encode_poster(data: bytes) -> tuple[bytes, bytes]:
    """Validate and re-encode `data`: (the big JPEG, the small WebP). Raises PosterError."""
    im = _decode(data)
    try:
        im.seek(0)  # animated GIF/WebP: first frame
    except EOFError:
        pass
    im = ImageOps.exif_transpose(im).convert("RGB")
    big = im.copy()
    if big.width > BIG_WIDTH:
        big = big.resize((BIG_WIDTH, round(big.height * BIG_WIDTH / big.width)), Image.Resampling.LANCZOS)
    big_out, small_out = io.BytesIO(), io.BytesIO()
    big.save(big_out, "JPEG", quality=88)
    small = im.copy()
    small.thumbnail(SMALL_BOX, Image.Resampling.LANCZOS)
    small.save(small_out, "WEBP", quality=80)
    return big_out.getvalue(), small_out.getvalue()


def poster_files(series_id: int) -> tuple[Path, Path]:
    """covers/<id>.jpg and covers/<id>_sm.webp."""
    return config.COVERS_DIR / f"{int(series_id)}.jpg", config.COVERS_DIR / f"{int(series_id)}_sm.webp"


def write_poster(series_id: int, big: bytes, small: bytes) -> None:
    """Put encode_poster()'s files in place, each written then renamed: a failed save never leaves half a file.
    The small one first: the version in the posters' addresses is the big one's time (poster_version), and
    browsers keep what they get under it for a year."""
    config.COVERS_DIR.mkdir(parents=True, exist_ok=True)
    for path, data in reversed(list(zip(poster_files(series_id), (big, small), strict=True))):
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)


def delete_poster_files(series_id: int) -> None:
    for p in poster_files(series_id):
        Path(p).unlink(missing_ok=True)


def save_poster_bytes(series: Series, data: bytes, source: str) -> None:
    """Validate, re-encode and store `data` as the poster of `series`."""
    big, small = encode_poster(data)
    write_poster(series.id, big, small)
    series.poster_path = str(poster_files(series.id)[0])
    series.poster_source = source


def remove_poster(series: Series) -> None:
    delete_poster_files(series.id)
    series.poster_path = None
    series.poster_source = "first_page"
