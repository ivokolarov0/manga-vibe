"""A series' content rating (#404): safe, suggestive or mature (erotica / adult), worked out from its
metadata. The strictest of what the sources say wins; the owner's own (Series.content_rating_manual, set in
Edit) always does.

- MangaBaka gives one (series_meta "content_rating"): safe, suggestive, erotica, pornographic. Erotica and
  pornographic count as mature.
- Genres and tags from any site: Hentai, Adult, Smut, Mature, Erotica, Pornographic are mature; Ecchi,
  Nudity, Sexual Content and Fan Service are suggestive. (AniList gives every adult entry the Hentai genre.)
- A series matched to metadata that none of those says more about is safe. One with no metadata (not
  matched) has no rating: unrated.

Series.content_rating keeps what the metadata says (refresh() after a match or a change of tags);
effective() is the one that counts, in SQL.
"""
import json

from sqlalchemy import func, text

RATINGS = ("safe", "suggestive", "mature")  # from least to most
MANGABAKA = {"safe": "safe", "suggestive": "suggestive", "erotica": "mature", "pornographic": "mature"}
MATURE = {"hentai", "adult", "smut", "mature", "erotica", "pornographic"}
SUGGESTIVE = {"ecchi", "nudity", "sexual content", "fan service"}
MATCHED = ("auto", "manual")  # Series.match_status of a series with metadata


def strictest(*ratings):
    found = [r for r in ratings if r in RATINGS]
    return max(found, key=RATINGS.index) if found else None


def rate(matched: bool, mangabaka: str | None, names) -> str | None:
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


def refresh(db, series):
    """Work the series' rating out again from its metadata (not committed)."""
    from app.models import SeriesTag, Tag
    names = [n for (n,) in db.query(Tag.name).join(SeriesTag, SeriesTag.tag_id == Tag.id)
             .filter(SeriesTag.series_id == series.id)]
    series.content_rating = rate(series.match_status in MATCHED, series.meta_value("content_rating", "mangabaka"),
                                 names)
    return series.content_rating


def effective():
    """The rating that counts, as SQL on Series: the owner's own, else the metadata's (None: unrated)."""
    from app.models import Series
    return func.coalesce(Series.content_rating_manual, Series.content_rating)


def allowed(limit: str) -> list[str]:
    """The ratings an account with this highest rating may see."""
    return list(RATINGS[:RATINGS.index(limit) + 1]) if limit in RATINGS else list(RATINGS)


def fill_all(conn):
    """Migration 26: every series' rating, from what the database has."""
    tags = {}
    for sid, name in conn.execute(text("SELECT st.series_id, t.name FROM series_tag st JOIN tag t ON t.id = st.tag_id")):
        tags.setdefault(sid, []).append(name)
    baka = {}
    for sid, value in conn.execute(text("SELECT series_id, value FROM series_meta "
                                        "WHERE source = 'mangabaka' AND key = 'content_rating'")):
        try:
            baka[sid] = json.loads(value) if isinstance(value, str) else value
        except ValueError:
            baka[sid] = value
    for sid, status in conn.execute(text("SELECT id, match_status FROM series")).all():
        conn.execute(text("UPDATE series SET content_rating = :r WHERE id = :id"),
                     {"r": rate(status in MATCHED, baka.get(sid), tags.get(sid)), "id": sid})
