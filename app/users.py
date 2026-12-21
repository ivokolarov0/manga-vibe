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

from fastapi import Depends, HTTPException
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
    """Delete a user's own data (an account was removed). Not committed. The plugins delete theirs in
    on_user_removed (Plugin API 71, #478), in this same session: every loaded plugin, switched off too."""
    from app import notifications
    from app.db import forget_prefetched_settings
    from app.models import Bookmark, Progress, Setting, SeriesState
    from app.plugins import manager as plugins

    plugins.forget_user(db, user_id)
    notifications.forget(db, user_id)
    db.query(Progress).filter(Progress.user_id == user_id).delete()
    db.query(Bookmark).filter(Bookmark.user_id == user_id).delete()
    db.query(SeriesState).filter(SeriesState.user_id == user_id).delete()
    db.query(Setting).filter(Setting.key.like(f"user:{user_id}:%")).delete(synchronize_session=False)
    forget_prefetched_settings(db)  # a setting read before (prefetch_settings) isn't there any more


def personal_key(key: str) -> str:
    """The settings key for the current user's own copy of a setting (the owner uses the shared one)."""
    return personal_key_for(current_id(), key)


def personal_key_for(user_id: int | str, key: str) -> str:
    """The settings key for this user's own copy of a setting, e.g. in a thread working for them (the owner
    uses the shared one; Plugin API 83, #490)."""
    uid = int(user_id)  # "1" from a path is the owner too
    return key if uid == OWNER.id else f"user:{uid}:{key}"
