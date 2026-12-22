"""Test setup: a temporary /data and a small generated library, and helpers the tests share."""

import importlib.util
import io
import os
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

TMP = Path(tempfile.mkdtemp(prefix="mangavibe-test-"))
os.environ["DATA_DIR"] = str(TMP / "data")
os.environ["LIBRARY_PATHS"] = str(TMP / "manga")
os.environ["RESCAN_HOURS"] = "0"
os.environ["START_WORKERS"] = "0"  # no background metadata calls in tests
os.environ["WATCH_FOLDERS"] = "0"  # tests/test_watcher.py starts its own watcher

from PIL import Image  # noqa: E402


def png(color, size=(400, 600)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def pixel(im: Image.Image, xy: tuple[int, int]) -> tuple[int, ...]:
    """The pixel at xy as a tuple, whatever the image's mode (getpixel gives one number for a grey image)."""
    px = im.getpixel(xy)
    return tuple(int(v) for v in px) if isinstance(px, tuple) else (int(px or 0),)


def found(pattern: str, text: str, flags: int = 0) -> re.Match[str]:
    """re.search that fails the test when the pattern isn't there."""
    m = re.search(pattern, text, flags)
    assert m is not None, f"{pattern!r} isn't in the text"
    return m


def connections_in_use() -> int:
    """How many of the app's database connections are taken from the pool right now."""
    from sqlalchemy.pool import QueuePool

    from app import db

    pool = db.get_engine().pool
    assert isinstance(pool, QueuePool), "app/db.py makes a pool of connections (pool_size)"
    return pool.checkedout()


def load_file(name: str, path: Path) -> ModuleType:
    """A Python file that isn't importable by name (desktop/launcher.py, windows/make-folder.py), as module `name`.
    It can import what is next to it (desktop/shared.py), as when Python runs it."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"{path} can't be loaded")
    mod = importlib.util.module_from_spec(spec)
    before = sys.path[:]
    sys.path.insert(0, str(path.parent))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path[:] = before
    return mod


def make_zip(path: Path, pages=3, extra_files=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        for i in range(pages, 0, -1):  # written out of order on purpose
            z.writestr(f"p{i}.png", png((i * 40 % 255, 80, 120)))
        z.writestr("__MACOSX/._p1.png", b"junk")
        z.writestr("Thumbs.db", b"junk")
        for name, data in extra_files:
            z.writestr(name, data)


def build_library(root: Path):
    hana = root / "Hana to Akuma"
    make_zip(hana / "Hana_to_Akuma_v01_ch01_[OT].zip", pages=10)
    make_zip(hana / "Hana_to_Akuma_v01_ch03_[OT].zip")
    make_zip(hana / "Hana_to_Akuma_v01_ch03v2_[OT].zip")
    make_zip(hana / "[KnO]Hana_to_Akuma52.zip")
    make_zip(hana / "Hana_to_Akuma_Omake.zip")
    folder = root / "Series B" / "Chapter 5"
    folder.mkdir(parents=True)
    for i in (2, 10, 1):
        (folder / f"{i:03d}.png").write_bytes(png((10, 10, i * 20)))
    eadir = root / "Series B" / "@eaDir" / "thumbs"  # Synology junk: must be ignored
    eadir.mkdir(parents=True)
    (eadir / "SYNOPHOTO_THUMB_M.jpg").write_bytes(png((0, 0, 0)))
    (root / "Broken").mkdir()
    (root / "Broken" / "bad.cbz").write_bytes(b"not a zip")
    (root / "Empty").mkdir()


@pytest.fixture
def languages(monkeypatch):
    """Bulgarian, German and Japanese, as if a language plugin was on (Plugin API 94): tests/i18n/<lang>.po,
    with only the texts the tests look at. Without it the app is English."""
    from app import i18n

    files = {p.stem: p for p in sorted((Path(__file__).parent / "i18n").glob("*.po"))}
    monkeypatch.setattr(i18n, "language_files", lambda: files)
    i18n.forget()  # catalog() keeps what it made for a second
    yield files
    i18n.forget()


@pytest.fixture(scope="session")
def client():
    build_library(TMP / "manga")
    from fastapi.testclient import TestClient

    from app.main import app
    from app.scanner import walker

    with TestClient(app) as c:
        # startup kicked off a background scan; wait for it, then scan again synchronously
        while walker.status["running"]:
            pass
        walker.scan_all()
        yield c
    shutil.rmtree(TMP, ignore_errors=True)
