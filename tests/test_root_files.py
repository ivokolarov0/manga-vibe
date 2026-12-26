"""Book files directly in a library folder as series of their own, a library folder's option (#628)."""

import shutil
import time
from pathlib import Path

import pytest

from app.db import SessionLocal
from app.models import Book, Library, Series
from app.scanner import walker
from tests.conftest import TMP, make_zip, png

ROOT = TMP / "one-shots"
ONE, TWO = ROOT / "Some One-shot.cbz", ROOT / "Mob 100 v02.zip"


def wait_for_scan():
    deadline = time.monotonic() + 30
    while walker.status["running"] or walker.status["waiting"] or walker._lock.locked():
        assert time.monotonic() < deadline, "the scan didn't finish"
        time.sleep(0.02)


def switch(client, lib, on):
    assert client.patch(f"/api/libraries/{lib}", json={"root_files": on}).status_code == 200
    wait_for_scan()


def shown(lib):
    """{name: series id} of the folder's series that aren't hidden."""
    with SessionLocal() as db:
        rows = db.query(Series).filter(Series.library_id == lib, Series.missing_since.is_(None))
        return {s.folder_name: s.id for s in rows}


@pytest.fixture
def lib(client):
    """A library folder with a series folder, two book files and files that are never series. The option is off."""
    make_zip(ROOT / "Berserk" / "Berserk v01.cbz")
    make_zip(ONE)
    make_zip(TWO)
    make_zip(ROOT / ".hidden.cbz")
    (ROOT / "poster.png").write_bytes(png((1, 2, 3)))
    (ROOT / "series.json").write_text("{}")
    wait_for_scan()
    lib_id = client.post("/api/libraries", json={"root_path": str(ROOT)}).json()["id"]
    wait_for_scan()
    yield lib_id
    wait_for_scan()
    client.delete(f"/api/libraries/{lib_id}")
    shutil.rmtree(ROOT, ignore_errors=True)


@pytest.fixture
def on(client, lib):
    switch(client, lib, True)
    return lib


def test_off_by_default(client, lib):
    assert shown(lib).keys() == {"Berserk"}
    folder = next(f for f in client.get("/api/libraries").json() if f["id"] == lib)
    assert folder["root_files"] is False
    walker.scan_folder(lib, ONE)  # what the folder watcher does when the file changes
    assert shown(lib).keys() == {"Berserk"}


def test_on_and_off_again(client, lib):
    switch(client, lib, True)
    found = shown(lib)
    assert found.keys() == {"Berserk", "Some One-shot", "Mob 100 v02"}  # no image, hidden or other file
    sid = found["Some One-shot"]
    s = client.get(f"/api/series/{sid}").json()
    assert s["is_file"] is True and s["folder_path"] == str(ONE)
    assert client.get(f"/api/series/{found['Berserk']}").json()["is_file"] is False
    (book,) = client.get(f"/api/series/{sid}/books").json()
    assert client.get(f"/api/books/{book['id']}/pages/0").status_code == 200
    client.put(f"/api/books/{book['id']}/progress", json={"page": 1})

    switch(client, lib, False)
    assert shown(lib).keys() == {"Berserk"} and ONE.is_file() and TWO.is_file()
    switch(client, lib, True)
    assert shown(lib) == found  # the same series, with their progress
    assert client.get(f"/api/series/{sid}/books").json()[0]["page"] == 1


def test_the_name_gives_no_numbers(on):
    """The file's name is the title: "Mob 100 v02" isn't volume 2 of a series of that name."""
    with SessionLocal() as db:
        book = db.query(Book).filter_by(path=str(TWO)).one()
        assert (book.volume, book.chapter) == (None, None)


def test_switched_while_a_scan_runs(client, lib):
    assert walker._lock.acquire(timeout=5)
    try:
        for value in (True, False, True):
            client.patch(f"/api/libraries/{lib}", json={"root_files": value})
        status = client.get("/api/scan/status").json()
        assert status["waiting"] is True and status["waiting_ids"] == [lib]  # its card says it waits
        assert shown(lib).keys() == {"Berserk"}
    finally:
        walker._lock.release()
    wait_for_scan()
    status = client.get("/api/scan/status").json()
    assert status["waiting_ids"] == [] and status["scanning_id"] == lib
    assert "Some One-shot" in shown(lib)


def test_a_full_scan_says_which_folder_it_reads(lib, monkeypatch):
    """By id: two folders can have the same name."""
    real, seen = walker.scan_series, []

    def scan_series(db, library, folder, **kw):
        seen.append((library.id, walker.status["scanning_id"]))
        return real(db, library, folder, **kw)

    monkeypatch.setattr(walker, "scan_series", scan_series)
    walker.scan_all()
    assert len({a for a, _ in seen}) > 1 and all(a == b for a, b in seen)


def test_only_a_change_scans(client, lib, monkeypatch):
    scans = []
    monkeypatch.setattr(walker, "scan_when_free", scans.append)
    client.patch(f"/api/libraries/{lib}", json={"root_files": False})
    client.patch(f"/api/libraries/{lib}", json={"host_path": "/volume1/x"})
    assert scans == []
    client.patch(f"/api/libraries/{lib}", json={"root_files": True})
    assert scans == [lib]


def test_files_added_changed_and_removed(on):
    new = ROOT / "New One.cbz"
    make_zip(new)
    assert walker.scan_folder(on, new) is True
    sid = shown(on)["New One"]
    make_zip(new, pages=5)
    assert walker.scan_folder(on, new) is False
    with SessionLocal() as db:
        assert [b.page_count for b in db.get_one(Series, sid).books] == [5]
    new.unlink()
    walker.scan_folder(on, new)
    assert "New One" not in shown(on) and "Some One-shot" in shown(on)
    make_zip(new)
    walker.scan_folder(on, new)
    assert shown(on)["New One"] == sid

    # a file deeper down is its folder's, never a series
    assert walker.scan_folder(on, ROOT / "Berserk" / "Berserk v01.cbz") is False
    assert "Berserk v01" not in shown(on)


def test_the_watcher_sees_them(on):
    from app.scanner import watcher

    w = watcher.Watcher(mode="1", delay=0.3)
    w.sync()
    try:
        make_zip(ROOT / "Dropped In.cbz")
        deadline = time.monotonic() + 15
        while "Dropped In" not in shown(on) and time.monotonic() < deadline:
            w.scan_ready()
            time.sleep(0.1)
        assert "Dropped In" in shown(on)
    finally:
        w.stop()


def test_rescan_one(client, on):
    sid = shown(on)["Some One-shot"]
    assert client.post(f"/api/series/{sid}/rescan").json() == {"removed": False, "books": 1, "errors": 0}
    ONE.unlink()
    assert client.post(f"/api/series/{sid}/rescan").json()["removed"] is True
    assert "Some One-shot" not in shown(on)


def test_rescan_says_when_the_option_is_off(client, on, monkeypatch):
    """The file is still there: the page mustn't say it's gone."""
    sid = shown(on)["Some One-shot"]
    monkeypatch.setattr(walker, "scan_when_free", lambda lib_id: None)
    client.patch(f"/api/libraries/{on}", json={"root_files": False})
    r = client.post(f"/api/series/{sid}/rescan").json()
    assert r["removed"] is True and r["option_off"] is True
    ONE.unlink()
    assert "option_off" not in client.post(f"/api/series/{sid}/rescan").json()


def test_gone_during_the_scan(on, monkeypatch):
    """A file or folder deleted after the scan listed it: its series is hidden, not left there without books."""
    real = walker.scan_series

    def scan_series(db, lib, folder, **kw):
        if folder.name == "Berserk":  # the first in the list
            ONE.unlink()
        return real(db, lib, folder, **kw)

    monkeypatch.setattr(walker, "scan_series", scan_series)
    walker.scan_all(on)
    assert shown(on).keys() == {"Berserk", "Mob 100 v02"}


def test_unmounted_during_the_scan(on, monkeypatch):
    real, away, before = walker.scan_series, ROOT.with_name("one-shots-away"), shown(on)

    def scan_series(db, lib, folder, **kw):
        s = real(db, lib, folder, **kw)
        ROOT.rename(away)
        return s

    monkeypatch.setattr(walker, "scan_series", scan_series)
    try:
        walker.scan_all(on)
    finally:
        away.rename(ROOT)
    assert shown(on) == before


def test_not_mounted_is_said(client, on):
    away = ROOT.with_name("one-shots-away")
    ROOT.rename(away)
    try:
        assert client.patch(f"/api/libraries/{on}", json={"root_files": False}).json()["available"] is False
        wait_for_scan()
        assert "Some One-shot" in shown(on)  # nothing is hidden while the folder isn't there
    finally:
        away.rename(ROOT)
    assert client.patch(f"/api/libraries/{on}", json={"host_path": ""}).json()["available"] is True


def test_old_files_are_no_news(client, lib, monkeypatch):
    """Switching the option on doesn't announce files that were there for years; one added later is news."""
    from app.plugins import manager

    told = []
    real = manager.emit
    monkeypatch.setattr(manager, "emit", lambda hook, *a: (told.append((hook, a)), real(hook, *a)))

    def news():
        return [b["book"] for hook, a in told if hook == "on_books_added" for b in a[0]["books"]]

    make_zip(ROOT / "New Folder" / "New Folder v01.cbz")
    switch(client, lib, True)
    assert "Some One-shot" in shown(lib)
    with SessionLocal() as db:
        assert [Path(db.get_one(Book, b).path).name for b in news()] == ["New Folder v01.cbz"]
    told.clear()
    make_zip(ROOT / "Later.cbz")
    walker.scan_all(lib)
    assert len(news()) == 1


def test_delete_takes_only_the_file(client, on):
    sid = shown(on)["Some One-shot"]
    info = client.get(f"/api/series/{sid}/delete-info").json()
    assert (info["is_file"], info["folder"], info["files"], info["can_delete"]) == (True, str(ONE), 1, True)
    assert info["size"] == ONE.stat().st_size
    before = {p.name for p in ROOT.iterdir()}
    ONE.chmod(0o444)  # marked read-only, as on Windows shares
    assert client.delete(f"/api/series/{sid}").json() == {"deleted": True}
    assert {p.name for p in ROOT.iterdir()} == before - {ONE.name}
    assert (ROOT / "Berserk" / "Berserk v01.cbz").is_file()
    assert client.get(f"/api/series/{sid}").status_code == 404
    entry = client.get("/api/plugins/activity-log/api/entries").json()["entries"][0]
    assert entry["kind"] == "series.deleted" and entry["details"]["file"] == str(ONE)


def test_delete_that_fails_keeps_the_series(client, on, monkeypatch):
    from app.scanner import deleting

    def busy(path):
        raise OSError(16, "Device or resource busy")

    sid = shown(on)["Some One-shot"]
    monkeypatch.setattr(deleting.os, "unlink", busy)
    r = client.delete(f"/api/series/{sid}")
    assert r.status_code == 500 and "1 files" in r.json()["detail"] and "busy" in r.json()["detail"]
    monkeypatch.undo()
    assert ONE.is_file() and shown(on)["Some One-shot"] == sid


def test_delete_refuses_a_file_that_is_gone(client, on):
    sid = shown(on)["Some One-shot"]
    ONE.unlink()
    info = client.get(f"/api/series/{sid}/delete-info").json()
    assert info["can_delete"] is False and "file isn't there" in info["reason"]
    assert client.delete(f"/api/series/{sid}").status_code == 400
    assert TWO.is_file()


def test_no_files_next_to_it_for_plugins(client, on):
    from app.plugins import Context, manager

    with SessionLocal() as db:
        series = db.get_one(Series, shown(on)["Some One-shot"])
        ctx = Context(next(iter(manager.plugins.values())), db)
        assert ctx.read_series_file(series, "series.json") is None
        assert ctx.read_series_file(series, "../series.json") is None


def swap(sid: int, target: Path) -> None:
    """What Optimize does once it converted the series' book: put a new file at `target` in its place."""
    from app.plugins.builtin.optimize import core

    with SessionLocal() as db:
        (book,) = db.get_one(Series, sid).books
        temp = ROOT / f"{core.TEMP}{target.name}"
        make_zip(temp, pages=3)
        before = walker.signature(Path(book.path), book.format)
        core.swap_in(db, book, {"temp": temp, "path": target, "format": "zip"}, before)


def test_optimize_with_a_new_extension_keeps_the_series(on):
    sid, target = shown(on)["Mob 100 v02"], TWO.with_suffix(".cbz")
    swap(sid, target)
    assert target.is_file() and not TWO.exists()
    walker.scan_folder(on, TWO)  # the watcher hears about both
    walker.scan_folder(on, target)
    walker.scan_all(on)
    assert shown(on)["Mob 100 v02"] == sid
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        assert s.folder_path == str(target) and [b.path for b in s.books] == [str(target)]


def test_optimize_leaves_it_when_the_new_name_was_another_series(on):
    from app.plugins.builtin.optimize import core

    target = TWO.with_suffix(".cbz")
    make_zip(target)
    walker.scan_folder(on, target)
    target.unlink()
    walker.scan_folder(on, target)
    with pytest.raises(core.Skip):
        swap(shown(on)["Mob 100 v02"], target)
    assert TWO.is_file() and not target.exists() and not list(ROOT.glob(f"{core.TEMP}*"))


def test_optimize_cleans_up_only_its_own_leftovers(on):
    from app.plugins.builtin.optimize import core

    with SessionLocal() as db:
        series = db.get_one(Series, shown(on)["Mob 100 v02"])
        assert core.folder_of(series) == ROOT
    mine, other = ROOT / f"{core.TEMP}Mob 100 v02.cbz", ROOT / f"{core.TEMP}Other.cbz"
    mine.write_bytes(b"x")
    other.write_bytes(b"x")
    core.clean_leftovers(TWO)
    assert not mine.exists() and other.exists() and TWO.is_file()


def test_migration_adds_the_option():
    from sqlalchemy import create_engine, text

    from app.db import MIGRATIONS

    eng = create_engine("sqlite://")
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE library (id INTEGER PRIMARY KEY, name VARCHAR, root_path VARCHAR)"))
        conn.execute(text("INSERT INTO library VALUES (1, 'm', '/m')"))
        MIGRATIONS[29](conn)
        assert conn.execute(text("SELECT root_files FROM library")).scalar() == 0
    assert Library.root_files.default is not None


def test_the_setting_is_on_the_page(client):
    page = client.get("/").text
    assert "Files in the main folder are series" in page and "setLibraryRootFiles" in page
