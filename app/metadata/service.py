"""Apply provider metadata to a series: matching, manual match, unmatch, refresh, posters."""

import json
import logging
import time
from collections.abc import Callable, Iterable
from typing import Any

from sqlalchemy import ColumnElement, true, update
from sqlalchemy.orm import Session

from app import config
from app.db import get_setting
from app.i18n import t
from app.metadata import http, matcher, rating
from app.models import Link, Series, SeriesMeta, SeriesTag, Tag
from app.plugins import Candidate, Context, Plugin, manager as plugins
from app.posters import PosterError, save_poster_bytes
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


def uses(db: Session, series: Series, pid: str | None = None) -> bool:
    """Whether this source may be searched for the series by itself; without `pid`: whether any may."""
    wanted = plugins.metadata_sources(db, series)
    if wanted is None:
        return True
    return pid in wanted if pid else any(p.id in wanted for p in plugins.providers())


# ---------------------------------------------------------------- applying


def prepare(db: Session, series: Series, data: dict, provider_id_name: str, fresh: bool = False) -> dict:
    """The network part of applying metadata: the cover, the MangaUpdates lookup and editions.
    Call it before anything is written, then pass the result to apply(). SQLite lets one
    connection write at a time, so waiting on the network after the first write would hold up
    everything else (a manual match, saving reading progress) until the downloads finish.
    fresh: the series' metadata is cleared before apply() (manual match, upgrade)."""
    locked = set(series.locked_fields or [])
    cover = None
    if data.get("cover_url") and "poster" not in locked and series.poster_source != "upload":
        try:
            cover = http.get_bytes(data["cover_url"])
        except http.ProviderError as e:
            log.warning("Could not use the cover for %s: %s", series.folder_name, e)
    secondary = None
    given = given_ids(data)
    has_mu = given.get("mangaupdates") or (not fresh and series.external_id("mangaupdates"))
    if provider_id_name != "mangaupdates" and not has_mu:
        value = lambda f: getattr(series, f) if f in locked else data.get(f)  # as apply() leaves it
        titles = [
            t
            for t in (value("title_romaji"), value("title_english"), value("title_native"), *(value("synonyms") or []))
            if t
        ]
        secondary = find_secondary(db, series, titles, value("start_year"))
    mu_id = (
        given.get("mangaupdates")
        or (secondary and secondary.provider_id)
        or (None if fresh else series.external_id("mangaupdates"))
    )
    found = data.get("editions") if provider_id_name == "mangaupdates" else fetch_editions(db, series, mu_id)
    return {"cover": cover, "secondary": secondary, "editions": found}


def fetch_editions(db: Session, series: Series, mu_id: str | None) -> list[dict] | None:
    """The editions MangaUpdates lists for the series (regular, kanzenban, omnibus...), or None
    when there's no MangaUpdates entry or it can't be reached (the ones found before are kept)."""
    mu = provider("mangaupdates")
    if mu is None or not mu_id or not uses(db, series, mu.id):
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
    """Write the metadata. extras: what prepare() downloaded (cover, MangaUpdates match)."""
    extras = extras or {}
    locked = set(series.locked_fields or [])
    for f in SERIES_FIELDS:
        if f not in locked and f in data:
            setattr(series, f, data[f])
    # its id on every site the provider gave, and on the provider's own site when it didn't say (the id
    # it gave wins: a MangaBaka entry merged into another one gives the one it's now)
    own = given_ids({"ids": {provider_id_name: provider_item_id}})  # the same key and checks as the rest
    for site, v in {**own, **given_ids(data)}.items():
        if v not in (None, ""):
            series.set_external_id(site, v)
    if "tags" not in locked:
        set_tags(db, series, data.get("genres") or [], data.get("tags") or [])
    if "links" not in locked:
        keep = []  # a refresh keeps the MangaUpdates link found earlier (it isn't looked up again)
        if series.external_id("mangaupdates") and provider_id_name != "mangaupdates":
            keep = [
                {"site": link.site, "url": link.url}
                for link in db.query(Link).filter_by(series_id=series.id, site="MangaUpdates")
            ]
        set_links(db, series, (data.get("links") or []) + keep)
    set_meta(series, provider_id_name, data.get("extra"))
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
    if extras.get("editions") is not None:
        series.editions = extras["editions"]
    mu = extras.get("secondary")
    if mu:
        series.set_external_id("mangaupdates", mu.provider_id)
        add_links(db, series, [{"site": "MangaUpdates", "url": mu.url}] if mu.url else [])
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
    """Replace provider genres/tags; the owner's custom tags are kept."""
    custom = {tid for (tid,) in db.query(Tag.id).filter_by(kind="custom")}
    old = db.query(SeriesTag).filter(SeriesTag.series_id == series.id)
    if custom:
        old = old.filter(SeriesTag.tag_id.not_in(custom))
    old.delete()
    db.flush()
    items = [("genre", {"name": g}) for g in genres] + [("tag", t) for t in tags]
    names = {item["name"].strip() for _, item in items} - {""}
    existing = {t.name: t for t in db.query(Tag).filter(Tag.name.in_(names))} if names else {}
    seen: set[str] = set()
    for kind, item in items:
        name = item["name"].strip()
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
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
            setattr(series, f, [] if f in ("synonyms", "authors") else None)
    if "publication_status" not in locked:
        series.publication_status = "UNKNOWN"
    series.external_ids.clear()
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
        "url": c.url,
        "cover_url": c.cover_url,
        "score": sc,
    }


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


def _claim(db: Session, series: Series, pid: str | None = None) -> bool:
    """Before automatic matching writes, after its time on the network: False when the owner matched or
    ignored the series meanwhile (their choice stays), or this source (`pid`; None: any at all) isn't used for
    it any more."""
    if not _lock_if(db, series, Series.match_status.in_(SEARCHABLE)):
        log.info("%s was matched or ignored by hand meanwhile: left as it is", series.folder_name)
        return False
    if not uses(db, series, pid):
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


def auto_match(db: Session, series: Series, only: str | None = None, refused: list[str] | None = None) -> bool | None:
    """Search the series' providers in order; accept a confident result, otherwise mark 'failed' with the best
    candidates of them all. `only`: search just this provider (its id). None: nothing was written, because the
    owner matched or ignored the series while it was searched, or its library doesn't use these sources.
    Raises AllProvidersDown when no provider answered (AllProvidersRefused when none is down either).
    `refused`: a list that gets the reasons of the sources that didn't want to search, whatever the others say."""
    if not uses(db, series, only):
        return None
    query, year = matcher.clean_query(series.folder_name)
    threshold = int(get_setting(db, "match_threshold", 90))
    novel = _is_novel(db, series)
    found: dict[str, list[dict]] = {}  # by the sources that answered
    down: list[str] = []
    refused = [] if refused is None else refused
    order = [p for p in ordered_providers(db, series) if only in (None, p.id)]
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
            data = best.data or p.fetch(Context(p, db), best.provider_id)
            extras = prepare(db, series, data, p.id)
            if not _claim(db, series, p.id):
                return None
            apply(db, series, data, p.id, best.provider_id, "auto", scored[0][0], extras)
            if order[0].id in down:
                # matched with a fallback only because the main source was down: try that again later
                series.metadata_source = {**(series.metadata_source or {}), "retry_primary": True}
            log.info("Matched %s -> %s (%s, %d%%)", series.folder_name, best.title, p.name, scored[0][0])
            return True
        found[p.id] = [_candidate_dict(p.id, sc, c) for sc, c in scored[:MAX_CANDIDATES]]
    if not found:
        if refused and not down:
            raise AllProvidersRefused(refused[0])
        raise AllProvidersDown()
    if not _claim(db, series, only):
        return None
    saved = _best_candidates(db, series, found)
    series.match_status = "failed"
    series.match_candidates = saved
    series.match_confidence = saved[0]["score"] if saved else 0
    rating.refresh(db, series)  # not matched now: only what its tags say (#404)
    log.info("No confident match for %s (best %s%%)", series.folder_name, series.match_confidence)
    return False


def find_secondary(db: Session, series: Series, titles: list[str], year: int | None) -> Candidate | None:
    """After an AniList match: the MangaUpdates entry for the link/ID, if it's a confident match."""
    mu = provider("mangaupdates")
    if mu is None or not titles or not uses(db, series, mu.id):
        return None
    try:
        cands = mu.search(Context(mu, db), titles[0], year)
    except http.ProviderError as e:
        log.info("MangaUpdates lookup skipped for %s: %s", series.folder_name, e)
        return None
    scored = sorted(
        ((max(matcher.score(t, [c.title, *c.other_titles], year, c.year) for t in titles[:3]), c) for c in cands),
        key=lambda x: -x[0],
    )
    return matcher.pick(scored, 90, 5)


def search(db: Session, series: Series, provider_id_name: str, query: str) -> list[dict]:
    p = provider(provider_id_name)
    if p is None:
        raise ValueError(f"Unknown provider {provider_id_name}")
    _, year = matcher.clean_query(series.folder_name)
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
    extras = prepare(db, series, data, p.id, fresh=True)
    if still_wanted is None:
        picks.forget(series.id)  # this choice is newer than one that still waits
        _lock_or_gone(db, series)
    elif not _lock_if(db, series, Series.match_status != "ignored") or not still_wanted(db, series):
        return False
    clear_metadata(db, series)
    apply(db, series, data, p.id, item_id, "manual", 100, extras)
    return True


def unmatch(db: Session, series: Series, ignore: bool = False) -> None:
    from app.metadata import picks

    picks.forget(series.id)
    _lock_or_gone(db, series)
    clear_metadata(db, series)
    series.match_candidates = None
    series.match_status = "ignored" if ignore else "unmatched"
    db.flush()
    rating.refresh(db, series)  # no metadata: unrated (unless tags were locked)


def refresh(db: Session, series: Series) -> None:
    src = series.metadata_source
    if not src:
        raise ValueError("This series has no metadata source yet; use Fix match.")
    p = provider(src["provider"])
    if p is None:
        raise ValueError(f"Provider {src['provider']} is not installed or disabled")
    data = p.fetch(Context(p, db), src["id"])
    extras = prepare(db, series, data, p.id)
    _lock_or_gone(db, series)
    if series.metadata_source != src:
        return  # matched with something else meanwhile
    apply(db, series, data, p.id, src["id"], series.match_status, series.match_confidence, extras)


def fill_editions(db: Session, series: Series) -> None:
    """A series matched before editions were stored: look them up once (a background job)."""
    if series.editions is not None or not series.external_id("mangaupdates"):
        return
    if not uses(db, series, "mangaupdates"):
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
    query, year = matcher.clean_query(series.folder_name)
    scored = _scored(p.search(Context(p, db), query, year), query, year)  # raises ProviderError if still down
    best = matcher.pick(scored, int(get_setting(db, "match_threshold", 90)))
    if best is None:
        series.metadata_source = {k: v for k, v in src.items() if k != "retry_primary"}
        return False
    data = best.data or p.fetch(Context(p, db), best.provider_id)
    extras = prepare(db, series, data, p.id, fresh=True)  # looks up the MangaUpdates link again
    _lock_or_gone(db, series)
    if series.metadata_source != src:
        return False  # matched with something else meanwhile
    clear_metadata(db, series)
    apply(db, series, data, p.id, best.provider_id, "auto", scored[0][0], extras)
    log.info("Upgraded %s to %s metadata", series.folder_name, p.name)
    return True
