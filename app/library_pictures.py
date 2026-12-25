"""The owner's own picture for a library's card on Home (Settings → Libraries, issue #608). Only the files are here;
which picture a library shows is the libraries plugin's (app/plugins/builtin/libraries/look.py).

They are DATA_DIR/library-pictures/<library id>-<version>.webp, cut to the wide card's shape, and the version is in
Shelf.picture_version. It's made from the picture, so a file never changes under its name. Uploads go through the
posters' checks and are encoded again, as the logo is (app/branding.py); the original bytes are never kept.
app/backup.py takes the folder along."""

import hashlib
import io
import logging
import re
from pathlib import Path

from PIL import Image, ImageOps
from sqlalchemy.orm import Session

from app import branding, config
from app.models import Shelf

log = logging.getLogger("mangavibe")

SIZE = (960, 540)  # the card is 16:9 and at most about 480 pixels wide, twice that on a sharp screen
FROM_TOP = 0.3  # which part of a tall picture stays: mostly its upper one, as with covers (css/home.css)
FILE_RE = re.compile(r"^\d+-[0-9a-f]{16}\.webp$")
# held while a library's row and its file change together. The same one as the logo's: a backup and an import hold
# it for both folders
lock = branding.lock


def folder() -> Path:
    return config.DATA_DIR / "library-pictures"


def files() -> list[Path]:
    """The pictures there are (and nothing else that may be in the folder)."""
    d = folder()
    return sorted(f for f in d.iterdir() if f.is_file() and FILE_RE.match(f.name)) if d.is_dir() else []


def path_of(shelf: Shelf) -> Path | None:
    """The library's own picture, None without one (or when its file is gone, e.g. only the database was put back)."""
    name = f"{shelf.id}-{shelf.picture_version}.webp"
    path = folder() / name
    return path if FILE_RE.match(name) and path.is_file() else None


def encode(data: bytes) -> bytes:
    """An upload, checked, cut to the card's shape and made smaller (never bigger). Raises PosterError."""
    im = branding.read_picture(data)
    width = max(16, min(SIZE[0], im.width, im.height * 16 // 9))
    im = ImageOps.fit(im, (width, width * 9 // 16), Image.Resampling.LANCZOS, centering=(0.5, FROM_TOP))
    out = io.BytesIO()
    im.save(out, "WEBP", quality=82)
    return out.getvalue()


def save(shelf: Shelf, encoded: bytes) -> None:
    """Keep encode()'s picture as this library's. With `lock` held; the caller commits, then calls clean()."""
    shelf.picture_version = hashlib.sha256(encoded).hexdigest()[:16]
    branding.write_once(folder() / f"{shelf.id}-{shelf.picture_version}.webp", encoded)


def clean(db: Session) -> None:
    """Delete the pictures no library has any more (replaced, or their library was deleted). With `lock` held."""
    used = {f"{sid}-{version}.webp" for sid, version in db.query(Shelf.id, Shelf.picture_version)}
    for f in files():
        if f.name not in used:
            try:
                f.unlink(missing_ok=True)
            except OSError as e:  # e.g. Windows, while it's being sent: the next change takes it
                log.warning("Couldn't delete %s: %s", f, e)
