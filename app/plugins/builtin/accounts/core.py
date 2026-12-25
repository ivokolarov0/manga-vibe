"""Accounts: storage, login sessions and the guard in front of every request.

Kept in the `accounts` setting: {"next_id": 3, "secret": "<hex>", "list": [{"id": 1, "name": "Ivo",
"password_hash": "scrypt$...", "admin": true, "version": 0}]}. Account 1 is the first admin: it gets the
owner's reading (app/users.py), can't be deleted and stays an admin.

A login gives the browser a signed token in the `mv_session` cookie (SESSION_DAYS), made of the account
id, its version, an end time and a random part, so each login has its own. Changing an account's password
raises its version, which logs out its other browsers. Logging out puts that login's token in "ended"
({signature: end time}) until it would have run out, so a copy of it doesn't work either.
"""

import hashlib
import hmac
import re
import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from app import users
from app.plugins.sdk import (
    SessionLocal,
    Throttle,
    get_login_cookie,
    get_setting,
    hash_password,
    set_login_cookie,
    set_setting,
)

KEY = "accounts"
COOKIE = "mv_session"
SESSION_DAYS = 30
MIN_PASSWORD = 8  # characters in a new password (accounts.js and the pages say it too); older ones keep working
NOBODY = users.User(0, "", can_manage=False)  # not logged in: only the login page and its API
throttle = Throttle()  # wrong passwords per account name

CACHE_SECONDS = 10  # the guard runs for every page and image: the accounts are kept this long
_cache: dict[str, Any] = {"data": None, "at": 0.0, "changes": 0}  # changes: how many times it was cleared
_lock = threading.Lock()
_change_lock = threading.Lock()  # one change to the accounts at a time (changing())
_CHANGING = "accounts.changing"  # in db.info: this session has a change that isn't committed yet
_dummy: list[str] = []
type Account = dict[str, Any]  # {id, name, admin, password, version}: one of the setting's "list"


def dummy_hash() -> str:
    """A hash to check unknown names against, so they take as long as a wrong password."""
    if not _dummy:
        _dummy.append(hash_password(secrets.token_hex(8)))
    return _dummy[0]


def invalidate() -> None:
    with _lock:
        _cache.update(data=None, at=0.0, changes=_cache["changes"] + 1)


def _read(db: Session) -> dict:
    """The accounts setting from the database, a copy of its own."""
    data = get_setting(db, KEY, None) or {}
    return {
        "next_id": data.get("next_id", 1),
        "secret": data.get("secret") or secrets.token_hex(32),
        "list": [dict(a) for a in data.get("list") or []],
        "ended": dict(data.get("ended") or {}),
    }


def load(db: Session) -> dict:
    """The accounts setting (cached; don't change what it returns, use changing())."""
    if db.info.get(_CHANGING):
        return _read(db)  # what this session is about to commit, which nobody else may see yet
    with _lock:
        if _cache["data"] is not None and time.monotonic() - _cache["at"] < CACHE_SECONDS:
            return _cache["data"]
        changes = _cache["changes"]
    data = _read(db)
    with _lock:
        if _cache["changes"] == changes:  # else someone changed them meanwhile: this may be from before
            _cache.update(data=data, at=time.monotonic())
    return data


@contextmanager
def changing(db: Session) -> Iterator[dict]:
    """The accounts setting to change; saved and committed (with whatever else the session did) at the end,
    unless something is raised. One change at a time, and from the database, never the cache: a change starting
    from an old copy would undo the one before it, e.g. bring back a deleted account. The cache is cleared
    only after the commit: before it, another request would fill it with the old accounts again."""
    with _change_lock:
        db.rollback()  # forget what this session read before the lock
        data = _read(db)
        try:
            yield data
            save(db, data)
            db.commit()
        finally:
            db.info.pop(_CHANGING, None)
            invalidate()


def save(db: Session, data: dict) -> None:
    """Put the changed data in the session. changing() does it at the end; before that only for work inside it
    that looks at the accounts."""
    set_setting(db, KEY, data)
    db.info[_CHANGING] = True


def find(data: dict, account_id: int) -> Account | None:
    return next((a for a in data["list"] if a["id"] == account_id), None)


def by_name(data: dict, name: str) -> Account | None:
    return next((a for a in data["list"] if a["name"].lower() == name.strip().lower()), None)


def user_of(account: Account) -> users.User:
    return users.User(account["id"], account["name"], can_manage=bool(account["admin"]))


def public(account: Account) -> dict:
    return {"id": account["id"], "name": account["name"], "admin": bool(account["admin"])}


# ---------------------------------------------------------------- the session cookie


def _sign(secret: str, body: str) -> str:
    return hmac.new(bytes.fromhex(secret), body.encode(), hashlib.sha256).hexdigest()[:32]


def make_token(data: dict, account: Account) -> str:
    end = int(time.time()) + SESSION_DAYS * 86400
    body = f"{account['id']}.{account.get('version', 0)}.{end}.{secrets.token_hex(8)}"
    return f"{body}.{_sign(data['secret'], body)}"


def account_of_token(data: dict, token: str | None) -> Account | None:
    """The account a (valid, current) token belongs to, else None."""
    body, _, sig = (token or "").rpartition(".")
    # the signature first: past it, the token is one we made (older ones have no random part)
    if not hmac.compare_digest(sig.encode(), _sign(data["secret"], body).encode()) or sig in data["ended"]:
        return None
    aid, ver, end = (int(x) for x in body.split(".")[:3])
    account = find(data, aid)
    if account is None or end < time.time() or account.get("version", 0) != ver:
        return None
    return account


def end_session(db: Session, token: str | None) -> None:
    """Log this one login out for good. Committed."""
    if not token or account_of_token(load(db), token) is None:
        return  # already over: nothing to remember
    body, _, sig = token.rpartition(".")
    with changing(db) as data:
        now = time.time()
        data["ended"] = {s: end for s, end in data["ended"].items() if end >= now}
        data["ended"][sig] = int(body.split(".")[2])


def set_cookie(request: Request, response: Response, data: dict, account: Account) -> None:
    set_login_cookie(request, response, COOKIE, make_token(data, account), max_age=SESSION_DAYS * 86400)


def session_user(cookie: str) -> users.User | None:
    """The logged-in user for this cookie, or None."""
    with SessionLocal() as db:
        account = account_of_token(load(db), cookie)
        return user_of(account) if account else None


# ---------------------------------------------------------------- the guard

# what works without logging in: the page itself, its files (the server's own logo and icon too), the UI kit
# page (no data on it), and logging in
PUBLIC = re.compile(
    r"^/(|kit|manifest\.json|custom\.css|static/.*|branding/[^/]+|plugins/[^/]+\.(js|css)|api/health"
    r"|api/plugins/accounts/api/(me|setup|login|logout))$"
)


class AccountsGuard:
    """Every request but the login page needs a logged-in account; it then runs as that user
    (app/users.py), so it sees and changes that person's reading. A plain ASGI middleware."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        # a request whose user is already known: one that came with a key (the MCP server checked it,
        # the Remote control plugin from manga-vibe-mcp), or the server's own call on someone's behalf.
        # A browser can't send it, but any installed plugin's middleware that runs before this one
        # (middleware_order < 0) can set it, and so log a request in as anyone: that is a power only
        # plugins you trust get (docs/PLUGINS.md, "Who is asking").
        user = scope.get(users.SCOPE_KEY)
        if user is None:
            cookie = get_login_cookie(Request(scope), COOKIE)
            user = await run_in_threadpool(session_user, cookie) if cookie else None
        if user is None and not PUBLIC.match(scope["path"]):
            detail = {"message": "Log in first", "login": True}
            return await JSONResponse({"detail": detail}, status_code=401)(scope, receive, send)
        with users.acting_as(user or NOBODY):
            return await self.app(scope, receive, send)
