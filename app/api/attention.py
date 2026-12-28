"""Needs attention: lists of things in the library worth a look, each a plugin's (the shared
`attention:list` job, Plugin API 21, issue #219). The app's own (unreadable files, missing metadata,
duplicates...) are the built-in "Needs attention" plugin's (app/plugins/builtin/attention_lists).

A plugin doing the job gives:
- `attention_lists`: [{key, label, help, alert, view}]. alert: its rows count towards the badge on Settings.
  view: its template, templates/attention/<view>.html in the plugin (else a plain list).
- `attention_rows(ctx, key, request)`: the rows of one list, of the series the request may see. Each row a
  dict; `key` (a string like "err:12") lets the owner ignore it, `series` sorts it, `series_id` (or `series_ids`)
  says which library's tab it's under.
- optionally `attention_count(ctx, key, request, ignored)`: the badge's share, cheaper than the rows.
- optionally `attention_index(ctx, key, request)` and `attention_details(ctx, key, request, rows)` (Plugin API
  111, issue #647): every row in short, then one page's rows in full. Without them the core cuts the whole
  list into pages.

The core keeps what's the same for every list: ignoring a row (a false alarm) and "Show ignored" (the
row keys in the `attention_ignored` setting), the counts, the pages, and the frame in Settings.
"""

import logging
import re
from collections.abc import Iterable, Sequence
from itertools import groupby

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.common import Route
from app.api.filters import visible_series
from app.contracts import AttentionCounter, AttentionList, AttentionPager
from app.db import get_db, get_setting, set_setting
from app.i18n import t
from app.models import Series
from app.plugins import Context, Plugin, manager as plugins
from app.users import manage

router = APIRouter(prefix="/api", route_class=Route)
log = logging.getLogger("mangavibe.plugins")
JOB = "attention:list"
KEY_RE = re.compile(r"^[a-z0-9-]{1,30}:[0-9a-z:._-]{1,80}$")
LIST_KEY_RE = re.compile(r"^[a-z0-9_-]{1,40}$")
RESERVED = {"count", "lists", "ignored_counts"}  # names in GET /api/attention's answer
MAX_IGNORED = 5000
PAGE_ROWS = 50


def attention_lists(running: Iterable[Plugin] | None = None) -> list[tuple[Plugin, dict]]:
    """[(plugin, list)] of the plugins doing the job, in their order. A list key another plugin has
    already, or that isn't a plain name, is left out (and logged)."""
    out: list[tuple[Plugin, dict]] = []
    seen: set[str] = set()
    for p in running if running is not None else plugins.providers_of(JOB):
        for spec in getattr(p, "attention_lists", None) or []:
            key = spec.get("key", "")
            if not LIST_KEY_RE.match(key) or key in RESERVED or key in seen:
                log.warning("Plugin %s: attention list %r left out (not a plain name, or taken)", p.id, key)
                continue
            seen.add(key)
            out.append((p, {"label": key, "help": "", "alert": False, "view": "", **spec, "plugin": p.id}))
    return out


def _rows(p: Plugin, spec: dict, db: Session, request: Request) -> list[dict]:
    """One list's rows, or [] when the plugin fails (logged): one broken list doesn't take the others."""
    try:
        if not isinstance(p, AttentionList):
            raise TypeError("it lists attention_lists but has no attention_rows()")
        return list(p.attention_rows(Context(p, db), spec["key"], request) or [])
    except HTTPException:
        raise
    except Exception:
        log.exception("Plugin %s failed in its %s list", p.id, spec["key"])
        return []


def attention_index(p: Plugin, spec: dict, db: Session, request: Request) -> list[dict]:
    """One list's rows in short (at least their key and series), or in full from a plugin that has no index."""
    if not isinstance(p, AttentionPager):
        return _rows(p, spec, db, request)
    try:
        return list(p.attention_index(Context(p, db), spec["key"], request) or [])
    except HTTPException:
        raise
    except Exception:
        log.exception("Plugin %s failed in its %s list", p.id, spec["key"])
        return []


def _details(p: Plugin, spec: dict, db: Session, request: Request, rows: list[dict]) -> list[dict] | None:
    """These rows of attention_index() in full; None when the plugin fails (logged)."""
    if not rows or not isinstance(p, AttentionPager):
        return rows
    try:
        return list(p.attention_details(Context(p, db), spec["key"], request, rows) or [])
    except HTTPException:
        raise
    except Exception:
        log.exception("Plugin %s failed in its %s list", p.id, spec["key"])
        return None


def _ignored(db: Session) -> set[str]:
    return set(get_setting(db, "attention_ignored", []) or [])


def _info(spec: dict) -> dict:
    return {k: spec[k] for k in ("key", "label", "help", "alert", "plugin")}


def _order(row: dict) -> tuple[str, str, str]:
    """By series, and one series' rows together even when another has the same name."""
    return (str(row.get("series", "")).lower(), str(row.get("series_id") or ""), str(row.get("key", "")))


def pages_of(rows: list[dict], size: int) -> list[list[dict]]:
    """The rows in pages of about `size`: a series' rows are never split over two, so a page is shorter when the
    next series doesn't fit, and longer when one series has more than `size`. Rows without a series_id stand
    alone."""
    out: list[list[dict]] = []
    # id(row): a row of its own; the rows are all alive in the list, so no two have the same one
    for _, group in groupby(
        sorted(rows, key=_order), key=lambda r: ("s", r.get("series_id")) if r.get("series_id") else ("r", id(r))
    ):
        together = list(group)
        if out and len(out[-1]) + len(together) <= size:
            out[-1].extend(together)
        else:
            out.append(together)
    return out


# admins only, like the page: the rows say where the files are
@router.get("/attention", dependencies=[manage])
def attention(
    request: Request,
    ignored: bool = False,
    counts: bool = False,
    only: str = Query("", alias="list", max_length=40),
    page: int = Query(1, ge=1),
    size: int = Query(PAGE_ROWS, ge=1, le=200),
    part: str = Query("", max_length=40),
    db: Session = Depends(get_db),
) -> dict:
    """Every list's rows, of the series the request may see (e.g. one library, never a locked one): the
    list key -> its rows. With ignored=true, ignored rows are included (marked "ignored": true).
    `lists` describes them, `count` is the badge, `ignored_counts` how many each list hides.
    With counts=true no rows, but `counts`: how many each list has, without the ignored ones. With
    list=<key> that too, and one page of that list (issue #647): `rows`, `page` (the last one when the page
    asked for is past the end), `pages` and `total`; and `error`, why, when its rows couldn't be made.
    Both have `parts` too when a plugin splits the page (Plugin.attention_part(), e.g. in libraries; issue #634):
    each part with rows -> its own `count`, `counts` and `ignored_counts` (without the lists it has no rows in).
    `parts_by` is that plugin's id. part=<one of them> gives only its rows; the other numbers stay everything's. It's
    refused without counts or list: that answer has everything."""
    if counts or only:
        return _paged(request, db, only, page, size, ignored, part)
    if part:
        raise HTTPException(400, "part needs list or counts")
    skip = _ignored(db)
    out: dict = {}
    hidden: dict[str, int] = {}
    lists: list[dict] = []
    for p, spec in attention_lists():
        key = spec["key"]
        rows = _rows(p, spec, db, request)
        for row in rows:
            row["ignored"] = row.get("key") in skip
        hidden[key] = sum(1 for r in rows if r["ignored"])
        shown = rows if ignored else [r for r in rows if not r["ignored"]]
        out[key] = sorted(shown, key=lambda x: (str(x.get("series", "")).lower(), str(x.get("key", ""))))
        lists.append(_info(spec))
    out["count"] = sum(sum(1 for r in out[x["key"]] if not r["ignored"]) for x in lists if x["alert"])
    out["ignored_counts"] = hidden
    out["lists"] = lists
    return out


def _parts_of_series(request: Request, db: Session) -> tuple[str, dict[int, str]]:
    """(the plugin that splits the page, {series id: the part it's in}), of the series this request may see;
    ("", {}) when nothing splits it."""
    split = plugins.attention_part(db)
    if split is None:
        return "", {}
    by, column = split
    found = db.query(Series.id, column).filter(*visible_series(db, request))
    return by, {sid: str(part) for sid, part in found if part is not None}


def _parts_of_row(row: dict, part_of: dict[int, str]) -> set[str]:
    """The parts a row is in: its series', or with several (`series_ids`) each one's."""
    ids = row.get("series_ids") or [row.get("series_id")]
    return {part_of[sid] for sid in ids if sid in part_of}


def _paged(request: Request, db: Session, only: str, page: int, size: int, ignored: bool, part: str) -> dict:
    lists = attention_lists()
    if only and only not in {spec["key"] for _, spec in lists}:
        raise HTTPException(404, "There's no such list")
    skip = _ignored(db)
    split_by, part_of = _parts_of_series(request, db)
    parts: dict[str, dict] = {}
    counts: dict[str, int] = {}
    hidden: dict[str, int] = {}
    opened: dict = {}
    for p, spec in lists:
        key = spec["key"]
        rows = attention_index(p, spec, db, request)
        kept = [r for r in rows if r.get("key") not in skip]
        counts[key], hidden[key] = len(kept), len(rows) - len(kept)
        for row in rows:
            for x in _parts_of_row(row, part_of):
                one = parts.setdefault(x, {"count": 0, "counts": {}, "ignored_counts": {}})
                hides = row.get("key") in skip
                its = one["ignored_counts" if hides else "counts"]
                its[key] = its.get(key, 0) + 1
                one["count"] += bool(spec["alert"] and not hides)
        if key != only:
            continue
        shown = rows if ignored else kept
        if part and split_by:
            shown = [r for r in shown if part in _parts_of_row(r, part_of)]
        pages = pages_of(shown, size)
        page = min(page, max(1, len(pages)))
        full = _details(p, spec, db, request, pages[page - 1]) if pages else []
        failed, full = full is None, full or []
        for row in full:
            row["ignored"] = row.get("key") in skip
        opened = {
            "list": key,
            "page": page,
            "pages": max(1, len(pages)),
            "total": len(shown),
            "rows": sorted(full, key=_order),
        }
        if failed:  # not an error for the whole answer: the other lists' counts are fine
            opened["error"] = t("This list couldn't be loaded. The log says why.")
    return {
        "count": sum(counts[spec["key"]] for _, spec in lists if spec["alert"]),
        "counts": counts,
        "ignored_counts": hidden,
        "lists": [_info(spec) for _, spec in lists],
        **({"parts": parts, "parts_by": split_by} if split_by else {}),
        **opened,
    }


@router.get("/attention/count", dependencies=[manage])
def attention_count(request: Request, db: Session = Depends(get_db)) -> dict:
    """Just the badge number (the alert lists' rows not ignored), from each plugin's attention_count()
    when it has one, so polling it every minute stays cheap on a big library."""
    skip, total = _ignored(db), 0
    for p, spec in attention_lists():
        if not spec["alert"]:
            continue
        if isinstance(p, AttentionCounter):
            try:
                total += int(p.attention_count(Context(p, db), spec["key"], request, skip))
                continue
            except HTTPException:
                raise
            except Exception:
                log.exception("Plugin %s failed counting its %s list", p.id, spec["key"])
        total += sum(1 for r in attention_index(p, spec, db, request) if r.get("key") not in skip)
    return {"count": total}


class IgnoreBody(BaseModel):
    key: str = Field("", max_length=120)
    keys: Sequence[str] = Field([], max_length=MAX_IGNORED)  # several at once (a series' files), instead of `key`
    ignore: bool = True
    list: str = Field("", max_length=40)  # the list it's in: only that one is looked at (else all)


@router.post("/attention/ignore", dependencies=[manage])
def ignore_row(body: IgnoreBody, request: Request, db: Session = Depends(get_db)) -> dict:
    """Hide one row as a false alarm (or bring it back with ignore=false), or several with `keys`. Only a row
    this request can see in a list (so not one about a series in a locked library): the row is looked up, not
    guessed from its key. Of several, the ones that aren't there (any more) are skipped."""
    asked = set(body.keys or [body.key])
    if not all(KEY_RE.match(k) for k in asked):
        raise HTTPException(400, "Unknown row")
    found: set[str] = set()
    for p, spec in attention_lists():
        if body.list and spec["key"] != body.list:
            continue
        found |= asked & {str(r.get("key")) for r in attention_index(p, spec, db, request)}
        if found == asked:
            break
    if not found:  # restoring too: it's done from "Show ignored", where the row shows
        raise HTTPException(403, "Not a row you can see")
    keys = _ignored(db)
    keys = keys | found if body.ignore else keys - found
    if len(keys) > MAX_IGNORED:
        raise HTTPException(400, "Too many ignored rows")
    set_setting(db, "attention_ignored", sorted(keys))
    db.commit()
    return {"ok": True}
