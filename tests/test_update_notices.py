"""The Updates notifications (#513, step 3): a new MangaVibe version and plugin updates reach the admins' inboxes in
place of the big box, once per version, and go when nothing is offered any more."""

import pytest

from app import config, update_notices, updater, users
from app.db import SessionLocal, get_setting, set_setting
from app.models import Notification
from app.plugins import Context, Plugin, manager

RUNNING, NEW, NEWER = "1" * 40, "2" * 40, "3" * 40


def offer(sha, version="v1.9.0", needs_image=False):
    return {"sha": sha, "version": version, "date": "2026-12-01T00:00:00Z", "message": "", "needs_image": needs_image}


@pytest.fixture
def updates(client, monkeypatch):
    """An install that can update itself, running RUNNING; nothing found yet."""
    monkeypatch.setattr(updater, "supported", lambda: True)
    monkeypatch.setattr(updater, "current", lambda: {"sha": RUNNING, "version": "v1.8.0"})
    monkeypatch.setattr(updater, "install_kind", lambda: "docker")
    monkeypatch.setattr(updater, "failed_sha", lambda: None)
    monkeypatch.setattr(updater, "latest", None)
    found = {"latest": offer(NEW)}
    monkeypatch.setattr(updater, "fetch_latest", lambda chan="stable": dict(found["latest"]))

    def clean():  # before too: tests/test_update.py's checks send one (same sha) and remember it was sent
        with SessionLocal() as db:
            db.query(Notification).delete()
            for key in ("update_skipped", update_notices.APP_SENT, "update_latest", "update_checked_at"):
                set_setting(db, key, None)
            db.commit()

    clean()
    yield found
    clean()


def app_notices():
    with SessionLocal() as db:
        return db.query(Notification).filter(Notification.plugin == "", Notification.key == "app").all()


def test_a_new_version_is_a_notification(updates, client):
    client.post("/api/update/check")
    [n] = app_notices()
    assert (n.category, n.link, n.values, n.read_at) == ("updates", "#/settings/updates", {"version": "v1.9.0"}, None)
    item = client.get("/api/notifications").json()["items"][0]
    assert item["title"] == "MangaVibe v1.9.0 is out" and item["key"] == "app" and "Update now" in item["body"]

    # read, then found again by the next check: the same news, not unread again
    client.post(f"/api/notifications/{n.id}/read")
    client.post("/api/update/check")
    [again] = app_notices()
    assert again.id == n.id and again.read_at is not None

    # a newer one: replaces it, unread
    updates["latest"] = offer(NEWER, "v2.0.0")
    client.post("/api/update/check")
    [newer] = app_notices()
    assert newer.values == {"version": "v2.0.0"} and newer.read_at is None


def test_skip_takes_it_back_and_unskip_brings_it(updates, client):
    client.post("/api/update/check")
    assert len(app_notices()) == 1
    client.post("/api/update/skip", json={"sha": NEW})
    assert app_notices() == []
    client.delete("/api/update/skip")
    assert len(app_notices()) == 1


def test_installed_it_is_gone_at_the_start(updates, client, monkeypatch):
    client.post("/api/update/check")
    assert len(app_notices()) == 1
    monkeypatch.setattr(updater, "current", lambda: {"sha": NEW, "version": "v1.9.0"})  # what the update did
    with SessionLocal() as db:
        update_notices.sync_app(db)  # main.py's lifespan does this at the start
        assert get_setting(db, update_notices.APP_SENT) is None
    assert app_notices() == []


def test_a_version_that_needs_a_new_image_says_so(updates, client):
    updates["latest"] = offer(NEW, needs_image=True)
    client.post("/api/update/check")
    body = client.get("/api/notifications").json()["items"][0]["body"]
    assert "Docker image" in body and "Update now" not in body


def test_only_while_update_checks_are_on(updates, client, monkeypatch):
    """Off ("Check for updates every day", or AUTO_UPDATE=0) there was no box: no notification either."""
    client.post("/api/update/check")
    assert len(app_notices()) == 1
    try:
        client.put("/api/settings", json={"auto_update": False})  # taken back at once
        assert app_notices() == []
        client.post("/api/update/check")  # a check by hand: still nothing announced
        assert app_notices() == []
        client.put("/api/settings", json={"auto_update": True})  # on again: told again
        assert len(app_notices()) == 1
        monkeypatch.setattr(config, "AUTO_UPDATE", False)
        with SessionLocal() as db:
            update_notices.sync_app(db)
        assert app_notices() == []
    finally:
        client.put("/api/settings", json={"auto_update": True})


def test_an_admin_made_later_gets_it_and_a_deleted_one_stays_gone(updates, client):
    people = [users.User(1, "Ivo", True)]

    class Accounts(Plugin):
        id = "update-notices-accounts-test"

        def find_user(self, ctx: Context, user_id: int, /) -> users.User | None:
            return next((u for u in people if u.id == user_id), None)

        def list_users(self, ctx: Context, /) -> list[users.User]:
            return people

    plugin = Accounts()
    manager.plugins[plugin.id] = plugin
    manager._found = (None, {})
    try:
        client.post("/api/update/check")
        assert [n.user_id for n in app_notices()] == [1]
        with SessionLocal() as db:  # the owner deletes theirs
            db.query(Notification).filter(Notification.user_id == 1).delete()
            db.commit()
        people.append(users.User(9, "Mia", True))  # made an admin later
        with SessionLocal() as db:
            update_notices.sync_app(db)
        assert [n.user_id for n in app_notices()] == [9]  # Mia gets it; Ivo's doesn't come back
    finally:
        del manager.plugins[plugin.id]
        manager._found = (None, {})


def test_an_admin_who_unmutes_updates_is_told_then(updates, client):
    """Muted, the admin wasn't reached, so isn't remembered as told: unmuted, the next sync tells them."""
    try:
        client.put("/api/notifications/muted", json={"categories": ["updates"]})
        client.post("/api/update/check")
        assert app_notices() == []
        client.put("/api/notifications/muted", json={"categories": []})
        with SessionLocal() as db:
            update_notices.sync_app(db)
        assert len(app_notices()) == 1
    finally:
        client.put("/api/notifications/muted", json={"categories": []})


def test_without_self_update_nothing_is_sent(client):
    """Tests run outside the Docker image: no updates, so no notification, whatever was found before."""
    with SessionLocal() as db:
        update_notices.sync_app(db)
    assert app_notices() == []


def test_plugin_updates(client, monkeypatch):
    offers = [("AniList", "2.0")]
    monkeypatch.setattr(update_notices, "plugin_offers", lambda db: list(offers))

    def sync():
        with SessionLocal() as db:
            update_notices.sync_plugins(db)
            return db.query(Notification).filter(Notification.plugin == "", Notification.key == "plugins").all()

    try:
        [n] = sync()
        said = client.get("/api/notifications").json()["items"][0]
        assert said["title"] == "1 plugin update" and said["body"] == "New versions: AniList 2.0"
        assert said["link"] == "#/settings/plugins"

        offers.append(("Tracker", "1.1"))  # one more: news, unread again
        client.post(f"/api/notifications/{n.id}/read")
        [n] = sync()
        assert n.read_at is None and client.get("/api/notifications").json()["items"][0]["title"] == "2 plugin updates"

        client.post(f"/api/notifications/{n.id}/read")
        version = client.get("/api/notifications", params={"limit": 0}).json()["version"]
        offers.pop()  # one updated: only the text changes, read stays read
        [n] = sync()
        assert n.read_at is not None and n.values == {"n": 1, "names": "AniList 2.0"}
        # but an open panel must see it: the version the bell polls changes with the text
        assert client.get("/api/notifications", params={"limit": 0}).json()["version"] != version

        offers.clear()  # nothing left: taken back
        assert sync() == []
    finally:
        with SessionLocal() as db:
            db.query(Notification).delete()
            set_setting(db, update_notices.PLUGINS_SENT, None)
            db.commit()
