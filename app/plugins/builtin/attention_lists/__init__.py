"""Needs attention (built-in plugin, issue #219): the app's own lists, doing the shared `attention:list` job.

Files that can't be opened, books no reader can show, series with no confident match, series matched to the
same entry, duplicate chapters and missing chapters. Each row has a `key`; ignoring one (a false alarm) is
the core's (app/api/attention.py), so these keys must stay as they are: err:<book id>,
dup:<series id>:<chapter or volume>, gap:<series id>, same:<series ids>. Matches have no key: a failed
match is fixed, not ignored.

The rows' markup is templates/attention/*.html (in Settings' attention component). Other plugins add lists
the same way: attention_lists, attention_rows(), and a template of their own or the plain one.
"""

import hashlib

from collections.abc import Collection, Iterable
from itertools import batched
from typing import Any
from urllib.parse import quote

from fastapi import Request
from sqlalchemy import ColumnElement, Subquery, and_, func
from sqlalchemy.orm import Session, load_only

from app.plugins import Context, Plugin, Screenshot
from app.plugins.sdk import (
    BOOK_FORMATS as SUPPORTED,
    ID_SITES,
    TEXT_BOOK,
    TEXT_EPUB,
    Book,
    Library,
    Series,
    SeriesExternalId,
    book_label,
    chapter_gaps,
    display_title,
    numberings,
    poster_version,
    series_lengths,
    title_lang,
    visible_series,
    N_,
    Nn_,
)

type SameGroup = tuple[str, list[int], list[tuple[str, str]]]  # (key, series ids, the (site, id)s they share)

IDS_AT_ONCE = 5000
TITLES = (Series.title_english, Series.title_romaji, Series.title_native, Series.folder_name)  # display_title()'s
NUMBERS = (  # duplicate_groups()'s
    Book.series_id,
    Book.duplicate_flag,
    Book.sort_index,
    Book.volume,
    Book.chapter,
    Book.chapter_end,
    Book.override_volume,
    Book.override_chapter,
    Book.override_chapter_end,
)
NO_READER = N_(
    "A text book (a light novel). Add a reader for text books in "
    "Settings → Plugins to read it (e.g. Light novel reader)."
)


def _site_order(site: str) -> tuple[int, str]:
    return (ID_SITES.index(site), "") if site in ID_SITES else (len(ID_SITES), site)


def same_match_groups(rows: Iterable[tuple[int, dict]]) -> list[SameGroup]:
    """Series that share an id on another site (AniList, MAL, MangaUpdates, MangaBaka...).
    rows: [(series id, {site: id})]. Returns [(key, [series ids], [(site, id)])],
    where series linked through different IDs (A~B by AniList, B~C by MAL) end up in one group."""
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    by_id: dict[tuple[str, str], list[int]] = {}
    for sid, ids in rows:
        for f, v in ids.items():
            if v not in (None, ""):
                by_id.setdefault((f, str(v)), []).append(sid)
    for sids in by_id.values():
        for other in sids[1:]:
            parent[find(other)] = find(sids[0])
    groups: dict[int, tuple[set[int], list[tuple[str, str]]]] = {}
    for (f, v), sids in by_id.items():
        if len(sids) > 1:
            g = groups.setdefault(find(sids[0]), (set(), []))
            g[0].update(sids)
            g[1].append((f, v))
    out: list[SameGroup] = []
    for members, shared in groups.values():
        ids = sorted(members)
        part = "-".join(map(str, ids))
        if len(part) > 80:  # a big group: keep the key short (the ignore list checks the length)
            part = hashlib.sha1(part.encode()).hexdigest()
        out.append((f"same:{part}", ids, sorted(shared, key=lambda x: _site_order(x[0]))))
    return out


def _num(v: float | None) -> str:
    return "" if v is None else (str(int(v)) if float(v).is_integer() else str(v))


def duplicate_groups(books: Iterable[Book]) -> list[tuple[str, list[Book]]]:
    """Books with the same number, grouped: [(key part, [books])]."""
    groups: dict[str, list[Book]] = {}
    for b in sorted((b for b in books if b.duplicate_flag), key=lambda b: b.sort_index):
        if b.eff_chapter is not None:
            part = f"c{_num(b.eff_chapter)}-{_num(b.eff_chapter_end)}"
        else:
            part = f"v{_num(b.eff_volume)}"
        groups.setdefault(part, []).append(b)
    return list(groups.items())


def _book_info(b: Book) -> dict:
    return {
        "book_id": b.id,
        "file": b.file_name,
        "path": b.path,
        "label": book_label(b),
        "page_count": b.page_count,
        "file_size": b.file_size,
        "revision": b.revision,
        "thumbnail": f"/api/books/{b.id}/thumbnail?v={int(b.mtime)}",
        "hidden": b.hidden_by_owner,
    }


def _chunks[T](ids: Iterable[T]) -> Iterable[tuple[T, ...]]:
    """The ids in parts that fit in one IN (...): SQLite refuses a query with more than 32,766 values."""
    return batched(ids, IDS_AT_ONCE)


def _shared_ids(db: Session, shown: list) -> list[tuple[int, dict]]:
    """same_match_groups()'s rows: only the ids that more than one series has. A big library has tens of thousands of
    ids and a few shared ones, so SQLite looks for them (it also counts the series that aren't `shown`: the groups are
    made of the rest)."""
    shared = (
        db.query(SeriesExternalId.site, SeriesExternalId.value)
        .filter(SeriesExternalId.value != "")
        .group_by(SeriesExternalId.site, SeriesExternalId.value)
        .having(func.count() > 1)
        .subquery()
    )
    q = (
        db.query(SeriesExternalId.series_id, SeriesExternalId.site, SeriesExternalId.value)
        .join(shared, and_(shared.c.site == SeriesExternalId.site, shared.c.value == SeriesExternalId.value))
        .join(Series, Series.id == SeriesExternalId.series_id)
        .filter(Series.missing_since.is_(None), *shown)
    )
    rows: dict[int, dict] = {}
    for sid, site, value in q:
        rows.setdefault(sid, {})[site] = value
    return list(rows.items())


class Rows:
    """Works out one list for one request (what it may see: `shown`), in two steps (Plugin API 111, issue
    #647): index() finds every row, reading only ids, numbers and titles; details() loads the series and
    books in full for the few rows of a page. An index row has what details() needs to go on from it.
    titles=False: only to count the files or duplicates; their index rows have no name."""

    def __init__(self, db: Session, shown: list, titles: bool = True) -> None:
        self.db, self.shown, self.lang = db, shown, title_lang(db)
        self.titles = TITLES if titles else ()

    def index(self, key: str) -> list[dict]:
        if key in ("unreadable", "unsupported"):
            return self.files_index(key)
        return getattr(self, f"{key}_index")()

    def details(self, key: str, rows: Iterable[dict]) -> list[dict]:
        """The rows in full. One whose series or book has gone since the index is left out."""
        make = self.files if key in ("unreadable", "unsupported") else getattr(self, key)
        return [row for part in _chunks(rows) for row in make(part)]

    def live(self, *conditions: ColumnElement[bool]) -> Subquery:
        """The ids and titles of the series this request may see. A subquery, so a plugin's condition that
        looks at the books itself doesn't get mixed up with a query of books joined to it."""
        q = self.db.query(Series.id, *self.titles).filter(Series.missing_since.is_(None), *self.shown, *conditions)
        return q.subquery()

    def name(self, series: Any) -> str:  # a Series, or a row with its TITLES
        return display_title(series, self.lang) if self.titles else ""

    def names(self, ids: Iterable[int]) -> dict[int, str]:
        return {
            s.id: self.name(s)
            for part in _chunks(ids)
            for s in self.db.query(Series.id, *TITLES).filter(Series.id.in_(part))
        }

    def series(self, ids: Iterable[int]) -> dict[int, Series]:
        return {s.id: s for part in _chunks(ids) for s in self.db.query(Series).filter(Series.id.in_(part))}

    def files_index(self, kind: str) -> list[dict]:
        """unreadable: files that can't be opened. unsupported: formats not read yet, and text books (light
        novels) while no plugin has a reader for them."""
        from app.plugins import manager

        live = self.live()
        columns = [live.c[c.key] for c in self.titles]
        files = (
            self.db.query(Book.id, Book.series_id, Book.format, Book.error, *columns)
            .join(live, live.c.id == Book.series_id)
            .filter(Book.missing_since.is_(None))
        )
        out: dict[int, dict] = {}
        for b in files.filter(Book.error.is_not(None)):
            not_yet = b.format not in SUPPORTED or b.error.startswith(TEXT_EPUB)
            if ("unsupported" if not_yet else "unreadable") == kind:
                out[b.id] = {"key": f"err:{b.id}", "series_id": b.series_id, "series": self.name(b), "book_id": b.id}
        if kind == "unsupported" and not manager.reader_for(TEXT_BOOK):
            for b in files.filter(Book.format == TEXT_BOOK):
                row = {"key": f"err:{b.id}", "series_id": b.series_id, "series": self.name(b), "book_id": b.id}
                out.setdefault(b.id, {**row, "text_book": True})
        return list(out.values())

    def files(self, rows: Collection[dict]) -> list[dict]:
        books = {b.id: b for b in self.db.query(Book).filter(Book.id.in_([r["book_id"] for r in rows]))}
        return [
            {
                "key": r["key"],
                "series_id": r["series_id"],
                "series": r["series"],
                "book_id": b.id,
                "file": b.file_name,
                "path": b.path,
                "error": NO_READER if r.get("text_book") else b.error,
                "format": b.format,
            }
            for r in rows
            if (b := books.get(r["book_id"]))
        ]

    def duplicates_index(self) -> list[dict]:
        live = self.live()
        q = (
            self.db.query(Book, live.c.id, *[live.c[c.key] for c in self.titles])
            .join(live, live.c.id == Book.series_id)
            .filter(Book.duplicate_flag.is_(True), Book.missing_since.is_(None))
            .options(load_only(*NUMBERS))
        )
        flagged: dict[int, list[Book]] = {}
        names: dict[int, str] = {}
        for row in q:
            b = row[0]
            flagged.setdefault(b.series_id, []).append(b)
            if b.series_id not in names:
                names[b.series_id] = self.name(row)
        return [
            {
                "key": f"dup:{sid}:{part}",
                "series_id": sid,
                "series": names[sid],
                "book_ids": [b.id for b in group],
            }
            for sid, books in flagged.items()
            for part, group in duplicate_groups(books)
        ]

    def duplicates(self, rows: Collection[dict]) -> list[dict]:
        series = self.series({r["series_id"] for r in rows})
        books: dict[int, Book] = {}
        for part in _chunks(bid for r in rows for bid in r["book_ids"]):
            books.update({b.id: b for b in self.db.query(Book).filter(Book.id.in_(part))})
        out: list[dict] = []
        for r in rows:
            s, group = series.get(r["series_id"]), [books[bid] for bid in r["book_ids"] if bid in books]
            if s and group:
                out.append(
                    {
                        "key": r["key"],
                        "series_id": s.id,
                        "series": r["series"],
                        "cover": f"/api/series/{s.id}/poster?size=sm&v={poster_version(s)}",
                        "label": book_label(group[0]),
                        "files": [_book_info(b) for b in group],
                    }
                )
        return out

    def gaps_index(self) -> list[dict]:
        # one run of chapters has no gap: only the others are read (and those with no numbering stored yet)
        runs = func.coalesce(func.json_array_length(Series.numbering, "$.chapters"), 2)
        rows = (
            self.db.query(Series.id, Series.numbering)
            # a series marked complete by hand (omnibus editions) has no missing chapters to report
            .filter(Series.missing_since.is_(None), *self.shown, Series.collection_complete.is_not(True), runs > 1)
            .all()
        )
        found = {sid: g for sid, num in numberings(self.db, rows).items() if (g := chapter_gaps(num))}
        names = self.names(found)
        return [
            {
                "key": f"gap:{sid}",
                "series_id": sid,
                "series": names[sid],
                "gaps": [str(a + 1) if b - a == 2 else f"{a + 1}–{b - 1}" for a, b in g],
            }
            for sid, g in found.items()
            if sid in names
        ]

    def gaps(self, rows: Iterable[dict]) -> list[dict]:
        return list(rows)  # the index has it all

    def matches_index(self) -> list[dict]:
        live = self.live(Series.match_status == "failed")
        return [{"series_id": s.id, "series": self.name(s)} for s in self.db.query(live)]

    def matches(self, rows: Collection[dict]) -> list[dict]:
        ids = [r["series_id"] for r in rows]
        series = self.series(ids)
        lengths = series_lengths(self.db, series.values())
        out: list[dict] = []
        for r in rows:
            if not (s := series.get(r["series_id"])):
                continue
            out.append(
                {
                    "series_id": s.id,
                    "series": r["series"],
                    "folder": s.folder_name,
                    **lengths[s.id],
                    "cover": f"/api/series/{s.id}/poster?size=sm&v={poster_version(s)}",
                    "candidates": (s.match_candidates or [])[:3],
                }
            )
        return out

    def same_index(self) -> list[dict]:
        groups = same_match_groups(_shared_ids(self.db, self.shown))
        names = self.names({sid for _, sids, _ in groups for sid in sids})
        return [
            {
                "key": key,
                "series": min((names.get(sid, "") for sid in sids), key=str.lower),
                "series_ids": sids,
                "shared": [{"site": f, "id": v} for f, v in shared],
            }
            for key, sids, shared in groups
        ]

    def first_pages(self, ids: Iterable[int]) -> dict[int, dict]:
        """{series id: its first book's id and thumbnail}: what the copy here looks like, whatever its poster is.
        "readable": False for a text book (it has a cover) while no plugin has a reader for them."""
        from app.plugins import manager

        text_reader = manager.reader_for(TEXT_BOOK) is not None
        place = func.row_number().over(partition_by=Book.series_id, order_by=(Book.sort_index, Book.id))
        out: dict[int, dict] = {}
        for part in _chunks(ids):
            books = (
                self.db.query(Book.series_id, Book.id, Book.mtime, Book.format, Book.error, place.label("place"))
                .filter(Book.series_id.in_(part), Book.missing_since.is_(None), Book.hidden.is_(False))
                .filter(Book.thumbnail_path.is_not(None))
                .subquery()
            )
            for b in self.db.query(books).filter(books.c.place == 1):
                out[b.series_id] = {
                    "book_id": b.id,
                    "thumbnail": f"/api/books/{b.id}/thumbnail?v={int(b.mtime)}",
                    "readable": b.error is None and (b.format != TEXT_BOOK or text_reader),
                }
        return out

    @staticmethod
    def entry_cover(members: Iterable[Series], shared: Iterable[dict]) -> dict:
        """The cover of the entry they're matched to. "cover": the poster of one that has it from there. Else (the
        owner chose their posters) "site_cover": where to ask the site for it, only when the owner wants to see it,
        as a page of these would keep the site busy. Both None: none of them has a source."""
        entries = {(x["site"], x["id"]) for x in shared}
        matched = [(s, m) for s in members if (m := s.metadata_source)]
        if not matched:
            return {"cover": None, "site_cover": None}
        # one matched to the entry they share comes first: another's poster may be of another entry
        s, source = min(
            matched,
            key=lambda x: (
                (x[1].get("provider"), str(x[1].get("id"))) not in entries,
                x[0].poster_source != "provider",
            ),
        )
        if s.poster_source == "provider":
            return {"cover": f"/api/series/{s.id}/poster?size=sm&v={poster_version(s)}", "site_cover": None}
        # the entry in the address, so another match isn't shown the last one's cover from the browser's cache
        v = quote(f"{source.get('provider')}:{source.get('id')}", safe="")
        return {"cover": None, "site_cover": f"/api/series/{s.id}/poster/preview?source=provider&v={v}"}

    def same(self, rows: Collection[dict]) -> list[dict]:
        ids = {sid for r in rows for sid in r["series_ids"]}
        series = self.series(ids)
        lengths = series_lengths(self.db, series.values())
        first = self.first_pages(series)
        libraries = {lib.id: lib.name for lib in self.db.query(Library)}
        out: list[dict] = []
        for r in rows:
            found = [series[sid] for sid in r["series_ids"] if sid in series]
            members = sorted(found, key=lambda s: self.name(s).lower())
            out.append(
                {
                    "key": r["key"],
                    "series": r["series"],
                    "shared": r["shared"],
                    **self.entry_cover(members, r["shared"]),
                    "members": [
                        {
                            "series_id": s.id,
                            "series": self.name(s),
                            "folder": s.folder_path,
                            "library": libraries.get(s.library_id, ""),
                            "match_status": s.match_status,
                            "first": first.get(s.id),
                            **lengths[s.id],
                        }
                        for s in members
                    ],
                }
            )
        return out


class AttentionLists(Plugin):
    id = "attention-lists"
    name = "Needs attention"
    category = ["library", "system"]
    version = "1.0"
    description = (
        "Settings → Needs attention: files that can't be opened, missing metadata, series matched "
        "to the same entry, duplicates, missing chapters, books no reader shows. Built in."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/attention.webp",
            N_(
                "Settings → Needs attention: files that can't be opened, missing metadata, duplicates and more, in tabs"
            ),
            [{"x": 21.8, "y": 36.14, "w": 74.84, "h": 23.38}],
        ),
    ]
    permissions = [
        "Lists problems in your library in Settings; connects to nothing by itself (Show cover in Same match asks "
        "the series' metadata source for its cover)"
    ]
    provides = {"attention:list": 1}
    # alert: counts towards the badge on Settings (missing chapters and unsupported books don't)
    # label and help: N_() marks them, the page shows them in its language (app/plugins/web.py)
    attention_lists = [
        {
            "key": "unreadable",
            "label": N_("Errors"),
            "help": N_("These files could not be opened. The message says why."),
            "alert": True,
            "view": "files",
            # new rows after a scan: a notification to the admins (#513, app/library_notices.py)
            "notify": Nn_("{n} new file can't be read", "{n} new files can't be read"),
        },
        {
            "key": "matches",
            "label": N_("Missing metadata"),
            "help": N_("No confident match was found online. Pick the right one, or open Fix match."),
            "alert": True,
            "view": "matches",
        },
        {
            "key": "same",
            "label": N_("Same match"),
            "help": N_(
                "These series are matched to the same entry online. "
                "Often one folder is split in two, or one match is wrong."
            ),
            "alert": True,
            "view": "same",
        },
        {
            "key": "duplicates",
            "label": N_("Duplicates"),
            "help": N_("Two or more files with the same chapter number. Both are kept."),
            "alert": True,
            "view": "duplicates",
            "notify": Nn_("{n} new duplicate", "{n} new duplicates"),
        },
        {
            "key": "gaps",
            "label": N_("Missing chapters"),
            "help": N_("Gaps in the chapter numbers. Often fine (volumes may cover them)."),
            "view": "gaps",
        },
        {
            "key": "unsupported",
            "label": N_("Not supported"),
            "help": N_("Light novels (text EPUBs) are listed here until a reader for text books is added in Plugins."),
            "view": "files",
        },
    ]

    def attention_rows(self, ctx: Context, key: str, request: Request) -> list[dict]:
        rows = Rows(ctx.db, visible_series(ctx.db, request))
        return rows.details(key, rows.index(key))

    def attention_index(self, ctx: Context, key: str, request: Request) -> list[dict]:
        return Rows(ctx.db, visible_series(ctx.db, request)).index(key)

    def attention_details(self, ctx: Context, key: str, request: Request, rows: list[dict]) -> list[dict]:
        return Rows(ctx.db, visible_series(ctx.db, request)).details(key, rows)

    def attention_count(self, ctx: Context, key: str, request: Request, ignored: set[str]) -> int:
        """The badge's share, asked for every minute: only ids, numbers and keys, no titles."""
        db, shown = ctx.db, visible_series(ctx.db, request)
        if key == "matches":  # they have no key, so none is ignored
            return (
                db.query(Series).filter(Series.match_status == "failed", Series.missing_since.is_(None), *shown).count()
            )
        if key == "same":
            return sum(1 for k, _, _ in same_match_groups(_shared_ids(db, shown)) if k not in ignored)
        rows = Rows(db, shown, titles=key == "gaps")  # its index looks the names up by themselves
        return sum(1 for r in rows.index(key) if r["key"] not in ignored)
