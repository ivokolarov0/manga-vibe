"""ctx.edit_metadata (Plugin API 75, #482): a plugin edits by the Edit dialog's rules, never a locked field."""

import math

import pytest

from app.api.edit import _tags
from app.db import SessionLocal
from app.metadata import rating, service
from app.models import Link, Series
from app.plugins import Context, FieldDef, Plugin, activity, manager

KEEP = ("title_english", "description", "average_score", "start_year", "locked_fields", "sort_title", "content_rating")


class Tidy(Plugin):
    id = "tidy-test"
    extra_fields = [FieldDef("score_source", "Score from")]  # labelled: the series page shows it


@pytest.fixture
def series(client):
    """A series, put back as it was afterwards."""
    with SessionLocal() as db:
        s = db.query(Series).order_by(Series.id).first()
        assert s is not None
        old = {k: getattr(s, k) for k in KEEP}
        tags = [(n, k) for n, k in _tags(db, s)]
        links = [{"site": x.site, "url": x.url} for x in db.query(Link).filter_by(series_id=s.id)]
        sid = s.id
    yield sid
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        service.set_tags(db, s, [n for n, k in tags if k == "genre"], [{"name": n} for n, k in tags if k != "genre"])
        service.set_links(db, s, links)
        service.set_meta(s, Tidy.id, None)
        db.flush()
        rating.refresh(db, s)
        for k, v in old.items():
            setattr(s, k, v)
        db.commit()


@pytest.fixture
def logged():
    found = []
    real = activity.log
    activity.log = lambda kind, summary="", target=None, details=None: found.append((kind, details))
    yield found
    activity.log = real


def test_a_plugin_edits_by_the_dialogs_rules(client, series, logged):
    tidy = Tidy()
    manager.plugins[tidy.id] = tidy
    manager._found = (None, {})
    try:
        with SessionLocal() as db:
            s = db.get_one(Series, series)
            s.locked_fields = ["description"]  # the owner's own edit
            result = Context(tidy, db).edit_metadata(
                s,
                {
                    "title_english": "  Tidied  ",
                    "description": "not mine to change",
                    "average_score": 87,
                    "genres": ["Drama"],
                    "links": [{"site": "Official", "url": "https://example.com/x"}],
                    "extra": {"score_source": "tidy", "other": 1},
                },
            )
            assert result == {
                "changed": ["title_english", "average_score", "genres", "links", "extra"],
                "locked": ["description"],
            }
            assert logged == []  # not before the commit
            db.commit()
        assert logged == [
            ("metadata.changed", {"fields": result["changed"], "plugin": tidy.id, "locked": ["description"]})
        ]
        with SessionLocal() as db:
            s = db.get_one(Series, series)
            assert s.title_english == "Tidied" and s.description != "not mine to change" and s.average_score == 87
            assert s.locked_fields == ["description"]  # it locks nothing itself
            assert {r.key: r.value for r in s.meta_rows if r.source == tidy.id} == {"score_source": "tidy", "other": 1}
            assert [(x.site, x.url) for x in db.query(Link).filter_by(series_id=series)] == [
                ("Official", "https://example.com/x")
            ]
        page = client.get(f"/api/series/{series}").json()
        shown = [(e["source"], e["key"], e["label"], e["value"]) for e in page["extra"] if e["source"] == tidy.id]
        assert shown == [(tidy.id, "score_source", "Score from", "tidy")]  # only the labelled key

        # nothing new: "extra" isn't reported, and a rolled-back edit is never logged
        logged.clear()
        with SessionLocal() as db:
            s = db.get_one(Series, series)
            s.locked_fields = ["extra:other"]
            r = Context(tidy, db).edit_metadata(s, {"extra": {"score_source": "tidy", "other": 2}})
            assert r == {"changed": [], "locked": ["extra:other"]}
            Context(tidy, db).edit_metadata(s, {"average_score": 12})
            db.rollback()
        assert logged == []
    finally:
        del manager.plugins[tidy.id]
        manager._found = (None, {})


@pytest.mark.parametrize(
    "fields",
    [
        {"folder_name": "elsewhere"},  # not metadata
        {"average_score": 900},  # the Edit dialog's limits
        {"links": [{"site": "x", "url": "javascript:alert(1)"}]},
        {"extra": ["not", "a", "dict"]},
        {"extra": {" spaced": 1}},
        {"extra": {"x" * 65: 1}},
        {"extra": {"when": math.nan}},
        {"extra": {"set": {1, 2}}},
    ],
)
def test_a_bad_edit_changes_nothing(series, fields):
    with SessionLocal() as db:
        s = db.get_one(Series, series)
        before = {k: getattr(s, k) for k in KEEP}
        with pytest.raises(ValueError):
            Context(Tidy(), db).edit_metadata(s, fields)
        assert {k: getattr(s, k) for k in KEEP} == before
        assert not [r for r in s.meta_rows if r.source == Tidy.id]
