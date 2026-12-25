"""People's own rows on Home from a library filter (issue #605, app/api/home_rows.py), and the Random sort."""

import json
import sqlite3
from urllib.parse import parse_qsl

import pytest

from app import users
from app.api import home_rows
from app.db import SessionLocal, set_setting
from app.plugins import manager
from tests.test_backup import _db_of, export
from tests.test_shelves import L, comics, shelf_named  # noqa: F401 - comics is a fixture

ROWS = "/api/home/rows"


@pytest.fixture(autouse=True)
def no_rows(client):
    yield
    with SessionLocal() as db:
        home_rows.save(db, [])
    client.put("/api/settings", json={"home_layout": {}})


def add(client, query, name="Mine"):
    r = client.post(ROWS, json={"name": name, "query": query})
    assert r.status_code == 200, r.text
    return r.json()


def on_home(client, row_id):
    """The row as Home gets it, {} when it's left out."""
    r = client.get("/api/home")
    assert r.status_code == 200, r.text
    return next((s for s in r.json()["sections"] if s["id"] == row_id), {})


def in_settings(client, row_id):
    return next(s for s in client.get("/api/home/sections").json() if s["id"] == row_id)


def library(client, see_all, **more):
    """What the library page lists at a row's "See all" address."""
    path, query = see_all.split("?")
    assert path == "#/library"
    params = [(k, v) for k, v in parse_qsl(query) if v]
    return [s["id"] for s in client.get("/api/series", params=[*params, *more.items()]).json()["items"]]


@pytest.mark.parametrize("query", ["letter=s", "sort=title&order=desc", "read=unread&sort=added", "sort=random"])
def test_a_row_shows_what_its_see_all_opens(client, query):
    row = add(client, query)
    found = on_home(client, row["id"])
    assert found["title"] == "Mine" and found["kind"] == "series" and found["layout"] == "library"
    ids = [s["id"] for s in found["items"]]
    assert ids and ids == library(client, found["see_all"], limit=10)


def test_random_is_another_order_each_time_and_pages_fit_together(client):
    row = add(client, "sort=random")
    assert len({on_home(client, row["id"])["see_all"] for _ in range(4)}) == 4  # a new seed each time
    everything = client.get("/api/series", params={"ids_only": "true"}).json()["ids"]
    orders = set()
    for seed in range(8):
        params = {"sort": "random", "seed": seed}
        ids = client.get("/api/series", params={**params, "ids_only": "true"}).json()["ids"]
        paged = [
            s["id"]
            for cursor in range(0, len(ids), 2)
            for s in client.get("/api/series", params={**params, "cursor": cursor, "limit": 2}).json()["items"]
        ]
        assert paged == ids and sorted(ids) == sorted(everything)
        orders.add(tuple(ids))
    assert len(orders) >= 3  # the test library has three series: six orders at most
    assert client.get("/api/series", params={"sort": "random", "seed": "x"}).status_code == 422


def test_what_is_kept_of_the_address(client):
    row = add(client, "?page=3&genre=A%26B&genre=C&seed=5&tz=UTC&nonsense=1&sort=score", "  My   row ")
    assert row["title"] == "My row"
    assert parse_qsl(row["own"]["query"]) == [("genre", "A&B"), ("genre", "C"), ("sort", "score")]


@pytest.mark.parametrize(
    "body",
    [
        {"name": " ", "query": "letter=s"},
        {"name": "x" * 61, "query": "letter=s"},
        {"name": "Nothing", "query": "page=2&nonsense=1"},
        {"name": "Bad number", "query": "year_min=soon"},
        {"name": "No such library", "query": "shelf=99999"},
        {"name": "Long", "query": "q=" + "x" * 5000},
    ],
)
def test_what_cant_be_a_row_is_refused(client, body):
    r = client.post(ROWS, json=body)
    assert r.status_code == 400 and r.json()["detail"]
    assert not any("own" in s for s in client.get("/api/home/sections").json())


def test_it_is_moved_hidden_renamed_changed_and_removed(client):
    row = add(client, "letter=s")
    rid = row["id"]
    assert client.get("/api/home/sections").json()[-1]["id"] == rid  # a new one is last
    client.put("/api/settings", json={"home_layout": {"order": [rid], "hidden": []}})
    assert client.get("/api/home/sections").json()[0]["id"] == rid
    client.put("/api/settings", json={"home_layout": {"order": [rid], "hidden": [rid]}})
    assert not on_home(client, rid) and in_settings(client, rid)["hidden"]
    client.put("/api/settings", json={"home_layout": {"order": [rid]}})

    # Libraries is a text of the app's: a person's own is never translated, nor changed in any other way
    name = "<img src=x onerror=alert(1)> Libraries"
    assert client.patch(f"{ROWS}/{rid}", json={"name": name}).json()["title"] == name
    assert client.patch(f"{ROWS}/{rid}", json={"query": "sort=year"}).json()["own"]["query"] == "sort=year"
    found = on_home(client, rid)
    assert found["title"] == name and "sort=year" in found["see_all"]
    assert client.patch(f"{ROWS}/{rid}", json={"query": "nonsense=1"}).status_code == 400

    assert client.delete(f"{ROWS}/{rid}").status_code == 200
    assert not on_home(client, rid)
    assert client.delete(f"{ROWS}/{rid}").status_code == client.patch(f"{ROWS}/{rid}", json={}).status_code == 404


def test_a_row_with_nothing_in_it_is_left_out(client):
    row = add(client, "q=nothing+is+called+this")
    assert not on_home(client, row["id"])
    assert in_settings(client, row["id"])["own"]["problem"] == ""


def test_a_limit_and_few_queries_for_many_rows(client):
    from sqlalchemy import event

    from app.db import get_engine

    def queries():
        seen = []
        count = lambda *args: seen.append(args[2])
        event.listen(get_engine(), "before_cursor_execute", count)
        try:
            client.get("/api/home")
        finally:
            event.remove(get_engine(), "before_cursor_execute", count)
        return len(seen)

    client.get("/api/home")  # what's only looked up the first time
    add(client, "sort=title", "Row 0")
    one = queries()
    for n in range(1, home_rows.MAX_ROWS):
        add(client, "sort=title", f"Row {n}")
    many = queries()
    # the cards of all the rows are made together: each further row is its own lookup and little else
    assert many - one <= 3 * (home_rows.MAX_ROWS - 1), (one, many)
    assert client.post(ROWS, json={"name": "One more", "query": "sort=title"}).status_code == 400


def test_a_library_locked_gone_or_with_its_plugin_off(client, comics):
    shelf = shelf_named(client, "comics")["id"]
    row = add(client, f"sort=title&shelf={shelf}")
    everywhere = add(client, "sort=title", "All of them")
    assert row["own"]["labels"] == ["comics"]
    found = on_home(client, row["id"])
    assert [s["title"] for s in found["items"]] == ["Comic One", "Comic Two"]
    assert found["see_all"].endswith(f"&shelf={shelf}")
    # it says that it's for every library, or the one picked in the library would stay
    assert on_home(client, everywhere["id"])["see_all"].endswith("&shelf=")
    assert len(on_home(client, everywhere["id"])["items"]) > 2

    client.put(f"{L}/shelves/{shelf}/password", json={"password": "secret"})
    client.post(f"{L}/shelves/{shelf}/lock")
    assert not on_home(client, row["id"])
    assert "locked" in in_settings(client, row["id"])["own"]["problem"]
    assert "Comic One" not in [s["title"] for s in on_home(client, everywhere["id"])["items"]]
    assert client.post(ROWS, json={"name": "Locked", "query": f"shelf={shelf}"}).status_code == 400
    with SessionLocal() as db:
        from app.plugins.builtin.libraries import core

        core.clear_passwords(db, "all")
    assert on_home(client, row["id"])

    client.put("/api/plugins/libraries", json={"enabled": False})
    assert not on_home(client, row["id"]) and on_home(client, everywhere["id"])  # not every library instead
    assert "shelf" in in_settings(client, row["id"])["own"]["problem"]
    client.put("/api/plugins/libraries", json={"enabled": True})
    assert on_home(client, row["id"])

    with SessionLocal() as db:  # its library is gone
        rows = home_rows.saved(db)
        rows[0]["query"] = "sort=title&shelf=99999"
        home_rows.save(db, rows)
    assert not on_home(client, row["id"])
    assert "gone" in in_settings(client, row["id"])["own"]["problem"]


def test_with_one_library_a_row_is_for_all_of_them(client):
    """The page always has it picked then; a library added later belongs in the row too."""
    shelf = shelf_named(client, "manga")["id"]
    assert add(client, f"sort=title&shelf={shelf}")["own"]["query"] == "sort=title"


def test_a_filter_that_is_gone_or_fails_doesnt_break_home(client, monkeypatch):
    row = add(client, "letter=s")
    with SessionLocal() as db:
        home_rows.save(db, [*home_rows.saved(db), {"id": "own-old", "name": "Old", "query": "mood=dark"}])
    assert not on_home(client, "own-old") and on_home(client, row["id"])
    assert "mood" in in_settings(client, "own-old")["own"]["problem"]

    def fails(*args):
        raise RuntimeError("a plugin's filter")

    monkeypatch.setattr(manager.plugins["library-query"], "filter_query", fails)
    assert not on_home(client, row["id"]) and on_home(client, "added")
    assert in_settings(client, row["id"])["own"]["problem"]


def test_odd_things_in_the_setting_are_passed_over(client):
    with SessionLocal() as db:
        for odd in ("x", [1, {"id": "own-1"}, {"id": 2, "name": "a", "query": "b"}], {"a": 1}):
            set_setting(db, home_rows.KEY, odd)
            db.commit()
            assert home_rows.saved(db) == []
    assert client.get("/api/home").status_code == 200


def test_each_person_has_their_own(client):
    add(client, "letter=s", "The owner's")
    with SessionLocal() as db, users.acting_as(users.User(7, "kid", False)):
        assert home_rows.saved(db) == []  # not even the owner's to start with
        home_rows.save(db, [home_rows.Row(id="own-kid", name="Kid's", query="sort=title")])
    try:
        assert "own-kid" not in [s["id"] for s in client.get("/api/home/sections").json()]
    finally:
        with SessionLocal() as db:
            users.forget(db, 7)  # the account is removed: its rows go with it
            db.commit()
            with users.acting_as(users.User(7, "kid", False)):
                assert home_rows.saved(db) == []


def test_rows_are_in_backups(client, tmp_path):
    row = add(client, "letter=s", "Kept")
    conn = sqlite3.connect(_db_of(export(client), tmp_path))
    value = conn.execute("SELECT value FROM setting WHERE key = 'home_rows'").fetchone()[0]
    conn.close()
    assert json.loads(value) == [{"id": row["id"], "name": "Kept", "query": "letter=s"}]


def test_a_slow_filter_is_worked_out_once_for_all_rows(client, monkeypatch):
    from app.plugins.builtin import library_query

    for n in range(3):
        add(client, "have=unknown", f"Row {n}")
    plugin = manager.plugins["library-query"]
    module = vars(type(plugin))["filter_query"].__globals__  # as the plugin manager loaded it
    times, real = [], library_query.collection_states
    monkeypatch.setitem(module, "collection_states", lambda lq: times.append(1) or real(lq))
    client.get("/api/home")
    assert len(times) == 1
