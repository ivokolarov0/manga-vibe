"""Bookmarks inside books, with notes (#400): each person marks pages to come back to.

/api/books/<id>/bookmarks and /api/series/<id>/bookmarks sit under the paths the libraries plugin guards
(a locked or hidden library's books aren't reachable); /api/bookmarks, every bookmark of the person,
leaves out the series the request may not see. A bookmark goes with its book (deleted with it, kept while
its file is missing). `moved`: the book has another number of pages than when the page was marked (the
file was replaced), so the page may have moved.
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement
from sqlalchemy.orm import Session

from app import users
from app.api.common import Route, book_label, display_title, get_or_404, retry_on_conflict, title_lang
from app.api.filters import visible_series
from app.db import get_db
from app.models import Book, Bookmark, Series, now
from app.plugins import manager as plugins

router = APIRouter(route_class=Route)
NOTE_MAX = 500


def _mine() -> ColumnElement[bool]:
    return Bookmark.user_id == users.current_id()


def bookmark_dict(m: Bookmark, b: Book) -> dict:
    return {
        "id": m.id,
        "book": b.id,
        "page": m.page,
        "note": m.note or "",
        "created_at": m.created_at.isoformat() if m.created_at else None,
        "moved": bool(m.page_count and b.page_count and m.page_count != b.page_count),
    }


@router.get("/api/books/{book_id}/bookmarks")
def book_bookmarks(book_id: int, db: Session = Depends(get_db)) -> list[dict]:
    """The person's bookmarks in this book, by page."""
    b = get_or_404(db, Book, book_id)
    rows = db.query(Bookmark).filter(_mine(), Bookmark.book_id == b.id).order_by(Bookmark.page)
    return [bookmark_dict(m, b) for m in rows]


class BookmarkBody(BaseModel):
    note: str | None = Field(None, max_length=NOTE_MAX)


@router.put("/api/books/{book_id}/bookmarks/{page}")
@retry_on_conflict  # the same page marked twice at once (a double tap, two tabs)
def put_bookmark(book_id: int, page: int, body: BookmarkBody | None = None, db: Session = Depends(get_db)) -> dict:
    """Mark page `page` (from 0); again: change its note (left out: the note stays as it is). A page
    past the book's end can't be marked, but one marked before the file got shorter keeps its note."""
    b = get_or_404(db, Book, book_id)
    m = db.query(Bookmark).filter(_mine(), Bookmark.book_id == b.id, Bookmark.page == page).one_or_none()
    if m is None and not 0 <= page < max(b.page_count, 1):
        raise HTTPException(400, "No such page")
    action = "added" if m is None else None
    if m is None:
        m = Bookmark(
            user_id=users.current_id(), book_id=b.id, page=page, note="", page_count=b.page_count, created_at=now()
        )
        db.add(m)
    if body is not None and body.note is not None and m.note != body.note.strip():
        m.note = body.note.strip()
        action = action or "changed"
    db.commit()
    if action:
        _emit(b, page, m.note or "", action)
    return bookmark_dict(m, b)


@router.delete("/api/books/{book_id}/bookmarks/{page}")
def delete_bookmark(book_id: int, page: int, db: Session = Depends(get_db)) -> dict:
    b = get_or_404(db, Book, book_id)
    n = db.query(Bookmark).filter(_mine(), Bookmark.book_id == b.id, Bookmark.page == page).delete()
    db.commit()
    if n:
        _emit(b, page, "", "removed")
    return {"ok": True, "deleted": n}


def _emit(b: Book, page: int, note: str, action: str) -> None:
    """on_bookmark_changed for the plugins (Plugin API 78, #485), after the commit."""
    plugins.emit(
        "on_bookmark_changed",
        {
            "at": now().isoformat(),
            "user_id": users.current_id(),
            "book_id": b.id,
            "series_id": b.series_id,
            "page": page,
            "note": note,
            "action": action,
        },
    )


@router.get("/api/series/{series_id}/bookmarks")
def series_bookmarks(series_id: int, db: Session = Depends(get_db)) -> list[dict]:
    """The person's bookmarks in the series, by book in reading order: [{book, label, pages, bookmarks}].
    Books hidden since (an older revision of a file) keep theirs here; missing files' are left out."""
    get_or_404(db, Series, series_id)
    books = (
        db.query(Book).filter(Book.series_id == series_id, Book.missing_since.is_(None)).order_by(Book.sort_index).all()
    )
    marks: dict[int, list[Bookmark]] = {}
    for m in db.query(Bookmark).filter(_mine(), Bookmark.book_id.in_([b.id for b in books])).order_by(Bookmark.page):
        marks.setdefault(m.book_id, []).append(m)
    return [
        {
            "book": b.id,
            "label": book_label(b),
            "pages": b.page_count,
            "version": int(b.mtime),
            "bookmarks": [bookmark_dict(m, b) for m in marks[b.id]],
        }
        for b in books
        if b.id in marks
    ]


@router.get("/api/bookmarks")
def all_bookmarks(request: Request, limit: int = 200, db: Session = Depends(get_db)) -> list[dict]:
    """Every bookmark of the person, newest first, with its series and book (the series this request may
    see; books whose file is missing left out)."""
    lang = title_lang(db)
    rows = (
        db.query(Bookmark, Book, Series)
        .join(Book, Book.id == Bookmark.book_id)
        .join(Series, Series.id == Book.series_id)
        .filter(_mine(), Book.missing_since.is_(None), *visible_series(db, request))
        .order_by(Bookmark.created_at.desc(), Bookmark.id.desc())
        .limit(max(1, min(limit, 1000)))
    )
    return [
        {**bookmark_dict(m, b), "label": book_label(b), "series": s.id, "series_title": display_title(s, lang)}
        for m, b, s in rows
    ]
