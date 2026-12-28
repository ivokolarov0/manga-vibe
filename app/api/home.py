"""The Home page (issue #291): rows of what's new, each a carousel of the newest 10.

The app's own rows are Continue reading, Recently added and Recently updated (CORE). Plugins add rows of their
own with `home_sections` and home_section() (Plugin API 30), e.g. the libraries plugin's Libraries row. The
page (the view:home plugin's, built in: app/plugins/builtin/home_page) asks GET /api/home once for every row
it shows, not once per row.

Home is always the first page (#/; the library is #/library). Each person picks, in Settings → Display, the
rows' order and which are hidden (`home_layout`: {"order": [ids], "hidden": [ids]}), a personal setting.
A row's id is its key for the app's own, "<plugin id>:<key>" for a plugin's, "own-…" for one the person made
from a library filter (issue #605, app/api/home_rows.py): those are theirs to rename, change and remove here.
"""

import logging
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api import home_rows
from app.api.cards import library_cards
from app.api.common import Route, title_lang
from app.api.filters import visible_series
from app.db import get_db
from app.i18n import N_, t
from app.models import Series
from app.plugins import Context, HomeSection, Plugin, implements, manager as plugins

router = APIRouter(prefix="/api", route_class=Route)
log = logging.getLogger("mangavibe.plugins")

LIMIT = 10  # cards per row
MOST_ASKED = 2000  # a plugin's row isn't asked for more series than about this, when it's off for a library (#649)

CORE = [
    HomeSection("continue", N_("Continue reading"), see_all="#/continue", order=20),
    HomeSection("added", N_("Recently added"), see_all="#/library?sort=added", order=30),
    HomeSection("updated", N_("Recently updated"), see_all="#/library?sort=updated", order=40),
]
KINDS = ("series", "tiles")
SHAPES = ("poster", "wide")  # how a tiles row's cards look: as tall as a series card, or 16:9 with the title on it
TILE_KEYS = ("id", "title", "subtitle", "image", "href", "icon")


@dataclass
class OwnSection(HomeSection):
    """A row the person made: its title is their text, never translated."""

    row: home_rows.Row | None = None


def all_sections() -> list[tuple[str, Plugin | None, HomeSection]]:
    """[(id, plugin or None, section)] of every row there is, in the default order: by each row's `order`
    (the libraries first, then the app's own, then the plugins' that say nothing)."""
    out: list[tuple[str, Plugin | None, HomeSection]] = [(s.key, None, s) for s in CORE]
    seen = {s.key for s in CORE}
    for p in plugins.enabled():
        for s in getattr(p, "home_sections", None) or []:
            sid = f"{p.id}:{getattr(s, 'key', '')}"
            # a row that's made wrong (or twice) is left out and logged; it never takes Home down
            if (
                not (
                    isinstance(s, HomeSection)
                    and s.kind in KINDS
                    and s.key
                    and isinstance(s.key, str)
                    and isinstance(s.title, str)
                    and s.title
                    and isinstance(s.see_all, str)
                    and s.shape in SHAPES
                    and isinstance(s.order, int)
                )
                or sid in seen
            ):
                log.error("Plugin %s: its Home row %r is left out (made wrong, or there twice)", p.id, s)
                continue
            seen.add(sid)
            out.append((sid, p, s))
    return sorted(out, key=lambda x: x[2].order)  # stable: the same order keeps the plugins' order


def clean_layout(value: Any) -> dict:
    """A saved home_layout as {"order": [ids], "hidden": [ids]}; anything else in it is dropped."""
    value = value if isinstance(value, dict) else {}

    def ids(key: str) -> list[str]:
        found = value.get(key)
        return (
            list(dict.fromkeys(x for x in found if isinstance(x, str) and 0 < len(x) <= 120))[:200]
            if isinstance(found, list)
            else []
        )

    return {"order": ids("order"), "hidden": ids("hidden")}


def ordered(db: Session) -> list[tuple[str, Plugin | None, HomeSection, bool]]:
    """[(id, plugin, section, hidden)] in this person's order: the ones they put in order first, then the
    rest (e.g. a plugin's switched on since) in the default order, their own new ones last."""
    from app.api.system import personal_setting

    layout = clean_layout(personal_setting(db, "home_layout"))
    rank = {sid: i for i, sid in enumerate(layout["order"])}
    own = [(r["id"], None, OwnSection(r["id"], r["name"], row=r)) for r in home_rows.saved(db)]
    found = sorted(enumerate([*all_sections(), *own]), key=lambda x: (rank.get(x[1][0], len(rank)), x[0]))
    hidden = set(layout["hidden"])
    return [(sid, p, s, sid in hidden) for _, (sid, p, s) in found]


def section_info(sid: str, plugin: Plugin | None, s: HomeSection) -> dict:
    """What the page and Settings get of a row. layout: how its series cards are drawn (the card view's
    "continue", with the book and page to go on with, or "library")."""
    return {
        "id": sid,
        "plugin": plugin.id if plugin else None,
        "title": s.title if isinstance(s, OwnSection) else t(s.title),
        "kind": s.kind,
        "layout": "continue" if sid == "continue" else "library",
        "shape": s.shape,
        "see_all": s.see_all if s.see_all.startswith("#/") else "",
    }


def series_cards(db: Session, request: Request, rows: Iterable[Any]) -> list[dict]:
    """The library's cards for these series, in their order, leaving out what this request may not see."""
    ids = list(dict.fromkeys(s.id for s in rows if s is not None and getattr(s, "id", None)))[:LIMIT]
    if not ids:
        return []
    found = {
        s.id: s
        for s in db.query(Series).filter(
            Series.id.in_(ids), Series.missing_since.is_(None), *visible_series(db, request, "home")
        )
    }
    return library_cards(db, [found[i] for i in ids if i in found], title_lang(db))


def core_items(db: Session, request: Request, key: str) -> list[dict]:
    if key == "continue":
        from app.api.series import continue_cards

        return continue_cards(db, request, LIMIT)
    q = db.query(Series).filter(Series.missing_since.is_(None), *visible_series(db, request, "home"))
    if key == "added":
        q = q.order_by(Series.added_at.desc(), Series.id.desc())
    else:  # updated: new books after it was added (the scanner's books_added_at), the last first
        q = q.filter(Series.books_added_at.is_not(None)).order_by(Series.books_added_at.desc(), Series.id.desc())
    return series_cards(db, request, q.limit(LIMIT).all())


def tiles(found: Iterable[Any] | None) -> list[dict]:
    """A plugin's tiles, with only the keys the page draws, as text. One without a title or an id (the page
    tells the tiles apart by it), or with an id seen before, is left out."""
    out: list[dict] = []
    ids: set[str] = set()
    for x in list(found or []):
        if not isinstance(x, dict) or not x.get("title") or x.get("id") in (None, "") or str(x["id"]) in ids:
            continue
        ids.add(str(x["id"]))
        out.append({k: "" if x.get(k) is None else str(x[k]) for k in TILE_KEYS})
        if len(out) >= LIMIT:
            break
    return out


def _kept_out(db: Session, request: Request, rows: Iterable[Any]) -> set[int]:
    """The ids of these series that stay out of Home (place_filter(), e.g. a library's; #636). No query while
    nothing does."""
    conds = plugins.place_conditions(db, request, "home")
    ids = {i for x in rows if (i := getattr(x, "id", None))} if conds else set()
    return ids - {i for (i,) in db.query(Series.id).filter(Series.id.in_(ids), *conds)} if ids else set()


def items_of(db: Session, request: Request, plugin: Plugin | None, s: HomeSection) -> list[dict]:
    """The row's cards. A plugin's that fails is logged and its row left out: Home still shows."""
    if plugin is None:
        return core_items(db, request, s.key)
    if not implements(plugin, "home_section"):
        return []
    try:
        if s.kind != "series":
            return tiles(plugin.home_section(Context(plugin, db), request, s.key, LIMIT))
        limit = LIMIT
        while True:
            rows = [x for x in plugin.home_section(Context(plugin, db), request, s.key, limit) or [] if x is not None]
            off = plugins.off_for(db, [getattr(x, "id", None) for x in rows])  # the libraries it's off for (#649)
            out = _kept_out(db, request, rows)
            on = [
                x for x in rows if plugin.id not in off.get(getattr(x, "id", 0), ()) and getattr(x, "id", 0) not in out
            ]
            # too few left, and it has more: ask for more, so another library's fill the row
            if len(on) == len(rows) or len(on) >= LIMIT or len(rows) < limit or limit >= MOST_ASKED:
                return series_cards(db, request, on)
            limit *= 4
    except Exception:
        db.rollback()
        log.exception("Plugin %s failed in home_section(%r)", plugin.id, s.key)
        return []


@router.get("/home")
def home(request: Request, db: Session = Depends(get_db)) -> dict:
    """Every row this person shows on Home, in their order, with up to LIMIT cards each, of the series the
    request may see (e.g. not a locked library's). Rows with nothing in them are left out. all_hidden: the
    person hid every row (Settings → Display), so an empty Home says so instead of "no series"."""
    out: list[dict] = []
    rows = ordered(db)
    mine = [s.row for _, _, s, hidden in rows if isinstance(s, OwnSection) and s.row and not hidden]
    own = home_rows.Filler(db, request).fill(mine, LIMIT) if mine else {}
    for sid, plugin, s, hidden in rows:
        if hidden:
            continue
        if isinstance(s, OwnSection):
            if sid in own:
                out.append({**section_info(sid, plugin, s), **own[sid]})
            continue
        items = items_of(db, request, plugin, s)
        if items:
            out.append({**section_info(sid, plugin, s), "items": items})
    return {"sections": out, "all_hidden": bool(rows) and all(hidden for *_, hidden in rows)}


@router.get("/home/sections")
def home_sections(request: Request, db: Session = Depends(get_db)) -> list[dict]:
    """Every row there is, in this person's order, and whether they hid it (Settings → Display). One they made
    also has `own`: own_info()."""
    rows = ordered(db)
    filler = home_rows.Filler(db, request) if any(isinstance(s, OwnSection) for _, _, s, _ in rows) else None
    return [
        {
            **section_info(sid, plugin, s),
            "hidden": hidden,
            **({"own": own_info(filler, s.row)} if filler and isinstance(s, OwnSection) and s.row else {}),
        }
        for sid, plugin, s, hidden in rows
    ]


# --- a person's own rows (issue #605) ---------------------------------------------------------------


def own_info(filler: home_rows.Filler, row: home_rows.Row) -> dict:
    """What Settings shows of an own row: its query, the library's address with it, what plugins limit it to in
    words (e.g. a library's name; the page words the filters itself) and why it can't be shown, "" if it can."""
    problem = filler.problem(row)
    return {
        "query": row["query"],
        "edit": filler.see_all(row["query"], {}),
        "labels": [] if problem else filler.labels(row["query"]),
        "problem": problem,
    }


class NewRow(BaseModel):
    name: str
    query: str  # the library page's, e.g. "genre=Horror&read=unread&shelf=3"


class RowPatch(BaseModel):
    name: str | None = None
    query: str | None = None


def _answer(db: Session, request: Request, row: home_rows.Row) -> dict:
    return {"id": row["id"], "title": row["name"], "own": own_info(home_rows.Filler(db, request), row)}


def _own_row(rows: list[home_rows.Row], row_id: str) -> home_rows.Row:
    found = next((r for r in rows if r["id"] == row_id), None)
    if found is None:
        raise HTTPException(404, t("This row isn't there any more"))
    return found


@router.post("/home/rows")
def add_row(body: NewRow, request: Request, db: Session = Depends(get_db)) -> dict:
    """A row of this person's own from a library filter. It comes last; Settings → Display moves it."""
    rows = home_rows.saved(db)
    if len(rows) >= home_rows.MAX_ROWS:
        raise HTTPException(400, t("At most {n} rows of your own", n=home_rows.MAX_ROWS))
    try:
        row = home_rows.Row(
            id=f"own-{secrets.token_hex(4)}",
            name=home_rows.clean_name(body.name),
            query=home_rows.Filler(db, request).clean(body.query),
        )
    except home_rows.RowError as e:
        raise HTTPException(400, str(e)) from None
    home_rows.save(db, [*rows, row])
    return _answer(db, request, row)


@router.patch("/home/rows/{row_id}")
def change_row(row_id: str, body: RowPatch, request: Request, db: Session = Depends(get_db)) -> dict:
    """Another name and/or other filters; it stays where it is."""
    rows = home_rows.saved(db)
    row = _own_row(rows, row_id)
    try:
        if body.name is not None:
            row["name"] = home_rows.clean_name(body.name)
        if body.query is not None:
            row["query"] = home_rows.Filler(db, request).clean(body.query)
    except home_rows.RowError as e:
        raise HTTPException(400, str(e)) from None
    home_rows.save(db, rows)
    return _answer(db, request, row)


@router.delete("/home/rows/{row_id}")
def delete_row(row_id: str, db: Session = Depends(get_db)) -> dict:
    rows = home_rows.saved(db)
    row = _own_row(rows, row_id)
    home_rows.save(db, [r for r in rows if r is not row])
    return {"ok": True}
