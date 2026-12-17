"""How a series reads (app/direction.py): paged or vertical. The owner's choice, a plugin's default (the
libraries plugin: its library's), then Settings → Reader. Paged always turns forward to the right, so
there is no right to left any more."""
from sqlalchemy import text

from app import db as appdb
from app.db import SessionLocal
from app.models import Library, Series


def series_id(folder="Series B"):
    with SessionLocal() as db:
        return db.query(Series.id).filter_by(folder_name=folder).scalar()


def set_series(sid, **values):
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        for k, v in values.items():
            setattr(s, k, v)
        db.commit()


def direction(client, sid):
    d = client.get(f"/api/series/{sid}").json()["direction"]
    book = client.get(f"/api/series/{sid}/books").json()[0]
    # the reader gets the same, with the book
    assert client.get(f"/api/books/{book['id']}").json()["reader_mode"] == d["mode"]
    return d["mode"], d["source"]


def test_direction_in_order(client):
    sid = series_id()
    lib = client.get("/api/plugins/libraries/api/shelves").json()[0]["id"]
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        old = {k: getattr(s, k) for k in ("country_of_origin", "format", "reader_mode")}
    old_default = client.get("/api/settings").json()["reader_mode"]
    try:
        set_series(sid, reader_mode=None)
        client.put("/api/settings", json={"reader_mode": "paged"})
        # nothing set: Settings → Reader
        assert direction(client, sid) == ("paged", "default")
        client.put("/api/settings", json={"reader_mode": "vertical"})
        assert direction(client, sid) == ("vertical", "default")
        client.put("/api/settings", json={"reader_mode": "paged"})

        # the metadata no longer decides anything: a manga from Japan pages like the rest
        set_series(sid, country_of_origin="JP", format="MANGA")
        assert direction(client, sid) == ("paged", "default")

        # the library's mode
        for shelf in client.get("/api/plugins/libraries/api/shelves").json():
            changed = client.patch(f"/api/plugins/libraries/api/shelves/{shelf['id']}",
                                   json={"reader_mode": "vertical"})
            assert changed.status_code == 200
        assert direction(client, sid) == ("vertical", "plugin")
        assert client.get("/api/plugins/libraries/api/shelves").json()[0]["reader_mode"] == "vertical"
        for bad in ("sideways", "rtl", "ltr"):
            refused = client.patch(f"/api/plugins/libraries/api/shelves/{lib}", json={"reader_mode": bad})
            assert refused.status_code == 400
            assert client.patch(f"/api/series/{sid}", json={"reader_mode": bad}).status_code == 400

        # the owner's choice wins; "default" works it out again
        client.patch(f"/api/series/{sid}", json={"reader_mode": "paged"})
        assert direction(client, sid) == ("paged", "series")
        client.patch(f"/api/series/{sid}", json={"reader_mode": "default"})
        assert direction(client, sid) == ("vertical", "plugin")
    finally:
        client.put("/api/settings", json={"reader_mode": old_default})
        for shelf in client.get("/api/plugins/libraries/api/shelves").json():
            client.patch(f"/api/plugins/libraries/api/shelves/{shelf['id']}", json={"reader_mode": "default"})
        set_series(sid, **old)


def test_old_directions_become_pages(client):
    """Migration 4: rtl and ltr (series, library folders, the default) all become paged; vertical stays."""
    sid, other = series_id(), series_id("Hana to Akuma")
    lib = client.get("/api/libraries").json()[0]["id"]
    old_default = client.get("/api/settings").json()["reader_mode"]
    try:
        set_series(sid, reader_mode="rtl")
        set_series(other, reader_mode="vertical")
        with SessionLocal() as db:
            db.get_one(Library, lib).reader_mode = "ltr"
            db.commit()
        with appdb.get_engine().begin() as conn:
            conn.execute(text("INSERT OR REPLACE INTO setting (key, value) VALUES ('reader_mode', '\"rtl\"')"))
            conn.execute(text("INSERT OR REPLACE INTO setting (key, value) VALUES ('reader_tap_invert', 'true')"))
            appdb.MIGRATIONS[3](conn)
        with SessionLocal() as db:
            assert db.get_one(Series, sid).reader_mode == "paged"
            assert db.get_one(Series, other).reader_mode == "vertical"
            assert db.get_one(Library, lib).reader_mode == "paged"
            assert appdb.get_setting(db, "reader_mode") == "paged"
            assert appdb.get_setting(db, "reader_tap_invert") is None
    finally:
        client.put("/api/settings", json={"reader_mode": old_default})
        with SessionLocal() as db:
            db.get_one(Library, lib).reader_mode = None
            db.commit()
        set_series(sid, reader_mode=None)
        set_series(other, reader_mode=None)


def test_plugins_get_the_direction(client):
    from app.plugins import Context, Plugin
    sid = series_id()
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        ctx = Context(Plugin(), db)
        assert ctx.reading_direction(s) in ("paged", "vertical")


def test_two_pages_order(client):
    """Two pages side by side (#276): printed right to left for Japanese manga and when the country isn't
    known, left to right for Korean and Chinese books. Turning pages stays forward to the right."""
    sid = series_id()
    with SessionLocal() as db:
        old = db.get_one(Series, sid).country_of_origin
    book = client.get(f"/api/series/{sid}/books").json()[0]["id"]
    try:
        for country, rtl in [(None, True), ("JP", True), ("jp", True), ("KR", False), ("CN", False), ("TW", False)]:
            set_series(sid, country_of_origin=country)
            assert client.get(f"/api/books/{book}").json()["right_to_left"] is rtl, country
    finally:
        set_series(sid, country_of_origin=old)


def test_two_pages_setting(client):
    s = client.get("/api/settings").json()
    assert s["reader_spread"] == "off"
    try:
        for value in ("auto", "on", "off"):
            assert client.put("/api/settings", json={"reader_spread": value}).status_code == 200
            assert client.get("/api/settings").json()["reader_spread"] == value
    finally:
        client.put("/api/settings", json={"reader_spread": "off"})
