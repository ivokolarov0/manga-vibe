"""A series' content rating (#404): safe, suggestive or mature (erotica / adult), worked out from its
metadata. The strictest of what the sources say wins; the owner's own (Series.content_rating_manual, set in
Edit) always does.

- MangaBaka gives one (series_meta "content_rating"): safe, suggestive, erotica, pornographic. Pornographic
  counts as mature; erotica as suggestive (MangaBaka gives it to mainstream seinen like Berserk, see
  builtin/mangabaka.py), unless adult genres or tags make it mature.
- Genres and tags from any site: Hentai, Adult, Smut, Mature, Erotica, Pornographic are mature; Ecchi,
  Nudity, Sexual Content and Fan Service are suggestive. (AniList gives every adult entry the Hentai genre.)
- A series matched to metadata that none of those says more about is safe. One with no metadata (not
  matched) has no rating: unrated.

Series.content_rating keeps what the metadata says (refresh() after a match or a change of tags);
effective() is the one that counts, in SQL.
"""
import json
from collections.abc import Iterable
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement, Connection, func, text

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models import Series

RATINGS = ("safe", "suggestive", "mature")  # from least to most
MANGABAKA = {"safe": "safe", "suggestive": "suggestive", "erotica": "suggestive", "pornographic": "mature"}
# goes up whenever a series' rating changes in this process, so what's cached about ratings (the content
# limits' page guard) knows it's stale
version = 0


def changed() -> None:
    global version
    version += 1
MATURE = {"hentai", "adult", "smut", "mature", "erotica", "pornographic"}
SUGGESTIVE = {"ecchi", "nudity", "sexual content", "fan service"}
MATCHED = ("auto", "manual")  # Series.match_status of a series with metadata


def strictest(*ratings: str | None) -> str | None:
    found = [r for r in ratings if r in RATINGS]
    return max(found, key=RATINGS.index) if found else None


def rate(matched: bool, mangabaka: object, names: Iterable[str] | None) -> str | None:
    """The rating the metadata gives: `matched`, the series has metadata; `mangabaka`, MangaBaka's
    content_rating; `names`, its genre and tag names."""
    lower = {str(n).strip().lower() for n in names or []}
    votes = [MANGABAKA.get(str(mangabaka or "").lower())]
    if lower & MATURE:
        votes.append("mature")
    if lower & SUGGESTIVE:
        votes.append("suggestive")
    if matched:
        votes.append("safe")
    return strictest(*votes)


def refresh(db: "Session", series: "Series") -> str | None:
    """Work the series' rating out again from its metadata (not committed)."""
    from app.models import SeriesTag, Tag
    names = [n for (n,) in db.query(Tag.name).join(SeriesTag, SeriesTag.tag_id == Tag.id)
             .filter(SeriesTag.series_id == series.id)]
    new = rate(series.match_status in MATCHED, series.meta_value("content_rating", "mangabaka"), names)
    if new != series.content_rating:
        series.content_rating = new
        changed()
    return series.content_rating


def effective() -> ColumnElement[str | None]:
    """The rating that counts, as SQL on Series: the owner's own, else the metadata's (None: unrated)."""
    from app.models import Series
    return func.coalesce(Series.content_rating_manual, Series.content_rating)


def allowed(limit: str) -> list[str]:
    """The ratings an account with this highest rating may see."""
    return list(RATINGS[:RATINGS.index(limit) + 1]) if limit in RATINGS else list(RATINGS)


def fill_all(conn: Connection) -> None:
    """Migration 26: every series' rating, from what the database has."""
    tags: dict[int, list[str]] = {}
    for sid, name in conn.execute(text("SELECT st.series_id, t.name FROM series_tag st "
                                       "JOIN tag t ON t.id = st.tag_id")):
        tags.setdefault(sid, []).append(name)
    baka: dict[int, object] = {}
    for sid, value in conn.execute(text("SELECT series_id, value FROM series_meta "
                                        "WHERE source = 'mangabaka' AND key = 'content_rating'")):
        try:
            baka[sid] = json.loads(value) if isinstance(value, str) else value
        except ValueError:
            baka[sid] = value
    for sid, status in conn.execute(text("SELECT id, match_status FROM series")).all():
        conn.execute(text("UPDATE series SET content_rating = :r WHERE id = :id"),
                     {"r": rate(status in MATCHED, baka.get(sid), tags.get(sid)), "id": sid})
