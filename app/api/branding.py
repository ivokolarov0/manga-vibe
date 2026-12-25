"""The server's own name, logo and favicon (app/branding.py, issue #603), and the login page's background and
message (#609): admins change them, and they are for everyone, before logging in too."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import activity, branding
from app.api.common import IMMUTABLE, Route
from app.db import get_db
from app.posters import MAX_UPLOAD, PosterError
from app.users import manage

router = APIRouter(prefix="/api/branding", route_class=Route)
pictures = APIRouter(prefix="/branding", route_class=Route)
SAVED_AS = {"logo": "logo", "icon": "own", "login": "login"}  # an upload's address: branding.PICTURES' name for it
PICTURES = {"logo": ("logo", "app_logo"), "login": ("login_picture", "login_picture")}  # in state(), in the log


@router.get("")
def get_branding(db: Session = Depends(get_db)) -> dict:
    return branding.state(db)


class BrandingBody(BaseModel):
    name: str | None = None  # null: MangaVibe again; "": no name, only the logo
    icon: Literal["default", "logo", "own"] = "default"
    login_dim: Annotated[int, Field(ge=0, le=branding.MAX_DIM)] = branding.DEFAULT_DIM  # percent
    login_message: str = ""


@router.put("", dependencies=[manage])
def put_branding(body: BrandingBody, db: Session = Depends(get_db)) -> dict:
    """The name, which favicon, and/or the login page's message and how dark its background is; what isn't in the
    body stays."""
    before = branding.state(db)
    try:
        branding.change(db, body.model_dump(exclude_unset=True))
    except branding.BrandingError as e:
        raise HTTPException(400, str(e)) from None
    after = branding.state(db)
    for key, setting in (
        ("name", "app_name"),
        ("icon", "app_icon"),
        ("login_dim", "login_dim"),
        ("login_message", "login_message"),
    ):
        if before[key] != after[key]:
            _log(setting, before[key], after[key])
    return after


@router.post("/{kind}", dependencies=[manage])
def upload_picture(
    kind: Literal["logo", "icon", "login"], file: UploadFile = File(...), db: Session = Depends(get_db)
) -> dict:
    """A picture for the logo or the login page's background, or an own one for the favicon. Checked and encoded
    again; the original isn't kept."""
    before = branding.state(db)
    data = file.file.read(MAX_UPLOAD + 1)  # never read more than the limit into memory
    try:
        branding.save_picture(db, SAVED_AS[kind], data)
    except PosterError as e:
        raise HTTPException(400, str(e)) from None
    after = branding.state(db)
    if kind != "icon":
        key, setting = PICTURES[kind]
        old, new = _picked("own", before[key]), _picked("own", after[key])
    else:
        setting = "app_icon"
        old, new = (_picked(s["icon"], s["icon_url"]) for s in (before, after))
    if old != new:  # not the same picture again
        _log(setting, old, new)
    return after


def _picked(which: str, url: str | None) -> str:
    """A picture for the activity log, with the start of its version: one own picture isn't another."""
    version = (url or "").partition("?v=")[2]
    return f"{which} ({version[:8]})" if version else "default"


@router.delete("/{kind}", dependencies=[manage])
def delete_picture(kind: Literal["logo", "login"], db: Session = Depends(get_db)) -> dict:
    key, setting = PICTURES[kind]
    had = branding.state(db)[key]
    branding.remove_picture(db, kind)
    if had:
        _log(setting, _picked("own", had), "default")
    return branding.state(db)


def _log(setting: str, old: str | int, new: str | int) -> None:
    activity.log("setting.changed", setting, details={"setting": setting, "old": old, "new": new})


@pictures.get("/logo.webp")
def logo(request: Request, db: Session = Depends(get_db)) -> Response:
    return _picture(request, branding.picture(db, "logo"), "image/webp")


@pictures.get("/login.webp")
def login(request: Request, db: Session = Depends(get_db)) -> Response:
    return _picture(request, branding.picture(db, "login"), "image/webp")


@pictures.get("/icon-{size}.png")
def icon(size: int, request: Request, db: Session = Depends(get_db)) -> Response:
    if size not in branding.ICON_SIZES:
        raise HTTPException(404, "No such icon")
    return _picture(request, branding.icon_picture(db, size), "image/png")


def _picture(request: Request, found: tuple[bytes, str] | None, media_type: str) -> Response:
    """Kept by the browser for good under its own version's address; asked again under any other (an old page's)."""
    if found is None:
        raise HTTPException(404, "MangaVibe's own is in use")
    data, version = found
    current = request.query_params.get("v") == version
    return Response(data, media_type=media_type, headers={"Cache-Control": IMMUTABLE if current else "no-cache"})
