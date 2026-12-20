"""Collections and reading lists (built-in plugin, issue #392): group series by hand, and read books across
series in an order of your own.

- A **collection** is a named group of series ("Monogatari", "Gifts from Ana"). It shows like the library:
  #/library?collection=<id> is the library with only its series (series_filter below), with a bar naming it.
  The library's Collections button picks one; the series page's Collections menu and the library's
  multi-select add series to one.
- A **reading list** is books in an order to read them (a crossover, a franchise's reading order). The series
  page's books each have an "Add to reading list" button. The Collections page shows a list's books in order
  with your progress; reorder them by dragging or with the arrows. A book opened from a list reads on through
  the list: the reader is opened with ?list=<id>, and book_neighbours() (Plugin API 59) gives it the list's
  next and previous book instead of the series'.

Lists belong to the person who made them (with accounts); "Shared" shows one to everyone, who can read it
but not change it. A list only ever shows the series this request may see (a locked or hidden library's
are left out). The Collections page (#/p/collections, Plugin.pages, issue #434) is everyone's; Settings → My
reading lists it too.

Its API, at /api/plugins/collections/api/:
- GET lists?kind=collection|list: the lists you see (yours and the shared ones), with how many series or
  books, the cover and whose it is
- POST lists {kind, name, shared}: a new one; PATCH lists/<id> {name, shared, cover_series_id}; DELETE lists/<id>
- GET lists/<id>: one list: a collection's series ids, a reading list's books in order with your progress
- POST lists/<id>/items {ids}: add series (a collection) or books (a reading list) at the end (answers
  with the ids really added)
- POST lists/<id>/items/remove {ids}: take them out; PUT lists/<id>/order {items}: the items' new order
- GET series/<id>/collections and books/<id>/lists: your own lists, and whether each holds it
"""

from collections.abc import Sequence
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, Row, false

from app import users
from app.plugins import Context, Page, Plugin, Screenshot
from app.plugins.sdk import (
    N_,
    Book,
    Progress,
    Route,
    Series,
    book_label,
    display_title,
    get_or_404,
    poster_version,
    t,
    title_lang,
    visible_series,
)
from app.plugins.web import plugin_ctx

from . import store

HERE = Path(__file__).parent
router = APIRouter(route_class=Route)
ID = "collections"


def _read(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


def _int(value: object) -> int | None:
    """An id from an address (plain 0-9 digits only), else None."""
    value = str(value or "")
    return int(value) if value.isascii() and value.isdecimal() else None


def _seen(ctx: Context, list_id: int) -> Row:
    """A list the person may see (theirs or shared), else 404."""
    row = store.get(ctx.db, list_id)
    if row is None or (row.user_id != users.current_id() and not row.shared):
        raise HTTPException(404, "No such list")
    return row


def _mine(ctx: Context, list_id: int) -> Row:
    """A list the person may change (their own)."""
    row = _seen(ctx, list_id)
    if row.user_id != users.current_id():
        raise HTTPException(403, "Only the person who made this list can change it")
    return row


def _visible_series(ctx: Context, request: Request, ids: list[int]) -> dict[int, Series]:
    """{id: Series} of these that exist and this request may see."""
    if not ids:
        return {}
    q = ctx.db.query(Series).filter(
        Series.id.in_(list(ids)), Series.missing_since.is_(None), *visible_series(ctx.db, request)
    )
    return {s.id: s for s in q}


def _books(ctx: Context, request: Request, ids: list[int]) -> dict[int, tuple[Book, Series]]:
    """{id: (Book, Series)} of these books that exist, aren't missing and whose series this request may see."""
    if not ids:
        return {}
    rows = (
        ctx.db.query(Book, Series)
        .join(Series, Series.id == Book.series_id)
        .filter(
            Book.id.in_(list(ids)),
            Book.missing_since.is_(None),
            Book.hidden.is_(False),
            *visible_series(ctx.db, request),
        )
    )
    return {b.id: (b, s) for b, s in rows}


def _poster(s: Series) -> str:
    return f"/api/series/{s.id}/poster?size=sm&v={poster_version(s)}"


def _summary(ctx: Context, request: Request, row: Row, entries: Sequence[Row] | None = None) -> dict:
    """A list as the pages show it: name, kind, shared, whose, how many, the cover."""
    entries = store.entries(ctx.db, row.id) if entries is None else entries
    found: dict[int, Series]
    if row.kind == "collection":
        found = _visible_series(ctx, request, [e.series_id for e in entries])
        order = [e.series_id for e in entries if e.series_id in found]
    else:
        books = _books(ctx, request, [e.book_id for e in entries])
        found = {s.id: s for _, s in books.values()}
        order = [books[e.book_id][1].id for e in entries if e.book_id in books]
    cover = found.get(row.cover_series_id) or (found[order[0]] if order else None)
    mine = row.user_id == users.current_id()
    owner = None
    if not mine:
        from app.plugins import manager

        u = manager.find_user(ctx.db, row.user_id)
        owner = u.name if u else None
    return {
        "id": row.id,
        "kind": row.kind,
        "name": row.name,
        "shared": bool(row.shared),
        "mine": mine,
        "owner": owner,
        "count": len(order),
        "cover": _poster(cover) if cover else None,
        "cover_series_id": row.cover_series_id,
    }


@router.get("/lists")
def get_lists(
    request: Request, kind: str | None = Query(None, pattern="^(collection|list)$"), ctx: Context = Depends(plugin_ctx)
) -> list[dict]:
    return [_summary(ctx, request, row) for row in store.of_user(ctx.db, users.current_id(), kind)]


class NewList(BaseModel):
    kind: str = Field(pattern="^(collection|list)$")
    name: str = Field(min_length=1, max_length=store.NAME_MAX)
    shared: bool = False
    ids: list[int] = Field(default_factory=list, max_length=5000)  # series or books to put in straight away


@router.post("/lists")
def new_list(body: NewList, request: Request, ctx: Context = Depends(plugin_ctx)) -> dict:
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Give the list a name")
    list_id = store.create(ctx.db, users.current_id(), body.kind, name, body.shared)
    if body.ids:
        store.add(ctx.db, list_id, body.kind, _allowed(ctx, request, body.kind, body.ids))
    ctx.db.commit()
    return _summary(ctx, request, _seen(ctx, list_id))


class ListChange(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=store.NAME_MAX)
    shared: bool | None = None
    cover_series_id: int | None = None


@router.patch("/lists/{list_id}")
def change_list(list_id: int, body: ListChange, request: Request, ctx: Context = Depends(plugin_ctx)) -> dict:
    _mine(ctx, list_id)
    values: dict[str, object] = {}
    if body.name is not None:
        if not body.name.strip():
            raise HTTPException(400, "Give the list a name")
        values["name"] = body.name.strip()
    if body.shared is not None:
        values["shared"] = body.shared
    if "cover_series_id" in body.model_fields_set:  # null: its first series' poster again
        values["cover_series_id"] = body.cover_series_id
    if values:
        store.change(ctx.db, list_id, **values)
        ctx.db.commit()
    return _summary(ctx, request, _seen(ctx, list_id))


@router.delete("/lists/{list_id}")
def delete_list(list_id: int, ctx: Context = Depends(plugin_ctx)) -> dict:
    _mine(ctx, list_id)
    store.remove(ctx.db, list_id)
    ctx.db.commit()
    return {"ok": True}


@router.get("/lists/{list_id}")
def get_list(list_id: int, request: Request, ctx: Context = Depends(plugin_ctx)) -> dict:
    """One list: a collection's series ids (its page is the library, filtered), or a reading list's books
    in order, each with your progress and the item's id (for reordering)."""
    row = _seen(ctx, list_id)
    entries = store.entries(ctx.db, list_id)
    out = _summary(ctx, request, row, entries)
    if row.kind == "collection":
        found = _visible_series(ctx, request, [e.series_id for e in entries])
        out["series"] = [e.series_id for e in entries if e.series_id in found]
        return out
    books = _books(ctx, request, [e.book_id for e in entries])
    progress = (
        {
            p.book_id: p
            for p in ctx.db.query(Progress).filter(
                Progress.book_id.in_(list(books)), Progress.user_id == users.current_id()
            )
        }
        if books
        else {}
    )
    lang = title_lang(ctx.db)
    out["books"] = []
    for e in entries:
        if e.book_id not in books:
            continue
        b, s = books[e.book_id]
        p = progress.get(b.id)
        out["books"].append(
            {
                "item": e.id,
                "id": b.id,
                "label": book_label(b),
                "series_id": s.id,
                "series_title": display_title(s, lang),
                "pages": b.page_count,
                "page": p.page if p else 0,
                "completed": bool(p and p.completed),
                "thumbnail": f"/api/books/{b.id}/thumbnail?v={int(b.mtime)}",
            }
        )
    return out


def _allowed(ctx: Context, request: Request, kind: str, ids: list[int]) -> list[int]:
    """The ids of these that exist and this request may see (a list never gets what its maker can't see)."""
    found = set(_visible_series(ctx, request, ids) if kind == "collection" else _books(ctx, request, ids))
    return [i for i in ids if i in found]


class Ids(BaseModel):
    ids: list[int] = Field(max_length=5000)


@router.post("/lists/{list_id}/items")
def add_items(list_id: int, body: Ids, request: Request, ctx: Context = Depends(plugin_ctx)) -> dict:
    """Add at the end. `ids`: the ones really added (not already in it), so taking them out again can
    leave alone the ones that were there before."""
    row = _mine(ctx, list_id)
    ids = _allowed(ctx, request, row.kind, body.ids)
    added = store.add(ctx.db, list_id, row.kind, ids)
    ctx.db.commit()
    return {"added": len(added), "skipped": len(body.ids) - len(added), "ids": added}


@router.post("/lists/{list_id}/items/remove")
def remove_items(list_id: int, body: Ids, ctx: Context = Depends(plugin_ctx)) -> dict:
    """Take these series (a collection) or books (a reading list) out."""
    row = _mine(ctx, list_id)
    n = store.take_out(ctx.db, list_id, row.kind, body.ids)
    ctx.db.commit()
    return {"removed": n}


class Order(BaseModel):
    items: list[int] = Field(max_length=5000)


@router.put("/lists/{list_id}/order")
def reorder(list_id: int, body: Order, ctx: Context = Depends(plugin_ctx)) -> dict:
    _mine(ctx, list_id)
    store.reorder(ctx.db, list_id, body.items)
    ctx.db.commit()
    return {"ok": True}


@router.get("/series/{series_id}/collections")
def series_collections(series_id: int, ctx: Context = Depends(plugin_ctx)) -> list[dict]:
    """Your own collections, and whether each holds this series (the series page's menu)."""
    get_or_404(ctx.db, Series, series_id)
    uid = users.current_id()
    has = set(store.containing(ctx.db, uid, "collection", series_id=series_id))
    return [
        {"id": r.id, "name": r.name, "has": r.id in has, "cover": r.cover_series_id == series_id}
        for r in store.of_user(ctx.db, uid, "collection")
        if r.user_id == uid
    ]


@router.get("/books/{book_id}/lists")
def book_lists(book_id: int, ctx: Context = Depends(plugin_ctx)) -> list[dict]:
    """Your own reading lists, and whether each holds this book."""
    get_or_404(ctx.db, Book, book_id)
    uid = users.current_id()
    has = set(store.containing(ctx.db, uid, "list", book_id=book_id))
    return [
        {"id": r.id, "name": r.name, "has": r.id in has} for r in store.of_user(ctx.db, uid, "list") if r.user_id == uid
    ]


class Collections(Plugin):
    id = ID
    category = "library"
    name = "Collections and reading lists"
    version = "1.0"
    description = (
        "Group series by hand into collections, and make reading lists of books from any series in "
        "the order to read them; the reader goes on to the list's next book. Yours, or shared with "
        "everyone. Built in."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/page.webp",
            N_("Collections: series grouped by hand, and reading lists of books in the order to read them"),
            [{"x": 20.47, "y": 8.12, "w": 77.5, "h": 87.53}],
        ),
        Screenshot(
            "shots/series-page.webp",
            N_("On a series' page: add it to a collection"),
            [{"x": 70.86, "y": 49.0, "w": 11.58, "h": 6.5}, {"x": 0.62, "y": 56.25, "w": 17.11, "h": 6.5}],
        ),
        Screenshot(
            "shots/library.webp",
            N_("In the library: pick a collection to see only its series"),
            [{"x": 42.75, "y": 16.49, "w": 10.75, "h": 6.0}, {"x": 0.62, "y": 56.25, "w": 17.11, "h": 6.5}],
        ),
    ]
    permissions = [
        "Keeps your collections and reading lists in MangaVibe's database; connects to nothing",
        "Adds a Collections page, a Collections button to the library and the series page, and "
        "an Add to reading list button to each book",
    ]
    pages = [Page("collections", N_("Collections"), icon="books", category="reading")]
    router = router
    js = _read("collections.js")
    css = _read("collections.css")
    html = {
        "page:collections": _read("page.html"),
        "nav-items": (_read("nav.html"), 55),
        "library-tools": _read("library_tools.html"),
        "home-top": _read("banner.html"),
        "series-actions": _read("series_actions.html"),
        "book-row": _read("book_row.html"),
        "select-menu": _read("select_menu.html"),
        "sheets": _read("picker.html"),
    }

    def on_start(self, ctx: Context, /) -> None:
        store.ensure_tables(ctx.db)

    def on_user_removed(self, ctx: Context, user_id: int, /) -> None:
        store.forget_user(ctx.db, user_id)

    def series_filter(self, ctx: Context, request: Request, /) -> list[ColumnElement[bool]]:
        """?collection=<id> on a list (the library): only that collection's series. A list the person may
        not see shows nothing."""
        value = request.query_params.get("collection")
        if not value:
            return []
        list_id = _int(value)
        row = store.get(ctx.db, list_id) if list_id is not None else None
        if row is None or row.kind != "collection" or (row.user_id != users.current_id() and not row.shared):
            return [false()]
        ids = [e.series_id for e in store.entries(ctx.db, row.id) if e.series_id is not None]
        return [Series.id.in_(ids)] if ids else [false()]

    def book_neighbours(self, ctx: Context, book: Book, request: Request, /) -> dict | None:
        """Reading through a reading list (?list=<id>): the list's books before and after this one, of the
        ones this request may see and can read."""
        list_id = _int(request.query_params.get("list"))
        row = store.get(ctx.db, list_id) if list_id is not None else None
        if row is None or row.kind != "list" or (row.user_id != users.current_id() and not row.shared):
            return None
        ids = [e.book_id for e in store.entries(ctx.db, row.id)]
        books = {b.id: b for b, _ in _books(ctx, request, ids).values() if b.error is None}
        books.setdefault(book.id, book)  # the one open is in the order even if it couldn't be listed
        order = [i for i in ids if i in books]
        if book.id not in order:
            return None
        i = order.index(book.id)
        return {
            "prev": books[order[i - 1]] if i > 0 else None,
            "next": books[order[i + 1]] if i < len(order) - 1 else None,
            "keep": f"list={row.id}",
            "label": t("the reading list {name}", name=row.name),
        }
