"""Needs attention has a tab for each library (#634, Plugin API 114): GET /api/attention's `parts` and part=, split by
the Libraries plugin's attention_part(), and the page's own part in attentionView (attention.js)."""

import shutil
import subprocess
from pathlib import Path

import pytest

from app.db import SessionLocal, get_setting, set_setting
from app.models import Book, Library, Series, SeriesExternalId, Shelf
from app.plugins.builtin.libraries import core as shelves

ROOT = Path(__file__).parent.parent
L = "/api/plugins/libraries/api"
ALERTS = ("unreadable", "matches", "same", "duplicates")


@pytest.fixture
def two(client):
    """Libraries One and Two, only in the database. One: 3 series without a match, the first with 2 broken files.
    Two: 1 without a match. And a series of each matched to the same entry. Gives {name: library id}."""
    made: dict[str, int] = {}
    with SessionLocal() as db:
        ignored = get_setting(db, "attention_ignored", [])
        for name, failed in (("One", 3), ("Two", 1)):
            shelf = Shelf(name=f"Tab {name}")
            db.add(shelf)
            db.flush()
            folder = Library(root_path=f"/tabs/{name}", name=name, shelf_id=shelf.id)
            db.add(folder)
            db.flush()
            made[name] = shelf.id
            for i in range(failed + 1):
                s = Series(
                    library_id=folder.id,
                    folder_path=f"/tabs/{name}/{i}",
                    folder_name=f"{name} {i}",
                    sort_title=f"{name} {i}",
                    match_status="failed" if i < failed else "matched",
                )
                db.add(s)
                db.flush()
                if i == failed:
                    db.add(SeriesExternalId(series_id=s.id, site="anilist", value="987654"))
                if name == "One" and i == 0:
                    for n in range(2):
                        path = f"/tabs/{name}/{i}/{n}.cbz"
                        db.add(Book(series_id=s.id, path=path, file_name=f"{n}.cbz", format="zip", error="Broken"))
        db.commit()
    shelves.invalidate()
    yield made
    client.cookies.clear()
    with SessionLocal() as db:
        ids = [sid for (sid,) in db.query(Series.id).filter(Series.folder_path.like("/tabs/%"))]
        db.query(SeriesExternalId).filter(SeriesExternalId.series_id.in_(ids)).delete()
        db.query(Book).filter(Book.series_id.in_(ids)).delete()
        db.query(Series).filter(Series.id.in_(ids)).delete()
        db.query(Library).filter(Library.root_path.like("/tabs/%")).delete()
        db.query(Shelf).filter(Shelf.id.in_(made.values())).delete()
        set_setting(db, "attention_ignored", ignored)
        db.commit()
    shelves.invalidate()


def ask(client, **params):
    r = client.get("/api/attention", params={"counts": "true", **params})
    assert r.status_code == 200, r.text
    return r.json()


def test_the_counts_of_each_library(client, two):
    a = ask(client)
    one, other = a["parts"][str(two["One"])], a["parts"][str(two["Two"])]
    assert one == {"count": 6, "counts": {"unreadable": 2, "matches": 3, "same": 1}, "ignored_counts": {}}
    assert other == {"count": 2, "counts": {"matches": 1, "same": 1}, "ignored_counts": {}}
    # the red number on Settings is All's; the group of both libraries is there once
    assert a["count"] == client.get("/api/attention/count").json()["count"] == sum(a["counts"][k] for k in ALERTS)
    assert a["count"] == sum(p["count"] for p in a["parts"].values()) - 1


def test_a_librarys_rows(client, two):
    everything = ask(client, list="matches")
    for name, n in (("One", 3), ("Two", 1)):
        a = ask(client, list="matches", part=two[name])
        assert [r["series"] for r in a["rows"]] == [f"{name} {i}" for i in range(n)]
        assert (a["total"], a["pages"]) == (n, 1)
        # the numbers stay everything's: a tab counts too while another one is open
        assert (a["counts"], a["parts"], a["count"]) == tuple(everything[k] for k in ("counts", "parts", "count"))
        # a group with a series in each is under both, whole
        rows = ask(client, list="same", part=two[name])["rows"]
        assert [{m["series"] for m in r["members"]} for r in rows] == [{"One 3", "Two 1"}]
    assert ask(client, list="matches", part=two["One"], size=2, page=9)["page"] == 2
    gone = ask(client, list="matches", part="999999")
    assert (gone["rows"], gone["total"]) == ([], 0)


def test_ignoring_a_row_changes_both(client, two):
    part, before = str(two["One"]), ask(client)
    key = ask(client, list="unreadable", part=part)["rows"][0]["key"]
    assert client.post("/api/attention/ignore", json={"key": key, "list": "unreadable"}).status_code == 200
    a = ask(client, list="unreadable", part=part)
    assert (a["count"], a["parts"][part]["count"], a["total"]) == (before["count"] - 1, 5, 1)
    assert a["parts"][part]["ignored_counts"] == {"unreadable": 1}
    assert ask(client, list="unreadable", part=part, ignored=True)["total"] == 2


def test_a_moved_series_counts_where_it_shows(client, two):
    with SessionLocal() as db:
        sid = db.query(Series.id).filter(Series.folder_path == "/tabs/One/1").scalar()
    assert client.put(f"{L}/series/{sid}", json={"shelf_id": two["Two"]}).status_code == 200
    parts = ask(client)["parts"]
    assert [parts[str(two[n])]["counts"]["matches"] for n in ("One", "Two")] == [2, 2]


def test_a_locked_library_says_nothing(client, two):
    part, before = str(two["One"]), ask(client)
    assert client.put(f"{L}/shelves/{part}/password", json={"password": "secret"}).status_code == 200
    client.post(f"{L}/shelves/{part}/lock")
    a = ask(client)
    assert part not in a["parts"]
    # its own 6; the group too, as only one of its series can be seen
    assert a["count"] == before["count"] - 6 and a["parts"][str(two["Two"])]["count"] == 1
    for key in ("matches", "unreadable", "same"):
        for ignored in (True, False):
            b = ask(client, list=key, part=part, ignored=ignored)
            assert (b["rows"], b["total"]) == ([], 0)
        assert "One" not in str(ask(client, list=key)["rows"])
    assert client.post(f"{L}/shelves/{part}/unlock", json={"password": "secret"}).status_code == 200
    assert ask(client)["parts"] == before["parts"]


def test_one_library_has_no_parts(client):
    with SessionLocal() as db:
        assert db.query(Shelf).count() == 1
        shelf = db.query(Shelf.id).scalar()
    a = ask(client, list="matches")
    assert "parts" not in a and "parts_by" not in a
    # nor with the plugin off: an old address with a library shows everything
    assert ask(client, list="matches", part=shelf + 1) == a


def test_part_needs_a_list_or_counts(client, two):
    """The answer with everything would leave it out without saying so."""
    assert client.get("/api/attention", params={"part": two["One"]}).status_code == 400
    assert client.get("/api/attention", params={"part": two["One"], "list": "matches"}).json()["total"] == 3


def test_a_list_with_alert_none(client, two, monkeypatch):
    from app.api import attention
    from app.plugins import Plugin

    with SessionLocal() as db:
        sid = db.query(Series.id).filter(Series.folder_path == "/tabs/One/0").scalar()

    class Quiet(Plugin):
        id = "quiet"
        attention_lists = [{"key": "quiet", "alert": None}]

        def attention_rows(self, ctx, key, request):
            return [{"key": "quiet:1", "series_id": sid, "series": "One 0"}]

    lists = attention.attention_lists([Quiet()])
    monkeypatch.setattr(attention, "attention_lists", lambda running=None: lists)
    assert ask(client)["parts"] == {str(two["One"]): {"count": 0, "counts": {"quiet": 1}, "ignored_counts": {}}}


def test_another_plugin_splits_the_page(client, monkeypatch):
    """With one library Libraries doesn't: the page is told whose parts they are, so its row stays out of the way."""
    from app.plugins import Plugin, manager

    class ByFolder(Plugin):
        id = "by-folder"

        def attention_part(self, ctx, /):
            return Series.folder_name

    enabled = [*manager.enabled(), ByFolder()]
    monkeypatch.setattr(manager, "enabled", lambda: enabled)
    a = ask(client)
    assert a["parts_by"] == "by-folder" and a["parts"]
    name = next(iter(a["parts"]))
    key = next(iter(a["parts"][name]["counts"]))
    assert ask(client, list=key, part=name)["total"] == a["parts"][name]["counts"][key]


def test_the_tabs_are_the_plugins(client):
    tabs = 'class="segmented scroll att-libraries"'
    assert client.get("/").text.count(tabs) == 1
    assert client.put("/api/plugins/libraries", json={"enabled": False}).status_code == 200
    try:
        assert tabs not in client.get("/").text
    finally:
        client.put("/api/plugins/libraries", json={"enabled": True})


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_page():
    script = Path(__file__).with_name("attention_libraries.js")
    js = ROOT / "app" / "web" / "static" / "js" / "attention.js"
    r = subprocess.run(["node", str(script), str(js)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
