"""ctx.set_poster / ctx.remove_poster (Plugin API 76, #483): a plugin's poster, never over the owner's."""

import pytest
from PIL import Image

from app.api.edit import forget_plugin_posters
from app.db import SessionLocal
from app.models import Series
from app.plugins import Context, Plugin, activity
from app.plugins.sdk import PosterError
from app.posters import poster_files
from tests.conftest import pixel, png


class Covers(Plugin):
    id = "covers-test"


@pytest.fixture
def series(client):
    """The first series, its poster files and columns put back afterwards."""
    with SessionLocal() as db:
        s = db.query(Series).order_by(Series.id).first()
        assert s is not None
        old = (s.poster_path, s.poster_source, s.locked_fields)
        sid = s.id
    files = {p: p.read_bytes() for p in poster_files(sid) if p.is_file()}
    yield sid
    for p in poster_files(sid):
        if p in files:
            p.write_bytes(files[p])
        else:
            p.unlink(missing_ok=True)
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        s.poster_path, s.poster_source, s.locked_fields = old
        db.commit()


@pytest.fixture
def logged():
    found = []
    real = activity.log
    activity.log = lambda kind, summary="", target=None, details=None: found.append((kind, details))
    yield found
    activity.log = real


def unlocked(db, sid, source="first_page"):
    s = db.get_one(Series, sid)
    s.locked_fields = [f for f in s.locked_fields or [] if f != "poster"]
    s.poster_source = source
    return s


def test_a_plugin_sets_and_removes_its_poster(series, logged):
    big = poster_files(series)[0]
    with SessionLocal() as db:
        s = unlocked(db, series)
        db.commit()
        before = big.read_bytes() if big.is_file() else None
        assert Context(Covers(), db).set_poster(s, png((10, 200, 30))) is True
        assert (big.read_bytes() if big.is_file() else None) == before and logged == []  # not before the commit
        db.commit()
        assert s.poster_source == "plugin:covers-test"
    assert logged == [("metadata.changed", {"fields": ["poster"], "poster": "plugin", "plugin": "covers-test"})]
    with Image.open(big) as im:
        assert im.format == "JPEG" and pixel(im, (5, 5))[1] > 150  # re-encoded, the plugin's picture

    with SessionLocal() as db:
        s = db.get_one(Series, series)
        assert Context(Covers(), db).set_poster(s, png((10, 200, 30))) is False  # the same picture: no change
        assert Context(Plugin(), db).remove_poster(s) is False  # not another plugin's to remove
        assert Context(Covers(), db).remove_poster(s) is True
        db.rollback()  # rolled back: the plugin's poster is still there, files and all
        db.commit()  # ...also after the session's next commit (the removal was forgotten)
        s = db.get_one(Series, series)
        assert s.poster_source == "plugin:covers-test" and big.is_file()
        assert Context(Covers(), db).remove_poster(s) is True
        db.commit()
        assert s.poster_source == "first_page" and s.poster_path is None and not big.exists()


@pytest.mark.parametrize("source", ["upload", "page"])
def test_never_over_the_owners_poster(series, source):
    with SessionLocal() as db:
        s = unlocked(db, series, source)  # chosen by the owner, even with the lock taken off ("Unlock all")
        assert Context(Covers(), db).set_poster(s, png((0, 0, 255))) is False
        assert s.poster_source == source
        s.locked_fields, s.poster_source = ["poster"], "first_page"  # locked
        assert Context(Covers(), db).set_poster(s, png((0, 0, 255))) is False
        db.rollback()


def test_a_bad_picture_raises_at_once(series):
    with SessionLocal() as db:
        s = unlocked(db, series)
        with pytest.raises(PosterError):
            Context(Covers(), db).set_poster(s, b"<svg><script>alert(1)</script></svg>")
        assert s.poster_source == "first_page"
        db.rollback()


def test_uninstalling_the_plugin_takes_its_posters_away(series):
    with SessionLocal() as db:
        s = unlocked(db, series)
        Context(Covers(), db).set_poster(s, png((200, 10, 10)))
        db.commit()
        assert forget_plugin_posters(db, "covers-test") == 1
        db.commit()
        assert s.poster_source == "first_page" and not poster_files(series)[0].exists()
