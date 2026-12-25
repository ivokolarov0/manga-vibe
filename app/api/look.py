"""The look (Settings → Display → Look, Accent colour, Corners and Font, issue #604) as a whole: saved as a file,
read from one, and back to the default.

Its values are ordinary personal settings (PUT /api/settings, app/api/setting_rules.py): each account has its own,
and one who hasn't picked gets the shared ones, the owner's, which are the server's look and the login page's. What
they look like is in static/css/tokens.css; templates/shell/look.js puts them on the page."""

import json

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app import users
from app.api.common import Route
from app.api.setting_rules import SettingError, checked
from app.api.system import get_settings, personal_setting
from app.db import forget_prefetched_settings, get_db, prefetch_settings, set_setting
from app.models import Setting

router = APIRouter(prefix="/api/look", route_class=Route)

KEYS = ("look", "accent_color", "corners", "ui_font")
FILE_KIND = "mangavibe-look"  # the file's "kind", so another JSON file isn't taken for one


def page_look(db: Session, safe: bool = False) -> dict:
    """The theme and the look of whoever is asking, for the page's first paint. Safe mode: only the theme."""
    keys = ("theme",) if safe else ("theme", *KEYS)
    prefetch_settings(db, {k for key in keys for k in (key, users.personal_key(key))})
    return {k: personal_setting(db, k) for k in keys}


@router.get("/file")
def save_as_file(db: Session = Depends(get_db)) -> Response:
    """The person's look as a small JSON file, to share it or use it on another server."""
    look = {"kind": FILE_KIND, **{k: personal_setting(db, k) for k in KEYS}}
    return Response(
        json.dumps(look, indent=2) + "\n",
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="mangavibe-look.json"', "Cache-Control": "no-store"},
    )


@router.put("")
def use_file(body: dict, db: Session = Depends(get_db)) -> dict:
    """A saved file's look, for the person asking. Only the known values, each checked by its setting's rule:
    whatever else is in the file is left out."""
    if body.get("kind") != FILE_KIND or any(k not in body for k in KEYS):
        raise HTTPException(400, "This file isn't a look saved from MangaVibe")
    try:
        look = checked({k: body[k] for k in KEYS})
    except SettingError as e:
        raise HTTPException(400, str(e)) from None
    for k, v in look.items():
        set_setting(db, users.personal_key(k), v)
    db.commit()
    return get_settings(db)


@router.delete("")
def use_default(db: Session = Depends(get_db)) -> dict:
    """Nothing picked any more: the server's look, and for the owner (whose look that is) MangaVibe's."""
    keys = [users.personal_key(k) for k in KEYS]
    db.query(Setting).filter(Setting.key.in_(keys)).delete(synchronize_session=False)
    forget_prefetched_settings(db)
    db.commit()
    return get_settings(db)
