"""The bookcase: a series' books as a real shelf would hold them, one spine per volume (issue #337).

Files and volumes don't match one to one: a volume can be one file, or a run of chapter files, and a
series can have both. bookcase() turns the visible books, in reading order, into the things that stand
on the shelf:

- {"kind": "volume", "number", "books", "pages", "source", "chapters", "also", "partial"?}: one spine.
  `books` are its files in reading order; `source` is "file" (whole-volume files), "chapters" (chapter
  files that carry this volume's number, "v03 c021"), or where a volume list put chapter files
  without one (step 4, app/volume_lists.py): "owner", "mangadex" or "estimate"; `chapters` is
  [first, last] when known; `also` are chapter files that the whole-volume file already holds, left
  off the shelf so nothing shows twice; `partial` ({"have", "of"} chapters) when a listed volume is
  only partly here.
- {"kind": "missing", "number"}: a volume that's out (up to the edition's count) but isn't here.
- {"kind": "extra", "books"}: an extra or bonus file, right after its volume or at the end.
- {"kind": "loose", "books", "chapters"}: chapter files that aren't in any volume yet.
- {"kind": "book", "books"}: a file without numbers.

Only the numbers are read (the owner's own numbers win, as everywhere), so it is the same for every
reader; reading progress is joined in the page."""

import math
from collections.abc import Callable, Sequence

from app.api.common import _ranges, edition_of
from app.models import Book, Series

type Span = list[float] | None  # [first, last] chapter

GAP_MARGIN = 20  # empty slots stop this far past the edition's count (or the volumes here): a wrong number
#                  such as a year read as volume 2019 mustn't fill the shelf with 2000 empty slots


def _num(v: float) -> float:
    """3.0 -> 3, 10.5 -> 10.5: volume numbers as the page shows them."""
    return int(v) if float(v).is_integer() else v


def _chapter_span(books: Sequence[Book]) -> Span:
    """[first, last] chapter of chapter files, ranges ("ch 10-18") included; None without chapters."""
    firsts = [b.eff_chapter for b in books if b.eff_chapter is not None]
    if not firsts:
        return None
    lasts = [
        b.eff_chapter_end if b.eff_chapter_end is not None else b.eff_chapter
        for b in books
        if b.eff_chapter is not None
    ]
    return [_num(min(firsts)), _num(max(lasts))]


def _inside(book: Book, span: Span) -> bool:
    """The whole of the book's chapters (a range too) lies within the span. One that only overlaps
    stays loose: putting it in the volume would hide its chapters past the span."""
    first = book.eff_chapter
    if span is None or first is None:
        return False
    end = book.eff_chapter_end if book.eff_chapter_end is not None else first
    return span[0] <= first and end <= span[1]


def _covers(book: Book, c: float) -> bool:
    first = book.eff_chapter
    end = book.eff_chapter_end if book.eff_chapter_end is not None else first
    return first is not None and end is not None and first <= c <= end


def _listed_home(book: Book, listed: list[dict]) -> dict | None:
    """The listed volume a chapter file belongs to, or None. When the source lists the chapter numbers
    (MangaDex), the file's first and last chapter must be among them: a stray number in the list
    ("volume 1: 1-6 and 150") can't pull chapters 7-149 in. Ranges (the owner's, the guess) run up to
    the next volume's first chapter, so a 6.5 between volumes 1-6 and 7-12 goes into volume 1."""
    if book.eff_chapter is None:
        return None
    first = float(book.eff_chapter)
    last = float(book.eff_chapter_end if book.eff_chapter_end is not None else first)
    for i, e in enumerate(listed):
        if e["chapters"]:
            have = {float(c) for c in e["chapters"]}
            if first in have and last in have:
                return e
            continue
        upto = math.floor(e["last"]) + 1  # just before the next whole chapter
        if i + 1 < len(listed):
            upto = min(upto, float(listed[i + 1]["first"]))
        if e["first"] <= first and last < upto:
            return e
    return None


def _expected(entry: dict) -> list[float]:
    """The chapters a listed volume should have: the source's own numbers, else the whole numbers
    from its first to its last chapter."""
    if entry["chapters"]:
        return [float(c) for c in entry["chapters"]]
    return [float(c) for c in range(math.ceil(entry["first"]), math.floor(entry["last"]) + 1)]


def bookcase(series: Series, books: Sequence[Book], vmap: dict | None = None) -> dict:
    """{"total": the edition's volume count or None, "items": [...]} for these visible books, in
    reading order. See the module docstring for the items. `vmap` (app/volume_lists.volume_map())
    says which chapters make up each volume, for chapter files without a volume number (step 4)."""
    main = [b for b in books if not b.eff_extra]
    whole, by_volume, loose, plain = {}, {}, [], []
    for b in main:
        if b.eff_volume is not None and b.eff_chapter is None:
            whole.setdefault(b.eff_volume, []).append(b)
        elif b.eff_volume is not None:
            by_volume.setdefault(b.eff_volume, []).append(b)
        elif b.eff_chapter is not None:
            loose.append(b)
        else:
            plain.append(b)

    # the edition's volume count, from what is numbered by volume here (whole files and chapter files
    # with a volume number alike); a series that is only chapters has none
    vmap = vmap or {}
    listed = vmap.get("volumes") or []
    if loose and not whole and not by_volume and not listed:
        total = None
    else:
        pages = sorted(n for files in whole.values() for b in files if (n := b.page_count or 0) > 0)
        have = _ranges({int(v) for v in (*whole, *by_volume) if float(v).is_integer()})
        total = edition_of(series, {"have": have, "pages": pages[len(pages) // 2] if pages else None})
        if listed:
            # a volume number far past the count (a typo on MangaDex: "2019") is left out, so it can't
            # fill the shelf with empty slots; the rest knows how many volumes are out
            limit = max(total or 0, len(listed)) + GAP_MARGIN
            listed = [e for e in listed if float(e["number"]) <= limit]
            if listed:
                total = max(total or 0, *(int(e["number"]) for e in listed)) or None
    # one file without numbers that the metadata says is the series' only volume: volume 1
    if not whole and not by_volume and not loose and len(plain) == 1 and total == 1:
        whole[1.0], plain = plain, []

    volumes = {}
    for v in sorted(set(whole) | set(by_volume)):
        chapters = by_volume.get(v, [])
        span = _chapter_span(chapters)
        if v in whole:
            files, source, also = whole[v], "file", chapters
        else:
            files, source, also = chapters, "chapters", []
        volumes[v] = {
            "kind": "volume",
            "number": _num(v),
            "books": files,
            "source": source,
            "chapters": span,
            "also": also,
        }

    # a chapter without a volume number that falls inside a volume's known chapters belongs to it
    still_loose = []
    for b in loose:
        home = next((item for item in volumes.values() if _inside(b, item["chapters"])), None)
        if home is None:
            still_loose.append(b)
        elif home["source"] == "file":
            home["also"].append(b)
        else:
            home["books"].append(b)

    # the rest by the volume list (the owner's split, MangaDex's, or a guess): a chapter file goes to
    # the listed volume all of its chapters are in; ones past the list (newer chapters) stay loose
    entries = {}
    if listed and still_loose:
        rest, guess = [], vmap["source"] == "estimate"
        for b in still_loose:
            entry = _listed_home(b, listed)
            if entry is None:
                rest.append(b)
                continue
            v = float(entry["number"])
            # a guess never hides a file inside a whole volume's file: if it's wrong, the chapters would
            # be gone from the shelf; they stay loose instead
            if guess and v in volumes and volumes[v]["source"] == "file":
                rest.append(b)
                continue
            if v not in volumes:
                volumes[v] = {
                    "kind": "volume",
                    "number": _num(v),
                    "books": [],
                    "source": vmap["source"],
                    "chapters": [_num(entry["first"]), _num(entry["last"])],
                    "also": [],
                }
                entries[v] = entry
            item = volumes[v]
            (item["also"] if item["source"] == "file" else item["books"]).append(b)
        still_loose = rest

    # the volumes that are out but not here: every gap, and up to the edition's count unless there
    # are loose chapters or files without numbers (they may well be those volumes). The list's own
    # volumes always count. Nothing numbered by volume here: no empty slots at all.
    have = {int(v) for v in volumes if float(v).is_integer()}
    last = max(have, default=0)
    if have and total and not still_loose and not plain:
        last = max(last, total)
    if have and listed:
        last = max(last, *(int(e["number"]) for e in listed))
    last = min(last, max(total or 0, len(have)) + GAP_MARGIN)
    missing = [n for n in range(1, last + 1) if n not in have]

    extras_after, extras_end = {}, []
    for b in books:
        if b.eff_extra:
            if b.eff_volume is not None and b.eff_volume in volumes:
                extras_after.setdefault(b.eff_volume, []).append(b)
            else:
                extras_end.append(b)

    ordered = sorted(
        [(v, volumes[v]) for v in volumes] + [(float(n), {"kind": "missing", "number": n}) for n in missing],
        key=lambda pair: pair[0],
    )
    items, order = [], _reading_order(books)
    for v, item in ordered:
        if item["kind"] == "volume":
            item["books"] = sorted(item["books"], key=order)
            item["also"] = sorted(item["also"], key=order)
            item["pages"] = sum(b.page_count or 0 for b in item["books"])
            # a volume made by the list: are all its chapters here?
            if v in entries:
                want = _expected(entries[v])
                got = sum(1 for c in want if any(_covers(b, c) for b in item["books"]))
                if want and got < len(want):
                    item["partial"] = {"have": got, "of": len(want)}
            items.append(item)
            items += [{"kind": "extra", "books": [b]} for b in extras_after.get(v, [])]
        else:
            items.append(item)
    if still_loose:
        items.append({"kind": "loose", "books": still_loose, "chapters": _chapter_span(still_loose)})
    items += [{"kind": "extra", "books": [b]} for b in extras_end]
    items += [{"kind": "book", "books": [b]} for b in plain]
    return {"total": total, "items": _placed(items, books)}


def _placed(items: list[dict], books: Sequence[Book]) -> list[dict]:
    """The items whose files were all placed by hand (#530) stand where the reading order has them: right
    after the item with the book before them. The others, and the empty slots, stay by their numbers."""
    moved = [i for i in items if i.get("books") and all(b.sort_override is not None for b in i["books"])]
    if not moved:
        return items
    order = _reading_order(books)
    out = [i for i in items if not any(i is m for m in moved)]
    for item in sorted(moved, key=lambda i: order(i["books"][0])):
        first = order(item["books"][0])
        before = books[first - 1] if first else None
        at = next(
            (n for n, i in enumerate(out, 1) if any(b is before for b in (*i.get("books", ()), *i.get("also", ())))), 0
        )
        # a volume goes past the empty slots of the volumes before it
        while item["kind"] == "volume" and at < len(out) and out[at]["kind"] == "missing":
            if out[at]["number"] > item["number"]:
                break
            at += 1
        out.insert(at, item)
    return out


def _reading_order(books: Sequence[Book]) -> Callable[[Book], int]:
    pos = {id(b): i for i, b in enumerate(books)}
    return lambda b: pos[id(b)]


def spine_of(series: Series, book: Book, poster_version: int = 0) -> dict:
    """What the spine of the item that `book` opens shows (step 3): its own picture when it has one,
    else the cover it is cut from, the book's choice or the series' ("volume": the book's first page,
    the default; "series": the series' poster). {"from", "chosen" (the book's own choice or None),
    "cover", "picture", "ratio"}."""
    own = book.spine_picture or None
    chosen = book.spine_from
    picked = chosen or series.spine_from or "volume"
    cover = (
        f"/api/series/{series.id}/poster?size=sm&v={poster_version}"
        if picked == "series"
        else f"/api/books/{book.id}/thumbnail?v={int(book.mtime or 0)}"
    )
    return {
        "from": picked,
        "chosen": chosen,
        "cover": cover,
        "picture": f"/api/books/{book.id}/spine?v={own['v']}" if own else None,
        "ratio": own["ratio"] if own else None,
    }


def front_of(series: Series, book: Book, poster_version: int = 0) -> dict:
    """What the front of the item that `book` opens shows (#351, step 3), chosen apart from its spine:
    its own cover picture when it has one, else the book's choice or the series' ("volume": the book's
    first page, the default; "series": the series' poster). {"from", "chosen", "cover" (the picture it
    shows when it has none of its own), "picture" (its own or None)}."""
    own = book.cover_picture or None
    chosen = book.cover_from
    picked = chosen or series.cover_from or "volume"
    cover = (
        f"/api/series/{series.id}/poster?size=sm&v={poster_version}"
        if picked == "series"
        else f"/api/books/{book.id}/thumbnail?v={int(book.mtime or 0)}"
    )
    return {
        "from": picked,
        "chosen": chosen,
        "cover": cover,
        "picture": f"/api/books/{book.id}/cover?v={own['v']}" if own else None,
    }


def as_json(
    case: dict, series: Series | None = None, poster_version: int = 0, vmap: dict | None = None, pending: bool = False
) -> dict:
    """bookcase() with the books as their ids, for the API; with the series, each spine's picture
    (spine_of(), from the item's first file) and each front's (front_of()), the series' own choices,
    `spine_from` and `cover_from`, and `volumes`: the
    volume list in use ({"source", "list": [[volume, first, last]], "split": the owner's,
    "pending": MangaDex is being asked})."""

    def ids(item: dict) -> dict:
        out = dict(item)
        for key in ("books", "also"):
            if key in out:
                out[key] = [b.id for b in out[key]]
        if series is not None and item["kind"] in ("volume", "extra", "book") and item["books"]:
            out["spine"] = spine_of(series, item["books"][0], poster_version)
            out["front"] = front_of(series, item["books"][0], poster_version)
        return out

    out = {"total": case["total"], "items": [ids(i) for i in case["items"]]}
    if series is not None:
        out["spine_from"] = series.spine_from or "volume"
        out["cover_from"] = series.cover_from or "volume"
        out["volumes"] = {
            "source": vmap["source"] if vmap else None,
            "list": [[e["number"], e["first"], e["last"]] for e in (vmap or {}).get("volumes") or []],
            "split": series.volume_split or None,
            "pending": bool(pending),
        }
    return out
