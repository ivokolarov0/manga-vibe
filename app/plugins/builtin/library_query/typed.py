"""Filters typed into the search box: tag:isekai -tag:harem year:>2015 dragon

split() takes a search apart into its filters and the words left over; condition() is one filter as SQL.
The rules:

- everything has to match; a comma is "either one" (tag:isekai,fantasy), a minus in front is "not"
- quotes hold a value with spaces together, and around a tag, a genre or a person they mean the whole name
- only the words in FIELDS are filters, right before the value: "Re:Zero" and "Artist: A Story" are plain words
- a filter still being typed (`tag:`, `year:>`) is left out, and one that can't be read (`year:soon`) finds nothing
"""

import re
import unicodedata
from collections.abc import Callable, Iterable
from datetime import date, datetime, time, timedelta, UTC
from functools import cache
from typing import Any, NamedTuple

from fastapi import HTTPException
from sqlalchemy import ColumnElement, String, and_, cast, exists, false, func, or_, select
from sqlalchemy.orm import InstrumentedAttribute
from starlette.datastructures import QueryParams

from app.plugins.query import ListQuery, time_zone
from app.plugins.sdk import ART_ROLES, N_, Book, Series, SeriesTag, Tag, content_rating, creators, t

MAX_VALUES = 50  # in one search: SQLite refuses a query with too many conditions

QUOTES = '"“”„'  # phones type the curly ones
OPERATORS = {"≥": ">=", "≤": "<="}
DAYS = {"d": 1, "w": 7, "m": 30, "y": 365}


class Value(NamedTuple):
    text: str
    whole: bool = False  # in quotes, closed: the whole name


class Typed(NamedTuple):
    field: str
    values: list[Value]
    exclude: bool = False


class Asked(NamedTuple):
    """What a field's condition is made from."""

    lq: ListQuery
    params: QueryParams


# --- the fields: each makes the SQL condition of one value, None when the value can't be read -------------


def contains(text: str) -> str:
    """A LIKE pattern (with escape="\\") for text anywhere in a column."""
    return "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"


def _letter(c: str) -> str:
    return unicodedata.normalize("NFC", c).casefold()


@cache
def _same_letters() -> dict[str, str]:
    """{letter: every character that is it}: н and Н, σ, Σ and ς, ß and ẞ, and the few characters Unicode has
    twice (some Japanese ones). Worked out once, in a fraction of a second."""
    found: dict[str, str] = {}
    for c in map(chr, range(0x30000)):  # no letters with two cases, or characters there twice, after these
        found[_letter(c)] = found.get(_letter(c), "") + c
    return {letter: chars for letter, chars in found.items() if len(chars) > 1}


def any_case(text: str) -> str:
    """A GLOB pattern for text anywhere in a column, in upper or lower case of any alphabet: *[Нн][Аа]*"""

    def one(c: str) -> str:
        same = _same_letters().get(_letter(c), c)
        return f"[{same}]" if len(same) > 1 or c in "*?[" else c

    return f"*{''.join(map(one, text))}*"


def written(text: str) -> set[str]:
    """The ways a text can be kept: é as one character, or as e and an accent (as a Mac writes file names)."""
    return {text, unicodedata.normalize("NFC", text), unicodedata.normalize("NFD", text)}


def has(col: ColumnElement[Any] | InstrumentedAttribute[Any], text: str) -> ColumnElement[bool]:
    """The text is somewhere in the column, whatever the upper and lower case, how its accents are written, and
    with ß or ss (all of them in the text, not one of each). SQLite does all of it: its LIKE only knows A to Z,
    but calling a Python function for each row took seconds in a big library on a busy server. So the column is
    compared as it is: "poke" also finds a "pokémon" whose é is kept as e and an accent."""
    spelled = {text, re.sub("ss", "ß", text, flags=re.IGNORECASE), re.sub("[ßẞ]", "ss", text)}
    forms = {form for spelling in spelled for form in written(spelling)}
    return or_(
        *[
            col.like(contains(form), escape="\\") if form.isascii() else col.bool_op("GLOB")(any_case(form))
            for form in sorted(forms)
        ]
    )


def named(col: ColumnElement[str] | InstrumentedAttribute[str], value: Value) -> ColumnElement[bool]:
    """A name (kept in lower case) that has the value in it, or is exactly it when it was in quotes. Lower case
    by Python: SQLite's only knows A to Z."""
    if value.whole:
        return col.in_(sorted(written(value.text.lower())))
    return has(col, value.text)


def by_title(asked: Asked, value: Value) -> ColumnElement[bool]:
    """Any of its titles; the folder's name only when that is the title shown."""
    synonyms = func.json_each(Series.synonyms).table_valued("value").alias("synonyms")
    return or_(
        has(asked.lq.title, value.text),
        has(Series.title_english, value.text),
        has(Series.title_romaji, value.text),
        has(Series.title_native, value.text),
        exists().select_from(synonyms).where(has(cast(synonyms.c.value, String), value.text)),
    )


def by_native_title(asked: Asked, value: Value) -> ColumnElement[bool]:
    return has(Series.title_native, value.text)


def by_file(asked: Asked, value: Value) -> ColumnElement[bool]:
    """The name of one of its files, or of its folder: finds a series matched to the wrong title. Also files
    hidden in the series (the Files tab lists them), but not those gone from the disk."""
    files = select(Book.series_id).where(Book.missing_since.is_(None), has(Book.file_name, value.text))
    return or_(has(Series.folder_name, value.text), Series.id.in_(files))


def by_tag(asked: Asked, value: Value) -> ColumnElement[bool]:
    return exists().where(SeriesTag.series_id == Series.id, SeriesTag.tag_id == Tag.id, named(Tag.name, value))


def by_genre(asked: Asked, value: Value) -> ColumnElement[bool]:
    return exists().where(
        SeriesTag.series_id == Series.id, SeriesTag.tag_id == Tag.id, Tag.kind == "genre", named(Tag.name, value)
    )


def by_person(asked: Asked, value: Value, art: bool = False) -> ColumnElement[bool]:
    """One of the series' creators (Series.authors, [{name, role}], without translators and other staff), with
    art only who drew it. creators() says what a role text ("Story & Art, Translator") makes someone, the
    same as for the names suggested (GET /api/authors), so a name finds as many series as it says there."""
    people = func.json_each(Series.authors).table_valued("value", joins_implicitly=True).alias("people")
    name = named(func.trim(func.json_extract(people.c.value, "$.name"), type_=String), value)
    role = func.coalesce(func.json_extract(people.c.value, "$.role"), "", type_=String)

    def counts(text: str) -> bool:
        found = creators([{"name": "-", "role": text}])
        return bool(found) and (not art or any(r.lower() in ART_ROLES for r in found[0]["roles"]))

    # the role texts these people have: a few, so checked here and not for each series in SQL
    texts = asked.lq.db.scalars(select(role).select_from(Series, people).where(name).distinct())
    return exists().select_from(people).where(name, role.in_([x for x in texts if counts(x)]))


def by_author(asked: Asked, value: Value) -> ColumnElement[bool]:
    return by_person(asked, value)


def by_artist(asked: Asked, value: Value) -> ColumnElement[bool]:
    return by_person(asked, value, art=True)


def plain(text: str) -> str:
    """An option without what people type differently: "One-shot", "one_shot" and "oneshot" are the same."""
    return re.sub(r"[\W_]", "", text.lower())


def pick(options: Iterable[tuple[str, str]], text: str) -> list[str]:
    """The options (value, label) meant by the text: that one, else those that start with it."""
    options, text = list(options), plain(text)
    if not text:
        return []
    same = [v for v, label in options if text in (plain(v), plain(label))]
    return same or [v for v, label in options if plain(v).startswith(text) or plain(label).startswith(text)]


def by_status(asked: Asked, value: Value) -> ColumnElement[bool] | None:
    from . import READING

    found = pick(READING, value.text)
    return asked.lq.reading_status().in_(found) if found else None


def by_publication(asked: Asked, value: Value) -> ColumnElement[bool] | None:
    from . import PUBLICATION

    found = pick(PUBLICATION, value.text)
    return Series.publication_status.in_(found) if found else None


def by_format(asked: Asked, value: Value) -> ColumnElement[bool] | None:
    from . import FORMAT, FORMATS

    found = pick(FORMAT, value.text)
    return or_(*[FORMATS[f]() for f in found]) if found else None


def by_rating(asked: Asked, value: Value) -> ColumnElement[bool] | None:
    from . import RATING

    found, rating = pick(RATING, value.text), content_rating.effective()
    return or_(*[rating.is_(None) if r == "unrated" else rating == r for r in found]) if found else None


def by_favorite(asked: Asked, value: Value) -> ColumnElement[bool] | None:
    word = value.text.lower()
    if word not in ("yes", "true", "on", "1", "no", "false", "off", "0"):
        return None
    mine = func.coalesce(asked.lq.my_state("favorite"), False)
    return mine.is_(word in ("yes", "true", "on", "1"))


def compare(col: ColumnElement[int] | InstrumentedAttribute[int | None], text: str) -> ColumnElement[bool] | None:
    """2015, =2015, >2015, >=2015, <2015, <=2015, 2010-2015 or 2010..2015."""
    between = re.fullmatch(r"([0-9]{1,9})(?:-|\.\.)([0-9]{1,9})", text)
    if between:
        low, high = sorted(int(n) for n in between.groups())
        return col.between(low, high)
    one = re.fullmatch(r"(>=|<=|>|<|=)?([0-9]{1,9})", text)
    if not one:
        return None
    op, n = one[1], int(one[2])
    return {">": col > n, ">=": col >= n, "<": col < n, "<=": col <= n}.get(op, col == n)


def number_in(
    col: InstrumentedAttribute[int | None],
) -> Callable[[Asked, Value], ColumnElement[bool] | None]:
    return lambda asked, value: compare(col, value.text)


def by_pages(asked: Asked, value: Value) -> ColumnElement[bool] | None:
    """The pages of all the books shown, added up."""
    cond = compare(func.sum(Book.page_count), value.text)
    if cond is None:
        return None
    shown = (Book.missing_since.is_(None), Book.hidden.is_(False))
    return Series.id.in_(select(Book.series_id).where(*shown).group_by(Book.series_id).having(cond))


def by_added(asked: Asked, value: Value) -> ColumnElement[bool] | None:
    """How long ago (7d, <7d: in the last 7 days; >2w, >3m, >1y: before that), or a day (2026-10-01, and with
    > >= < <= after or before it) in the person's time zone."""
    ago = re.fullmatch(r"(>=|<=|>|<|=)?([0-9]{1,4})([dwmy])", text := value.text.lower())
    try:
        if ago:
            # the column is in UTC and SQLite keeps no time zone, as in query.day_range()
            since = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=int(ago[2]) * DAYS[ago[3]])
            return Series.added_at < since if (ago[1] or "").startswith(">") else Series.added_at >= since
        on = re.fullmatch(r"(>=|<=|>|<|=)?([0-9]{4}-[0-9]{2}-[0-9]{2})", text)
        if not on:
            return None
        day, tz = date.fromisoformat(on[2]), time_zone(asked.params)
        start, end = (
            datetime.combine(d, time(), tz).astimezone(UTC).replace(tzinfo=None) for d in (day, day + timedelta(days=1))
        )
    except (ValueError, OverflowError):  # no such day, or before the year 1
        return None
    return {
        ">": Series.added_at >= end,
        ">=": Series.added_at >= start,
        "<": Series.added_at < start,
        "<=": Series.added_at < end,
    }.get(on[1], and_(Series.added_at >= start, Series.added_at < end))


FIELDS: dict[str, Callable[[Asked, Value], ColumnElement[bool] | None]] = {
    "title": by_title,
    "jtitle": by_native_title,
    "file": by_file,
    "tag": by_tag,
    "genre": by_genre,
    "author": by_author,
    "artist": by_artist,
    "status": by_status,
    "pub": by_publication,
    "format": by_format,
    "rating": by_rating,
    "fav": by_favorite,
    "year": number_in(Series.start_year),
    "score": number_in(Series.average_score),
    "chapters": number_in(Series.chapters_total),
    "volumes": number_in(Series.volumes_total),
    "pages": by_pages,
    "added": by_added,
}
ALIASES = {"category": "genre", "favorite": "fav", "favorites": "fav", "filename": "file"}


def suggestions() -> list[dict]:
    """What the search box suggests while a filter is typed: the schema's `typed` (docs/PLUGINS.md, "The
    library-query job"), one entry for each of FIELDS."""
    from . import FORMAT, PUBLICATION, RATING, READING

    def options(of: Iterable[tuple[str, str]]) -> list[list[str]]:
        return [[plain(v), label] for v, label in of]

    found = [
        {"word": "tag", "label": N_("Genre or tag"), "source": "/api/tags"},
        {"word": "genre", "label": N_("Genre"), "source": "/api/tags", "only": "genre"},
        {"word": "author", "label": N_("Who made it"), "source": "/api/authors"},
        {"word": "artist", "label": N_("Who drew it"), "source": "/api/authors?art=true"},
        {"word": "title", "label": N_("Title"), "examples": ["berserk", '"one piece"']},
        {"word": "jtitle", "label": N_("Original-language title")},
        {"word": "file", "label": N_("File or folder name"), "examples": ["v01", '"one piece v01"']},
        {"word": "status", "label": N_("Reading status"), "options": options(READING)},
        {"word": "pub", "label": N_("Publication"), "options": options(PUBLICATION)},
        {"word": "format", "label": N_("Format"), "options": options(FORMAT)},
        {"word": "rating", "label": N_("Content rating"), "options": options(RATING)},
        {"word": "fav", "label": N_("Favorites"), "options": [["yes", N_("Yes")], ["no", N_("No")]]},
        {"word": "year", "label": N_("Year"), "examples": ["2015", ">2015", "2010-2015"]},
        {"word": "score", "label": N_("Score"), "examples": [">80", "60-80"]},
        {"word": "chapters", "label": N_("Chapters published"), "examples": ["<50", "100-200"]},
        {"word": "volumes", "label": N_("Volumes published"), "examples": ["<10", "5-10"]},
        {"word": "pages", "label": N_("Pages in your library"), "examples": [">500", "<200"]},
        {"word": "added", "label": N_("When it was added"), "examples": ["7d", ">3m", ">2026-10-01"]},
    ]
    others: dict[str, list[str]] = {}
    for other, word in ALIASES.items():
        others.setdefault(word, []).append(other)
    return [{**f, "aliases": others.get(f["word"], [])} for f in found]


# --- reading the search -----------------------------------------------------------------------------------

_VALUE = rf"[{QUOTES}][^{QUOTES}]*(?:[{QUOTES}]|$)|[^\s,{QUOTES}][^\s,]*"
_TYPED = re.compile(rf"(?<!\S)(-?)({'|'.join([*FIELDS, *ALIASES])}):((?:{_VALUE})?(?:,(?:{_VALUE})?)*)", re.IGNORECASE)


def _value(raw: str) -> Value:
    if raw[0] not in QUOTES:
        for sign, op in OPERATORS.items():
            raw = raw.replace(sign, op)
        return Value(raw)
    closed = len(raw) > 1 and raw[-1] in QUOTES
    return Value(raw.strip(QUOTES).strip(), whole=closed)


def split(search: str) -> tuple[list[Typed], str]:
    """The filters in a search, and the words left over for the plain search (the search as it is when there
    are no filters in it)."""
    typed: list[Typed] = []

    def take(m: re.Match[str]) -> str:
        minus, word, raw = m.groups()
        if not raw and m.end() < len(search.rstrip()):
            return m[0]  # "Artist: A Story": a title, not a filter
        values = [_value(v) for v in re.findall(_VALUE, raw)]
        # nothing to look for yet: `tag:`, `tag:"`, `year:>`
        values = [v for v in values if v.text and v.text not in (">", "<", "=", ">=", "<=")]
        name = word.lower()
        typed.append(Typed(ALIASES.get(name, name), values, bool(minus)))
        return " "

    rest = _TYPED.sub(take, search)
    return ([f for f in typed if f.values], " ".join(rest.split())) if typed else ([], search)


def conditions(lq: ListQuery, params: QueryParams, typed: list[Typed]) -> list[ColumnElement[bool]]:
    """SQL conditions on Series, one for each filter typed."""
    if sum(len(f.values) for f in typed) > MAX_VALUES:
        raise HTTPException(422, t("This search has too many filters"))
    return [condition(Asked(lq, params), f) for f in typed]


def condition(asked: Asked, f: Typed) -> ColumnElement[bool]:
    found = [c for v in f.values if (c := FIELDS[f.field](asked, v)) is not None]
    if not found:
        return false()  # also with a minus: a filter that can't be read isn't "everything"
    # not known (no year, no original title) isn't a match, so "not" lists it
    return ~func.coalesce(or_(*found), False) if f.exclude else or_(*found)
