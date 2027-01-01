"""The library's cards: what its grid and list (GET /api/series) and Home's rows (app/api/home.py) show of a
series. A new field on the card goes here."""

from collections.abc import Sequence

from sqlalchemy.orm import Session

from app.api import filters
from app.api.common import latest_labels, load_states, page_counts, series_card, series_counts
from app.models import Series
from app.plugins import manager as plugins
from app.times import aware


def library_cards(db: Session, series: Sequence[Series], lang: str) -> list[dict]:
    """The cards of these series, in their order, with a few queries for all of them."""
    load_states(db, series)  # the user's favorites and statuses, in one go
    ids = [s.id for s in series]
    counts = series_counts(db, ids)
    have_of = filters.collections(db, [s for s in series if s.publication_status == "FINISHED"])
    latest_of = latest_labels(db, ids)  # for the list view
    pages_of = page_counts(db, ids)
    off = plugins.off_for(db, ids)
    return [
        {
            **series_card(s, counts[s.id], lang),
            "page_count": pages_of.get(s.id, 0),
            "incomplete": have_of.get(s.id, {}).get("state") == "incomplete",
            "latest": latest_of.get(s.id),
            "updated_at": int(aware(s.updated_at).timestamp()) if s.updated_at else None,
            "plugins_off": sorted(off.get(s.id, ())),  # whose badges it doesn't get (#649)
        }
        for s in series
    ]
