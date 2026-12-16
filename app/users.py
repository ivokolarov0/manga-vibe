"""Who is asking: the current user of a request.

Without an accounts plugin there is one user, the owner (id 1), who may do everything: the app works as
it always did. An accounts plugin (app/plugins/builtin/accounts/) logs people in and sets the user for
each request from its middleware (`acting_as`); the user's id picks their own reading progress, reading
status, favorites, Continue reading, saved searches and reader settings (app/models.py SeriesState,
Progress.user_id). Background work (scans, metadata, plugin events) runs as the owner.

`manage` guards what only an admin may do (settings, folders, scans, plugins, metadata, deleting,
updates): FastAPI routes add `dependencies=[manage]`.
"""
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import Depends, HTTPException

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@dataclass(frozen=True)
class User:
    id: int
    name: str = ""
    can_manage: bool = True  # an admin: settings, folders, plugins, metadata, deleting


OWNER = User(1)  # the only user without accounts; the first account (the admin) gets this id and its data
_current: ContextVar[User] = ContextVar("mangavibe_user", default=OWNER)
# a request's ASGI scope can carry its user under this key, put there by server code that already knows
# who it is (the MCP server, from a key); an accounts plugin then takes it instead of asking for a login
SCOPE_KEY = "mangavibe.user"


def current() -> User:
    return _current.get()


def current_id() -> int:
    return _current.get().id


@contextmanager
def acting_as(user: User) -> Iterator[User]:
    """Run the code inside as this user (a request in the accounts middleware, a test)."""
    token = _current.set(user)
    try:
        yield user
    finally:
        _current.reset(token)


def _require_manage() -> None:
    if not current().can_manage:
        raise HTTPException(403, "Only an admin can do this")


manage = Depends(_require_manage)  # dependencies=[manage] on a route: admins only


def forget(db: Session, user_id: int) -> None:
    """Delete a user's own data (an account was removed). Not committed."""
    from app.models import Bookmark, Progress, Setting, SeriesState
    db.query(Progress).filter(Progress.user_id == user_id).delete()
    db.query(Bookmark).filter(Bookmark.user_id == user_id).delete()
    # built-in plugins' own tables, when they have them: Reading stats' sessions (#394), Collections' lists
    # (#392; a shared one goes too: it was theirs)
    from sqlalchemy import text

    def has(table: str) -> bool:
        return db.execute(text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :t"),
                          {"t": table}).first() is not None
    if has("reading_session"):
        db.execute(text("DELETE FROM reading_session WHERE user_id = :u"), {"u": user_id})
    if has("want_to_read"):  # #396
        db.execute(text("DELETE FROM want_to_read WHERE user_id = :u"), {"u": user_id})
    if has("collection"):
        db.execute(text("DELETE FROM collection_item WHERE collection_id IN "
                        "(SELECT id FROM collection WHERE user_id = :u)"), {"u": user_id})
        db.execute(text("DELETE FROM collection WHERE user_id = :u"), {"u": user_id})
    db.query(SeriesState).filter(SeriesState.user_id == user_id).delete()
    db.query(Setting).filter(Setting.key.like(f"user:{user_id}:%")).delete(synchronize_session=False)


def personal_key(key: str) -> str:
    """The settings key for the current user's own copy of a setting (the owner uses the shared one)."""
    uid = current_id()
    return key if uid == OWNER.id else f"user:{uid}:{key}"
