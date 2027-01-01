"""Shared helpers for the API: titles, reading status, serialisation."""

import functools
import math
import os
from collections.abc import Callable, Collection, Iterable, Sequence
from itertools import batched, pairwise
from pathlib import Path
from typing import Any, Literal, NamedTuple

from fastapi import HTTPException, Request
from fastapi.datastructures import Default, DefaultPlaceholder
from fastapi.routing import APIRoute
from sqlalchemy import ColumnElement, ScalarSelect, and_, case, func, or_, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Query, Session

from app import users
from app.db import get_setting
from app.i18n import N_, t
from app.metadata import editions
from app.metadata.creators import creators
from app.metadata.http import ProviderError
from app.models import Book, Library, Progress, Series, SeriesRead, SeriesState, SeriesTotal
from app.scanner.archives import TEXT_BOOK
from app.times import now


class Route(APIRoute):
    """A route whose return annotation is a type for pyright, not a response model: FastAPI would check and
    convert every answer against it (slower, and `dict | FileResponse` is refused at start). Give the
    routers `route_class=Route`; a route that wants a response model still says response_model=."""

    def __init__(
        self, path: str, endpoint: Callable[..., Any], *, response_model: Any = Default(None), **kwargs: Any
    ) -> None:
        if isinstance(response_model, DefaultPlaceholder):
            response_model = None
        super().__init__(path, endpoint, response_model=response_model, **kwargs)


IMMUTABLE = "private, max-age=31536000, immutable"  # for pictures whose address has their version (?v=)


def has_etag(request: Request, etag: str) -> bool:
    """The browser has this version already, so a 304 will do. A proxy that compresses may have made the
    ETag weak (W/"...")."""
    return etag in {tag.strip().removeprefix("W/") for tag in request.headers.get("if-none-match", "").split(",")}


def error_text(e: Exception) -> str:
    """What the page says about a plugin's failure. A ProviderError's message is written for people; another
    exception's text can have paths or SQL in it, so only its kind is told (the caller logs the rest)."""
    if isinstance(e, ProviderError):
        return e.message
    return t("{kind}. The server's log has the details.", kind=type(e).__name__)


# ---- the current user's own (app/users.py) in SQL
def my_progress_join() -> ColumnElement[bool]:
    """Join condition for Book -> the current user's Progress row."""
    return and_(Progress.book_id == Book.id, Progress.user_id == users.current_id())


def my_progress() -> ColumnElement[bool]:
    """Filter for Progress rows: the current user's."""
    return Progress.user_id == users.current_id()


def my_state(name: str) -> ScalarSelect[Any]:
    """The current user's SeriesState column (reading_status, favorite, last_read_at) for each Series row,
    as SQL (NULL without a row)."""
    return (
        select(getattr(SeriesState, name))
        .where(SeriesState.series_id == Series.id, SeriesState.user_id == users.current_id())
        .scalar_subquery()
    )


def retry_on_conflict[**P, R](route: Callable[P, R]) -> Callable[P, R]:
    """Run a route once more when another request made the same per-user row (Progress, SeriesState)
    at the same moment, e.g. pages turned quickly in two tabs: the second insert fails, and the second
    run finds the row. For routes that get the session as `db`."""

    @functools.wraps(route)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return route(*args, **kwargs)
        except IntegrityError:
            db = kwargs["db"]
            assert isinstance(db, Session)
            db.rollback()
            db.expunge_all()  # fresh rows (and no per-user cache) for the second run
            return route(*args, **kwargs)

    return run


def load_states(db: Session, series_list: Sequence[Series]) -> None:
    """Fetch the current user's SeriesState of many series at once, so reading series.favorite etc. on
    each doesn't ask the database again."""
    uid = users.current_id()
    ids = [s.id for s in series_list]
    found = (
        {
            st.series_id: st
            for st in db.query(SeriesState).filter(SeriesState.user_id == uid, SeriesState.series_id.in_(ids))
        }
        if ids
        else {}
    )
    for s in series_list:
        vars(s).setdefault("_mv_states", {})[uid] = found.get(s.id)


READING_STATUSES = {"plan_to_read", "reading", "completed", "on_hold", "dropped"}  # manual choices
TITLE_FIELDS = {
    "english": ["title_english", "title_romaji", "title_native"],
    "romaji": ["title_romaji", "title_english", "title_native"],
    "native": ["title_native", "title_romaji", "title_english"],
}


def raise_progress(db: Session, user_id: int, book: Book, page: int = 0, completed: bool = False) -> str | None:
    """Someone's progress in a book, only ever forward (an import, #405): read now (completed), or further
    than they are (page, from 0). Never marks a read book unread or moves a page back. "read", "page" or
    None (nothing changed). Not committed; the series' last read time follows."""
    p = db.query(Progress).filter_by(book_id=book.id, user_id=user_id).one_or_none()
    if p is not None and p.completed:
        return None
    last = max(book.page_count - 1, 0)
    page = max(0, min(int(page or 0), last))
    if not completed and (page <= 0 or (p is not None and p.page >= page)):
        return None
    if p is None:
        p = Progress(book_id=book.id, user_id=user_id, page=0, completed=False)
        db.add(p)
    if completed:
        p.completed, p.page = True, max(p.page or 0, last)
    else:
        p.page = page
    p.updated_at = now()
    p.device = None  # nobody's reader: an open one doesn't take it for its own place (#430)
    # on that person's Continue reading (their own SeriesState row, whoever is asking)
    state = db.get(SeriesState, (user_id, book.series_id))
    if state is None:
        state = SeriesState(user_id=user_id, series_id=book.series_id)
        db.add(state)
    state.last_read_at = p.updated_at
    return "read" if completed else "page"


def display_title(series: Any, lang: str = "english") -> str:
    """The title to show for a Series (or a row with its title columns and folder_name)."""
    for f in TITLE_FIELDS.get(lang, TITLE_FIELDS["english"]):
        if getattr(series, f):
            return getattr(series, f)
    return series.folder_name


def title_lang(db: Session) -> str:
    return get_setting(db, "title_language", "english")


def visible_books_query(db: Session, series_id: int) -> Query[Book]:
    return (
        db.query(Book)
        .filter(Book.series_id == series_id, Book.missing_since.is_(None), Book.hidden.is_(False))
        .order_by(Book.sort_index, Book.id)
    )


def first_thumbnail(db: Session, series_id: int) -> str | None:
    """The file that stands in for a series without a poster of its own: its first book's thumbnail."""
    first = visible_books_query(db, series_id).filter(Book.thumbnail_path.is_not(None)).first()
    return first.thumbnail_path if first else None


def neighbours(db: Session, b: Book) -> tuple[Book | None, Book | None]:
    """(previous, next) readable book in its series' reading order. (None, None) for a book that isn't in
    that order itself (hidden, missing or broken)."""
    if b.missing_since is not None or b.hidden or b.error is not None:
        return None, None
    readable = visible_books_query(db, b.series_id).filter(Book.error.is_(None)).order_by(None)
    place, here = tuple_(Book.sort_index, Book.id), (b.sort_index, b.id)
    return (
        readable.filter(place < here).order_by(Book.sort_index.desc(), Book.id.desc()).first(),
        readable.filter(place > here).order_by(Book.sort_index, Book.id).first(),
    )


def series_counts(db: Session, series_ids: Collection[int]) -> dict[int, list[int]]:
    """{series_id: (total, completed, in_progress, completed_non_extra, total_non_extra)}"""
    if not series_ids:
        return {}
    # the stored counts (kept by the database's triggers, app/db.py): one row per series. Fetching a row
    # per book was slow, and far slower while other requests ran: Python's sqlite3 lets go of the GIL
    # for every row, and waits to get it back each time.
    mine = and_(SeriesRead.series_id == SeriesTotal.series_id, SeriesRead.user_id == users.current_id())
    rows = (
        db.query(
            SeriesTotal.series_id,
            SeriesTotal.total,
            SeriesRead.done,
            SeriesRead.started,
            SeriesRead.done_main,
            SeriesTotal.main,
        )
        .outerjoin(SeriesRead, mine)
        .filter(SeriesTotal.series_id.in_(series_ids))
        .all()
    )
    out = {sid: [0, 0, 0, 0, 0] for sid in series_ids}
    for sid, *counts in rows:
        out[sid] = [n or 0 for n in counts]
    return out


def page_counts(db: Session, series_ids: Collection[int]) -> dict[int, int]:
    """{series_id: pages of its visible books together}; a series without any isn't in it. Text books don't
    count: their page_count is their sections."""
    if not series_ids:
        return {}
    rows = (
        db.query(Book.series_id, func.sum(Book.page_count))
        .filter(
            Book.series_id.in_(series_ids),
            Book.missing_since.is_(None),
            Book.hidden.is_(False),
            Book.format.is_distinct_from(TEXT_BOOK),
        )
        .group_by(Book.series_id)
    )
    return {sid: pages for sid, pages in rows if pages}


def latest_labels(db: Session, series_ids: Collection[int]) -> dict[int, str]:
    """{series_id: label of its last book in reading order, e.g. "Vol 12 Ch 120"} (the library's list
    view). Extras and books without a volume or chapter number are skipped unless a series has
    nothing else."""
    if not series_ids:
        return {}
    shown = and_(Book.series_id.in_(series_ids), Book.missing_since.is_(None), Book.hidden.is_(False))
    numbered = and_(
        func.coalesce(Book.override_extra, Book.extra).is_not(True),
        (
            func.coalesce(Book.override_volume, Book.volume).is_not(None)
            | func.coalesce(Book.override_chapter, Book.chapter).is_not(None)
        ),
    )
    # per series: the highest sort_index, of the numbered books first
    ranked = (
        select(
            Book.id,
            func.row_number()
            .over(partition_by=Book.series_id, order_by=(case((numbered, 0), else_=1), Book.sort_index.desc()))
            .label("n"),
        )
        .where(shown)
        .subquery()
    )
    books = db.query(Book).join(ranked, and_(ranked.c.id == Book.id, ranked.c.n == 1)).all()
    label_of = book_labeller()
    return {b.series_id: label_of(b) for b in books}


def derived_status(series: Series, counts: Sequence[int]) -> str:
    if series.reading_status:
        return series.reading_status
    total, done, started, done_main, total_main = counts
    if total and total_main and done_main == total_main:
        return "completed"
    if done or started:
        return "reading"
    return "unread"


def status_of(db: Session, series: Series) -> str:
    """The reading status the app shows for one series."""
    return derived_status(series, series_counts(db, [series.id])[series.id])


def emit_reading_events(
    db: Session,
    series: Series,
    old_status: str,
    started: Iterable[int] = (),
    completed: Iterable[int] = (),
    new_status: str | None = None,
) -> None:
    """Tell plugins what the owner just changed. Call after commit; plugins run in the background. new_status:
    the series' status now, when the caller has it (many series at once), else it's looked up.
    Only the owner's reading (user 1, the first admin with accounts): plugins like tracker syncs are set
    up once for the app, so another account's reading must not go to the owner's tracker."""
    from app.plugins import manager as plugins

    if users.current_id() != users.OWNER.id:
        return
    for book_id in started:
        plugins.emit("on_book_started", book_id)
    for book_id in completed:
        plugins.emit("on_book_completed", book_id)
    new = new_status or status_of(db, series)
    if new != old_status:
        plugins.emit("on_series_status_changed", series.id, old_status, new)


def poster_version(series: Series) -> int:
    """Changes whenever the poster file changes, so browsers fetch the new one. In milliseconds: they keep a
    poster for a year, so two within a second can't have the same."""
    if series.poster_path:
        try:
            return int(os.path.getmtime(series.poster_path) * 1000)
        except OSError:
            pass
    t = series.matched_at or series.updated_at
    return int(t.timestamp()) if t else 0


def series_card(series: Series, counts: Sequence[int], lang: str) -> dict:
    total, done = counts[0], counts[1]
    v = poster_version(series)  # a look at the poster file: once per card
    return {
        "id": series.id,
        "title": display_title(series, lang),
        "book_count": total,
        "unread_count": total - done,
        "progress": round(done / total, 3) if total else 0,
        "publication_status": series.publication_status,
        "reading_status": derived_status(series, counts),
        "favorite": series.favorite,
        "poster": f"/api/series/{series.id}/poster?size=sm&v={v}",
        "poster_large": f"/api/series/{series.id}/poster?v={v}",
        "match_status": series.match_status,
        # for the line under the title (the card_line setting, #607); in the row already, no query of their own
        "author": ", ".join(p["name"] for p in creators(series.authors)[:2]),
        "start_year": series.start_year,
        "average_score": series.average_score,
    }


def book_label(b: Book) -> str:
    """What the lists, the reader and Continue call a book ("Vol 3", "Ch 12-14"): the `book:label` job
    (#210), built in app/plugins/builtin/book_labels/. With that job off, the file's name."""
    return book_labeller()(b)


def book_labeller() -> Callable[[Book], str]:
    """book_label() for a list of books: which plugin says it is looked up once, not for each."""
    from app.plugins import job_asker

    ask = job_asker("book:label", "book_label", _file_label)

    def label_of(b: Book) -> str:
        label = ask(b)
        return label if isinstance(label, str) and label else _file_label(b)

    return label_of


def _file_label(b: Book) -> str:
    return Path(b.file_name).stem


def book_error(b: Book) -> str | None:
    """Why the book can't be read, with the file's name where the library that opens it wrote its whole path:
    everyone who may read the book sees this, and where the files are is the admins' to know."""
    if not b.error:
        return b.error
    # as it is, and as repr() writes a Windows one
    return b.error.replace(b.path.replace("\\", "\\\\"), b.file_name).replace(b.path, b.file_name)


def book_dict(b: Book, progress: Progress | None = None, label_of: Callable[[Book], str] = book_label) -> dict:
    """The book as the API gives it. label_of: book_labeller(), for a list of them."""
    return {
        "id": b.id,
        "series_id": b.series_id,
        "label": label_of(b),
        "file_name": b.file_name,
        "format": b.format,
        "page_count": b.page_count,
        "error": book_error(b),
        "volume": b.volume,
        "chapter": b.chapter,
        "chapter_end": b.chapter_end,
        "extra": b.extra,
        "extra_index": b.extra_index,
        "revision": b.revision,
        "hidden": b.hidden,
        "duplicate": b.duplicate_flag,
        "sort_index": b.sort_index,
        "hidden_by_owner": b.hidden_by_owner,
        "manual": b.has_override,
        "placed": b.sort_override is not None,  # put in its place by hand (#530)
        "override": {
            "volume": b.override_volume,
            "chapter": b.override_chapter,
            "chapter_end": b.override_chapter_end,
            "extra": b.override_extra,
        },
        "file_size": b.file_size,
        "version": int(b.mtime),
        "thumbnail": f"/api/books/{b.id}/thumbnail?v={int(b.mtime)}",
        "page": progress.page if progress else 0,
        "completed": bool(progress and progress.completed),
    }


def continue_target(db: Session, series_id: int) -> tuple[Book | None, int]:
    """(book, page) to continue reading, or (None, 0) when everything is read."""
    return continue_targets(db, [series_id])[series_id]


def continue_targets(db: Session, series_ids: Iterable[int]) -> dict[int, tuple[Book | None, int]]:
    """{series id: (book, page)} to continue reading in each, (None, 0) when everything is read: the book
    last read if it isn't finished, else the next one not read yet; nothing read yet, the first. Of the
    readable books (visible, no error), in reading order. A few queries for any number of series, without
    loading every book of each (Continue reading asks for dozens of long series at once)."""
    ids = list(dict.fromkeys(series_ids))
    if not ids:
        return {}
    readable = and_(Book.missing_since.is_(None), Book.hidden.is_(False), Book.error.is_(None))
    # per series, the user's progress row read last. SQLite takes the other columns from the row with
    # the max() (its "bare columns"), so this is one pass over the series' progress rows.
    latest = {
        sid: (book_id, page, done)
        for sid, book_id, page, done, _ in (
            db.query(Book.series_id, Progress.book_id, Progress.page, Progress.completed, func.max(Progress.updated_at))
            .join(Progress, my_progress_join())
            .filter(Book.series_id.in_(ids), readable)
            .group_by(Book.series_id)
        )
    }
    books = {b.id: b for b in db.query(Book).filter(Book.id.in_([v[0] for v in latest.values()]))} if latest else {}
    out: dict[int, tuple[Book | None, int]] = {}
    for sid in ids:
        found = latest.get(sid)
        if found is None:  # nothing read yet: the first book
            out[sid] = (visible_books_query(db, sid).filter(Book.error.is_(None)).order_by(Book.id).first(), 0)
            continue
        book_id, page, done = found
        last = books[book_id]
        if not done:
            out[sid] = (last, page)
            continue
        out[sid] = next_unread(db, last)
    return out


def next_unread(db: Session, book: Book) -> tuple[Book | None, int]:
    """(book, page) to continue at once `book` is finished: the next one in reading order that isn't read, or
    (None, 0) when there's none."""
    row = (
        db.query(Book, Progress.page)
        .outerjoin(Progress, my_progress_join())
        .filter(
            Book.series_id == book.series_id,
            Book.missing_since.is_(None),
            Book.hidden.is_(False),
            Book.error.is_(None),
            or_(Book.sort_index > book.sort_index, and_(Book.sort_index == book.sort_index, Book.id > book.id)),
            Progress.completed.is_not(True),
        )
        .order_by(Book.sort_index, Book.id)
        .first()
    )
    return (row[0], row[1] or 0) if row else (None, 0)


def not_found(model: type) -> HTTPException:
    """The 404 for a `model` row that isn't there, saying what wasn't found."""
    # whole sentences for the usual ones (a translation can't decline an English class name)
    known = {"Series": N_("Series not found"), "Book": N_("Book not found"), "Library": N_("Library not found")}
    name = model.__name__
    return HTTPException(404, t(known[name]) if name in known else t("{what} not found", what=name))


def get_or_404[M](db: Session, model: type[M], id_: int) -> M:
    """The row of `model` with that id, or a 404 that says what wasn't found."""
    obj = db.get(model, id_)
    if obj is None:
        raise not_found(model)
    return obj


def ensure_inside_library(db: Session, path: str) -> Path:
    """Path safety: refuse any file outside configured library roots."""
    p = Path(path).resolve()
    for (root,) in db.query(Library.root_path):
        r = Path(root).resolve()
        if p == r or r in p.parents:
            return p
    raise HTTPException(403, "File is outside the library folders")


class BookNumbers(NamedTuple):
    """The numbering of a visible book: what covered_chapters() and collection() read."""

    eff_volume: float | None
    eff_chapter: float | None
    eff_chapter_end: float | None
    eff_extra: bool
    hidden: bool = False
    page_count: int = 0


type Numbered = Book | BookNumbers  # a book's numbers, as numbering() reads them


def book_numbers(db: Session, *conditions: ColumnElement[bool]) -> dict[int, list[BookNumbers]]:
    """{series id: [BookNumbers]} for the visible books matching the conditions. Reads only the
    number columns: much cheaper than loading whole Book rows for many series."""
    chapter = func.coalesce(Book.override_chapter, Book.chapter)
    q = db.query(
        Book.series_id,
        func.coalesce(Book.override_volume, Book.volume),
        chapter,
        case((Book.override_chapter.is_not(None), Book.override_chapter_end), else_=Book.chapter_end),
        func.coalesce(Book.override_extra, Book.extra),
        Book.page_count,
    ).filter(Book.missing_since.is_(None), Book.hidden.is_(False), *conditions)
    out: dict[int, list[BookNumbers]] = {}
    for sid, vol, ch, end, extra, pages in q:
        out.setdefault(sid, []).append(BookNumbers(vol, ch, end, bool(extra), page_count=pages or 0))
    return out


def covered_chapters(books: Iterable[Numbered]) -> list[list[int]]:
    """The whole chapter numbers the visible, non-extra books cover (ranges included), as
    [[first, last], ...] runs. Never every number of a range: a file name can say 5-2000000000."""
    spans = []
    for b in books:
        ch = b.eff_chapter
        if ch is None or b.eff_extra or b.hidden:
            continue
        end = b.eff_chapter_end if b.eff_chapter_end is not None else ch
        spans.append((int(ch), int(end)))
    return _merged(spans)


def _merged(spans: Iterable[tuple[int, int]]) -> list[list[int]]:
    """(first, last) spans of whole numbers, in any order, joined where they overlap or follow each
    other: (4, 6), (1, 3), (9, 9) -> [[1, 6], [9, 9]]. One that ends before it starts is left out."""
    out: list[list[int]] = []
    for first, last in sorted(spans):
        if last < first:
            continue
        if out and first <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], last)
        else:
            out.append([first, last])
    return out


def _ranges(nums: Iterable[int]) -> list[list[int]]:
    """Whole numbers as [[first, last], ...] runs: {1, 2, 3, 7} -> [[1, 3], [7, 7]]."""
    return _merged((n, n) for n in nums)


def check_book_number(kind: Literal["volume", "chapter"], n: float | None) -> None:
    """400 for a volume or chapter set by hand that is below 0, NaN or infinity (JSON from Python and others can
    have those): they break sorting, and a list with one in it can't be sent."""
    texts = {"volume": N_("The volume can't be below 0"), "chapter": N_("The chapter can't be below 0")}
    if n is not None and not (math.isfinite(n) and n >= 0):
        raise HTTPException(400, t(texts[kind]))


def numbering(books: Iterable[Numbered]) -> dict:
    """What the visible books' numbers say about the series, apart from its metadata. Worked out
    when the books change (walker.apply_order) and stored on the series, so lists of many series
    don't read every book: {"unit": "volume" | "chapter" | None, "have": [[first, last], ...] of
    the unit's whole numbers here, "chapters": the same for every chapter covered, and for volumes
    "pages": the usual (median) pages per volume file, which tells editions apart, and "single":
    true when the series is one file without a number (a one-shot, see _single_file_unit())}.
    Books numbered by volume only count by volume, books with a chapter number by chapter;
    a mix of both (or no numbers) has no unit."""
    main = [b for b in books if not b.hidden and not b.eff_extra]
    by_chapter = [b for b in main if b.eff_chapter is not None]
    by_volume = [b for b in main if b.eff_chapter is None and b.eff_volume is not None]
    chapters = covered_chapters(by_chapter)
    if by_chapter and not by_volume:
        unit, have = "chapter", chapters
    elif by_volume and not by_chapter:
        unit = "volume"
        have = _ranges({int(v) for b in by_volume if (v := b.eff_volume) is not None and v.is_integer()})
    else:
        unit, have = None, []
    out = {"unit": unit, "have": have, "chapters": chapters}
    pages = sorted(n for b in by_volume if (n := getattr(b, "page_count", 0) or 0) > 0)
    if unit == "volume" and pages:
        out["pages"] = pages[len(pages) // 2]
    if len(main) == 1 and unit is None:
        out["single"] = True
    return out


def numberings(db: Session, series: Iterable[Any]) -> dict[int, dict]:
    """{series id: numbering()} for these series (objects or rows with id and numbering): the stored
    one, or worked out now for a series that has none yet."""
    out = {s.id: s.numbering for s in series if s.numbering is not None}
    todo = [s.id for s in series if s.numbering is None]
    for part in batched(todo, 5000):  # SQLite takes at most 32,766 values in a query
        books = book_numbers(db, Book.series_id.in_(part))
        out.update({sid: numbering(books.get(sid, [])) for sid in part})
    return out


def series_lengths(db: Session, series: Iterable[Any]) -> dict[int, dict]:
    """{series id: how long the copy here is}, to compare it with a source's entry (Fix match, Needs attention).
    Only the visible books, so not an older revision of one. "volumes" or "chapters": how many are here, of the one
    the files are numbered by (None: the other one, or a mix), whatever the match says the total is; "books";
    "unnumbered": the books among them those don't count (extras, files without a number); "pages": without the
    text books', whose page_count is their sections."""
    series = list(series)
    number = func.coalesce(Book.override_volume, Book.volume, Book.override_chapter, Book.chapter)
    skipped = or_(number.is_(None), func.coalesce(Book.override_extra, Book.extra).is_(True))
    counts: dict[int, tuple[int, int, int]] = {}
    for part in batched([s.id for s in series], 5000):  # SQLite takes at most 32,766 values in a query
        q = (
            db.query(
                Book.series_id,
                func.count(Book.id),
                func.sum(case((skipped, 1), else_=0)),
                func.sum(case((Book.format == TEXT_BOOK, 0), else_=Book.page_count)),
            )
            .filter(Book.series_id.in_(part), Book.missing_since.is_(None), Book.hidden.is_(False))
            .group_by(Book.series_id)
        )
        counts.update({sid: (books, unnumbered or 0, pages or 0) for sid, books, unnumbered, pages in q})
    out: dict[int, dict] = {}
    for sid, num in numberings(db, series).items():
        have = sum(last - first + 1 for first, last in num.get("have") or [])
        books, unnumbered, pages = counts.get(sid, (0, 0, 0))
        out[sid] = {
            "volumes": have if num.get("unit") == "volume" else None,
            "chapters": have if num.get("unit") == "chapter" else None,
            "books": books,
            "unnumbered": unnumbered,
            "pages": pages,
        }
    return out


def chapter_gaps(num: dict) -> list[tuple[int, int]]:
    """[(after, before)] where whole chapters are missing, e.g. [(14, 52)], from a numbering()."""
    runs = num.get("chapters") or []
    return [(a[1], b[0]) for a, b in pairwise(runs)]


def collection_of(series: Series, num: dict) -> dict:
    """How much of the series is here, compared with the source's (or the owner's) total. Best effort:
    {"unit": "volume" | "chapter" | None, "owned": n, "total": N | None,
     "state": "complete" | "incomplete" | "unknown", "manual": bool}. num is the series' numbering().
    No unit (a mix of volumes and chapters), a missing total, or a series that isn't finished
    gives "unknown". A series the owner marked complete (collection_complete) is always "complete".
    Volumes count against the edition the files are from (edition_of()); when that isn't the
    regular one, "edition": {"volumes", "names", "regular", "manual"} says which."""
    out = _counted(series, num)
    out["manual"] = bool(getattr(series, "collection_complete", False))
    if out["manual"]:
        out["state"] = "complete"
    return out


def edition_of(series: Series, num: dict) -> int | None:
    """The volume count of the edition the files are from: the owner's pick, or the MangaUpdates
    edition the pages per file point to, or the regular count (editions.regular_of())."""
    picked = getattr(series, "edition_volumes", None)
    if picked:
        return picked
    have = num.get("have") or []
    listed = getattr(series, "editions", None)
    return editions.pick(
        editions.regular_of(series.volumes_total, listed), listed, num.get("pages"), have[-1][1] if have else 0
    )


def _single_file_unit(series: Series, num: dict) -> str | None:
    """A series that is one file without a number ("Title (2025) (Digital).cbz") is its one volume
    (or chapter) when the metadata says it has just one: "volume" | "chapter" | None."""
    if not num.get("single"):
        return None
    if edition_of(series, num) == 1:
        return "volume"
    if not series.volumes_total and series.chapters_total == 1:
        return "chapter"
    return None


def _counted(series: Series, num: dict) -> dict:
    unit, have = num.get("unit"), num.get("have") or []
    if unit is None and (unit := _single_file_unit(series, num)):
        have = [[1, 1]]
    if unit is None:
        return {"unit": None, "owned": 0, "total": None, "state": "unknown"}
    extra = {}
    if unit == "chapter":
        total = series.chapters_total
    else:
        total = edition_of(series, num)
        picked = bool(getattr(series, "edition_volumes", None))
        listed = getattr(series, "editions", None)
        regular = editions.regular_of(series.volumes_total, listed)
        if total and (total != regular or picked):
            extra = {
                "edition": {
                    "volumes": total,
                    "names": editions.names_of(listed, total),
                    "regular": regular,
                    "manual": picked,
                }
            }
    if not total:
        return {"unit": unit, "owned": sum(b - a + 1 for a, b in have), "total": None, "state": "unknown", **extra}
    owned = sum(max(0, min(b, total) - max(a, 1) + 1) for a, b in have)
    state = "unknown"
    if series.publication_status == "FINISHED":
        state = "complete" if owned == total else "incomplete"
    return {"unit": unit, "owned": owned, "total": total, "state": state, **extra}


def collection(series: Series, books: Iterable[Numbered]) -> dict:
    """collection_of() from the books themselves."""
    return collection_of(series, numbering(books))
