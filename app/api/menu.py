"""The menu (issue #606): the sidebar, and the bar on phones. Each person arranges their own in Settings →
Display → Menu: the entries' order, which are hidden, other names, links of their own, and the page MangaVibe
opens on.

An entry's id is its key for the app's own (home, library, continue, settings), "plugin:<plugin id>" for what a
plugin puts in the nav-items slot (a group, e.g. the libraries, is one entry) and "link-…" for a link. The nav
(view:nav) draws them with nav_items() (app/plugins/web.py), already in order; menu.js (arrangeMenu) keeps them so
and moves what the bar on phones has no room for into its More sheet.

Unlike other personal settings nobody starts with the owner's: a name or a link could tell what they may not see.
Links an admin adds for everyone are kept apart (LINKS_ALL); each person can hide or rename those for themselves.
"""

import re
import secrets
from typing import Any, TypedDict
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import activity, users
from app.api.common import Route
from app.db import get_db, get_setting, set_setting
from app.i18n import N_, t

router = APIRouter(prefix="/api/menu", route_class=Route)

LAYOUT = "menu_layout"  # {"order": [ids], "hidden": [ids], "names": {id: name}}: each person's
START = "start_page"  # each person's: "home", "library", "continue" or "p/<a plugin page's key>"
LINKS = "menu_links"  # each person's own links
LINKS_ALL = "menu_links_all"  # everyone's, changed by admins

ALWAYS = ("home", "settings")  # can be moved, never hidden: nobody locks themselves out
MAX_LINKS = 20  # in each of the two lists
MAX_NAME = 40
MAX_URL = 2000
MAX_IDS = 200
MAX_ID = 120
START_RE = re.compile(r"home|library|continue|p/[a-z][a-z0-9-]{0,39}")

# the icons a link can have (templates/shell/icons.html), with their names for screen readers
ICONS = {
    "external": N_("Link"),
    "play": N_("Play"),
    "image": N_("Picture"),
    "book-open": N_("Book"),
    "books": N_("Books"),
    "library": N_("Library"),
    "download": N_("Download"),
    "plus": N_("Plus"),
    "search": N_("Search"),
    "star": N_("Star"),
    "bookmark": N_("Bookmark"),
    "calendar": N_("Calendar"),
    "bell": N_("Bell"),
    "folder": N_("Folder"),
    "list": N_("List"),
    "users": N_("People"),
    "shield": N_("Shield"),
    "blocks": N_("Blocks"),
}


class Layout(TypedDict):
    order: list[str]
    hidden: list[str]
    names: dict[str, str]


class Link(TypedDict):
    id: str
    name: str
    url: str
    icon: str


class MenuError(ValueError):
    """It can't be saved; the text is for people."""


def _name(value: str) -> str:
    return " ".join(value.split())


def clean_layout(value: Any) -> Layout:
    """A menu layout with anything that doesn't belong in it left out."""
    value = value if isinstance(value, dict) else {}

    def ids(key: str) -> list[str]:
        found = value.get(key)
        good = [x for x in found if isinstance(x, str) and 0 < len(x) <= MAX_ID] if isinstance(found, list) else []
        return list(dict.fromkeys(good))[:MAX_IDS]

    names = value.get("names")
    kept = {
        k: _name(v)
        for k, v in (names.items() if isinstance(names, dict) else ())
        if isinstance(k, str) and 0 < len(k) <= MAX_ID and isinstance(v, str) and 0 < len(_name(v)) <= MAX_NAME
    }
    return Layout(
        order=ids("order"),
        hidden=[x for x in ids("hidden") if x not in ALWAYS],
        names=dict(list(kept.items())[:MAX_IDS]),
    )


def clean_url(url: str) -> str:
    """A link's address: http:// or https:// only (never javascript: and the like). MenuError otherwise."""
    url = url.strip()
    wrong = MenuError(t("The address must start with http:// or https://"))
    if len(url) > MAX_URL:
        raise MenuError(t("The address is too long"))
    if re.search(r"[\s\x00-\x1f\x7f\\]", url):
        raise MenuError(t("The address can't have spaces in it"))
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises for one that isn't a number
    except ValueError:
        raise MenuError(t("This isn't a web address")) from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise wrong
    return url


def clean_link(link_id: str, name: str, url: str, icon: str) -> Link:
    name = _name(name)
    if not name:
        raise MenuError(t("Give the link a name"))
    if len(name) > MAX_NAME:
        raise MenuError(t("At most {n} characters", n=MAX_NAME))
    if icon not in ICONS:
        raise MenuError(t("There is no such icon"))
    return Link(id=link_id, name=name, url=clean_url(url), icon=icon)


def _links(db: Session, key: str) -> list[Link]:
    """The saved links; one that isn't right (e.g. from a changed backup) is passed over."""
    found = get_setting(db, key, [])
    out: list[Link] = []
    for x in found if isinstance(found, list) else []:
        if not isinstance(x, dict) or not all(isinstance(x.get(k), str) for k in Link.__annotations__):
            continue
        try:
            out.append(clean_link(x["id"], x["name"], x["url"], x["icon"]))
        except MenuError:
            continue
    return out[:MAX_LINKS]


def state(db: Session) -> dict[str, Any]:
    """This person's menu, for the page (MV_MENU, $store.app.menu) and GET /api/menu. The one of somebody who
    isn't logged in is empty: the page itself is served before the login, and links are nobody else's business."""
    if not users.current_id():
        return {**clean_layout(None), "links": [], "start": "home", "icons": []}
    start = get_setting(db, users.personal_key(START))
    everyone = [{**x, "everyone": True} for x in _links(db, LINKS_ALL)]
    own = [{**x, "everyone": False} for x in _links(db, users.personal_key(LINKS))]
    links = [*everyone, *own]
    layout = clean_layout(get_setting(db, users.personal_key(LAYOUT)))
    # a link that was removed (everyone's: by an admin) is gone from the layout too. A plugin's entry isn't: it
    # keeps its place for when the plugin is on again
    ids = {x["id"] for x in links}

    def there(entry: str) -> bool:
        return not entry.startswith("link-") or entry in ids

    return {
        "order": [x for x in layout["order"] if there(x)],
        "hidden": [x for x in layout["hidden"] if there(x)],
        "names": {k: v for k, v in layout["names"].items() if there(k)},
        "links": links,
        "start": start if isinstance(start, str) and START_RE.fullmatch(start) else "home",
        "icons": [{"key": k, "label": t(v)} for k, v in ICONS.items()],
    }


def arranged(ids: list[str], order: list[str]) -> list[str]:
    """The entries there are (`ids`, in the default order) as this person ordered them. One they haven't placed,
    e.g. a new plugin's, comes at the end, but over Settings while that's the last. menuOrder() in menu.js does
    the same."""
    there = set(ids)
    known = [x for x in order if x in there]
    placed = set(known)
    new = [x for x in ids if x not in placed]
    if known and known[-1] == "settings":
        return [*known[:-1], *new, "settings"]
    return [*known, *new]


# --- the API ------------------------------------------------------------------------------------


class MenuBody(BaseModel):
    order: list[str] | None = None
    hidden: list[str] | None = None
    names: dict[str, str] | None = None  # all of them; an entry that isn't in it has its original name
    start: str | None = None


class NewLink(BaseModel):
    name: str
    url: str
    icon: str = "external"
    everyone: bool = False  # in everyone's menu: admins only


class LinkPatch(BaseModel):
    name: str | None = None
    url: str | None = None
    icon: str | None = None


@router.get("")
def get_menu(db: Session = Depends(get_db)) -> dict:
    return state(db)


@router.put("")
def put_menu(body: MenuBody, db: Session = Depends(get_db)) -> dict:
    """This person's order, hidden entries, names and first page; what isn't in the body stays."""
    given = body.model_dump(exclude_none=True)
    start = given.pop("start", None)
    if start is not None and not START_RE.fullmatch(start):
        raise HTTPException(400, t("MangaVibe can't open on that page"))
    if any(len(_name(v)) > MAX_NAME for v in given.get("names", {}).values()):
        raise HTTPException(400, t("At most {n} characters", n=MAX_NAME))
    if start is not None:
        set_setting(db, users.personal_key(START), start)
    if given:
        key = users.personal_key(LAYOUT)
        now = state(db)  # without the links that are gone
        set_setting(db, key, clean_layout({**{k: now[k] for k in Layout.__annotations__}, **given}))
    db.commit()
    return state(db)


def _save(db: Session, key: str, links: list[Link]) -> dict:
    """Everyone's links are the server's, so their changes are in the activity log; a person's own aren't."""
    old = [f"{x['name']} ({x['url']})" for x in _links(db, key)] if key == LINKS_ALL else []
    set_setting(db, key, links)
    db.commit()
    if key == LINKS_ALL:
        new = [f"{x['name']} ({x['url']})" for x in links]
        activity.log("setting.changed", key, details={"setting": key, "old": ", ".join(old), "new": ", ".join(new)})
    return state(db)


def _list_with(db: Session, link_id: str) -> tuple[str, list[Link], int]:
    """(the setting it's in, its links, its place there). 404 when it's gone, 403 for everyone's and no admin."""
    for key in (users.personal_key(LINKS), LINKS_ALL):
        links = _links(db, key)
        for i, x in enumerate(links):
            if x["id"] == link_id:
                if key == LINKS_ALL:
                    _admins_only()
                return key, links, i
    raise HTTPException(404, t("This link isn't there any more"))


def _admins_only() -> None:
    if not users.current().can_manage:
        raise HTTPException(403, "Only an admin can change the links everyone has")


@router.post("/links")
def add_link(body: NewLink, db: Session = Depends(get_db)) -> dict:
    if body.everyone:
        _admins_only()
    key = LINKS_ALL if body.everyone else users.personal_key(LINKS)
    links = _links(db, key)
    if len(links) >= MAX_LINKS:
        raise HTTPException(400, t("At most {n} links", n=MAX_LINKS))
    try:
        link = clean_link(f"link-{secrets.token_hex(4)}", body.name, body.url, body.icon)
    except MenuError as e:
        raise HTTPException(400, str(e)) from None
    return _save(db, key, [*links, link])


@router.patch("/links/{link_id}")
def change_link(link_id: str, body: LinkPatch, db: Session = Depends(get_db)) -> dict:
    key, links, i = _list_with(db, link_id)
    new = {**links[i], **body.model_dump(exclude_none=True)}
    try:
        links[i] = clean_link(link_id, new["name"], new["url"], new["icon"])
    except MenuError as e:
        raise HTTPException(400, str(e)) from None
    return _save(db, key, links)


@router.delete("/links/{link_id}")
def delete_link(link_id: str, db: Session = Depends(get_db)) -> dict:
    key, links, i = _list_with(db, link_id)
    return _save(db, key, [*links[:i], *links[i + 1 :]])
