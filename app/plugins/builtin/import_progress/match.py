"""Matching another app's reading to this library: its series to series here, its books to books here.

Series: by an id on AniList, MyAnimeList or MangaUpdates first (series_external_id), else by a title: the
other app's titles against each series' titles in every language, its other names and its folder's name
(normalized: case, punctuation and spacing don't count). Only series the person may see.

Books (Komga, Kavita): by file name first (the same files moved over), else by number: a volume (a book with
that volume and no chapter), a chapter (a book whose chapter, or range of chapters, holds it), or either
when the other app doesn't say. Mihon gives chapters, not files: every book here whose chapters are all at or
below the highest chapter read there is read, and the chapter being read gets its page.
"""

from fastapi import Request
from sqlalchemy.orm import Session

from app.plugins.sdk import Book, Series, SeriesExternalId, normalize_title, visible_series

SITES = ("anilist", "mal", "mangaupdates")
# (visible, by_id, by_title): see series_index
type Index = tuple[dict[int, Series], dict[tuple[str, str], int], dict[str, int]]


def _vol(b: Book) -> float | None:
    return b.override_volume if b.override_volume is not None else b.volume


def _chap(b: Book) -> float | None:
    return b.override_chapter if b.override_chapter is not None else b.chapter


def _chap_end(b: Book) -> float | None:
    if b.override_chapter is not None:
        return b.override_chapter_end if b.override_chapter_end is not None else b.override_chapter
    return b.chapter_end if b.chapter_end is not None else b.chapter


def series_index(db: Session, request: Request) -> Index:
    """(visible, by_id, by_title) of the series this request may see: {series id: Series},
    {(site, id): series id} and {normalized title: series id}."""
    visible = {s.id: s for s in db.query(Series).filter(Series.missing_since.is_(None), *visible_series(db, request))}
    by_id = {
        (site, value): sid
        for site, value, sid in db.query(
            SeriesExternalId.site, SeriesExternalId.value, SeriesExternalId.series_id
        ).filter(SeriesExternalId.site.in_(SITES))
        if sid in visible
    }
    by_title: dict[str, int] = {}
    for s in visible.values():
        for t in [s.title_english, s.title_romaji, s.title_native, s.folder_name, *(s.synonyms or [])]:
            key = normalize_title(t or "")
            if key:
                by_title.setdefault(key, s.id)
    return visible, by_id, by_title


def find_series(entry: dict, index: Index) -> Series | None:
    visible, by_id, by_title = index
    for site, value in (entry.get("ids") or {}).items():
        if (site, str(value)) in by_id:
            return visible[by_id[(site, str(value))]]
    for t in [entry.get("title"), *(entry.get("titles") or [])]:
        key = normalize_title(t or "")
        if key and key in by_title:
            return visible[by_title[key]]
    return None


def find_book(books: list[Book], item: dict) -> Book | None:
    """The book here for one of the other app's books, or None."""
    name = (item.get("file") or "").lower()
    if name:
        for b in books:
            if (b.file_name or "").lower() == name:
                return b
    n, kind = item.get("number"), item.get("kind")
    if n is None:
        return None
    as_volume = [b for b in books if _vol(b) == n and _chap(b) is None]
    as_chapter = [b for b in books if _chap(b) is not None and _chap(b) <= n <= (_chap_end(b) or _chap(b))]
    found = as_volume if kind == "volume" else as_chapter if kind == "chapter" else (as_volume or as_chapter)
    return found[0] if len(found) == 1 else None


def plan_series(db: Session, series: Series, entry: dict, source: str) -> list[tuple[int, int, bool]]:
    """[(book id, page, completed)] to bring over for one matched series."""
    books = (
        db.query(Book)
        .filter(Book.series_id == series.id, Book.missing_since.is_(None), Book.hidden.is_(False), Book.error.is_(None))
        .all()
    )
    out: dict[int, tuple[int, int, bool]] = {}
    if source == "mihon":
        read = [
            c["number"]
            for c in entry.get("chapters") or []
            if c.get("read") and c.get("number") is not None and c["number"] >= 0
        ]
        highest = max(read + [entry.get("tracked_chapter") or 0.0])
        if highest > 0:
            for b in books:
                end = _chap_end(b)
                if _chap(b) is not None and end is not None and end <= highest:
                    out[b.id] = (b.id, 0, True)
        for c in entry.get("chapters") or []:  # one being read, past the read ones
            if not c.get("read") and c.get("page") and c.get("number") is not None and c["number"] > highest:
                b = find_book(books, {"number": c["number"], "kind": "chapter"})
                if b is not None and b.id not in out:
                    out[b.id] = (b.id, int(c["page"]), False)
        return list(out.values())
    for item in entry.get("books") or []:
        b = find_book(books, item)
        if b is None:
            continue
        have = out.get(b.id)
        if have and have[2]:
            continue  # already read by another of its files
        out[b.id] = (b.id, int(item.get("page") or 0), bool(item.get("completed")))
    return list(out.values())
