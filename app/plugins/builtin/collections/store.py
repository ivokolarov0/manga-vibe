"""The Collections plugin's tables (#392): `collection` (a named list, owned by a person, maybe shared with
everyone) and `collection_item` (what's in it, in order).

Two kinds of list: "collection", series picked by hand (order doesn't matter, they show like the library),
and "list", a reading list: books from any series in the order to read them. An item is a series (a
collection's) or a book (a reading list's); both are kept by id, and a deleted series or book leaves its
items behind, which the lists skip (and clean up when they're read).

The plugin's own tables, made when it starts.
"""

from collections.abc import Collection, Iterable, Sequence
from datetime import datetime, UTC
from typing import Any

from sqlalchemy import (
    Boolean,
    Column,
    ColumnElement,
    CursorResult,
    DateTime,
    Index,
    Integer,
    MetaData,
    Row,
    String,
    Table,
    delete,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.orm import Session

from app.plugins.sdk import has_table

KINDS = ("collection", "list")
NAME_MAX = 80

metadata = MetaData()
lists = Table(
    "collection",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", Integer, nullable=False),  # who made it (only they change it)
    Column("kind", String, nullable=False),  # collection | list
    Column("name", String, nullable=False),
    Column("shared", Boolean, nullable=False, default=False),  # everyone sees it (read only)
    Column("cover_series_id", Integer),  # the poster shown for it; None: its first series'
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
    Index("ix_collection_user", "user_id", "kind"),
)
items = Table(
    "collection_item",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("collection_id", Integer, nullable=False),
    Column("series_id", Integer),  # a collection's
    Column("book_id", Integer),  # a reading list's
    Column("position", Integer, nullable=False, default=0),
    Column("added_at", DateTime, nullable=False),
    Index("ix_collection_item_list", "collection_id", "position"),
    Index("ix_collection_item_series", "series_id"),
    Index("ix_collection_item_book", "book_id"),
)
L, It = lists.c, items.c  # the two tables' columns


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def ensure_tables(db: Session) -> None:
    metadata.create_all(db.get_bind(), checkfirst=True)


def forget_user(db: Session, user_id: int) -> None:
    """A removed account's lists go, with what's in them (on_user_removed): a shared one too, it was
    theirs. Nothing to do before the plugin first ran."""
    if not has_table(db, lists.name):
        return
    theirs = select(lists.c.id).where(lists.c.user_id == user_id)
    db.execute(delete(items).where(items.c.collection_id.in_(theirs)))
    db.execute(delete(lists).where(lists.c.user_id == user_id))


def visible(user_id: int) -> ColumnElement[bool]:
    """The lists someone sees: their own and the shared ones."""
    return or_(L.user_id == user_id, L.shared.is_(True))


def get(db: Session, list_id: int) -> Row | None:
    return db.execute(select(lists).where(L.id == list_id)).first()


def of_user(db: Session, user_id: int, kind: str | None = None) -> Sequence[Row]:
    q = select(lists).where(visible(user_id)).order_by(func.lower(L.name), L.id)
    if kind:
        q = q.where(L.kind == kind)
    return db.execute(q).all()


def create(db: Session, user_id: int, kind: str, name: str, shared: bool = False) -> int:
    t = now()
    return db.execute(
        lists.insert()
        .values(user_id=user_id, kind=kind, name=name, shared=bool(shared), created_at=t, updated_at=t)
        .returning(L.id)
    ).scalar_one()


def change(db: Session, list_id: int, **values: Any) -> None:
    db.execute(update(lists).where(L.id == list_id).values(updated_at=now(), **values))


def remove(db: Session, list_id: int) -> None:
    db.execute(delete(items).where(It.collection_id == list_id))
    db.execute(delete(lists).where(L.id == list_id))


def entries(db: Session, list_id: int) -> Sequence[Row]:
    """Its items in order: rows with id, series_id, book_id, position."""
    return db.execute(select(items).where(It.collection_id == list_id).order_by(It.position, It.id)).all()


def add(db: Session, list_id: int, kind: str, ids: Iterable[int]) -> list[int]:
    """Add series (a collection) or books (a reading list) at the end; ones already in it stay where they
    are. Returns the ids added."""
    col = It.series_id if kind == "collection" else It.book_id
    have = {v for (v,) in db.execute(select(col).where(It.collection_id == list_id))}
    pos = db.execute(select(func.coalesce(func.max(It.position), -1)).where(It.collection_id == list_id)).scalar_one()
    added: list[int] = []
    t = now()
    for i in dict.fromkeys(ids):
        if i in have:
            continue
        pos += 1
        db.execute(items.insert().values(collection_id=list_id, position=pos, added_at=t, **{col.name: i}))
        added.append(i)
    if added:
        change(db, list_id)
    return added


def take_out(db: Session, list_id: int, kind: str, ids: Iterable[int]) -> int:
    col = It.series_id if kind == "collection" else It.book_id
    done = db.execute(delete(items).where(It.collection_id == list_id, col.in_(list(ids))))
    assert isinstance(done, CursorResult)  # a DELETE's result (typed as a plain Result) counts its rows
    if done.rowcount:
        change(db, list_id)
    return done.rowcount


def reorder(db: Session, list_id: int, item_ids: list[int]) -> None:
    """Put the items in this order (ids of collection_item); ones left out go after them, as they were."""
    rest = [r.id for r in entries(db, list_id) if r.id not in set(item_ids)]
    mine = {r.id for r in entries(db, list_id)}
    for pos, item_id in enumerate([i for i in dict.fromkeys(item_ids) if i in mine] + rest):
        db.execute(update(items).where(It.id == item_id).values(position=pos))
    change(db, list_id)


def containing(
    db: Session, user_id: int, kind: str, series_id: int | None = None, book_id: int | None = None
) -> list[int]:
    """The ids of someone's own lists of `kind` that hold this series (or book)."""
    col, val = (It.series_id, series_id) if series_id is not None else (It.book_id, book_id)
    q = select(L.id).join(items, It.collection_id == L.id).where(L.user_id == user_id, L.kind == kind, col == val)
    return [i for (i,) in db.execute(q)]


def counts(db: Session, list_ids: Collection[int]) -> dict[int, int]:
    if not list_ids:
        return {}
    q = (
        select(It.collection_id, func.count(It.id))
        .where(It.collection_id.in_(list(list_ids)))
        .group_by(It.collection_id)
    )
    return dict(db.execute(q).all())
