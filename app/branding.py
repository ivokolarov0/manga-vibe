"""The owner's own name, logo and favicon instead of MangaVibe's (Settings → Display, issue #603), and the login
page's background and message (Settings → Accounts, issue #609).

Kept in the `branding` setting, for the whole server: {"name": <text>, "logo": <version>, "own": <version>,
"icon": "logo" | "own", "login": <version>, "login_dim": <percent>, "login_message": <text>}, each only while it
isn't MangaVibe's. An empty name is a choice too (only the logo shows), so "not set" is the key missing.
All of it is readable without logging in.

The pictures are DATA_DIR/branding/logo-<version>.webp, own-<version>.webp (the favicon's separate upload;
kept while another icon is picked, so going back to it needs no new upload) and login-<version>.webp (the login
page's background). The version is made from the picture, so a file never changes under its name, and an address
with it (?v=) can be kept by browsers for good.
They go through the posters' checks (app/posters.py: a real image of a normal format, size limits) and are
encoded again; the original bytes are never kept. The favicon's square PNGs are made from them when asked for."""

import functools
import hashlib
import io
import logging
import os
import re
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from PIL import Image, ImageCms, ImageOps, ImageStat
from sqlalchemy.orm import Session

from app import config
from app.db import get_setting, set_setting
from app.i18n import N_
from app.posters import _decode

log = logging.getLogger("mangavibe")

KEY = "branding"
DEFAULT_NAME = "MangaVibe"
MAX_NAME = 60
LOGO_BOX = (1536, 512)  # a logo is made to fit in this, in its own shape
OWN_SIZE = 512
APPLE_SIZE = 180
ICON_SIZES = (32, APPLE_SIZE, 192, 512)  # the browser's tab, Apple's home screen, the installed web app
ICONS = ("default", "logo", "own")
PICTURES = {
    "logo": LOGO_BOX,
    "own": (OWN_SIZE, OWN_SIZE),
    "login": (1920, 1920),
}  # each kind, and what it's made to fit
QUALITY = {"login": 78}  # a photo over the whole page, often on a phone: small matters more than every detail
MAX_DIM = 90  # percent: past it the picture can't be seen
DEFAULT_DIM = 40
MAX_MESSAGE = 200
FILE_RE = re.compile(r"^(logo|own|login)-[0-9a-f]{16}\.webp$")
# held while the setting and the files change together (a library's own picture too, app/library_pictures.py), and
# while a backup copies the two (app/backup.py)
lock = threading.Lock()


class BrandingError(Exception):
    """Plain-English reason for refusing a change."""


def folder() -> Path:
    return config.DATA_DIR / "branding"


def files() -> list[Path]:
    """The pictures there are (and nothing else that may be in the folder)."""
    d = folder()
    return sorted(f for f in d.iterdir() if f.is_file() and FILE_RE.match(f.name)) if d.is_dir() else []


def _path(kind: str, version: str) -> Path:
    return folder() / f"{kind}-{version}.webp"


def _saved(db: Session) -> dict[str, Any]:
    """The setting, without a picture whose file is gone (e.g. only the database was put back)."""
    value = get_setting(db, KEY)
    out = dict(value) if isinstance(value, dict) else {}
    for kind in PICTURES:
        version = out.get(kind)
        name = f"{kind}-{version}.webp"
        if version is not None and not (FILE_RE.match(name) and (folder() / name).is_file()):
            del out[kind]
    if out.get("icon") not in ("logo", "own") or out["icon"] not in out:
        out.pop("icon", None)
    return out


def _icon_url(size: int, version: str) -> str:
    return f"/branding/icon-{size}.png?v={version}"


def state(db: Session) -> dict[str, Any]:
    """What the page shows: `name` ("" for none), `title` (the name where there must be one: the tab, the
    installed app, screen readers), `logo` (its address, None for MangaVibe's), `icon` (which favicon), `own` (an
    own favicon was uploaded), the favicon's addresses, and the login page's `login_picture` (its address or
    None), `login_dim` (percent) and `login_message` ("" for none)."""
    saved = _saved(db)
    name = saved.get("name", DEFAULT_NAME)
    icon = saved.get("icon", "default")
    version = saved.get(icon)
    return {
        "name": name,
        "title": name or DEFAULT_NAME,
        "logo": f"/branding/logo.webp?v={saved['logo']}" if "logo" in saved else None,
        "icon": icon,
        "own": "own" in saved,
        "icon_url": _icon_url(32, version) if version else "/static/icons/icon.svg",
        "icon_type": "image/png" if version else "image/svg+xml",
        "touch_icon_url": _icon_url(180, version) if version else "/static/icons/icon-192.png",
        "login_picture": f"/branding/login.webp?v={saved['login']}" if "login" in saved else None,
        "login_dim": saved.get("login_dim", DEFAULT_DIM),
        "login_message": saved.get("login_message", ""),
    }


def manifest(db: Session, base: dict[str, Any]) -> dict[str, Any]:
    """The installed web app's manifest: `base` (static/manifest.json) with the owner's name and icon."""
    saved, title = _saved(db), state(db)["title"]
    out = {**base, "name": title, "short_name": title}
    version = saved.get(saved.get("icon", ""))
    if version:
        out["icons"] = [
            {"src": _icon_url(size, version), "sizes": f"{size}x{size}", "type": "image/png"} for size in (192, 512)
        ]
    return out


# ---------------------------------------------------------------- changing it


@contextmanager
def _changing(db: Session) -> Iterator[dict[str, Any]]:
    """The setting to change: saved and committed at the end, then the pictures nothing uses any more go."""
    # forget what this session read; before the lock, so no connection is held while an import has it
    db.rollback()
    with lock:
        saved = _saved(db)
        yield saved
        if saved.get("icon") not in saved:  # its picture is gone: MangaVibe's icon again
            saved.pop("icon", None)
        set_setting(db, KEY, saved)
        db.commit()
        used = {_path(kind, saved[kind]) for kind in PICTURES if kind in saved}
        for f in files():
            if f not in used:
                try:
                    f.unlink(missing_ok=True)
                except OSError as e:  # e.g. Windows, while it's being sent: the next change takes it
                    log.warning("Couldn't delete %s: %s", f, e)


def clean_name(name: str) -> str:
    """One line, without spaces around it."""
    name = " ".join(name.split())
    if len(name) > MAX_NAME:
        raise BrandingError(N_("The name is too long"))
    return name


def clean_message(message: str) -> str:
    """Its line breaks kept (one empty line at most between two), without spaces around the lines."""
    lines = "\n".join(" ".join(line.split()) for line in message.splitlines())
    message = re.sub(r"\n{3,}", "\n\n", lines).strip()
    if len(message) > MAX_MESSAGE:
        raise BrandingError(N_("The message is too long"))
    return message


def change(db: Session, values: dict[str, Any]) -> None:
    """`name` (None: MangaVibe again), `icon` (one of ICONS), `login_dim` (0 to MAX_DIM) and/or `login_message`.
    Raises BrandingError."""
    with _changing(db) as saved:
        if values.get("login_dim") is not None:
            saved["login_dim"] = min(max(values["login_dim"], 0), MAX_DIM)
            if saved["login_dim"] == DEFAULT_DIM:
                del saved["login_dim"]
        if values.get("login_message") is not None:
            saved["login_message"] = clean_message(values["login_message"])
            if not saved["login_message"]:
                del saved["login_message"]
        if "name" in values:
            name = None if values["name"] is None else clean_name(values["name"])
            if name is None or name == DEFAULT_NAME:
                saved.pop("name", None)
            else:
                saved["name"] = name
        icon = values.get("icon")
        if icon == "default":
            saved.pop("icon", None)
        elif icon is not None:
            if icon not in ICONS or icon not in saved:
                raise BrandingError(N_("Upload a picture first"))
            saved["icon"] = icon


def _srgb(im: Image.Image) -> Image.Image:
    """The picture as RGBA in sRGB, the colours browsers take a picture without a profile to have. Many phones and
    cameras save in a wider colour space (Display P3, Adobe RGB): without this their photos look washed out."""
    rgba = im.convert("RGBA")
    profile = im.info.get("icc_profile")
    if not profile:
        return rgba
    if im.mode == "LA":
        source = im.convert("L")
    else:
        source = im if im.mode in ("L", "CMYK") else rgba.convert("RGB")
    try:
        out = ImageCms.profileToProfile(
            source, ImageCms.ImageCmsProfile(io.BytesIO(profile)), ImageCms.createProfile("sRGB"), outputMode="RGB"
        )
    except (ImageCms.PyCMSError, OSError) as e:  # damaged, or for another kind of picture: the colours as they are
        log.info("Couldn't use a picture's colour profile: %s", e)
        return rgba
    if out is None:  # only with inPlace
        return rgba
    out.putalpha(rgba.getchannel("A"))
    return out


def read_picture(data: bytes) -> Image.Image:
    """An upload as a picture: checked, the right way up, RGBA in sRGB. Raises PosterError."""
    im = _decode(data)
    try:
        im.seek(0)  # animated GIF/WebP: first frame
    except EOFError:
        pass
    return _srgb(ImageOps.exif_transpose(im))


def save_picture(db: Session, kind: str, data: bytes) -> None:
    """Check, encode and keep `data` as one of PICTURES: the logo, the login page's background ("login"), or the own
    favicon ("own"), which is then the one in use. Raises PosterError."""
    im = read_picture(data)
    im.thumbnail(PICTURES[kind], Image.Resampling.LANCZOS)
    out = io.BytesIO()
    im.save(out, "WEBP", quality=QUALITY.get(kind, 95))
    encoded = out.getvalue()
    version = hashlib.sha256(encoded).hexdigest()[:16]
    with _changing(db) as saved:
        write_once(_path(kind, version), encoded)
        saved[kind] = version
        if kind == "own":
            saved["icon"] = "own"


def remove_picture(db: Session, kind: str) -> None:
    """MangaVibe's logo again (and its icon, when the favicon was made from the logo), or no login background."""
    with _changing(db) as saved:
        saved.pop(kind, None)


def write_once(path: Path, data: bytes) -> None:
    """Written then renamed: a failed save never leaves half a file."""
    if path.is_file():
        return  # the same picture again
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


# ---------------------------------------------------------------- the pictures


def picture(db: Session, kind: str) -> tuple[bytes, str] | None:
    """(the logo's or the login background's WebP, its version), or None without one."""
    version = _saved(db).get(kind)
    if version is None:
        return None
    try:
        return _path(kind, version).read_bytes(), version
    except OSError:  # replaced just now
        return None


def icon_picture(db: Session, size: int) -> tuple[bytes, str] | None:
    """(the favicon as a square PNG, its version), or None while it's MangaVibe's."""
    saved = _saved(db)
    kind = saved.get("icon")
    if kind is None:
        return None
    try:
        return _square(_path(kind, saved[kind]), size), saved[kind]
    except OSError:  # replaced just now, or not a picture (put there by hand)
        return None


def _behind(im: Image.Image) -> str:
    """A background the picture stands out on: the app's dark one for a light picture, white for any other.
    How light it is counts only where it isn't transparent."""
    alpha = im.getchannel("A")
    if alpha.getextrema()[1] == 0:
        return "white"
    light = ImageStat.Stat(im.convert("RGB").convert("L"), mask=alpha.point([0] * 128 + [255] * 128))
    return "#0f1115" if light.count[0] and light.mean[0] > 160 else "white"


@functools.lru_cache(maxsize=8)
def _square(path: Path, size: int) -> bytes:
    """The whole picture inside a square, transparent around it: never stretched or cropped. Apple's isn't
    transparent: iOS would make that black, and a dark logo couldn't be seen."""
    with Image.open(path) as opened:
        im = ImageOps.pad(opened.convert("RGBA"), (size, size), Image.Resampling.LANCZOS, color=(0, 0, 0, 0))
    if size == APPLE_SIZE:
        im = Image.alpha_composite(Image.new("RGBA", im.size, _behind(im)), im).convert("RGB")
    out = io.BytesIO()
    im.save(out, "PNG", optimize=True)
    return out.getvalue()
