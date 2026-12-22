"""The app's stylesheet as one file: static/css/main.css with the files it imports put in its place.

The source stays split per feature. Sent as it is, the browser would only find the 26 parts once main.css had
arrived, and ask for each: another round trip before anything can be drawn, felt most on a phone (#545)."""

import re
import threading

from app import config

IMPORT = re.compile(r'@import url\("([^"]+)"\);')
COMMENT = re.compile(r"/\*.*?\*/", re.S)
BLANK_LINES = re.compile(r"\n\s*\n+")

_lock = threading.Lock()
_made: tuple[tuple, str] = ((), "")  # (the files' times, the stylesheet made from them)


def stylesheet() -> str:
    """main.css and its parts in one, without the comments. Made again when a file changes (development)."""
    global _made
    folder = config.STATIC_DIR / "css"
    times = tuple((str(p), p.stat().st_mtime_ns) for p in sorted(folder.rglob("*.css")))
    with _lock:
        if _made[0] != times:
            _made = (times, _joined())
        return _made[1]


def _joined() -> str:
    folder = config.STATIC_DIR / "css"

    def plain(name: str) -> str:
        return COMMENT.sub("", (folder / name).read_text(encoding="utf-8"))

    css = IMPORT.sub(lambda m: plain(m[1]), plain("main.css"))
    return BLANK_LINES.sub("\n", css).strip() + "\n"
