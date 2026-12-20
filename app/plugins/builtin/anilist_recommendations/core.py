"""What AniList and MangaBaka recommend for a series, asked for once and kept with the series
(ctx.set_series_data) until it is older than the plugin's setting "days":

- key "recs": AniList's readers' recommendations (graphql.anilist.co);
- key "mb": MangaBaka's entry for the series, its "Similar series" (shared tags) and its "Readers also
  like" (shared library activity), from api.mangabaka.org.

combine() makes one "If you liked this" list of AniList's recommendations and MangaBaka's similar series:
a series both name is shown once, with what one of them lacks (a cover, the year, the ids) taken from the
other. Covers saved on the server go to ctx.cache_dir / "covers", one file per row key: the AniList id, or
"mb<MangaBaka id>" for a series only MangaBaka names."""

import re
import threading
import time
from collections.abc import Callable, Collection
from itertools import zip_longest
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.plugins import Context
from app.plugins.sdk import Series

URL = "https://graphql.anilist.co"
QUERY = """query ($id: Int) { Media(id: $id, type: MANGA) {
  recommendations(sort: [RATING_DESC, ID], perPage: 25) { nodes { rating mediaRecommendation {
    id type isAdult siteUrl format countryOfOrigin status chapters volumes startDate { year }
    title { romaji english native } coverImage { large }
  } } } } }"""
# what AniList's answer saved for a series is (with "for"): saves of an older QUERY are asked for again,
# so a new field shows on the next view, not once the old save expires
ANILIST_SAVE = 2
MB_API = "https://api.mangabaka.org/v1"
MB_LIMIT = 24  # the most MangaBaka gives per rail
# MangaBaka's original language -> AniList's countryOfOrigin, as the MangaBaka provider maps it
MB_COUNTRIES = {"ja": "JP", "ko": "KR", "zh": "CN", "zh-hk": "CN", "zh-tw": "TW"}
# MangaBaka's status -> AniList's (the app's publication_status), as the MangaBaka provider maps it
MB_STATUSES = {
    "releasing": "RELEASING",
    "completed": "FINISHED",
    "hiatus": "HIATUS",
    "cancelled": "CANCELLED",
    "upcoming": "NOT_YET_RELEASED",
}
MU_SLUG = re.compile(r"(?=[0-9a-z]*[a-z])[0-9a-z]{1,13}")  # a MangaUpdates link id: base 36, has a letter
KEY, MB_KEY = "recs", "mb"
# what reading a site's answer raises when it isn't the shape expected (a list for an object, text for a
# number): turned into ProviderError, so it's logged and retried like the site being down, not a 500
UNEXPECTED = (AttributeError, TypeError, KeyError, ValueError)
# a row's details, from either site (the one that lacks one takes the other's)
DETAILS = ("format", "country", "year", "status", "volumes", "chapters", "cover")
RETRY_AFTER_FAILURE = 15 * 60  # a site didn't answer: ask again after this many seconds, not on every view
TITLE_ORDER = {
    "english": ("english", "romaji", "native"),
    "romaji": ("romaji", "english", "native"),
    "native": ("native", "romaji", "english"),
}
ROW_KEY = re.compile(r"(?:mb)?\d{1,12}")  # a row's key: an AniList id, or mb + a MangaBaka id
COVER_HOSTS = ("anilist.co", "mangabaka.dev")  # only these sites' pictures are downloaded
# the start of each picture format the covers come in, and the file ending it's saved with
IMAGE_TYPES = {b"\xff\xd8\xff": ".jpg", b"\x89PNG": ".png", b"GIF8": ".gif", b"RIFF": ".webp"}
MEDIA_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp"}

_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock(series_id: int) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(series_id, threading.Lock())


def kept[T](
    ctx: Context,
    series: Series,
    key: str,
    ref: str,
    ask: Callable[[Context], T],
    days: int,
    empty: T,
    older: Collection[object] = (),
) -> T:
    """The value saved under `key` while it's fresh and for the same `ref` (what it was asked for), else
    ask(ctx) saved for `days`. When the site can't be reached, the saved value (or `empty`) until it's
    tried again a little later. `older`: what an earlier version saved the same answer for (e.g. the
    bare AniList id before ANILIST_SAVE): never fresh, but kept while the site can't be reached."""

    def fresh(saved: dict | None) -> bool:
        return bool(saved and saved.get("for") == ref and saved.get("until", 0) > time.time())

    saved = ctx.get_series_data(series, key)
    if fresh(saved):
        return saved["items"]
    with _lock(series.id):  # two views of one series at once ask once
        ctx.db.expire_all()
        saved = ctx.get_series_data(series, key)
        if fresh(saved):
            return saved["items"]
        usable = saved and (saved.get("for") == ref or saved.get("for") in older)
        old = saved["items"] if usable else empty
        try:
            items, until = ask(ctx), time.time() + days * 86400
        except ctx.http.ProviderError as e:
            ctx.log.warning("No recommendations (%s) for %s: %s", key, series.folder_name, e)
            # kept only until the retry, so an older version's save is replaced once the site answers
            items, until = old, time.time() + RETRY_AFTER_FAILURE
        ctx.set_series_data(series, key, {"for": ref, "until": until, "items": items})
        ctx.db.commit()
        return items


# --- AniList ---------------------------------------------------------------------------------------
def ask_anilist(ctx: Context, anilist_id: int) -> list[dict]:
    """The recommendations AniList has for this manga, best rated first. [] when AniList doesn't know it.
    Raises ctx.http.ProviderError when it can't be reached."""
    try:
        r = ctx.http.post_json(URL, {"query": QUERY, "variables": {"id": int(anilist_id)}}, retries=1)
    except ctx.http.ProviderError as e:
        if e.status == 404:  # no such manga (any more)
            return []
        raise
    try:
        return _anilist_items(ctx, r)
    except UNEXPECTED as e:
        ctx.log.warning("AniList: an answer of an unexpected shape: %r", e)
        raise ctx.http.ProviderError("AniList: an answer of an unexpected shape") from e


def _anilist_items(ctx: Context, r: dict) -> list[dict]:
    media = (r.get("data") or {}).get("Media")
    if r.get("errors") and not media:
        raise ctx.http.ProviderError("AniList: " + "; ".join(e.get("message", "?") for e in r["errors"]))
    items: list[dict] = []
    for node in ((media or {}).get("recommendations") or {}).get("nodes") or []:
        m = node.get("mediaRecommendation")
        if not m or m.get("type") not in (None, "MANGA"):
            continue
        items.append(
            {
                "id": m["id"],
                "rating": node.get("rating") or 0,
                "adult": bool(m.get("isAdult")),
                "title": m.get("title") or {},
                "format": m.get("format"),
                "country": m.get("countryOfOrigin"),
                "year": (m.get("startDate") or {}).get("year"),
                "status": m.get("status"),
                "chapters": m.get("chapters"),
                "volumes": m.get("volumes"),
                "cover": (m.get("coverImage") or {}).get("large"),
                "url": m.get("siteUrl"),
            }
        )
    return items


def site_id(series: Series, site: str) -> int | None:
    """The series' id on `site` ("anilist", "mal", "mangabaka") as a number, or None."""
    v = series.external_id(site)
    return int(v) if v and v.isdigit() else None


def recommendations(ctx: Context, series: Series, days: int) -> list[dict]:
    """AniList's recommendations for the series (none when it isn't matched on AniList)."""
    al = site_id(series, "anilist")
    if not al:
        return []
    # saved before ANILIST_SAVE: "for" was the bare id (and 1.0's items lack status and totals)
    return kept(ctx, series, KEY, f"{ANILIST_SAVE}:{al}", lambda c: ask_anilist(c, al), days, [], (al, str(al)))


# --- MangaBaka -------------------------------------------------------------------------------------
def mangabaka_ref(series: Series) -> tuple[str, int] | None:
    """How to find the series on MangaBaka: ("mb", its id) when that's known (it was matched there), else
    the AniList or MyAnimeList id MangaBaka can look it up by; None when there's nothing to go by."""
    for site, kind in (("mangabaka", "mb"), ("anilist", "anilist"), ("mal", "my-anime-list")):
        found = site_id(series, site)
        if found:
            return kind, found
    return None


def _mb_get(ctx: Context, path: str, **params: object) -> Any:
    """MangaBaka's `data`; None when it doesn't know what was asked for."""
    try:
        r = ctx.http.get_json(f"{MB_API}{path}", params=params or None, retries=1)
    except ctx.http.ProviderError as e:
        if e.status == 404:
            return None
        raise
    return r.get("data") if isinstance(r, dict) else None


def _int(value: object) -> int | None:
    if not isinstance(value, (int, float, str)):
        return None
    try:
        return int(float(value))
    except ValueError:
        return None


def _mb_ids(s: dict) -> dict[str, int | str]:
    """The AniList, MyAnimeList and MangaUpdates ids MangaBaka knows for a series, as the app keeps them
    (MangaUpdates: MangaBaka gives its base-36 link id, the app the API's decimal one)."""
    src = s.get("source") or {}
    sid = lambda key: (src.get(key) or {}).get("id")
    ids: dict[str, int | str | None] = {"anilist_id": _int(sid("anilist")), "mal_id": _int(sid("my_anime_list"))}
    mu = str(sid("manga_updates") or "").strip().lower()
    if MU_SLUG.fullmatch(mu):
        ids["mangaupdates_id"] = str(int(mu, 36))
    elif mu.isdigit():
        ids["mangaupdates_id"] = mu
    return {k: v for k, v in ids.items() if v}


def mb_row(entry: dict | None) -> dict | None:
    """One series of a MangaBaka rail, as saved; None for an entry that's merged away or deleted."""
    entry = entry or {}
    s = entry.get("series") or {}
    if not s.get("id") or s.get("state") not in (None, "active"):
        return None
    romaji = s.get("romanized_title") or s.get("title")
    english = s.get("title") if s.get("title") and s.get("title") != romaji else None
    cover = s.get("cover") or {}
    return {
        "mb": int(s["id"]),
        "ids": _mb_ids(s),
        "score": entry.get("score") or 0,
        "adult": s.get("content_rating") == "pornographic",  # what the MangaBaka provider leaves out too
        "title": {"english": english, "romaji": romaji, "native": s.get("native_title")},
        "format": "NOVEL" if s.get("type") == "novel" else "MANGA",
        "country": MB_COUNTRIES.get((s.get("original_language") or "").lower()),
        "year": _int(s.get("year")),
        "status": MB_STATUSES.get(s.get("status") or ""),
        "chapters": _int(s.get("total_chapters")),
        "volumes": _int(s.get("final_volume")),
        "cover": (cover.get("x350") or {}).get("x2") or (cover.get("raw") or {}).get("url"),
        "url": s.get("canonical_url"),
    }


def ask_mangabaka(ctx: Context, ref: tuple[str, int]) -> dict:
    """{id, similar, readers}: the series' MangaBaka id and its two rails. Empty when MangaBaka doesn't
    know the series. Raises ctx.http.ProviderError when it can't be reached, or answers in a shape this
    doesn't know (so only MangaBaka's rows go missing, not AniList's)."""
    try:
        return _mb_rails(ctx, ref)
    except UNEXPECTED as e:
        ctx.log.warning("MangaBaka: an answer of an unexpected shape: %r", e)
        raise ctx.http.ProviderError("MangaBaka: an answer of an unexpected shape") from e


def _mb_rails(ctx: Context, ref: tuple[str, int]) -> dict:
    kind, value = ref
    mid = value
    if kind != "mb":
        found = (_mb_get(ctx, f"/source/{kind}/{value}") or {}).get("series") or []
        hit = next((s for s in found if s.get("state") in (None, "active")), None) or next(
            (s for s in found if s.get("state") == "merged" and s.get("merged_with")), None
        )
        mid = (hit or {}).get("merged_with") or (hit or {}).get("id")
    if not mid:
        return {"id": None, "similar": [], "readers": []}
    rail = lambda name: [
        r
        for r in map(mb_row, _mb_get(ctx, f"/series/{int(mid)}/{name}", limit=MB_LIMIT) or [])
        if r and r["mb"] != int(mid)
    ]
    return {"id": int(mid), "similar": rail("similar"), "readers": rail("readers-also-like")}


def mangabaka(ctx: Context, series: Series, days: int) -> dict:
    """MangaBaka's entry and rails for the series; empty ones when there's no way to find it there."""
    ref = mangabaka_ref(series)
    empty = {"id": None, "similar": [], "readers": []}
    if ref is None:
        return empty
    return kept(ctx, series, MB_KEY, f"{ref[0]}:{ref[1]}", lambda c: ask_mangabaka(c, ref), days, empty)


# --- one list from both ----------------------------------------------------------------------------
def anilist_view(i: dict) -> dict:
    """A saved AniList recommendation as a row to show."""
    return {
        "key": str(i["id"]),
        "ids": {"anilist_id": i["id"]},
        "title": dict(i.get("title") or {}),
        **{k: i.get(k) for k in DETAILS},
        "url": i.get("url"),
        "adult": bool(i.get("adult")),
        "sites": ["AniList"],
    }


def mb_view(i: dict) -> dict:
    """A saved MangaBaka rail entry as a row to show."""
    ids = {**(i.get("ids") or {}), "mangabaka_id": i["mb"]}
    return {
        "key": f"mb{i['mb']}",
        "ids": ids,
        "title": dict(i.get("title") or {}),
        **{k: i.get(k) for k in DETAILS},
        "url": i.get("url"),
        "adult": bool(i.get("adult")),
        "sites": ["MangaBaka"],
    }


def _fill(row: dict, other: dict) -> None:
    """What `row` lacks, from `other` (the same series, named by the other site): e.g. the chapters so
    far of a series still coming out, which AniList leaves empty and MangaBaka counts."""
    for k in DETAILS:
        if not row.get(k) and other.get(k):
            row[k] = other[k]
    for k, v in other["title"].items():
        if v and not row["title"].get(k):
            row["title"][k] = v
    for k, v in other["ids"].items():
        row["ids"].setdefault(k, v)
    row["adult"] = row["adult"] or other["adult"]
    row["sites"] += [s for s in other["sites"] if s not in row["sites"]]


def combine(anilist: list[dict], similar: list[dict]) -> list[dict]:
    """AniList's recommendations and MangaBaka's similar series (rows) as one list. A series both name
    is shown once, its gaps filled from the other. Then the ones both name, AniList's own and
    MangaBaka's own take turns (in that order), so with "up to 10" none of them crowds the others out:
    the two sites often share half their list."""
    by_al = {r["ids"]["anilist_id"]: r for r in anilist}
    rest: list[dict] = []
    for r in similar:
        same = by_al.get(r["ids"].get("anilist_id"))
        if same is not None:
            _fill(same, r)
        else:
            rest.append(r)
    both = [r for r in anilist if len(r["sites"]) > 1]
    only_al = [r for r in anilist if len(r["sites"]) == 1]
    out: list[dict] = []
    seen: set[str] = set()
    for turn in zip_longest(both, only_al, rest):
        for r in turn:
            if r is not None and r["key"] not in seen:
                seen.add(r["key"])
                out.append(r)
    return out


def title(row: dict, lang: str) -> str:
    t = row.get("title") or {}
    return next((t[k] for k in TITLE_ORDER.get(lang, TITLE_ORDER["english"]) if t.get(k)), "?")


def rows(anilist: list[dict] | None, mb: dict | None) -> tuple[list[dict], list[dict]]:
    """(If you liked this, Readers also like) from AniList's saved recommendations and MangaBaka's
    saved rails, before the adult filter and the count. The page and the cover route both build them
    here, so a row has the same key (and cover) in both: e.g. AniList's unliked ones (rating 0) are
    left out before MangaBaka's are merged in, so its entry for the same series stays its own row."""
    al = [anilist_view(i) for i in anilist or [] if (i.get("rating") or 0) > 0]
    similar = [mb_view(i) for i in (mb or {}).get("similar") or []]
    readers = [mb_view(i) for i in (mb or {}).get("readers") or []]
    return combine(al, similar), readers


def saved_rows(ctx: Context, series: Series, use_mb: bool = True) -> list[dict]:
    """The rows the series' saved answers make (no site asked): for finding a cover to download."""
    anilist = (ctx.get_series_data(series, KEY) or {}).get("items")
    mb = (ctx.get_series_data(series, MB_KEY) or {}).get("items") if use_mb else None
    liked, readers = rows(anilist, mb)
    return liked + readers


# --- covers saved on the server ------------------------------------------------------------------
def covers_dir(ctx: Context) -> Path:
    path = ctx.cache_dir / "covers"
    path.mkdir(exist_ok=True)
    return path


def saved_cover(ctx: Context, key: str) -> Path | None:
    if not ROW_KEY.fullmatch(str(key)):
        return None
    return next((p for p in covers_dir(ctx).glob(f"{key}.*") if p.suffix in MEDIA_TYPES), None)


def save_cover(ctx: Context, key: str, url: str | None) -> Path | None:
    """Download a cover from AniList's or MangaBaka's image server and keep it; its path, or None."""
    host = urlparse(url or "").hostname or ""
    if (
        not url
        or not ROW_KEY.fullmatch(str(key))
        or not url.startswith("https://")
        or not any(host == h or host.endswith("." + h) for h in COVER_HOSTS)
    ):
        return None  # only those sites' own pictures
    try:
        data = ctx.http.get_bytes(url, retries=1)
    except ctx.http.ProviderError as e:
        ctx.log.warning("Cover %s: %s", url, e)
        return None
    ext = next((x for start, x in IMAGE_TYPES.items() if data.startswith(start)), None)
    if not ext:
        return None
    path = covers_dir(ctx) / f"{key}{ext}"
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    part.replace(path)
    return path


def cache_size(ctx: Context) -> tuple[int, int]:
    """How many covers are saved, and how many bytes they take."""
    files = [p for p in covers_dir(ctx).iterdir() if p.suffix in MEDIA_TYPES]
    return len(files), sum(p.stat().st_size for p in files)
