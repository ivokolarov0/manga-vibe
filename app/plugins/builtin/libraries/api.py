"""The libraries plugin's API, at /api/plugins/libraries/api/...: list, add, rename, delete, reading
mode, password, look, unlock and lock (/shelves), and where series and folders show (/series, /move,
/folders). Libraries are shelves in the code, see core.py."""

from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import users
from app.plugins import activity, manager, per_library_of
from app.plugins.sdk import (
    BOOK_VIEWS,
    MAX_POSTER_BYTES,
    READING_MODES as MODES,
    Library,
    PosterError,
    Route,
    Series,
    Shelf,
    enqueue_unmatched,
    get_db,
    get_or_404,
    get_setting,
    library_pictures,
    set_login_cookie,
    sources_in_order,
    t,
)
from app.users import manage

from . import core as shelves, look

KEEP = 400 * 24 * 3600  # seconds: the longest browsers keep a cookie

router = APIRouter(prefix="/shelves", route_class=Route)
# where series and folders show: admins (with accounts)
places = APIRouter(dependencies=[manage], route_class=Route)
access_router = APIRouter(prefix="/access", dependencies=[manage], route_class=Route)  # who sees which: admins


def _set_cookie(request: Request, response: Response, value: str | None) -> None:
    # no max-age: the browser forgets it when it closes; each token also runs out. Only the libraries that stay
    # unlocked until "Lock now" are in a cookie of their own that browsers keep
    for name, tokens in shelves.split_cookie(value).items():
        set_login_cookie(request, response, name, tokens, max_age=KEEP if name == shelves.COOKIE_KEPT else None)


def counts(db: Session, locked: set[int]) -> dict[int | None, int]:
    """{shelf id: series} of the series shown, none for locked shelves."""
    col = shelves.shelf_column().label("shelf")
    rows = db.query(col, func.count(Series.id)).filter(Series.missing_since.is_(None)).group_by(col).all()
    return {sid: n for sid, n in rows if sid not in locked}


@router.get("")
def list_shelves(request: Request, db: Session = Depends(get_db)) -> list[dict]:
    """Every library the user may see (with accounts, an admin picks them), in the order they were made.
    locked: it has a password and this browser hasn't unlocked it (its series count is then left out).
    open_for: the seconds until an unlocked one locks by itself, None when it doesn't.
    Folders, and which picture is picked (look), are only listed for admins, the latter not for a locked library."""
    locked, hidden = shelves.locked_for(db, request), shelves.hidden_ids(db)
    left = shelves.seconds_left(db, shelves.cookie_of(request))
    n = counts(db, locked)
    folders: dict[int | None, list[dict]] = {}
    admin = users.current().can_manage
    if admin:
        for f in db.query(Library).order_by(Library.id):
            folders.setdefault(f.shelf_id, []).append({"id": f.id, "name": f.name, "root_path": f.root_path})
    return [
        {
            "id": s.id,
            "name": s.name,
            "reader_mode": s.reader_mode,
            "book_view": s.book_view,  # None: as each person's Settings → Display says
            "metadata_sources": s.metadata_sources,  # None: all of them
            "metadata_order": s.metadata_order,  # None: the one in Settings → Metadata
            "plugins_off": s.plugins_off or [] if admin else [],
            "has_password": bool(s.password_hash),
            "locked": s.id in locked,
            "open_for": left.get(s.id),
            "unlock_minutes": shelves.unlock_minutes(s),  # 0: until Lock now
            # shelves.HIDE_FROM; for admins while it's locked too: Settings says which plugins it's kept away from
            "hidden_from": shelves.hides(s) if admin or s.id not in locked else [],
            "series": None if s.id in locked else n.get(s.id, 0),
            "folders": folders.get(s.id, []),
            "color": s.color,
            "icon": s.icon,
            "look": look.settings_of(db, s) if admin and s.id not in locked else None,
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
    book_view: str | None = None  # one of BOOK_VIEWS, or "default" (Settings → Display, each person's own)
    picture: Literal["random", "series", "own"] | None = None
    picture_series: int | None = None  # with picture "series": the one whose cover it is
    color: str | None = None  # "#rrggbb", or "auto": by its place in the list
    icon: str | None = None  # one of look.ICONS, or "none": a dot in its colour
    # the sources its series are searched in (provider plugin ids; []: none), or "all", also ones added later
    metadata_sources: list[str] | Literal["all"] | None = None
    # the order they're tried in, the main one first, or "general": the one in Settings → Metadata. Sources that
    # aren't in the list (e.g. not used here) keep their places
    metadata_order: list[str] | Literal["general"] | None = None
    plugins_off: list[str] | None = None  # the plugins (ids) that leave its series alone; []: every one is on
    # only for a library with a password (#636): where its series stay out of even while it's unlocked, and how many
    # minutes the password opens it for (0: until Lock now)
    hidden_from: list[Literal["continue", "home", "stats", "plugins"]] | None = None
    unlock_minutes: int | None = None


@router.patch("/{shelf_id}", dependencies=[manage])
def patch_shelf(
    shelf_id: int, body: ShelfPatch, request: Request, response: Response, db: Session = Depends(get_db)
) -> dict:
    """Rename the library, set the reading mode of its series that don't have their own, how their pages show the
    books (for who picked no view there), the metadata sources they're searched in and their order (what's matched
    already stays), the plugins that are off for it (what they saved is kept), or its look: the picture on its card
    on Home (one already uploaded for "own"), its colour and its icon. With a password also where its
    series stay out of, and how long it stays unlocked: another length counts from now in this browser, and locks it
    in the others. A locked library must be unlocked first.
    Once changed it's the owner's: removing its folder keeps it."""
    shelf = get_or_404(db, Shelf, shelf_id)
    _unlocked_or_403(db, request, shelf)
    shelf.made_for_folder = None
    was = _logged(db, shelf)
    if body.metadata_order is None:
        del was["metadata_order"]  # ticking a source isn't a new order, though it's told with the ticked ones
    if body.name is not None:
        shelf.name = _check_name(db, body.name, shelf.id)
    if body.reader_mode is not None:
        if body.reader_mode != "default" and body.reader_mode not in MODES:
            raise HTTPException(400, "Unknown reading mode")
        shelf.reader_mode = None if body.reader_mode == "default" else body.reader_mode
    if body.book_view is not None:
        if body.book_view != "default" and body.book_view not in BOOK_VIEWS:
            raise HTTPException(400, "Unknown books view")
        shelf.book_view = None if body.book_view == "default" else body.book_view
    _change_look(db, shelf, body)
    if body.metadata_sources is not None:
        _change_sources(db, shelf, body.metadata_sources)
    if body.metadata_order is not None:
        _change_order(db, shelf, body.metadata_order)
    if body.plugins_off is not None:
        _change_plugins(shelf, body.plugins_off)
    length_changed = _change_privacy(shelf, body)
    db.commit()
    if length_changed:
        shelves.invalidate()
        _set_cookie(request, response, shelves.cookie_with(db, shelves.cookie_of(request), shelf))
        db.commit()
    if body.metadata_sources is not None:
        enqueue_unmatched()
    _log_changes(db, shelf, was)
    return {"ok": True}


def _change_privacy(shelf: Shelf, body: ShelfPatch) -> bool:
    """The options of a library with a password (#636). Whether how long it stays unlocked changed: the tokens from
    before don't count any more then."""
    if body.hidden_from is None and body.unlock_minutes is None:
        return False
    if not shelf.password_hash:
        raise HTTPException(400, "Only for a library with a password")
    if body.hidden_from is not None:
        shelf.hidden_from = [x for x in shelves.HIDE_FROM if x in body.hidden_from]
    if body.unlock_minutes is None or body.unlock_minutes == shelves.unlock_minutes(shelf):
        return False
    if body.unlock_minutes not in shelves.UNLOCK_CHOICES:
        raise HTTPException(400, "Unknown length")
    shelf.unlock_minutes = body.unlock_minutes
    shelf.lock_version = (shelf.lock_version or 0) + 1
    return True


def _change_sources(db: Session, shelf: Shelf, picked: list[str] | Literal["all"]) -> None:
    if picked == "all":
        shelf.metadata_sources = None
        return
    # one picked before may be uninstalled now: it stays picked, for when it's back
    known = {p.id for p in manager.plugins.values() if p.is_provider} | set(shelf.metadata_sources or [])
    if not set(picked) <= known:
        raise HTTPException(400, "Unknown metadata source")
    shelf.metadata_sources = list(dict.fromkeys(picked))
    shelves.forget_failed_searches(db)


def _change_order(db: Session, shelf: Shelf, order: list[str] | Literal["general"]) -> None:
    """The sources in `order` take the places they had among them all, so the others (not used here, switched
    off or uninstalled) stay where they were for when they're used again."""
    if order == "general":
        shelf.metadata_order = None
        return
    before = shelf.metadata_order or get_setting(db, "metadata_order", []) or []
    installed = sources_in_order(db, [p for p in manager.plugins.values() if p.is_provider], shelf.metadata_order)
    every = list(dict.fromkeys([*before, *(p.id for p in installed)]))
    moved = list(dict.fromkeys(order))
    if not moved or not set(moved) <= set(every):
        raise HTTPException(400, "Unknown metadata source")
    turn = iter(moved)
    shelf.metadata_order = [next(turn) if pid in moved else pid for pid in every]


def _change_plugins(shelf: Shelf, off: list[str]) -> None:
    # one that's uninstalled now stays off, for when it's back
    known = {p.id for p in manager.plugins.values() if per_library_of(p)} | set(shelf.plugins_off or [])
    if not set(off) <= known:
        raise HTTPException(400, "Not a plugin that can be switched off for a library")
    shelf.plugins_off = sorted(set(off)) or None


def _change_look(db: Session, shelf: Shelf, body: ShelfPatch) -> None:
    if body.color is not None:
        color = body.color.lower()
        if color != "auto" and not look.COLOR_RE.match(color):
            raise HTTPException(400, "Unknown colour")
        shelf.color = None if color == "auto" else color
    if body.icon is not None:
        if body.icon != "none" and body.icon not in look.ICONS:
            raise HTTPException(400, "Unknown icon")
        shelf.icon = None if body.icon == "none" else body.icon
    if body.picture == "own" and library_pictures.path_of(shelf) is None:
        raise HTTPException(400, "Upload a picture first")
    if body.picture == "series":
        series = look.series_of(db, shelf, body.picture_series) if body.picture_series is not None else None
        if series is None:
            raise HTTPException(400, "Pick a series of this library")
        shelf.picture_series_id = series.id
    if body.picture is not None:
        shelf.picture = None if body.picture == "random" else body.picture


def _logged(db: Session, shelf: Shelf) -> dict[str, str | None]:
    """What the activity log tells about a library that changed."""
    ids, order = shelf.metadata_sources, shelf.metadata_order
    used = [p.id for p in sources_in_order(db, manager.providers(), order) if ids is None or p.id in ids]

    def names(pids: list[str]) -> str:
        return ", ".join(p.name if (p := manager.plugins.get(pid)) else pid for pid in pids)

    return {
        **{f"hide_{what}": "on" if what in shelves.hides(shelf) else "off" for what in shelves.HIDE_FROM},
        "unlock_minutes": f"unlock_{shelves.unlock_minutes(shelf)}",
        "metadata_sources": "all_sources" if ids is None else names(ids) or "no_sources",
        # only the ones it uses: the others' places in it say nothing
        "metadata_order": "general_order" if order is None else names(used) or "no_sources",
        "plugins_off": names(shelf.plugins_off or []) or None,
        "name": shelf.name,
        "reader_mode": shelf.reader_mode,
        "book_view": f"view_{shelf.book_view or 'default'}",
        "picture": look.for_log(db, shelf),
        "color": shelf.color,
        "icon": shelf.icon,
    }


def _log_changes(db: Session, shelf: Shelf, was: dict[str, str | None]) -> None:
    now = _logged(db, shelf)
    changes = {k: {"old": v, "new": now[k]} for k, v in was.items() if now[k] != v}
    if changes:
        activity.log("library.changed", shelf.name, target=("library", shelf.id), details=changes)


@router.post("/{shelf_id}/picture", dependencies=[manage])
def upload_picture(
    shelf_id: int, request: Request, file: UploadFile = File(...), db: Session = Depends(get_db)
) -> dict:
    """An own picture for the library's card, which it then shows. Checked, cut to the card's shape and encoded
    again; the original isn't kept."""
    _unlocked_or_403(db, request, get_or_404(db, Shelf, shelf_id))
    try:
        encoded = library_pictures.encode(file.file.read(MAX_POSTER_BYTES + 1))  # never more into memory
    except PosterError as e:
        raise HTTPException(400, str(e)) from None
    db.rollback()  # no connection is held while waiting for an import, and what it brought is read again
    with library_pictures.lock:
        shelf = get_or_404(db, Shelf, shelf_id)
        _unlocked_or_403(db, request, shelf)
        was = _logged(db, shelf)
        library_pictures.save(shelf, encoded)
        shelf.picture = "own"
        shelf.made_for_folder = None  # set up by the owner: kept when its folder goes
        db.commit()
        library_pictures.clean(db)
    _log_changes(db, shelf, was)
    return {"ok": True}


@router.get("/{shelf_id}/picture")
def own_picture(shelf_id: int, request: Request, v: str = "", db: Session = Depends(get_db)) -> Response:
    """The library's own picture. Not a locked library's, nor one the account may not see: the same answer as for
    a library without one. The browser asks again each time (it's told when nothing changed), so once the library
    is locked the picture isn't shown from its cache either."""
    shelf = db.get(Shelf, shelf_id)
    path = library_pictures.path_of(shelf) if shelf and shelf.id not in shelves.locked_for(db, request) else None
    if path is None:
        raise HTTPException(404, "No picture")
    headers = {"Cache-Control": "private, no-cache", "ETag": f'"{path.stem}"'}
    if headers["ETag"] in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    return FileResponse(path, media_type="image/webp", headers=headers)


@router.get("/{shelf_id}/card", dependencies=[manage])
def card(shelf_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    """The picture on the library's card on Home now, for the preview in Settings ("" without any)."""
    shelf = get_or_404(db, Shelf, shelf_id)
    _unlocked_or_403(db, request, shelf)
    return {"image": look.picture_url(db, shelf, look.seen_by(db, request))}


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
    name = shelf.name
    db.delete(shelf)
    shelves.forget_failed_searches(db)
    db.commit()
    enqueue_unmatched()
    shelves.invalidate()
    with library_pictures.lock:
        library_pictures.clean(db)
    activity.log("library.removed", name, target=("library", shelf_id), details={"moved_to": other.name})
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
    elif shelf.hidden_from is None:  # its first one: private everywhere, until the owner says otherwise (#636)
        shelf.hidden_from = list(shelves.HIDE_FROM)
    shelf.password_hash = shelves.hash_password(body.password) if body.password else None
    shelf.lock_version = (shelf.lock_version or 0) + 1
    shelf.made_for_folder = None  # set up by the owner: kept when its folder goes
    if shelf.password_hash:
        shelves.protected_hint = True
    db.commit()
    shelves.invalidate()
    # only once it's saved: checking the cookie caches which libraries have a password, for every browser
    old = shelves.cookie_of(request)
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
    cookie = shelves.cookie_with(db, shelves.cookie_of(request), shelf)
    db.commit()  # the signing key, the first time
    _set_cookie(request, response, cookie)
    return {"ok": True, "minutes": shelves.unlock_minutes(shelf)}


@router.post("/{shelf_id}/lock")
def lock(shelf_id: int, request: Request, response: Response, db: Session = Depends(get_db)) -> dict:
    """Lock now: this browser needs the password again."""
    cookie = shelves.cookie_without(db, shelves.cookie_of(request), shelf_id)
    _set_cookie(request, response, cookie)
    return {"ok": True}


@router.post("/lock")
def lock_all(request: Request, response: Response, new_tab: bool = False, db: Session = Depends(get_db)) -> dict:
    """Lock every library again in this browser. new_tab: the page says a new tab started, which leaves the ones
    that stay unlocked until "Lock now" open."""
    keep = shelves.cookie_that_stays(db, shelves.cookie_of(request)) if new_tab else ""
    _set_cookie(request, response, keep or None)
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
    shelves.forget_failed_searches(db)
    db.commit()
    enqueue_unmatched()  # its new library may have sources its old one didn't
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
    shelves.forget_failed_searches(db)
    db.commit()
    shelves.invalidate()
    if found:
        enqueue_unmatched()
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
        shelves.forget_failed_searches(db)
        db.commit()
        enqueue_unmatched()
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
