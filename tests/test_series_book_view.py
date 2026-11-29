"""The series page's books view (grid, list or shelf), kept per series for each person, with a default in
Settings → Display (Plugin API 45)."""
from pathlib import Path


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


def test_the_page_uses_the_series_view():
    root = Path(__file__).resolve().parents[1] / "app"
    page = (root / "plugins/builtin/series_page/series_page.js").read_text(encoding="utf-8")
    assert "series-book-view" not in page  # no longer per browser
    assert "c().setBookView(v)" in page
    app = (root / "web/static/js/app.js").read_text(encoding="utf-8")
    assert 'key: "series_book_view"' in app


def test_the_shelf_spine_size_setting(client):
    """Settings → Display → Shelf spine size (#346): each person's own, Medium at first."""
    assert client.get("/api/settings").json()["shelf_spine_size"] == "medium"
    try:
        assert client.put("/api/settings", json={"shelf_spine_size": "large"}).status_code == 200
        assert client.get("/api/settings").json()["shelf_spine_size"] == "large"
        assert client.put("/api/settings", json={"shelf_spine_size": "huge"}).status_code == 400
    finally:
        client.put("/api/settings", json={"shelf_spine_size": "medium"})
    root = Path(__file__).resolve().parents[1] / "app"
    page = (root / "plugins/builtin/series_page/series_page.js").read_text(encoding="utf-8")
    for size in ("small", "medium", "large"):
        assert f"{size}:" in page  # SHELF_SIZES has every size the server takes
    assert 'key: "shelf_spine_size"' in (root / "web/static/js/app.js").read_text(encoding="utf-8")
