"""The library's and the problems' notifications (#513, step 4): new series and books per person, new rows in Needs
attention, a failed scan, a missing library folder and a plugin that didn't start."""

import pytest

from app import library_notices, users
from app.db import SessionLocal, get_setting, set_setting
from app.models import Notification, Series
from app.plugins import Context, Plugin, manager

PEOPLE = [users.User(1, "Ivo", True), users.User(8, "Kid", False)]
HIDDEN: set[int] = set()  # series Kid may not see


class Accounts(Plugin):
    """Two accounts; Kid doesn't see the series in HIDDEN."""

    id = "library-notices-accounts-test"

    def find_user(self, ctx: Context, user_id: int, /) -> users.User | None:
        return next((u for u in PEOPLE if u.id == user_id), None)

    def list_users(self, ctx: Context, /) -> list[users.User]:
        return PEOPLE

    def series_filter(self, ctx: Context, request: object, /) -> list:
        return [Series.id.not_in(HIDDEN)] if users.current().id == 8 and HIDDEN else []


@pytest.fixture
def accounts(client):
    plugin = Accounts()
    manager.plugins[plugin.id] = plugin
    manager._found = (None, {})
    yield plugin
    del manager.plugins[plugin.id]
    manager._found = (None, {})
    HIDDEN.clear()


@pytest.fixture(autouse=True)
def empty(client):
    def clean():
        with SessionLocal() as db:
            db.query(Notification).delete()
            for key in (library_notices.ATTENTION_SEEN, library_notices.FOLDERS_SENT, library_notices.PLUGINS_SENT):
                set_setting(db, key, None)
            db.commit()

    clean()
    yield
    clean()


def mine(user_id, key):
    with SessionLocal() as db:
        return (
            db.query(Notification)
            .filter(Notification.user_id == user_id, Notification.plugin == "", Notification.key == key)
            .all()
        )


def count(n: Notification) -> int:
    assert n.values is not None, "a count is in the values"
    return n.values["n"]


def two_series():
    with SessionLocal() as db:
        return [s.id for s in db.query(Series).order_by(Series.id).limit(2)]


def test_new_series_and_books_per_person(accounts, client):
    a, b = two_series()
    HIDDEN.add(b)  # Kid doesn't see b
    event = {
        "books": [
            {"book": 101, "series": a, "new_series": True},
            {"book": 102, "series": a, "new_series": True},
            {"book": 103, "series": b, "new_series": False},
            {"book": 104, "series": b, "new_series": False},
        ]
    }
    library_notices.books_added(event)
    [ivo_series] = mine(1, "new-series")
    [ivo_books] = mine(1, "new-books")
    assert count(ivo_series) == 1 and count(ivo_books) == 2
    assert [count(n) for n in mine(8, "new-series")] == [1]
    assert mine(8, "new-books") == []  # only b's books: Kid can't see b

    library_notices.books_added(event)  # the next scan's, while unread: they add up
    assert count(mine(1, "new-books")[0]) == 4
    with SessionLocal() as db:  # read: the next one starts again
        db.query(Notification).update({"read_at": Notification.created_at})
        db.commit()
    library_notices.books_added(event)
    [again] = mine(1, "new-books")
    assert count(again) == 2 and again.read_at is None
    said = client.get("/api/notifications").json()["items"]
    assert {n["title"] for n in said} >= {"1 new series", "2 new books"}


class Problems(Plugin):
    """A Needs attention list that asks to be told, with the rows in ROWS."""

    id = "library-notices-problems-test"
    provides = {"attention:list": 1}
    attention_lists = [
        {"key": "broken", "label": "Broken", "alert": True, "notify": ("{n} new broken", "{n} new broken")}
    ]
    rows: list[dict] = []

    def attention_rows(self, ctx: Context, key: str, request: object, /) -> list[dict]:
        return list(self.rows)


def test_new_rows_in_needs_attention(client, monkeypatch):
    from app.api import attention

    plugin = Problems()
    monkeypatch.setattr(attention, "attention_lists", lambda running=None: [(plugin, {**plugin.attention_lists[0]})])

    def look(*keys):
        plugin.rows = [{"key": f"x:{k}", "series": f"Series {k}"} for k in keys]
        with SessionLocal() as db:
            library_notices.attention_news(db)
        return mine(1, "attention:broken")

    assert look(1, 2) == []  # the first look only remembers what's there
    assert look(1, 2) == []  # nothing new
    [n] = look(1, 2, 3)
    assert count(n) == 1 and n.values == {**(n.values or {}), "names": "Series 3"}
    assert n.link == "#/settings/attention/broken"
    [n] = look(1, 2, 3, 4, 5)  # unread: added up
    assert count(n) == 3
    [n] = look(2)  # fixed ones: nothing to tell, and not counted again if they come back as new
    assert count(n) == 3
    with SessionLocal() as db:
        db.query(Notification).update({"read_at": Notification.created_at})
        db.commit()
    [n] = look(2, 1)  # 1 is new again since it went away; read: a fresh count
    assert count(n) == 1 and n.read_at is None


def test_ignored_rows_and_the_kept_window(client, monkeypatch):
    """An un-ignored row isn't news (it was remembered, just not told); rows past MAX_KEPT are never told, rather
    than told again after every scan."""
    from app.api import attention

    plugin = Problems()
    monkeypatch.setattr(attention, "attention_lists", lambda running=None: [(plugin, {**plugin.attention_lists[0]})])
    monkeypatch.setattr(library_notices, "MAX_KEPT", 3)

    def look(*keys, ignored=()):
        plugin.rows = [{"key": f"x:{k}", "series": f"Series {k}"} for k in keys]
        with SessionLocal() as db:
            set_setting(db, "attention_ignored", [f"x:{k}" for k in ignored])
            db.commit()
            library_notices.attention_news(db)
        return mine(1, "attention:broken")

    try:
        assert look(1, ignored=(1,)) == []  # first look
        assert look(1, 2, ignored=(1, 2)) == []  # 2 is new but ignored: not told
        assert look(1, 2) == []  # un-ignored: not news
        [n] = look(1, 2, 3, 4, 5, 6)  # the window is the 3 first keys: only 3 is new
        assert count(n) == 1
        look(1, 2, 3, 4, 5, 6)  # 4, 5, 6 are past the window: never news, the count stays
        [n] = look(1, 2, 3, 4, 5, 6)
        assert count(n) == 1
    finally:
        with SessionLocal() as db:
            set_setting(db, "attention_ignored", [])
            db.commit()


def test_a_vanished_series_doesnt_stop_the_others(client):
    a, _ = two_series()
    library_notices.books_added(
        {"books": [{"book": 1, "series": 999999, "new_series": True}, {"book": 2, "series": a, "new_series": True}]}
    )
    assert [count(n) for n in mine(1, "new-series")] == [1]


def test_a_failed_scan_is_told_once_and_taken_back():
    library_notices.scan_ended(False)
    library_notices.scan_ended(False)
    assert len(mine(1, "scan-failed")) == 1
    library_notices.scan_ended(True)
    assert mine(1, "scan-failed") == []


def test_a_missing_folder_is_told_once_and_taken_back(client):
    def check(missing):
        with SessionLocal() as db:
            library_notices.folders_checked(db, {7: "Comics", 9: "Manga"}, missing)
        return [(n.key, n.values) for n in mine(1, "folder-missing:7") + mine(1, "folder-missing:9")]

    assert check({7}) == [("folder-missing:7", {"library": "Comics"})]
    with SessionLocal() as db:  # read it; the next scan finds it still missing: not told again
        db.query(Notification).update({"read_at": Notification.created_at})
        db.commit()
    check({7})
    assert mine(1, "folder-missing:7")[0].read_at is not None
    assert check(set()) == []  # back: taken back
    said = client.get("/api/notifications").json()["items"]
    assert said == []

    check({9})  # missing, then the library is removed: a scan of every library takes it back
    with SessionLocal() as db:
        library_notices.folders_checked(db, {7: "Comics"}, set())  # one library's scan: 9 isn't looked at
    assert len(mine(1, "folder-missing:9")) == 1
    with SessionLocal() as db:
        library_notices.folders_checked(db, {7: "Comics"}, set(), everything=True)
    assert mine(1, "folder-missing:9") == []


def test_a_plugin_that_failed(client):
    with SessionLocal() as db:
        library_notices.plugin_failed(db, "tracker", "Tracker", "KeyError: 'x'\nmore lines")
        library_notices.plugin_failed(db, "tracker", "Tracker", "KeyError: 'x'")  # the same error: once
    [n] = mine(1, "plugin-failed:tracker")
    with SessionLocal() as db:
        db.query(Notification).update({"read_at": Notification.created_at})
        db.commit()
    with SessionLocal() as db:
        library_notices.plugin_failed(db, "tracker", "Tracker", "ValueError: other")  # another error: told again
    [n] = mine(1, "plugin-failed:tracker")
    assert n.read_at is None and n.values == {"plugin": "Tracker", "error": "ValueError: other"}
    item = client.get("/api/notifications").json()["items"][0]
    assert item["title"] == "Tracker didn't start" and item["body"] == "ValueError: other"
    with SessionLocal() as db:
        library_notices.plugin_started(db, "tracker")
    assert mine(1, "plugin-failed:tracker") == []

    with SessionLocal() as db:  # failed, then switched off (or uninstalled): it goes, and isn't kept as told
        library_notices.plugin_failed(db, "tracker", "Tracker", "KeyError: 'x'")
        library_notices.plugins_running(db, {"something-else"})
        assert "tracker" not in (get_setting(db, library_notices.PLUGINS_SENT, {}) or {})
    assert mine(1, "plugin-failed:tracker") == []

    with SessionLocal() as db:  # a file that didn't load, then loads
        library_notices.plugin_load_errors(db, {"broken.py": "SyntaxError"})
    assert len(mine(1, "plugin-failed:file:broken.py")) == 1
    with SessionLocal() as db:
        library_notices.plugin_load_errors(db, {})
    assert mine(1, "plugin-failed:file:broken.py") == []
