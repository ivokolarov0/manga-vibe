"""How a library looks (#608): the picture on its card on Home, its colour and its icon. Kept in the library's row
(Shelf.picture...), for the whole server; an own picture's file is app/library_pictures.py's.

A picked series that's gone, missing or in another library now isn't an error: a random cover shows instead."""

import re

from sqlalchemy import ColumnElement, func
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.plugins.sdk import (
    Series,
    Shelf,
    display_title,
    library_pictures,
    poster_version,
    title_lang,
    visible_series,
)

from . import core

PICTURES = ("random", "series", "own")
COLOR_RE = re.compile(r"^#[0-9a-f]{6}\Z")  # \Z: not one with a line break after it, as $ would take
# in the page's icons (templates/shell/icons.html); their names for people are in libraries.js
ICONS = (
    "books",
    "book-open",
    "bookmark",
    "star",
    "heart",
    "smile",
    "bolt",
    "moon",
    "globe",
    "palette",
    "image",
    "phone",
    "users",
    "shield",
)


def _shown_in(shelf: Shelf) -> list[ColumnElement[bool]]:
    return [core.shelf_column() == shelf.id, Series.missing_since.is_(None)]


def picked_series(db: Session, shelf: Shelf, *conds: ColumnElement[bool]) -> Series | None:
    """The series whose cover the library shows, while it's one of its series (and meets `conds`)."""
    if shelf.picture != "series" or shelf.picture_series_id is None:
        return None
    return db.query(Series).filter(Series.id == shelf.picture_series_id, *_shown_in(shelf), *conds).first()


def series_of(db: Session, shelf: Shelf, series_id: int) -> Series | None:
    """This series, if it's one of the library's."""
    return db.query(Series).filter(Series.id == series_id, *_shown_in(shelf)).first()


def seen_by(db: Session, request: Request) -> list[ColumnElement[bool]]:
    """What the person asking may see, whatever list the request is for (?shelf=...)."""
    return visible_series(db, Request({**request.scope, "query_string": b""}))


def picture_url(db: Session, shelf: Shelf, conds: list[ColumnElement[bool]]) -> str:
    """The picture on the library's card for someone who may see `conds` (seen_by()); "" without any. Not for a
    locked library: the caller leaves those out."""
    if shelf.picture == "own" and library_pictures.path_of(shelf):
        return f"/api/plugins/libraries/api/shelves/{shelf.id}/picture?v={shelf.picture_version}"
    cover = picked_series(db, shelf, *conds) or (
        db.query(Series).filter(*_shown_in(shelf), *conds).order_by(func.random()).first()
    )
    # the big poster: a wide card crops it, and is twice as wide as a series card
    return f"/api/series/{cover.id}/poster?v={poster_version(cover)}" if cover else ""


def settings_of(db: Session, shelf: Shelf) -> dict:
    """What Settings → Libraries shows as picked: `picture` is what really shows, so "random" when the picked
    series or the own picture is gone; `own`: one was uploaded (it's kept while another is picked)."""
    own = library_pictures.path_of(shelf) is not None
    series = picked_series(db, shelf)
    picture = "series" if series else "own" if own and shelf.picture == "own" else "random"
    return {
        "picture": picture,
        "picture_series": {"id": series.id, "title": display_title(series, title_lang(db))} if series else None,
        "own": own,
    }


def for_log(db: Session, shelf: Shelf) -> str:
    """The picture for the activity log; with the start of its version: one own picture isn't another."""
    if shelf.picture == "own":
        return f"own ({(shelf.picture_version or '')[:8]})"
    series = db.get(Series, shelf.picture_series_id) if shelf.picture == "series" else None
    return series.folder_name if series else "random"
