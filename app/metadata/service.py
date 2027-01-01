"""Apply provider metadata to a series: matching, manual match, unmatch, refresh, posters."""

import json
import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, false, func, or_, select, true, update
from sqlalchemy.orm import Session

from app import config
from app.db import get_setting, prefetch_settings
from app.i18n import t
from app.metadata import combine, http, matcher, names, rating
from app.metadata.creators import creators
from app.models import (
    Library,
    Link,
    Series,
    SeriesMeta,
    SeriesSource,
    SeriesTag,
    Shelf,
    Tag,
    lower_names,
)
from app.plugins import Candidate, Context, Plugin, manager as plugins
from app.posters import PosterError, remove_poster, save_poster_bytes
from app.times import now

log = logging.getLogger("mangavibe.metadata")

PRIMARY_ORDER = ["anilist", "mangaupdates"]  # other provider plugins are tried after these
SERIES_FIELDS = [
    "title_english",
    "title_romaji",
    "title_native",
    "synonyms",
    "description",
    "publication_status",
    "start_year",
    "format",
    "country_of_origin",
    "chapters_total",
    "volumes_total",
    "average_score",
    "authors",
    "banner_url",
]
# a series' ids on other sites (series.ids, any site a provider gives); these come first where they're listed
ID_SITES = ["anilist", "mal", "mangaupdates", "mangadex", "mangabaka"]
ID_FIELDS = ["anilist_id", "mal_id", "mangaupdates_id", "mangadex_id"]  # the old columns, before Plugin API 42


def id_site(key: object) -> str:
    """The site of a key in a provider's "ids": "anilist", or as before Plugin API 42, "anilist_id"."""
    key = str(key).strip().lower()
    return key[:-3] if key.endswith("_id") else key


NUMERIC_SITES = {"anilist", "mal"}  # their ids are numbers (series.anilist_id gave an int before API 42)


def given_ids(data: dict) -> dict[str, str]:
    """{site: id} of what a provider gave, leaving out the empty ones and AniList or MAL ids that aren't
    numbers (before API 42, int() refused them)."""
    out: dict[str, str] = {}
    for k, given in (data.get("ids") or {}).items():
        v, site = "" if given is None else str(given).strip(), id_site(k)
        if v and site and (site not in NUMERIC_SITES or v.isdigit()):
            out[site] = v
    return out


DOWN_MINUTES = 15
_down_until: dict[str, float] = {}  # provider id -> time.monotonic() when to try it again


def _is_down(pid: str) -> bool:
    return _down_until.get(pid, 0) > time.monotonic()


def _mark_down(p: Plugin | None, err: Exception) -> None:
    if p is None or isinstance(err, http.SearchRefused):
        return
    if not _is_down(p.id):
        log.warning("%s is not reachable (%s); skipping it for %d minutes", p.name, err, DOWN_MINUTES)
    _down_until[p.id] = time.monotonic() + DOWN_MINUTES * 60


class AllProvidersDown(Exception):
    """No provider could be reached; try again later instead of marking the series failed."""


class AllProvidersRefused(AllProvidersDown):
    """None is down, but none wanted to search either (http.SearchRefused): trying again later is no use. Its
    text is the first one's reason."""


@dataclass
class Trouble:
    """What kept other sources from adding to a series (look_up_others())."""

    down: list[str] = field(default_factory=list)  # the ids of those that can't be reached
    refused: list[str] = field(default_factory=list)  # why some didn't want to (http.SearchRefused)


class SourceDown(Exception):
    """A source this work can't do without isn't reachable now (`pid`): try it again later."""

    def __init__(self, pid: str) -> None:
        super().__init__(pid)
        self.pid = pid


def provider(pid: str | None) -> Plugin | None:
    return next((p for p in plugins.providers() if p.id == pid), None)


def in_order(db: Session, ps: Iterable[Plugin], own: list[str] | None = None) -> list[Plugin]:
    """Provider plugins in the owner's order (the metadata_order setting, Settings → Metadata, #502); a
    provider not in it (e.g. installed since) goes after those, AniList and MangaUpdates first, as before.
    `own`: an order that goes before it, e.g. a library's (#650); the ones not in that follow in the owner's."""
    saved = get_setting(db, "metadata_order", []) or []
    mine = [pid for pid in saved if isinstance(pid, str)]
    first = own or []

    def place(ids: list[str], pid: str) -> int:
        return ids.index(pid) if pid in ids else len(ids)

    return sorted(ps, key=lambda p: (place(first, p.id), place(mine, p.id), place(PRIMARY_ORDER, p.id)))


def ordered_providers(db: Session, series: Series | None = None) -> list[Plugin]:
    """The enabled provider plugins in the order they are tried: the first is the main source, the rest
    fallbacks (see in_order). `series`: only the ones used for it, in its order (its library may have its own
    sources, and its own order of them)."""
    if series is None:
        return in_order(db, plugins.providers())
    wanted = plugins.metadata_sources(db, series)
    used = [p for p in plugins.providers() if wanted is None or p.id in wanted]
    return in_order(db, used, plugins.metadata_order(db, series))


def main_provider(db: Session, series: Series | None = None) -> Plugin | None:
    """The source tried first (see ordered_providers)."""
    return next(iter(ordered_providers(db, series)), None)


def keep_loaded(db: Session) -> list[object]:
    """Read at once what uses(), ordered_providers() and the like ask for each series: the folders, the libraries and
    the owner's order. Keep the result while asking them about many series: the session forgets a row nobody holds, and
    then it's a few queries for every one of them."""
    prefetch_settings(db, ["metadata_order"])
    return [*db.query(Library), *db.query(Shelf)]


def uses(db: Session, series: Series, pids: frozenset[str] | None = None) -> bool:
    """Whether one of these sources (their ids) may be searched for the series by itself; without `pids`: whether
    any may."""
    wanted = plugins.metadata_sources(db, series)
    if wanted is None:
        return True
    return any(p.id in wanted for p in plugins.providers() if pids is None or p.id in pids)


# ---------------------------------------------------------------- applying


def prepare(
    db: Session,
    series: Series,
    data: dict,
    provider_id_name: str,
    provider_item_id: str,
    fresh: bool = False,
    new_entry: bool = False,
    only: frozenset[str] | None = None,
    trouble: Trouble | None = None,
) -> dict:
    """The network part of applying metadata: what the other sources have (and the MangaUpdates editions with it),
    then the cover. Call it before anything is written, then pass the result to apply(). SQLite lets one
    connection write at a time, so waiting on the network after the first write would hold up
    everything else (a manual match, saving reading progress) until the downloads finish.
    fresh: the series' metadata is cleared before apply() (manual match, upgrade); new_entry: the owner matches it
    with another entry, so the sources they took away from the one before count again; only, trouble: see
    look_up_others()."""
    others = look_up_others(db, series, data, provider_id_name, provider_item_id, fresh, new_entry, only, trouble)
    found = {source: d for source, (_, d) in others.items()}
    # another source that's added to many series: the covers they have aren't downloaded again
    keep = only is not None and provider_id_name not in only and series.poster_source == "provider"
    cover = None if keep else _download_cover(series, cover_url(db, series, data, found, fresh))
    mu = data if provider_id_name == "mangaupdates" else found.get("mangaupdates", {})
    return {"cover": cover, "others": others, "editions": mu.get("editions")}


def cover_url(
    db: Session, series: Series, data: dict, changed: Mapping[str, dict | None] | None = None, fresh: bool = False
) -> str | None:
    """The address of the series' cover: the main source's (`data`), else the first of its other sources' in order.
    `changed`: {provider id: its data now, None when it's taken away}, over what's kept; fresh: nothing kept counts."""
    by_source: dict[str, dict | None] = {}
    if not fresh:
        by_source = {r.source: r.data for r in series.source_rows if r.item_id}
    by_source.update(changed or {})
    used = [d for p in ordered_providers(db, series) if (d := by_source.get(p.id))]
    return combine.merge(data, used).get("cover_url")


def _download_cover(series: Series, url: str | None) -> bytes | None:
    """The cover at `url`; None when there's none, it can't be had, or the poster is the owner's."""
    if not url or "poster" in (series.locked_fields or []) or series.poster_source == "upload":
        return None
    try:
        return http.get_bytes(url)
    except http.ProviderError as e:
        log.warning("Could not use the cover for %s: %s", series.folder_name, e)
        return None


def look_up_others(
    db: Session,
    series: Series,
    data: dict,
    pid: str,
    item_id: str,
    fresh: bool = False,
    new_entry: bool = False,
    only: frozenset[str] | None = None,
    trouble: Trouble | None = None,
) -> dict[str, tuple[str, dict]]:
    """What the series' other sources have for it, next to `data`, the main one's (`pid`): {provider id: (its entry's
    id, what its fetch() gave)}. An entry is known from an earlier time or because another source names its id;
    otherwise it's searched by title, only in providers that say so (Plugin.combines) and only taken when it's
    certain (_same_series()). One that's down, or has a bug, is left out: it never keeps the main one's metadata away.
    fresh, new_entry: see prepare(). only: look in just these (their ids); what the rest gave before is kept by
    apply(). trouble: gets the ones that are down or refused."""
    trouble = trouble or Trouble()
    rows = {r.source: r.item_id for r in series.source_rows}
    taken_away = set() if new_entry else {source for source, item in rows.items() if item is None}
    known = _ids([(pid, item_id, data)])
    if fresh:
        rows = {}
    else:
        known = {**series.ids, **known}
    main = provider(pid)
    found: dict[str, tuple[str, dict]] = {}
    skipped = {pid, *taken_away}
    ps = [p for p in ordered_providers(db, series) if p.id not in skipped and (only is None or p.id in only)]
    # MangaUpdates last: a source before it may name its id, which is surer than its title
    for p in sorted(ps, key=lambda p: p.id == "mangaupdates"):
        item = rows.get(p.id) or known.get(id_site(p.id))
        by_title = main is not None and _by_title(p, main, _people(series, data))
        if not (item or by_title):
            continue
        if _is_down(p.id):
            trouble.down.append(p.id)
            continue
        try:
            got: object = None
            if item:
                try:
                    got = p.fetch(Context(p, db), item)
                except http.ProviderError as e:
                    # an id another site names may be of an entry that's gone: then it's searched like one without
                    if rows.get(p.id) or not by_title or isinstance(e, http.SearchRefused) or http.is_site_down(e):
                        raise
                    log.info("%s has no entry %s for %s: searched by title", p.name, item, series.folder_name)
                    known.pop(id_site(p.id), None)
                    item = None
            if not item:
                best = _same_series(db, series, p, data, known, same_author=main is None or not main.combines)
                if best is None:
                    continue
                item = best.provider_id
                got = best.data or p.fetch(Context(p, db), item)
            got = _checked(got)
        except http.ProviderError as e:
            log.info("%s skipped for %s: %s", p.name, series.folder_name, e)
            if isinstance(e, http.SearchRefused):
                trouble.refused.append(e.message)
            elif http.is_site_down(e):
                _mark_down(p, e)
                trouble.down.append(p.id)
            continue
        except Exception:  # a plugin's bug
            log.exception("%s failed for %s", p.name, series.folder_name)
            continue
        found[p.id] = (str(item), got)
        known = {**_ids([(p.id, str(item), got)]), **known}
    return found


def _checked(got: object) -> dict:
    """What another source gave, as it's kept (SeriesSource.data, JSON). ValueError when it can't be used."""
    try:
        data = json.loads(json.dumps(got, allow_nan=False))
    except TypeError as e:
        raise ValueError(str(e)) from e
    combine.check(data)
    return data


SAME_AUTHOR_SCORE = 80  # how well the title has to fit where the author does too
IN_BRACKETS = re.compile(r"\(([^()]+)\)")


def _person_keys(authors: object) -> set[str]:
    """The writers and artists, as combine.person_keys() compares them. One written with their circle, "Circle (Name)",
    counts as the name in the brackets."""
    given = authors if isinstance(authors, list) else []  # as a plugin gave them, not checked yet
    texts = lambda x: isinstance(x, dict) and all(isinstance(x.get(k) or "", str) for k in ("name", "role"))
    found = [c["name"] for c in creators(x for x in given if texts(x))]
    return {key for name in found for n in (name, *IN_BRACKETS.findall(name)) for key in combine.person_keys(n) if key}


def _people(series: Series, data: dict) -> set[str]:
    """_person_keys() of the series matched with `data`, as apply() leaves its authors."""
    return _person_keys(series.authors if "authors" in (series.locked_fields or []) else data.get("authors"))


def _by_title(p: Plugin, main: Plugin, people: set[str]) -> bool:
    """Whether a series matched with `main` may be searched by title in `p`. When `main` isn't for combining (a site
    of one kind of work, e.g. one-shots, whose titles others have too), only if its `people` are known: the entry has
    to be by one of them."""
    return p.combines and (main.combines or bool(people))


def _by_one_of(people: set[str], p: Plugin, db: Session, scored: list[tuple[int, Candidate]]) -> list:
    """Those of `scored` whose title fits and that are by one of `people`. Of a source whose search doesn't name the
    authors (MangaUpdates) only the best three are looked at, one request each."""
    out, asked = [], 0
    for sc, c in scored:
        if sc < SAME_AUTHOR_SCORE:
            break
        if not c.data:
            if asked == 3:
                continue
            asked += 1
            c.data = p.fetch(Context(p, db), c.provider_id)
        if people & _person_keys(c.data.get("authors")):
            out.append((sc, c))
    return out


def _same_series(
    db: Session, series: Series, p: Plugin, data: dict, known: dict[str, str], same_author: bool = False
) -> Candidate | None:
    """The entry `p` has for the series matched with `data`: one that names the same id on a site as `known` does
    ({site: id}), else a confident match by title among those that don't name another. `same_author`: it has to be by
    the same person too, and the title may then differ more. It's searched like in Fix match, by the folder's name."""
    locked = set(series.locked_fields or [])
    value = lambda f: getattr(series, f) if f in locked else data.get(f)  # as apply() leaves it
    given = (value("title_romaji"), value("title_english"), value("title_native"), *(value("synonyms") or []))
    titles = [x for x in given if x]
    if same_author:
        titles.insert(0, names.search_name(db, series.folder_name)[0])
    if not titles:
        return None
    year = value("start_year")
    maybe: list[Candidate] = []
    for c in p.search(Context(p, db), titles[0], year):
        theirs = given_ids(c.data or {})
        shared = theirs.keys() & known.keys()
        if any(theirs[site] == known[site] for site in shared):
            return c
        if not shared:
            maybe.append(c)
    novel = data.get("format") == "NOVEL" or _is_novel(db, series)
    score = lambda c: max(
        matcher.score(x, [c.title, *c.other_titles], year, c.year, c.format, novel) for x in titles[:3]
    )
    scored = sorted(((score(c), c) for c in maybe), key=lambda x: -x[0])
    if same_author:
        return matcher.pick(_by_one_of(_people(series, data), p, db, scored), SAME_AUTHOR_SCORE, 5)
    return matcher.pick(scored, 90, 5)


def _ids(sources: Iterable[tuple[str, str, dict]]) -> dict[str, str]:
    """{site: id} of these sources, each (provider id, its entry's id, its data). A source is right about its own
    site (the id it gave wins over the entry's: a MangaBaka entry merged into another gives the one it's now); of
    another site, the first one that names an id."""
    given = [(id_site(pid), {**given_ids({"ids": {pid: item}}), **given_ids(d)}) for pid, item, d in sources]
    out = {site: ids[site] for site, ids in given if site in ids}
    for _, ids in given:
        for site, v in ids.items():
            out.setdefault(site, v)
    return out


def _keep_others(
    db: Session, series: Series, pid: str, found: dict[str, tuple[str, dict]]
) -> list[tuple[str, str, dict]]:
    """Keep what look_up_others() found, and give every other source the series has now, in order: also one that
    wasn't reached this time, with what it gave before. One that isn't used for the series now adds nothing."""
    rows = {r.source: r for r in series.source_rows}
    if pid in rows:  # the main source now
        series.source_rows.remove(rows.pop(pid))
    for source, (item, data) in found.items():
        row = rows.get(source)
        if row is None:
            rows[source] = SeriesSource(source=source, item_id=item, data=data)
            series.source_rows.append(rows[source])
        elif row.item_id == item:
            row.data = data
        # else the owner took it away, or picked another entry, while it was looked up: that stays
    used = [p.id for p in ordered_providers(db, series)]
    for source in rows.keys() - set(used):
        set_meta(series, source, {})
    return [(r.source, r.item_id, r.data or {}) for s in used if (r := rows.get(s)) and r.item_id]


def other_sources(db: Session, series: Series) -> list[dict]:
    """The sources that add to the main one's metadata, in order: [{"provider", "id"}]."""
    rows = {r.source: r.item_id for r in series.source_rows if r.item_id}
    if not rows:
        return []
    return [{"provider": p.id, "id": rows[p.id]} for p in ordered_providers(db, series) if p.id in rows]


def _blank(field: str) -> Any:
    """A SERIES_FIELDS field without a value."""
    return [] if field in ("synonyms", "authors") else "UNKNOWN" if field == "publication_status" else None


def _without(people: list[dict], theirs: list[dict]) -> list[dict]:
    """These authors without the ones a source gave (`theirs`, in lower case). Its writers and artists go by name: a
    part of their role may have come from another source."""
    theirs_names = {p["name"] for p in creators(theirs)}
    return [
        x
        for x in people
        if x not in theirs and not (isinstance(x, dict) and str(x.get("name")).strip() in theirs_names)
    ]


def _forget_filled(series: Series, main: dict, other: dict) -> None:
    """Before the metadata is put together again: empty the fields that hold what `other` (a source's data) had
    filled in, where the main source's data doesn't have the field at all. apply() leaves such a field as it is, so
    the value would outlive its source."""
    locked = set(series.locked_fields or [])
    for f in SERIES_FIELDS:
        if f in main or f in locked or not other.get(f):
            continue
        if f == "synonyms":
            series.synonyms = [x for x in series.synonyms or [] if x not in other[f]]
        elif f == "authors":
            series.authors = _without(series.authors or [], lower_names(other[f]))
        elif getattr(series, f) == other[f]:
            setattr(series, f, _blank(f))
            if f in ("title_romaji", "title_english"):
                series.sort_title = (series.title_romaji or series.title_english or series.folder_name).lower()


def _spellings(db: Session, series: Series, others: list[dict]) -> dict[str, str]:
    """{tag_key: name}: how the other series' tags write the names these sources give, the most used spelling first
    (then the oldest). Tags no other series has don't count."""
    given = [n for d in others for n in [*(d.get("genres") or []), *(x["name"] for x in d.get("tags") or [])]]
    wanted = {combine.tag_key(n) for n in given}
    if not wanted:
        return {}
    tags = {
        tid: name
        for tid, name in db.query(Tag.id, Tag.name).filter(Tag.kind != "custom")
        if combine.tag_key(name) in wanted
    }
    uses_of = (
        db.query(SeriesTag.tag_id, func.count())
        .filter(SeriesTag.tag_id.in_(tags), SeriesTag.series_id != series.id)
        .group_by(SeriesTag.tag_id)
        .all()
    )
    out: dict[str, str] = {}
    for tid, _ in sorted(uses_of, key=lambda x: (-x[1], x[0])):
        out.setdefault(combine.tag_key(tags[tid]), tags[tid])
    return out


def _taken_away(series: Series, pid: str) -> bool:
    return any(r.source == pid and r.item_id is None for r in series.source_rows)


def fetch_editions(db: Session, series: Series, mu_id: str | None) -> list[dict] | None:
    """The editions MangaUpdates lists for the series (regular, kanzenban, omnibus...), or None
    when there's no MangaUpdates entry or it can't be reached (the ones found before are kept)."""
    mu = provider("mangaupdates")
    if mu is None or not mu_id or not uses(db, series, frozenset({mu.id})):
        return None
    try:
        return mu.fetch(Context(mu, db), mu_id).get("editions")
    except http.ProviderError as e:
        log.info("MangaUpdates editions skipped for %s: %s", series.folder_name, e)
        return None


def apply(
    db: Session,
    series: Series,
    data: dict,
    provider_id_name: str,
    provider_item_id: str,
    status: str = "manual",
    confidence: int | None = None,
    extras: dict | None = None,
) -> None:
    """Write the metadata: `data`, the main source's, with what the series' other sources add (combine.py). extras:
    what prepare() downloaded (the cover, the others' metadata, the editions)."""
    extras = extras or {}
    locked = set(series.locked_fields or [])
    for row in series.source_rows:
        _forget_filled(series, data, row.data or {})
    looked_up = extras.get("others") or {}
    others = _keep_others(db, series, provider_id_name, looked_up)
    for source, _, d in others:
        set_meta(series, source, d.get("extra"))
    set_meta(series, provider_id_name, data.get("extra"))
    # its id on every site the sources gave, and on their own sites
    for site, v in _ids([(provider_id_name, provider_item_id, data), *others]).items():
        series.set_external_id(site, v)
    add = [d for _, _, d in others]
    if series.external_id("mangaupdates") and "mangaupdates" not in (provider_id_name, *(s for s, _, _ in others)):
        # not reached, and matched before its metadata was kept: its link stays
        old = db.query(Link).filter_by(series_id=series.id, site="MangaUpdates")
        if not _taken_away(series, "mangaupdates"):
            add.append({"links": [{"site": link.site, "url": link.url} for link in old]})
    data = combine.merge(data, add, _spellings(db, series, add))
    for f in SERIES_FIELDS:
        if f not in locked and f in data:
            setattr(series, f, data[f])
    if "tags" not in locked:
        set_tags(db, series, data.get("genres") or [], data.get("tags") or [])
    if "links" not in locked:
        set_links(db, series, data.get("links") or [])
    series.metadata_source = {"provider": provider_id_name, "id": str(provider_item_id)}
    series.match_status = status
    series.match_confidence = confidence
    series.match_candidates = None
    series.matched_at = now()
    title = series.title_romaji or series.title_english
    if title:
        series.sort_title = title.lower()
    # not over a poster the owner uploaded or locked while the cover was downloaded
    if extras.get("cover") and "poster" not in locked and series.poster_source != "upload":
        try:
            save_poster_bytes(series, extras["cover"], "provider")
        except PosterError as e:
            log.warning("Could not use the cover for %s: %s", series.folder_name, e)
    # not those of a MangaUpdates entry the owner took away or replaced while it was looked up
    mu_now = {source: item for source, item, _ in others}.get("mangaupdates")
    mu_then = looked_up.get("mangaupdates", (None, {}))[0]
    if extras.get("editions") is not None and (
        provider_id_name == "mangaupdates" or (mu_now is not None and mu_now == mu_then)
    ):
        series.editions = extras["editions"]
    db.flush()  # the tags and meta just written
    rating.refresh(db, series)  # its content rating, from the new metadata (#404)


def add_links(db: Session, series: Series, links: list[dict]) -> None:
    have = {(link.site, link.url) for link in db.query(Link).filter_by(series_id=series.id)}
    for new in links:
        if (new["site"], new["url"]) not in have:  # also once each when `links` lists one twice
            have.add((new["site"], new["url"]))
            db.add(Link(series_id=series.id, site=new["site"], url=new["url"]))


def set_links(db: Session, series: Series, links: list[dict]) -> None:
    db.query(Link).filter_by(series_id=series.id).delete()
    db.flush()
    add_links(db, series, links)


MAX_META_KEY = 64


def meta_locked(series: Series, key: str) -> bool:
    locked = set(series.locked_fields or [])
    return "extra" in locked or f"extra:{key}" in locked


def _clean_meta(source: str | None, extra: Any) -> dict[str, Any]:
    """The keys and values of a provider's "extra" that can be kept: a key is text of 1 to 64 characters
    without spaces around it (" rating" and "rating" would be one), a value anything JSON can hold but None.
    The others are left out with a warning, so one odd value doesn't fail the whole match."""
    out: dict[str, Any] = {}
    for k, v in (extra if isinstance(extra, dict) else {}).items():
        if v is None:
            continue
        if not isinstance(k, str) or k != k.strip() or not 0 < len(k) <= MAX_META_KEY:
            log.warning(
                "%s: extra key %r left out (text of 1 to %d characters, no spaces around it)", source, k, MAX_META_KEY
            )
            continue
        try:
            json.dumps(v, allow_nan=False)
        except (TypeError, ValueError) as e:
            log.warning("%s: extra %r left out, not a JSON value (%s)", source, k, e)
            continue
        out[k] = v
    return out


def set_meta(series: Series, source: str | None, extra: Any) -> None:
    """Replace what `source` gave in its "extra" ({key: any JSON value}) with `extra`; source None: every
    source's (unmatching). The owner's locked ones stay ("extra", or "extra:<key>" in locked_fields)."""
    extra = _clean_meta(source, extra)
    have: set[str] = set()
    for row in list(series.meta_rows):
        if source not in (None, row.source):
            continue
        have.add(row.key)
        if meta_locked(series, row.key):
            continue
        if row.key in extra:
            if row.value != extra[row.key]:
                row.value = extra[row.key]
        else:
            series.meta_rows.remove(row)
    for key, value in extra.items():
        if key not in have and source is not None and not meta_locked(series, key):
            series.meta_rows.append(SeriesMeta(source=source, key=key, value=value))


def set_tags(db: Session, series: Series, genres: Iterable[str], tags: Iterable[dict]) -> None:
    """Replace provider genres/tags; the owner's custom tags are kept. Names are kept in lower case."""
    custom = {tid for (tid,) in db.query(Tag.id).filter_by(kind="custom")}
    old = db.query(SeriesTag).filter(SeriesTag.series_id == series.id)
    if custom:
        old = old.filter(SeriesTag.tag_id.not_in(custom))
    old.delete()
    db.flush()
    items = [("genre", {"name": g}) for g in genres] + [("tag", t) for t in tags]
    names = {item["name"].strip().lower() for _, item in items} - {""}
    existing = {t.name: t for t in db.query(Tag).filter(Tag.name.in_(names))} if names else {}
    seen: set[str] = set()
    for kind, item in items:
        name = item["name"].strip().lower()
        if not name or name in seen:
            continue
        seen.add(name)
        tag = existing.get(name)
        if tag is None:
            tag = Tag(name=name, kind=kind)
            db.add(tag)
            db.flush()
        if tag.id in custom:
            continue
        db.add(
            SeriesTag(series_id=series.id, tag_id=tag.id, rank=item.get("rank"), is_spoiler=bool(item.get("spoiler")))
        )


def clear_metadata(db: Session, series: Series) -> None:
    locked = set(series.locked_fields or [])
    for f in SERIES_FIELDS:
        if f not in locked:
            setattr(series, f, _blank(f))
    series.external_ids.clear()
    for row in [r for r in series.source_rows if r.item_id]:  # one the owner took away stays so
        series.source_rows.remove(row)
    series.editions = None  # another series' editions; the owner's pick (edition_volumes) stays
    if "tags" not in locked:
        set_tags(db, series, [], [])
    if "links" not in locked:
        set_links(db, series, [])
    set_meta(series, None, {})
    if series.poster_source == "provider":
        for p in (config.COVERS_DIR / f"{series.id}.jpg", config.COVERS_DIR / f"{series.id}_sm.webp"):
            p.unlink(missing_ok=True)
        series.poster_path, series.poster_source = None, "first_page"
    series.sort_title = series.folder_name.lower()
    series.metadata_source = None
    series.match_confidence = None
    series.matched_at = now()  # changes the poster URL so browsers reload it


# ---------------------------------------------------------------- matching


def _scored(
    candidates: Iterable[Candidate], query: str, year: int | None, novel: bool = False
) -> list[tuple[int, Candidate]]:
    out = [(matcher.score(query, [c.title, *c.other_titles], year, c.year, c.format, novel), c) for c in candidates]
    return sorted(out, key=lambda x: -x[0])


def _is_novel(db: Session, series: Series) -> bool:
    """Most of the series' books are text books (light novels), so it should match the novel."""
    from app.models import Book
    from app.scanner.archives import TEXT_BOOK

    formats = [f for (f,) in db.query(Book.format).filter(Book.series_id == series.id, Book.missing_since.is_(None))]
    return bool(formats) and sum(f == TEXT_BOOK for f in formats) * 2 > len(formats)


def _candidate_dict(pid: str, sc: int, c: Candidate) -> dict:
    return {
        "provider": pid,
        "provider_id": c.provider_id,
        "title": c.title,
        "other_titles": c.other_titles[:4],
        "year": c.year,
        "format": c.format,
        "status": c.status,
        # only from a source whose search answers with them (AniList, MangaBaka)
        "volumes": c.data.get("volumes_total"),
        "chapters": c.data.get("chapters_total"),
        "pages": c.pages,
        # who made it; None: the search didn't say (MangaUpdates), entry_creators() asks for it
        "creators": creators(c.data["authors"]) if "authors" in c.data else None,
        "url": c.url,
        "cover_url": c.cover_url,
        "score": sc,
    }


def entry_creators(db: Session, pid: str, item_id: str) -> list[dict]:
    """Who made a source's entry, for a search result that doesn't say."""
    p = provider(pid)
    if p is None:
        raise ValueError(t("This metadata source is not installed, or it's switched off."))
    return creators(p.fetch(Context(p, db), item_id).get("authors"))


SEARCHABLE = ("unmatched", "failed")  # the series automatic matching may match: no match yet, not ignored
MAX_CANDIDATES = 5  # kept for the owner to pick from when none was confident


def _lock_if(db: Session, series: Series, condition: ColumnElement[bool]) -> bool:
    """Whether the series is still there and `condition` holds. One UPDATE checks and takes the write lock, so
    nobody gets in between it and the commit; it changes nothing itself. Everything is then read again, with what
    was changed meanwhile."""
    db.flush()
    done = db.execute(
        update(Series)
        .where(Series.id == series.id, condition)
        .values(match_status=Series.match_status)
        .returning(Series.id),
        execution_options={"synchronize_session": False},
    ).first()
    db.expire_all()  # the series, and what says its sources (e.g. its library)
    return done is not None


def _lock_or_gone(db: Session, series: Series) -> None:
    """Before metadata is written, after the time on the network: what was changed meanwhile (e.g. a pick that was
    just matched, a new poster) is read again. ValueError when the series was deleted."""
    if not _lock_if(db, series, true()):
        raise ValueError(t("This series isn't in the library any more."))


def _claim(db: Session, series: Series, pids: frozenset[str] | None = None) -> bool:
    """Before automatic matching writes, after its time on the network: False when the owner matched or
    ignored the series meanwhile (their choice stays), or none of these sources (`pids`; None: any at all) is used
    for it any more."""
    if not _lock_if(db, series, Series.match_status.in_(SEARCHABLE)):
        log.info("%s was matched or ignored by hand meanwhile: left as it is", series.folder_name)
        return False
    if not uses(db, series, pids):
        log.info("%s isn't looked up there any more: left as it is", series.folder_name)
        return False
    return True


def _best_candidates(db: Session, series: Series, found: dict[str, list[dict]]) -> list[dict]:
    """The best of what each source found. `found`: by provider id, of the sources that answered now; one that
    wasn't searched, or was down, keeps the ones saved before."""
    before = series.match_candidates or []
    out: list[dict] = []
    for p in ordered_providers(db, series):
        out += found[p.id] if p.id in found else [c for c in before if c.get("provider") == p.id]
    return sorted(out, key=lambda c: -(c.get("score") or 0))[:MAX_CANDIDATES]


def auto_match(
    db: Session,
    series: Series,
    only: frozenset[str] | None = None,
    refused: list[str] | None = None,
    down: list[str] | None = None,
    search: frozenset[str] | None = None,
) -> bool | None:
    """Search the series' providers in order; accept a confident result, otherwise mark 'failed' with the best
    candidates of them all. `only`: search just these providers (their ids), also for what's added to the match.
    None: nothing was written, because the owner matched or ignored the series while it was searched, or its library
    doesn't use these sources.
    Raises AllProvidersDown when no provider answered (AllProvidersRefused when none is down either).
    `refused`: a list that gets the reasons of the sources that didn't want to search, whatever the others say.
    `down`: one that gets the ids of the sources that couldn't be reached, for a match also of those that would add
    to it. `search`: look for a match in just these of them; the others were searched before (they still add to it)."""
    if not uses(db, series, search or only):
        return None
    query, year = names.search_name(db, series.folder_name)
    threshold = int(get_setting(db, "match_threshold", 90))
    novel = _is_novel(db, series)
    found: dict[str, list[dict]] = {}  # by the sources that answered
    trouble = Trouble(down, refused) if down is not None and refused is not None else None
    down = [] if down is None else down
    refused = [] if refused is None else refused
    ordered = ordered_providers(db, series)
    order = [p for p in ordered if (only is None or p.id in only) and (search is None or p.id in search)]
    for p in order:
        if _is_down(p.id):
            down.append(p.id)
            continue
        try:
            cands = p.search(Context(p, db), query, year)
        except http.SearchRefused as e:
            refused.append(e.message)
            continue
        except http.ProviderError as e:
            _mark_down(p, e)
            down.append(p.id)
            continue
        scored = _scored(cands, query, year, novel)
        best = matcher.pick(scored, threshold)
        if best:
            try:
                data = best.data or p.fetch(Context(p, db), best.provider_id)
            except http.SearchRefused as e:
                refused.append(e.message)
                continue
            except http.ProviderError as e:
                if not http.is_site_down(e):
                    raise
                _mark_down(p, e)  # it went down since the search
                down.append(p.id)
                continue
            # "Try automatic match again" on a matched series: nothing of the entry before may join the new one
            again = series.metadata_source is not None
            if only and again:  # the same entry: what the sources that aren't asked now gave for it stays
                src = series.metadata_source or {}
                again = (src.get("provider"), src.get("id")) != (p.id, str(best.provider_id))
            main_down = ordered[0].id in down
            extras = prepare(db, series, data, p.id, best.provider_id, again, again, only, trouble)
            if not _claim(db, series, frozenset({p.id})):
                return None
            if again:
                clear_metadata(db, series)
                series.source_rows.clear()
            apply(db, series, data, p.id, best.provider_id, "auto", scored[0][0], extras)
            if main_down:
                # matched with a fallback only because the main source was down: try that again later
                series.metadata_source = {**(series.metadata_source or {}), "retry_primary": True}
            log.info("Matched %s -> %s (%s, %d%%)", series.folder_name, best.title, p.name, scored[0][0])
            return True
        found[p.id] = [_candidate_dict(p.id, sc, c) for sc, c in scored[:MAX_CANDIDATES]]
    if not found:
        if refused and not down:
            raise AllProvidersRefused(refused[0])
        raise AllProvidersDown()
    if not _claim(db, series, search or only):
        return None
    saved = _best_candidates(db, series, found)
    series.match_status = "failed"
    series.match_candidates = saved
    series.match_confidence = saved[0]["score"] if saved else 0
    rating.refresh(db, series)  # not matched now: only what its tags say (#404)
    log.info("No confident match for %s (best %s%%)", series.folder_name, series.match_confidence)
    return False


def search(db: Session, series: Series, provider_id_name: str, query: str) -> list[dict]:
    p = provider(provider_id_name)
    if p is None:
        raise ValueError(f"Unknown provider {provider_id_name}")
    _, year = names.search_name(db, series.folder_name)
    return [
        _candidate_dict(p.id, sc, c)
        for sc, c in _scored(p.search(Context(p, db), query, year), query, year, _is_novel(db, series))
    ]


def manual_match(
    db: Session,
    series: Series,
    provider_id_name: str | None = None,
    item_id: str | None = None,
    url: str | None = None,
    still_wanted: Callable[[Session, Series], bool] | None = None,
) -> bool:
    """Match the series to an entry the owner chose. `still_wanted`: for one that waited its turn (picks.py), asked
    after the network and before anything is written. False: nothing was written, because it said no, or the
    series was deleted or ignored meanwhile."""
    from app.metadata import picks

    if url:
        for p in plugins.providers():
            found = p.id_from_url(url)
            if found:
                provider_id_name, item_id = p.id, found
                break
        else:
            raise ValueError("Not an AniList, MangaUpdates or MangaBaka link")
    p = provider(provider_id_name)
    if p is None:
        raise ValueError(f"Unknown provider {provider_id_name}")
    if not item_id:
        raise ValueError("Give a link, or the provider's id of the series")
    data = p.fetch(Context(p, db), item_id)
    extras = prepare(db, series, data, p.id, item_id, fresh=True, new_entry=True)
    if still_wanted is None:
        picks.forget(series.id)  # this choice is newer than one that still waits
        _lock_or_gone(db, series)
    elif not _lock_if(db, series, Series.match_status != "ignored") or not still_wanted(db, series):
        return False
    clear_metadata(db, series)
    series.source_rows.clear()
    apply(db, series, data, p.id, item_id, "manual", 100, extras)
    return True


def unmatch(db: Session, series: Series, ignore: bool = False) -> None:
    from app.metadata import picks

    picks.forget(series.id)
    _lock_or_gone(db, series)
    clear_metadata(db, series)
    series.source_rows.clear()
    series.match_candidates = None
    series.match_status = "ignored" if ignore else "unmatched"
    db.flush()
    rating.refresh(db, series)  # no metadata: unrated (unless tags were locked)


def _main_is_kept(series: Series, only: frozenset[str] | None) -> bool:
    """Whether looking in `only` needn't fetch the series' main source (not one of them) again: no other source added
    anything yet, so what the series has is what that one gave. Nor is its cover missing, whose address isn't kept."""
    main = (series.metadata_source or {}).get("provider")
    has_cover = series.poster_source in ("provider", "upload") or "poster" in (series.locked_fields or [])
    return bool(only) and main not in (only or ()) and has_cover and not any(r.item_id for r in series.source_rows)


def _kept_data(db: Session, series: Series) -> dict:
    """The main source's data out of what the series has, like its fetch() gave it (see _main_is_kept())."""
    data: dict[str, Any] = {f: v for f in SERIES_FIELDS if (v := getattr(series, f)) not in (None, "", [])}
    data |= {"genres": [], "tags": [], "ids": series.ids}
    rows = db.query(Tag.name, Tag.kind, SeriesTag.rank, SeriesTag.is_spoiler).join(
        SeriesTag, SeriesTag.tag_id == Tag.id
    )
    for name, kind, rank, spoiler in rows.filter(SeriesTag.series_id == series.id, Tag.kind != "custom"):
        if kind == "genre":
            data["genres"].append(name)
        else:
            data["tags"].append({"name": name, "rank": rank, "spoiler": spoiler})
    links = db.query(Link).filter_by(series_id=series.id).order_by(Link.id)
    data["links"] = [{"site": x.site, "url": x.url} for x in links]
    data["extra"] = series.meta.get((series.metadata_source or {}).get("provider"), {})
    return data


def refresh(db: Session, series: Series, only: frozenset[str] | None = None, trouble: Trouble | None = None) -> None:
    """Fetch a matched series' metadata again. `only`: of the sources next to its main one, look in just these;
    when it's a single one, nothing is written if it's down or refuses. The main one isn't fetched then if what it gave
    is known (_main_is_kept()). `trouble`: see look_up_others()."""
    trouble = trouble or Trouble()
    src = series.metadata_source
    if not src:
        raise ValueError("This series has no metadata source yet; use Fix match.")
    p = provider(src["provider"])
    if p is None:
        raise ValueError(f"Provider {src['provider']} is not installed or disabled")
    kept, fetched_at = _main_is_kept(series, only), series.matched_at
    data = _kept_data(db, series) if kept else p.fetch(Context(p, db), src["id"])
    extras = prepare(db, series, data, p.id, src["id"], only=only, trouble=trouble)
    if only and len(only) == 1 and (trouble.down or trouble.refused):
        return
    if kept and not extras["others"]:
        return  # nothing new
    _lock_or_gone(db, series)
    if series.metadata_source != src or (kept and not _main_is_kept(series, only)):
        return  # matched with something else, or another source added, meanwhile
    apply(db, series, data, p.id, src["id"], series.match_status, series.match_confidence, extras)
    series.metadata_source = src  # with its "retry_primary"
    if kept:
        series.matched_at = fetched_at  # the main source's metadata isn't newer than it was


def can_look_up(db: Session, series: Series, only: frozenset[str] | None = None, missing: bool = False) -> bool:
    """Whether look_up() has something to ask for this matched series. `missing`: only when a source (of `only`, or
    any that's used for it) hasn't given anything for it yet. One the owner took away doesn't count."""
    main = provider((series.metadata_source or {}).get("provider"))
    if main is None:
        return False
    if not missing and (only is None or main.id in only):
        return True
    rows = {r.source: r.item_id for r in series.source_rows}
    people = set() if main.combines else _person_keys(series.authors)
    for p in ordered_providers(db, series):
        if p.id == main.id or (only is not None and p.id not in only):
            continue
        if p.id in rows:
            if rows[p.id] is not None and not missing:
                return True
        elif _by_title(p, main, people) or series.external_id(id_site(p.id)):
            return True
    return False


def only_by_hand(db: Session, series: Series, only: frozenset[str]) -> bool:
    """Whether can_look_up() left this matched series out although one of `only` gave nothing for it yet: that source
    isn't for combining, or the main one isn't and names no author (_by_title()), so only the owner can add it, in Fix
    match."""
    main = provider((series.metadata_source or {}).get("provider"))
    if main is None:
        return False
    known = {main.id, *(r.source for r in series.source_rows)}
    people = set() if main.combines else _person_keys(series.authors)
    return any(
        p.id in only and p.id not in known and not _by_title(p, main, people) for p in ordered_providers(db, series)
    )


def missing_from(db: Session, pid: str) -> ColumnElement[bool]:
    """SQL condition on Series: this source gave nothing for it yet, whether it's matched elsewhere or not at all. Also
    where only the owner can add the source, in Fix match: a Search again leaves those out (can_look_up(),
    only_by_hand()). Not where the owner took the source away or wants no match.
    The sources picked for a library count, not what another plugin's metadata_sources() says: that one is asked
    series by series, which is too slow for a list. Nothing for a source that isn't installed or is switched off."""
    if provider(pid) is None:
        return false()
    main = func.coalesce(Series.metadata_source["provider"].as_string(), "")
    # also a row without an entry: the owner took the source away
    known = exists().where(SeriesSource.series_id == Series.id, SeriesSource.source == pid)
    matched = and_(Series.match_status.in_(rating.MATCHED), main != pid, ~known)
    missing = or_(Series.match_status.in_(SEARCHABLE), matched)
    # without the Libraries plugin every series is searched in all sources
    if any("shelf" in x.list_params for x in plugins.enabled()):
        without = [s.id for s in db.query(Shelf) if s.metadata_sources is not None and pid not in s.metadata_sources]
        if without:
            folder = select(Library.shelf_id).where(Library.id == Series.library_id).scalar_subquery()
            shelf = func.coalesce(Series.shelf_id, folder)
            missing = and_(missing, or_(shelf.is_(None), shelf.not_in(without)))
    return missing


def look_up(
    db: Session, series: Series, only: frozenset[str] | None = None, refused: list[str] | None = None
) -> list[str]:
    """Search again for a matched series: it keeps its match, and its other sources (`only`: just these) add
    what they have. SourceDown when its main source, or the only one in `only`, can't be reached: nothing is written
    then. Otherwise gives the ids of the other sources that couldn't be reached, to ask them later.
    `refused`: gets the reasons of the sources that didn't want to search."""
    main = provider((series.metadata_source or {}).get("provider"))
    alone = next(iter(only)) if only and len(only) == 1 else None
    for pid in (main.id if main and not _main_is_kept(series, only) else None, alone):
        if pid and _is_down(pid):
            raise SourceDown(pid)
    trouble = Trouble()
    try:
        refresh(db, series, only, trouble)
    except http.SearchRefused as e:
        trouble.refused.append(e.message)
    except http.ProviderError as e:  # its main source's: the others' are in `trouble`
        if main is None or not http.is_site_down(e):
            raise
        _mark_down(main, e)
        raise SourceDown(main.id) from e
    if refused is not None:
        refused += trouble.refused
    if alone and trouble.down:
        raise SourceDown(alone)
    return trouble.down


def set_other_source(db: Session, series: Series, pid: str, item_id: str | None) -> None:
    """The owner adds an entry of another source to the series' metadata (Fix match), in place of the one it had
    there; None: takes that source away, and it isn't looked up for the series again. The main source's metadata is
    fetched again, as what the others had added isn't kept apart from it."""
    src = series.metadata_source
    if not src:
        raise ValueError(t("Match the series first: this adds to the metadata it has."))
    main = provider(src["provider"])
    if main is None:
        raise ValueError(t("This metadata source is not installed, or it's switched off."))
    if pid == main.id:
        raise ValueError(t("This is the series' main source."))
    data = main.fetch(Context(main, db), src["id"])
    new: dict = {}
    if item_id is not None:
        p = provider(pid)
        if p is None or not uses(db, series, frozenset({pid})):
            raise ValueError(t("This metadata source is not used for the series."))
        try:
            new = _checked(p.fetch(Context(p, db), item_id))
        except ValueError as e:
            log.warning("%s: %s", p.name, e)
            raise ValueError(t("{name} gave an answer that can't be used.", name=p.name)) from e
    # the poster too, when it's one the other sources give (the main one has none)
    url = cover_url(db, series, data, {pid: new or None})
    cover = _download_cover(series, url) if url != cover_url(db, series, data) else None
    _lock_or_gone(db, series)
    if series.metadata_source != src:
        raise ValueError(t("The series was matched with something else meanwhile."))
    before = cover_url(db, series, data)
    row = next((r for r in series.source_rows if r.source == pid), None)
    if row is None:
        row = SeriesSource(source=pid)
        series.source_rows.append(row)
    # the ids the entry before gave (apply() sets again the ones the others name too)
    for site, v in _ids([(pid, row.item_id or "", row.data or {})]).items():
        if series.external_id(site) == v:
            series.set_external_id(site, None)
    series.set_external_id(id_site(pid), None)
    set_meta(series, pid, {})
    if pid == "mangaupdates":
        series.editions = new.get("editions")
    _forget_filled(series, data, row.data or {})
    row.item_id, row.data = item_id, new or None
    after = cover_url(db, series, data)
    if after != before and series.poster_source == "provider" and "poster" not in (series.locked_fields or []):
        remove_poster(series)  # it was another entry's; apply() puts the new one in its place, if there is one
    extras = {"cover": cover if after == url else None}  # another source may have changed meanwhile
    apply(db, series, data, main.id, src["id"], series.match_status, series.match_confidence, extras)
    series.metadata_source = src  # with its "retry_primary"


def fill_editions(db: Session, series: Series) -> None:
    """A series matched before editions were stored: look them up once (a background job)."""
    if series.editions is not None or not series.external_id("mangaupdates"):
        return
    if _taken_away(series, "mangaupdates") or not uses(db, series, frozenset({"mangaupdates"})):
        return
    found = fetch_editions(db, series, series.external_id("mangaupdates"))
    if found is None:
        raise http.ProviderError("MangaUpdates is not reachable")  # tried again at the next start
    series.editions = found


def upgrade_to_primary(db: Session, series: Series) -> bool:
    """Series matched via a fallback while the main source was down: switch to the main source (the one
    first now) if it now matches."""
    p = main_provider(db, series)
    src = series.metadata_source or {}
    if p is None or not src.get("retry_primary") or series.match_status != "auto":
        return False
    if src.get("provider") == p.id:  # the owner made its fallback the main source meanwhile
        series.metadata_source = {k: v for k, v in src.items() if k != "retry_primary"}
        return False
    query, year = names.search_name(db, series.folder_name)
    scored = _scored(p.search(Context(p, db), query, year), query, year)  # raises ProviderError if still down
    best = matcher.pick(scored, int(get_setting(db, "match_threshold", 90)))
    if best is None:
        series.metadata_source = {k: v for k, v in src.items() if k != "retry_primary"}
        return False
    data = best.data or p.fetch(Context(p, db), best.provider_id)
    extras = prepare(db, series, data, p.id, best.provider_id, fresh=True)  # looks up the other sources again
    _lock_or_gone(db, series)
    if series.metadata_source != src:
        return False  # matched with something else meanwhile
    clear_metadata(db, series)
    apply(db, series, data, p.id, best.provider_id, "auto", scored[0][0], extras)
    log.info("Upgraded %s to %s metadata", series.folder_name, p.name)
    return True
