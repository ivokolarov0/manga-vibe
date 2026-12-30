"""Scanner, archive reading and API smoke tests."""

import shutil
import time
from pathlib import Path

from tests.conftest import TMP, connections_in_use


def series_by_name(client):
    return {s["title"]: s for s in client.get("/api/series").json()["items"]}


def test_health(client):
    assert client.get("/api/health").json() == {"ok": True}
    assert (TMP / "data" / "mangavibe.db").exists()
    assert (TMP / "data" / "covers").is_dir()


def test_series_found_and_junk_ignored(client):
    names = series_by_name(client)
    assert set(names) == {"Hana to Akuma", "Series B", "Broken"}  # "Empty" is not a series


def test_book_order_and_revisions(client):
    sid = series_by_name(client)["Hana to Akuma"]["id"]
    books = client.get(f"/api/series/{sid}/books").json()
    assert [b["label"] for b in books] == ["Vol 1 Ch 1", "Vol 1 Ch 3", "Ch 52", "Hana_to_Akuma_Omake"]
    assert books[1]["revision"] == 2
    all_books = client.get(f"/api/series/{sid}/books?all=1").json()
    hidden = [b["file_name"] for b in all_books if b["hidden"]]
    assert hidden == ["Hana_to_Akuma_v01_ch03_[OT].zip"]


def test_list_view_details(client):
    names = series_by_name(client)
    # the last book in reading order, skipping the unnumbered one (the omake) after it
    assert names["Hana to Akuma"]["latest"] == "Ch 52"
    assert names["Series B"]["latest"] == "Ch 5"
    assert all(isinstance(s["updated_at"], int) and abs(s["updated_at"] - time.time()) < 86400 for s in names.values())


def test_image_folder_book(client):
    sid = series_by_name(client)["Series B"]["id"]
    books = client.get(f"/api/series/{sid}/books").json()
    assert len(books) == 1  # @eaDir ignored
    assert books[0]["format"] == "folder" and books[0]["label"] == "Ch 5"
    assert books[0]["page_count"] == 3


def test_broken_file_reported(client):
    sid = series_by_name(client)["Broken"]["id"]
    books = client.get(f"/api/series/{sid}/books").json()
    assert books[0]["error"]


def test_pages_and_resize(client):
    sid = series_by_name(client)["Hana to Akuma"]["id"]
    book = client.get(f"/api/series/{sid}/books").json()[0]
    assert book["page_count"] == 10  # __MACOSX / Thumbs.db not counted
    r = client.get(f"/api/books/{book['id']}/pages/0")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert "immutable" in r.headers["cache-control"]
    r2 = client.get(f"/api/books/{book['id']}/pages/0", headers={"If-None-Match": r.headers["etag"]})
    assert r2.status_code == 304
    small = client.get(f"/api/books/{book['id']}/pages/1?w=200")
    assert small.headers["content-type"] == "image/webp"
    assert client.get(f"/api/books/{book['id']}/pages/99").status_code == 404
    assert client.get(f"/api/books/{book['id']}/thumbnail").status_code == 200
    assert client.get(f"/api/series/{sid}/poster").status_code == 200


def test_text_is_gzipped_but_pages_are_not(client):
    gz = {"Accept-Encoding": "gzip"}
    for url in ("/static/js/app.js", "/static/css/base.css", "/"):
        r = client.get(url, headers=gz)
        assert r.status_code == 200 and r.headers.get("content-encoding") == "gzip", url
    sid = series_by_name(client)["Hana to Akuma"]["id"]
    book = client.get(f"/api/series/{sid}/books").json()[0]
    page = client.get(f"/api/books/{book['id']}/pages/0", headers=gz)
    assert page.status_code == 200 and "content-encoding" not in page.headers


def test_files_are_sent_without_holding_a_database_connection(client):
    """Thumbnails and posters used to keep their request's database connection until the file was
    sent: a library page of thumbnails to a slow phone took all 60 and the site froze."""
    import anyio
    from app.plugins import manager as plugins

    sid = series_by_name(client)["Hana to Akuma"]["id"]
    book = client.get(f"/api/series/{sid}/books").json()[0]
    # the count is of every connection: plugins' background work from earlier tests (e.g. Reading stats
    # hearing pages read) must be done first
    plugins.wait_idle()
    held = []

    async def get(path):
        scope = {
            "type": "http",
            "method": "GET",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [],
            "http_version": "1.1",
            "scheme": "http",
            "server": ("test", 80),
            "client": ("test", 1),
            "root_path": "",
        }
        sent = anyio.Event()
        asked = []

        async def receive():  # the request, then (once the file is sent) the client goes away
            if not asked:
                asked.append(1)
                return {"type": "http.request", "body": b"", "more_body": False}
            await sent.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body":
                held.append(connections_in_use())
                if not message.get("more_body"):
                    sent.set()

        with anyio.fail_after(20):
            await client.app(scope, receive, send)

    for path in (f"/api/books/{book['id']}/thumbnail", f"/api/series/{sid}/poster"):
        held.clear()
        anyio.run(get, path)
        assert held and max(held) == 0, path


def test_waiting_pages_dont_freeze_the_app(client):
    """Pages waiting their turn to be resized used to hold a database connection each (15 ran the
    pool dry), and then one of the server's 40 worker threads each: either way every other request
    waited, and the site froze. More than 40 pages wait here, holding neither."""
    import threading
    from app import images
    from app.api.books import PAGE_THREADS

    sid = series_by_name(client)["Hana to Akuma"]["id"]
    book = client.get(f"/api/series/{sid}/books").json()[0]
    count = 50
    for _ in range(2):
        images._resize_slots.acquire()  # the resizer is busy: page requests queue up
    statuses, threads = [], []
    try:
        threads = [
            threading.Thread(
                target=lambda w=w: statuses.append(client.get(f"/api/books/{book['id']}/pages/2?w={w}").status_code)
            )
            for w in range(300, 300 + count)
        ]
        for t in threads:
            t.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:  # until every request is in line for the page threads
            st = PAGE_THREADS.statistics()
            if st.borrowed_tokens + st.tasks_waiting == count:
                break
            time.sleep(0.05)
        st = PAGE_THREADS.statistics()
        assert st.borrowed_tokens + st.tasks_waiting == count
        assert connections_in_use() <= 1  # waiting pages hold no database connection
        t0 = time.monotonic()
        assert client.get("/api/series").status_code == 200
        assert time.monotonic() - t0 < 5
    finally:
        for _ in range(2):
            images._resize_slots.release()
        for t in threads:
            t.join(60)
    assert statuses == [200] * count


def test_small_pictures_leave_room_for_the_page_being_read(client, monkeypatch):
    """All pages (the series page) asks for every page as a small picture: the reader's page doesn't wait for them."""
    import threading
    from app.api import books

    sid = series_by_name(client)["Hana to Akuma"]["id"]
    book = client.get(f"/api/series/{sid}/books").json()[0]
    url, count = f"/api/books/{book['id']}/pages", 8
    go, make = threading.Event(), books._page_bytes

    def slow(*args):
        if args[5] == books.SMALL_WIDTH:
            assert go.wait(30)
        return make(*args)

    monkeypatch.setattr(books, "_page_bytes", slow)
    statuses = []
    threads = [
        threading.Thread(target=lambda n=n: statuses.append(client.get(f"{url}/{n}?w=200").status_code))
        for n in range(count)
    ]
    try:
        for t in threads:
            t.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:  # until all of them are being made or in line
            st = books.SMALL_PICTURES.statistics()
            if st.borrowed_tokens + st.tasks_waiting == count:
                break
            time.sleep(0.05)
        t0 = time.monotonic()
        assert client.get(f"{url}/2?w=640").status_code == 200
        assert time.monotonic() - t0 < 10 and not statuses
    finally:
        go.set()
        for t in threads:
            t.join(60)
    assert statuses == [200] * count


def test_progress_and_continue_reading(client):
    sid = series_by_name(client)["Hana to Akuma"]["id"]
    books = client.get(f"/api/series/{sid}/books").json()
    first = books[0]
    client.put(f"/api/books/{first['id']}/progress", json={"page": 4})
    cont = client.get("/api/continue-reading").json()
    assert cont[0]["id"] == sid and cont[0]["continue"] == {
        "book_id": first["id"],
        "page": 4,
        "label": "Vol 1 Ch 1",
        "page_count": 10,
    }
    assert series_by_name(client)["Hana to Akuma"]["reading_status"] == "reading"

    r = client.put(f"/api/books/{first['id']}/progress", json={"page": 9}).json()
    assert r["completed"] is True  # last page reached
    info = client.get(f"/api/books/{first['id']}").json()
    assert info["next"]["id"] == books[1]["id"]
    assert client.get(f"/api/series/{sid}").json()["continue"]["book_id"] == books[1]["id"]

    client.post(f"/api/series/{sid}/mark-read")
    assert series_by_name(client)["Hana to Akuma"]["reading_status"] == "completed"
    client.post(f"/api/series/{sid}/mark-unread")
    assert series_by_name(client)["Hana to Akuma"]["unread_count"] == 4


def test_incremental_rescan_and_missing(client):
    from app.scanner import walker

    hana = TMP / "manga" / "Hana to Akuma"
    moved = TMP / "moved.zip"
    shutil.move(hana / "[KnO]Hana_to_Akuma52.zip", moved)
    walker.scan_all()
    sid = series_by_name(client)["Hana to Akuma"]["id"]
    assert "Ch 52" not in [b["label"] for b in client.get(f"/api/series/{sid}/books").json()]
    shutil.move(moved, hana / "[KnO]Hana_to_Akuma52.zip")
    walker.scan_all()
    assert "Ch 52" in [b["label"] for b in client.get(f"/api/series/{sid}/books").json()]


def test_long_missing_books_and_series_leave_no_files(client):
    """After 30 days missing a book or series is deleted, and its thumbnails, poster and cached
    pages in /data go with it (they used to stay forever)."""
    from datetime import timedelta
    from app import config
    from app.db import SessionLocal
    from app.models import Book, Series
    from app.scanner import walker
    from tests.conftest import make_zip

    folder = TMP / "manga" / "Purge Me"
    make_zip(folder / "Purge Me v01.zip")
    make_zip(folder / "Purge Me v02.zip")
    walker.scan_all()
    sid = series_by_name(client)["Purge Me"]["id"]
    books = {b["file_name"]: b["id"] for b in client.get(f"/api/series/{sid}/books").json()}
    v1, v2 = books["Purge Me v01.zip"], books["Purge Me v02.zip"]
    assert client.get(f"/api/books/{v2}/pages/0?w=200").status_code == 200  # a cached page
    poster = config.COVERS_DIR / f"{sid}.jpg"
    poster.write_bytes(b"poster")
    thumb = lambda b: config.THUMBS_DIR / f"{b}.webp"
    assert thumb(v1).exists() and thumb(v2).exists() and (config.PAGES_DIR / str(v2)).exists()

    def age(model, ids):
        with SessionLocal() as db:
            for row in db.query(model).filter(model.id.in_(ids)):
                row.missing_since = walker.now() - timedelta(days=walker.KEEP_MISSING_DAYS + 1)
            db.commit()

    (folder / "Purge Me v02.zip").unlink()
    walker.scan_all()  # missing since now: kept for 30 days
    assert thumb(v2).exists()
    age(Book, [v2])
    walker.scan_all()
    assert not thumb(v2).exists() and not (config.PAGES_DIR / str(v2)).exists()
    assert thumb(v1).exists() and poster.exists()  # the series and its other book stay

    shutil.rmtree(folder)
    walker.scan_all()
    age(Series, [sid])
    walker.scan_all()
    with SessionLocal() as db:
        assert db.get(Series, sid) is None
    assert not poster.exists() and not thumb(v1).exists()


def test_path_safety(client):
    from fastapi import HTTPException

    from app.api.common import ensure_inside_library
    from app.db import SessionLocal

    with SessionLocal() as db:
        try:
            ensure_inside_library(db, str(TMP / "manga" / ".." / "data" / "mangavibe.db"))
            raise AssertionError("should refuse")
        except HTTPException as e:
            assert e.status_code == 403


def test_overlay_look_settings(client):
    s = client.get("/api/settings").json()
    assert s["overlay_opacity"] == 100 and s["overlay_outline"] == "off"
    client.put("/api/settings", json={"overlay_opacity": 25, "overlay_outline": "thick"})
    s = client.get("/api/settings").json()
    assert s["overlay_opacity"] == 25 and s["overlay_outline"] == "thick"


def test_page_look_settings(client):
    s = client.get("/api/settings").json()
    assert (s["reader_brightness"], s["reader_contrast"], s["reader_colors"]) == (100, 100, "normal")
    client.put("/api/settings", json={"reader_brightness": 70, "reader_contrast": 125, "reader_colors": "dark-warm"})
    s = client.get("/api/settings").json()
    assert (s["reader_brightness"], s["reader_contrast"], s["reader_colors"]) == (70, 125, "dark-warm")
    client.put("/api/settings", json={"reader_brightness": 100, "reader_contrast": 100, "reader_colors": "normal"})


def test_library_grid_settings(client):
    from app.db import SessionLocal, set_setting

    s = client.get("/api/settings").json()
    assert (s["library_page_size"], s["grid_columns"], s["page_width"]) == (80, "auto", "contained")
    assert (s["page_width_series"], s["card_width"]) == (False, "auto")
    # sizes no longer offered (saved before 40 / 80 / 120) show as the next one up
    for saved, shown in [(30, 40), (60, 80), (120, 120), (200, 120), ("junk", 80)]:
        with SessionLocal() as db:
            set_setting(db, "library_page_size", saved)
            db.commit()
        assert client.get("/api/settings").json()["library_page_size"] == shown
    client.put("/api/settings", json={"grid_columns": 6})
    assert client.get("/api/settings").json()["grid_columns"] == 6
    client.put("/api/settings", json={"page_width": "full"})
    assert client.get("/api/settings").json()["page_width"] == "full"
    client.put("/api/settings", json={"page_width_series": True, "card_width": 200})
    s = client.get("/api/settings").json()
    assert (s["page_width_series"], s["card_width"]) == (True, 200)
    client.put(
        "/api/settings",
        json={
            "library_page_size": 80,
            "grid_columns": "auto",
            "page_width": "contained",
            "page_width_series": False,
            "card_width": "auto",
        },
    )


def test_settings(client):
    assert client.get("/api/settings").json()["reader_mode"] == "paged"
    client.put("/api/settings", json={"reader_mode": "vertical", "bogus": 1})
    s = client.get("/api/settings").json()
    assert s["reader_mode"] == "vertical" and "bogus" not in s
    assert s["reader_autohide"] == 5
    client.put("/api/settings", json={"reader_autohide": 0})
    assert client.get("/api/settings").json()["reader_autohide"] == 0
    # half seconds (#253): kept as they are, not rounded
    client.put("/api/settings", json={"reader_autohide": 0.5})
    assert client.get("/api/settings").json()["reader_autohide"] == 0.5
    # too short, too long, not a number: refused, the saved time stays
    for bad in (0.01, -1, 4000, "abc", True, None):
        assert client.put("/api/settings", json={"reader_autohide": bad}).status_code == 400
    assert client.get("/api/settings").json()["reader_autohide"] == 0.5
    assert s["reader_top_bar"] == "hide"
    client.put("/api/settings", json={"reader_top_bar": "room"})
    assert client.get("/api/settings").json()["reader_top_bar"] == "room"
    assert s["reader_drawer_side"] == "right"
    client.put("/api/settings", json={"reader_drawer_side": "left"})
    assert client.get("/api/settings").json()["reader_drawer_side"] == "left"
    assert s["reader_tap_layout"] == "default" and "reader_tap_invert" not in s
    client.put("/api/settings", json={"reader_tap_layout": "one-handed"})
    s = client.get("/api/settings").json()
    assert s["reader_tap_layout"] == "one-handed"
    # the progress line (#363): bottom at first, any edge or hidden; anything else is refused
    assert s["reader_progress"] == "bottom"
    for where in ("top", "left", "right", "hidden"):
        assert client.put("/api/settings", json={"reader_progress": where}).status_code == 200
        assert client.get("/api/settings").json()["reader_progress"] == where
    for bad in ("middle", "", None, 1):
        assert client.put("/api/settings", json={"reader_progress": bad}).status_code == 400
    assert client.get("/api/settings").json()["reader_progress"] == "hidden"
    assert s["reader_volume_keys"] is True
    client.put("/api/settings", json={"reader_volume_keys": False})
    assert client.get("/api/settings").json()["reader_volume_keys"] is False


def test_settings_autohide_saved_before():
    """Values saved before the check (#253) come back as the reader uses them: never, or in range."""
    from app.api.system import _autohide

    assert [_autohide(v) for v in (-1, "abc", None, True, 0.01, 4000, "3", 2.5, 8)] == [
        0,
        0,
        0,
        0,
        0.5,
        3600,
        3,
        2.5,
        8,
    ]


def test_example_plugin(client):
    from app.plugins import manager
    from app.scanner import walker

    plugin_dir = TMP / "data" / "plugins"
    shutil.copy(Path(__file__).parent.parent / "examples" / "plugins" / "translation_groups.py", plugin_dir)
    (plugin_dir / "broken.py").write_text("raise RuntimeError('boom')")
    data = client.post("/api/plugins/reload").json()
    ids = [p["id"] for p in data["plugins"]]
    # the built-in ones first (more come as the app becomes plugins, #202), then the owner's
    assert {"accounts", "anilist", "libraries", "mangaupdates", "optimize", "offline-reading"} <= set(ids)
    assert ids[-1] == "translation-groups" and all(p["builtin"] for p in data["plugins"][:-1])
    assert "broken.py" in data["errors"]  # a broken plugin is reported, app keeps working

    (TMP / "manga" / "Hana to Akuma" / "series.json").write_text('{"chapters": {"Hana_to_Akuma_Omake.zip": 7}}')
    time.sleep(0.01)
    (TMP / "manga" / "Hana to Akuma" / "Hana_to_Akuma_Omake.zip").touch()  # force re-read
    walker.scan_all()
    sid = series_by_name(client)["Hana to Akuma"]["id"]
    s = client.get(f"/api/series/{sid}").json()
    assert {"label": "Translation groups", "value": "KnO, OT"}.items() <= s["plugin_fields"][0].items()
    msg = client.post(f"/api/series/{sid}/actions/translation-groups/gaps").json()["message"]
    assert "7 -> 52" in msg
    labels = [b["label"] for b in client.get(f"/api/series/{sid}/books").json()]
    assert labels == ["Vol 1 Ch 1", "Vol 1 Ch 3", "Ch 7", "Ch 52"]  # series.json fixed the extra
    manager.disabled.add("translation-groups")
    assert client.get(f"/api/series/{sid}").json()["actions"] == []
    manager.disabled.discard("translation-groups")  # not clear(): Accounts starts off and stays off


def test_mark_unread_forgets_book(client):
    sid = series_by_name(client)["Hana to Akuma"]["id"]
    books = client.get(f"/api/series/{sid}/books").json()
    client.put(f"/api/books/{books[0]['id']}/progress", json={"page": 3})
    last = books[-1]["id"]
    client.put(f"/api/books/{last}/progress", json={"page": 5, "completed": True})
    client.put(f"/api/books/{last}/progress", json={"page": 0, "completed": False})  # "Unread" button
    cont = client.get(f"/api/series/{sid}").json()["continue"]
    assert cont["book_id"] == books[0]["id"] and cont["page"] == 3
    client.post(f"/api/series/{sid}/mark-unread")


def test_mark_unread_removes_from_continue(client):
    sid = series_by_name(client)["Hana to Akuma"]["id"]
    books = client.get(f"/api/series/{sid}/books").json()
    client.put(f"/api/books/{books[0]['id']}/progress", json={"page": 3})
    assert sid in [c["id"] for c in client.get("/api/continue-reading").json()]
    client.post(f"/api/series/{sid}/mark-unread")  # "Mark all unread"
    assert sid not in [c["id"] for c in client.get("/api/continue-reading").json()]

    # unreading the only started book one by one also drops the series
    client.put(f"/api/books/{books[1]['id']}/progress", json={"page": 2})
    assert sid in [c["id"] for c in client.get("/api/continue-reading").json()]
    client.put(f"/api/books/{books[1]['id']}/progress", json={"page": 0, "completed": False})
    assert sid not in [c["id"] for c in client.get("/api/continue-reading").json()]


def test_dropped_series_leaves_continue_but_keeps_progress(client):
    sid = series_by_name(client)["Hana to Akuma"]["id"]
    books = client.get(f"/api/series/{sid}/books").json()
    in_continue = lambda: sid in [c["id"] for c in client.get("/api/continue-reading").json()]
    try:
        client.put(f"/api/books/{books[0]['id']}/progress", json={"page": 3})
        assert in_continue()
        client.patch(f"/api/series/{sid}", json={"reading_status": "dropped"})
        assert not in_continue()
        cont = client.get(f"/api/series/{sid}").json()["continue"]
        assert cont["book_id"] == books[0]["id"] and cont["page"] == 3  # the progress is still there

        client.patch(f"/api/series/{sid}", json={"reading_status": "reading"})  # picked up again
        assert in_continue()
    finally:
        client.patch(f"/api/series/{sid}", json={"clear_reading_status": True})
        client.post(f"/api/series/{sid}/mark-unread")


def test_reading_a_dropped_series_makes_it_reading_again(client):
    sid = series_by_name(client)["Hana to Akuma"]["id"]
    books = client.get(f"/api/series/{sid}/books").json()
    status = lambda: client.get(f"/api/series/{sid}").json()["manual_reading_status"]
    try:
        client.put(f"/api/books/{books[0]['id']}/progress", json={"page": 3})
        client.patch(f"/api/series/{sid}", json={"reading_status": "dropped"})
        client.put(f"/api/books/{books[0]['id']}/progress", json={"page": 3})  # opened, no page turned
        client.put(f"/api/books/{books[1]['id']}/progress", json={"page": 0})  # another book opened
        last = books[1]["page_count"] - 1
        client.put(f"/api/books/{books[1]['id']}/progress", json={"page": last, "completed": True})  # marked read
        assert status() == "dropped"
        assert sid not in [c["id"] for c in client.get("/api/continue-reading").json()]

        client.put(f"/api/books/{books[0]['id']}/progress", json={"page": 4})  # reading on
        assert status() == "reading"
        assert sid in [c["id"] for c in client.get("/api/continue-reading").json()]
    finally:
        client.patch(f"/api/series/{sid}", json={"clear_reading_status": True})
        client.post(f"/api/series/{sid}/mark-unread")


def test_old_mangashelf_database_is_adopted(tmp_path, monkeypatch):
    import sqlite3

    from app import config, db

    old = tmp_path / "mangashelf.db"
    con = sqlite3.connect(old)
    con.execute("CREATE TABLE marker (x)")
    con.execute("INSERT INTO marker VALUES (42)")
    con.commit()
    con.close()
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "mangavibe.db")
    db._adopt_old_database()
    assert not old.exists() and (tmp_path / "mangavibe.db").exists()
    assert sqlite3.connect(tmp_path / "mangavibe.db").execute("SELECT x FROM marker").fetchone() == (42,)
    db._adopt_old_database()  # second start: nothing to do


def test_manual_chapter_range_reorders_and_survives_rescan(client):
    from app.scanner import walker
    from tests.conftest import make_zip

    folder = TMP / "manga" / "Odd Names"
    make_zip(folder / "Odd Names ch05.zip")
    make_zip(folder / "random_upload_final.zip")  # really chapters 10-18
    make_zip(folder / "Odd Names ch20.zip")
    walker.scan_all()
    sid = series_by_name(client)["Odd Names"]["id"]
    books = {b["file_name"]: b for b in client.get(f"/api/series/{sid}/books").json()}
    odd = books["random_upload_final.zip"]
    assert [b["label"] for b in client.get(f"/api/series/{sid}/books").json()][-1] == "random_upload_final"

    r = client.patch(f"/api/books/{odd['id']}", json={"chapter": 10, "chapter_end": 18})
    assert r.status_code == 200 and r.json()["label"] == "Ch 10-18" and r.json()["manual"]
    order = lambda: [b["label"] for b in client.get(f"/api/series/{sid}/books").json()]
    assert order() == ["Ch 5", "Ch 10-18", "Ch 20"]

    assert client.post(f"/api/series/{sid}/rescan").json() == {"removed": False, "books": 3, "errors": 0}
    walker.scan_all()
    assert order() == ["Ch 5", "Ch 10-18", "Ch 20"]  # kept after rescans

    assert client.patch(f"/api/books/{odd['id']}", json={"chapter": 18, "chapter_end": 10}).status_code == 400
    client.patch(f"/api/books/{odd['id']}", json={"hidden": True})
    assert order() == ["Ch 5", "Ch 20"]
    client.patch(f"/api/books/{odd['id']}", json={"reset": True})
    assert order()[-1] == "random_upload_final"
    import shutil

    shutil.rmtree(folder)
    walker.scan_all()


def test_several_files_changed_at_once(client, monkeypatch):
    """The Files tab's selection (#340): one request sets the volume of several files, marks them extra or
    hidden, or resets them; a value the file name already says isn't kept as the owner's own."""
    from app import activity
    from app.scanner import walker
    from tests.conftest import make_zip

    folder = TMP / "manga" / "Bulk Volume"
    for name in ("Bulk Volume ch01.zip", "Bulk Volume ch02.zip", "Bulk Volume v02 ch03.zip", "Bulk Volume ch04.zip"):
        make_zip(folder / name)
    walker.scan_all()
    sid = series_by_name(client)["Bulk Volume"]["id"]
    books = lambda: {b["file_name"]: b for b in client.get(f"/api/series/{sid}/books?all=true").json()}
    ids = {name[12:-4]: b["id"] for name, b in books().items()}  # "ch01" -> id
    logged = []
    monkeypatch.setattr(activity, "log", lambda kind, summary, **kw: logged.append((kind, summary, kw)))
    url = f"/api/series/{sid}/books"

    r = client.patch(url, json={"ids": [ids["ch01"], ids["ch02"], ids["v02 ch03"]], "volume": 2})
    assert r.status_code == 200 and r.json() == {"done": 3}
    now = books()
    labels = [now[f"Bulk Volume {k}.zip"]["label"] for k in ("ch01", "ch02", "v02 ch03")]
    assert labels == ["Vol 2 Ch 1", "Vol 2 Ch 2", "Vol 2 Ch 3"]
    # v02 ch03 already says volume 2: not an override of the owner's
    v02 = now["Bulk Volume v02 ch03.zip"]
    assert v02["override"]["volume"] is None and not v02["manual"]
    assert now["Bulk Volume ch01.zip"]["override"]["volume"] == 2
    assert now["Bulk Volume ch04.zip"]["override"]["volume"] is None
    assert logged == [
        ("books.changed", "Bulk Volume", {"target": ("series", sid), "details": {"count": 3, "volume": 2}})
    ]

    client.patch(url, json={"ids": [ids["ch01"], ids["ch02"]], "extra": True})
    assert all(books()[f"Bulk Volume {k}.zip"]["override"]["extra"] is True for k in ("ch01", "ch02"))
    client.patch(url, json={"ids": [ids["ch01"]], "extra": False})  # the file name says not extra
    assert books()["Bulk Volume ch01.zip"]["override"]["extra"] is None
    client.patch(url, json={"ids": [ids["ch04"]], "hidden": True})
    assert books()["Bulk Volume ch04.zip"]["hidden"] is True
    client.patch(url, json={"ids": [ids["ch01"], ids["ch02"]], "volume": None})  # back to the file names'
    assert books()["Bulk Volume ch01.zip"]["override"]["volume"] is None

    client.patch(url, json={"ids": list(ids.values()), "reset": True})
    assert not any(b["manual"] or b["hidden"] for b in books().values())

    assert client.patch(url, json={"ids": [], "volume": 1}).status_code == 400
    assert client.patch(url, json={"ids": [ids["ch01"]]}).status_code == 400  # nothing to change
    assert client.patch(url, json={"ids": [ids["ch01"]], "volume": -1}).status_code == 400
    for bad in ("NaN", "Infinity"):  # Python's json reads them; they'd break the order
        assert (
            client.patch(
                url,
                content=f'{{"ids": [{ids["ch01"]}], "volume": {bad}}}',
                headers={"content-type": "application/json"},
            ).status_code
            == 400
        )
    assert client.patch(url, json={"ids": [ids["ch01"]], "reset": True, "volume": 1}).status_code == 400
    other = next(
        b
        for s in client.get("/api/series").json()["items"]
        if s["id"] != sid
        for b in client.get(f"/api/series/{s['id']}/books").json()
    )
    assert client.patch(url, json={"ids": [ids["ch01"], other["id"]], "volume": 1}).status_code == 404
    shutil.rmtree(folder)
    walker.scan_all()


def test_rescan_single_series_picks_up_new_file(client):
    from tests.conftest import make_zip

    sid = series_by_name(client)["Hana to Akuma"]["id"]
    before = len(client.get(f"/api/series/{sid}/books").json())
    new = TMP / "manga" / "Hana to Akuma" / "Hana_to_Akuma99.zip"
    make_zip(new)
    assert client.post(f"/api/series/{sid}/rescan").json()["books"] >= before + 1
    assert "Ch 99" in [b["label"] for b in client.get(f"/api/series/{sid}/books").json()]
    new.unlink()
    client.post(f"/api/series/{sid}/rescan")


def test_rescan_deleted_series_removes_it(client):
    """Issue #9: rescanning a series whose folder was deleted hides it instead of a 404."""
    from app.scanner import walker
    from tests.conftest import make_zip

    folder = TMP / "manga" / "Gone Series"
    folder.mkdir()
    make_zip(folder / "Gone Series ch01.zip")
    walker.scan_all()
    sid = series_by_name(client)["Gone Series"]["id"]
    shutil.rmtree(folder)
    assert client.post(f"/api/series/{sid}/rescan").json()["removed"] is True
    assert "Gone Series" not in series_by_name(client)
    # the folder coming back brings the series back
    folder.mkdir()
    make_zip(folder / "Gone Series ch01.zip")
    walker.scan_all()
    assert series_by_name(client)["Gone Series"]["id"] == sid
    shutil.rmtree(folder)
    walker.scan_all()


def test_duplicate_groups_and_ignoring_rows(client):
    from app.scanner import walker
    from tests.conftest import make_zip

    folder = TMP / "manga" / "Dup Series"
    for name in (
        "[A] Dup Series ch01.zip",
        "[B] Dup Series ch01.zip",
        "[A] Dup Series ch02.zip",
        "[B] Dup Series ch02.zip",
        "Dup Series ch09.zip",
    ):
        make_zip(folder / name)
    walker.scan_all()
    att = client.get("/api/attention").json()
    groups = [d for d in att["duplicates"] if d["series"] == "Dup Series"]
    assert [g["label"] for g in groups] == ["Ch 1", "Ch 2"]  # one card per chapter
    assert [len(g["files"]) for g in groups] == [2, 2]
    assert {"thumbnail", "page_count", "file_size"} <= set(groups[0]["files"][0])
    assert groups[0]["cover"].startswith(f"/api/series/{groups[0]['series_id']}/poster?size=sm&v=")
    assert client.get(groups[0]["cover"]).status_code == 200
    gap = next(g for g in att["gaps"] if g["series"] == "Dup Series")
    before = att["count"]

    # ignore one duplicate group and the gap: they disappear from the lists and the badge
    assert client.post("/api/attention/ignore", json={"key": groups[0]["key"]}).json() == {"ok": True}
    client.post("/api/attention/ignore", json={"key": gap["key"]})
    att = client.get("/api/attention").json()
    assert [g["label"] for g in att["duplicates"] if g["series"] == "Dup Series"] == ["Ch 2"]
    assert not [g for g in att["gaps"] if g["series"] == "Dup Series"]
    assert att["count"] == before - 1 and att["ignored_counts"]["duplicates"] == 1
    shown = client.get("/api/attention?ignored=true").json()
    assert any(d["key"] == groups[0]["key"] and d["ignored"] for d in shown["duplicates"])

    client.post("/api/attention/ignore", json={"key": groups[0]["key"], "ignore": False})  # restore
    assert len([g for g in client.get("/api/attention").json()["duplicates"] if g["series"] == "Dup Series"]) == 2
    assert client.post("/api/attention/ignore", json={"key": "drop table;"}).status_code == 400
    import shutil

    shutil.rmtree(folder)
    walker.scan_all()


def test_attention_count_matches_full_lists(client):
    from app.scanner import walker
    from tests.conftest import make_zip

    folder = TMP / "manga" / "Count Series"
    for name in ("[A] Count Series ch01.zip", "[B] Count Series ch01.zip"):
        make_zip(folder / name)
    (folder / "broken.cbz").write_bytes(b"nope")
    walker.scan_all()
    full = client.get("/api/attention").json()["count"]
    assert client.get("/api/attention/count").json()["count"] == full
    dup = next(d for d in client.get("/api/attention").json()["duplicates"] if d["series"] == "Count Series")
    client.post("/api/attention/ignore", json={"key": dup["key"]})
    counted = client.get("/api/attention/count").json()["count"]
    assert counted == full - 1 == client.get("/api/attention").json()["count"]
    client.post("/api/attention/ignore", json={"key": dup["key"], "ignore": False})

    # rescanning one series doesn't change the last full scan's error count
    errors = walker.status["errors"]
    sid = series_by_name(client)["Count Series"]["id"]
    assert client.post(f"/api/series/{sid}/rescan").json()["errors"] == 1
    assert walker.status["errors"] == errors
    import shutil

    shutil.rmtree(folder)
    walker.scan_all()


def test_same_match_groups_link_through_any_id():
    from app.plugins.builtin.attention_lists import same_match_groups

    rows = [
        (1, {"anilist": "5"}),
        (2, {"anilist": "5", "mal": "9"}),
        (3, {"mal": "9", "mangabaka": "7"}),
        (4, {"anilist": "6"}),
        (5, {"mangadex": "x"}),
        (6, {"mangabaka": "7"}),
    ]
    [(key, ids, shared)] = same_match_groups(rows)
    assert key == "same:1-2-3-6" and ids == [1, 2, 3, 6]
    assert shared == [("anilist", "5"), ("mal", "9"), ("mangabaka", "7")]  # any site, the known ones first
    big = same_match_groups([(i, {"anilist": "1"}) for i in range(1000, 1030)])
    assert len(big[0][0]) <= 85  # long groups get a short key, which the ignore list accepts


def test_only_the_shared_ids_are_read(client):
    """The groups are the same as of every id; a series that isn't shown doesn't make one."""
    from app.db import SessionLocal
    from app.models import Series, SeriesExternalId
    from app.plugins.builtin.attention_lists import _shared_ids, same_match_groups

    with SessionLocal() as db:
        a, b, c = [s.id for s in db.query(Series).filter(Series.missing_since.is_(None)).limit(3)]
        db.query(SeriesExternalId).delete()  # never committed
        ids = [(a, "x", "1"), (b, "x", "1"), (b, "y", "2"), (c, "y", "2"), (a, "y", "1"), (a, "z", ""), (c, "z", "")]
        db.add_all(SeriesExternalId(series_id=sid, site=site, value=v) for sid, site, v in ids)
        db.flush()
        assert sorted(_shared_ids(db, [])) == [(a, {"x": "1"}), (b, {"x": "1", "y": "2"}), (c, {"y": "2"})]
        assert [g[1] for g in same_match_groups(_shared_ids(db, []))] == [[a, b, c]]
        assert [g[1] for g in same_match_groups(_shared_ids(db, [Series.id != b]))] == []
        db.rollback()


def test_same_match_attention_list(client):
    """Issue #96: two series matched to the same entry are listed together; they can be ignored."""
    from app.db import SessionLocal
    from app.models import Series

    by_name = series_by_name(client)
    a, b = by_name["Hana to Akuma"]["id"], by_name["Series B"]["id"]
    with SessionLocal() as db:
        db.get_one(Series, a).anilist_id = db.get_one(Series, b).anilist_id = 777
        db.commit()
    try:
        att = client.get("/api/attention").json()
        [g] = att["same"]
        assert g["key"] == f"same:{min(a, b)}-{max(a, b)}"
        assert g["shared"] == [{"site": "anilist", "id": "777"}]
        assert {m["series_id"] for m in g["members"]} == {a, b}
        assert {"folder", "library", "books"} <= set(g["members"][0])
        assert all(m["pages"] > 0 for m in g["members"])
        assert client.get("/api/attention/count").json()["count"] == att["count"]
        assert client.post("/api/attention/ignore", json={"key": g["key"]}).json() == {"ok": True}
        after = client.get("/api/attention").json()
        assert after["same"] == [] and after["count"] == att["count"] - 1
        assert client.get("/api/attention/count").json()["count"] == after["count"]
        client.post("/api/attention/ignore", json={"key": g["key"], "ignore": False})
    finally:
        with SessionLocal() as db:
            db.get_one(Series, a).anilist_id = db.get_one(Series, b).anilist_id = None
            db.commit()


def test_same_match_shows_the_first_page_of_each_series(client):
    """Whatever its poster is: both have the entry's cover once they're matched."""
    from app.db import SessionLocal
    from app.models import Series

    by_name = series_by_name(client)
    ids = [by_name["Hana to Akuma"]["id"], by_name["Series B"]["id"]]
    with SessionLocal() as db:
        for sid in ids:
            db.get_one(Series, sid).anilist_id = 777
        db.commit()
    try:
        [g] = client.get("/api/attention").json()["same"]
        for m in g["members"]:
            book = client.get(f"/api/series/{m['series_id']}/books").json()[0]
            assert m["first"]["book_id"] == book["id"]
            assert client.get(m["first"]["thumbnail"]).status_code == 200
    finally:
        with SessionLocal() as db:
            for sid in ids:
                db.get_one(Series, sid).anilist_id = None
            db.commit()


def test_same_match_entry_cover():
    from app.models import Series
    from app.plugins.builtin.attention_lists import Rows

    def series(sid: int, poster: str, item: str | None) -> Series:
        source = {"provider": "anilist", "id": item} if item else None
        return Series(id=sid, poster_source=poster, metadata_source=source)

    shared = [{"site": "anilist", "id": "5"}]
    own, other, entry = series(1, "upload", "5"), series(2, "provider", "6"), series(3, "provider", "5")
    # a poster from the entry they share
    poster = {"cover": "/api/series/3/poster?size=sm&v=0", "site_cover": None}
    assert Rows.entry_cover([own, other, entry], shared) == poster
    # the owner chose the poster: it says nothing about the match, so the site can be asked; never another entry's.
    # The entry is in the address: matched to another one, the browser asks again
    ask = {"cover": None, "site_cover": "/api/series/1/poster/preview?source=provider&v=anilist%3A5"}
    assert Rows.entry_cover([own, other], shared) == ask
    assert Rows.entry_cover([series(4, "first_page", None)], shared) == {"cover": None, "site_cover": None}


def test_same_match_first_page_of_a_text_book_without_a_reader(client, monkeypatch):
    from app.db import SessionLocal
    from app.models import Book
    from app.plugins import manager
    from app.plugins.builtin.attention_lists import Rows
    from app.scanner.archives import TEXT_BOOK

    sid = series_by_name(client)["Series B"]["id"]
    with SessionLocal() as db:
        assert Rows(db, []).first_pages([sid])[sid]["readable"]
        db.query(Book).filter(Book.series_id == sid).update({"format": TEXT_BOOK})  # never committed
        monkeypatch.setattr(manager, "reader_for", lambda _format: None)
        assert not Rows(db, []).first_pages([sid])[sid]["readable"]
        monkeypatch.setattr(manager, "reader_for", lambda _format: object())
        assert Rows(db, []).first_pages([sid])[sid]["readable"]
        db.rollback()


def test_tag_with_comma_filters(client):
    from app.db import SessionLocal
    from app.metadata import service
    from app.models import Series

    sid = (
        series_by_name(client)["Berserk"]["id"]
        if "Berserk" in series_by_name(client)
        else client.get("/api/series").json()["items"][0]["id"]
    )
    with SessionLocal() as db:
        service.set_tags(db, db.get_one(Series, sid), ["Dark, Gritty"], [])
        db.commit()
    ids = [s["id"] for s in client.get("/api/series", params={"genre": "Dark, Gritty"}).json()["items"]]
    assert ids == [sid]
    assert sid not in [s["id"] for s in client.get("/api/series", params={"exclude": "Dark, Gritty"}).json()["items"]]
    with SessionLocal() as db:
        service.set_tags(db, db.get_one(Series, sid), [], [])
        db.commit()


def test_scan_single_library_only_touches_that_library(client):
    """Issue #21: scanning one library folder leaves the other libraries alone."""
    from app.db import SessionLocal
    from app.models import Library, Series
    from app.scanner import walker
    from tests.conftest import make_zip

    other_root = TMP / "manga2"
    make_zip(other_root / "Other Series" / "Other_ch01.zip")
    while walker.status["running"]:
        time.sleep(0.01)
    other_id = client.post("/api/libraries", json={"root_path": str(other_root)}).json()["id"]
    while walker.status["running"]:  # adding a folder scans only that folder
        time.sleep(0.01)
    assert walker.status["library_id"] == other_id
    with SessionLocal() as db:
        main_id = db.query(Library).filter_by(root_path=str(TMP / "manga")).one().id

    new = TMP / "manga" / "Brand New"
    make_zip(new / "Brand_New_ch01.zip")
    try:
        assert client.post(f"/api/libraries/{other_id}/scan").json()["started"] is True
        while walker.status["running"]:
            time.sleep(0.01)
        assert walker.status["library_id"] == other_id
        assert "Brand New" not in series_by_name(client)  # other library not scanned
        assert "Other Series" in series_by_name(client)

        walker.scan_all(main_id)
        assert "Brand New" in series_by_name(client)
        with SessionLocal() as db:
            libs = {s.folder_name: s.library_id for s in db.query(Series)}
        assert libs["Brand New"] == main_id and libs["Other Series"] == other_id
        assert client.post("/api/libraries/9999/scan").status_code == 404
    finally:
        shutil.rmtree(new)
        walker.scan_all()
        client.delete(f"/api/libraries/{other_id}")


def test_numbering_is_stored_and_kept_current(client):
    from app.db import SessionLocal
    from app.models import Series
    from app.scanner import walker
    from tests.conftest import make_zip

    folder = TMP / "manga" / "Numbered Series"
    for name in ("Numbered Series ch01.zip", "Numbered Series ch02.zip", "Numbered Series ch05.zip"):
        make_zip(folder / name)
    walker.scan_all()
    sid = series_by_name(client)["Numbered Series"]["id"]

    def stored() -> dict:
        with SessionLocal() as db:
            numbering = db.get_one(Series, sid).numbering
        assert numbering is not None
        return numbering

    assert stored()["chapters"] == [[1, 2], [5, 5]]
    assert any(g["series_id"] == sid for g in client.get("/api/attention").json()["gaps"])
    # an owner's chapter range fills the gap: the stored numbering follows
    book = next(b for b in client.get(f"/api/series/{sid}/books").json() if b["chapter"] == 2)
    client.patch(f"/api/books/{book['id']}", json={"chapter": 2, "chapter_end": 4})
    assert stored()["chapters"] == [[1, 5]]
    assert not any(g["series_id"] == sid for g in client.get("/api/attention").json()["gaps"])
    # a collection marked complete by hand has no missing chapters to report
    book5 = next(b for b in client.get(f"/api/series/{sid}/books").json() if b["chapter"] == 5)
    client.patch(f"/api/books/{book5['id']}", json={"chapter": 9})
    assert any(g["series_id"] == sid for g in client.get("/api/attention").json()["gaps"])
    client.put(f"/api/series/{sid}/metadata", json={"collection_complete": True})
    assert not any(g["series_id"] == sid for g in client.get("/api/attention").json()["gaps"])
    client.put(f"/api/series/{sid}/metadata", json={"collection_complete": False})
    client.patch(f"/api/books/{book5['id']}", json={"chapter": 5})
    # a database from before the column: worked out on start
    with SessionLocal() as db:
        db.query(Series).filter(Series.id == sid).update({Series.numbering: None})
        db.commit()
        assert client.get(f"/api/series/{sid}").json()["collection"]["unit"] == "chapter"  # read before filling
        walker.fill_numbering(db)
    assert stored()["chapters"] == [[1, 5]]
    shutil.rmtree(folder)
    walker.scan_all()
