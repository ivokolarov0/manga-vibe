"""Optimize, a built-in plugin (app/plugins/builtin/optimize/): pages converted to JPEG XL in place,
with the book's row, progress and plugins' page data kept."""

import io
import random
import re
import subprocess
import threading
import time
import zipfile

import pytest
from PIL import Image

from tests.conftest import TMP, make_zip, pixel, png

ROOT = TMP / "manga"


@pytest.fixture
def on(client):
    assert client.put("/api/plugins/optimize", json={"enabled": True}).status_code == 200
    yield client
    client.post("/api/plugins/optimize/actions/stop")
    wait()
    client.put("/api/plugins/optimize", json={"enabled": False})


def wait():
    from app.plugins.builtin.optimize import core

    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if not core.running() and not core.queue():
            return
        time.sleep(0.1)
    raise AssertionError("optimizing didn't finish")


def only(monkeypatch, *names):
    """'Optimize all' sees only these series: the other tests' library stays as it is."""
    from app.db import SessionLocal
    from app.models import Series
    from app.plugins.builtin.optimize import core

    with SessionLocal() as db:
        ids = {s.id for s in db.query(Series).filter(Series.folder_name.in_(names))}
    real = core.candidate
    monkeypatch.setattr(core, "candidate", lambda b: real(b) and b.series_id in ids)


def series_named(name):
    from app.db import SessionLocal
    from app.models import Series
    from app.scanner import walker

    walker.scan_all()
    with SessionLocal() as db:
        return db.query(Series).filter_by(folder_name=name).one().id


def books(sid):
    from app.db import SessionLocal
    from app.models import Book

    with SessionLocal() as db:
        return [
            (b.id, b.path, b.format, b.file_size, b.mtime, b.page_count)
            for b in db.query(Book).filter_by(series_id=sid).order_by(Book.sort_index)
        ]


def noisy_jpeg(quality=30):
    """A colourful noisy JPEG: so compressed already that JPEG XL can't make it smaller."""
    rnd = random.Random(1)
    im = Image.frombytes("RGB", (300, 400), bytes(rnd.randrange(256) for _ in range(300 * 400 * 3)))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=quality)
    return out.getvalue()


def test_convert_page():
    from app.plugins.builtin.optimize import core

    data = png((30, 30, 30), size=(800, 1200))
    out = core.convert_page(data, "jxl", 85)
    assert out is not None and len(out) < len(data)
    with Image.open(io.BytesIO(out)) as im:
        assert im.format == "JXL" and im.size == (800, 1200)
        assert im.mode == "L"  # a grey page in RGB is kept grey
    assert core.convert_page(noisy_jpeg(), "jxl", 85) is None  # wouldn't get smaller: kept
    assert core.convert_page(b"not an image", "jxl", 85) is None
    for fmt in ("avif", "webp"):
        smaller = core.convert_page(data, fmt, 70)
        assert smaller is not None and Image.open(io.BytesIO(smaller)).format == fmt.upper()


def test_switched_off_by_default(client):
    info = next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == "optimize")
    assert info["enabled"] is False
    assert any("Replaces book files" in x for x in info["permissions"])


def test_optimize_zip_series(on):
    from app.db import SessionLocal
    from app.models import PluginPage, Progress
    from app.scanner import walker

    folder = ROOT / "Optimize Zip"
    make_zip(folder / "Optimize Zip ch01.cbz", pages=4, extra_files=[("ComicInfo.xml", b"<ComicInfo/>")])
    sid = series_named("Optimize Zip")
    ((bid, path, _, size, _, pages),) = books(sid)
    with SessionLocal() as db:  # what must survive: reading progress and another plugin's page data
        db.add_all([Progress(book_id=bid, page=2), PluginPage(plugin="other", book_id=bid, page=1, value="hi")])
        db.commit()

    r = on.post(f"/api/series/{sid}/actions/optimize/optimize")
    assert "started" in r.json()["message"]
    wait()

    ((bid2, path2, fmt, size2, mtime2, pages2),) = books(sid)
    assert (bid2, path2, fmt, pages2) == (bid, path, "zip", pages)
    assert size2 < size
    assert walker.signature(folder / "Optimize Zip ch01.cbz", "zip") == (size2, mtime2)
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
    assert sorted(n for n in names if n.startswith("p")) == ["p1.jxl", "p2.jxl", "p3.jxl", "p4.jxl"]
    assert "ComicInfo.xml" in names and "Thumbs.db" in names  # everything else kept as it was
    assert not list(folder.glob(".mvopt-*"))

    walker.scan_all()  # the scan finds the book unchanged: nothing is lost
    with SessionLocal() as db:
        assert db.query(Progress).filter_by(book_id=bid).one().page == 2
        assert db.query(PluginPage).filter_by(plugin="other", book_id=bid).count() == 1
    assert books(sid)[0][3:5] == (size2, mtime2)
    assert on.get(f"/api/books/{bid}/pages/0").status_code == 200  # still readable

    badges = on.get(f"/api/series/{sid}/books").json()
    assert any(x["text"].startswith("−") for x in badges[0]["badges"])
    assert "optimized already" in on.post(f"/api/series/{sid}/actions/optimize/optimize").json()["message"]
    status = next(p for p in on.get("/api/plugins").json()["plugins"] if p["id"] == "optimize")["status"]
    assert status.startswith("Saved ")


def test_optimize_image_folder(on):
    folder = ROOT / "Optimize Folder" / "Chapter 1"
    folder.mkdir(parents=True)
    for i in (1, 2, 10):
        (folder / f"{i:03d}.png").write_bytes(png((10, 10, i * 20), size=(600, 900)))
    sid = series_named("Optimize Folder")
    on.post(f"/api/series/{sid}/actions/optimize/optimize")
    wait()
    assert sorted(p.name for p in folder.iterdir()) == ["001.jxl", "002.jxl", "010.jxl"]
    ((_, _, fmt, _, _, pages),) = books(sid)
    assert (fmt, pages) == ("folder", 3)


def test_7z_becomes_cbz(on, tmp_path):
    from app.scanner import archives

    if not archives.SEVENZIP:
        pytest.skip("needs the 7-Zip program")
    folder = ROOT / "Optimize Seven"
    folder.mkdir()
    for i in (1, 2):
        (tmp_path / f"{i:02d}.png").write_bytes(png((200, 200, 200), size=(500, 700)))
    subprocess.run(
        [archives.SEVENZIP, "a", str(folder / "Seven ch01.cb7"), str(tmp_path / "*.png")],
        check=True,
        capture_output=True,
    )
    sid = series_named("Optimize Seven")
    ((bid, *_),) = books(sid)
    on.post(f"/api/series/{sid}/actions/optimize/optimize")
    wait()
    ((bid2, path, fmt, *_),) = books(sid)
    assert (bid2, fmt) == (bid, "zip") and path.endswith("Seven ch01.cbz")
    assert sorted(p.name for p in folder.iterdir()) == ["Seven ch01.cbz"]


def test_pages_that_dont_shrink_stay(on):
    folder = ROOT / "Optimize Noisy"
    folder.mkdir()
    with zipfile.ZipFile(folder / "Noisy ch01.cbz", "w") as z:
        z.writestr("001.jpg", noisy_jpeg())
        z.writestr("002.jpg", noisy_jpeg())
    before = (folder / "Noisy ch01.cbz").read_bytes()
    sid = series_named("Optimize Noisy")
    on.post(f"/api/series/{sid}/actions/optimize/optimize")
    wait()
    assert (folder / "Noisy ch01.cbz").read_bytes() == before  # untouched
    assert not list(folder.glob(".mvopt-*"))
    assert "optimized already" in on.post(f"/api/series/{sid}/actions/optimize/optimize").json()["message"]


def test_same_name_and_order_are_kept(on):
    """001.png and 001.jpg can't both become 001.jxl: one is converted, the other stays."""
    folder = ROOT / "Optimize Twins"
    folder.mkdir()
    with zipfile.ZipFile(folder / "Twins ch01.cbz", "w") as z:
        z.writestr("001.png", png((50, 50, 50), size=(600, 900)))
        z.writestr("001.jpg", _jpeg((60, 60, 60)))
        z.writestr("002.png", png((70, 70, 70), size=(600, 900)))
    sid = series_named("Optimize Twins")
    on.post(f"/api/series/{sid}/actions/optimize/optimize")
    wait()
    with zipfile.ZipFile(folder / "Twins ch01.cbz") as z:
        names = sorted(z.namelist())
    assert len(names) == 3 and "002.jxl" in names
    assert sum(n.startswith("001.") and n.endswith(".jxl") for n in names) == 1


def _jpeg(color):
    out = io.BytesIO()
    Image.new("RGB", (600, 900), color).save(out, "JPEG", quality=95)
    return out.getvalue()


def test_a_file_changed_meanwhile_is_left_alone(on):
    from app.db import SessionLocal
    from app.models import Book
    from app.plugins.builtin.optimize import core

    folder = ROOT / "Optimize Changed"
    make_zip(folder / "Changed ch01.cbz", pages=3)
    sid = series_named("Optimize Changed")
    with SessionLocal() as db:
        book = db.query(Book).filter_by(series_id=sid).one()
        result, before = core.optimize_book(book, "jxl", 85)
        assert result["temp"].exists()
        make_zip(folder / "Changed ch01.cbz", pages=5)  # replaced while it was converted
        new = (folder / "Changed ch01.cbz").read_bytes()
        with pytest.raises(core.Skip, match="changed"):
            core.swap_in(db, book, result, before)
    assert (folder / "Changed ch01.cbz").read_bytes() == new
    assert not result["temp"].exists()


def test_optimize_all_and_stop(on, monkeypatch):
    from app.db import SessionLocal
    from app.plugins.builtin.optimize import core

    for name in ("Optimize All A", "Optimize All B"):
        make_zip(ROOT / name / f"{name} ch01.cbz", pages=3)
    series_named("Optimize All A")
    only(monkeypatch, "Optimize All A", "Optimize All B")
    with SessionLocal() as db:
        assert len(core.series_to_optimize(db)) == 2
    assert on.post("/api/plugins/optimize/actions/all").json()["message"] == "Optimizing 2 series"
    wait()
    for name in ("Optimize All A", "Optimize All B"):
        with zipfile.ZipFile(ROOT / name / f"{name} ch01.cbz") as z:
            assert "p1.jxl" in z.namelist()
    with SessionLocal() as db:
        assert core.series_to_optimize(db) == []
    assert on.post("/api/plugins/optimize/actions/all").json()["message"] == "Every series is optimized already"
    assert on.post("/api/plugins/optimize/actions/stop").json()["message"] == "Nothing is being optimized"


def test_reload_during_a_run_carries_on(on, monkeypatch):
    """Reload plugins (or switching it off and on) mid-run: the new plugin object takes over the queue."""
    names = [f"Optimize Reload {i}" for i in range(4)]
    for name in names:
        make_zip(ROOT / name / f"{name} ch01.cbz", pages=6)
    series_named(names[0])
    only(monkeypatch, *names)
    assert on.post("/api/plugins/optimize/actions/all").json()["message"] == "Optimizing 4 series"
    assert on.post("/api/plugins/reload").status_code == 200
    wait()
    for name in names:
        with zipfile.ZipFile(ROOT / name / f"{name} ch01.cbz") as z:
            assert "p1.jxl" in z.namelist()


def test_grey_check_sees_small_colour():
    """A grey page with a small red title stays in colour (a thumbnail would average it away)."""
    from app.plugins.builtin.optimize import core

    im = Image.new("RGB", (2000, 3000), (128, 128, 128))
    im.paste((200, 30, 30), (100, 100, 112, 112))  # 12 x 12 pixels of red
    colour = core._prepare(im)
    assert colour is not None and colour.mode == "RGB"
    grey = core._prepare(Image.new("RGB", (2000, 3000), (128, 129, 127)))
    assert grey is not None and grey.mode == "L"


def test_colour_profile_becomes_srgb():
    from PIL import ImageCms
    from app.plugins.builtin.optimize import core

    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    im = Image.new("RGB", (400, 600), (200, 30, 30))
    im.info["icc_profile"] = srgb
    out = core._prepare(im)
    assert out is not None and out.mode == "RGB" and abs(pixel(out, (10, 10))[0] - 200) <= 2
    im.info["icc_profile"] = b"not a profile"
    assert core._prepare(im) is None  # a profile that can't be read: the page stays as it is


def test_folder_page_that_cant_be_removed(on, monkeypatch):
    """The old page can't be deleted: its new one goes again, so no page is there twice, and the
    book's row matches the folder (the pages swapped before it stay converted)."""
    from pathlib import Path
    from app.db import SessionLocal
    from app.models import Book
    from app.plugins.builtin.optimize import core
    from app.scanner import walker

    folder = ROOT / "Optimize Locked" / "Chapter 1"
    folder.mkdir(parents=True)
    for i in (1, 2, 3):
        (folder / f"{i:03d}.png").write_bytes(png((40, 40, 40), size=(600, 900)))
    sid = series_named("Optimize Locked")
    real_unlink = Path.unlink

    def unlink(self, missing_ok=False):
        if self.name == "002.png":
            raise PermissionError("in use")
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(core.time, "sleep", lambda s: None)
    on.post(f"/api/series/{sid}/actions/optimize/optimize")
    wait()
    assert sorted(p.name for p in folder.iterdir()) == ["001.jxl", "002.png", "003.png"]
    with SessionLocal() as db:
        book = db.query(Book).filter_by(series_id=sid).one()
        assert walker.signature(folder, "folder") == (book.file_size, book.mtime)
    assert "Not optimized" in [x["text"] for x in on.get(f"/api/series/{sid}/books").json()[0]["badges"]]


def test_read_only_isnt_remembered(on, monkeypatch):
    """A folder that can't be written is left out, and its books aren't marked as failed: once it can
    be written, Optimize all picks them up."""
    from app.db import SessionLocal
    from app.plugins.builtin.optimize import core

    make_zip(ROOT / "Optimize Locked RO" / "RO ch01.cbz", pages=3)
    series_named("Optimize Locked RO")
    only(monkeypatch, "Optimize Locked RO")

    def read_only(folder):
        raise core.Blocked(core.READ_ONLY)

    monkeypatch.setattr(core, "writable", read_only)
    assert on.post("/api/plugins/optimize/actions/all").json()["message"] == core.READ_ONLY
    with SessionLocal() as db:
        assert len(core.series_to_optimize(db)) == 1  # still to do
    monkeypatch.undo()
    only(monkeypatch, "Optimize Locked RO")
    assert on.post("/api/plugins/optimize/actions/all").json()["message"] == "Optimizing 1 series"
    wait()
    with zipfile.ZipFile(ROOT / "Optimize Locked RO" / "RO ch01.cbz") as z:
        assert "p1.jxl" in z.namelist()


def test_folder_needs_room_for_all_its_pages(monkeypatch):
    from types import SimpleNamespace
    from app.models import Book
    from app.plugins.builtin.optimize import core

    folder = ROOT / "Optimize Room" / "Chapter 1"
    folder.mkdir(parents=True)
    for i in (1, 2, 3):
        (folder / f"{i:03d}.png").write_bytes(png((40, 40, 40), size=(600, 900)))
    one_page = (folder / "001.png").stat().st_size
    monkeypatch.setattr(core.shutil, "disk_usage", lambda p: SimpleNamespace(free=one_page * 2))
    book = Book(path=str(folder), format="folder")
    with pytest.raises(core.Blocked, match="free space"):
        core.optimize_book(book, "jxl", 85)
    assert not list(folder.glob(".mvopt-*"))


# ---------------------------------------------------------------- progress, notifications, one library (#638)


@pytest.fixture
def held(on, monkeypatch):
    """Books wait before they're converted, until the test calls it with how many may go on."""
    from app.plugins.builtin.optimize import core

    real, go = core.optimize_book, threading.Semaphore(0)

    def optimize_book(book, fmt, quality, should_stop=lambda: False):
        while not go.acquire(timeout=0.05):
            if should_stop():
                raise core.Skip("Stopped")
        return real(book, fmt, quality, should_stop)

    monkeypatch.setattr(core, "optimize_book", optimize_book)
    return go.release


def until(check):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("it never happened")


def told(client):
    """[(title, body, link)] of Optimize's notifications, the newest first; they're deleted."""
    found = [n for n in client.get("/api/notifications").json()["items"] if n["plugin"] == "optimize"]
    for n in found:
        client.delete(f"/api/notifications/{n['id']}")
    return [(n["title"], n["body"], n["link"]) for n in found]


def progress(client, sid):
    """What the button says while it works, "" when it can be pressed: the series page and its badges agree."""
    for _ in range(5):  # the worker may go on between the two requests: ask again
        page = client.get(f"/api/series/{sid}").json()["actions"]
        live = client.get(f"/api/series/{sid}/badges").json()
        assert live["live"] is True
        (mine,) = [a["progress"] for a in page if a["plugin"] == "optimize"]
        if [a["progress"] for a in live["actions"] if a["plugin"] == "optimize"] == ([mine] if mine else []):
            return mine
    raise AssertionError("the series page and its badges don't say the same")


def press(client, sid):
    assert client.post(f"/api/series/{sid}/actions/optimize/optimize").json()["message"].startswith("Optimizing")


def test_button_shows_progress_and_one_notification_each(on, held):
    told(on)
    for name, count in (("Optimize Tell A", 2), ("Optimize Tell B", 1)):
        for i in range(1, count + 1):
            make_zip(ROOT / name / f"{name} ch{i:02d}.cbz", pages=2)
    a, b = series_named("Optimize Tell A"), series_named("Optimize Tell B")
    assert progress(on, a) == ""
    press(on, a)
    until(lambda: progress(on, a) == "Optimizing… 1 of 2")
    press(on, b)
    assert progress(on, b) == "Waiting to optimize"
    held(1)
    until(lambda: progress(on, a) == "Optimizing… 2 of 2")
    assert told(on) == []  # not before the series is done
    held(1)
    until(lambda: progress(on, b) == "Optimizing… 1 of 1")
    assert progress(on, a) == ""
    held(1)
    wait()
    assert progress(on, b) == ""
    (tb, body_b, link_b), (ta, body_a, link_a) = told(on)
    assert re.fullmatch(r"Optimize Tell A is optimized: 2 books, \d.* saved", ta), ta
    assert re.fullmatch(r"Optimize Tell B is optimized: 1 book, \d.* saved", tb), tb
    assert (body_a, body_b, link_a, link_b) == ("", "", f"#/series/{a}", f"#/series/{b}")


def test_optimize_all_tells_once_and_a_waiting_series_can_go_first(on, held, monkeypatch):
    told(on)
    names = [f"Optimize Once {i}" for i in range(3)]
    for name in names:
        make_zip(ROOT / name / f"{name} ch01.cbz", pages=2)
    series_named(names[0])
    only(monkeypatch, *names)
    ids = [series_named(n) for n in names]
    on.post("/api/plugins/optimize/actions/all")
    until(lambda: progress(on, ids[0]) == "Optimizing… 1 of 1")
    assert progress(on, ids[2]) == ""  # only waits as part of all of them: it can be put first
    press(on, ids[2])
    assert progress(on, ids[2]) == "Waiting to optimize"
    held(1)
    until(lambda: progress(on, ids[2]) == "Optimizing… 1 of 1")  # before the second one
    held(2)
    wait()
    (everything, _, link), (one, _, _) = told(on)
    assert everything.startswith("All series are optimized: 3 books, ") and link == "#/settings/plugin-optimize"
    assert one.startswith("Optimize Once 2 is optimized: 1 book, ")  # its own button was pressed too


def test_stopping_tells_nothing(on, held):
    told(on)
    make_zip(ROOT / "Optimize Stopped" / "Stopped ch01.cbz", pages=2)
    sid = series_named("Optimize Stopped")
    press(on, sid)
    until(lambda: progress(on, sid) == "Optimizing… 1 of 1")
    on.post("/api/plugins/optimize/actions/stop")
    wait()
    assert progress(on, sid) == "" and told(on) == []


def test_notification_says_what_couldnt_be_done(on, monkeypatch):
    from app.plugins.builtin.optimize import core

    told(on)
    name = "Optimize Trouble"
    for i in (1, 2, 3):
        make_zip(ROOT / name / f"{name} ch{i:02d}.cbz", pages=2)
    sid = series_named(name)
    real = core.optimize_book
    trouble: dict[str, Exception] = {}

    def optimize_book(book, *args):
        for part, error in trouble.items():
            if part in book.path:
                raise error
        return real(book, *args)

    monkeypatch.setattr(core, "optimize_book", optimize_book)

    trouble["ch"] = core.Blocked(core.NO_SPACE)  # nothing could be written
    press(on, sid)
    wait()
    assert told(on) == [(f"{name} couldn't be optimized", core.NO_SPACE, f"#/series/{sid}")]

    trouble.clear()
    trouble.update({"ch01": core.Skip("broken"), "ch03": core.Blocked(core.NO_SPACE)})
    press(on, sid)
    wait()
    ((title, body, _),) = told(on)
    assert title.startswith(f"{name} is only partly optimized: 1 book, ")
    assert body.startswith("Books that couldn't be optimized: 1. Others weren't tried")

    del trouble["ch03"]
    press(on, sid)
    wait()
    ((title, body, _),) = told(on)
    assert title.startswith(f"{name} is only partly optimized: 1 book, ")
    assert body == "Books that couldn't be optimized: 1"

    trouble.clear()
    make_zip(ROOT / name / f"{name} ch04.cbz", pages=2)
    walked = series_named(name)
    trouble["ch"] = RuntimeError("boom")  # an error of our own is a book that failed, not a silent end
    press(on, walked)
    wait()
    assert told(on) == [(f"{name} couldn't be optimized", "Books that couldn't be optimized: 2", f"#/series/{sid}")]


def test_a_restart_keeps_what_was_started(on):
    """The queue with its jobs is in the database: who started what, and what was done before the restart."""
    from app.plugins.builtin.optimize import core

    told(on)
    name = "Optimize Restarted"
    make_zip(ROOT / name / f"{name} ch01.cbz", pages=2)
    sid = series_named(name)
    core.add_to_queue([sid], core.new_job("series", sid, name), first=True)
    core._count(sid, 999_001, {"before": 3 * 1024**2, "after": 1024**2})  # a book done before it
    core._count(sid, 999_002, {"error": "broken"})
    core._count(sid, 999_002, {"error": "broken"})  # tried twice: one book
    assert progress(on, sid) == ""  # nothing runs: the button must work, it would start it again
    assert on.post("/api/plugins/reload").status_code == 200
    wait()
    ((title, body, _),) = told(on)
    assert title.startswith(f"{name} is only partly optimized: 2 books, 2.")
    assert body == "Books that couldn't be optimized: 1"


def test_a_locked_librarys_series_isnt_named(on, held):
    """The inbox shows without the password, so the notification doesn't say which series it was."""
    from app.db import SessionLocal
    from app.models import Notification
    from app.plugins.builtin.libraries import core as libraries

    told(on)
    shelves = "/api/plugins/libraries/api"
    name = "Optimize Secret"
    make_zip(ROOT / name / f"{name} ch01.cbz", pages=2)
    sid = series_named(name)
    lib = on.post(f"{shelves}/shelves", json={"name": "Optimize Private"}).json()["id"]
    try:
        assert on.put(f"{shelves}/series/{sid}", json={"shelf_id": lib}).status_code == 200
        assert on.put(f"{shelves}/shelves/{lib}/password", json={"password": "secret"}).status_code == 200
        press(on, sid)  # this browser has it unlocked
        until(lambda: progress(on, sid) == "Optimizing… 1 of 1")
        held(1)
        wait()
        with SessionLocal() as db:  # nor is it kept with it
            (row,) = db.query(Notification).filter_by(plugin="optimize")
            assert name not in str(row.values)
        ((title, _, link),) = told(on)
        assert title.startswith("A series is optimized: 1 book, ") and link == f"#/series/{sid}"
    finally:
        with SessionLocal() as db:
            libraries.clear_passwords(db, "all")
        on.cookies.clear()
        on.put(f"{shelves}/series/{sid}", json={"shelf_id": None})
        on.delete(f"{shelves}/shelves/{lib}")


def test_a_database_error_doesnt_end_the_worker(on, monkeypatch):
    from app.plugins.builtin.optimize import core

    told(on)
    name = "Optimize Busy"
    make_zip(ROOT / name / f"{name} ch01.cbz", pages=2)
    sid = series_named(name)
    monkeypatch.setattr(core, "TRY_AGAIN", 0.1)
    failed = []

    def fails_once(what):
        real = getattr(core, what)

        def step(*args):
            if threading.current_thread().name == "plugin-optimize" and what not in failed:
                failed.append(what)
                raise RuntimeError("database is locked")
            return real(*args)

        monkeypatch.setattr(core, what, step)

    for what in ("queue", "_count", "_gone", "_finish"):
        fails_once(what)
    press(on, sid)
    wait()
    assert failed == ["queue", "_count", "_gone", "_finish"]
    ((title, body, _),) = told(on)
    assert title.startswith(f"{name} is optimized: 1 book, ") and body == ""
    assert progress(on, sid) == ""


def test_button_pressed_while_optimize_all_is_at_the_series(on, held, monkeypatch):
    """The page can offer the button a little late: its notification has the books done before the press too."""
    told(on)
    name = "Optimize Late"
    for i in (1, 2):
        make_zip(ROOT / name / f"{name} ch{i:02d}.cbz", pages=2)
    sid = series_named(name)
    only(monkeypatch, name)
    on.post("/api/plugins/optimize/actions/all")
    held(1)
    until(lambda: progress(on, sid) == "Optimizing… 2 of 2")
    press(on, sid)
    held(1)
    wait()
    titles = [title for title, _, _ in told(on)]
    assert len(titles) == 2
    assert any(x.startswith(f"{name} is optimized: 2 books, ") for x in titles), titles
    assert any(x.startswith("All series are optimized: 2 books, ") for x in titles), titles


def test_optimize_all_again_keeps_why_some_were_left_out(on):
    from app.plugins.builtin.optimize import core

    def job():
        from app.db import SessionLocal
        from app.plugins.sdk import get_setting

        with SessionLocal() as db:
            (one,) = get_setting(db, core.JOBS_KEY, [])
        return one

    core.add_to_queue([999_001], core.new_job("all"))
    core.add_to_queue([999_001, 999_002], core.new_job("all", blocked=core.READ_ONLY))
    assert job()["left"] == [999_001, 999_002] and job()["blocked"] == core.READ_ONLY
    core.add_to_queue([999_001], core.new_job("all", blocked=core.NO_SPACE))  # the first reason stays
    assert job()["blocked"] == core.READ_ONLY
    core.stop()


def test_series_deleted_while_its_optimized(on, held, monkeypatch):
    """Nothing went wrong and there's no page to link to: no notification, and Optimize all isn't "partly" done."""
    told(on)
    names = ["Optimize Gone A", "Optimize Gone B"]
    for name in names:
        for i in (1, 2):
            make_zip(ROOT / name / f"{name} ch{i:02d}.cbz", pages=2)
    a, b = (series_named(n) for n in names)
    press(on, a)
    until(lambda: progress(on, a) == "Optimizing… 1 of 2")
    assert on.delete(f"/api/series/{a}").json()["deleted"] is True
    held(2)
    wait()
    assert told(on) == []

    make_zip(ROOT / names[0] / f"{names[0]} ch01.cbz", pages=2)
    a = series_named(names[0])
    only(monkeypatch, *names)
    while held.__self__.acquire(blocking=False):  # what the deleted one didn't use
        pass
    on.post("/api/plugins/optimize/actions/all")
    until(lambda: progress(on, a) == "Optimizing… 1 of 1")
    assert on.delete(f"/api/series/{a}").json()["deleted"] is True
    held(3)
    wait()
    ((title, body, _),) = told(on)
    assert title.startswith("All series are optimized: 2 books, ") and body == ""
    assert progress(on, b) == ""


def test_a_malformed_dropdown_is_left_out(client, monkeypatch, caplog):
    from app.plugins import Action, manager

    p = manager.plugins["anilist"]
    monkeypatch.setattr(p, "global_actions", [Action("go", "Go")])
    monkeypatch.setattr(type(p), "action_options", lambda self, ctx, key: [("", "All"), ("3", "Manga")], raising=False)
    r = client.get("/api/plugins")
    assert r.status_code == 200
    (go,) = next(x for x in r.json()["plugins"] if x["id"] == "anilist")["global_actions"]
    assert go["options"] == [] and "action_options" in caplog.text
    assert client.post("/api/plugins/anilist/actions/go", json={"option": "3"}).status_code == 400


def test_optimize_one_library(on, monkeypatch):
    told(on)
    shelves = "/api/plugins/libraries/api"
    names = ["Optimize Shelf A", "Optimize Shelf B"]
    for name in names:
        make_zip(ROOT / name / f"{name} ch01.cbz", pages=2)
    a, b = (series_named(n) for n in names)
    only(monkeypatch, *names)

    def options():
        info = next(p for p in on.get("/api/plugins").json()["plugins"] if p["id"] == "optimize")
        found = {x["key"]: x["options"] for x in info["global_actions"]}
        assert found["stop"] == []
        return found["all"]

    before = {s["id"] for s in on.get(f"{shelves}/shelves").json()}
    from app.db import SessionLocal
    from app.models import Shelf

    lib = on.post(f"{shelves}/shelves", json={"name": "Optimize Comics"}).json()["id"]
    try:
        assert on.put(f"{shelves}/series/{a}", json={"shelf_id": lib}).status_code == 200
        picks = options()
        assert picks[0] == {"value": "", "label": "All libraries", "confirm": None, "button": None}
        assert {p["value"] for p in picks[1:]} == {str(x) for x in before | {lib}}
        mine = next(p for p in picks if p["value"] == str(lib))
        assert mine["label"] == "Optimize Comics" and "Optimize Comics" in mine["confirm"]

        url = "/api/plugins/optimize/actions/all"
        assert on.post(url, json={"option": "987654"}).status_code == 400
        assert on.post(url, json={"option": str(lib)}).json()["message"] == "Optimizing 1 series"
        wait()
        for name, ext in zip(names, ("p1.jxl", "p1.png"), strict=True):
            with zipfile.ZipFile(ROOT / name / f"{name} ch01.cbz") as z:
                assert ext in z.namelist()
        ((title, _, _),) = told(on)
        assert title.startswith("The library Optimize Comics is optimized: 1 book, ")
        again = on.post(url, json={"option": str(lib)}).json()["message"]
        assert again == "Every series in Optimize Comics is optimized already"

        on.put("/api/plugins/libraries", json={"enabled": False})  # one list of everything: nothing to pick
        assert options() == []
        on.put("/api/plugins/libraries", json={"enabled": True})
        with SessionLocal() as db:  # one library: the same
            real = db.query(Shelf).filter(Shelf.id != lib).count()
        if real == 1:
            on.put(f"{shelves}/series/{a}", json={"shelf_id": None})
            on.delete(f"{shelves}/shelves/{lib}")
            assert options() == []
    finally:
        on.put("/api/plugins/libraries", json={"enabled": True})
        on.put(f"{shelves}/series/{a}", json={"shelf_id": None})
        on.delete(f"{shelves}/shelves/{lib}")
    assert progress(on, b) == ""


@pytest.fixture
def off_everywhere(on):
    """Switches Optimize off for every library; on again afterwards."""
    from app.db import SessionLocal
    from app.models import Shelf

    def switch(plugins=("optimize",)):
        with SessionLocal() as db:
            db.query(Shelf).update({Shelf.plugins_off: list(plugins) or None})
            db.commit()

    yield switch
    switch(())


def test_switched_off_for_the_library_meanwhile(on, held, off_everywhere):
    """#649: the book being converted and the ones after it stay as they are, and the notification says why."""
    from app.plugins.builtin.optimize import core

    told(on)
    name, later = "Optimize Off", "Optimize Off Later"
    paths = [ROOT / name / f"{name} ch{i:02d}.cbz" for i in (1, 2, 3)] + [ROOT / later / f"{later} ch01.cbz"]
    for path in paths:
        make_zip(path, pages=2)
    sid, waiting = series_named(name), series_named(later)
    before = [p.read_bytes() for p in paths]
    press(on, sid)
    press(on, waiting)  # goes first, or waits: either way nothing of the last books is done
    held()  # one book
    until(lambda: sum(p.read_bytes() != b for p, b in zip(paths, before, strict=True)) == 1)
    off_everywhere()
    wait()  # without letting any other book go on
    assert sum(p.read_bytes() != b for p, b in zip(paths, before, strict=True)) == 1
    found = {title.split(" is ")[0].split(" couldn't")[0]: (title, body) for title, body, _ in told(on)}
    assert set(found) == {name, later}
    assert all(body == core.OFF for _, body in found.values())
    assert not any("no book could be made smaller" in title for title, _ in found.values())


def test_optimize_all_says_where_its_off(on, off_everywhere):
    url = "/api/plugins/optimize/actions/all"
    off_everywhere()
    assert on.post(url).json()["message"].startswith("Optimize is off for every library with series")
