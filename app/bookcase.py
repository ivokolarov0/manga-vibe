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
from app.api.common import edition_of, numbering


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
    return span is not None and span[0] <= book.eff_chapter <= span[1]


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

    num = numbering(books)
    total = edition_of(series, num) if num.get("unit") != "chapter" else None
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
    items = []
    for v, item in ordered:
        if item["kind"] == "volume":
            item["books"] = sorted(item["books"], key=_reading_order(books))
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


def as_json(case):
    """bookcase() with the books as their ids, for the API."""
    def ids(item):
        out = dict(item)
        for key in ("books", "also"):
            if key in out:
                out[key] = [b.id for b in out[key]]
        return out
    return {"total": case["total"], "items": [ids(i) for i in case["items"]]}
