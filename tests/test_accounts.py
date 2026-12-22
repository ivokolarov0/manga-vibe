"""Accounts, a built-in plugin (app/plugins/builtin/accounts/), and the core's users (app/users.py): each
account has its own reading, favorites and reader settings; admins manage the app; an admin picks the
libraries an account sees."""

import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal, set_setting
from app.models import Progress, SeriesState, Setting
from app.plugins import manager
from app.plugins.builtin.accounts import core as accounts
from app.plugins.builtin.libraries import core as shelves

A = "/api/plugins/accounts/api"
L = "/api/plugins/libraries/api"


def series_ids(c, **params):
    r = c.get("/api/series", params={"limit": 200, **params})
    assert r.status_code == 200, r.text
    return {s["title"]: s["id"] for s in r.json()["items"]}


@pytest.fixture
def accounts_on(client):
    """Accounts switched on, with the admin "Ivo" logged in on `client`; a second browser for others."""
    from app.main import app

    assert next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == "accounts")["enabled"] is False
    assert client.put("/api/plugins/accounts", json={"enabled": True}).status_code == 200
    other = TestClient(app)
    try:
        yield other
    finally:
        # off again (not through the API: nobody may be logged in any more), and forget the accounts
        client.cookies.clear()
        manager.set_enabled("accounts", False)
        with SessionLocal() as db:
            set_setting(db, "plugins_disabled", sorted(manager.disabled))
            db.query(Setting).filter(Setting.key.in_([accounts.KEY, shelves.ACCESS_KEY])).delete()
            db.query(Setting).filter(Setting.key.like("user:%")).delete(synchronize_session=False)
            db.query(Progress).filter(Progress.user_id != 1).delete()
            db.query(SeriesState).filter(SeriesState.user_id != 1).delete()
            db.commit()
        accounts.invalidate()
        shelves.invalidate()


def test_off_by_default_then_setup(client, accounts_on):
    # on: nothing works without logging in, except the page itself and the login
    assert client.get("/api/series").status_code == 401
    assert client.get("/api/series").json()["detail"]["login"] is True
    assert client.get("/").status_code == 200
    assert client.get(f"{A}/me").json() == {"user": None, "setup": True}
    assert client.post(f"{A}/login", json={"name": "x", "password": "yyyy"}).status_code == 403
    # the first account is the admin, with the owner's reading (user 1)
    r = client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret1"})
    assert r.json()["user"] == {"id": 1, "name": "Ivo", "admin": True}
    assert client.post(f"{A}/setup", json={"name": "Two", "password": "secret2"}).status_code == 409
    assert client.get("/api/settings").json()["me"] == {"id": 1, "name": "Ivo", "can_manage": True}
    assert client.get("/api/series").status_code == 200


def test_all_users_without_accounts_is_the_owner(client):
    """all_users (Plugin API 73, #480)."""
    from app import users
    from app.plugins.sdk import all_users

    with SessionLocal() as db:
        assert all_users(db) == [users.OWNER]


def test_all_users_asks_the_plugin_that_keeps_the_accounts(client):
    """The plugin find_user() asks lists them too; one that can't (before API 73) is an error, not the owner."""
    from app import users
    from app.plugins import Context, Plugin
    from app.plugins.sdk import all_users

    people = [users.User(1, "One"), users.User(5, "Five", False)]

    class Old(Plugin):
        id = "old-accounts-test"

        def find_user(self, ctx: Context, user_id: int, /) -> users.User | None:
            return next((u for u in people if u.id == user_id), None)

    class New(Old):
        id = "new-accounts-test"

        def list_users(self, ctx: Context, /) -> list[users.User]:
            return people

    class Broken(New):
        id = "broken-accounts-test"

        def list_users(self, ctx: Context, /) -> list[users.User]:
            raise RuntimeError("no")

    for plugin, expected in ((New(), people), (Old(), LookupError), (Broken(), RuntimeError)):
        manager.plugins[plugin.id] = plugin
        manager._found = (None, {})  # the enabled list is worked out again
        try:
            with SessionLocal() as db:
                if isinstance(expected, list):
                    assert all_users(db) == expected
                else:
                    with pytest.raises(expected):
                        all_users(db)
        finally:
            del manager.plugins[plugin.id]
            manager._found = (None, {})


def test_all_users_lists_every_account(client, accounts_on):
    from app import users
    from app.plugins.sdk import all_users

    with SessionLocal() as db:
        assert all_users(db) == []  # before the first account: nobody yet
    client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret1"})
    kid = client.post(f"{A}/accounts", json={"name": "Kid", "password": "kid1", "admin": False}).json()
    with SessionLocal() as db:
        assert all_users(db) == [users.User(1, "Ivo", True), users.User(kid["id"], "Kid", False)]
    client.delete(f"{A}/accounts/{kid['id']}")
    with SessionLocal() as db:
        assert [u.id for u in all_users(db)] == [1]


def test_each_account_reads_on_its_own(client, accounts_on):
    other = accounts_on
    # before accounts: the owner read a book and starred a series
    client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret1"})
    sid = series_ids(client)["Series B"]
    book = client.get(f"/api/series/{sid}/books").json()[0]["id"]
    client.put(f"/api/books/{book}/progress", json={"page": 1})
    client.patch(f"/api/series/{sid}", json={"favorite": True})
    client.post(f"{A}/accounts", json={"name": "Kid", "password": "kid1", "admin": False})
    assert client.post(f"{A}/accounts", json={"name": "kid", "password": "kid2"}).status_code == 400  # same name

    assert other.post(f"{A}/login", json={"name": "kid", "password": "nope"}).status_code == 403
    assert other.post(f"{A}/login", json={"name": " Kid ", "password": "kid1"}).status_code == 200
    me = other.get("/api/settings").json()["me"]
    assert me["name"] == "Kid" and me["can_manage"] is False
    # the kid's own: nothing read, no favorites, nothing to continue
    assert client.get(f"/api/books/{book}/progress").json()["page"] == 1
    assert other.get(f"/api/books/{book}/progress").json() == {"page": 0, "completed": False, "updated_at": None}
    assert "Series B" in series_ids(client, fav=1) and not series_ids(other, fav=1)
    assert sid in [s["id"] for s in client.get("/api/continue-reading").json()]
    assert sid not in [s["id"] for s in other.get("/api/continue-reading").json()]
    # what the kid does stays the kid's
    other.put(f"/api/books/{book}/progress", json={"page": 2})
    other.patch(f"/api/series/{sid}", json={"reading_status": "on_hold"})
    assert client.get(f"/api/books/{book}/progress").json()["page"] == 1
    assert other.get(f"/api/series/{sid}").json()["manual_reading_status"] == "on_hold"
    assert client.get(f"/api/series/{sid}").json()["manual_reading_status"] is None
    assert "Series B" in series_ids(other, read="on_hold") and "Series B" not in series_ids(client, read="on_hold")
    # Settings → Reader is each one's own; the rest only for admins
    assert other.put("/api/settings", json={"reader_mode": "vertical"}).status_code == 200
    assert other.get("/api/settings").json()["reader_mode"] == "vertical"
    assert client.get("/api/settings").json()["reader_mode"] != "vertical"
    assert other.get(f"/api/series/{sid}").json()["direction"]["mode"] == "vertical"
    assert other.put("/api/settings", json={"card_size": "large"}).status_code == 403
    # the theme is each one's own too
    assert other.put("/api/settings", json={"theme": "light"}).json()["theme"] == "light"
    assert client.get("/api/settings").json()["theme"] != "light"
    # the library page's own "per page" picker is for everyone
    assert other.put("/api/settings", json={"library_page_size": 120}).json()["library_page_size"] == 120
    assert client.get("/api/settings").json()["library_page_size"] != 120
    # and the grid/list switch
    assert client.get("/api/settings").json()["library_view"] == "grid"
    assert other.put("/api/settings", json={"library_view": "list"}).json()["library_view"] == "list"
    assert client.get("/api/settings").json()["library_view"] == "grid"
    # and a series page's books view, the default and each series' own
    assert other.put("/api/settings", json={"series_book_view": "list"}).status_code == 200
    assert client.get(f"/api/series/{sid}").json()["book_view_default"] == "grid"
    assert other.patch(f"/api/series/{sid}", json={"book_view": "shelf"}).status_code == 200
    assert other.get(f"/api/series/{sid}").json()["book_view"] == "shelf"
    assert client.get(f"/api/series/{sid}").json()["book_view"] is None
    # and saved searches
    other.post("/api/plugins/saved-searches/api/searches", json={"name": "Mine", "query": "fav=1"})
    assert [x["name"] for x in other.get("/api/plugins/saved-searches/api/searches").json()] == ["Mine"]
    assert client.get("/api/plugins/saved-searches/api/searches").json() == []

    # deleting the kid deletes the kid's reading
    kid = next(a["id"] for a in client.get(f"{A}/accounts").json() if a["name"] == "Kid")
    assert client.delete(f"{A}/accounts/{kid}").status_code == 200
    with SessionLocal() as db:
        assert not db.query(Progress).filter(Progress.user_id == kid).count()
        assert not db.query(SeriesState).filter(SeriesState.user_id == kid).count()
    assert other.get("/api/series").status_code == 401  # logged out: the account is gone
    client.put(f"/api/books/{book}/progress", json={"page": 0, "completed": False})
    client.patch(f"/api/series/{sid}", json={"favorite": False})


def test_only_admins_manage(client, accounts_on):
    other = accounts_on
    client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret1"})
    client.post(f"{A}/accounts", json={"name": "Kid", "password": "kid1"})
    other.post(f"{A}/login", json={"name": "Kid", "password": "kid1"})
    sid = series_ids(other)["Series B"]
    book = other.get(f"/api/series/{sid}/books").json()[0]["id"]
    for method, url, body in (
        ("post", "/api/scan", None),
        ("get", "/api/plugins", None),
        ("get", "/api/folders", None),
        ("put", f"/api/series/{sid}/metadata", {"title_english": "x"}),
        ("delete", f"/api/series/{sid}", None),
        ("patch", f"/api/series/{sid}", {"reader_mode": "vertical"}),
        ("post", f"/api/series/{sid}/refresh", None),
        ("patch", f"/api/books/{book}", {"volume": 2}),
        ("post", f"/api/series/{sid}/reorder", {"ids": [book]}),
        ("delete", f"/api/series/{sid}/reorder", None),
        ("put", "/api/plugins/accounts", {"enabled": False}),
        ("get", "/api/update", None),
        ("post", f"{A}/accounts", {"name": "Hack", "password": "hack"}),
        ("post", f"{L}/shelves", {"name": "Mine"}),
        ("post", "/api/series/bulk", {"ids": [sid], "action": "refresh"}),
    ):
        r = getattr(other, method)(url, **({"json": body} if body is not None else {}))
        assert r.status_code == 403, (method, url, r.status_code)
    # but reading things are the kid's to do
    assert other.patch(f"/api/series/{sid}", json={"favorite": True}).status_code == 200
    assert other.post("/api/series/bulk", json={"ids": [sid], "action": "read"}).json()["done"] == 1
    assert other.post(f"/api/series/{sid}/mark-unread").status_code == 200
    # unread on series never touched makes no empty rows
    kid = other.get("/api/settings").json()["me"]["id"]
    ids = list(series_ids(other).values())
    other.post("/api/series/bulk", json={"ids": ids, "action": "unread"})
    with SessionLocal() as db:
        empty = (
            db.query(SeriesState)
            .filter(
                SeriesState.user_id == kid,
                SeriesState.favorite.is_(False),
                SeriesState.reading_status.is_(None),
                SeriesState.last_read_at.is_(None),
            )
            .count()
        )
    assert empty <= 1  # at most Series B's, whose favorite was set and cleared
    # the first account stays an admin and can't be deleted
    assert client.patch(f"{A}/accounts/1", json={"admin": False}).status_code == 400
    assert client.delete(f"{A}/accounts/1").status_code == 400


def test_password_change_logs_out_elsewhere(client, accounts_on):
    other = accounts_on
    client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret1"})
    other.post(f"{A}/login", json={"name": "Ivo", "password": "secret1"})
    assert other.get("/api/series").status_code == 200
    assert client.put(f"{A}/me/password", json={"current": "wrong", "password": "newpass"}).status_code == 403
    assert client.put(f"{A}/me/password", json={"current": "secret1", "password": "newpass"}).status_code == 200
    assert client.get("/api/series").status_code == 200  # this browser stays in
    assert other.get("/api/series").status_code == 401  # the other one is out
    assert other.post(f"{A}/login", json={"name": "Ivo", "password": "newpass"}).status_code == 200
    client.post(f"{A}/logout")
    assert client.get("/api/series").status_code == 401


def test_admin_picks_the_libraries(client, accounts_on):
    other = accounts_on
    client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret1"})
    kid = client.post(f"{A}/accounts", json={"name": "Kid", "password": "kid1"}).json()["id"]
    kids = client.post(f"{L}/shelves", json={"name": "Kids"}).json()["id"]
    sid = series_ids(client)["Series B"]
    other_sid = series_ids(client)["Hana to Akuma"]
    client.put(f"{L}/series/{sid}", json={"shelf_id": kids})
    try:
        other.post(f"{A}/login", json={"name": "Kid", "password": "kid1"})
        assert len(other.get(f"{L}/shelves").json()) == 2  # no limit yet
        # nothing to guard so far (no passwords, no limits): the limit must still apply at once
        shelves.protected_hint = shelves.access_hint = False
        assert client.put(f"{L}/access/{kid}", json={"shelves": [kids]}).status_code == 200
        assert other.get(f"/api/series/{other_sid}").status_code == 403
        assert [s["name"] for s in other.get(f"{L}/shelves").json()] == ["Kids"]
        assert set(series_ids(other)) == {"Series B"}
        assert other.get(f"/api/series/{other_sid}").status_code == 403  # LockGuard too
        assert other.get(f"/api/series/{sid}").status_code == 200
        assert other.get(f"{L}/access").status_code == 403  # admins only
        # admins see everything; back to all
        assert "Hana to Akuma" in series_ids(client)
        client.put(f"{L}/access/{kid}", json={"shelves": None})
        assert "Hana to Akuma" in series_ids(other)
    finally:
        client.put(f"{L}/series/{sid}", json={"shelf_id": 0})
        client.delete(f"{L}/shelves/{kids}")


def test_switched_off_everyone_is_the_owner(client, accounts_on):
    client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret1"})
    sid = series_ids(client)["Series B"]
    client.patch(f"/api/series/{sid}", json={"favorite": True})
    assert client.put("/api/plugins/accounts", json={"enabled": False}).status_code == 200
    client.cookies.clear()
    try:
        # no login, and the first admin's reading is the owner's
        assert client.get("/api/settings").json()["me"] == {"id": 1, "name": "", "can_manage": True}
        assert "Series B" in series_ids(client, fav=1)
    finally:
        client.patch(f"/api/series/{sid}", json={"favorite": False})


def test_a_request_while_an_account_is_deleted_doesnt_bring_it_back(client, accounts_on, monkeypatch):
    """The cache is filled again by a request that comes after the change but before its commit, and one that read
    the accounts before the change fills it after: neither may keep the deleted account."""
    from app import users

    kid = accounts_on
    client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret1"})
    uid = client.post(f"{A}/accounts", json={"name": "Kid", "password": "secret2"}).json()["id"]
    assert kid.post(f"{A}/login", json={"name": "Kid", "password": "secret2"}).status_code == 200
    forget, during = users.forget, []

    def forget_with_a_visitor(db, user_id):  # delete_account calls it between the change and the commit
        accounts.invalidate()
        with SessionLocal() as other:
            during.append(sorted(a["name"] for a in accounts.load(other)["list"]))  # not committed: still there
        during.append(sorted(a["name"] for a in accounts.load(db)["list"]))  # the change itself sees it gone
        forget(db, user_id)

    monkeypatch.setattr(users, "forget", forget_with_a_visitor)
    assert client.delete(f"{A}/accounts/{uid}").status_code == 200
    assert during == [["Ivo", "Kid"], ["Ivo"]]
    assert kid.get("/api/series").status_code == 401  # logged out at once
    client.post(f"{A}/accounts", json={"name": "New", "password": "secret3"})
    assert [a["name"] for a in client.get(f"{A}/accounts").json()] == ["Ivo", "New"]

    # a request that read them before a change and is slow to say so
    read = accounts._read

    def slow_read(db):
        old = read(db)
        accounts.invalidate()  # the change was committed meanwhile
        return old

    accounts.invalidate()
    monkeypatch.setattr(accounts, "_read", slow_read)
    with SessionLocal() as db:
        accounts.load(db)
    assert accounts._cache["data"] is None


def test_changes_to_accounts_at_the_same_time_all_stay(client, accounts_on):
    from concurrent.futures import ThreadPoolExecutor

    client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret1"})
    names = [f"Person {i}" for i in range(6)]
    with ThreadPoolExecutor(6) as pool:
        added = list(pool.map(lambda n: client.post(f"{A}/accounts", json={"name": n, "password": "secret2"}), names))
    assert [r.status_code for r in added] == [200] * 6
    assert len({r.json()["id"] for r in added}) == 6
    assert sorted(a["name"] for a in client.get(f"{A}/accounts").json()) == ["Ivo", *names]
    # one that's refused changes nothing
    assert client.post(f"{A}/accounts", json={"name": "ivo", "password": "secret2"}).status_code == 400
    assert len(client.get(f"{A}/accounts").json()) == 7
