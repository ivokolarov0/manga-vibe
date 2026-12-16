"""The Collections plugin's tables (#392): `collection` (a named list, owned by a person, maybe shared with
everyone) and `collection_item` (what's in it, in order).

Two kinds of list: "collection", series picked by hand (order doesn't matter, they show like the library),
and "list", a reading list: books from any series in the order to read them. An item is a series (a
collection's) or a book (a reading list's); both are kept by id, and a deleted series or book leaves its
items behind, which the lists skip (and clean up when they're read).

The plugin's own tables, made when it starts.
"""
from datetime import datetime, UTC

from sqlalchemy import (Boolean, Column, DateTime, Index, Integer, MetaData, String, Table, delete, func, or_,
                        select, update)

KINDS = ("collection", "list")
NAME_MAX = 80

metadata = MetaData()
lists = Table(
    "collection", metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", Integer, nullable=False),   # who made it (only they change it)
    Column("kind", String, nullable=False),        # collection | list
    Column("name", String, nullable=False),
    Column("shared", Boolean, nullable=False, default=False),  # everyone sees it (read only)
    Column("cover_series_id", Integer),            # the poster shown for it; None: its first series'
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
    Index("ix_collection_user", "user_id", "kind"),
)
items = Table(
    "collection_item", metadata,
    Column("id", Integer, primary_key=True),
    Column("collection_id", Integer, nullable=False),
    Column("series_id", Integer),   # a collection's
    Column("book_id", Integer),     # a reading list's
    Column("position", Integer, nullable=False, default=0),
    Column("added_at", DateTime, nullable=False),
    Index("ix_collection_item_list", "collection_id", "position"),
    Index("ix_collection_item_series", "series_id"),
    Index("ix_collection_item_book", "book_id"),
)
L, I = lists.c, items.c


def now():
    return datetime.now(UTC).replace(tzinfo=None)


def ensure_tables(db) -> None:
    metadata.create_all(db.get_bind(), checkfirst=True)


def visible(user_id):
    """The lists someone sees: their own and the shared ones."""
    return or_(L.user_id == user_id, L.shared.is_(True))


def get(db, list_id):
    return db.execute(select(lists).where(L.id == list_id)).first()


def of_user(db, user_id, kind=None):
    q = select(lists).where(visible(user_id)).order_by(func.lower(L.name), L.id)
    if kind:
        q = q.where(L.kind == kind)
    return db.execute(q).all()


def create(db, user_id, kind, name, shared=False) -> int:
    t = now()
    return db.execute(lists.insert().values(user_id=user_id, kind=kind, name=name, shared=bool(shared),
                                            created_at=t, updated_at=t)).inserted_primary_key[0]


def change(db, list_id, **values) -> None:
    db.execute(update(lists).where(L.id == list_id).values(updated_at=now(), **values))


def remove(db, list_id) -> None:
    db.execute(delete(items).where(I.collection_id == list_id))
    db.execute(delete(lists).where(L.id == list_id))


def entries(db, list_id):
    """Its items in order: rows with id, series_id, book_id, position."""
    return db.execute(select(items).where(I.collection_id == list_id).order_by(I.position, I.id)).all()


def add(db, list_id, kind, ids) -> list[int]:
    """Add series (a collection) or books (a reading list) at the end; ones already in it stay where they
    are. Returns the ids added."""
    col = I.series_id if kind == "collection" else I.book_id
    have = {v for (v,) in db.execute(select(col).where(I.collection_id == list_id))}
    pos = db.execute(select(func.coalesce(func.max(I.position), -1)).where(I.collection_id == list_id)).scalar()
    added, t = [], now()
    for i in dict.fromkeys(ids):
        if i in have:
            continue
        pos += 1
        db.execute(items.insert().values(collection_id=list_id, position=pos, added_at=t,
                                         **{col.name: i}))
        added.append(i)
    if added:
        change(db, list_id)
    return added


def take_out(db, list_id, kind, ids) -> int:
    col = I.series_id if kind == "collection" else I.book_id
    n = db.execute(delete(items).where(I.collection_id == list_id, col.in_(list(ids)))).rowcount
    if n:
        change(db, list_id)
    return n


def reorder(db, list_id, item_ids) -> None:
    """Put the items in this order (ids of collection_item); ones left out go after them, as they were."""
    rest = [r.id for r in entries(db, list_id) if r.id not in set(item_ids)]
    mine = {r.id for r in entries(db, list_id)}
    for pos, item_id in enumerate([i for i in dict.fromkeys(item_ids) if i in mine] + rest):
        db.execute(update(items).where(I.id == item_id).values(position=pos))
    change(db, list_id)


def containing(db, user_id, kind, series_id=None, book_id=None) -> list[int]:
    """The ids of someone's own lists of `kind` that hold this series (or book)."""
    col, val = (I.series_id, series_id) if series_id is not None else (I.book_id, book_id)
    q = (select(L.id).join(items, I.collection_id == L.id)
         .where(L.user_id == user_id, L.kind == kind, col == val))
    return [i for (i,) in db.execute(q)]


def counts(db, list_ids) -> dict:
    if not list_ids:
        return {}
    q = select(I.collection_id, func.count(I.id)).where(I.collection_id.in_(list(list_ids))).group_by(I.collection_id)
    return dict(db.execute(q).all())
