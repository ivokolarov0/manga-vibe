"""The series page's books view (grid, list, shelf or all pages), kept per series for each person, with a default
for a library (Plugin API 124) and in Settings → Display (Plugin API 45)."""

from pathlib import Path

from tests.test_shelves import L, comics, move, names, shelf_named  # noqa: F401 - comics is a fixture


def _series_ids(client, n):
    items = client.get("/api/series", params={"limit": 200}).json()["items"]
    assert len(items) >= n
    return [s["id"] for s in items[:n]]


def test_each_series_keeps_its_own_view(client):
    a, b = _series_ids(client, 2)
    try:
        assert client.get(f"/api/series/{a}").json()["book_view"] is None
        assert client.get(f"/api/series/{a}").json()["book_view_default"] == "grid"
        assert client.patch(f"/api/series/{a}", json={"book_view": "shelf"}).status_code == 200
        assert client.patch(f"/api/series/{b}", json={"book_view": "list"}).status_code == 200
        assert client.get(f"/api/series/{a}").json()["book_view"] == "shelf"
        assert client.get(f"/api/series/{b}").json()["book_view"] == "list"
        # a favorite or a status left as it was
        assert client.patch(f"/api/series/{a}", json={"favorite": False}).status_code == 200
        assert client.get(f"/api/series/{a}").json()["book_view"] == "shelf"
        # "default": back to the setting
        assert client.patch(f"/api/series/{a}", json={"book_view": "default"}).status_code == 200
        assert client.get(f"/api/series/{a}").json()["book_view"] is None
        assert client.patch(f"/api/series/{a}", json={"book_view": "table"}).status_code == 400
    finally:
        for sid in (a, b):
            client.patch(f"/api/series/{sid}", json={"book_view": "default"})


def test_the_default_comes_from_settings(client):
    (sid,) = _series_ids(client, 1)
    assert client.get("/api/settings").json()["series_book_view"] == "grid"
    try:
        assert client.put("/api/settings", json={"series_book_view": "shelf"}).status_code == 200
        assert client.get(f"/api/series/{sid}").json()["book_view_default"] == "shelf"
        assert client.put("/api/settings", json={"series_book_view": "cards"}).status_code == 400
    finally:
        client.put("/api/settings", json={"series_book_view": "grid"})


def test_a_librarys_view(client, comics):
    """Settings → Libraries → Show books as: before the person's setting, after what's picked for the series."""
    manga, other = shelf_named(client, "manga"), shelf_named(client, "comics")
    sid = names(client)["Series B"]

    def view():
        s = client.get(f"/api/series/{sid}").json()
        return s["book_view"], s["book_view_default"], s["book_view_from"]

    def pick(shelf, v):
        return client.patch(f"{L}/shelves/{shelf['id']}", json={"book_view": v}).status_code

    try:
        assert manga["book_view"] is None and view() == (None, "grid", "setting")
        assert pick(manga, "pages") == 200 and shelf_named(client, "manga")["book_view"] == "pages"
        assert view() == (None, "pages", "plugin")
        entries = client.get("/api/plugins/activity-log/api/entries").json()["entries"]
        changed = next(e["details"] for e in entries if e["kind"] == "library.changed")
        assert changed == {"book_view": {"old": "view_default", "new": "view_pages"}}
        client.put("/api/settings", json={"series_book_view": "list"})
        assert view() == (None, "pages", "plugin")
        client.patch(f"/api/series/{sid}", json={"book_view": "grid"})
        assert view() == ("grid", "pages", "plugin")
        client.patch(f"/api/series/{sid}", json={"book_view": "default"})
        # another library's, once it's moved there
        move(client, sid, other["id"])
        assert view() == (None, "list", "setting")
        assert pick(other, "shelf") == 200 and view() == (None, "shelf", "plugin")
        assert pick(manga, "table") == 400
    finally:
        client.put("/api/settings", json={"series_book_view": "grid"})
        client.patch(f"/api/series/{sid}", json={"book_view": "default"})
        move(client, sid, 0)
        assert pick(manga, "default") == 200
    assert view() == (None, "grid", "setting")


def test_a_plugins_unknown_view_is_left_out(client, monkeypatch, caplog):
    """The next plugin is asked, so a wrong answer doesn't switch the library's choice off."""
    from app.plugins import Plugin, manager

    class Odd(Plugin):
        id = "odd"

        def book_view(self, ctx, series, /):
            return "gallery"

    class Pages(Plugin):
        id = "pages"

        def book_view(self, ctx, series, /):
            return "pages"

    (sid,) = _series_ids(client, 1)
    asked = [Odd(), Pages()]
    whole = manager._with_hook
    monkeypatch.setattr(
        manager, "_with_hook", lambda db, hook, sid: asked if hook == "book_view" else whole(db, hook, sid)
    )
    s = client.get(f"/api/series/{sid}").json()
    assert (s["book_view_default"], s["book_view_from"]) == ("pages", "plugin")
    assert "Plugin odd: book_view gave 'gallery'" in caplog.text


def test_all_pages_can_be_picked_for_a_series(client):
    (sid,) = _series_ids(client, 1)
    try:
        assert client.patch(f"/api/series/{sid}", json={"book_view": "pages"}).status_code == 200
        assert client.get(f"/api/series/{sid}").json()["book_view"] == "pages"
    finally:
        client.patch(f"/api/series/{sid}", json={"book_view": "default"})
    # for every library at once it isn't offered
    assert client.put("/api/settings", json={"series_book_view": "pages"}).status_code == 400


def test_the_page_uses_the_series_view():
    root = Path(__file__).resolve().parents[1] / "app"
    page = (root / "plugins/builtin/series_page/series_page.js").read_text(encoding="utf-8")
    assert "series-book-view" not in page  # no longer per browser
    assert "c().setBookView(v)" in page
    rows = (root / "web/static/js/settings-parts.js").read_text(encoding="utf-8")
    assert 'key: "series_book_view"' in rows


SHELF_DEFAULTS = {
    "shelf_turn": 90,
    "shelf_height": 368,
    "shelf_overlap": 30,
    "shelf_eye": 140,
    "shelf_wood": "walnut",
    "shelf_ribbon": "auto",
}


def test_the_bookshelf_settings(client):
    """Settings → Display → Bookshelf (#351): each person's own, the Shelf view as before at first, whole
    numbers within their limits, a known wood and a known place for the ribbon."""
    got = client.get("/api/settings").json()
    assert {k: got[k] for k in SHELF_DEFAULTS} == SHELF_DEFAULTS
    assert "shelf_spine_size" not in got
    try:
        new = {
            "shelf_turn": 18,
            "shelf_height": 200,
            "shelf_overlap": 0,
            "shelf_eye": 420,
            "shelf_wood": "birch",
            "shelf_ribbon": "cover",
        }
        assert client.put("/api/settings", json=new).status_code == 200
        got = client.get("/api/settings").json()
        assert {k: got[k] for k in new} == new
        for bad in (
            {"shelf_turn": 91},
            {"shelf_turn": -1},
            {"shelf_height": 100},
            {"shelf_overlap": 12.5},
            {"shelf_eye": "high"},
            {"shelf_turn": True},
            {"shelf_wood": "pine"},
            {"shelf_ribbon": "both"},
            {"shelf_ribbon": None},
        ):
            assert client.put("/api/settings", json=bad).status_code == 400, bad
        # NaN and Infinity, which Python's JSON reader takes: a 400 too, not a 500
        for raw in ('{"shelf_turn": NaN}', '{"shelf_eye": Infinity}'):
            r = client.put("/api/settings", content=raw, headers={"Content-Type": "application/json"})
            assert r.status_code == 400, raw
    finally:
        client.put("/api/settings", json=SHELF_DEFAULTS)
    # the server's limits and woods are the page's (js/bookcase.js)
    from app.api.setting_rules import SHELF_LIMITS, SHELF_RIBBONS, SHELF_WOODS

    js = (Path(__file__).resolve().parents[1] / "app/web/static/js/bookcase.js").read_text(encoding="utf-8")
    for key, (lo, hi) in SHELF_LIMITS.items():
        name = {"shelf_turn": "turn", "shelf_height": "height", "shelf_overlap": "overlap", "shelf_eye": "eye"}[key]
        assert f"{name}: [{lo}, {hi}]" in js
    for wood in SHELF_WOODS:
        assert f"{wood}:" in js
    assert "const RIBBONS = [" + ", ".join(f'"{r}"' for r in SHELF_RIBBONS) + "];" in js
    rows = (Path(__file__).resolve().parents[1] / "app/web/static/js/settings-parts.js").read_text(encoding="utf-8")
    assert 'key: "bookshelf"' in rows and 'key: "shelf_spine_size"' not in rows


def test_an_old_spine_size_becomes_a_book_height(client):
    """A Small / Medium / Large spine size saved before (#346) is that height now, until a height is saved."""
    from app.db import SessionLocal, set_setting
    from app.models import Setting

    def stored(value):
        with SessionLocal() as db:
            set_setting(db, "shelf_spine_size", value)
            db.query(Setting).filter(Setting.key == "shelf_height").delete()
            db.commit()

    try:
        for size, height in (("small", 196), ("medium", 368), ("large", 490)):
            stored(size)
            assert client.get("/api/settings").json()["shelf_height"] == height
        assert client.put("/api/settings", json={"shelf_height": 300}).status_code == 200
        assert client.get("/api/settings").json()["shelf_height"] == 300  # a saved height wins
    finally:
        with SessionLocal() as db:
            db.query(Setting).filter(Setting.key.in_(["shelf_spine_size", "shelf_height"])).delete()
            db.commit()
    assert client.get("/api/settings").json()["shelf_height"] == 368
