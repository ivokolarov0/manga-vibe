"""ctx.edit_metadata (Plugin API 75, #482): a plugin edits by the Edit dialog's rules, never a locked field."""

import pytest

from app.api.edit import _tags
from app.db import SessionLocal
from app.metadata import service
from app.models import Link, Series
from app.plugins import Context, Plugin, activity

KEEP = ("title_english", "description", "average_score", "start_year", "locked_fields", "sort_title")


class Tidy(Plugin):
    id = "tidy-test"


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
        for k, v in old.items():
            setattr(s, k, v)
        service.set_tags(db, s, [n for n, k in tags if k == "genre"], [{"name": n} for n, k in tags if k != "genre"])
        service.set_links(db, s, links)
        service.set_meta(s, Tidy.id, None)
        db.commit()


def test_a_plugin_edits_by_the_dialogs_rules(series):
    logged = []
    real = activity.log
    activity.log = lambda kind, summary="", target=None, details=None: logged.append((kind, details))
    try:
        with SessionLocal() as db:
            s = db.get_one(Series, series)
            s.locked_fields = ["description"]  # the owner's own edit
            ctx = Context(Tidy(), db)
            result = ctx.edit_metadata(
                s,
                {
                    "title_english": "  Tidied  ",
                    "description": "not mine to change",
                    "average_score": 87,
                    "genres": ["Drama"],
                    "links": [{"site": "Official", "url": "https://example.com/x"}],
                    "extra": {"score_source": "tidy", "content_rating": "safe"},
                },
            )
            db.commit()
            assert result == {
                "changed": ["title_english", "average_score", "genres", "links", "extra"],
                "locked": ["description"],
            }
            s = db.get_one(Series, series)
            assert s.title_english == "Tidied" and s.sort_title == (s.title_romaji or "tidied").lower()
            assert s.description != "not mine to change" and s.average_score == 87
            assert {r.key: r.value for r in s.meta_rows if r.source == Tidy.id} == {
                "score_source": "tidy",
                "content_rating": "safe",
            }
            assert [(x.site, x.url) for x in db.query(Link).filter_by(series_id=series)] == [
                ("Official", "https://example.com/x")
            ]
            assert s.locked_fields == ["description"]  # without lock=True nothing new is locked
        assert logged[-1] == (
            "metadata.changed",
            {"fields": result["changed"], "plugin": Tidy.id, "locked": ["description"]},
        )

        # lock=True locks what it changed; a locked extra key stays as it is
        with SessionLocal() as db:
            s = db.get_one(Series, series)
            s.locked_fields = [*s.locked_fields, "extra:score_source"]
            r = Context(Tidy(), db).edit_metadata(
                s, {"tags": ["Butler"], "extra": {"score_source": "other", "new": 1}}, lock=True
            )
            assert r == {"changed": ["tags", "extra"], "locked": ["extra:score_source"]}
            assert {"tags", "extra:new"} <= set(s.locked_fields) and "extra" not in s.locked_fields
            assert {x.key: x.value for x in s.meta_rows if x.source == Tidy.id} == {"score_source": "tidy", "new": 1}
            db.commit()
    finally:
        activity.log = real


@pytest.mark.parametrize(
    "fields",
    [
        {"folder_name": "elsewhere"},  # not metadata
        {"average_score": 900},  # the Edit dialog's limits
        {"links": [{"site": "x", "url": "javascript:alert(1)"}]},
        {"extra": ["not", "a", "dict"]},
    ],
)
def test_a_bad_edit_changes_nothing(series, fields):
    with SessionLocal() as db:
        s = db.get_one(Series, series)
        before = {k: getattr(s, k) for k in KEEP}
        with pytest.raises(ValueError):
            Context(Tidy(), db).edit_metadata(s, fields)
        assert {k: getattr(s, k) for k in KEEP} == before
