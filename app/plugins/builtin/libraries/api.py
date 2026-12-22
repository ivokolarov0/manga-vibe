"""The libraries plugin's API, at /api/plugins/libraries/api/...: list, add, rename, delete, reading
mode, password, unlock and lock (/shelves), and where series and folders show (/series, /move,
/folders). Libraries are shelves in the code, see core.py."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import users
from app.plugins import activity, manager
from app.plugins.sdk import (
    READING_MODES as MODES,
    Library,
    Route,
    Series,
    Shelf,
    get_db,
    get_login_cookie,
    get_or_404,
    set_login_cookie,
    t,
)
from app.users import manage

from . import core as shelves

router = APIRouter(prefix="/shelves", route_class=Route)
# where series and folders show: admins (with accounts)
places = APIRouter(dependencies=[manage], route_class=Route)
access_router = APIRouter(prefix="/access", dependencies=[manage], route_class=Route)  # who sees which: admins


def _set_cookie(request: Request, response: Response, value: str | None) -> None:
    # no max-age: the browser forgets it when it closes; each token also runs out (UNLOCK_HOURS)
    set_login_cookie(request, response, shelves.COOKIE, value)


def counts(db: Session, locked: set[int]) -> dict[int | None, int]:
    """{shelf id: series} of the series shown, none for locked shelves."""
    col = shelves.shelf_column().label("shelf")
    rows = db.query(col, func.count(Series.id)).filter(Series.missing_since.is_(None)).group_by(col).all()
    return {sid: n for sid, n in rows if sid not in locked}


@router.get("")
def list_shelves(request: Request, db: Session = Depends(get_db)) -> list[dict]:
    """Every library the user may see (with accounts, an admin picks them), in the order they were made.
    locked: it has a password and this browser hasn't unlocked it (its series count is then left out).
    Folders are only listed for admins."""
    locked, hidden = shelves.locked_for(db, request), shelves.hidden_ids(db)
    n = counts(db, locked)
    folders: dict[int | None, list[dict]] = {}
    if users.current().can_manage:
        for f in db.query(Library).order_by(Library.id):
            folders.setdefault(f.shelf_id, []).append({"id": f.id, "name": f.name, "root_path": f.root_path})
    return [
        {
            "id": s.id,
            "name": s.name,
            "reader_mode": s.reader_mode,
            "has_password": bool(s.password_hash),
            "locked": s.id in locked,
            "series": None if s.id in locked else n.get(s.id, 0),
            "folders": folders.get(s.id, []),
        }
        for s in db.query(Shelf).order_by(Shelf.id)
        if s.id not in hidden
    ]


Name = Field(min_length=1, max_length=60)


def _check_name(db: Session, name: str, shelf_id: int | None = None) -> str:
    name = name.strip()
    if not name:
        raise HTTPException(400, "Give the library a name")
    same = db.query(Shelf).filter(func.lower(Shelf.name) == name.lower(), Shelf.id != (shelf_id or -1)).first()
    if same:
        raise HTTPException(400, t("There is already a library called {name}", name=same.name))
    return name


class ShelfBody(BaseModel):
    name: str = Name


@router.post("", dependencies=[manage])
def add_shelf(body: ShelfBody, db: Session = Depends(get_db)) -> dict:
    shelf = Shelf(name=_check_name(db, body.name))
    db.add(shelf)
    db.commit()
    shelves.invalidate()  # a limited account doesn't see it: the guard's list of libraries changed
    activity.log("library.added", shelf.name, target=("library", shelf.id))
    return {"id": shelf.id, "name": shelf.name}


class ShelfPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    reader_mode: str | None = None  # paged | vertical, or "default" (Settings → Reader)


@router.patch("/{shelf_id}", dependencies=[manage])
def patch_shelf(shelf_id: int, body: ShelfPatch, request: Request, db: Session = Depends(get_db)) -> dict:
    """Rename the library, or set the reading mode of its series that don't have their own. A locked
    library must be unlocked first. Once changed it's the owner's: removing its folder keeps it."""
    shelf = get_or_404(db, Shelf, shelf_id)
    _unlocked_or_403(db, request, shelf)
    shelf.made_for_folder = None
    was = {"name": shelf.name, "reader_mode": shelf.reader_mode}
    if body.name is not None:
        shelf.name = _check_name(db, body.name, shelf.id)
    if body.reader_mode is not None:
        if body.reader_mode != "default" and body.reader_mode not in MODES:
            raise HTTPException(400, "Unknown reading mode")
        shelf.reader_mode = None if body.reader_mode == "default" else body.reader_mode
    db.commit()
    changes = {k: {"old": v, "new": getattr(shelf, k)} for k, v in was.items() if getattr(shelf, k) != v}
    if changes:
        activity.log("library.changed", shelf.name, target=("library", shelf.id), details=changes)
    return {"ok": True}


def _unlocked_or_403(db: Session, request: Request, shelf: Shelf) -> None:
    if shelf.id in shelves.locked_for(db, request):
        raise HTTPException(403, t("Unlock {name} first", name=shelf.name))


@router.delete("/{shelf_id}", dependencies=[manage])
def delete_shelf(shelf_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    """Delete the library, not its series: its folders go to another library (one without a password
    if there is one), and its series that were moved here by hand follow their folder again. A locked
    library must be unlocked first, or this would show its series elsewhere."""
    shelf = get_or_404(db, Shelf, shelf_id)
    _unlocked_or_403(db, request, shelf)
    other = shelves.fallback_for(db, shelf.id)
    if other is None:
        raise HTTPException(400, "This is the only library. Add another one first.")
    db.query(Library).filter(Library.shelf_id == shelf.id).update({Library.shelf_id: other.id})
    db.query(Series).filter(Series.shelf_id == shelf.id).update({Series.shelf_id: None})
    db.delete(shelf)
    db.commit()
    shelves.invalidate()
    activity.log("library.removed", shelf.name, target=("library", shelf_id), details={"moved_to": other.name})
    return {"ok": True, "moved_to": {"id": other.id, "name": other.name}}


class PasswordBody(BaseModel):
    current: str = Field(default="", max_length=200)
    password: str = Field(default="", max_length=200)  # "": no password any more


def _verify_or_403(shelf: Shelf, password: str) -> None:
    try:
        if not shelves.verify(shelf, password):
            activity.log(
                "library.unlock_failed", shelf.name, target=("library", shelf.id), details={"reason": "wrong_password"}
            )
            raise HTTPException(403, "Wrong password")
    except shelves.TooManyTries as e:
        activity.log(
            "library.unlock_failed", shelf.name, target=("library", shelf.id), details={"reason": "too_many_tries"}
        )
        raise HTTPException(429, str(e)) from None


@router.put("/{shelf_id}/password", dependencies=[manage])
def set_password(
    shelf_id: int, body: PasswordBody, request: Request, response: Response, db: Session = Depends(get_db)
) -> dict:
    """Set, change or remove the password. Changing or removing it needs the current one. Browsers
    unlocked with the old password are locked again; this one stays unlocked."""
    shelf = get_or_404(db, Shelf, shelf_id)
    if shelf.password_hash:
        _verify_or_403(shelf, body.current)
    elif not body.password:
        raise HTTPException(400, "Type a password")
    shelf.password_hash = shelves.hash_password(body.password) if body.password else None
    shelf.lock_version = (shelf.lock_version or 0) + 1
    shelf.made_for_folder = None  # set up by the owner: kept when its folder goes
    if shelf.password_hash:
        shelves.protected_hint = True
    db.commit()
    shelves.invalidate()
    # only once it's saved: checking the cookie caches which libraries have a password, for every browser
    old = get_login_cookie(request, shelves.COOKIE)
    if shelf.password_hash:
        cookie = shelves.cookie_with(db, old, shelf)
        db.commit()  # the signing key, the first time
    else:
        cookie = shelves.cookie_without(db, old, shelf.id)
    _set_cookie(request, response, cookie)
    activity.log(
        "library.password_set" if shelf.password_hash else "library.password_removed",
        shelf.name,
        target=("library", shelf.id),
    )
    return {"ok": True, "has_password": bool(shelf.password_hash)}


class UnlockBody(BaseModel):
    password: str = Field(max_length=200)


@router.post("/{shelf_id}/unlock")
def unlock(
    shelf_id: int, body: UnlockBody, request: Request, response: Response, db: Session = Depends(get_db)
) -> dict:
    shelf = get_or_404(db, Shelf, shelf_id)
    if not shelf.password_hash:
        return {"ok": True}
    _verify_or_403(shelf, body.password)
    cookie = shelves.cookie_with(db, get_login_cookie(request, shelves.COOKIE), shelf)
    db.commit()  # the signing key, the first time
    _set_cookie(request, response, cookie)
    return {"ok": True, "hours": shelves.UNLOCK_HOURS}


@router.post("/{shelf_id}/lock")
def lock(shelf_id: int, request: Request, response: Response, db: Session = Depends(get_db)) -> dict:
    """Lock now: this browser needs the password again."""
    cookie = shelves.cookie_without(db, get_login_cookie(request, shelves.COOKIE), shelf_id)
    _set_cookie(request, response, cookie)
    return {"ok": True}


@router.post("/lock")
def lock_all(request: Request, response: Response) -> dict:
    """Lock every library again in this browser (the page does it when a new tab starts)."""
    _set_cookie(request, response, None)
    return {"ok": True}


# ---------------------------------------------------------------- where series and folders show


def _shelf_choice(db: Session, shelf_id: int) -> int | None:
    """What a series' shelf_id becomes: None for 0 (its folder's), else an existing library's id."""
    if shelf_id == 0:
        return None
    get_or_404(db, Shelf, shelf_id)
    return shelf_id


class PlaceBody(BaseModel):
    shelf_id: int  # the library to show it in; 0: its folder's library again


@places.put("/series/{series_id}")
def move_series(series_id: int, body: PlaceBody, request: Request, db: Session = Depends(get_db)) -> dict:
    """Show one series in another library (series page → Edit). Its files stay where they are and a
    rescan keeps it there. Not for a series in a locked library."""
    s = get_or_404(db, Series, series_id)
    locked = shelves.locked_for(db, request)
    if shelves.shelf_id_of(db, s) in locked:
        raise HTTPException(403, "This library is locked")
    s.shelf_id = _shelf_choice(db, body.shelf_id)
    db.commit()
    shelves.invalidate()  # LockGuard's idea of where it is
    activity.log("series.moved", s.folder_name, target=("series", s.id), details={"to": _shelf_name(db, s.shelf_id)})
    return {"ok": True}


def _shelf_name(db: Session, shelf_id: int | None) -> str | None:
    """The library's name, for the log; None: each series' folder's library."""
    shelf = db.get(Shelf, shelf_id) if shelf_id else None
    return shelf.name if shelf else None


class MoveBody(BaseModel):
    ids: list[int]
    shelf_id: int  # 0: each to its folder's library again


@places.post("/move")
def move_many(body: MoveBody, request: Request, db: Session = Depends(get_db)) -> dict:
    """Show several series in another library (the library's multi-select). Series in a locked
    library are skipped."""
    shelf_id = _shelf_choice(db, body.shelf_id)
    ids = list(dict.fromkeys(body.ids))[:10000]
    visible = shelves.visible(shelves.locked_for(db, request))
    found = db.query(Series).filter(Series.id.in_(ids), visible).all() if ids else []
    for s in found:
        s.shelf_id = shelf_id
    db.commit()
    shelves.invalidate()
    if found:
        activity.log(
            "series.moved",
            found[0].folder_name if len(found) == 1 else "",
            target=("series", found[0].id) if len(found) == 1 else None,
            details={
                "to": _shelf_name(db, shelf_id),
                "count": len(found),
                "series": [s.folder_name for s in found[:20]],
            },
        )
    return {"done": len(found), "skipped": len(ids) - len(found)}


@places.put("/folders/{folder_id}")
def folder_shelf(folder_id: int, body: PlaceBody, request: Request, db: Session = Depends(get_db)) -> dict:
    """The library a folder's series show in (Settings → Library folders). Series moved by hand stay
    where they are. Not while the folder's library is locked: that would show its series."""
    folder = get_or_404(db, Library, folder_id)
    if body.shelf_id != folder.shelf_id:
        get_or_404(db, Shelf, body.shelf_id)
        if folder.shelf_id in shelves.locked_for(db, request):
            raise HTTPException(403, "Unlock the folder's library first")
        folder.shelf_id = body.shelf_id
        db.commit()
        shelves.invalidate()
        activity.log(
            "folder.changed",
            folder.root_path,
            target=("folder", folder.id),
            details={"library": _shelf_name(db, folder.shelf_id)},
        )
    return {"ok": True}


# ---------------------------------------------------------------- who sees which (with accounts)


@access_router.get("")
def get_access(db: Session = Depends(get_db)) -> dict:
    """{user id: [library ids]} for the accounts that don't see every library."""
    return shelves.access_rules(db)


class AccessBody(BaseModel):
    shelves: list[int] | None = None  # None: every library


@access_router.put("/{user_id}")
def put_access(user_id: int, body: AccessBody, db: Session = Depends(get_db)) -> dict:
    """The libraries an account sees (Settings → Accounts). Admins always see all."""
    if body.shelves is not None:
        known = {sid for (sid,) in db.query(Shelf.id)}
        if not set(body.shelves) <= known:
            raise HTTPException(404, "Library not found")
    before = shelves.access_rules(db).get(str(user_id))
    shelves.set_access(db, user_id, body.shelves)
    db.commit()
    shelves.invalidate()
    after = None if body.shelves is None else sorted(set(body.shelves))
    if before != after:
        user = manager.find_user(db, user_id)  # the accounts plugin knows the name
        activity.log(
            "account.access_changed",
            user.name if user else "",
            target=("account", user_id),
            details={"libraries": None if after is None else [_shelf_name(db, i) for i in after]},
        )
    return {"ok": True}


router_all = APIRouter(route_class=Route)
router_all.include_router(router)
router_all.include_router(places)
router_all.include_router(access_router)
