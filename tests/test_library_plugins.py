"""Plugins that are off for a library (#649, Plugin API 113): the Libraries plugin's plugins_off(), what the app
then keeps away from its series, and the SDK's plugin_series()."""

import pytest
from sqlalchemy import event

from app.db import SessionLocal, get_engine
from app.models import Book, PluginField, Series, Shelf
from app.plugins import (
    Action,
    Choice,
    Context,
    FieldDef,
    HomeSection,
    Overlay,
    Page,
    Plugin,
    manager,
    per_library_of,
    web,
)
from app.plugins.sdk import plugin_series, plugin_works_on
from tests.test_shelves import L, comics, move, names, shelf_named  # noqa: F401 - comics is a fixture


class Spy(Plugin):
    """Uses everything that's about a series, and notes what it's told."""

    id = "spy"
    name = "Spy"
    fields = [FieldDef("note", "Note")]
    extra_fields = [FieldDef("mood", "Mood")]
    actions = [Action("go", "Go")]
    book_actions = [Action("book-go", "Go")]
    choices = [Choice("state", "State", options=[("a", "A")])]
    overlay_label = "Spy"
    home_sections = [HomeSection("all", "All")]
    html = {"series-panels": "<b>spy</b>", "sheets": "<i>spy</i>"}

    def __init__(self):
        self.heard = []

    def series_info(self, ctx, series, /):
        return {"seen": True}

    def reading_mode(self, ctx, series, /):
        return ("vertical", "spy")

    def book_badges(self, ctx, books, /):
        return {b.id: "spied" for b in books}

    def page_overlay(self, ctx, book, page, /):
        return Overlay(message="spy")

    def run_action(self, ctx, action_key, series, /):
        return "went"

    def run_book_action(self, ctx, action_key, book, /):
        return "went"

    def set_choice(self, ctx, key, series, value, /):
        return "set"

    def home_section(self, ctx, request, key, limit, /):
        return ctx.db.query(Series).order_by(Series.id.desc()).limit(limit).all()

    def on_page_read(self, ctx, event, /):
        self.heard.append(("page", event["series_id"]))

    def on_book_completed(self, ctx, book, series, /):
        self.heard.append(("completed", series.id))

    def on_series_scanned(self, ctx, series, books, /):
        self.heard.append(("scanned", series.id))

    def on_series_deleted(self, ctx, series, /):
        self.heard.append(("deleted", series.id))

    def on_books_added(self, ctx, event, /):
        self.heard.append(("added", [b["series"] for b in event["books"]]))

    def on_scan_finished(self, ctx, summary, /):
        self.heard.append(("finished", summary["kind"]))


class Other(Spy):
    id = "other"
    name = "Other"


def off_for(client, library, *plugins):
    r = client.patch(f"{L}/shelves/{shelf_named(client, library)['id']}", json={"plugins_off": list(plugins)})
    assert r.status_code == 200, r.text


def book_of(sid):
    with SessionLocal() as db:
        return db.query(Book.id).filter(Book.series_id == sid).order_by(Book.sort_index).limit(1).scalar()


@pytest.fixture
def spies(client, comics):
    """(spy, other, a series in Comics, a series in Manga). Everything is on for both libraries at first."""
    spy, other = Spy(), Other()
    manager.plugins |= {"spy": spy, "other": other}
    ids = names(client)
    with SessionLocal() as db:
        for sid in (ids["Comic One"], ids["Series B"]):
            Context(spy, db).set_field(db.get_one(Series, sid), "note", "mine")
        db.commit()
    yield spy, other, ids["Comic One"], ids["Series B"]
    manager.wait_idle()
    del manager.plugins["spy"], manager.plugins["other"]
    with SessionLocal() as db:
        db.query(PluginField).filter_by(plugin="spy").delete()
        db.query(Shelf).update({Shelf.plugins_off: None})
        db.commit()


def shown(client, sid):
    """What a series page and its reader get from the Spy plugin."""
    s = client.get(f"/api/series/{sid}").json()
    bid = book_of(sid)
    book = client.get(f"/api/books/{bid}").json()
    mine = lambda found: any(x["plugin"] == "spy" for x in found)
    return {
        "info": "spy" in s["plugin_data"],
        "field": mine(s["plugin_fields"]),
        "action": mine(s["actions"]),
        "choice": mine(s["choices"]),
        "mode": s["direction"]["mode"] == "vertical",
        "badge": mine(client.get(f"/api/series/{sid}/books").json()[0]["badges"]),
        "live badge": mine(client.get(f"/api/series/{sid}/badges").json()["badges"].get(str(bid), [])),
        "overlay": mine(book["overlays"]),
        "layer": mine(client.get(f"/api/books/{bid}/overlays/0").json()["layers"]),
        "book action": mine(book["actions"]),
        "runs": client.post(f"/api/series/{sid}/actions/spy/go").status_code == 200,
        "book runs": client.post(f"/api/books/{bid}/actions/spy/book-go").status_code == 200,
        "sets": client.put(f"/api/series/{sid}/choices/spy/state", json={"value": "a"}).status_code == 200,
        "script": "spy" not in s["plugins_off"] and "spy" not in book["plugins_off"],
    }


def test_off_for_one_library_only(client, spies):
    spy, other, comic, manga = spies
    del manager.plugins["other"]  # its reading mode would stand in for the Spy's
    try:
        assert all(shown(client, comic).values()) and all(shown(client, manga).values())
        off_for(client, "comics", "spy")
        assert not any(shown(client, comic).values()), shown(client, comic)
        assert all(shown(client, manga).values())
        off_for(client, "comics")  # on again: what it saved is there
        assert all(shown(client, comic).values())
    finally:
        manager.plugins["other"] = other


def test_a_series_follows_its_library(client, spies):
    _, _, comic, manga = spies
    off_for(client, "comics", "spy")
    move(client, manga, shelf_named(client, "comics")["id"])
    assert "spy" in client.get(f"/api/series/{manga}").json()["plugins_off"]
    move(client, comic, shelf_named(client, "manga")["id"])
    assert "spy" not in client.get(f"/api/series/{comic}").json()["plugins_off"]


def test_home_row_and_cards(client, spies):
    _, _, comic, manga = spies

    def row(sid):
        r = client.get("/api/home").json()
        return {x["id"] for x in next(s for s in r["sections"] if s["id"] == sid)["items"]}

    assert {comic, manga} <= row("spy:all")
    off_for(client, "comics", "spy")
    assert comic not in row("spy:all") and manga in row("spy:all") and comic in row("other:all")
    cards = {s["id"]: s for s in client.get("/api/series", params={"limit": 200}).json()["items"]}
    assert cards[comic]["plugins_off"] == ["spy"] and cards[manga]["plugins_off"] == []


def test_home_row_is_filled_from_the_other_libraries(client, spies, monkeypatch):
    """The plugin's newest series are all of the library it's off for: it's asked for more."""
    from app.api import home

    spy, _, comic, manga = spies
    asked = []

    def home_section(ctx, request, key, limit):
        asked.append(limit)
        ids = [comic, names(client)["Comic Two"], manga][:limit]
        return [ctx.db.get_one(Series, i) for i in ids]

    monkeypatch.setattr(spy, "home_section", home_section)
    monkeypatch.setattr(home, "LIMIT", 2)

    def row():
        found = {s["id"]: s["items"] for s in client.get("/api/home").json()["sections"]}
        return [x["id"] for x in found.get("spy:all", [])]

    assert len(row()) == 2 and asked == [2]  # on everywhere: asked once
    off_for(client, "comics", "spy")
    asked.clear()
    assert row() == [manga] and asked == [2, 8]


def test_the_page_knows_it_before_the_plugin_is_on(client, spies):
    """Cards and pages loaded while it's switched off say it too: its markup may come later, without a reload."""
    _, _, comic, _ = spies
    off_for(client, "comics", "spy")
    manager.disabled.add("spy")
    try:
        cards = {s["id"]: s for s in client.get("/api/series", params={"limit": 200}).json()["items"]}
        assert cards[comic]["plugins_off"] == ["spy"]
        assert client.get(f"/api/series/{comic}").json()["plugins_off"] == ["spy"]
        assert client.get(f"/api/books/{book_of(comic)}").json()["plugins_off"] == ["spy"]
    finally:
        manager.disabled.discard("spy")


def test_events(client, spies):
    spy, other, comic, manga = spies
    off_for(client, "comics", "spy")
    manager.wait_idle()
    spy.heard.clear()
    other.heard.clear()
    for sid in (comic, manga):
        client.put(f"/api/books/{book_of(sid)}/progress", json={"page": 2, "completed": True, "reader": True})
    books = [{"book": 1, "series": sid, "new_series": False} for sid in (comic, manga)]
    manager.emit("on_books_added", {"at": "", "books": books})
    manager.emit("on_books_added", {"at": "", "books": books[:1]})  # nothing left for it: not called
    with SessionLocal() as db:
        folder = db.get_one(Series, comic).folder_path
    manager.emit("on_scan_finished", {"at": "", "kind": "series", "library_id": 1, "series_id": comic})
    manager.emit("on_scan_finished", {"at": "", "kind": "folder", "library_id": 1, "folder": folder})
    manager.emit("on_scan_finished", {"at": "", "kind": "full", "library_id": None})
    manager.wait_idle()
    with SessionLocal() as db:
        for sid in (comic, manga):
            manager.run_hook(db, "on_series_scanned", db.get_one(Series, sid), [])
        manager.run_hook(db, "on_series_deleted", db.get_one(Series, comic))  # always: it cleans up
    client.post(f"/api/series/{comic}/mark-unread")
    client.post(f"/api/series/{manga}/mark-unread")

    assert not [x for x in spy.heard if x[1] == comic and x[0] != "deleted"]
    assert {("page", manga), ("completed", manga), ("scanned", manga), ("deleted", comic)} <= {
        x for x in spy.heard if x[0] != "added"
    }
    assert [x[1] for x in spy.heard if x[0] == "added"] == [[manga]]
    assert [x[1] for x in spy.heard if x[0] == "finished"] == ["full"]
    # the one after it in the loop still gets everything
    assert [x[1] for x in other.heard if x[0] == "added"] == [[comic, manga], [comic]]
    assert {("page", comic), ("completed", comic), ("scanned", comic)} <= {x for x in other.heard if x[0] != "added"}
    assert [x[1] for x in other.heard if x[0] == "finished"] == ["series", "folder", "full"]


def test_sdk_conditions(client, spies):
    _, _, comic, manga = spies
    with SessionLocal() as db:
        assert plugin_series(db, "spy") == []
    off_for(client, "comics", "spy")
    with SessionLocal() as db:
        ids = {i for (i,) in db.query(Series.id).filter(*plugin_series(db, "spy"))}
        assert comic not in ids and manga in ids
        assert not plugin_works_on(db, "spy", comic) and plugin_works_on(db, "spy", manga)
        assert plugin_works_on(db, "other", comic)


def test_off_or_without_the_libraries_plugin(client, spies):
    """Off for the whole server is off everywhere; without Libraries there's nothing to be off for."""
    _, _, comic, manga = spies
    off_for(client, "comics", "spy")
    manager.disabled.add("spy")
    try:
        assert not any(shown(client, manga)[k] for k in ("info", "action", "runs", "badge"))
    finally:
        manager.disabled.discard("spy")
    client.put("/api/plugins/libraries", json={"enabled": False})
    assert client.get(f"/api/series/{comic}").json()["plugins_off"] == []


def test_new_libraries_and_plugins_have_everything_on(client, spies):
    off_for(client, "comics", "spy")
    client.post(f"{L}/shelves", json={"name": "Fresh"})
    assert shelf_named(client, "Fresh")["plugins_off"] == []
    assert shelf_named(client, "comics")["plugins_off"] == ["spy"]  # only that one: a new plugin isn't in it


def test_what_can_be_picked(client, spies):
    shelf = shelf_named(client, "comics")["id"]
    for pid in ("libraries", "anilist", "library-page", "accounts", "content-limits", "nobody"):
        r = client.patch(f"{L}/shelves/{shelf}", json={"plugins_off": [pid]})
        assert r.status_code == 400, pid
    said = {p["id"]: p["per_library"] for p in client.get("/api/plugins").json()["plugins"]}
    assert {pid for pid, v in said.items() if v} == {"optimize", "zip-folders", "offline-reading", "spy", "other"}
    assert said["optimize"] == said["offline-reading"] == "full" and said["spy"] == "partly"


def test_uninstalled_stays_off(client, spies):
    spy, *_ = spies
    off_for(client, "comics", "spy")
    del manager.plugins["spy"]
    try:
        off_for(client, "comics", "spy", "other")
    finally:
        manager.plugins["spy"] = spy
    assert shelf_named(client, "comics")["plugins_off"] == ["other", "spy"]


def test_per_library_is_worked_out():
    def of(**parts):
        return per_library_of(type("P", (Plugin,), {"id": "p", **parts})())

    assert of() == "" and of(css="a{}") == ""
    assert of(actions=[Action("a", "A")]) == "full"
    assert of(actions=[Action("a", "A")], js="1") == "partly"
    # hooks where its own code goes through every series
    for hook in ("on_start", "on_scan_finished", "on_activity", "series_filter", "handle_web"):
        assert of(actions=[Action("a", "A")], **{hook: lambda self, *args: None}) == "partly", hook
    assert of(actions=[Action("a", "A")], middleware=lambda app: app) == "partly"
    assert of(pages=[Page("a", "A")]) == ""  # only its own things: it has to say so
    assert of(pages=[Page("a", "A")], per_library=True) == "full"
    assert of(actions=[Action("a", "A")], per_library=False) == ""
    assert of(is_provider=True, per_library=True) == ""  # sources have their own list


def test_a_broken_answer_leaves_plugins_on(client, spies, monkeypatch, caplog):
    def broken(ctx):
        raise RuntimeError("no")

    libraries = manager.get("libraries")
    assert libraries is not None
    monkeypatch.setattr(libraries, "plugins_off", broken)
    assert client.get(f"/api/series/{spies[2]}").json()["plugins_off"] == []
    assert "failed in plugins_off" in caplog.text


def test_a_list_costs_one_query_more(client, spies):
    """Not one per series, however many there are."""
    _, _, comic, manga = spies
    off_for(client, "comics", "spy", "other")
    asked = []
    listen = lambda conn, cursor, statement, *_: asked.append(statement)
    with SessionLocal() as db:
        event.listen(get_engine(), "before_cursor_execute", listen)
        try:
            assert manager.off_for(db, [comic, manga, *range(10_000, 10_500)]) == {comic: {"spy", "other"}}
        finally:
            event.remove(get_engine(), "before_cursor_execute", listen)
    assert len(asked) == 2  # the libraries, then the series


def test_slot_markup_asks_about_the_series(spies):
    """Made only for the series it's on for, both in the page and when it's switched on later."""
    spy, *_ = spies
    want = '<template x-if="MangaVibe.worksOn(&quot;spy&quot;, s)">'
    assert want in web.slot_markup("series-panels", [spy]) and want in web.ui_of(spy)["html"]["series-panels"]
    assert "worksOn" not in web.slot_markup("sheets", [spy])


def test_optimize_leaves_the_library_out(client, comics):
    from app.plugins.builtin.optimize import core

    client.put("/api/plugins/optimize", json={"enabled": True})
    try:
        optimize = manager.get("optimize")
        assert optimize is not None
        ids, comic = names(client), names(client)["Comic One"]
        with SessionLocal() as db:
            assert {comic, ids["Series B"]} <= set(core.series_to_optimize(db))
        off_for(client, "comics", "optimize")
        with SessionLocal() as db:
            found = core.series_to_optimize(db)
            assert comic not in found and ids["Series B"] in found
            # only one library, while it's off for another
            manga, com = shelf_named(client, "manga")["id"], shelf_named(client, "comics")["id"]
            only = core.series_to_optimize(db, manga)
            assert ids["Series B"] in only and comic not in only
            assert core.series_to_optimize(db, com) == []
            labels = [o.label for o in optimize.action_options(Context(optimize, db), "all")]
            assert "comics" not in labels and "manga" in labels
            # queued before it was switched off: its files stay as they are
            before = db.query(Book.mtime).filter(Book.series_id == comic).all()
            assert core._optimize_series(Context(optimize, db), comic, lambda: False).blocked == core.OFF
            assert db.query(Book.mtime).filter(Book.series_id == comic).all() == before
    finally:
        with SessionLocal() as db:
            db.query(Shelf).update({Shelf.plugins_off: None})
            db.commit()
        client.put("/api/plugins/optimize", json={"enabled": False})
