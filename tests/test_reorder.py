"""The books' order by hand (issue #530): reorder, reset one or all, rescans, new files, the shelf."""

import shutil
from datetime import timedelta

import pytest

from app.bookcase import bookcase
from app.db import SessionLocal
from app.models import Book, Series
from app.scanner import walker
from tests.conftest import TMP, make_zip

FOLDER = TMP / "manga" / "By Hand"


def add(name):
    make_zip(FOLDER / f"{name}.zip")


@pytest.fixture
def sid(client):
    for name in ("v01", "v02", "v03", "v04", "Side story"):
        add(name)
    walker.scan_all()
    sid = next(s["id"] for s in client.get("/api/series?limit=200").json()["items"] if s["title"] == "By Hand")
    yield sid
    # a series whose folder is gone is kept for 30 days, its order too: the next test starts without it
    assert client.delete(f"/api/series/{sid}/reorder").status_code == 200
    client.post(f"/api/series/{sid}/mark-unread")
    shutil.rmtree(FOLDER)
    walker.scan_all()


def books(client, sid):
    return client.get(f"/api/series/{sid}/books?all=true").json()


def order(client, sid):
    return [b["file_name"][:-4] for b in books(client, sid)]


def placed(client, sid):
    return {b["file_name"][:-4] for b in books(client, sid) if b["placed"]}


def move(client, sid, names, *moved):
    ids = {b["file_name"][:-4]: b["id"] for b in books(client, sid)}
    body = {"ids": [ids[n] for n in names], "moved": [ids[n] for n in moved]}
    r = client.post(f"/api/series/{sid}/reorder", json=body)
    assert r.status_code == 200, r.text
    assert order(client, sid)[: len(names)] == names
    return r.json()["moved"]


def reset(client, sid, name=None):
    ids = {b["file_name"][:-4]: b["id"] for b in books(client, sid)}
    r = client.delete(f"/api/series/{sid}/reorder" + (f"?book_id={ids[name]}" if name else ""))
    assert r.status_code == 200, r.text
    return r.json()["reset"]


def test_only_the_moved_book_is_placed_and_new_files_go_to_their_own_place(client, sid):
    assert order(client, sid) == ["v01", "v02", "v03", "v04", "Side story"]
    assert move(client, sid, ["v01", "v02", "v03", "Side story", "v04"], "Side story") == 1
    assert placed(client, sid) == {"Side story"}
    client.post(f"/api/series/{sid}/rescan")
    walker.scan_all()
    assert order(client, sid) == ["v01", "v02", "v03", "Side story", "v04"]
    # books found later, before and after it: it stays behind volume 3
    add("v02.5")
    add("v03.5")
    add("v05")
    walker.scan_all()
    assert order(client, sid) == ["v01", "v02", "v02.5", "v03", "Side story", "v03.5", "v04", "v05"]
    assert placed(client, sid) == {"Side story"}


def test_reset_one_leaves_the_others_and_reset_all(client, sid):
    move(client, sid, ["Side story", "v01", "v02", "v03", "v04"], "Side story")
    move(client, sid, ["Side story", "v04", "v01", "v02", "v03"], "v04")
    assert placed(client, sid) == {"Side story", "v04"}
    # v04 stands behind Side story: it keeps its place, the first now
    assert reset(client, sid, "Side story") == 1
    assert order(client, sid) == ["v04", "v01", "v02", "v03", "Side story"] and placed(client, sid) == {"v04"}
    assert reset(client, sid, "Side story") == 0
    move(client, sid, ["v04", "v02", "v01", "v03", "Side story"], "v02")
    assert reset(client, sid) == 2
    assert order(client, sid) == ["v01", "v02", "v03", "v04", "Side story"] and not placed(client, sid)


def test_without_moved_the_fewest_books_are_placed(client, sid):
    move(client, sid, ["v02", "v03", "v04", "Side story", "v01"])
    assert placed(client, sid) == {"v01"}
    move(client, sid, ["Side story", "v04", "v03", "v02", "v01"])  # any order at all comes out as sent


def test_a_missing_neighbour_and_one_deleted_for_good(client, sid):
    move(client, sid, ["v01", "v02", "v03", "Side story", "v04"], "Side story")
    (FOLDER / "v03.zip").unlink()
    walker.scan_all()
    add("v02.5")
    walker.scan_all()
    assert order(client, sid) == ["v01", "v02", "v02.5", "Side story", "v04"]
    add("v03")  # back again: still behind it
    walker.scan_all()
    assert order(client, sid) == ["v01", "v02", "v02.5", "v03", "Side story", "v04"]
    # gone for 30 days: placed behind the book that's before it now
    (FOLDER / "v03.zip").unlink()
    walker.scan_all()
    with SessionLocal() as db:
        gone = db.query(Book).filter_by(series_id=sid, file_name="v03.zip").one()
        gone.missing_since = walker.now() - timedelta(days=walker.KEEP_MISSING_DAYS + 1)
        db.commit()
    walker.scan_all()
    with SessionLocal() as db:
        assert db.query(Book).filter_by(series_id=sid, file_name="v03.zip").first() is None
        behind = db.query(Book).filter_by(series_id=sid, file_name="v02.5.zip").one().id
        assert db.query(Book).filter_by(series_id=sid, file_name="Side story.zip").one().sort_override == behind
    assert order(client, sid) == ["v01", "v02", "v02.5", "Side story", "v04"]


def test_a_newer_revision_of_the_neighbour(client, sid):
    add("v02 ch05")
    walker.scan_all()
    move(client, sid, ["v01", "v02", "v02 ch05", "Side story", "v03", "v04"], "Side story")
    add("v02 ch05v2")
    walker.scan_all()
    now = books(client, sid)
    old = next(b for b in now if b["file_name"] == "v02 ch05.zip")
    assert old["hidden"]
    assert order(client, sid) == ["v01", "v02", "v02 ch05v2", "Side story", "v03", "v04", "v02 ch05"]
    # the older one has no place: it may be in the list, but can't be moved
    ids = [b["id"] for b in now]
    assert client.post(f"/api/series/{sid}/reorder", json={"ids": ids}).json() == {"moved": 0}
    r = client.post(f"/api/series/{sid}/reorder", json={"ids": ids, "moved": [old["id"]]})
    assert r.status_code == 409


def test_an_older_revision_the_owner_hid_too_is_still_told_apart(client, sid):
    add("v02 ch05")
    add("v02 ch05v2")
    walker.scan_all()
    ids = [b["id"] for b in books(client, sid) if "ch05" in b["file_name"]]
    client.patch(f"/api/series/{sid}/books", json={"ids": ids, "hidden": True})
    assert [b["file_name"] for b in books(client, sid) if b["older_revision"]] == ["v02 ch05.zip"]
    client.patch(f"/api/series/{sid}/books", json={"ids": ids, "hidden": False})


def test_another_move_keeps_the_place_behind_a_missing_book(client, sid):
    move(client, sid, ["v01", "v02", "v03", "Side story", "v04"], "Side story")
    (FOLDER / "v03.zip").unlink()
    walker.scan_all()
    move(client, sid, ["v02", "Side story", "v04", "v01"], "v01")
    add("v03")
    walker.scan_all()
    assert order(client, sid) == ["v02", "v03", "Side story", "v04", "v01"]


@pytest.mark.parametrize("old_stays", [True, False])
def test_a_new_revision_takes_over_the_place(client, sid, old_stays):
    old = "v04 ch20" if old_stays else "v04 ch30"  # the first run's files are still known as missing
    new = f"{old}v2"
    add(old)
    walker.scan_all()
    move(client, sid, [old, "Side story", "v01", "v02", "v03", "v04"], old, "Side story")
    add(new)
    if not old_stays:
        (FOLDER / f"{old}.zip").unlink()
    walker.scan_all()
    now = [new, "Side story", "v01", "v02", "v03", "v04"]
    assert order(client, sid) == now + ([old] if old_stays else [])
    assert placed(client, sid) == {new, "Side story"}


def test_a_missing_placed_book_keeps_its_place_when_its_neighbour_is_deleted(client, sid):
    move(client, sid, ["v01", "v02", "Side story", "v03", "v04"], "Side story")
    (FOLDER / "v02.zip").unlink()
    (FOLDER / "Side story.zip").unlink()
    walker.scan_all()
    with SessionLocal() as db:
        gone = db.query(Book).filter_by(series_id=sid, file_name="v02.zip").one()
        gone.missing_since = walker.now() - timedelta(days=walker.KEEP_MISSING_DAYS + 1)
        db.commit()
    walker.scan_all()
    add("Side story")
    walker.scan_all()
    assert order(client, sid) == ["v01", "Side story", "v03", "v04"] and placed(client, sid) == {"Side story"}


def test_moved_and_back_is_not_placed(client, sid):
    ids = {b["file_name"][:-4]: b["id"] for b in books(client, sid)}
    assert move(client, sid, ["v01", "v02", "v03", "v04", "Side story"], "v02") == 0
    # v03 went and came back, v01 really moved
    assert move(client, sid, ["v02", "v03", "v04", "v01", "Side story"], "v03", "v01") == 1
    assert placed(client, sid) == {"v01"} and len(ids) == 5


def test_next_book_and_continue_follow_the_order(client, sid):
    move(client, sid, ["v04", "v01", "v02", "v03", "Side story"], "v04")
    first, second = books(client, sid)[:2]
    assert client.get(f"/api/series/{sid}").json()["continue"]["book_id"] == first["id"]
    client.put(f"/api/books/{first['id']}/progress", json={"page": 0, "completed": True})
    assert client.get(f"/api/series/{sid}").json()["continue"]["book_id"] == second["id"]
    case = client.get(f"/api/series/{sid}/bookcase").json()
    assert [i["number"] for i in case["items"] if i["kind"] == "volume"] == [4, 1, 2, 3]


def test_lists_that_are_not_the_series_books(client, sid):
    ids = [b["id"] for b in books(client, sid)]
    url = f"/api/series/{sid}/reorder"
    other = next(s["id"] for s in client.get("/api/series?limit=200").json()["items"] if s["id"] != sid)
    foreign = client.get(f"/api/series/{other}/books").json()[0]["id"]
    for bad in (ids[1:], [*ids, ids[0]], [*ids, foreign], []):
        assert client.post(url, json={"ids": bad}).status_code == 409
    assert client.post(url, json={"ids": ids, "moved": [foreign]}).status_code == 409
    assert client.delete(f"{url}?book_id={foreign}").status_code == 404
    assert not placed(client, sid)


def test_the_shelf_moves_only_what_was_placed():
    def book(n, volume=None, chapter=None, placed=None):
        return Book(
            id=n, volume=volume, chapter=chapter, extra=False, hidden=False, page_count=20, sort_override=placed
        )

    series = Series(publication_status="FINISHED", collection_complete=False)
    v1, v2, c1, c2 = book(1, 1), book(2, 2), book(3, 3, 20), book(4, 3, 21, placed=0)
    side = book(5, placed=1)
    items = bookcase(series, [c2, v1, side, v2, c1])["items"]
    # one of volume 3's two chapters was moved: the volume stays by its number
    assert [[b.id for b in i["books"]] for i in items] == [[1], [5], [2], [4, 3]]
    # a placed volume goes past the empty slot of the volume before it
    v4 = book(6, 4, placed=2)
    items = bookcase(series, [v1, v2, v4])["items"]
    assert [(i["kind"], i["number"]) for i in items] == [("volume", 1), ("volume", 2), ("missing", 3), ("volume", 4)]
