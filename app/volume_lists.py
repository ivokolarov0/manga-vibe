"""Which chapters make up each volume, for series that come as chapter files (issue #337, step 4).

The shelf shows volumes, and chapter files without a volume number don't say which one they're in.
volume_map() gives the list, from the best source there is:

1. "owner": the owner's own split, ranges of chapters in volume order (series.volume_split,
   [[1, 6], [7, 12], [13, 17]]: volume 1 is chapters 1-6...). Always wins.
2. "mangadex": MangaDex's volume list, for a series with a MangaDex id: its aggregate endpoint says
   which chapter numbers are in each volume. Fetched in the background (maybe_fetch()), kept in
   series.volume_list and asked again after LIST_DAYS; nothing is asked while a page waits.
3. "estimate": a guess from the series' volume and chapter counts (finished series have both): the
   chapters split evenly, or by the files' pages when every chapter is here.

Each entry: {"number", "first", "last", "chapters"}: the volume, its first and last chapter, and the
exact chapter numbers when the source lists them (MangaDex), else None (the whole numbers between)."""

import logging
import math
import re
import threading
import time
from collections.abc import Iterable
from typing import Any

from app.i18n import N_
from app.metadata import editions, http
from app.models import Book, Series

log = logging.getLogger("mangavibe.volumes")
LIST_DAYS = 30  # MangaDex's list is asked again after this
RETRY_SECONDS = 6 * 3600  # after a failed ask
MAX_VOLUMES = 500
AGGREGATE = "https://api.mangadex.org/manga/{id}/aggregate"
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)

_asking: set[int] = set()  # series ids being asked about now
_failed: dict[int, float] = {}  # series id -> when the last ask failed
_lock = threading.Lock()


def _num(v: float) -> float:
    return int(v) if float(v).is_integer() else v


# ---------------------------------------------------------------- the owner's split


class SplitError(ValueError):
    """Why the owner's split can't be used: a text to translate (t(text, **values))."""

    def __init__(self, text: str, **values: object) -> None:
        super().__init__(text.format(**values))
        self.text, self.values = text, values


def check_split(ranges: object) -> list[list[float]]:
    """The owner's split as [[first, last], ...], or SplitError with a plain reason."""
    if not isinstance(ranges, list) or len(ranges) > MAX_VOLUMES:
        raise SplitError(N_("Give at most {n} volumes"), n=MAX_VOLUMES)
    out: list[list[float]] = []
    last = None
    for i, r in enumerate(ranges, 1):
        if not (isinstance(r, (list, tuple)) and len(r) == 2) or not all(isinstance(x, (int, float)) for x in r):
            raise SplitError(N_("Volume {n}: give its first and last chapter"), n=i)
        a, b = float(r[0]), float(r[1])
        if not (math.isfinite(a) and math.isfinite(b)) or a < 0 or b < 0:
            raise SplitError(N_("Volume {n}: chapter numbers must be 0 or more"), n=i)
        if b < a:
            raise SplitError(N_("Volume {n}: the last chapter can’t come before the first"), n=i)
        if last is not None and a <= last:
            raise SplitError(N_("Volume {n} starts inside the volume before it"), n=i)
        out.append([_num(a), _num(b)])
        last = b
    return out


# ---------------------------------------------------------------- MangaDex


def parse_aggregate(data: Any) -> list:
    """MangaDex's aggregate answer -> [[volume, [chapter numbers]], ...] by volume. Volumes and
    chapters that aren't numbers ("none", "Extra") are left out."""
    vols = data.get("volumes") if isinstance(data, dict) else None
    if not isinstance(vols, dict):
        return []  # MangaDex sends [] for a series without chapters
    out = []
    for key, v in vols.items():
        try:
            number = float(key)
        except (TypeError, ValueError):
            continue
        chapters = []
        for ch in (v or {}).get("chapters") or {}:
            try:
                chapters.append(float(ch))
            except (TypeError, ValueError):
                pass
        if chapters and math.isfinite(number):
            out.append([_num(number), sorted({_num(c) for c in chapters})])
    out.sort(key=lambda e: e[0])
    return out[:MAX_VOLUMES]


def _fresh(lst: dict | None, mdx_id: str) -> bool:
    return bool(lst and lst.get("id") == mdx_id and time.time() - (lst.get("at") or 0) < LIST_DAYS * 86400)


def mangadex_id(series: Series) -> str | None:
    """The series' MangaDex id when it is a real one (it goes into the address), else None."""
    mdx = series.external_id("mangadex") if hasattr(series, "external_id") else None
    return mdx if mdx and UUID.match(mdx) else None


def maybe_fetch(series: Series, needed: bool) -> bool:
    """Ask MangaDex for the series' volume list in the background when it's needed (chapter files
    no volume holds), there's a MangaDex id, and no fresh list. True while an ask is on its way."""
    mdx = mangadex_id(series)
    if not needed or not mdx or series.volume_split or _fresh(series.volume_list, mdx):
        return False
    with _lock:
        if series.id in _asking:
            return True
        if time.time() - _failed.get(series.id, 0) < RETRY_SECONDS:
            return False
        _asking.add(series.id)
    _start(series.id, mdx)
    return True


def _start(series_id: int, mdx_id: str) -> None:
    threading.Thread(target=_fetch, args=(series_id, mdx_id), daemon=True, name="volume-list").start()


def _fetch(series_id: int, mdx_id: str) -> None:
    from app.db import SessionLocal
    from app.models import Series

    try:
        http.run_in_background()  # this thread's requests give way to the owner's
        data = http.get_json(AGGREGATE.format(id=mdx_id))
        volumes = parse_aggregate(data)
        with SessionLocal() as db:
            s = db.get(Series, series_id)
            if s is not None:
                s.volume_list = {"source": "mangadex", "id": mdx_id, "at": int(time.time()), "volumes": volumes}
                db.commit()
        _failed.pop(series_id, None)
    except Exception as e:  # noqa: BLE001 - a network or answer problem: try again later, the shelf works without it
        log.warning("Couldn't get MangaDex's volume list for series %s: %s", series_id, e)
        _failed[series_id] = time.time()
    finally:
        with _lock:
            _asking.discard(series_id)


# ---------------------------------------------------------------- the guess


def estimate(series: Series, loose: Iterable[Book]) -> list[dict] | None:
    """Volumes guessed from the series' counts, for chapter files (`loose`): None unless the series
    has both a volume count and a chapter count. Split by the files' pages when every chapter from 1
    to the count is here (volumes are about as thick as each other), else evenly by chapter number."""
    n = editions.regular_of(series.volumes_total, getattr(series, "editions", None))
    total = series.chapters_total
    if not n or not total or total < n or n > MAX_VOLUMES:
        return None
    here = {}
    for b in loose:
        if b.eff_chapter is not None and float(b.eff_chapter).is_integer():
            here[int(b.eff_chapter)] = here.get(int(b.eff_chapter), 0) + (b.page_count or 0)
    starts = None
    if all(c in here for c in range(1, total + 1)) and sum(here.values()):
        pages = [here[c] for c in range(1, total + 1)]
        whole, run, starts = sum(pages), 0, [1]
        for c, p in enumerate(pages, 1):
            run += p
            if len(starts) < n and run >= whole * len(starts) / n and c < total:
                starts.append(c + 1)
        if len(starts) != n:
            starts = None
    if starts is None:
        per = total / n
        starts = [math.floor(per * k) + 1 for k in range(n)]
    ends = [s - 1 for s in starts[1:]] + [total]
    return [
        {"number": k + 1, "first": a, "last": b, "chapters": None}
        for k, (a, b) in enumerate(zip(starts, ends, strict=True))
    ]


# ---------------------------------------------------------------- which one


def volume_map(series: Series, loose: Iterable[Book]) -> dict | None:
    """{"source", "volumes": [{"number", "first", "last", "chapters"}]} for these chapter files with no
    volume number, or None when there's nothing to go by."""
    if series.volume_split:
        return {
            "source": "owner",
            "volumes": [
                {"number": i, "first": a, "last": b, "chapters": None}
                for i, (a, b) in enumerate(series.volume_split, 1)
            ],
        }
    lst = series.volume_list
    # only the list of the MangaDex entry the series has now: one fetched for an earlier (wrong)
    # match, or kept after the id was removed, is another series' volumes
    if lst and lst.get("volumes") and lst.get("id") and lst.get("id") == mangadex_id(series):
        return {
            "source": "mangadex",
            "volumes": [{"number": v, "first": chs[0], "last": chs[-1], "chapters": chs} for v, chs in lst["volumes"]],
        }
    guess = estimate(series, loose)
    return {"source": "estimate", "volumes": guess} if guess else None
