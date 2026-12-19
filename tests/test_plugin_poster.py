"""ctx.set_poster / ctx.remove_poster (Plugin API 76, #483): a plugin's poster, never over the owner's."""

import pytest
from PIL import Image

from app import config
from app.db import SessionLocal
from app.models import Series
from app.plugins import Context, Plugin, activity
from app.plugins.sdk import PosterError
from app.posters import remove_poster
from tests.conftest import pixel, png


class Covers(Plugin):
    id = "covers-test"


@pytest.fixture
def series(client):
    with SessionLocal() as db:
        s = db.query(Series).order_by(Series.id).first()
        assert s is not None
        old = (s.poster_path, s.poster_source, s.locked_fields)
        sid = s.id
    yield sid
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        remove_poster(s)
        s.poster_path, s.poster_source, s.locked_fields = old
        db.commit()


def test_a_plugin_sets_and_removes_its_poster(client, series):
    logged = []
    real = activity.log
    activity.log = lambda kind, summary="", target=None, details=None: logged.append((kind, details))
    try:
        with SessionLocal() as db:
            s = db.get_one(Series, series)
            s.locked_fields = [f for f in s.locked_fields or [] if f != "poster"]
            ctx = Context(Covers(), db)
            assert ctx.set_poster(s, png((10, 200, 30))) is True
            assert logged == []
            db.commit()
            assert s.poster_source == "plugin:covers-test"
        assert logged == [("metadata.changed", {"fields": ["poster"], "poster": "plugin", "plugin": "covers-test"})]
        with Image.open(config.COVERS_DIR / f"{series}.jpg") as im:
            assert im.format == "JPEG" and pixel(im, (5, 5))[1] > 150  # re-encoded, the plugin's picture

        with SessionLocal() as db:
            s = db.get_one(Series, series)
            assert Context(Plugin(), db).remove_poster(s) is False  # not another plugin's to remove
            assert Context(Covers(), db).remove_poster(s) is True
            db.commit()
            assert s.poster_source == "first_page" and s.poster_path is None

            # the owner's own poster (an upload: locked) is never replaced
            s.poster_source, s.locked_fields = "upload", ["poster"]
            assert Context(Covers(), db).set_poster(s, png((0, 0, 255))) is False
            assert s.poster_source == "upload"
            with pytest.raises(PosterError):
                s.locked_fields = []
                Context(Covers(), db).set_poster(s, b"<svg><script>alert(1)</script></svg>")
            db.rollback()
    finally:
        activity.log = real
