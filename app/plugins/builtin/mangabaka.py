"""MangaBaka metadata provider (https://mangabaka.org): a database that gathers AniList, MyAnimeList,
MangaUpdates, Kitsu and more into one record. Tried after AniList and MangaUpdates. Its records name
the series' MangaUpdates entry, so a MangaBaka match still gets the editions MangaUpdates lists.

Public endpoints need no key. An optional personal access token (mb-..., from the MangaBaka account
settings) is sent as x-api-key; with "Include adult titles" on, it lets the search return the
entries MangaBaka hides from anonymous requests."""

import re
from typing import Any

from app.plugins.sdk import clean_html, get_setting, http
from app.plugins import Candidate, Context, FieldDef, Plugin, SettingDef

API = "https://api.mangabaka.org/v1"
URL_ID = re.compile(r"mangabaka\.(?:org|dev)/(?:manga/)?(\d+)", re.I)
STATUSES = {
    "releasing": "RELEASING",
    "completed": "FINISHED",
    "hiatus": "HIATUS",
    "cancelled": "CANCELLED",
    "upcoming": "NOT_YET_RELEASED",
}
# original language -> AniList's countryOfOrigin, which only knows JP, KR, CN and TW: AniList files
# Hong Kong manhua under CN, so zh-hk does too (the CN filter shows them with the other manhua)
COUNTRIES = {"ja": "JP", "ko": "KR", "zh": "CN", "zh-hk": "CN", "zh-tw": "TW"}
MU_SLUG = re.compile(r"(?=[0-9a-z]*[a-z])[0-9a-z]{1,13}")  # a MangaUpdates link id: base 36, has a letter
MAX_TAGS = 20
MAX_MERGES = 3  # a merged entry points to the one it became; don't follow a loop forever


def _int(value: object) -> int | None:
    """'43' or 43.0 -> 43; None for '', None or text that isn't a number."""
    if not isinstance(value, str | int | float):
        return None
    try:
        return int(float(value))
    except ValueError:
        return None


def _cover(s: dict, size: str = "raw") -> str | None:
    c = s.get("cover") or {}
    if size == "raw":
        return (c.get("raw") or {}).get("url")
    return (c.get(size) or {}).get("x2") or (c.get("raw") or {}).get("url")


def _titles(s: dict) -> list[str]:
    """All the other titles: secondary_titles is {language: [{"title": ...}]}."""
    out: list[str] = []
    for items in (s.get("secondary_titles") or {}).values():
        out += [x["title"] for x in items or [] if x.get("title")]
    return out


GENRES = {"slice_of_life": "Slice of Life", "sci_fi": "Sci-Fi"}  # as AniList writes them, so they're one genre


def _genre(slug: str) -> str:
    return GENRES.get(slug) or slug.replace("_", " ").title()  # "martial_arts" -> "Martial Arts"


def _authors(s: dict) -> list[dict]:
    out: list[dict] = []
    by_name: dict[str, dict] = {}
    for role, names in (("Author", s.get("authors")), ("Artist", s.get("artists"))):
        for name in names or []:
            if name in by_name:
                by_name[name]["role"] += ", " + role
            else:
                by_name[name] = {"name": name, "role": role}
                out.append(by_name[name])
    return out


def _tags(s: dict) -> list[dict]:
    if s.get("tags_v2"):
        return [
            {"name": x["name"], "rank": None, "spoiler": bool(x.get("is_spoiler"))}
            for x in s["tags_v2"][:MAX_TAGS]
            if x.get("name")
        ]
    return [{"name": x, "rank": None, "spoiler": False} for x in (s.get("tags") or [])[:MAX_TAGS]]


def _sources(s: dict) -> tuple[dict, list[dict]]:
    """The ids MangaBaka knows on the other sites, and links to them."""
    src = s.get("source") or {}
    sid = lambda key: (src.get(key) or {}).get("id")
    ids: dict[str, int | str] = {}
    links: list[dict] = []
    al, mal = _int(sid("anilist")), _int(sid("my_anime_list"))  # None for a malformed id: left out
    if al:
        ids["anilist"] = al
        links.append({"site": "AniList", "url": f"https://anilist.co/manga/{al}"})
    if mal:
        ids["mal"] = mal
        links.append({"site": "MyAnimeList", "url": f"https://myanimelist.net/manga/{mal}"})
    mu = str(sid("manga_updates") or "").strip().lower()
    if MU_SLUG.fullmatch(mu):
        # the base-36 id from MangaUpdates' links (e.g. "i7mo6s6"); the app keeps the API's decimal one
        ids["mangaupdates"] = str(int(mu, 36))
        links.append({"site": "MangaUpdates", "url": f"https://www.mangaupdates.com/series/{mu}"})
    elif mu.isdigit():  # already the decimal API id: its link page takes the base-36 form
        ids["mangaupdates"] = mu
        links.append({"site": "MangaUpdates", "url": f"https://www.mangaupdates.com/series/{_base36(int(mu))}"})
    return ids, links


def _base36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out or "0"


def normalize(s: dict) -> dict:
    lang = (s.get("original_language") or "").lower()
    kind = s.get("type")
    ids, links = _sources(s)
    native = s.get("native_title")
    romaji = s.get("romanized_title") or s.get("title")
    english = s.get("title") if s.get("title") and s.get("title") != romaji else None
    rating = s.get("rating")
    return {
        "title_english": english,
        "title_romaji": romaji,
        "title_native": native,
        "synonyms": [t for t in dict.fromkeys(_titles(s)) if t not in (native, romaji, english)],
        "description": clean_html(s.get("description")),
        "publication_status": STATUSES.get(s.get("status") or "", "UNKNOWN"),
        "start_year": _int(s.get("year")),
        "format": "NOVEL" if kind == "novel" else "MANGA",
        "country_of_origin": COUNTRIES.get(lang),
        "chapters_total": _int(s.get("total_chapters")),
        "volumes_total": _int(s.get("final_volume")),
        "average_score": round(rating) if rating else None,
        "authors": _authors(s),
        "genres": [_genre(g) for g in s.get("genres") or []],
        "tags": _tags(s),
        "links": ([{"site": "MangaBaka", "url": s["canonical_url"]}] if s.get("canonical_url") else []) + links,
        "cover_url": _cover(s),
        "banner_url": None,
        "ids": {"mangabaka": s.get("id"), **ids},
        "extra": {"content_rating": s.get("content_rating") or None},
    }


class MangaBaka(Plugin):
    id = "mangabaka"
    name = "MangaBaka"
    category = "metadata"
    description = "Built-in metadata provider: MangaBaka, which gathers AniList, MangaUpdates and more."
    is_provider = True
    combines = True
    url = "https://mangabaka.org"
    permissions = ["Connects to api.mangabaka.org", "Fills in series metadata and covers"]
    # what MangaBaka has and the other sites don't (its "extra", kept in series_meta), shown on the series page
    extra_fields = [
        FieldDef(
            "content_rating",
            "Content rating",
            options=[
                ("safe", "Safe"),
                ("suggestive", "Suggestive"),
                ("erotica", "Erotica"),
                ("pornographic", "Pornographic"),
            ],
        )
    ]
    settings_fields = [
        SettingDef(
            "api_key",
            "API key (optional)",
            secret=True,
            help="Not needed for matching. A personal access token (mb-…) from your MangaBaka "
            "account lets the search find adult entries too, when Include adult titles is on.",
        ),
    ]

    def _get(self, ctx: Context, path: str, **params: object) -> Any:
        key = (ctx.setting("api_key") or "").strip()
        r = http.get_json(f"{API}{path}", params=params or None, headers={"x-api-key": key} if key else None)
        return r.get("data") if isinstance(r, dict) else None

    def search(self, ctx: Context, query: str, year: int | None = None, /) -> list[Candidate]:
        params: dict[str, object] = {"q": query, "limit": 10}
        if not get_setting(ctx.db, "include_adult", False):
            # what AniList's isAdult marks. Not "erotica" too: MangaBaka gives that to mainstream
            # seinen like Berserk, which AniList doesn't count as adult and the owner expects to match
            params["not_content_rating"] = "pornographic"
        out: list[Candidate] = []
        for s in self._get(ctx, "/series/search", **params) or []:
            if s.get("state") not in (None, "active"):
                continue
            d = normalize(s)
            titles = [d["title_romaji"], d["title_english"], d["title_native"], *d["synonyms"]]
            out.append(
                Candidate(
                    provider_id=str(s["id"]),
                    title=d["title_romaji"] or d["title_english"] or "?",
                    url=s.get("canonical_url"),
                    cover_url=_cover(s, "x350"),
                    year=d["start_year"],
                    format=d["format"],
                    status=d["publication_status"],
                    other_titles=[t for t in titles[1:] if t],
                    data=d,
                )
            )
        return out

    def fetch(self, ctx: Context, provider_id: str, /) -> dict:
        s = self._get(ctx, f"/series/{int(provider_id)}")
        for _ in range(MAX_MERGES):  # an entry merged into another: use that one
            if not s or s.get("state") != "merged" or not s.get("merged_with"):
                break
            s = self._get(ctx, f"/series/{int(s['merged_with'])}")
        if not s:
            raise http.ProviderError(f"MangaBaka has no series {provider_id}")
        if s.get("state") not in (None, "active"):  # still merged after MAX_MERGES hops, or deleted
            raise http.ProviderError(f"MangaBaka series {provider_id} is {s.get('state')}, not an entry to use")
        return normalize(s)

    def id_from_url(self, url: str, /) -> str | None:
        m = URL_ID.search(url)
        return m.group(1) if m else None
