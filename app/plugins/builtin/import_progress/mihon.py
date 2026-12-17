"""Reading a Mihon / Tachiyomi backup (.tachibk, .proto.gz): gzip around protobuf, read here with a small
decoder of protobuf's wire format, so no protobuf package is needed.

The parts used (field numbers from Mihon's backup classes, BackupManga, BackupChapter, BackupTracking):
- Backup: 1 manga (repeated)
- BackupManga: 1 source, 2 url, 3 title, 4 artist, 5 author, 7 genre (repeated), 16 chapters (repeated),
  18 tracking (repeated), 100 favorite
- BackupChapter: 1 url, 2 name, 4 read, 6 last page read, 9 chapter number (a float)
- BackupTracking: 1 sync id (the tracker: 1 MyAnimeList, 2 AniList, 7 MangaUpdates), 3 media id (old),
  6 last chapter read (a float), 100 media id
A backup points to online sources, not files: series are matched by their tracker ids and titles, books by
chapter number.
"""

import gzip
import io
import struct
import zlib
from collections.abc import Iterator
from typing import Any

TRACKERS = {1: "mal", 2: "anilist", 7: "mangaupdates"}
MAX_SIZE = 64 * 1024 * 1024  # unpacked


class BadBackup(ValueError):
    """Not a backup this can read."""


type Value = int | bytes  # a field's value: a varint, or the bytes of a fixed or length-delimited one


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    shift = result = 0
    while True:
        if i >= len(buf):
            raise BadBackup("cut off")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7
        if shift > 70:
            raise BadBackup("a number too long")


def fields(buf: bytes) -> Iterator[tuple[int, int, Value]]:
    """(field number, wire type, value) of one message: an int (varint, fixed), or bytes (length-delimited)."""
    i, n = 0, len(buf)
    while i < n:
        key, i = _varint(buf, i)
        num, wire = key >> 3, key & 7
        v: Value
        if wire == 0:
            v, i = _varint(buf, i)
        elif wire == 1:
            if i + 8 > n:
                raise BadBackup("cut off")
            v, i = buf[i : i + 8], i + 8
        elif wire == 2:
            size, i = _varint(buf, i)
            if i + size > n:
                raise BadBackup("cut off")
            v, i = buf[i : i + size], i + size
        elif wire == 5:
            if i + 4 > n:
                raise BadBackup("cut off")
            v, i = buf[i : i + 4], i + 4
        else:
            raise BadBackup(f"wire type {wire}")
        yield num, wire, v


def _text(v: Value) -> str:
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else ""


def _float(wire: int, v: Value) -> float | None:
    if not isinstance(v, bytes):
        return None
    if wire == 5 and len(v) == 4:
        return struct.unpack("<f", v)[0]
    if wire == 1 and len(v) == 8:
        return struct.unpack("<d", v)[0]
    return None


def chapter(buf: bytes) -> dict:
    out: dict[str, Any] = {"name": "", "read": False, "page": 0, "number": None}
    for num, wire, v in fields(buf):
        if num == 2 and wire == 2:
            out["name"] = _text(v)
        elif num == 4 and wire == 0:
            out["read"] = bool(v)
        elif num == 6 and wire == 0:
            out["page"] = v
        elif num == 9:
            out["number"] = _float(wire, v)
    return out


def tracking(buf: bytes) -> tuple[str, str, float] | None:
    """(site, id, last chapter read) of one tracker link, or None for a tracker the app has no ids of."""
    sync: Value | None = None
    media: Value = 0
    old: Value = 0
    last = 0.0
    for num, wire, v in fields(buf):
        if num == 1 and wire == 0:
            sync = v
        elif num == 3 and wire == 0:
            old = v
        elif num == 100 and wire == 0:
            media = v
        elif num == 6:
            last = _float(wire, v) or 0.0
    site = TRACKERS.get(sync) if isinstance(sync, int) else None
    media = media or old
    return (site, str(media), last) if site and media else None


def manga(buf: bytes) -> dict:
    out: dict[str, Any] = {"title": "", "authors": [], "chapters": [], "ids": {}, "tracked_chapter": 0.0}
    for num, wire, v in fields(buf):
        if num == 3 and wire == 2:
            out["title"] = _text(v)
        elif num in (4, 5) and wire == 2 and v:
            out["authors"].append(_text(v))
        elif num == 16 and wire == 2 and isinstance(v, bytes):
            out["chapters"].append(chapter(v))
        elif num == 18 and wire == 2 and isinstance(v, bytes):
            t = tracking(v)
            if t:
                out["ids"][t[0]] = t[1]
                out["tracked_chapter"] = max(out["tracked_chapter"], t[2])
    return out


def read_backup(data: bytes) -> list[dict]:
    """The backup's series: [{title, authors, ids, chapters: [{name, read, page, number}], tracked_chapter}]."""
    if data[:2] == b"\x1f\x8b":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
                data = f.read(MAX_SIZE + 1)
        except (OSError, EOFError, zlib.error) as e:  # not gzip, cut off, or damaged inside
            raise BadBackup("not a readable backup file") from e
        if len(data) > MAX_SIZE:
            raise BadBackup("too big")
    try:
        found = [manga(v) for num, wire, v in fields(data) if num == 1 and wire == 2 and isinstance(v, bytes)]
    except (IndexError, struct.error, UnicodeError) as e:
        raise BadBackup("not a Mihon backup") from e
    return [m for m in found if m["title"]]


# ---------------------------------------------------------------- writing one (for the tests)


def _enc_varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def field(num: int, value: int | float | str | bytes) -> bytes:
    """One encoded field: int (varint), float (fixed32), str/bytes (length-delimited)."""
    if isinstance(value, int):  # bool too
        return _enc_varint(num << 3) + _enc_varint(int(value))
    if isinstance(value, float):
        return _enc_varint((num << 3) | 5) + struct.pack("<f", value)
    data = value.encode() if isinstance(value, str) else value
    return _enc_varint((num << 3) | 2) + _enc_varint(len(data)) + data
