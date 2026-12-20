"""Plugin screenshots (issue #510): pictures of the app with the part a plugin adds outlined, shown on
Settings → Plugins → Get more (before installing) and on the plugin's page.

A screenshot is {"image": "shots/series-page.png", "caption": "Adds a Sync button",
"highlight": [{"x": 62, "y": 18, "w": 20, "h": 6}]}: the rectangles are in percent of the image, and the
page draws them over it (the outline isn't in the picture, so it stays sharp and follows the theme).

- In a source's plugins.json entry, `image` is a path in the plugin's repo, read at its newest release's
  tag (where Install gets the plugin from). The server fetches it, so the token for private repos works and
  the browser only ever loads pictures from MangaVibe.
- In the Plugin class (`screenshots`, Plugin API 84), `image` is a path in the plugin's own folder; a
  single-file plugin has no folder, so its screenshots come from its plugins.json entry.

At most MAX_SHOTS of them, each a PNG or WebP under MAX_IMAGE bytes (its first bytes say which, not its name).
"""

import math
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import quote

import httpx
from sqlalchemy.orm import Session

from app import plugin_updates as pu

MAX_SHOTS = 6
MAX_IMAGE = 1_000_000
MAX_BOXES = 8
MAX_CAPTION = 200
MAX_PATH = 200
CACHE_FOR = 600  # the newest release's tag is asked again after 10 minutes, like a source
MAX_CACHED = 40  # pictures kept in memory (each under MAX_IMAGE)
PART_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")  # one part of an image's path: ASCII, not starting with a dot

_tags: dict[str, tuple[float, str]] = {}  # repo -> (when, tag)
_images: OrderedDict[tuple[str, str, str], tuple[bytes, str]] = OrderedDict()  # (repo, tag, path) -> picture
_lock = threading.Lock()


class ShotError(Exception):
    pass


def image_path_ok(path: str) -> bool:
    """A relative path of a .png or .webp file: no "..", no part starting with a dot, no backslashes."""
    if not path or len(path) > MAX_PATH or not path.lower().endswith((".png", ".webp")):
        return False
    return all(PART_RE.match(part) for part in path.split("/"))


def _number(v: object) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def _box(raw: object) -> dict | None:
    """One rectangle, kept inside the picture, or None when it isn't one."""
    if not isinstance(raw, dict):
        return None
    x, y, w, h = (_number(raw.get(k)) for k in "xywh")
    if x is None or y is None or w is None or h is None:
        return None
    x, y = min(max(x, 0.0), 100.0), min(max(y, 0.0), 100.0)
    w, h = min(w, 100.0 - x), min(h, 100.0 - y)
    if w <= 0 or h <= 0:
        return None
    return {"x": round(x, 2), "y": round(y, 2), "w": round(w, 2), "h": round(h, 2)}


def clean(raw: object) -> list[dict]:
    """The valid screenshots of a list (a plugins.json entry's, or a Plugin's: dicts or Screenshot), as
    dicts {image, caption, highlight}. Ones without a usable image are left out; at most MAX_SHOTS."""
    out: list[dict] = []
    for item in raw if isinstance(raw, (list, tuple)) else []:
        s = item if isinstance(item, dict) else getattr(item, "__dict__", None)  # a dict, or a Screenshot
        if not isinstance(s, dict):
            continue
        image = str(s.get("image") or "").strip()
        if not image_path_ok(image):
            continue
        boxes = s.get("highlight")
        highlight = [b for b in (_box(x) for x in (boxes if isinstance(boxes, (list, tuple)) else [])) if b]
        caption = str(s.get("caption") or "").strip()[:MAX_CAPTION]
        out.append({"image": image, "caption": caption, "highlight": highlight[:MAX_BOXES]})
        if len(out) == MAX_SHOTS:
            break
    return out


def kind(data: bytes) -> str:
    """The picture's media type from its first bytes: image/png or image/webp, else ""."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


# ---------------- an installed plugin's, from its folder ----------------


def read_file(folder: Path, image: str) -> tuple[bytes, str]:
    """A screenshot in a plugin's folder: its bytes and media type. Raises ShotError."""
    if not image_path_ok(image):
        raise ShotError("That isn't a screenshot's name")
    try:
        root = folder.resolve()
        f = (root / image).resolve()
        if not f.is_relative_to(root) or not f.is_file():
            raise ShotError("The plugin's folder has no such picture")
        if f.stat().st_size > MAX_IMAGE:
            raise ShotError("The picture is too big for a screenshot (1 MB at most)")
        data = f.read_bytes()
    except OSError as e:
        raise ShotError("The picture can't be read") from e
    media = kind(data)
    if not media:
        raise ShotError("A screenshot is a PNG or WebP picture")
    return data, media


# ---------------- a source's plugin, from its repo at the newest release ----------------


def _tag(db: Session, repo: str) -> str:
    now = time.time()
    with _lock:
        hit = _tags.get(repo)
    if hit and now - hit[0] < CACHE_FOR:
        return hit[1]
    try:
        rel, _ = pu.ask_github(db, repo, lambda c: pu._json(c, f"https://api.github.com/repos/{repo}/releases/latest"))
        tag = str(rel["tag_name"])[:50]
    except Exception as e:  # any failure (offline, no release, odd answer) is said the same way
        raise ShotError(f"Could not find the plugin's newest release. {pu._why(e, repo)}") from e
    if not pu.TAG_RE.match(tag):
        raise ShotError("The newest release's tag isn't one MangaVibe can use")
    with _lock:
        _tags[repo] = (now, tag)
    return tag


def fetch(db: Session, repo: str, image: str) -> tuple[bytes, str]:
    """A screenshot in `repo` at its newest release's tag: its bytes and media type, kept in memory.
    Raises ShotError."""
    if not image_path_ok(image):
        raise ShotError("That isn't a screenshot's name")
    tag = _tag(db, repo)
    key = (repo.lower(), tag, image)
    with _lock:
        if key in _images:
            _images.move_to_end(key)
            return _images[key]
    url = f"https://raw.githubusercontent.com/{repo}/{quote(tag, safe='')}/{quote(image)}"
    try:
        data, _ = pu.ask_github(db, repo, lambda c: pu.download(c, url, MAX_IMAGE))
    except pu.TooBig as e:
        raise ShotError("The picture is too big for a screenshot (1 MB at most)") from e
    except httpx.HTTPStatusError as e:
        raise ShotError(f"The plugin's repo has no {image} at {tag}") from e
    except Exception as e:  # offline, refused: said the same way
        raise ShotError(f"Could not download {image}. {pu._why(e, repo)}") from e
    media = kind(data)
    if not media:
        raise ShotError("A screenshot is a PNG or WebP picture")
    with _lock:
        _images[key] = (data, media)
        while len(_images) > MAX_CACHED:
            _images.popitem(last=False)
    return data, media


def forget() -> None:
    """Ask again: the tags and pictures kept (Refresh on Get more)."""
    with _lock:
        _tags.clear()
        _images.clear()
