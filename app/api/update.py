"""Auto-update: what version runs, what is new on GitHub, install or skip it, or go back."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import activity, update_notices, updater
from app.api.common import Route
from app.db import get_db, get_setting, set_setting
from app.users import manage

router = APIRouter(prefix="/api/update", dependencies=[manage], route_class=Route)  # admins only


def _info(db: Session, changed: bool = False) -> dict:
    """What GET /api/update answers. `changed`: the offer may have changed (a check, the channel, Skip), so the
    admins' "MangaVibe X is out" notification is brought in step first (update_notices)."""
    if changed:
        update_notices.sync_app(db)
    chan = get_setting(db, "update_channel", "stable")
    return updater.info(skipped=get_setting(db, "update_skipped"), chan=chan if chan in updater.CHANNELS else "stable")


@router.get("")
def update_info(db: Session = Depends(get_db)) -> dict:
    return _info(db)


class ChannelBody(BaseModel):
    channel: Literal["stable", "prerelease", "main"]


@router.put("/channel")
def set_channel(body: ChannelBody, db: Session = Depends(get_db)) -> dict:
    """Which versions are offered (issue #354): releases, also pre-releases, or main's newest commit.
    Stored on the server for all devices; asks GitHub again right away."""
    old = get_setting(db, "update_channel", "stable")
    if body.channel != old:
        if updater.status["state"] in ("installing", "restarting"):
            raise HTTPException(409, "An update is running. Change the channel when it's done.")
        set_setting(db, "update_channel", body.channel)
        set_setting(db, "update_latest", None)  # the old channel's offer must not come back after a restart
        db.commit()
        activity.log(
            "setting.changed", "update_channel", details={"setting": "update_channel", "old": old, "new": body.channel}
        )
        updater.latest = None  # what the other channel offered
        if updater.supported():
            updater.check(force=True)
        db.expire_all()
        return _info(db, changed=True)
    return _info(db)


@router.post("/check")
def check_now(db: Session = Depends(get_db)) -> dict:
    if not updater.supported():
        raise HTTPException(400, "Updates only work in the MangaVibe Docker image")
    updater.check(force=True)
    db.expire_all()
    return _info(db, changed=True)


class ShaBody(BaseModel):
    sha: str


class InstallBody(ShaBody):
    db: Literal["restore", "keep"] | None = None  # see updater.NeedsDbChoice


@router.post("/install")
def install(body: InstallBody) -> dict:
    if not updater.supported():
        raise HTTPException(400, "Updates only work in the MangaVibe Docker image")
    latest = updater.latest or {}
    if latest.get("sha") != body.sha:
        raise HTTPException(409, "A newer version came out meanwhile. Reload the page.")
    if latest.get("behind"):
        raise HTTPException(
            409, "This version is older than the running one. To go back to it, use Go back to an earlier version."
        )
    if latest.get("needs_image"):
        raise HTTPException(409, updater.needs_new_text())
    try:
        updater.install_in_background(body.sha, body.db)
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from None
    _started(latest.get("version") or body.sha[:7], body.db)
    return {"ok": True}


def _started(to: str, db_choice: str | None, rollback: bool = False) -> None:
    have = updater.current()
    activity.log(
        "update.started",
        to,
        details={
            "from": have.get("version") or (have.get("sha") or "")[:7] or None,
            "to": to,
            **({"rollback": True} if rollback else {}),
            **({"database": db_choice} if db_choice else {}),
        },
    )


@router.get("/versions")
def versions() -> dict:
    """Earlier versions to go back to (asks GitHub: only when the owner opens the list)."""
    if not updater.supported():
        raise HTTPException(400, "Updates only work in the MangaVibe Docker image")
    return updater.versions()


class RollbackBody(BaseModel):
    sha: str
    db: Literal["restore", "keep"] | None = None  # the answer when the version is older than the database


@router.post("/rollback")
def rollback(body: RollbackBody) -> dict:
    if not updater.supported():
        raise HTTPException(400, "Updates only work in the MangaVibe Docker image")
    try:
        updater.check_rollback(body.sha, body.db)
        updater.rollback_in_background(body.sha, body.db)
    except updater.NeedsDbChoice as e:
        # 409 with the details: the browser asks what to do with the database and sends it back
        raise HTTPException(409, {"message": str(e), "needs_db": e.detail}) from None
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from None
    _started(body.sha[:7], body.db, rollback=True)
    return {"ok": True}


@router.post("/skip")
def skip(body: ShaBody, db: Session = Depends(get_db)) -> dict:
    """Don't offer this version again (a newer one is offered as usual)."""
    set_setting(db, "update_skipped", body.sha)
    db.commit()
    return _info(db, changed=True)  # its notification goes


@router.delete("/skip")
def unskip(db: Session = Depends(get_db)) -> dict:
    set_setting(db, "update_skipped", None)
    db.commit()
    return _info(db, changed=True)  # offered again: told again
