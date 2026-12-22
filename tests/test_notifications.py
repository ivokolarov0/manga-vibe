"""Notifications (#513, step 1): sending (the app's, ctx.notify), replacing by key, each person's own inbox, the API,
translation, the upkeep and a removed account's."""

from datetime import timedelta

import pytest

from app import i18n, notifications, users
from app.db import SessionLocal
from app.models import Notification, now
from app.plugins import Context, Plugin, manager

PEOPLE = [users.User(1, "Ivo", True), users.User(7, "Mia", True), users.User(8, "Kid", False)]


class Accounts(Plugin):
    """Three accounts, two of them admins."""

    id = "notify-accounts-test"

    def find_user(self, ctx: Context, user_id: int, /) -> users.User | None:
        return next((u for u in PEOPLE if u.id == user_id), None)

    def list_users(self, ctx: Context, /) -> list[users.User]:
        return PEOPLE


class OldAccounts(Plugin):
    """Keeps the accounts but can't list them (before Plugin API 73)."""

    id = "notify-old-accounts-test"

    def find_user(self, ctx: Context, user_id: int, /) -> users.User | None:
        return None


class Sender(Plugin):
    id = "notify-sender-test"
    notification_categories = [
        {"key": "found", "label": "Found", "icon": "search"},
        {"key": "Bad Key!", "label": "Never"},
    ]


@pytest.fixture
def accounts(client):
    plugin = Accounts()
    manager.plugins[plugin.id] = plugin
    manager._found = (None, {})
    yield plugin
    del manager.plugins[plugin.id]
    manager._found = (None, {})


@pytest.fixture
def sender(client):
    plugin = Sender()
    manager.plugins[plugin.id] = plugin
    manager._found = (None, {})
    yield plugin
    del manager.plugins[plugin.id]
    manager._found = (None, {})


@pytest.fixture(autouse=True)
def empty_inbox():
    """Before (other tests' app may have sent some, e.g. the update checks' Updates notifications) and after."""

    def empty():
        with SessionLocal() as db:
            db.query(Notification).delete()
            db.commit()

    empty()
    yield
    empty()


def _rows(db, user_id=None):
    q = db.query(Notification).order_by(Notification.id)
    return q.filter(Notification.user_id == user_id).all() if user_id is not None else q.all()


def test_to_admins_all_or_one(accounts):
    with SessionLocal() as db:
        assert notifications.send(db, "updates", "Admins only") == 2
        assert notifications.send(db, "library", "Everyone", to="all") == 3
        assert notifications.send(db, "problems", "Just Kid", to=8) == 1
        db.commit()
        by_user = {u.id: [n.title for n in _rows(db, u.id)] for u in PEOPLE}
    assert by_user == {1: ["Admins only", "Everyone"], 7: ["Admins only", "Everyone"], 8: ["Everyone", "Just Kid"]}


def test_without_accounts_it_is_the_owner(client):
    with SessionLocal() as db:
        assert notifications.send(db, "library", "Hi", to="all") == 1
        assert [n.user_id for n in _rows(db)] == [users.OWNER.id]


def test_the_same_key_replaces_it_unread_again(client):
    with SessionLocal() as db:
        notifications.send(db, "updates", "MangaVibe {version} is out", values={"version": "1.8"}, key="app")
        first = _rows(db)[0]
        first.read_at = now()
        db.commit()
        notifications.send(db, "updates", "MangaVibe {version} is out", values={"version": "1.9"}, key="app")
        notifications.send(db, "updates", "Another one")  # no key: a new one
        db.commit()
        rows = _rows(db)
        assert len(rows) == 2 and rows[0].id == first.id
        assert rows[0].values == {"version": "1.9"} and rows[0].read_at is None
        assert notifications.as_dict(rows[0])["title"] == "MangaVibe 1.9 is out"


def test_what_send_refuses(client):
    with SessionLocal() as db:
        for kwargs in (
            {"category": "nope"},
            {"to": "everybody"},
            {"to": True},
            {"link": "javascript:alert(1)"},
            {"link": "//evil.example/x"},
            {"link": "/\\evil.example/x"},  # a browser reads /\host as //host
            {"link": "#/series/3\\x"},
            {"title": ""},
            {"title": "   "},
            {"title": ("one",)},
            {"title": "x" * (notifications.MAX_TITLE + 1)},  # refused, not cut: its translation must be found
            {"body": "x" * (notifications.MAX_BODY + 1)},
            {"key": "k" * (notifications.MAX_KEY + 1)},  # never cut: two keys can't become one
            {"values": ["x"]},
            {"to": 4711},  # no such account: a row nobody would ever see
        ):
            args = {"category": "library", "title": "Hi", **kwargs}
            with pytest.raises(ValueError):
                notifications.send(db, **args)
        for link in ("#/series/3", "/api/x", "https://example.com/a?b=c"):
            notifications.send(db, "library", "Hi", link=link)
        db.rollback()


def test_accounts_that_cant_be_listed_are_a_value_error(client):
    plugin = OldAccounts()
    manager.plugins[plugin.id] = plugin
    manager._found = (None, {})
    try:
        with SessionLocal() as db:
            with pytest.raises(ValueError):
                notifications.send(db, "library", "Hi", to="all")
            with pytest.raises(ValueError):
                notifications.send(db, "library", "Hi", to=1)  # it doesn't know them
    finally:
        del manager.plugins[plugin.id]
        manager._found = (None, {})


def test_one_row_per_person_and_key_even_from_two_sessions(client):
    """Two senders with the same key: the second replaces the first, in one statement (the unique index)."""
    with SessionLocal() as one:
        notifications.send(one, "library", "First", key="latest")
        one.commit()
    with SessionLocal() as two:
        notifications.send(two, "library", "Second", key="latest")
        notifications.send(two, "library", "Other sender", key="latest", plugin=Sender())
        two.commit()
        assert [(n.title, n.plugin) for n in _rows(two)] == [("Second", ""), ("Other sender", "notify-sender-test")]


def test_a_plugin_sends_in_its_own_categories(sender):
    with SessionLocal() as db:
        ctx = Context(sender, db)
        assert ctx.notify("found", "Found it", link="#/series/1", to=1) == 1
        assert ctx.notify("library", "In the app's category", to=1) == 1
        with pytest.raises(ValueError):
            ctx.notify("other-plugin.found", "Not its own")
        with pytest.raises(ValueError):
            ctx.notify("Bad Key!", "Left out with a warning")
        db.commit()
        rows = _rows(db)
        assert [(n.category, n.plugin) for n in rows] == [
            ("notify-sender-test.found", "notify-sender-test"),
            ("library", "notify-sender-test"),
        ]
    cats = {c["key"]: c for c in notifications.category_list()}
    assert list(cats)[:4] == ["updates", "plugins", "library", "problems"]
    assert cats["notify-sender-test.found"] == {"key": "notify-sender-test.found", "label": "Found", "icon": "search"}
    assert not any("Bad" in k for k in cats)


def test_plural_titles_and_translation(client, languages):
    with SessionLocal() as db:
        notifications.send(db, "library", i18n.Nn_("{n} new series", "{n} new series"), values={"n": 1})
        notifications.send(db, "library", i18n.Nn_("{n} new book", "{n} new books"), values={"n": 3})
        notifications.send(
            db, "library", i18n.N_("Library"), body="{what} in {where}", values={"what": 2, "where": "A"}
        )
        db.commit()
        said = [notifications.as_dict(n) for n in _rows(db)]
        assert [s["title"] for s in said] == ["1 new series", "3 new books", "Library"]
        assert said[2]["body"] == "2 in A"
        with i18n.using("de"):
            german = notifications.as_dict(_rows(db)[2])["title"]
            labels = {c["key"]: c["label"] for c in notifications.category_list()}
    assert german == i18n.catalog("de").gettext("Library") != "Library"
    assert labels["library"] == german


def test_a_plural_title_is_found_for_the_po_files():
    assert i18n.python_texts('Nn_("{n} new book", "{n} new books")') == [("{n} new book", "{n} new books")]
    assert i18n.Nn_("a", "b") == ("a", "b")


def test_the_api_is_each_persons_own(client, accounts):
    with SessionLocal() as db:
        notifications.send(db, "library", "Mine A", to=1)
        notifications.send(db, "problems", "Mine B", to=1)
        notifications.send(db, "library", "Theirs", to=7)
        db.commit()
        theirs = _rows(db, 7)[0].id
    got = client.get("/api/notifications").json()
    assert [n["title"] for n in got["items"]] == ["Mine B", "Mine A"]
    assert got["unread"] == {"library": 1, "problems": 1} and got["unread_total"] == 2
    assert [c["key"] for c in got["categories"]][:4] == ["updates", "plugins", "library", "problems"]
    assert client.get("/api/notifications", params={"limit": 0}).json()["items"] == []
    assert [n["title"] for n in client.get("/api/notifications", params={"category": "library"}).json()["items"]] == [
        "Mine A"
    ]
    # someone else's can't be read or deleted
    assert client.post(f"/api/notifications/{theirs}/read").status_code == 404
    assert client.delete(f"/api/notifications/{theirs}").status_code == 404

    first = got["items"][1]["id"]
    assert client.post(f"/api/notifications/{first}/read").json() == {"ok": True}
    got = client.get("/api/notifications").json()
    assert got["unread"] == {"problems": 1} and [n["read"] for n in got["items"]] == [False, True]
    assert client.post("/api/notifications/read", params={"category": "library"}).json() == {"read": 0}
    assert client.post("/api/notifications/read").json() == {"read": 1}
    assert client.get("/api/notifications").json()["unread_total"] == 0

    assert client.delete(f"/api/notifications/{first}").json() == {"deleted": 1}
    assert client.delete("/api/notifications", params={"category": "library"}).json() == {"deleted": 0}
    assert client.delete("/api/notifications").json() == {"deleted": 1}
    assert client.get("/api/notifications").json()["items"] == []
    with SessionLocal() as db:
        assert [n.title for n in _rows(db)] == ["Theirs"]


def test_muted_categories_dont_reach_that_person(client, accounts):
    """Step 5: each person mutes categories of their own; what's sent in them doesn't reach them, what they have
    stays."""
    try:
        with SessionLocal() as db:
            notifications.send(db, "library", "Before", to="all")
            db.commit()
        version = client.get("/api/notifications", params={"limit": 0}).json()["version"]
        r = client.put("/api/notifications/muted", json={"categories": ["library", "Not A Name!", "typo", "library"]})
        assert r.json() == {"categories": ["library"]}  # only categories there are, each once
        assert client.get("/api/notifications/muted").json() == {"categories": ["library"]}
        assert client.get("/api/notifications").json()["muted"] == ["library"]
        # another device's open page sees it: the version the bell polls changes with the mutes
        assert client.get("/api/notifications", params={"limit": 0}).json()["version"] != version
        with SessionLocal() as db:
            assert notifications.send(db, "library", "After", to="all") == 2  # Mia and Kid, not the owner
            assert notifications.send(db, "updates", "Other category", to=1) == 1
            db.commit()
            mine = [n.title for n in _rows(db, 1)]
            assert mine == ["Before", "Other category"]  # what they had stays
            assert [n.title for n in _rows(db, 7)] == ["Before", "After"]  # muting is each person's own
        assert client.put("/api/notifications/muted", json={"categories": ["x"] * 201}).status_code == 422
    finally:
        client.put("/api/notifications/muted", json={"categories": []})
    with SessionLocal() as db:
        assert notifications.muted(db, 1) == set()


def test_a_muted_persons_keyed_one_is_still_brought_up_to_date(client):
    """Muted: nothing new, but "1.8 is out" they have becomes "1.9 is out", as read or unread as it was."""
    try:
        with SessionLocal() as db:
            notifications.send(db, "updates", "Out: {v}", values={"v": "1.8"}, key="app", to=1)
            db.commit()
        client.put("/api/notifications/muted", json={"categories": ["updates"]})
        with SessionLocal() as db:
            assert notifications.send(db, "updates", "Out: {v}", values={"v": "1.9"}, key="app", to=1) == 0
            assert notifications.send(db, "updates", "Something new", to=1) == 0
            db.commit()
            [n] = _rows(db, 1)
            assert n.values == {"v": "1.9"} and n.read_at is None
            n.read_at = now()
            db.commit()
            notifications.send(db, "updates", "Out: {v}", values={"v": "2.0"}, key="app", to=1)
            db.commit()
            [n] = _rows(db, 1)
            assert n.values == {"v": "2.0"} and n.read_at is not None  # read stays read
    finally:
        client.put("/api/notifications/muted", json={"categories": []})


def test_the_page_has_the_mute_switches(client):
    page = client.get("/").text
    assert 'class="settings-card notif-mute"' in page and "setMuted(c.key" in page


def test_a_gone_plugins_category_is_still_listed(client):
    with SessionLocal() as db:
        db.add(Notification(user_id=1, category="gone-plugin.news", title="Old", plugin="gone-plugin"))
        db.commit()
    cats = client.get("/api/notifications").json()["categories"]
    assert {"key": "gone-plugin.news", "label": "gone-plugin.news", "icon": ""} in cats


def test_prune_keeps_unread_and_recent(client):
    old = now() - timedelta(days=notifications.KEEP_DAYS + 1)
    with SessionLocal() as db:
        db.add_all(
            [
                Notification(user_id=1, category="library", title="read long ago", created_at=old, read_at=old),
                Notification(user_id=1, category="library", title="unread long ago", created_at=old),
                Notification(user_id=1, category="library", title="read now", created_at=old, read_at=now()),
            ]
        )
        db.commit()
        assert notifications.prune(db) == 1
        assert [n.title for n in _rows(db)] == ["unread long ago", "read now"]


def test_the_version_changes_with_any_change(client):
    """The bell's poll compares `version`: it must change when one is added, replaced, read or deleted, even when the
    unread count ends up the same (one read here while another came), and stay the same otherwise."""

    def version():
        return client.get("/api/notifications", params={"limit": 0}).json()["version"]

    def send(title, key=None):
        with SessionLocal() as db:
            notifications.send(db, "library", title, key=key)
            db.commit()

    seen = [version()]
    send("One", key="k")
    seen.append(version())
    assert version() == seen[-1]  # nothing changed
    send("One again", key="k")  # replaced: same id and count
    seen.append(version())
    first = client.get("/api/notifications").json()["items"][0]["id"]
    client.post(f"/api/notifications/{first}/read")
    send("Two")  # read one, another came: the unread count is 1 again
    seen.append(version())
    client.delete(f"/api/notifications/{first}")  # a read one deleted: the unread count stays
    seen.append(version())
    assert len(set(seen)) == len(seen), seen


def test_a_removed_account_takes_its_notifications(accounts):
    with SessionLocal() as db:
        notifications.send(db, "library", "Gone", to=8)
        notifications.send(db, "library", "Kept", to=7)
        db.commit()
        users.forget(db, 8)
        db.commit()
        assert [n.title for n in _rows(db)] == ["Kept"]
