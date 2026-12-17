"""Read pages from archives and image folders.

This module only reads the library; it never opens a file there for writing.
A RAR or 7z book that is being read page after page is unpacked once into /data/cache/unpacked
(see _Unpacked); everything else is read straight from the archive.

- The real archive type is detected from the file's first bytes, so a ZIP named
  .rar or a RAR named .cbz still opens.
- ZIPs that Python can't decompress (Deflate64, PPMd), .7z/.cb7, and RARs' pages are read with
  the 7-Zip program (RARs with rarfile when 7-Zip isn't installed).
- Archives inside archives (a volume zip holding chapter zips) are read one level
  deep. Their pages are named "inner.zip!/001.jpg".
"""

import hashlib
import io
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from collections import OrderedDict, Counter
from collections.abc import Callable, Iterable
from functools import lru_cache
from typing import IO, TYPE_CHECKING
from urllib.parse import unquote
from xml.etree import ElementTree
from pathlib import Path, PurePosixPath

from app.scanner.parser import natural_key

if TYPE_CHECKING:
    import pymupdf

type StrPath = str | os.PathLike[str]
type Manifest = dict[str | None, tuple[str, str, str]]

IMAGE_EXT = {".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".webp", ".gif", ".avif", ".bmp", ".tif", ".tiff", ".jxl"}
ARCHIVE_FORMATS = {
    ".cbz": "zip",
    ".zip": "zip",
    ".cbr": "rar",
    ".rar": "rar",
    ".cb7": "7z",
    ".7z": "7z",
    ".epub": "epub",
    ".pdf": "pdf",
}
TEXT_BOOK = "epub-text"  # a text EPUB (a light novel): read by a plugin's reader, not as pages (Plugin API 14)
SUPPORTED = {"zip", "rar", "7z", "folder", "epub", "pdf", TEXT_BOOK}
# start of the message older versions saved for light novels; the migration to API 14 reads them again
TEXT_EPUB = "Text EPUB"
PDF_WIDTH = 1600  # PDF pages are rendered this wide (px)
MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".jpe": "image/jpeg",
    ".jfif": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".avif": "image/avif",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".jxl": "image/jxl",
}
WEB_MIME = {"image/jpeg", "image/png", "image/webp", "image/gif", "image/avif", "image/bmp"}
NESTED = "!/"  # separator between an inner archive and a page inside it
MAGIC = [
    (b"PK\x03\x04", "zip"),
    (b"PK\x05\x06", "zip"),
    (b"Rar!\x1a\x07", "rar"),
    (b"7z\xbc\xaf\x27\x1c", "7z"),
    (b"%PDF", "pdf"),
]
SKIP_PARTS = {"__MACOSX", "@eaDir"}


class ArchiveError(Exception):
    """A book that can't be read. The message is meant for the owner (plain English)."""


class UnsupportedFormat(ArchiveError):
    pass


class TextBook(UnsupportedFormat):
    """An EPUB that is text, not pictures (a light novel). `sections` are its spine documents in
    reading order: the reader for text books shows them, and progress counts them like pages."""

    def __init__(self, sections: list[str]) -> None:
        super().__init__(f"{TEXT_EPUB} (a novel, not a comic): it needs a reader for text books")
        self.sections = sections


def not_yet_supported(fmt: str | None, error: str | None) -> bool:
    """A book this version can't read at all (a light novel, an unknown format), as opposed to a
    damaged file. Unchanged, it reads the same way on every scan, so scans leave it alone. The
    version that adds support resets these with a migration (UPDATE book SET mtime = -1 ...)."""
    return fmt not in SUPPORTED or (error or "").startswith(TEXT_EPUB)


# ---------------------------------------------------------------- helpers


def _find_7zip() -> str | None:
    for name in ("7zz", "7z"):
        if shutil.which(name):
            return shutil.which(name)
    win = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "7-Zip" / "7z.exe"
    return str(win) if win.exists() else None


SEVENZIP = _find_7zip()


def is_image(name: str) -> bool:
    p = PurePosixPath(name.replace("\\", "/"))
    if any(part in SKIP_PARTS or part.startswith(".") for part in p.parts):
        return False
    return p.suffix.lower() in IMAGE_EXT


def is_archive_name(name: str) -> bool:
    p = PurePosixPath(name.replace("\\", "/"))
    if any(part in SKIP_PARTS or part.startswith(".") for part in p.parts):
        return False
    return ARCHIVE_FORMATS.get(p.suffix.lower()) in ("zip", "rar", "7z")


def mime_for(name: str) -> str:
    return MIME.get(PurePosixPath(name.replace("\\", "/")).suffix.lower(), "application/octet-stream")


def sniff_bytes(head: bytes) -> str | None:
    for magic, fmt in MAGIC:
        if head.startswith(magic):
            return fmt
    return None


def sniff(path: Path, ext_format: str | None = None) -> str | None:
    """Real format of a book file from its first bytes; falls back to the extension."""
    if path.is_dir():
        return "folder"
    if ext_format in ("epub", TEXT_BOOK):
        return "epub"  # an epub is a zip, but needs its own reader (the scan tells text ones apart)
    try:
        with open(path, "rb") as f:
            found = sniff_bytes(f.read(8))
    except OSError:
        found = None
    return found or ext_format


def _sorted_pages(names: Iterable[str]) -> list[str]:
    return sorted((n for n in names if is_image(n)), key=natural_key)


# ---------------------------------------------------------------- 7-Zip program


def _7z_run(args: list[StrPath], timeout: float = 120) -> bytes:
    if not SEVENZIP:
        raise ArchiveError("This file needs the 7-Zip program, which is not installed")
    r = subprocess.run([SEVENZIP, *args], capture_output=True, timeout=timeout)
    if r.returncode not in (0, 1):  # 1 = warnings
        err = r.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ArchiveError("7-Zip could not read it: " + (err[-1] if err else f"exit code {r.returncode}"))
    return r.stdout


def _7z_list(path: StrPath) -> list[str]:
    out = _7z_run(["l", "-slt", "-ba", "-sccUTF-8", path]).decode("utf-8", "replace")
    names = []
    for block in out.replace("\r\n", "\n").split("\n\n"):
        fields = dict(line.split(" = ", 1) for line in block.splitlines() if " = " in line)
        if "Path" in fields and fields.get("Folder") != "+" and not fields.get("Attributes", "").startswith("D"):
            names.append(fields["Path"].replace("\\", "/"))
    return names


def _7z_read_one(path: StrPath, name: str) -> bytes:
    return _7z_run(["x", "-so", "-spd", "-sccUTF-8", path, "--", name])


# A RAR or 7z book read page by page would run 7-Zip once per page, and in a "solid" archive (most
# RARs and 7z files) page 150 means unpacking pages 1-149 first, every time. So the second page read
# from a book within UNPACK_AFTER seconds (someone is reading it, not just making a thumbnail)
# unpacks the whole book once into the cache folder, and its pages are read from there. The last
# UNPACK_KEEP books stay; bigger books than UNPACK_MAX_BYTES are never unpacked.
UNPACK_AFTER = 600
UNPACK_KEEP = 3
UNPACK_MAX_BYTES = 1024 * 1024 * 1024


type _Key = tuple[StrPath, float]


class _Unpacked:
    def __init__(self) -> None:
        self.dirs: OrderedDict[_Key, Path] = OrderedDict()  # (path, mtime) -> folder, most recently used last
        self.recent: dict[_Key, float] = {}  # (path, mtime) -> when a page was last read without unpacking
        self.failed: set[_Key] = set()  # (path, mtime) that 7-Zip couldn't unpack: page by page from then on
        self.lock = threading.Lock()
        self.locks: dict[_Key, threading.Lock] = {}  # (path, mtime) -> lock while that book is being unpacked
        self.cleared = False

    def root(self) -> Path:
        from app import config

        return config.CACHE_DIR / "unpacked"

    def read(self, path: StrPath, name: str) -> bytes:
        key = (path, os.path.getmtime(path))
        folder = self._folder(key)
        if folder is None:
            return _7z_read_one(path, name)
        target = (folder / name).resolve()
        if folder.resolve() not in target.parents:
            raise ArchiveError("Bad page name")
        try:
            return target.read_bytes()
        except FileNotFoundError:  # removed meanwhile, or the name differs: read it directly
            return _7z_read_one(path, name)

    def _folder(self, key: _Key) -> Path | None:
        """The book's unpacked folder, unpacking it now if it's being read page after page."""
        now = time.monotonic()
        with self.lock:
            if key in self.dirs:
                self.dirs.move_to_end(key)
                return self.dirs[key]
            last = self.recent.get(key)
            self.recent = {k: t for k, t in self.recent.items() if now - t < UNPACK_AFTER}
            self.recent[key] = now
            if (
                last is None
                or now - last >= UNPACK_AFTER
                or key in self.failed
                or os.path.getsize(key[0]) > UNPACK_MAX_BYTES
            ):
                return None
            book_lock = self.locks.setdefault(key, threading.Lock())
        with book_lock:  # other pages of the same book wait for this one unpack
            with self.lock:
                if key in self.dirs or key in self.failed:
                    return self.dirs.get(key)
            try:
                folder = self._unpack(key)
            except (ArchiveError, OSError, subprocess.TimeoutExpired):
                with self.lock:
                    self.failed.add(key)
                    self.locks.pop(key, None)
                return None  # page by page, as before
            with self.lock:
                self.dirs[key] = folder
                self.locks.pop(key, None)
                old = []
                while len(self.dirs) > UNPACK_KEEP:
                    old.append(self.dirs.popitem(last=False)[1])
            for d in old:
                shutil.rmtree(d, ignore_errors=True)
            return folder

    def _unpack(self, key: _Key) -> Path:
        path, mtime = key
        root = self.root()
        if not self.cleared:  # folders left from before a restart
            shutil.rmtree(root, ignore_errors=True)
            self.cleared = True
        root.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(dir=root, prefix=".part-"))
        try:
            _7z_run(["x", "-y", "-spd", "-sccUTF-8", f"-o{tmp}", path], timeout=600)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        folder = root / hashlib.sha1(f"{path}:{mtime}".encode()).hexdigest()[:16]
        shutil.rmtree(folder, ignore_errors=True)
        tmp.rename(folder)
        return folder


_unpacked = _Unpacked()


def _7z_read(path: StrPath, name: str) -> bytes:
    return _unpacked.read(path, name)


# ---------------------------------------------------------------- one archive level


def _entries(path: StrPath, fmt: str | None) -> list[str]:
    """All file names inside a book (not only images)."""
    if fmt in ("epub", TEXT_BOOK):
        fmt = "zip"
    if fmt == "pdf":
        return [f"{i + 1:04d}.jpg" for i in range(_pdf_count(path))]
    if fmt == "folder":
        return [e.name for e in os.scandir(path) if e.is_file()]
    if fmt == "zip":
        try:
            with zipfile.ZipFile(path) as z:
                return [i.filename for i in z.infolist() if not i.is_dir()]
        except zipfile.BadZipFile as e:
            if SEVENZIP:
                try:
                    return _7z_list(path)
                except ArchiveError:
                    pass
            raise ArchiveError(
                "The ZIP file is damaged or incomplete (maybe it didn't finish "
                "downloading). Try getting a new copy of it."
            ) from e
    if fmt == "rar":
        try:
            import rarfile

            with rarfile.RarFile(path) as r:
                return [i.filename for i in r.infolist() if not i.is_dir()]
        except Exception as e:
            if SEVENZIP:
                try:
                    return _7z_list(path)
                except ArchiveError:
                    pass
            raise ArchiveError(f"The RAR file is damaged or can't be opened ({type(e).__name__}: {e})") from e
    if fmt == "7z":
        return _7z_list(path)
    raise UnsupportedFormat(f"{(fmt or 'unknown').upper()} files are not supported yet")


def _read(path: StrPath, fmt: str | None, name: str) -> bytes:
    if fmt in ("epub", TEXT_BOOK):
        fmt = "zip"
    if fmt == "pdf":
        return _pdf_page(path, int(PurePosixPath(name).stem) - 1)
    if fmt == "folder":
        target = (Path(path) / name).resolve()
        if target.parent != Path(path).resolve():
            raise ValueError("bad page name")
        return target.read_bytes()
    if fmt == "zip":
        try:
            with zipfile.ZipFile(path) as z:
                return z.read(name)
        except (NotImplementedError, zipfile.BadZipFile):
            # Deflate64 / PPMd compression (made by Windows/WinZip for big files): 7-Zip reads them
            return _7z_read(path, name)
    if fmt == "rar":
        if SEVENZIP:  # the Docker image reads RARs with 7-Zip (it has no unrar for rarfile to use)
            return _7z_read(path, name)
        import rarfile

        with rarfile.RarFile(path) as r:
            return r.read(name)
    if fmt == "7z":
        return _7z_read(path, name)
    raise UnsupportedFormat(fmt)


# ---------------------------------------------------------------- nested archives


class _InnerCache:
    """The last few inner archives (bytes), so turning pages doesn't re-extract them.
    Kept small: it stays in RAM, and a NAS may only have 1-2 GB."""

    def __init__(self, max_bytes: int = 48 * 1024 * 1024) -> None:
        self.items: OrderedDict[tuple[StrPath, float, str], bytes] = OrderedDict()
        self.max, self.lock = max_bytes, threading.Lock()

    def get(self, key: tuple[StrPath, float, str], load: Callable[[], bytes]) -> bytes:
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                return self.items[key]
        data = load()
        with self.lock:
            self.items[key] = data
            while sum(len(v) for v in self.items.values()) > self.max and len(self.items) > 1:
                self.items.popitem(last=False)
        return data


_inner = _InnerCache()


def _inner_bytes(path: StrPath, fmt: str | None, inner_name: str) -> bytes:
    key = (path, os.path.getmtime(path), inner_name)
    return _inner.get(key, lambda: _read(path, fmt, inner_name))


def _with_inner[T](data: bytes, fn: Callable[[str | IO[bytes], str], T]) -> T:
    """Run fn(inner_path_or_file, inner_fmt) on an inner archive given as bytes."""
    ifmt = sniff_bytes(data[:8]) or "zip"
    if ifmt == "zip":
        try:
            return fn(io.BytesIO(data), "zip-bytes")
        except (NotImplementedError, zipfile.BadZipFile):
            pass  # fall through to a temp file + 7-Zip
    with tempfile.NamedTemporaryFile(suffix="." + ifmt, delete=False) as t:
        t.write(data)
    try:
        return fn(t.name, "7z" if ifmt == "zip" else ifmt)
    finally:
        os.unlink(t.name)


def _inner_entries(src: str | IO[bytes], ifmt: str) -> list[str]:
    if not isinstance(src, str):  # "zip-bytes"
        with zipfile.ZipFile(src) as z:
            return [i.filename for i in z.infolist() if not i.is_dir()]
    return _entries(src, ifmt)


def _inner_read(name: str) -> Callable[[str | IO[bytes], str], bytes]:
    def fn(src: str | IO[bytes], ifmt: str) -> bytes:
        if not isinstance(src, str):  # "zip-bytes"
            with zipfile.ZipFile(src) as z:
                return z.read(name)
        return _read(src, ifmt, name)

    return fn


# ---------------------------------------------------------------- public API

# ---------------------------------------------------------------- EPUB

_IMG_REF = re.compile(r"<(?:img|image)\b[^>]*?\b(?:src|xlink:href|href)\s*=\s*[\"']([^\"']+)", re.I)
_BODY = re.compile(r"<body\b.*?>(.*)</body>", re.I | re.S)
_TAGS = re.compile(r"<[^>]+>")


def _epub_join(d: str, href: str) -> str:
    return posixpath.normpath(posixpath.join(d, unquote(href.partition("#")[0])))


def _epub_package(z: zipfile.ZipFile) -> tuple[Manifest, list[tuple[str, str]], str | None]:
    """(manifest {id: (path, media type, properties)}, spine [(path, media type)], cover id) of an
    open EPUB. Raises KeyError, AttributeError or ParseError when it isn't a well-formed one."""
    container = ElementTree.fromstring(z.read("META-INF/container.xml"))
    rootfile = container.find(".//{*}rootfile")
    opf_path = rootfile.get("full-path") if rootfile is not None else None
    if not opf_path:
        raise KeyError("META-INF/container.xml names no package")
    opf = ElementTree.fromstring(z.read(opf_path))
    base = posixpath.dirname(opf_path)
    # an item without href raises KeyError: not a well-formed EPUB
    manifest = {
        i.get("id"): (_epub_join(base, i.attrib["href"]), i.get("media-type") or "", i.get("properties") or "")
        for i in opf.findall(".//{*}manifest/{*}item")
    }
    spine = [manifest[r.get("idref")][:2] for r in opf.findall(".//{*}spine/{*}itemref") if r.get("idref") in manifest]
    cover = next((k for k, (_, _, props) in manifest.items() if "cover-image" in props.split()), None)
    if cover is None:  # EPUB 2: <meta name="cover" content="<item id>"/>
        cover = next(
            (m.get("content") for m in opf.findall(".//{*}metadata/{*}meta") if m.get("name") == "cover"), None
        )
    return manifest, spine, cover


def _epub_pages(path: StrPath) -> list[str]:
    """Images of an EPUB in reading order (the book's spine). Raises TextBook for text books."""
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            _, spine, _ = _epub_package(z)
            join = _epub_join
            images, text_pages, sections = [], 0, []
            for href, media in spine:
                if media.startswith("image/"):
                    images.append(href)
                    continue
                if href not in names:
                    continue
                sections.append(href)
                doc = z.read(href).decode("utf-8", "replace")
                images += [join(posixpath.dirname(href), src) for src in _IMG_REF.findall(doc)]
                body = _BODY.search(doc)
                if len(_TAGS.sub("", body.group(1) if body else doc).strip()) > 400:
                    text_pages += 1
    except (KeyError, AttributeError, ElementTree.ParseError):
        # not a well-formed EPUB: fall back to all images in natural order
        with zipfile.ZipFile(path) as z:
            return _sorted_pages(z.namelist())
    seen, pages = set(), []
    for img in images:
        if img in names and img not in seen and is_image(img):
            seen.add(img)
            pages.append(img)
    if not pages or text_pages > len(pages):
        if not sections:
            raise ArchiveError("This EPUB has neither pictures nor text in its reading order")
        raise TextBook(sections)
    return pages


@lru_cache(maxsize=64)
def _sections_cached(path: str, mtime: float) -> tuple[str, ...]:
    try:
        _epub_pages(path)
    except TextBook as e:
        return tuple(e.sections)
    raise ArchiveError("This EPUB is a comic (pictures), not a text book")


def text_sections(path: str) -> list[str]:
    """The spine documents of a text EPUB in reading order, e.g. ["OEBPS/text/ch01.xhtml", ...]. Book
    progress counts them like pages: section n is "page" n. Raises ArchiveError for anything else."""
    return list(_sections_cached(path, os.path.getmtime(path)))


def epub_cover(path: str) -> bytes | None:
    """The cover picture an EPUB names (EPUB 3 cover-image, or EPUB 2 <meta name="cover">), else the
    first picture in its reading order; None when it has none."""
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            manifest, spine, cover = _epub_package(z)
            if cover in manifest and manifest[cover][0] in names and is_image(manifest[cover][0]):
                return z.read(manifest[cover][0])
            for href, media in spine:
                if media.startswith("image/") and href in names:
                    return z.read(href)
                if href in names and not media.startswith("image/"):
                    doc = z.read(href).decode("utf-8", "replace")
                    for src in _IMG_REF.findall(doc):
                        img = _epub_join(posixpath.dirname(href), src)
                        if img in names and is_image(img):
                            return z.read(img)
    except (KeyError, AttributeError, ElementTree.ParseError, zipfile.BadZipFile, OSError):
        pass
    return None


# ---------------------------------------------------------------- PDF


def _pdf_open(path: StrPath) -> "pymupdf.Document":
    import pymupdf  # PyMuPDF renders PDF pages to images

    try:
        doc = pymupdf.open(path)
    except Exception as e:
        raise ArchiveError(f"The PDF file is damaged or can't be opened ({e})") from e
    if doc.needs_pass:
        doc.close()
        raise ArchiveError("The PDF is password protected")
    return doc


def _pdf_count(path: StrPath) -> int:
    with _pdf_open(path) as doc:
        return doc.page_count


def _pdf_page(path: StrPath, index: int) -> bytes:
    import pymupdf

    with _pdf_open(path) as doc:
        page = doc[index]
        zoom = max(1.0, min(4.0, PDF_WIDTH / max(page.rect.width, 1)))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        return pix.tobytes("jpeg", jpg_quality=88)


@lru_cache(maxsize=256)
def _pages_cached(path: str, fmt: str, mtime: float) -> tuple[str, ...]:
    if fmt == TEXT_BOOK:
        raise ArchiveError(
            "This is a text book (a light novel): it has no page pictures. A reader for text books (a plugin) shows it."
        )
    if fmt == "epub":
        return tuple(_epub_pages(path))
    if fmt == "pdf":
        return tuple(_entries(path, "pdf"))
    entries = _entries(path, fmt)
    found = [n for n in entries if is_image(n)]
    if fmt != "folder":
        for inner in (n for n in entries if is_archive_name(n)):
            data = _inner_bytes(path, fmt, inner)
            try:
                names = _with_inner(data, _inner_entries)
            except Exception:  # noqa: BLE001 - a broken inner archive of any format: skip it, keep the rest
                continue
            found += [f"{inner}{NESTED}{n}" for n in names if is_image(n)]
    pages = tuple(sorted(found, key=natural_key))
    if not pages:
        raise ArchiveError(_no_images_message(entries))
    return pages


def _no_images_message(entries: list[str]) -> str:
    if not entries:
        return "The archive is empty"
    kinds = Counter((PurePosixPath(n.replace("\\", "/")).suffix.lower() or "(no extension)") for n in entries)
    summary = ", ".join(f"{c} × {k}" for k, c in kinds.most_common(5))
    return f"No pictures found in this file. It contains: {summary} (e.g. '{entries[0]}')"


def list_pages(path: str, fmt: str) -> list[str]:
    """Image entries in reading order (natural sort of their path). Raises ArchiveError."""
    return list(_pages_cached(path, fmt, os.path.getmtime(path)))


def list_entries(path: str, fmt: str) -> list[str]:
    """All file names inside a book, e.g. to find ComicInfo.xml."""
    return _entries(path, fmt)


def read_entry(path: str, fmt: str, name: str) -> bytes:
    """Raw bytes of one entry (a page, or e.g. ComicInfo.xml). Handles 'inner.zip!/page.jpg'."""
    if NESTED in name and fmt != "folder":
        inner, rest = name.split(NESTED, 1)
        return _with_inner(_inner_bytes(path, fmt, inner), _inner_read(rest))
    return _read(path, fmt, name)


def read_page(path: str, fmt: str, index: int) -> tuple[bytes, str]:
    """(bytes, mime) of page number `index` (0-based)."""
    pages = list_pages(path, fmt)
    if not 0 <= index < len(pages):
        raise IndexError(index)
    name = pages[index]
    return read_entry(path, fmt, name), mime_for(name)
