"""The server's own name, logo and favicon (app/branding.py, issue #603): admins change them, and their pictures
are for everyone, the login page too."""

from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import activity, branding
from app.api.common import IMMUTABLE, Route
from app.db import get_db
from app.posters import MAX_UPLOAD, PosterError
from app.users import manage

router = APIRouter(prefix="/api/branding", route_class=Route)
pictures = APIRouter(prefix="/branding", route_class=Route)


@router.get("")
def get_branding(db: Session = Depends(get_db)) -> dict:
    return branding.state(db)


class BrandingBody(BaseModel):
    name: str | None = None  # null: MangaVibe again; "": no name, only the logo
    icon: Literal["default", "logo", "own"] = "default"


@router.put("", dependencies=[manage])
def put_branding(body: BrandingBody, db: Session = Depends(get_db)) -> dict:
    """The name and/or which favicon; what isn't in the body stays."""
    before = branding.state(db)
    try:
        branding.change(db, body.model_dump(exclude_unset=True))
    except branding.BrandingError as e:
        raise HTTPException(400, str(e)) from None
    after = branding.state(db)
    for key, setting in (("name", "app_name"), ("icon", "app_icon")):
        if before[key] != after[key]:
            _log(setting, before[key], after[key])
    return after


@router.post("/{kind}", dependencies=[manage])
def upload_picture(kind: Literal["logo", "icon"], file: UploadFile = File(...), db: Session = Depends(get_db)) -> dict:
    """A picture for the logo, or an own one for the favicon. Checked and encoded again; the original isn't kept."""
    before = branding.state(db)
    data = file.file.read(MAX_UPLOAD + 1)  # never read more than the limit into memory
    try:
        branding.save_picture(db, "logo" if kind == "logo" else "own", data)
    except PosterError as e:
        raise HTTPException(400, str(e)) from None
    after = branding.state(db)
    if kind == "logo":
        setting, old, new = "app_logo", _picked("own", before["logo"]), _picked("own", after["logo"])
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


@router.delete("/logo", dependencies=[manage])
def delete_logo(db: Session = Depends(get_db)) -> dict:
    had = branding.state(db)["logo"]
    branding.remove_logo(db)
    if had:
        _log("app_logo", _picked("own", had), "default")
    return branding.state(db)


def _log(setting: str, old: str, new: str) -> None:
    activity.log("setting.changed", setting, details={"setting": setting, "old": old, "new": new})


@pictures.get("/logo.webp")
def logo(request: Request, db: Session = Depends(get_db)) -> Response:
    return _picture(request, branding.logo_picture(db), "image/webp")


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
