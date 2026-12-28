"""People's own rows on the Home page (issue #605): a name for a library filter, e.g. "Unread horror".

Each person has their own list, the `home_rows` setting (user:<id>:home_rows with accounts, app/users.py):
[{"id": "own-1a2b3c4d", "name": "Unread horror", "query": "genre=Horror&read=unread"}]. Nobody starts with the
owner's rows: a name or a library in them could tell what that person may not see. The query is the library
page's: its filters and sort (the library-query plugin's parameters) and what plugins add to every list, if they
let a row keep it (Plugin.list_params, e.g. the libraries plugin's shelf=3).

A row is filled with the library's own query (library_query() in app/api/series.py), so it shows what "See all"
opens. One that can't be filled any more (its library or the plugin behind a filter is gone) raises RowError:
Home leaves it out, and Settings → Display says why. app/api/home.py puts the rows between the others.
"""

import logging
import secrets
from collections.abc import Iterable
from typing import Any, TypedDict
from urllib.parse import parse_qsl, urlencode

from fastapi import HTTPException, Request
from sqlalchemy.orm import Query, Session

from app import users
from app.api.cards import library_cards
from app.api.common import title_lang
from app.api.series import library_query, library_schema
from app.db import get_setting, set_setting
from app.i18n import t
from app.models import Series
from app.plugins import Context, manager as plugins

log = logging.getLogger("mangavibe.plugins")

KEY = "home_rows"
MAX_ROWS = 20  # per person: Home asks for all of them at once
MAX_NAME = 60
MAX_QUERY = 4000


class Row(TypedDict):
    id: str
    name: str
    query: str


class RowError(Exception):
    """The row can't be shown or saved; the text is for people."""


def saved(db: Session) -> list[Row]:
    """This person's rows, oldest first. Anything else in the setting is passed over."""
    found = get_setting(db, users.personal_key(KEY), [])
    return [
        Row(id=x["id"], name=x["name"], query=x["query"])
        for x in (found if isinstance(found, list) else [])
        if isinstance(x, dict) and all(isinstance(x.get(k), str) for k in Row.__annotations__)
    ][:MAX_ROWS]


def save(db: Session, rows: list[Row]) -> None:
    set_setting(db, users.personal_key(KEY), rows)
    db.commit()


def clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name:
        raise RowError(t("Give the row a name"))
    if len(name) > MAX_NAME:
        raise RowError(t("A row's name has at most {n} characters", n=MAX_NAME))
    return name


class Filler:
    """Fills rows for one request: what the library can be filtered by is looked up once for all of them."""

    def __init__(self, db: Session, request: Request) -> None:
        self.db = db
        self.request = request
        self.shared: dict[str, Any] = {}  # ListQuery.shared: what the filters of several rows work out once
        try:
            schema = library_schema(db)
        except Exception:  # the library doesn't work then, but Home still does, without these rows
            db.rollback()
            log.exception("What the library can be filtered by couldn't be looked up")
            schema = {"params": [], "sorts": []}
        self.known = {*schema["params"], "sort", "order"}
        self.shuffles = {s["key"] for s in schema["sorts"] if s.get("shuffle")}
        self.scopes = {k: p for p in plugins.enabled() for k in p.list_params if k not in self.known}

    def label(self, key: str, value: str) -> str:
        """What a plugin's list parameter stands for (shelf=3: "Comics"). RowError when it can't be shown."""
        plugin = self.scopes[key]
        try:
            return str(plugin.list_param(Context(plugin, self.db), self.request, key, value) or "")
        except ValueError as e:
            raise RowError(str(e)) from None
        except Exception:
            self.db.rollback()
            log.exception("Plugin %s failed in list_param(%r)", plugin.id, key)
            raise RowError(t("A plugin failed; the app's log says why")) from None

    def clean(self, query: str) -> str:
        """The part of a library address's query a row keeps: not the page, the shuffle's seed or anything
        nobody reads. RowError when nothing is left or it can't be shown."""
        kept = [
            (k, v)
            for k, v in parse_qsl(query.lstrip("?"))
            if k in self.known or (k in self.scopes and self.label(k, v))
        ]
        out = urlencode(kept)
        if not kept:
            raise RowError(t("Pick some filters or a sort first"))
        if len(out) > MAX_QUERY:
            raise RowError(t("These are too many filters for one row"))
        self.query(out)  # e.g. a number that isn't one is refused now, not later on Home
        return out

    def labels(self, query: str) -> list[str]:
        """The plugins' part of a row in words, e.g. ["Comics"]; the page words the filters itself."""
        return [x for k, v in parse_qsl(query) if k in self.scopes and (x := self.label(k, v))]

    def query(self, query: str, seed: dict[str, str] | None = None) -> Query[Series]:
        """The library's query for a row, as if the library page asked with it. RowError when it can't be."""
        for k, v in parse_qsl(query):
            if k in self.scopes:
                self.label(k, v)
            elif k not in self.known:
                raise RowError(
                    t("Its filter “{filter}” isn't there any more: the plugin behind it is off or gone", filter=k)
                )
        # the person's time zone, for the filters by day: Home sends it as the library page does
        tz = self.request.query_params.get("tz")
        asked = f"{query}&{urlencode({**(seed or {}), **({'tz': tz} if tz else {})})}"
        try:
            asking = Request({**self.request.scope, "query_string": asked.encode()})
            return library_query(self.db, asking, shared=self.shared, place="home")[0]
        except HTTPException as e:
            # with more than a text (e.g. which library is locked), the text is its message
            detail: Any = e.detail
            raise RowError(str(detail.get("message") if isinstance(detail, dict) else detail)) from None
        except Exception:
            self.db.rollback()
            log.exception("The Home row with %r failed", query)
            raise RowError(t("Its filters failed; the app's log says why")) from None

    def problem(self, row: Row) -> str:
        """Why the row can't be shown now, "" when it can."""
        try:
            self.query(row["query"])
        except RowError as e:
            return str(e)
        return ""

    def see_all(self, query: str, seed: dict[str, str]) -> str:
        """The library's address for a row. It also says what the row isn't limited to (shelf=, nothing), or the
        library would keep showing only the one picked there before."""
        pairs = parse_qsl(query)
        given = dict(pairs)
        # the plugins' parameters last, as the page puts them after its filters
        scopes = [(k, given.get(k, "")) for k in self.scopes]
        return "#/library?" + urlencode([*((k, v) for k, v in pairs if k not in self.scopes), *seed.items(), *scopes])

    def fill(self, rows: Iterable[Row], limit: int) -> dict[str, dict[str, Any]]:
        """{row id: {"items": cards, "see_all": address}} of the rows with something in them. The cards of all
        rows are made together, so many rows cost little more than one."""
        found: dict[str, tuple[list[int], str]] = {}
        for row in rows:
            # a new seed each time when its sort shuffles, so the row is different and "See all" opens the
            # same order
            sort = dict(parse_qsl(row["query"])).get("sort")
            seed = {"seed": str(secrets.randbelow(2**31))} if sort in self.shuffles else {}
            try:
                q = self.query(row["query"], seed)
                ids = [sid for (sid,) in q.with_entities(Series.id).limit(limit)]
            except RowError:
                continue
            except Exception:  # the SQL of a plugin's filter
                self.db.rollback()
                log.exception("The Home row with %r failed", row["query"])
                continue
            if ids:
                found[row["id"]] = (ids, self.see_all(row["query"], seed))
        wanted = {sid for ids, _ in found.values() for sid in ids}
        series = self.db.query(Series).filter(Series.id.in_(wanted)).all() if wanted else []
        cards = {c["id"]: c for c in library_cards(self.db, series, title_lang(self.db))} if series else {}
        return {
            rid: {"items": [cards[i] for i in ids if i in cards], "see_all": see_all}
            for rid, (ids, see_all) in found.items()
        }
