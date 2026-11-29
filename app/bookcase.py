"""The bookcase: a series' books as a real shelf would hold them, one spine per volume (issue #337).

Files and volumes don't match one to one: a volume can be one file, or a run of chapter files, and a
series can have both. bookcase() turns the visible books, in reading order, into the things that stand
on the shelf:

- {"kind": "volume", "number", "books", "pages", "source", "chapters", "also"}: one spine. `books` are
  its files in reading order; `source` is "file" (whole-volume files) or "chapters" (chapter files that
  carry this volume's number, "v03 c021"); `chapters` is [first, last] when known; `also` are chapter
  files that the whole-volume file already holds, left off the shelf so nothing shows twice.
- {"kind": "missing", "number"}: a volume that's out (up to the edition's count) but isn't here.
- {"kind": "extra", "books"}: an extra or bonus file, right after its volume or at the end.
- {"kind": "loose", "books", "chapters"}: chapter files that aren't in any volume yet.
- {"kind": "book", "books"}: a file without numbers.

Only the numbers are read (the owner's own numbers win, as everywhere), so it is the same for every
reader; reading progress is joined in the page."""
from app.api.common import _ranges, edition_of

GAP_MARGIN = 20  # empty slots stop this far past the edition's count (or the volumes here): a wrong number
#                  such as a year read as volume 2019 mustn't fill the shelf with 2000 empty slots


def _num(v):
    """3.0 -> 3, 10.5 -> 10.5: volume numbers as the page shows them."""
    return int(v) if float(v).is_integer() else v


def _chapter_span(books):
    """[first, last] chapter of chapter files, ranges ("ch 10-18") included; None without chapters."""
    firsts = [b.eff_chapter for b in books if b.eff_chapter is not None]
    if not firsts:
        return None
    lasts = [b.eff_chapter_end if b.eff_chapter_end is not None else b.eff_chapter
             for b in books if b.eff_chapter is not None]
    return [_num(min(firsts)), _num(max(lasts))]


def _inside(book, span):
    """The whole of the book's chapters (a range too) lies within the span. One that only overlaps
    stays loose: putting it in the volume would hide its chapters past the span."""
    if span is None:
        return False
    end = book.eff_chapter_end if book.eff_chapter_end is not None else book.eff_chapter
    return span[0] <= book.eff_chapter and end <= span[1]


def bookcase(series, books):
    """{"total": the edition's volume count or None, "items": [...]} for these visible books (Book rows
    or anything with id, eff_volume, eff_chapter, eff_chapter_end, eff_extra and page_count), in
    reading order. See the module docstring for the items."""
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
    if loose and not whole and not by_volume:
        total = None
    else:
        pages = sorted(n for files in whole.values() for b in files if (n := b.page_count or 0) > 0)
        have = _ranges({int(v) for v in (*whole, *by_volume) if float(v).is_integer()})
        total = edition_of(series, {"have": have, "pages": pages[len(pages) // 2] if pages else None})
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
        volumes[v] = {"kind": "volume", "number": _num(v), "books": files, "source": source,
                      "chapters": span, "also": also}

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

    # the volumes that are out but not here: every gap, and up to the edition's count unless there
    # are loose chapters or files without numbers (they may well be those volumes; chapters get
    # grouped in step 4 of #337). Nothing numbered by volume here: no empty slots at all.
    have = {int(v) for v in volumes if float(v).is_integer()}
    last = max(have, default=0)
    if have and total and not still_loose and not plain:
        last = max(last, total)
    last = min(last, max(total or 0, len(have)) + GAP_MARGIN)
    missing = [n for n in range(1, last + 1) if n not in have]

    extras_after, extras_end = {}, []
    for b in books:
        if b.eff_extra:
            if b.eff_volume is not None and b.eff_volume in volumes:
                extras_after.setdefault(b.eff_volume, []).append(b)
            else:
                extras_end.append(b)

    ordered = sorted([(v, volumes[v]) for v in volumes] + [(float(n), {"kind": "missing", "number": n}) for n in missing],
                     key=lambda pair: pair[0])
    items, order = [], _reading_order(books)
    for v, item in ordered:
        if item["kind"] == "volume":
            item["books"] = sorted(item["books"], key=order)
            item["also"] = sorted(item["also"], key=order)
            item["pages"] = sum(b.page_count or 0 for b in item["books"])
            items.append(item)
            items += [{"kind": "extra", "books": [b]} for b in extras_after.get(v, [])]
        else:
            items.append(item)
    if still_loose:
        items.append({"kind": "loose", "books": still_loose, "chapters": _chapter_span(still_loose)})
    items += [{"kind": "extra", "books": [b]} for b in extras_end]
    items += [{"kind": "book", "books": [b]} for b in plain]
    return {"total": total, "items": items}


def _reading_order(books):
    pos = {id(b): i for i, b in enumerate(books)}
    return lambda b: pos[id(b)]


def spine_of(series, book, poster_version=0):
    """What the spine of the item that `book` opens shows (step 3): its own picture when it has one,
    else the cover it is cut from, the book's choice or the series' ("volume": the book's first page,
    the default; "series": the series' poster). {"from", "chosen" (the book's own choice or None),
    "cover", "picture", "ratio"}."""
    own = book.spine_picture or None
    chosen = book.spine_from
    picked = chosen or series.spine_from or "volume"
    cover = (f"/api/series/{series.id}/poster?size=sm&v={poster_version}" if picked == "series"
             else f"/api/books/{book.id}/thumbnail?v={int(book.mtime or 0)}")
    return {"from": picked, "chosen": chosen, "cover": cover,
            "picture": f"/api/books/{book.id}/spine?v={own['v']}" if own else None,
            "ratio": own["ratio"] if own else None}


def as_json(case, series=None, poster_version=0):
    """bookcase() with the books as their ids, for the API; with the series, each spine's picture
    (spine_of(), from the item's first file) and the series' own choice, `spine_from`."""
    def ids(item):
        out = dict(item)
        for key in ("books", "also"):
            if key in out:
                out[key] = [b.id for b in out[key]]
        if series is not None and item["kind"] in ("volume", "extra", "book") and item["books"]:
            out["spine"] = spine_of(series, item["books"][0], poster_version)
        return out
    out = {"total": case["total"], "items": [ids(i) for i in case["items"]]}
    if series is not None:
        out["spine_from"] = series.spine_from or "volume"
    return out
