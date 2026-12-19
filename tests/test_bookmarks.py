"""Bookmarks inside books, with notes (#400)."""

from app.db import SessionLocal
from app.models import Book, Bookmark


def first_book(client):
    sid = next(s["id"] for s in client.get("/api/series", params={"q": "Hana to Akuma"}).json()["items"])
    books = client.get(f"/api/series/{sid}/books").json()
    return sid, next(b for b in books if b["page_count"] >= 3)


def test_add_note_list_remove(client):
    sid, b = first_book(client)
    url = f"/api/books/{b['id']}/bookmarks"
    try:
        r = client.put(f"{url}/2")
        assert r.status_code == 200 and r.json()["page"] == 2 and r.json()["note"] == "" and not r.json()["moved"]
        assert client.put(f"{url}/0", json={"note": "  the cover  "}).json()["note"] == "the cover"
        # marking again keeps the note unless a new one is given
        assert client.put(f"{url}/0").json()["note"] == "the cover"
        assert client.put(f"{url}/0", json={"note": "cover"}).json()["note"] == "cover"
        assert [m["page"] for m in client.get(url).json()] == [0, 2]
        # no such page; a note too long
        assert client.put(f"{url}/{b['page_count']}").status_code == 400
        assert client.put(f"{url}/-1").status_code == 400
        assert client.put(f"{url}/1", json={"note": "x" * 501}).status_code == 422
        # by series (by book) and all of them
        groups = client.get(f"/api/series/{sid}/bookmarks").json()
        assert [g["book"] for g in groups] == [b["id"]] and len(groups[0]["bookmarks"]) == 2
        every = client.get("/api/bookmarks").json()
        assert {(m["book"], m["page"]) for m in every} == {(b["id"], 0), (b["id"], 2)}
        assert every[0]["series"] == sid and every[0]["series_title"] and every[0]["label"]
        assert client.delete(f"{url}/2").json()["deleted"] == 1
        assert client.delete(f"{url}/2").json()["deleted"] == 0
        assert [m["page"] for m in client.get(url).json()] == [0]
    finally:
        with SessionLocal() as db:
            db.query(Bookmark).delete()
            db.commit()


def test_moved_when_the_book_changed(client):
    sid, b = first_book(client)
    url = f"/api/books/{b['id']}/bookmarks"
    try:
        client.put(f"{url}/1")
        with SessionLocal() as db:
            m = db.query(Bookmark).one()
            m.page_count = b["page_count"] + 5  # made when the file had more pages
            # and one past the book's end now: its note can still be changed
            db.add(Bookmark(user_id=1, book_id=b["id"], page=b["page_count"] + 2, page_count=b["page_count"] + 5))
            db.commit()
        assert client.get(url).json()[0]["moved"] is True
        r = client.put(f"{url}/{b['page_count'] + 2}", json={"note": "still here"})
        assert r.status_code == 200 and r.json()["note"] == "still here"
        # the book hidden (an older revision): its bookmarks still show
        with SessionLocal() as db:
            db.get_one(Book, b["id"]).hidden_by_owner = True
            db.commit()
        assert [g["book"] for g in client.get(f"/api/series/{sid}/bookmarks").json()] == [b["id"]]
        assert len(client.get("/api/bookmarks").json()) == 2
    finally:
        with SessionLocal() as db:
            db.get_one(Book, b["id"]).hidden_by_owner = False
            db.commit()
        with SessionLocal() as db:
            db.query(Bookmark).delete()
            db.commit()


def test_goes_with_the_book_and_the_account(client):
    from app import users

    _, b = first_book(client)
    client.put(f"/api/books/{b['id']}/bookmarks/1")
    with SessionLocal() as db:
        try:
            # someone else's, removed with their account
            db.add(Bookmark(user_id=77, book_id=b["id"], page=0, page_count=b["page_count"]))
            db.commit()
            users.forget(db, 77)
            db.commit()
            assert db.query(Bookmark).filter_by(user_id=77).count() == 0
            # the book gone: its bookmarks go too (ON DELETE CASCADE)
            db.add(
                Book(
                    series_id=db.get_one(Book, b["id"]).series_id,
                    path="/nowhere/x.cbz",
                    file_name="x.cbz",
                    format="cbz",
                    page_count=3,
                    mtime=0,
                )
            )
            db.flush()
            tmp = db.query(Book).filter_by(path="/nowhere/x.cbz").one()
            db.add(Bookmark(user_id=1, book_id=tmp.id, page=0, page_count=3))
            db.commit()
            db.delete(tmp)
            db.commit()
            assert db.query(Bookmark).filter_by(book_id=tmp.id).count() == 0
        finally:
            db.rollback()
            db.query(Book).filter_by(path="/nowhere/x.cbz").delete()
            db.query(Bookmark).delete()
            db.commit()


def test_plugins_hear_about_bookmarks(client):
    """on_bookmark_changed (Plugin API 78, #485), and Bookmark in the SDK."""
    from app.plugins import Context, Plugin, manager
    from app.plugins.sdk import Bookmark as SdkBookmark

    heard: list[dict] = []

    class Notes(Plugin):
        id = "notes-test"

        def on_bookmark_changed(self, ctx: Context, event: dict, /) -> None:
            heard.append(event)

    assert SdkBookmark is Bookmark
    notes = Notes()
    manager.plugins[notes.id] = notes
    manager._found = (None, {})
    sid, b = first_book(client)
    url = f"/api/books/{b['id']}/bookmarks"
    try:
        client.put(f"{url}/1")
        client.put(f"{url}/1", json={"note": " a note "})
        client.put(f"{url}/1", json={"note": "a note"})  # the same note: nothing changed
        client.put(f"{url}/1")  # marked again: nothing changed
        client.delete(f"{url}/1")
        client.delete(f"{url}/1")  # not there any more: nothing
        manager.wait_idle()
        said = [(e["action"], e["page"], e["note"], e["user_id"], e["book_id"], e["series_id"]) for e in heard]
        assert said == [
            ("added", 1, "", 1, b["id"], sid),
            ("changed", 1, "a note", 1, b["id"], sid),
            ("removed", 1, "a note", 1, b["id"], sid),  # the note it took away
        ]
        assert all(e["at"] for e in heard)
        assert client.delete(f"{url}/1").json() == {"ok": True, "deleted": 0}
    finally:
        del manager.plugins[notes.id]
        manager._found = (None, {})
        with SessionLocal() as db:
            db.query(Bookmark).filter(Bookmark.book_id == b["id"]).delete()
            db.commit()
