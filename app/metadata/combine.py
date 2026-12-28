"""One series' metadata out of several sources: the main one (what it's matched with) and the others that have it.

- A field with one value (titles, description, status, year, authors, score, cover...) is the main source's. Only one
  it leaves empty is filled in, by the first of the others that has it.
- Lists (genres, tags, links, other titles) are put together, each entry once, the main source's first.
"""

import re
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from typing import Any
from urllib.parse import urlparse

from app.metadata.text import normalize_title

FILLED = (
    "title_english",
    "title_romaji",
    "title_native",
    "description",
    "publication_status",
    "start_year",
    "format",
    "country_of_origin",
    "average_score",
    "authors",
    "cover_url",
    "banner_url",
)
# filled in only for a finished series: while it runs, the main source leaves them out because there's no total yet,
# and another's is how many are out so far
TOTALS = ("chapters_total", "volumes_total")

# the most a series may have, in the Edit dialog too: the others' add up to this many
MAX_SYNONYMS = 60
MAX_GENRES = 60
MAX_TAGS = 200
MAX_LINKS = 30

# sites where a series has one page: another source's link there isn't a second one, however its address is written
ONE_PAGE_SITES = {"anilist.co", "myanimelist.net", "mangaupdates.com", "mangabaka.org", "mangabaka.dev", "mangadex.org"}


MU_PLURAL = re.compile(r"/(?:s|es|ies)\b")  # MangaUpdates' "Murder/s", "Witch/es", "Mercenary/ies"


def tag_key(name: str) -> str:
    """The same for "Sci-Fi", "sci fi" and "SciFi", and for one and many: "War", "Wars" and "War/s"."""
    key = re.sub(r"[\W_]+", "", MU_PLURAL.sub("", name.casefold()))
    if len(key) > 3 and key.endswith("s") and not key.endswith("ss"):
        key = key[:-1]
    return key or name.strip()


def link_key(url: str) -> str:
    """The same for two addresses of one page (http or https, www. or not, a slash at the end)."""
    try:
        p = urlparse(url.strip())
        host = (p.hostname or "").removeprefix("www.")
    except ValueError:  # not an address
        return url
    if host in ONE_PAGE_SITES:
        return host
    return f"{host}{p.path.rstrip('/')}?{p.query}"


TEXTS = (
    "title_english",
    "title_romaji",
    "title_native",
    "description",
    "publication_status",
    "format",
    "country_of_origin",
    "cover_url",
    "banner_url",
)
NUMBERS = ("start_year", "average_score", *TOTALS)


def check(given: object) -> None:
    """ValueError when what a source gave can't be put together with the others' (a plugin's mistake)."""
    if not isinstance(given, dict):
        raise ValueError("not a series' metadata: no dict")
    data: dict = given

    def need(ok: bool, what: str) -> None:
        if not ok:
            raise ValueError(f"not a series' metadata: {what}")

    def rows(field: str, *keys: str) -> bool:
        value = data.get(field) or []
        return isinstance(value, list) and all(
            isinstance(x, dict) and all(isinstance(x.get(k), str) for k in keys) for x in value
        )

    for f in TEXTS:
        need(data.get(f) is None or isinstance(data[f], str), f)
    for f in NUMBERS:
        need(data.get(f) is None or isinstance(data[f], int | float), f)
    for f in ("genres", "synonyms"):
        value = data.get(f) or []
        need(isinstance(value, list) and all(isinstance(x, str) for x in value), f)
    need(rows("tags", "name"), "tags")
    need(rows("links", "site", "url"), "links")
    need(rows("authors", "name"), "authors")
    need(rows("editions"), "editions")
    need(isinstance(data.get("ids") or {}, dict), "ids")


def _empty(field: str, value: object) -> bool:
    return value is None or value in ("", []) or (field == "publication_status" and value == "UNKNOWN")


def _joined[T](first: Iterable[T], more: Iterable[T], key: Callable[[T], Hashable], most: int) -> list[T]:
    """`first` as it is, then what `more` adds to it, up to `most`."""
    out = list(first)
    seen = {key(x) for x in out}
    for x in more:
        if len(out) >= most:
            break
        if key(x) not in seen:
            seen.add(key(x))
            out.append(x)
    return out


def _add_tags(out: dict[str, Any], others: Sequence[dict], known: Mapping[str, str]) -> None:
    """A name is a genre or a tag, whichever the first source with it says; a spoiler when any of them says so."""
    genres: list[str] = list(out.get("genres") or [])
    tags: list[dict] = [dict(x) for x in out.get("tags") or []]
    seen = {tag_key(n) for n in [*genres, *(x["name"] for x in tags)]}

    def new(name: str) -> str | None:
        key = tag_key(name)
        if not key or key in seen:
            return None
        seen.add(key)
        return known.get(key, name)

    for o in others:
        for genre in o.get("genres") or []:
            if len(genres) < MAX_GENRES and (name := new(genre)):
                genres.append(name)
        for tag in o.get("tags") or []:
            if len(tags) < MAX_TAGS and (name := new(tag["name"])):
                # no rank: each site's own scale, and the tags are shown by it
                tags.append({"name": name, "rank": None, "spoiler": bool(tag.get("spoiler"))})
    spoilers = {tag_key(x["name"]) for o in others for x in o.get("tags") or [] if x.get("spoiler")}
    for tag in tags:
        if tag_key(tag["name"]) in spoilers:
            tag["spoiler"] = True
    out["genres"], out["tags"] = genres, tags


def merge(data: dict, others: Sequence[dict], known: Mapping[str, str] | None = None) -> dict:
    """What a series gets: `data` (the main source's, as its fetch() gave it) with what the `others` add, in their
    order. `known`: {tag_key: name} of the tags there are already, so an added one is written the same way."""
    if not others:
        return data
    out = dict(data)

    def fill(field: str) -> None:
        if _empty(field, out.get(field)):
            value = next((o[field] for o in others if not _empty(field, o.get(field))), None)
            if value is not None:
                out[field] = value

    for f in FILLED:
        fill(f)
    if out.get("publication_status") == "FINISHED":
        for f in TOTALS:
            fill(f)
    titles = {normalize_title(out.get(f)) for f in ("title_english", "title_romaji", "title_native")}
    added = [x for o in others for x in o.get("synonyms") or [] if normalize_title(x) not in titles]
    out["synonyms"] = _joined(data.get("synonyms") or [], added, lambda x: normalize_title(x) or x, MAX_SYNONYMS)
    links = [x for o in others for x in o.get("links") or []]
    out["links"] = _joined(data.get("links") or [], links, lambda x: link_key(x["url"]), MAX_LINKS)
    _add_tags(out, others, known or {})
    return out
