"""Libraries (Manga, Comics...), the built-in libraries plugin: which series show together, their reader
default and their password. The plugin's hooks are in __init__.py, its API in api.py.

In the code a library is a *shelf* (models.Shelf), because `Library` has always been a scanned folder.
The shelf table and the shelf_id columns stay in app/models.py: with the plugin off they're unused.
A series shows on its own shelf (`Series.shelf_id`, set by the owner, never by a scan), else on its
folder's (`Library.shelf_id`). Every folder has one.

Password (optional): only a scrypt hash is stored. The right password gets the browser a signed
token for that shelf in the `mv_unlocked` cookie, good for as long as its owner picked (`unlock_minutes`,
12 hours at first). The page also locks everything again when a new tab starts (libraries.js), but for the
ones that stay unlocked until "Lock now", which takes the token out. Changing the password, or how long it
opens the library for, raises the shelf's lock_version, which makes the old tokens useless.

While a shelf is locked for a request, its series are left out of every list and count, and the
LockGuard middleware refuses everything under /api/series/<id> and /api/books/<id> that belongs to
it (details, pages, thumbnails, posters, downloads, changes). The app has no accounts, so this only
keeps a library private from others using the same app: whoever can read the files or the database
sees everything.

Unlocked, its series can still stay out of some places (`hidden_from`, #636): Continue reading, Home and All,
reading stats, the installed plugins. All of them once a password is first set; kept_out() says which count.

Forgot the password: CLEAR_LIBRARY_PASSWORD=<name> (or "all") on the next start, or
`python -m app.plugins.builtin.libraries.core clear-password <name>`.
"""

import hashlib
import hmac
import logging
import secrets
import sys
import threading
import time
from typing import Any

from sqlalchemy import ColumnElement, func, or_, select, true
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.plugins import manager
from app.plugins.sdk import (
    MAX_TRIES,
    Book,
    ItemGuard,
    Library,
    Link,
    Series,
    SessionLocal,
    Shelf,
    Throttle,
    TooManyTries,
    check_password,
    get_login_cookie,
    get_setting,
    hash_password,
    set_setting,
)

log = logging.getLogger("mangavibe")

COOKIE = "mv_unlocked"  # gone when the browser closes
COOKIE_KEPT = "mv_unlocked_kept"  # only the tokens that last until "Lock now": it outlives the browser's session
UNTIL_LOCKED = 0  # Shelf.unlock_minutes: until "Lock now"; a token's expiry is 0 then too
UNLOCK_MINUTES = 12 * 60  # when the owner picked nothing
UNLOCK_CHOICES = (15, 60, UNLOCK_MINUTES, UNTIL_LOCKED)
HIDE_FROM = ("continue", "home", "stats", "plugins")  # Shelf.hidden_from: what a library can stay out of


# ---------------------------------------------------------------- passwords (app/passwords.py)

_throttle = Throttle()
_fails = _throttle.fails  # shelf id -> (wrong tries in a row, no tries before this time)
# used as shelves.<name> by api.py and the tests
REEXPORTED = (MAX_TRIES, TooManyTries, check_password, hash_password)


def verify(shelf: Shelf, password: str) -> bool:
    """Whether the password is the shelf's. After MAX_TRIES wrong ones in a row, each further try
    must wait (TooManyTries), so it can't be guessed quickly. The right one resets the count."""
    return _throttle.verify(shelf.id, password, shelf.password_hash)


# ---------------------------------------------------------------- unlock tokens (the cookie)

_key: bytes | None = None


def _secret(db: Session, create: bool = False) -> bytes | None:
    """The key that signs the tokens, kept in the database (made the first time it's needed)."""
    global _key
    if _key is None:
        value = get_setting(db, "unlock_secret")
        if not value and create:
            value = secrets.token_hex(32)
            set_setting(db, "unlock_secret", value)
        _key = bytes.fromhex(value) if value else None
    return _key


def _sign(key: bytes, body: str) -> str:
    return hmac.new(key, body.encode(), hashlib.sha256).hexdigest()[:32]


def unlock_minutes(shelf: Shelf) -> int:
    """How long the password opens the shelf for; UNTIL_LOCKED: until "Lock now"."""
    return UNLOCK_MINUTES if shelf.unlock_minutes is None else shelf.unlock_minutes


def make_token(db: Session, shelf: Shelf) -> str:
    """A token that unlocks this shelf for its unlock_minutes() (the caller commits: the key may be new)."""
    minutes = unlock_minutes(shelf)
    expiry = 0 if minutes == UNTIL_LOCKED else int(time.time()) + minutes * 60
    body = f"{shelf.id}.{shelf.lock_version or 0}.{expiry}"
    key = _secret(db, create=True)
    assert key is not None  # made just now if there wasn't one
    return f"{body}.{_sign(key, body)}"


def cookie_of(request: Request) -> str:
    """The browser's tokens, of both cookies, as one text: what the functions here call the cookie."""
    return "-".join(c for name in (COOKIE, COOKIE_KEPT) if (c := get_login_cookie(request, name)))


def _tokens(cookie: str | None) -> list[str]:
    return [t for t in (cookie or "").split("-") if t]


def _valid_tokens(db: Session, cookie: str | None) -> dict[int, str]:
    """{shelf id: token} of the cookie's tokens that unlock a shelf now. Each is written again from its
    checked numbers and our own signature, so nothing a browser made up goes back into a cookie."""
    key, now = _secret(db), time.time()
    if key is None:
        return {}
    versions = _protected(db)
    out: dict[int, str] = {}
    for token in _tokens(cookie):
        try:
            sid_text, ver_text, exp_text, sig = token.split(".")
            sid, ver, exp = int(sid_text), int(ver_text), int(exp_text)
        except ValueError:
            continue
        body = f"{sid}.{ver}.{exp}"
        ours = _sign(key, body)
        lasts = exp == 0 or exp > now
        if lasts and versions.get(sid) == ver and hmac.compare_digest(sig.encode(), ours.encode()):
            out[sid] = f"{body}.{ours}"
    return out


def _expiry(token: str) -> int:
    return int(token.split(".")[2])  # of a checked one (_valid_tokens); 0: none


def seconds_left(db: Session, cookie: str | None) -> dict[int, int | None]:
    """{shelf id: seconds until it locks by itself, None: it doesn't} of the shelves this cookie unlocks."""
    now = time.time()
    return {
        sid: max(0, int(exp - now)) if (exp := _expiry(token)) else None
        for sid, token in _valid_tokens(db, cookie).items()
    }


def split_cookie(cookie: str | None) -> dict[str, str]:
    """{cookie name: its tokens} of a cookie made here: the ones with an expiry, and the ones until "Lock now"."""
    out: dict[str, list[str]] = {COOKIE: [], COOKIE_KEPT: []}
    for token in _tokens(cookie):
        out[COOKIE if _expiry(token) else COOKIE_KEPT].append(token)
    return {name: "-".join(tokens) for name, tokens in out.items()}


def cookie_that_stays(db: Session, cookie: str | None) -> str:
    """The cookie in a new tab: only the shelves that stay unlocked until "Lock now"."""
    return "-".join(t for t in _valid_tokens(db, cookie).values() if _expiry(t) == 0)


def cookie_with(db: Session, cookie: str | None, shelf: Shelf) -> str:
    """The cookie with a new token for this shelf (the caller commits, see make_token)."""
    token = make_token(db, shelf)  # first: it makes the key when there's none
    return "-".join([t for sid, t in _valid_tokens(db, cookie).items() if sid != shelf.id] + [token])


def cookie_without(db: Session, cookie: str | None, shelf_id: int) -> str:
    return "-".join(t for sid, t in _valid_tokens(db, cookie).items() if sid != shelf_id)


# None: not known yet; False: no shelf has a password, so LockGuard has nothing to check
protected_hint: bool | None = None

# LockGuard runs for every page and thumbnail, so what it reads is kept for CACHE_SECONDS: the
# protected shelves ({id: lock_version}) and which shelf a series, book or link is on. Anything that
# changes those calls invalidate(); the time limit covers changes made by another process.
CACHE_SECONDS = 10
_cache: dict[str, Any] = {
    "versions": None,
    "at": 0.0,
    "shelf_of": {},
    "access": None,
    "access_at": 0.0,
    "changes": 0,  # how many times it was cleared
}
_cache_lock = threading.Lock()


def invalidate() -> None:
    with _cache_lock:
        _cache.update(versions=None, at=0.0, shelf_of={}, access=None, ids=None, changes=_cache["changes"] + 1)


# ---------------------------------------------------------------- who sees which (with accounts)
# An admin picks the libraries an account sees (app/users.py, the accounts plugin): the others are hidden
# from it everywhere, like a locked library that no password opens. Admins see every library.
# Kept in the libraries_access setting: {"<user id>": [shelf ids]}; an account not in it sees all.

ACCESS_KEY = "libraries_access"
# False: no account has a limit, so LockGuard has nothing to check for that (None: not known yet)
access_hint: bool | None = None


def access_rules(db: Session) -> dict:
    """{user id (str): [shelf ids]} (cached)."""
    global access_hint
    with _cache_lock:
        if _cache.get("access") is not None and time.monotonic() - _cache.get("access_at", 0) < CACHE_SECONDS:
            return _cache["access"]
        changes = _cache["changes"]
    rules = get_setting(db, ACCESS_KEY, {}) or {}
    with _cache_lock:
        if _cache["changes"] == changes:  # else they changed meanwhile: these may be from before
            access_hint = bool(rules)
            _cache.update(access=rules, access_at=time.monotonic())
    return rules


def hidden_ids(db: Session) -> set[int]:
    """The libraries the current user may not see at all (with accounts); none for admins."""
    from app import users

    rules = access_rules(db)  # also tells LockGuard whether there is anything to check (access_hint)
    user = users.current()
    if user.can_manage:
        return set()
    allowed = rules.get(str(user.id))
    if allowed is None:
        return set()
    return _all_shelf_ids(db) - set(allowed)


def _all_shelf_ids(db: Session) -> set[int]:
    """Every library's id (cached: LockGuard asks for every page and image of a limited account)."""
    with _cache_lock:
        if _cache.get("ids") is not None and time.monotonic() - _cache.get("ids_at", 0) < CACHE_SECONDS:
            return _cache["ids"]
    ids = {sid for (sid,) in db.query(Shelf.id)}
    with _cache_lock:
        _cache.update(ids=ids, ids_at=time.monotonic())
    return ids


def set_access(db: Session, user_id: int, shelf_ids: list[int] | None) -> None:
    """Which libraries an account sees: a list of ids, or None for all. Not committed: invalidate() again after
    the commit, or a request in between keeps the old rules in the cache."""
    global access_hint
    rules = dict(get_setting(db, ACCESS_KEY, {}) or {})
    if shelf_ids is None:
        rules.pop(str(user_id), None)
    else:
        rules[str(user_id)] = sorted(set(shelf_ids))
        access_hint = True  # LockGuard checks from now on, not only once the cache is read again
    set_setting(db, ACCESS_KEY, rules)
    invalidate()


def _protected(db: Session) -> dict[int, int]:
    """{shelf id: lock_version} of the shelves with a password (cached)."""
    with _cache_lock:
        if _cache["versions"] is not None and time.monotonic() - _cache["at"] < CACHE_SECONDS:
            return _cache["versions"]
    versions = dict(db.query(Shelf.id, Shelf.lock_version).filter(Shelf.password_hash.is_not(None)))
    with _cache_lock:
        _cache.update(versions=versions, at=time.monotonic(), shelf_of={})
    return versions


def locked_ids(db: Session, cookie: str | None) -> set[int]:
    """The shelves with a password that this cookie doesn't unlock."""
    global protected_hint
    versions = _protected(db)
    protected_hint = bool(versions)
    if not versions:
        return set()
    return set(versions) - set(_valid_tokens(db, cookie))


def locked_for(db: Session, request: Request) -> set[int]:
    """What this request can't see: libraries with a password it hasn't unlocked, and (with accounts)
    the ones its user may not see."""
    return locked_ids(db, cookie_of(request)) | hidden_ids(db)


# ---------------------------------------------------------------- which shelf a series is on


def shelf_column() -> ColumnElement[int | None]:
    """The shelf a series shows on, as SQL (for queries on Series): its own, else its folder's."""
    folder = select(Library.shelf_id).where(Library.id == Series.library_id).scalar_subquery()
    return func.coalesce(Series.shelf_id, folder)


def visible(locked: set[int]) -> ColumnElement[bool]:
    """SQL condition: the series isn't on one of these (locked) shelves."""
    if not locked:
        return true()
    col = shelf_column()
    return or_(col.is_(None), col.not_in(locked))


def hides(shelf: Shelf) -> list[str]:
    """What the shelf's series stay out of (HIDE_FROM) even while it's unlocked; nothing without a password."""
    return list(shelf.hidden_from or []) if shelf.password_hash else []


def kept_out(db: Session, what: str) -> set[int]:
    """The shelves whose series stay out of this one of HIDE_FROM. The owner's options count, not whether a
    browser unlocked them, so work in the background gets the same answer."""
    return {s.id for s in db.query(Shelf).filter(Shelf.password_hash.is_not(None)) if what in hides(s)}


def shelf_id_of(db: Session, series: Series) -> int | None:
    if series.shelf_id is not None:
        return series.shelf_id
    folder = db.get(Library, series.library_id)  # no query when it's loaded (service.keep_loaded)
    return folder.shelf_id if folder is not None else None


def forget_failed_searches(db: Session) -> None:
    """In a library without metadata sources (none picked, or only ones that are switched off) a search that
    found nothing isn't something to fix: its series leave Needs attention, and are searched once the library
    has a source again. Call it when a library's sources, or where series show, changed. Not committed:
    enqueue_unmatched() after the commit searches the ones that have a source now."""
    db.flush()
    enabled = {p.id for p in manager.providers()}
    none = [s.id for s in db.query(Shelf) if s.metadata_sources is not None and not enabled & set(s.metadata_sources)]
    if none:
        db.query(Series).filter(Series.match_status == "failed", shelf_column().in_(none)).update(
            {Series.match_status: "unmatched", Series.match_candidates: None, Series.match_confidence: None},
            synchronize_session=False,
        )


def shelf_for_folder(db: Session, folder: Library) -> Shelf:
    """The shelf a newly found folder goes on: one the owner made with its name that has no folder
    yet (e.g. "Comics" made before adding /comics), else a new one named like the folder ("manga (2)"
    if that name is taken), with the folder's old reading mode (for the upgrade that added shelves).
    The folder's own reading mode is cleared: the shelf has it now. Not committed."""
    db.flush()  # the folder's id
    with_folders = select(Library.shelf_id).where(Library.shelf_id.is_not(None), Library.id != folder.id)
    shelf = (
        db.query(Shelf)
        .filter(func.lower(Shelf.name) == folder.name.lower(), Shelf.id.not_in(with_folders))
        .order_by(Shelf.id)
        .first()
    )
    if shelf is None:
        taken = {n.lower() for (n,) in db.query(Shelf.name)}
        name, n = folder.name, 2
        while name.lower() in taken:
            name, n = f"{folder.name} ({n})", n + 1
        shelf = Shelf(name=name, reader_mode=folder.reader_mode, made_for_folder=folder.id)
        db.add(shelf)
        db.flush()
        log.info("Added library %s for the folder %s", shelf.name, folder.root_path)
    folder.reader_mode = None
    invalidate()
    return shelf


def ensure_folder_shelves(db: Session) -> None:
    """Every folder gets a shelf: after the upgrade one per folder, so nothing looks different."""
    for folder in db.query(Library).filter(Library.shelf_id.is_(None)).order_by(Library.id).all():
        folder.shelf_id = shelf_for_folder(db, folder).id
    db.commit()


def fallback_for(db: Session, shelf_id: int) -> Shelf | None:
    """Where a deleted shelf's folders go: the first other shelf without a password, else the first."""
    others = db.query(Shelf).filter(Shelf.id != shelf_id).order_by(Shelf.id).all()
    return next((s for s in others if not s.password_hash), others[0] if others else None)


# ---------------------------------------------------------------- the server checks every request


def series_shelf(db: Session, series_id: int) -> int | None:
    """The shelf a series is on (SQL, no cache)."""
    return db.query(shelf_column()).filter(Series.id == series_id).scalar()


def _shelf_of(db: Session, kind: str, item_id: int) -> int | None:
    """The shelf a series, book or link is on, or None (cached, see CACHE_SECONDS)."""
    key = (kind, item_id)
    with _cache_lock:
        if key in _cache["shelf_of"]:
            return _cache["shelf_of"][key]
    if kind == "series":
        sid = item_id
    else:
        model = Book if kind == "books" else Link
        sid = db.query(model.series_id).filter(model.id == item_id).scalar()
    shelf = series_shelf(db, sid) if sid is not None else None
    with _cache_lock:
        if len(_cache["shelf_of"]) > 50000:
            _cache["shelf_of"].clear()
        _cache["shelf_of"][key] = shelf
    return shelf


def _locked_shelf(kind: str, item_id: int, cookie: str | None) -> tuple[int | None, str, bool] | None:
    """(id, name, hidden) of the locked shelf this series, book or link is on, else None; hidden: the
    user may not see it at all (no password opens it). The session only connects when something isn't
    cached."""
    with SessionLocal() as db:
        locked, hidden = locked_ids(db, cookie), hidden_ids(db)
        if not locked and not hidden:
            return None
        shelf = _shelf_of(db, kind, item_id)
        if shelf in hidden:
            return shelf, "", True
        if shelf not in locked:
            return None
        row = db.get(Shelf, shelf)
        return shelf, row.name if row else "", False


class LockGuard(ItemGuard):
    """Refuses everything about a series on a locked shelf, or on one the account may not see. Costs
    nothing while no shelf has a password and every account sees them all."""

    def active(self) -> bool:
        return protected_hint is not False or access_hint is not False

    def refusal(self, kind: str, item_id: int, request: Request) -> dict | None:
        found = _locked_shelf(kind, item_id, cookie_of(request))
        if found is None:
            return None
        shelf, name, hidden = found
        if hidden:  # not for this account: no password helps
            return {"message": "This series isn't in your libraries"}
        # the page asks for this shelf's password (detail.shelf)
        return {"message": f"The library {name} is locked", "shelf": shelf}


# ---------------------------------------------------------------- forgot the password


def clear_passwords(db: Session, which: str) -> list[str]:
    """Remove the password of the shelf with this name (or id), or of every shelf with "all".
    Returns the names of the shelves that had one."""
    which = which.strip()
    q = db.query(Shelf).filter(Shelf.password_hash.is_not(None))
    if which.lower() != "all":
        q = q.filter(or_(func.lower(Shelf.name) == which.lower(), Shelf.id == (int(which) if which.isdigit() else -1)))
    names: list[str] = []
    for shelf in q:
        shelf.password_hash = None
        shelf.lock_version = (shelf.lock_version or 0) + 1
        names.append(shelf.name)
    db.commit()
    _fails.clear()
    invalidate()
    return names


def clear_from_env(db: Session, which: str | None) -> None:
    """CLEAR_LIBRARY_PASSWORD at start."""
    if not which:
        return
    names = clear_passwords(db, which)
    if names:
        log.warning("CLEAR_LIBRARY_PASSWORD: removed the password of %s. Remove the variable again.", ", ".join(names))
    else:
        # not the value: someone may have put the password itself there
        log.warning("CLEAR_LIBRARY_PASSWORD: no library with the name it gives has a password")


def main(argv: list[str]) -> int:
    """python -m app.plugins.builtin.libraries.core clear-password <name | id | all>"""
    if len(argv) != 2 or argv[0] != "clear-password":
        print("Usage: python -m app.plugins.builtin.libraries.core clear-password <library name | all>")
        return 2
    from app import db as database

    database.init_db()
    with database.SessionLocal() as db:
        names = clear_passwords(db, argv[1])
    print(f"Removed the password of {', '.join(names)}" if names else f"No library {argv[1]!r} with a password")
    return 0 if names else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
