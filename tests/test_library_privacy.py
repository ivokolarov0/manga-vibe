"""The options of a library with a password (#636, Plugin API 116): where its series stay out of while it's
unlocked, the plugins it's kept away from, and how long it stays unlocked."""

import time

import pytest

from app import users
from app.db import SessionLocal
from app.models import Series, Shelf
from app.plugins import PLACES, manager
from app.plugins.builtin.libraries import core as shelves
from app.plugins.sdk import plugin_series, visible_series_for
from tests.test_library_plugins import Spy, book_of
from tests.test_shelves import L, comics, names, shelf_named  # noqa: F401 - comics is a fixture

ALL = ["continue", "home", "stats", "plugins"]


class Stats(Spy):
    """A plugin that shows reading stats: a library has a switch of its own for those."""

    id = "stats-spy"
    name = "Stats spy"
    places = ["stats"]


@pytest.fixture
def private(client, comics):
    """(library id, a series in it): Comics with a password, unlocked here, and a book of it begun."""
    one = names(client)["Comic One"]
    cid = shelf_named(client, "comics")["id"]
    client.put(f"/api/books/{book_of(one)}/progress", json={"page": 1})
    assert client.put(f"{L}/shelves/{cid}/password", json={"password": "secret"}).status_code == 200
    return cid, one


@pytest.fixture
def plugins():
    spy, stats = Spy(), Stats()
    manager.plugins |= {"spy": spy, "stats-spy": stats}
    yield spy, stats
    manager.wait_idle()
    del manager.plugins["spy"], manager.plugins["stats-spy"]


def hide(client, cid, *what):
    r = client.patch(f"{L}/shelves/{cid}", json={"hidden_from": list(what)})
    assert r.status_code == 200, r.text


def unlock(client, cid):
    assert client.post(f"{L}/shelves/{cid}/unlock", json={"password": "secret"}).status_code == 200


def in_continue(client, **params):
    return [s["id"] for s in client.get("/api/continue-reading", params=params).json()]


def on_home(client):
    """{row: the ids of its series} of the app's own rows."""
    rows = client.get("/api/home").json()["sections"]
    return {r["id"]: [s["id"] for s in r["items"]] for r in rows if r["kind"] == "series"}


def seen_in(place, user=users.OWNER):
    with SessionLocal() as db:
        return {i for (i,) in db.query(Series.id).filter(*visible_series_for(db, user, place))}


def test_everything_is_hidden_once_a_password_is_set(client, private):
    cid, one = private
    assert shelf_named(client, "comics")["hidden_from"] == ALL
    assert not shelf_named(client, "comics")["locked"]
    assert one not in in_continue(client) and one not in in_continue(client, shelf=cid)
    assert all(one not in ids for ids in on_home(client).values())
    assert "Comic One" not in names(client) and not names(client, q="Comic One")
    # the library itself, and its series' pages, are open
    assert "Comic One" in names(client, shelf=cid) and names(client, shelf=cid, q="Comic One")
    assert client.get(f"/api/series/{one}").status_code == 200


def test_continue_and_home_have_a_switch_each(client, private):
    cid, one = private
    hide(client, cid, "home")
    assert one in in_continue(client) and one in on_home(client)["continue"]
    assert one not in on_home(client).get("added", []) and "Comic One" not in names(client)
    hide(client, cid, "continue")
    assert one not in in_continue(client) and one not in on_home(client).get("continue", [])
    assert one in on_home(client)["added"] and "Comic One" in names(client)
    hide(client, cid)
    assert one in in_continue(client) and one in on_home(client)["added"] and "Comic One" in names(client)
    # locked, it's hidden whatever the options say
    client.post(f"{L}/shelves/{cid}/lock")
    assert one not in in_continue(client) and "Comic One" not in names(client)
    assert all(one not in ids for ids in on_home(client).values())


def test_the_filters_and_bookmarks_dont_tell_of_it(client, private):
    cid, one = private
    book = book_of(one)
    with SessionLocal() as db:
        db.get_one(Series, one).authors = [{"name": "Secret Author", "role": "Story"}]
        db.commit()
    assert client.put(f"/api/books/{book}/bookmarks/0", json={}).status_code == 200

    def told(**params):
        authors = {a["name"] for a in client.get("/api/authors", params=params).json()}
        return "secret author" in authors, one in {
            b["series"] for b in client.get("/api/bookmarks", params=params).json()
        }

    assert told() == (False, False) and told(shelf=cid) == (True, True)
    hide(client, cid)
    assert told() == (True, True)


def test_an_own_row_on_home(client, private):
    cid, one = private
    # a row of only this library can't be on Home, and says why
    r = client.post("/api/home/rows", json={"name": "Mine", "query": f"shelf={cid}&sort=title"})
    assert r.status_code == 400 and "stays out of Home" in r.json()["detail"]
    hide(client, cid)
    row = client.post("/api/home/rows", json={"name": "Mine", "query": f"shelf={cid}&sort=title"}).json()["id"]
    try:
        assert one in on_home(client)[row]
        hide(client, cid, "home")
        assert row not in on_home(client)
        info = next(s for s in client.get("/api/home/sections").json() if s["id"] == row)
        assert "stays out of Home" in info["own"]["problem"]
    finally:
        client.delete(f"/api/home/rows/{row}")


def test_reading_stats_ask_for_their_place(client, private):
    cid, one = private
    # outside a request nothing is unlocked, so a library with a password is out of it whatever the options say
    assert one not in seen_in("stats") and one not in seen_in(None)
    with SessionLocal() as db:
        assert shelves.kept_out(db, "stats") == {cid}
    hide(client, cid, "home")
    with SessionLocal() as db:
        assert shelves.kept_out(db, "stats") == set()
        with pytest.raises(ValueError, match="isn't a place"):
            visible_series_for(db, users.OWNER, "stat")
    assert set(PLACES) == {"continue", "home", "library", "stats"}


def test_keep_away_from_plugins(client, private, plugins):
    cid, one = private
    spy, stats = plugins

    def on(pid):
        with SessionLocal() as db:
            assert client.get(f"/api/series/{one}").json()["plugins_off"].count(pid) in (0, 1)
            return bool(db.query(Series).filter(Series.id == one, *plugin_series(db, pid)).count())

    def read(page):
        spy.heard.clear()
        stats.heard.clear()
        client.put(f"/api/books/{book_of(one)}/progress", json={"page": page, "reader": True})
        manager.wait_idle()
        return ("page", one) in spy.heard, ("page", one) in stats.heard

    # the installed ones, but for reading stats: what's read is still saved there
    assert not on("spy") and on("stats-spy") and read(0) == (False, True)
    # the built-in ones work as before
    assert on("optimize") and on("offline-reading")
    # the options count, not whether it's unlocked
    client.post(f"{L}/shelves/{cid}/lock")
    with SessionLocal() as db:
        assert not db.query(Series).filter(Series.id == one, *plugin_series(db, "spy")).count()
    unlock(client, cid)
    # off again: only the ones picked under Plugins
    hide(client, cid, "continue")
    assert on("spy") and read(1) == (True, True)
    client.patch(f"{L}/shelves/{cid}", json={"plugins_off": ["stats-spy"]})
    try:
        assert on("spy") and not on("stats-spy")
    finally:
        client.patch(f"{L}/shelves/{cid}", json={"plugins_off": []})


@pytest.mark.parametrize("places", [None, "stats", lambda self: ["stats"]])
def test_a_plugin_that_uses_the_name_places_stops_nothing(client, private, plugins, monkeypatch, places):
    """From before Plugin API 116: it's kept away like any other, and the others too."""
    _, one = private
    monkeypatch.setattr(Stats, "places", places)
    assert {"spy", "stats-spy"} <= set(client.get(f"/api/series/{one}").json()["plugins_off"])
    assert client.get("/api/plugins").status_code == 200


def test_a_plugins_row_on_home_is_filled_from_other_libraries(client, private, plugins, monkeypatch):
    """The first series it gives are all of a library that stays out of Home: it's asked for more."""
    cid, one = private
    hide(client, cid, "home")
    others = [i for i in names(client).values() if i != one]

    def newest(self, ctx, request, key, limit, /):
        first = ctx.db.query(Series).filter(Series.id == one).all()
        return [*first * 10, *ctx.db.query(Series).filter(Series.id.in_(others))][:limit]

    monkeypatch.setattr(Spy, "home_section", newest)
    assert sorted(on_home(client)["spy:all"]) == sorted(others)


def test_removing_the_password_removes_their_effect(client, private, plugins):
    cid, one = private
    hide(client, cid, "home", "plugins")
    r = client.put(f"{L}/shelves/{cid}/password", json={"current": "secret", "password": ""})
    assert r.status_code == 200 and shelf_named(client, "comics")["hidden_from"] == []
    assert "Comic One" in names(client) and one in on_home(client)["added"] and one in in_continue(client)
    assert "spy" not in client.get(f"/api/series/{one}").json()["plugins_off"]
    # they're only for a library with a password, and what was picked is kept for the next one
    assert client.patch(f"{L}/shelves/{cid}", json={"hidden_from": []}).status_code == 400
    assert client.patch(f"{L}/shelves/{cid}", json={"unlock_minutes": 15}).status_code == 400
    client.put(f"{L}/shelves/{cid}/password", json={"password": "secret"})
    assert shelf_named(client, "comics")["hidden_from"] == ["home", "plugins"]


def test_a_password_from_before_hides_nothing_more(client, private):
    cid, one = private
    with SessionLocal() as db:
        db.get_one(Shelf, cid).hidden_from = None  # as after the update
        db.commit()
    shelf = shelf_named(client, "comics")
    assert shelf["hidden_from"] == [] and shelf["unlock_minutes"] == 720
    assert "Comic One" in names(client) and one in in_continue(client)
    client.put(f"{L}/shelves/{cid}/password", json={"current": "secret", "password": "other"})  # nor another one
    assert shelf_named(client, "comics")["hidden_from"] == []


def test_the_options_need_it_unlocked(client, private):
    cid, _ = private
    client.post(f"{L}/shelves/{cid}/lock")
    for body in ({"hidden_from": []}, {"unlock_minutes": 0}):
        assert client.patch(f"{L}/shelves/{cid}", json=body).status_code == 403
    # an admin is told while it's locked too: Settings says which plugins it's kept away from
    assert shelf_named(client, "comics")["locked"] and shelf_named(client, "comics")["hidden_from"] == ALL
    unlock(client, cid)
    assert shelf_named(client, "comics")["hidden_from"] == ALL
    for body in ({"hidden_from": ["nowhere"]}, {"unlock_minutes": 7}):
        assert client.patch(f"{L}/shelves/{cid}", json=body).status_code in (400, 422)


def test_how_long_it_stays_unlocked(client, private, monkeypatch):
    cid, one = private
    left = shelf_named(client, "comics")["open_for"]
    assert 12 * 3600 - 60 < left <= 12 * 3600
    old = client.cookies.get(shelves.COOKIE)
    assert client.patch(f"{L}/shelves/{cid}", json={"unlock_minutes": 15}).status_code == 200
    # from now in this browser; the ones unlocked for longer are locked
    assert 14 * 60 < shelf_named(client, "comics")["open_for"] <= 15 * 60
    with SessionLocal() as db:
        assert shelves.locked_ids(db, old) == {cid}
    # the time runs out: the lists and pages say which library, so the page asks for its password
    now = time.time()
    monkeypatch.setattr(shelves.time, "time", lambda: now + 15 * 60 + 1)
    shelf = shelf_named(client, "comics")
    assert shelf["locked"] and shelf["open_for"] is None
    for url in (f"/api/series?shelf={cid}", f"/api/continue-reading?shelf={cid}", f"/api/series/{one}"):
        r = client.get(url)
        assert r.status_code == 403 and r.json()["detail"]["shelf"] == cid, url


def test_until_lock_now(client, private, monkeypatch):
    cid, one = private

    def kept():
        """{cookie: whether the browser keeps it when it closes} of the unlock cookies there are."""
        return {c.name: not c.discard for c in client.cookies.jar if c.name.startswith(shelves.COOKIE)}

    client.patch(f"{L}/shelves/{cid}", json={"unlock_minutes": 0})
    assert kept() == {shelves.COOKIE_KEPT: True}
    assert shelf_named(client, "comics")["open_for"] is None and not shelf_named(client, "comics")["locked"]
    manga = shelf_named(client, "manga")["id"]
    client.put(f"{L}/shelves/{manga}/password", json={"password": "pw"})
    try:
        # the one with a time limit still goes when the browser closes
        assert kept() == {shelves.COOKIE_KEPT: True, shelves.COOKIE: False}
        client.cookies.delete(shelves.COOKIE)
        assert shelf_named(client, "manga")["locked"] and not shelf_named(client, "comics")["locked"]
        client.post(f"{L}/shelves/{manga}/unlock", json={"password": "pw"})
        assert not shelf_named(client, "manga")["locked"] and not shelf_named(client, "comics")["locked"]
        client.post(f"{L}/shelves/lock?new_tab=true")  # a new tab locks the others
        assert shelf_named(client, "manga")["locked"] and not shelf_named(client, "comics")["locked"]
        now = time.time()
        with monkeypatch.context() as m:
            m.setattr(shelves.time, "time", lambda: now + 90 * 24 * 3600)
            assert client.get(f"/api/series/{one}").status_code == 200
        client.post(f"{L}/shelves/lock")  # Lock now
        assert shelf_named(client, "comics")["locked"] and kept() == {}
    finally:
        client.put(f"{L}/shelves/{manga}/password", json={"current": "pw", "password": ""})
        with SessionLocal() as db:
            db.get_one(Shelf, manga).hidden_from = None
            db.commit()


def test_an_account_that_may_not_see_the_library(client, private, monkeypatch):
    """Its password isn't asked for: it wouldn't help. Nor do the options show it anything."""
    cid, one = private
    hide(client, cid)
    kid = users.User(77, "Kid", can_manage=False)
    with SessionLocal() as db:
        shelves.set_access(db, kid.id, [shelf_named(client, "manga")["id"]])
        db.commit()
    shelves.invalidate()
    monkeypatch.setattr(users, "current", lambda: kid)
    try:
        assert "comics" not in {s["name"] for s in client.get(f"{L}/shelves").json()}
        r = client.get("/api/series", params={"shelf": cid})
        assert r.status_code == 403 and isinstance(r.json()["detail"], str)
        assert "Comic One" not in names(client) and one not in in_continue(client)
    finally:
        monkeypatch.undo()
        with SessionLocal() as db:
            shelves.set_access(db, kid.id, None)
            db.commit()
        shelves.invalidate()
