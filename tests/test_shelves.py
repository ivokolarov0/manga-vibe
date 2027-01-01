"""Libraries (Manga, Comics...), the built-in libraries plugin (app/plugins/builtin/libraries/), called
shelves in the code: a folder's series show in the folder's library unless a series is moved to another
one; per-library reading mode; passwords; switching the plugin off."""

import shutil
import time

import pytest

from app.db import SessionLocal
from app.models import Library, Series, Shelf
from app.plugins.builtin.libraries import core as shelves
from app.scanner import walker
from tests.conftest import TMP, make_zip

L = "/api/plugins/libraries/api"  # the plugin's API


def wait_for_scan():
    while walker.status["running"]:
        time.sleep(0.01)


def names(client, **params):
    r = client.get("/api/series", params={"limit": 200, **params})
    assert r.status_code == 200, r.text
    return {s["title"]: s["id"] for s in r.json()["items"]}


def shelf_named(client, name):
    return next(s for s in client.get(f"{L}/shelves").json() if s["name"] == name)


def folder_shelf(client, folder_id):
    """The library a folder's series show in."""
    return next(
        (s["id"] for s in client.get(f"{L}/shelves").json() if any(f["id"] == folder_id for f in s["folders"])), None
    )


def move(client, sid, shelf_id):
    return client.put(f"{L}/series/{sid}", json={"shelf_id": shelf_id})


def libraries_of(client, sid):
    return client.get(f"/api/series/{sid}").json()["plugin_data"]["libraries"]


@pytest.fixture
def comics(client):
    """A second folder, /comics, with two series: added in Settings, so it gets its own library."""
    root = TMP / "comics"
    make_zip(root / "Comic One" / "Comic_One_001.zip")
    make_zip(root / "Comic Two" / "Comic_Two_001.zip")
    wait_for_scan()
    folder = client.post("/api/libraries", json={"root_path": str(root)}).json()["id"]
    wait_for_scan()
    yield folder
    client.cookies.clear()
    with SessionLocal() as db:
        shelves.clear_passwords(db, "all")
    client.put("/api/plugins/libraries", json={"enabled": True})
    client.delete(f"/api/libraries/{folder}")
    for s in client.get(f"{L}/shelves").json():
        if s["name"] not in ("manga",):
            client.delete(f"{L}/shelves/{s['id']}")
    with SessionLocal() as db:
        db.query(Series).update({Series.shelf_id: None})
        db.commit()
    shutil.rmtree(root, ignore_errors=True)


def test_one_folder_is_one_library(client):
    """An install with one folder: one library named like it, holding everything, as before."""
    libs = client.get(f"{L}/shelves").json()
    manga = shelf_named(client, "manga")
    folder = next(f for f in client.get("/api/libraries").json() if f["root_path"] == str(TMP / "manga"))
    assert folder_shelf(client, folder["id"]) == manga["id"]
    assert manga["folders"][0]["id"] == folder["id"] and not manga["locked"] and not manga["has_password"]
    assert names(client) == names(client, shelf=manga["id"]) and len(libs) >= 1


def test_upgrade_gives_each_folder_a_library(client):
    """Migration 14 + ensure_folder_shelves(): every folder gets its own library named like it, with
    the reading mode it had (then cleared on the folder). Two folders with the same name stay apart."""
    with SessionLocal() as db:
        a = Library(name="Old Folder", root_path=str(TMP / "old-folder"), reader_mode="paged")
        b = Library(name="old folder", root_path=str(TMP / "old-folder-2"), reader_mode="vertical")
        db.add_all([a, b])
        db.commit()
        try:
            shelves.ensure_folder_shelves(db)
            sa, sb = db.get_one(Shelf, a.shelf_id), db.get_one(Shelf, b.shelf_id)
            assert (sa.name, sa.reader_mode, sa.made_for_folder) == ("Old Folder", "paged", a.id)
            assert (sb.name, sb.reader_mode) == ("old folder (2)", "vertical")
            assert a.reader_mode is None and b.reader_mode is None
        finally:
            ids = [a.shelf_id, b.shelf_id]
            db.delete(a)
            db.delete(b)
            db.query(Shelf).filter(Shelf.id.in_(ids)).delete()
            db.commit()


def test_a_library_made_by_the_owner_stays(client):
    """A library the owner made before adding its folder takes the folder, and stays when the folder
    is removed; one the app made for a folder goes with it, unless the owner set it up."""
    keep, made_here = TMP / "Keep Me", TMP / "Made Here"
    for root in (keep, made_here):
        make_zip(root / f"In {root.name}" / "Book_001.zip")
    mine = client.post(f"{L}/shelves", json={"name": "keep me"}).json()["id"]
    client.patch(f"{L}/shelves/{mine}", json={"reader_mode": "vertical"})
    folders = []
    try:
        for root in (keep, made_here):
            wait_for_scan()
            folders.append(client.post("/api/libraries", json={"root_path": str(root)}).json()["id"])
        wait_for_scan()
        # the owner's "keep me" (no folder yet) takes /Keep Me; /Made Here gets a new one
        assert folder_shelf(client, folders[0]) == mine
        made = folder_shelf(client, folders[1])
        assert made != mine and shelf_named(client, "Made Here")["id"] == made
        client.patch(f"{L}/shelves/{made}", json={"name": "Renamed"})  # now it's the owner's
        for fid in folders:
            assert client.delete(f"/api/libraries/{fid}").status_code == 200
        assert shelf_named(client, "keep me")["reader_mode"] == "vertical"
        assert shelf_named(client, "Renamed")["id"] == made
    finally:
        for fid in folders:
            client.delete(f"/api/libraries/{fid}")
        for s in client.get(f"{L}/shelves").json():
            if s["name"] != "manga":
                client.delete(f"{L}/shelves/{s['id']}")
        for root in (keep, made_here):
            shutil.rmtree(root, ignore_errors=True)


def test_folder_and_series_libraries_survive_rescans(client, comics):
    comics_shelf = shelf_named(client, "comics")
    manga = shelf_named(client, "manga")
    assert set(names(client, shelf=comics_shelf["id"])) == {"Comic One", "Comic Two"}
    assert "Comic One" not in names(client, shelf=manga["id"])
    assert "Comic One" in names(client)  # All
    # one series from /manga shows under comics, without moving files
    sid = names(client)["Series B"]
    assert move(client, sid, comics_shelf["id"]).status_code == 200
    s = libraries_of(client, sid)
    assert s["shelf"]["id"] == comics_shelf["id"] and s["shelf_override"] and s["folder_shelf"]["id"] == manga["id"]
    assert "Series B" in names(client, shelf=comics_shelf["id"]) and "Series B" not in names(client, shelf=manga["id"])

    # rescans and a restart don't move it back
    walker.scan_all()
    client.post(f"/api/series/{sid}/rescan")
    with SessionLocal() as db:
        walker.ensure_libraries(db, [str(TMP / "manga")])
    assert "Series B" in names(client, shelf=comics_shelf["id"])
    # the tags and Continue reading follow the library too
    assert client.get("/api/tags", params={"shelf": comics_shelf["id"]}).status_code == 200
    assert client.get("/api/continue-reading", params={"shelf": comics_shelf["id"]}).status_code == 200

    # "Use the folder's library" puts it back
    move(client, sid, 0)
    assert "Series B" in names(client, shelf=manga["id"])
    assert move(client, sid, 9999).status_code == 404

    # a whole folder to another library
    client.put(f"{L}/folders/{comics}", json={"shelf_id": manga["id"]})
    assert "Comic One" in names(client, shelf=manga["id"])
    client.put(f"{L}/folders/{comics}", json={"shelf_id": comics_shelf["id"]})


def test_bulk_move(client, comics):
    comics_shelf = shelf_named(client, "comics")
    with SessionLocal() as db:
        ids = [db.query(Series.id).filter_by(folder_name=f).scalar() for f in ("Series B", "Hana to Akuma")]
    ids_in = lambda **p: set(names(client, **p).values())
    r = client.post(f"{L}/move", json={"ids": ids, "action": "move", "shelf_id": comics_shelf["id"]})
    assert r.json() == {"done": 2, "skipped": 0}
    assert set(ids) <= ids_in(shelf=comics_shelf["id"])
    client.post(f"{L}/move", json={"ids": ids, "shelf_id": 0})
    assert not set(ids) & ids_in(shelf=comics_shelf["id"])
    assert client.post(f"{L}/move", json={"ids": ids}).status_code == 422
    # the core's own multi-select no longer knows libraries
    assert client.post("/api/series/bulk", json={"ids": ids, "action": "shelf", "shelf_id": 0}).status_code == 400


def test_reader_mode_per_library(client, comics):
    comics_shelf, manga = shelf_named(client, "comics"), shelf_named(client, "manga")
    sid = names(client)["Series B"]
    mode = lambda: client.get(f"/api/series/{sid}").json()["direction"]
    try:
        client.patch(f"{L}/shelves/{comics_shelf['id']}", json={"reader_mode": "vertical"})
        client.patch(f"{L}/shelves/{manga['id']}", json={"reader_mode": "paged"})
        assert mode() == {"mode": "paged", "source": "plugin", "why": "the mode of manga"}
        # moved to Comics: Comics' mode
        move(client, sid, comics_shelf["id"])
        assert mode() == {"mode": "vertical", "source": "plugin", "why": "the mode of comics"}
        # unless it has its own
        client.patch(f"/api/series/{sid}", json={"reader_mode": "paged"})
        assert mode()["source"] == "series"
    finally:
        client.patch(f"/api/series/{sid}", json={"reader_mode": "default"})
        move(client, sid, 0)
        client.patch(f"{L}/shelves/{manga['id']}", json={"reader_mode": "default"})
    assert mode()["source"] == "default" and mode()["why"] == "Settings → Reader"


def test_add_rename_delete(client, comics):
    r = client.post(f"{L}/shelves", json={"name": "  Manhwa "})
    new = r.json()["id"]
    assert r.json()["name"] == "Manhwa"
    assert client.post(f"{L}/shelves", json={"name": "manhwa"}).status_code == 400  # same name
    assert client.patch(f"{L}/shelves/{new}", json={"name": "Webtoons"}).status_code == 200
    assert client.patch(f"{L}/shelves/{new}", json={"name": "comics"}).status_code == 400

    # deleting: its folders and series fall back to another library, nothing disappears
    sid = names(client)["Series B"]
    move(client, sid, new)
    client.put(f"{L}/folders/{comics}", json={"shelf_id": new})
    before = set(names(client))
    r = client.delete(f"{L}/shelves/{new}")
    assert r.status_code == 200
    fallback = r.json()["moved_to"]["id"]
    assert set(names(client)) == before
    assert {"Comic One", "Comic Two"} <= set(names(client, shelf=fallback))
    assert libraries_of(client, sid)["shelf_override"] is False


def test_the_last_library_stays(client):
    with SessionLocal() as db:
        others = db.query(Shelf).filter(Shelf.name != "manga").all()
        assert not others, "other tests left libraries behind"
    manga = shelf_named(client, "manga")
    assert client.delete(f"{L}/shelves/{manga['id']}").status_code == 400


def test_password(client, comics):
    comics_shelf = shelf_named(client, "comics")
    cid = comics_shelf["id"]
    one = names(client)["Comic One"]
    book = client.get(f"/api/series/{one}/books").json()[0]["id"]
    client.put(f"/api/books/{book}/progress", json={"page": 1})
    client.put(f"/api/series/{one}/metadata", json={"links": [{"site": "Site", "url": "https://example.com/x"}]})
    link = client.get(f"/api/series/{one}").json()["links"][0]["id"]
    assert client.put(f"{L}/shelves/{cid}/password", json={"password": ""}).status_code == 400
    assert client.put(f"{L}/shelves/{cid}/password", json={"password": "secret"}).status_code == 200
    with SessionLocal() as db:
        stored = db.get_one(Shelf, cid).password_hash
    assert stored is not None and stored.startswith("scrypt$") and "secret" not in stored
    # setting it leaves this browser unlocked; Lock now locks it (in All it doesn't show either way: #636)
    assert "Comic One" in names(client, shelf=cid)
    client.post(f"{L}/shelves/{cid}/lock")

    shelf = shelf_named(client, "comics")
    assert shelf["locked"] and shelf["has_password"] and shelf["series"] is None
    # hidden everywhere: All, search, Continue reading, Needs attention, counts
    assert "Comic One" not in names(client) and not names(client, q="Comic")
    assert one not in [s["id"] for s in client.get("/api/continue-reading").json()]
    folder = next(f for f in client.get("/api/libraries").json() if f["id"] == comics)
    assert folder["series"] == 0
    assert client.get("/api/series", params={"shelf": cid}).status_code == 403
    assert client.get("/api/attention").status_code == 200
    # the server refuses its content, not only the page
    for url in (
        f"/api/series/{one}",
        f"/api/series/{one}/books",
        f"/api/series/{one}/poster",
        f"/api/books/{book}",
        f"/api/books/{book}/pages/0",
        f"/api/books/{book}/thumbnail",
        f"/api/books/{book}/progress",
    ):
        r = client.get(url)
        assert r.status_code == 403 and r.json()["detail"]["shelf"] == cid, url  # the page asks for the password
    assert move(client, one, 0).status_code == 403
    assert client.post(f"{L}/move", json={"ids": [one], "shelf_id": 0}).json()["done"] == 0
    assert client.post("/api/series/bulk", json={"ids": [one], "action": "favorite"}).json()["done"] == 0
    assert client.delete(f"{L}/shelves/{cid}").status_code == 403  # would show its series elsewhere
    manga = shelf_named(client, "manga")["id"]
    assert client.put(f"{L}/folders/{comics}", json={"shelf_id": manga}).status_code == 403
    # nor can it be renamed, its folder removed (with its series), its links or attention rows used
    assert client.patch(f"{L}/shelves/{cid}", json={"name": "Mine now"}).status_code == 403
    assert client.delete(f"/api/libraries/{comics}").status_code == 403
    assert client.get(f"/api/links/{link}/icon").status_code == 403
    assert client.post("/api/attention/ignore", json={"key": f"err:{book}"}).status_code == 403
    assert client.post("/api/attention/ignore", json={"key": f"gap:{one}"}).status_code == 403
    # a series moved into it is locked at once (LockGuard's cache is cleared)
    b = names(client)["Series B"]
    assert client.get(f"/api/series/{b}").status_code == 200
    move(client, b, cid)
    assert client.get(f"/api/series/{b}").status_code == 403
    # and Libraries can't be switched off while it has a password (everything would show)
    r = client.put("/api/plugins/libraries", json={"enabled": False})
    assert r.status_code == 409 and "comics" in r.json()["detail"]
    assert client.get(f"/api/series/{b}").status_code == 403

    # wrong password, then the right one
    assert client.post(f"{L}/shelves/{cid}/unlock", json={"password": "nope"}).status_code == 403
    assert client.post(f"{L}/shelves/{cid}/unlock", json={"password": "secret"}).status_code == 200
    move(client, b, 0)  # Series B back to its folder's library
    assert client.get(f"/api/books/{book}/pages/0").status_code == 200
    assert "Comic One" in names(client, shelf=cid) and shelf_named(client, "comics")["series"] == 2

    # a new tab locks everything again
    client.post(f"{L}/shelves/lock")
    assert client.get(f"/api/series/{one}").status_code == 403

    # changing the password needs the current one, and locks browsers unlocked with the old one
    client.post(f"{L}/shelves/{cid}/unlock", json={"password": "secret"})
    old_cookie = client.cookies.get(shelves.COOKIE)
    assert client.put(f"{L}/shelves/{cid}/password", json={"current": "x", "password": "new"}).status_code == 403
    assert client.put(f"{L}/shelves/{cid}/password", json={"current": "secret", "password": "new"}).status_code == 200
    assert client.get(f"/api/series/{one}").status_code == 200  # this browser stays unlocked
    client.cookies.clear()
    client.cookies.set(shelves.COOKIE, old_cookie)
    assert client.get(f"/api/series/{one}").status_code == 403
    client.cookies.clear()

    # removing it
    assert client.put(f"{L}/shelves/{cid}/password", json={"current": "new", "password": ""}).json() == {
        "ok": True,
        "has_password": False,
    }
    assert client.get(f"/api/series/{one}").status_code == 200


def test_wrong_passwords_slow_down(client, comics):
    cid = shelf_named(client, "comics")["id"]
    client.put(f"{L}/shelves/{cid}/password", json={"password": "secret"})
    client.post(f"{L}/shelves/lock")
    for _ in range(shelves.MAX_TRIES):
        assert client.post(f"{L}/shelves/{cid}/unlock", json={"password": "guess"}).status_code == 403
    r = client.post(f"{L}/shelves/{cid}/unlock", json={"password": "secret"})
    assert r.status_code == 429 and "Try again in" in r.json()["detail"]
    shelves._fails.clear()
    assert client.post(f"{L}/shelves/{cid}/unlock", json={"password": "secret"}).status_code == 200


def test_forgot_password(client, comics):
    cid = shelf_named(client, "comics")["id"]
    client.put(f"{L}/shelves/{cid}/password", json={"password": "secret"})
    client.post(f"{L}/shelves/lock")
    with SessionLocal() as db:
        assert shelves.clear_passwords(db, "nothing like it") == []
        assert shelves.clear_passwords(db, "COMICS") == ["comics"]
    assert "Comic One" in names(client)
    client.put(f"{L}/shelves/{cid}/password", json={"password": "secret"})
    with SessionLocal() as db:
        shelves.clear_from_env(db, "all")
        assert db.get_one(Shelf, cid).password_hash is None


def test_removing_a_folder_removes_its_empty_library(client):
    root = TMP / "extra-folder"
    make_zip(root / "Extra" / "Extra_001.zip")
    wait_for_scan()
    folder = client.post("/api/libraries", json={"root_path": str(root)}).json()["id"]
    wait_for_scan()
    assert shelf_named(client, "extra-folder")["folders"][0]["id"] == folder
    client.delete(f"/api/libraries/{folder}")
    assert "extra-folder" not in [s["name"] for s in client.get(f"{L}/shelves").json()]
    shutil.rmtree(root, ignore_errors=True)


def test_switched_off(client, comics):
    """Off in Settings → Plugins: one list of everything, no library markup or API, the reading mode
    from Settings → Reader. Back on, a folder added meanwhile gets its library."""
    comics_shelf = shelf_named(client, "comics")
    client.patch(f"{L}/shelves/{comics_shelf['id']}", json={"reader_mode": "vertical"})
    one = names(client)["Comic One"]
    extra = TMP / "while-off"
    make_zip(extra / "Off Series" / "Off_001.zip")
    added = None
    try:
        assert client.put("/api/plugins/libraries", json={"enabled": False}).status_code == 200
        page = client.get("/").text
        assert "shelf-tabs" not in page and "librarySettings" not in page and "libraries.js" not in page
        assert client.get(f"{L}/shelves").status_code == 404
        # shelf= means nothing now: every series shows
        assert names(client, shelf=comics_shelf["id"]) == names(client)
        s = client.get(f"/api/series/{one}").json()
        assert "libraries" not in s["plugin_data"] and s["direction"]["source"] == "default"
        wait_for_scan()
        added = client.post("/api/libraries", json={"root_path": str(extra)}).json()["id"]
        wait_for_scan()
        with SessionLocal() as db:
            assert db.get_one(Library, added).shelf_id is None
    finally:
        assert client.put("/api/plugins/libraries", json={"enabled": True}).status_code == 200
    try:
        assert "shelf-tabs" in client.get("/").text
        assert shelf_named(client, "while-off")["folders"][0]["id"] == added  # on_start
        assert client.get(f"/api/series/{one}").json()["direction"]["mode"] == "vertical"
    finally:
        client.delete(f"/api/libraries/{added}")
        shutil.rmtree(extra, ignore_errors=True)


def test_password_hash():
    h = shelves.hash_password("pässword")
    assert shelves.check_password("pässword", h)
    assert not shelves.check_password("password", h)
    assert not shelves.check_password("x", None) and not shelves.check_password("x", "garbage")


def test_a_cookie_only_gets_our_own_tokens_back(client, comics):
    """What a browser makes up in the unlock cookie isn't sent back; a real unlock of another library stays."""
    cid, manga = shelf_named(client, "comics")["id"], shelf_named(client, "manga")["id"]
    client.put(f"{L}/shelves/{cid}/password", json={"password": "secret"})
    real = client.cookies.get(shelves.COOKIE)
    try:
        sid, ver, exp, sig = real.split(".")
        forged = f"{sid}.{ver}.{int(exp) + 9999}.{sig}"
        client.cookies.clear()
        client.cookies.set(shelves.COOKIE, f"junk-99.1.2.x-{forged}")
        assert shelf_named(client, "comics")["locked"]
        r = client.post(f"{L}/shelves/{manga}/lock")
        assert "junk" not in r.headers["set-cookie"] and sig not in r.headers["set-cookie"]
        with SessionLocal() as db:
            assert shelves.cookie_without(db, f"junk-{real}", manga) == real
            assert shelves.cookie_without(db, f"junk-{real}", cid) == ""
    finally:
        client.cookies.clear()


def test_a_password_removal_that_isnt_saved_unlocks_nothing(client, comics, monkeypatch):
    from sqlalchemy.orm import Session

    cid = shelf_named(client, "comics")["id"]
    client.put(f"{L}/shelves/{cid}/password", json={"password": "secret"})
    client.post(f"{L}/shelves/lock")
    one = {"current": "secret", "password": ""}

    def full(self):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(Session, "commit", full)
        with pytest.raises(OSError, match="disk full"):
            client.put(f"{L}/shelves/{cid}/password", json=one)
    assert shelves.protected_hint is not False
    assert shelf_named(client, "comics")["locked"] and "Comic One" not in names(client)


def test_search_metadata_again_in_one_library(client, comics, monkeypatch):
    """#626: only the picked library's series are queued, one moved to it by hand too; never a locked one's."""
    import queue

    from app import activity
    from app.metadata import worker

    monkeypatch.setattr(worker, "_q", queue.Queue())
    monkeypatch.setattr(worker, "_pending", set())
    monkeypatch.setattr(worker, "status", {**worker.status, "current": None})
    logged = []
    url, cid, ids = "/api/metadata/search-again", shelf_named(client, "comics")["id"], names(client)
    moved = next(sid for title, sid in ids.items() if not title.startswith("Comic"))
    move(client, moved, cid)
    with SessionLocal() as db:
        before = db.get_one(Series, moved).match_status
        db.get_one(Series, moved).match_status = "failed"
        db.commit()
    monkeypatch.setattr(activity, "log", lambda kind, summary="", target=None, details=None: logged.append(details))
    try:
        # one source: a "match" job the scan may have queued for the new series doesn't stand in for it
        one = {"library": cid, "provider": "anilist"}
        assert client.post(url, json=one).json() == {"queued": 3, "waiting": 0}
        queued = {sid for kind, sid in worker._q.queue if kind == "search-again:anilist"}
        assert queued == {moved, ids["Comic One"], ids["Comic Two"]}
        assert logged == [{"count": 3, "provider": "anilist", "library": "comics"}]
        assert client.post(url, json={"library": 99999}).status_code == 404

        client.put(f"{L}/shelves/{cid}/password", json={"password": "secret"})
        client.post(f"{L}/shelves/{cid}/lock")
        assert client.post(url, json={"library": cid}).status_code == 403
        client.put(f"{L}/shelves/{cid}/password", json={"current": "secret", "password": ""})
        client.put("/api/plugins/libraries", json={"enabled": False})
        assert client.post(url, json={"library": cid}).status_code == 400  # not every library's series instead
    finally:
        with SessionLocal() as db:
            db.get_one(Series, moved).match_status = before
            db.commit()


@pytest.fixture
def searches(monkeypatch):
    """The metadata worker's queue with nothing taking from it, and the sources that are searched (no network):
    (worker, [source ids searched])."""
    import queue

    from app.metadata import service, worker

    monkeypatch.setattr(worker, "_q", queue.Queue())
    monkeypatch.setattr(worker, "_pending", set())
    monkeypatch.setattr(worker, "status", {**worker.status, "current": None})
    monkeypatch.setattr(service, "_down_until", {})
    searched: list[str] = []

    def search_as(pid):
        return lambda ctx, query, year=None: searched.append(pid) or []

    for p in service.plugins.providers():
        monkeypatch.setattr(p, "search", search_as(p.id))
    return worker, searched


def set_sources(client, shelf_id, sources):
    return client.patch(f"{L}/shelves/{shelf_id}", json={"metadata_sources": sources})


def test_search_again_asks_the_libraries_once(client, comics, searches):
    """Not for each series, matched or not: on a big library that took most of a minute."""
    from sqlalchemy import event

    from app.db import get_engine

    worker, _ = searches

    def queries(which, *ids):
        seen = []
        count = lambda *args: seen.append(args[2])
        worker.stop()
        event.listen(get_engine(), "before_cursor_execute", count)
        try:
            queued, *_ = worker.enqueue_search_again(None, [Series.id.in_(ids)], which)
        finally:
            event.remove(get_engine(), "before_cursor_execute", count)
        assert queued == len(ids)
        return len(seen)

    with SessionLocal() as db:
        rows = db.query(Series).filter(Series.missing_since.is_(None)).all()
        ids, before = [s.id for s in rows], {s.id: (s.match_status, s.metadata_source) for s in rows}
        for s in rows:
            s.match_status = "failed"
        db.commit()
    try:
        assert len(ids) > 4 and queries("all", *ids) == queries("all", ids[0])
        with SessionLocal() as db:
            for sid in ids:
                s = db.get_one(Series, sid)
                s.match_status, s.metadata_source = "auto", {"provider": "anilist", "id": str(sid)}
            db.commit()
        assert queries("missing", *ids) == queries("missing", ids[0])
    finally:
        worker.stop()
        with SessionLocal() as db:
            for sid, (status, source) in before.items():
                s = db.get_one(Series, sid)
                s.match_status, s.metadata_source = status, source
            db.commit()


def test_a_library_has_its_own_metadata_sources(client, comics, searches):
    from app.metadata import service

    worker, searched = searches
    cid, one = shelf_named(client, "comics")["id"], names(client)["Comic One"]
    every = [p["id"] for p in client.get("/api/providers").json()]
    assert shelf_named(client, "comics")["metadata_sources"] is None
    assert client.get(f"/api/series/{one}").json()["metadata_sources"] == every

    assert set_sources(client, cid, ["nope"]).status_code == 400
    assert set_sources(client, cid, ["mangaupdates"]).status_code == 200
    assert shelf_named(client, "comics")["metadata_sources"] == ["mangaupdates"]
    assert client.get(f"/api/series/{one}").json()["metadata_sources"] == ["mangaupdates"]
    with SessionLocal() as db:
        s = db.get_one(Series, one)
        s.match_status = "unmatched"
        assert service.auto_match(db, s) is False
        assert searched == ["mangaupdates"]
        assert service.auto_match(db, s, frozenset({"anilist"})) is None and searched == ["mangaupdates"]
        manga = db.query(Series).filter(Series.library_id != comics).first()
        assert manga is not None
        assert [p.id for p in service.ordered_providers(db, manga)] == every  # the other library's: as before
        db.rollback()

    # Search again leaves out the libraries that don't use the source; when that's all of them it says so
    url = "/api/metadata/search-again"
    assert client.post(url, json={"library": cid, "provider": "anilist"}).status_code == 400
    assert client.post(url, json={"library": cid, "provider": "mangaupdates"}).json()["queued"] == 2
    assert client.post(url, json={"provider": "anilist"}).status_code in (200, 400)
    assert one not in {sid for kind, sid in worker._q.queue if kind == "search-again:anilist"}

    assert set_sources(client, cid, "all").status_code == 200
    assert shelf_named(client, "comics")["metadata_sources"] is None
    # with the plugin off there are no libraries, so nothing is limited
    set_sources(client, cid, [])
    client.put("/api/plugins/libraries", json={"enabled": False})
    assert client.get(f"/api/series/{one}").json()["metadata_sources"] == every


def test_a_library_without_metadata_sources(client, comics, searches):
    """Its series aren't searched, and aren't something to fix in Needs attention."""
    from app.metadata import service

    worker, searched = searches
    cid, ids = shelf_named(client, "comics")["id"], names(client)
    one, two = ids["Comic One"], ids["Comic Two"]
    moved = next(sid for title, sid in ids.items() if not title.startswith("Comic"))

    def status(sid):
        with SessionLocal() as db:
            return db.get_one(Series, sid).match_status

    def set_status(sid, value):
        with SessionLocal() as db:
            db.get_one(Series, sid).match_status = value
            db.commit()

    before = status(moved)
    set_status(one, "failed")
    set_status(two, "manual")
    set_status(moved, "failed")
    try:
        assert set_sources(client, cid, []).status_code == 200
        assert (status(one), status(two), status(moved)) == ("unmatched", "manual", "failed")
        move(client, moved, cid)  # one moved there leaves the list too
        assert status(moved) == "unmatched"

        worker.clear()  # what the scan of the new folder queued before
        worker.enqueue_unmatched()
        assert not {one, moved} & {sid for _, sid in worker._q.queue}
        worker._handle("match", one)  # queued before the sources were taken away
        assert status(one) == "unmatched" and searched == []
        assert client.post(f"/api/series/{one}/auto-match").status_code == 400
        with SessionLocal() as db:  # nor the other sources for one matched by hand
            s = db.get_one(Series, two)
            assert service.look_up_others(db, s, {"title_romaji": "Comic Two"}, "anilist", "1") == {}
            assert service.fetch_editions(db, s, "1") is None
        assert searched == []

        worker.clear()
        set_sources(client, cid, ["anilist"])  # queued right away, not only after the next scan
        assert {one, moved} <= {sid for _, sid in worker._q.queue}
        set_sources(client, cid, [])
        worker.clear()
        move(client, moved, 0)  # back to a library with sources
        queued = {sid for _, sid in worker._q.queue}
        assert moved in queued and one not in queued

        # the only source picked is switched off: as good as none
        set_status(one, "failed")
        client.put("/api/plugins/mangabaka", json={"enabled": False})
        try:
            assert set_sources(client, cid, ["mangabaka"]).status_code == 200
            assert status(one) == "unmatched"
        finally:
            client.put("/api/plugins/mangabaka", json={"enabled": True})
    finally:
        set_status(moved, before)


@pytest.mark.parametrize("confident", [True, False])
@pytest.mark.parametrize("was", ["unmatched", "failed"])
def test_sources_taken_away_during_a_search(client, comics, searches, monkeypatch, confident, was):
    """The answer that comes in afterwards isn't written, neither a match nor "failed"."""
    from app.metadata import service
    from app.plugins import Candidate

    cid, one = shelf_named(client, "comics")["id"], names(client)["Comic One"]
    with SessionLocal() as db:
        db.get_one(Series, one).match_status = was
        db.commit()

    def search(ctx, query, year=None):
        assert set_sources(client, cid, []).status_code == 200
        title = "Comic One" if confident else "Something Else"
        return [Candidate(provider_id="1", title=title, data={"title_english": title})]

    anilist = service.provider("anilist")
    assert anilist is not None
    monkeypatch.setattr(anilist, "search", search)
    with SessionLocal() as db:
        s = db.get_one(Series, one)
        assert service.auto_match(db, s, frozenset({"anilist"})) is None
        db.commit()
    with SessionLocal() as db:
        s = db.get_one(Series, one)
        assert s.match_status == "unmatched" and s.metadata_source is None and s.title_english is None


def set_order(client, shelf_id, order):
    return client.patch(f"{L}/shelves/{shelf_id}", json={"metadata_order": order})


def order_of(client, sid):
    return client.get(f"/api/series/{sid}").json()["metadata_sources"]


@pytest.fixture
def general_order(client):
    """Sets the order of Settings → Metadata; the default one is back afterwards."""
    yield lambda *order: client.put("/api/settings", json={"metadata_order": list(order)})
    client.put("/api/settings", json={"metadata_order": []})


def test_a_library_has_its_own_order(client, comics, searches, general_order):
    """#650: each series is searched in its library's order; without one that's the order of Settings → Metadata."""
    from app.metadata import service

    _, searched = searches
    cid, ids = shelf_named(client, "comics")["id"], names(client)
    one, manga = ids["Comic One"], next(sid for title, sid in ids.items() if not title.startswith("Comic"))
    general_order("mangabaka", "anilist", "mangaupdates")
    assert shelf_named(client, "comics")["metadata_order"] is None
    assert order_of(client, one) == order_of(client, manga) == ["mangabaka", "anilist", "mangaupdates"]

    for bad in ([], ["nope"], ["anilist", "nope"]):
        assert set_order(client, cid, bad).status_code == 400
    own = ["mangaupdates", "anilist", "mangabaka"]
    assert set_order(client, cid, own).status_code == 200
    shelf = shelf_named(client, "comics")
    assert shelf["metadata_order"] == own and shelf["metadata_sources"] is None  # still all of them, new ones too

    def searched_for(sid):
        searched.clear()
        with SessionLocal() as db:
            s = db.get_one(Series, sid)
            s.match_status = "unmatched"
            assert service.auto_match(db, s) is False
            db.rollback()
        return searched

    assert searched_for(one) == own
    assert searched_for(manga) == ["mangabaka", "anilist", "mangaupdates"]
    general_order("anilist", "mangabaka", "mangaupdates")  # the library's own doesn't follow it any more
    assert order_of(client, one) == own and order_of(client, manga)[0] == "anilist"

    move(client, manga, cid)  # the library it shows in counts, from the next search on
    try:
        assert searched_for(manga) == own
    finally:
        move(client, manga, 0)

    entries = client.get("/api/plugins/activity-log/api/entries").json()["entries"]
    changed = next(e["details"] for e in entries if e["kind"] == "library.changed")
    assert changed == {"metadata_order": {"old": "general_order", "new": "MangaUpdates, AniList, MangaBaka"}}
    assert set_order(client, cid, "general").status_code == 200
    assert shelf_named(client, "comics")["metadata_order"] is None
    assert order_of(client, one) == ["anilist", "mangabaka", "mangaupdates"]


def test_sources_picked_before_keep_the_general_order(client, comics, general_order):
    """metadata_sources is in the order they were ticked: that isn't an order of the library's."""
    cid, one = shelf_named(client, "comics")["id"], names(client)["Comic One"]
    set_sources(client, cid, ["mangabaka", "anilist"])
    assert order_of(client, one) == ["anilist", "mangabaka"]
    general_order("mangabaka")
    assert order_of(client, one) == ["mangabaka", "anilist"]


def test_sources_that_arent_used_keep_their_place(client, comics, general_order):
    cid, one = shelf_named(client, "comics")["id"], names(client)["Comic One"]

    def saved():
        return shelf_named(client, "comics")["metadata_order"]

    # unticked: the others change places around it
    general_order("anilist", "mangabaka", "mangaupdates")
    set_sources(client, cid, ["anilist", "mangaupdates"])
    set_order(client, cid, ["mangaupdates", "anilist"])
    assert saved() == ["mangaupdates", "mangabaka", "anilist"]
    assert order_of(client, one) == ["mangaupdates", "anilist"]

    def logged():
        entries = client.get("/api/plugins/activity-log/api/entries").json()["entries"]
        return next(e["details"] for e in entries if e["kind"] == "library.changed")

    assert logged() == {"metadata_order": {"old": "general_order", "new": "MangaUpdates, AniList"}}  # the used ones
    set_sources(client, cid, "all")
    assert list(logged()) == ["metadata_sources"]  # ticking one isn't a new order
    assert order_of(client, one) == ["mangaupdates", "mangabaka", "anilist"]

    # switched off
    client.put("/api/plugins/mangabaka", json={"enabled": False})
    try:
        set_order(client, cid, ["anilist", "mangaupdates"])
        assert order_of(client, one) == ["anilist", "mangaupdates"]
    finally:
        client.put("/api/plugins/mangabaka", json={"enabled": True})
    assert order_of(client, one) == ["anilist", "mangabaka", "mangaupdates"]

    # uninstalled: "gone" isn't there now; installed since: MangaUpdates isn't in the order, so it goes last
    with SessionLocal() as db:
        db.get_one(Shelf, cid).metadata_order = ["mangabaka", "gone", "anilist"]
        db.commit()
    assert order_of(client, one) == ["mangabaka", "anilist", "mangaupdates"]
    set_order(client, cid, ["mangaupdates", "mangabaka", "anilist"])
    assert saved() == ["mangaupdates", "gone", "mangabaka", "anilist"]


def test_a_librarys_fallback_and_its_main_source_again(client, comics, searches, monkeypatch):
    """The fallback stands in while the library's main source finds nothing or is down; after that one was down
    it's tried again."""
    from app.metadata import http, service
    from app.plugins import Candidate

    cid, one = shelf_named(client, "comics")["id"], names(client)["Comic One"]
    set_sources(client, cid, ["anilist", "mangabaka"])
    set_order(client, cid, ["mangabaka", "anilist"])

    def source(pid):
        found = service.provider(pid)
        assert found is not None
        return found

    def finds(ctx, query, year=None):
        return [Candidate(provider_id="1", title="Comic One", data={"title_english": "Comic One"})]

    def down(ctx, query, year=None):
        raise http.ProviderError("down")

    monkeypatch.setattr(source("anilist"), "search", finds)
    with SessionLocal() as db:
        s = db.get_one(Series, one)
        s.match_status = "unmatched"
        assert service.auto_match(db, s) is True  # MangaBaka found nothing
        assert s.metadata_source == {"provider": "anilist", "id": "1"}

        monkeypatch.setattr(source("mangabaka"), "search", down)
        s.match_status = "unmatched"
        assert service.auto_match(db, s) is True
        assert s.metadata_source == {"provider": "anilist", "id": "1", "retry_primary": True}

        monkeypatch.setattr(source("mangabaka"), "search", finds)
        assert service.upgrade_to_primary(db, s) is True
        assert s.metadata_source == {"provider": "mangabaka", "id": "1"}
        db.rollback()


def test_metadata_order_hook(client, comics, monkeypatch, caplog):
    """A plugin's order: ids that aren't there do nothing, the ones left out follow; a wrong answer is left out."""
    from app.plugins import manager

    one = names(client)["Comic One"]
    general = order_of(client, one)
    libraries = manager.get("libraries")
    assert libraries is not None
    monkeypatch.setattr(libraries, "metadata_order", lambda ctx, series: ["nope", general[-1]])
    assert order_of(client, one) == [general[-1], *general[:-1]]
    monkeypatch.setattr(libraries, "metadata_order", lambda ctx, series: "anilist")
    assert order_of(client, one) == general and "metadata_order gave" in caplog.text


def test_metadata_sources_hook(client, comics, monkeypatch, caplog):
    """A plugin's wrong answer is left out; ctx.auto_match says when a series isn't looked up anywhere."""
    from app.plugins import Context, manager

    one = names(client)["Comic One"]
    every = client.get(f"/api/series/{one}").json()["metadata_sources"]
    libraries = manager.get("libraries")
    assert libraries is not None and every
    for wrong in (True, "mangaupdates", [1]):
        caplog.clear()
        monkeypatch.setattr(libraries, "metadata_sources", lambda ctx, series, wrong=wrong: wrong)
        assert client.get(f"/api/series/{one}").json()["metadata_sources"] == every
        assert "metadata_sources gave" in caplog.text
    monkeypatch.setattr(libraries, "metadata_sources", lambda ctx, series: [])
    with SessionLocal() as db:
        s = db.get_one(Series, one)
        s.match_status = "unmatched"
        with pytest.raises(ValueError, match="No metadata source"):
            Context(libraries, db).auto_match(s)
        db.rollback()


def test_a_wrong_clear_library_password_isnt_logged(client, caplog):
    with SessionLocal() as db:
        shelves.clear_from_env(db, "my-real-password")
    assert "no library" in caplog.text and "my-real-password" not in caplog.text
