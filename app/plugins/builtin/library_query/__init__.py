"""Library search, filters and sorting (built-in plugin, issue #204): the `library-query` job.

What the library page can be filtered and sorted by, and how: the search box, reading status,
publication, metadata, the sources it's missing from, format, collection, when it was added, genres and tags,
author, length, favorites, the first letter, and the sorts. The page's filter, sort and letter sheets, the
filter chips and saved searches are built from query_schema(), so a plugin that replaces this one
(provides = {"library-query": 1}) changes all of them.

A copy of this file is a good start for your own: keep the parameter names you keep (saved searches and
links store them), and see docs/PLUGINS.md, "The library-query job".
"""

import random
from collections.abc import Iterable

from fastapi import HTTPException
from sqlalchemy import ColumnElement, String, and_, cast, exists, func, or_
from starlette.datastructures import QueryParams

from app.plugins.sdk import N_, Series, SeriesTag, Tag, content_rating, sources_in_order, t
from app.plugins import Context, Plugin, Screenshot, SettingDef, manager
from app.plugins.query import ListQuery, day_range, flag, number, values

from . import typed

# The labels stay English in the schema (assistants read it too); N_() marks them, and the page shows them
# in its language (t() in app.js, issue #263)
READING = [
    ("unread", N_("Unread")),
    ("reading", N_("Reading")),
    ("completed", N_("Completed")),
    ("on_hold", N_("On hold")),
    ("dropped", N_("Dropped")),
    ("plan_to_read", N_("Plan to read")),
]
PUBLICATION = [
    ("RELEASING", N_("Releasing")),
    ("FINISHED", N_("Finished")),
    ("HIATUS", N_("Hiatus")),
    ("CANCELLED", N_("Cancelled")),
    ("NOT_YET_RELEASED", N_("Not yet released")),
    ("UNKNOWN", N_("Unknown status")),
]
METADATA = [("matched", N_("Has metadata")), ("attention", N_("Needs attention")), ("unmatched", N_("No metadata"))]
FORMAT = [
    ("manga", N_("Manga")),
    ("manhwa", N_("Manhwa")),
    ("manhua", N_("Manhua")),
    ("one_shot", N_("One-shot")),
    ("novel", N_("Novel")),
]
# finished series only: are all volumes/chapters here? (best effort, see collection() in app/api/common.py)
COLLECTION = [
    ("complete", N_("Complete collection")),
    ("incomplete", N_("Incomplete collection")),
    ("unknown", N_("Can't tell if complete")),
]
# the content rating (#404, content_rating.effective()): from the metadata or set by hand; unrated: neither
RATING = [("safe", N_("Safe")), ("suggestive", N_("Suggestive")), ("mature", N_("Mature")), ("unrated", N_("Unrated"))]

FORMATS = {  # filter value -> SQL condition (AniList format + country of origin)
    "manga": lambda: and_(
        or_(Series.format.is_(None), Series.format == "MANGA"),
        or_(Series.country_of_origin.is_(None), Series.country_of_origin == "JP"),
    ),
    "manhwa": lambda: Series.country_of_origin == "KR",
    "manhua": lambda: Series.country_of_origin.in_(["CN", "TW", "HK"]),
    "one_shot": lambda: Series.format == "ONE_SHOT",
    "novel": lambda: Series.format == "NOVEL",
}
MATCH = {"matched": ["auto", "manual"], "attention": ["failed"], "unmatched": ["unmatched", "ignored"]}
HAVE = ("complete", "incomplete", "unknown")
LENGTH_UNITS = [("chapters", N_("Chapters"), Series.chapters_total), ("volumes", N_("Volumes"), Series.volumes_total)]

OLDEST = [N_("Oldest first"), N_("Newest first")]
# key, label, the order it starts in, the order buttons' labels [ascending, descending]
SORTS = [
    ("title", N_("Title"), "asc", ["A → Z", "Z → A"]),
    ("added", N_("Recently added"), "desc", OLDEST),
    ("updated", N_("Recently updated"), "desc", OLDEST),
    ("read", N_("Recently read"), "desc", OLDEST),
    ("score", N_("Score"), "desc", [N_("Lowest first"), N_("Highest first")]),
    ("year", N_("Year"), "desc", OLDEST),
    ("unread", N_("Unread count"), "desc", [N_("Fewest first"), N_("Most first")]),
    ("random", N_("Random"), "asc", [N_("Shuffled"), N_("Shuffled")]),
]
SHUFFLE = {"random"}  # sorts shuffled by the seed=<number> the page sends: another number, another order
PRIME = 2**31 - 1  # small enough that the products in shuffled() fit SQLite's 64-bit numbers


def choice(key: str, label: str, options: Iterable[tuple[str, str]]) -> dict:
    return {"key": key, "label": label, "kind": "choice", "params": [key], "options": [list(o) for o in options]}


SCHEMA = {
    "filters": [
        # typed: the filters it reads in the search box, for the suggestions while typing (#622)
        {"key": "q", "label": N_("Search"), "kind": "text", "params": ["q"], "typed": typed.suggestions()},
        choice("read", N_("Reading status"), READING),
        choice("pub", N_("Publication"), PUBLICATION),
        choice("match", N_("Metadata"), METADATA),
        choice("format", N_("Format"), FORMAT),
        choice("have", N_("Collection"), COLLECTION),
        choice("rating", N_("Content rating"), RATING),
        {
            "key": "length",
            "label": N_("Length"),
            "kind": "length",
            "units": [[u, label] for u, label, _ in LENGTH_UNITS],
            "params": [p for u, _, _ in LENGTH_UNITS for p in (f"{u}_min", f"{u}_max")] + ["length_unknown"],
        },
        # when the series was added: from and to are whole days (2026-10-01), either may be left out; the
        # page also sends its time zone (tz, not part of the search), so a day is the person's own
        {"key": "added", "label": N_("Added"), "kind": "dates", "params": ["added_from", "added_to"]},
        # lower_case: the names are kept so, and the page reads a link with capitals the same way
        {
            "key": "genres",
            "label": N_("Genres & tags"),
            "kind": "tags",
            "params": ["genre", "exclude"],
            "lower_case": True,
        },
        # the series page links each author name here (author=A&author=B: by both); the filter sheet
        # lists the names from `source`
        {
            "key": "author",
            "label": N_("Author"),
            "kind": "names",
            "params": ["author"],
            "source": "/api/authors",
            "lower_case": True,
        },
        {"key": "fav", "label": N_("Favorites"), "kind": "toggle", "params": ["fav"]},
        {"key": "letter", "label": N_("Starts with"), "kind": "letter", "params": ["letter"]},
        # only through links and assistants for now: the sheets don't show them
        {"key": "year", "label": N_("Year"), "kind": "range", "params": ["year_min", "year_max"], "hidden": True},
        {"key": "score", "label": N_("Score"), "kind": "range", "params": ["score_min"], "hidden": True},
    ],
    "sorts": [
        {"key": k, "label": label, "order": order, "order_labels": labels, "shuffle": k in SHUFFLE}
        for k, label, order, labels in SORTS
    ],
    "default_sort": "title",
}


def missing_choice(ctx: Context) -> dict:
    """The metadata sources a series can miss: the enabled ones, in the owner's order. Also there without any, so the
    page still shows the filter of an older link and can take it away."""
    sources = sources_in_order(ctx.db, manager.providers())
    # titled: a chip that only says "MangaBaka" would look like the series that have it
    found = choice("missing", N_("Missing metadata from"), [(p.id, p.name) for p in sources])
    return {**found, "titled": True}


def missing_filter(lq: ListQuery, wanted: list[str]) -> ColumnElement[bool]:
    """SQL condition: missing from any of these sources. One that's off or gone can't add anything, so it's passed
    over; with none left it's an error that says so (also in Settings, for a row on Home), not an empty list."""
    enabled = {p.id for p in manager.providers()}
    found = [pid for pid in dict.fromkeys(wanted) if pid in enabled]
    if not found:
        off = manager.plugins.get(wanted[0])
        name = off.name if off else wanted[0]
        raise HTTPException(400, t("The metadata source “{source}” is switched off or was removed", source=name))
    return or_(*[lq.missing_from(pid) for pid in found])


def shuffled(seed: int) -> ColumnElement[int]:
    """An order that looks random but is the same each time for the same seed, so the pages of a list fit
    together (SQLite's random() would show a series twice and leave others out)."""
    rnd = random.Random(seed)
    mixed = (Series.id * rnd.randrange(1, PRIME) + rnd.randrange(PRIME)) % PRIME
    return (mixed * mixed) % PRIME  # squared: else series added together would stay evenly spaced


def by_author(name: str) -> ColumnElement[bool]:
    """SQL condition: one of the series' authors (Series.authors, a JSON list of {name, role}) is
    called exactly `name`."""
    people = func.json_each(Series.authors).table_valued("value").alias("people")
    return exists().select_from(people).where(func.json_extract(people.c.value, "$.name") == name)


def in_lists(words: str) -> ColumnElement[bool]:
    """SQL condition: one of the series' other titles or authors has this in it. The values, not the columns' text:
    JSON writes é and 尾 as \\u escapes there. Authors with json_tree, which also reads a list that isn't of
    {name, role} (json_extract would fail the whole search)."""
    synonyms = func.json_each(Series.synonyms).table_valued("value").alias("other_titles")
    people = func.json_tree(Series.authors).table_valued("key", "value").alias("people_named")
    return or_(
        exists().select_from(synonyms).where(typed.has(cast(synonyms.c.value, String), words)),
        exists().select_from(people).where(people.c.key == "name", typed.has(cast(people.c.value, String), words)),
    )


def have_filter(lq: ListQuery, wanted: list[str]) -> ColumnElement[bool]:
    """SQL condition for the Collection filter: collection_states()."""
    by_state = lq.shared.get("library-query:have")
    if by_state is None:
        by_state = lq.shared["library-query:have"] = collection_states(lq)
    known = by_state["complete"] | by_state["incomplete"]
    conds = [Series.id.in_(by_state[k]) for k in ("complete", "incomplete") if k in wanted]
    if "unknown" in wanted:
        conds.append(~Series.id.in_(known))
    return or_(*conds)


def collection_states(lq: ListQuery) -> dict[str, set[int]]:
    """{state: series ids}. Only finished series (and ones the owner marked complete) can be complete or
    incomplete, so those are worked out (in Python, like the chapter-gap check: slow on a big library) and
    everything else is unknown."""
    cond = (
        or_(Series.publication_status == "FINISHED", Series.collection_complete.is_(True)),
        Series.missing_since.is_(None),
    )
    finished = (
        lq.db.query(
            Series.id,
            Series.numbering,
            Series.chapters_total,
            Series.volumes_total,
            Series.publication_status,
            Series.collection_complete,
            Series.editions,
            Series.edition_volumes,
        )
        .filter(*cond)
        .all()
    )
    by_state = {k: set() for k in HAVE}
    for sid, c in lq.collections(finished).items():
        by_state[c["state"]].add(sid)
    return by_state


class LibraryQuery(Plugin):
    id = "library-query"
    name = "Library search, filters and sorting"
    category = "library"
    version = "1.2"
    description = (
        "The search box, with the filters you can type in it (tag:isekai year:>2015) and their suggestions, and "
        "what the library can be filtered and sorted by: reading status, publication, genres and tags, author, "
        "length, favorites, first letter and the sorts. Built in; replace it with a plugin that does the same "
        "job, e.g. for another kind of search."
    )
    settings_fields = [
        SettingDef(
            "search",
            "Search box",
            options=[
                ("suggest", "Suggest filters"),
                ("typed", "No suggestions"),
                ("plain", "Plain search"),
            ],
            default="suggest",
            help="For everyone. With No suggestions, typed filters still work. Plain search looks for the "
            "words as they are in titles, authors and folder names: "
            "tag:isekai is then text like any other, also in saved searches and rows on Home.",
        ),
    ]
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/filters.webp",
            N_("What the library can be filtered by: reading status, publication, genres and tags, author and more"),
            [{"x": 21.41, "y": 5.25, "w": 57.19, "h": 89.5}],
        ),
        Screenshot(
            "shots/sort.webp",
            N_("And what it can be sorted by"),
            [{"x": 73.36, "y": 21.74, "w": 20.47, "h": 44.5}],
        ),
    ]
    permissions = ["Decides which series the library lists and in what order; connects to nothing"]
    provides = {"library-query": 1}

    def query_schema(self, ctx: Context) -> dict:
        filters = list(SCHEMA["filters"])
        filters.insert(next(i for i, f in enumerate(filters) if f["key"] == "match") + 1, missing_choice(ctx))
        if ctx.setting("search") != "suggest":  # nothing to suggest in the search box
            filters = [{k: v for k, v in f.items() if k != "typed"} for f in filters]
        return {**SCHEMA, "filters": filters}

    def filter_query(self, ctx: Context, lq: ListQuery, params: QueryParams) -> None:
        """The GET /api/series filters (q, genre, exclude, author, pub, read, match, missing, format, have, fav,
        year_min, year_max, score_min, chapters_min/max, volumes_min/max, length_unknown, letter, added_from,
        added_to with tz). q can have filters typed in it: tag:isekai -tag:harem year:>2015 dragon (typed.py).
        The chapter/volume ranges are on the published totals (metadata), not the books here; a series
        with no known total (ongoing, no metadata) only matches them with length_unknown on."""
        q = lq.query
        typed_filters, words = [], params.get("q") or ""
        if words and ctx.setting("search") != "plain":
            typed_filters, words = typed.split(words)  # tag:isekai year:>2015, and the rest
        for cond in typed.conditions(lq, params, typed_filters):
            q = q.filter(cond)
        if words:
            q = q.filter(
                or_(
                    typed.has(Series.folder_name, words),
                    typed.has(Series.title_english, words),
                    typed.has(Series.title_romaji, words),
                    typed.has(Series.title_native, words),
                    in_lists(words),
                )
            )
        # genres, tags and authors are kept in lower case; an older link or saved search may not be
        for name in map(str.lower, params.getlist("genre")):
            if name:
                q = q.filter(
                    exists().where(SeriesTag.series_id == Series.id, SeriesTag.tag_id == Tag.id, Tag.name == name)
                )
        for name in map(str.lower, params.getlist("exclude")):
            if name:
                q = q.filter(
                    ~exists().where(SeriesTag.series_id == Series.id, SeriesTag.tag_id == Tag.id, Tag.name == name)
                )
        for name in params.getlist("author"):
            if name.strip():
                q = q.filter(by_author(name.strip().lower()))
        if values(params, "pub"):
            q = q.filter(Series.publication_status.in_(values(params, "pub")))
        if values(params, "match"):
            q = q.filter(Series.match_status.in_([m for k in values(params, "match") for m in MATCH.get(k, [])]))
        if values(params, "missing"):
            q = q.filter(missing_filter(lq, values(params, "missing")))
        if values(params, "format"):
            q = q.filter(or_(*[FORMATS[x]() for x in values(params, "format") if x in FORMATS]))
        wanted = [h for h in values(params, "have") if h in HAVE]
        if wanted:
            q = q.filter(have_filter(lq, wanted))
        ratings = values(params, "rating")
        if ratings:
            col = content_rating.effective()
            known = [r for r in ratings if r in content_rating.RATINGS]
            conds = ([col.in_(known)] if known else []) + ([col.is_(None)] if "unrated" in ratings else [])
            if conds:
                q = q.filter(or_(*conds))
        if flag(params, "fav"):
            q = q.filter(lq.my_state("favorite").is_(True))
        for key, col, op in (
            ("year_min", Series.start_year, "ge"),
            ("year_max", Series.start_year, "le"),
            ("score_min", Series.average_score, "ge"),
        ):
            n = number(params, key)
            if n:  # 0 is no limit, as before (a score of at least 0 would leave out unscored series)
                q = q.filter(col >= n if op == "ge" else col <= n)
        since, until = day_range(params, "added_from", "added_to")
        if since is not None:
            q = q.filter(Series.added_at >= since)
        if until is not None:
            q = q.filter(Series.added_at < until)
        unknown = flag(params, "length_unknown")
        for unit, _, col in LENGTH_UNITS:
            lo, hi = number(params, f"{unit}_min"), number(params, f"{unit}_max")
            if lo is None and hi is None:
                continue
            cond = and_(
                col.is_not(None), *([col >= lo] if lo is not None else []), *([col <= hi] if hi is not None else [])
            )
            q = q.filter(or_(col.is_(None), cond) if unknown else cond)
        letter = (params.get("letter") or "").strip().lower()
        first = func.substr(func.ltrim(lq.title), 1, 1)
        if len(letter) == 1 and "a" <= letter <= "z":
            q = q.filter(first == letter)
        elif letter == "#":
            q = q.filter(~first.between("a", "z"))
        if values(params, "read"):
            q = q.filter(lq.reading_status().in_(values(params, "read")))
        lq.query = q

    def sort_order(self, ctx: Context, lq: ListQuery, params: QueryParams) -> list:
        """sort=title|added|updated|read|score|year|unread|random, order=asc|desc (else the sort's own).
        random: shuffled by seed=<number>."""
        sort = params.get("sort") or "title"
        found = next((s for s in SORTS if s[0] == sort), SORTS[0])
        cols = {
            "title": lambda: lq.title,
            "added": lambda: Series.added_at,
            "updated": lambda: Series.updated_at,
            "read": lambda: lq.my_state("last_read_at"),
            "score": lambda: Series.average_score,
            "year": lambda: Series.start_year,
            "unread": lq.unread_count,
            "random": lambda: shuffled(number(params, "seed") or 0),
        }
        order = params.get("order") or found[2]
        by = lambda c: c.desc().nulls_last() if order == "desc" else c.asc().nulls_last()
        if found[0] == "updated":
            # the series that got new books, the last first (as Home's Recently updated row, its "See all");
            # the rest by their last change
            return [by(Series.books_added_at), by(Series.updated_at)]
        return [by(cols[found[0]]())]
