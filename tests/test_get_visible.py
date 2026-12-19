"""get_visible_or_404 and hidden_from in the SDK (Plugin API 80, #487)."""

from datetime import datetime, UTC

import pytest
from fastapi import HTTPException, Request
from sqlalchemy import select

from app.db import SessionLocal
from app.models import Book, Series
from app.plugins import background_request
from app.plugins.sdk import get_visible_or_404, hidden_from

SHELVES = "/api/plugins/libraries/api/shelves"


@pytest.fixture
def locked(client):
    """A series on a library with a password; a request that hasn't unlocked it."""
    shelf = client.post(SHELVES, json={"name": "Locked for plugins"}).json()["id"]
    client.put(f"{SHELVES}/{shelf}/password", json={"password": "pw-9932"})
    with SessionLocal() as db:
        ids = list(db.scalars(select(Series.id).where(Series.missing_since.is_(None)).order_by(Series.id).limit(2)))
        db.get_one(Series, ids[0]).shelf_id = shelf
        db.commit()
    yield ids[0], ids[1]
    with SessionLocal() as db:
        db.get_one(Series, ids[0]).shelf_id = None
        db.commit()
    client.put(f"{SHELVES}/{shelf}/password", json={"current": "pw-9932", "password": ""})
    client.delete(f"{SHELVES}/{shelf}")


def refused(db, model, id_, **kw):
    with pytest.raises(HTTPException) as e:
        get_visible_or_404(db, background_request(), model, id_, **kw)
    return e.value.status_code, e.value.detail


def test_a_hidden_row_is_a_404_like_one_that_isnt_there(locked):
    hidden, shown = locked
    request = background_request()  # no cookie: nothing unlocked
    with SessionLocal() as db:
        assert get_visible_or_404(db, request, Series, shown).id == shown
        assert refused(db, Series, hidden) == refused(db, Series, 999999) == (404, "Series not found")
        book = db.scalars(select(Book).where(Book.series_id == hidden)).first()
        other = db.scalars(select(Book).where(Book.series_id == shown)).first()
        assert book is not None and other is not None
        assert refused(db, Book, book.id) == (404, "Book not found")
        assert get_visible_or_404(db, request, Book, other.id).id == other.id
        assert hidden_from(db, request, [shown, hidden]) is True
        assert hidden_from(db, request, [shown, None, 999999]) is False

    # a plugin's own query isn't the lists': ?shelf= of the locked library is no 403, and the same 404
    narrowed = Request({**request.scope, "query_string": b"shelf=1&collection=5"})
    with SessionLocal() as db:
        assert get_visible_or_404(db, narrowed, Series, shown).id == shown
        with pytest.raises(HTTPException) as e:
            get_visible_or_404(db, narrowed, Series, hidden)
        assert e.value.status_code == 404


def test_a_missing_one_only_when_asked(client):
    with SessionLocal() as db:
        s = db.scalars(select(Series).where(Series.missing_since.is_(None)).order_by(Series.id)).first()
        assert s is not None
        s.missing_since = datetime.now(UTC)
        db.flush()
        book = db.scalars(select(Book).where(Book.series_id == s.id)).first()
        assert book is not None
        try:
            assert refused(db, Series, s.id) == (404, "Series not found")
            assert get_visible_or_404(db, background_request(), Series, s.id, missing=True) is s
            # its books too: the scanner marks the series, not each book
            assert book.missing_since is None and refused(db, Book, book.id) == (404, "Book not found")
            assert get_visible_or_404(db, background_request(), Book, book.id, missing=True) is book
        finally:
            db.rollback()


def test_a_hidden_book_only_when_asked(client):
    with SessionLocal() as db:
        book = db.scalars(select(Book).join(Series).where(Series.missing_since.is_(None))).first()
        assert book is not None
        book.hidden = True
        db.flush()
        try:
            assert refused(db, Book, book.id) == (404, "Book not found")
            assert get_visible_or_404(db, background_request(), Book, book.id, hidden=True) is book
        finally:
            db.rollback()
