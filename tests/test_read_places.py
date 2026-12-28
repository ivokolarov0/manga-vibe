"""New progress on the series page, Home and Continue reading as soon as the reader closes (#643): js/places.js,
and `after` of GET /api/books/<id>, where Continue goes once the book is finished."""

import shutil
import subprocess
from pathlib import Path

import pytest

PLACES = Path(__file__).parent.parent / "app" / "web" / "static" / "js" / "places.js"


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_what_the_pages_show():
    script = Path(__file__).with_name("read_places.js")
    r = subprocess.run(["node", str(script), str(PLACES)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr


def test_after_is_where_continue_goes_once_the_book_is_finished(client):
    sid = next(s["id"] for s in client.get("/api/series", params={"q": "Hana to Akuma"}).json()["items"])
    books = [b for b in client.get(f"/api/series/{sid}/books").json() if not b["error"]]
    assert len(books) >= 3
    first, second, third = books[:3]

    def after(book):
        return client.get(f"/api/books/{book['id']}").json()["after"]

    try:
        assert after(first)["book_id"] == second["id"]
        assert after(books[-1]) is None
        # one that's read is passed over, and one begun goes on where it was
        client.put(f"/api/books/{second['id']}/progress", json={"page": 0, "completed": True})
        client.put(f"/api/books/{third['id']}/progress", json={"page": 1, "completed": False})
        promised = after(first)
        assert (promised["book_id"], promised["page"]) == (third["id"], 1)
        # and that's what the server says too, once it is finished
        client.put(f"/api/books/{first['id']}/progress", json={"page": first["page_count"] - 1})
        assert client.get(f"/api/series/{sid}").json()["continue"] == {**promised, "started": True}
        card = next(c for c in client.get("/api/continue-reading").json() if c["id"] == sid)
        assert card["continue"] == promised
    finally:
        client.post(f"/api/series/{sid}/mark-unread")
