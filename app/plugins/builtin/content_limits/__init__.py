"""Content rating limits (built-in plugin, issue #404): with Accounts, an admin sets each account's highest
content rating, e.g. a kid's account only sees Safe series.

A series' rating is the app's (Series.content_rating from its metadata, app/metadata/rating.py; the owner's
own in Edit, which wins): Safe, Suggestive or Mature. An account with a limit never sees a series above it:
not in the library, search, Home, Continue, recommendations, random picks, collections, the API or MCP
(series_filter: every list asks it), and not its series page, books, pages or pictures either (ContentGuard,
the same way a library it may not see is refused). "Hide series with no rating" (on unless switched off)
hides unrated ones from it too. Admins have no limit.

Kept in the content_limits setting: {"<user id>": {"max": "safe" | "suggestive" | "mature", "unrated":
"hide" | "show"}}; an account not in it has no limit.

Its API, at /api/plugins/content-limits/api/ (admins):
- GET limits: the rules
- PUT limits/<user id> {max: null | "safe" | "suggestive" | "mature", unrated: "hide" | "show"}
- PUT series/<id> {rating: null | "safe" | "suggestive" | "mature"}: the owner's own rating (null: the
  metadata's again)
"""

import re
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.types import ASGIApp, Receive, Scope, Send

from app import users
from app.plugins import Context, Plugin, Screenshot, activity, manager
from app.plugins.sdk import (
    N_,
    Book,
    Link,
    Route,
    SessionLocal,
    Series,
    content_rating,
    get_or_404,
    get_setting,
    set_setting,
)
from app.users import manage
from app.plugins.web import plugin_ctx

HERE = Path(__file__).parent
ID = "content-limits"
KEY = "content_limits"
CACHE_SECONDS = 10
_PATH = re.compile(r"^/api/(series|books|links)/(\d+)(?:/|$)")
_cache = {"rules": None, "at": 0.0, "rating_of": {}}
_lock = threading.Lock()
# False: no account has a limit, so ContentGuard has nothing to check (None: not known yet)
limits_hint = None
router = APIRouter(dependencies=[manage], route_class=Route)
type Limit = tuple[list[str], bool]  # (allowed ratings, show unrated)


def _read(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


def invalidate() -> None:
    with _lock:
        _cache.update(rules=None, at=0.0, rating_of={})


def rules(db: Session) -> dict:
    """{user id (str): {"max", "unrated"}} (cached)."""
    global limits_hint
    with _lock:
        if _cache["rules"] is not None and time.monotonic() - _cache["at"] < CACHE_SECONDS:
            return _cache["rules"]
    found = get_setting(db, KEY, {}) or {}
    limits_hint = bool(found)
    with _lock:
        _cache.update(rules=found, at=time.monotonic())
    return found


def limit_of(db: Session, user: users.User | None = None) -> Limit | None:
    """(allowed ratings, show unrated) for this user (the current one), or None: no limit (admins too)."""
    user = user or users.current()
    if user.can_manage:
        return None
    rule = rules(db).get(str(user.id))
    if not rule or rule.get("max") not in content_rating.RATINGS:
        return None
    return content_rating.allowed(rule["max"]), rule.get("unrated") == "show"


def condition(limit: Limit) -> ColumnElement[bool]:
    """SQL on Series: within this limit."""
    allowed, show_unrated = limit
    col = content_rating.effective()
    return or_(col.in_(allowed), col.is_(None)) if show_unrated else col.in_(allowed)


def _series_rating(db: Session, kind: str, item_id: int) -> tuple[bool, str | None]:
    """(found, rating) of the series this series, book or link belongs to (cached a moment)."""
    key = (kind, item_id)
    with _lock:
        hit = _cache["rating_of"].get(key)
        # fresh: young enough, and no series' rating changed since (a match, tags edited, Edit)
        if hit is not None and time.monotonic() - hit[1] < CACHE_SECONDS and hit[2] == content_rating.version:
            return hit[0]
    table = Book if kind == "books" else Link
    sid = item_id if kind == "series" else db.execute(select(table.series_id).where(table.id == item_id)).scalar()
    row = (
        db.execute(select(Series.content_rating_manual, Series.content_rating).where(Series.id == sid)).first()
        if sid is not None
        else None
    )
    found = (row is not None, (row[0] or row[1]) if row else None)
    with _lock:
        if len(_cache["rating_of"]) > 50000:
            _cache["rating_of"].clear()
        _cache["rating_of"][key] = (found, time.monotonic(), content_rating.version)
    return found


def _refused(kind: str, item_id: int) -> bool:
    """Is this series, book or link above the current account's limit?"""
    with SessionLocal() as db:
        limit = limit_of(db)
        if limit is None:
            return False
        exists, rating = _series_rating(db, kind, item_id)
        if not exists:
            return False  # the route says it's not there
        allowed, show_unrated = limit
        return not (rating in allowed or (rating is None and show_unrated))


class ContentGuard:
    """Refuses /api/series/<id>/..., /api/books/<id>/... and /api/links/<id>/... of a series above the
    account's limit: its page, books, pages, pictures and progress, as for a library it may not see. Costs
    nothing while no account has a limit."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and limits_hint is not False:
            m = _PATH.match(scope["path"])
            if m and await run_in_threadpool(_refused, m[1], int(m[2])):
                detail = {"message": "This series isn't in your libraries"}
                return await JSONResponse({"detail": detail}, status_code=403)(scope, receive, send)
        return await self.app(scope, receive, send)


@router.get("/limits")
def get_limits(ctx: Context = Depends(plugin_ctx)) -> dict:
    return rules(ctx.db)


class LimitBody(BaseModel):
    max: str | None = None
    unrated: str = "hide"


@router.put("/limits/{user_id}")
def put_limit(user_id: int, body: LimitBody, ctx: Context = Depends(plugin_ctx)) -> dict:
    """An account's highest content rating (None: no limit), and whether it sees unrated series."""
    global limits_hint
    if body.max is not None and body.max not in content_rating.RATINGS:
        raise HTTPException(400, "Highest content rating: safe, suggestive or mature")
    if body.unrated not in ("hide", "show"):
        raise HTTPException(400, "Unrated series: hide or show")
    found = dict(get_setting(ctx.db, KEY, {}) or {})
    before = found.get(str(user_id))
    after = None if body.max is None else {"max": body.max, "unrated": body.unrated}
    if after is None:
        found.pop(str(user_id), None)
    else:
        found[str(user_id)] = after
        limits_hint = True  # the guard checks from now on, not only once the cache is read again
    set_setting(ctx.db, KEY, found)
    ctx.db.commit()
    invalidate()
    if before != after:
        user = manager.find_user(ctx.db, user_id)
        activity.log(
            "account.content_limit_changed",
            user.name if user else "",
            target=("account", user_id),
            details={"old": before, "new": after},
        )
    return {"ok": True, "limit": after}


class RatingBody(BaseModel):
    rating: str | None = None


@router.put("/series/{series_id}")
def put_rating(series_id: int, body: RatingBody, ctx: Context = Depends(plugin_ctx)) -> dict:
    """The owner's own rating for a series (None: its metadata's again)."""
    if body.rating is not None and body.rating not in content_rating.RATINGS:
        raise HTTPException(400, "Content rating: safe, suggestive or mature")
    s = get_or_404(ctx.db, Series, series_id)
    old = s.content_rating_manual
    s.content_rating_manual = body.rating
    ctx.db.commit()
    content_rating.changed()
    if old != body.rating:
        activity.log(
            "metadata.changed",
            s.folder_name,
            target=("series", s.id),
            details={"fields": ["content_rating"], "old": old, "new": body.rating},
        )
    return {
        "ok": True,
        "content_rating": s.content_rating_manual or s.content_rating,
        "content_rating_manual": s.content_rating_manual,
    }


class ContentLimits(Plugin):
    id = ID
    category = "system"
    name = "Content rating limits"
    version = "1.0"
    description = (
        "With accounts: the highest content rating each account sees (Safe, Suggestive or Mature), "
        "e.g. kids only see Safe series, everywhere. Admins have no limit. Built in."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/series-page.webp",
            N_("Each series has a content rating; an account with a lower limit doesn't see it"),
            [{"x": 59.45, "y": 40.41, "w": 38.52, "h": 19.28}],
        ),
    ]
    permissions = [
        "Hides series above an account's limit everywhere, their books and pages too",
        "Adds the limit to Settings → Accounts and the rating to a series' Edit",
    ]
    router = router
    middleware = ContentGuard
    js = _read("content_limits.js")
    css = _read("content_limits.css")
    html = {
        "account-row": _read("account_row.html"),
        "series-edit": _read("edit_field.html"),
        "series-panels": _read("series_panel.html"),
    }

    def on_start(self, ctx: Context, /) -> None:
        invalidate()
        rules(ctx.db)  # sets limits_hint: with no limits at all, the guard checks nothing

    def on_user_removed(self, ctx: Context, user_id: int, /) -> None:
        """A removed account's limit goes (a new account with its id would get it)."""
        found = dict(get_setting(ctx.db, KEY, {}) or {})
        if found.pop(str(user_id), None) is not None:
            set_setting(ctx.db, KEY, found)
            invalidate()

    def series_filter(self, ctx: Context, request: Request, /) -> list:
        limit = limit_of(ctx.db)
        return [condition(limit)] if limit else []
