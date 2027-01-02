"""Zip folders, a built-in plugin (app/plugins/builtin/zip_folders/): folders of images become .cbz files, with the
book's row and reading progress kept, and no image lost when something goes wrong midway."""

import shutil
import time
import zipfile

import pytest

from tests.conftest import TMP, make_zip, png
from tests.test_shelves import L, comics, move, names, shelf_named  # noqa: F401 - comics is a fixture

ROOT = TMP / "manga"
API = "/api/plugins/zip-folders/api"


@pytest.fixture
def on(client):
    from app.plugins.builtin.zip_folders import core

    assert client.put("/api/plugins/zip-folders", json={"enabled": True}).status_code == 200
    yield client
    core.stop()
    wait()
    client.put("/api/plugins/zip-folders", json={"enabled": False})
    for folder in ROOT.glob("Zip *"):
        shutil.rmtree(folder) if folder.is_dir() else folder.unlink()


def wait():
    from app.plugins.builtin.zip_folders import core

    deadline = time.monotonic() + 30
    while core.running():
        assert time.monotonic() < deadline, "zipping didn't finish"
        time.sleep(0.05)


def images(folder, n=3, **extra):
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(1, n + 1):
        (folder / f"{i}.png").write_bytes(png((i * 50, 90, 120), size=(40, 60)))
    for name, data in extra.items():
        (folder / name.replace("_", ".")).write_bytes(data)
    return folder


def scan():
    from app.scanner import walker

    walker.scan_all()


def books(name):
    """{path in the library folder: (id, format, pages)} of a series' books that are there."""
    from pathlib import Path

    from app.db import SessionLocal
    from app.models import Book, Series

    with SessionLocal() as db:
        rows = db.query(Book).join(Series).filter(Series.folder_name == name, Book.missing_since.is_(None))
        return {Path(b.path).relative_to(ROOT).as_posix(): (b.id, b.format, b.page_count) for b in rows}


def zip_it(client, *ids):
    r = client.post(f"{API}/zip", json={"books": list(ids)})
    assert r.status_code == 200, r.text
    wait()


def files(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*"))


def test_off_by_default(client):
    info = next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == "zip-folders")
    assert info["enabled"] is False


def test_inner_folders_are_zipped_and_the_series_folder_stays(on):
    from app.db import SessionLocal
    from app.models import Progress

    top = ROOT / "Zip Inner"
    images(top / "Chapter 1", 12, ComicInfo_xml=b"<ComicInfo/>", Thumbs_db=b"junk")
    images(top / "Chapter 1" / "@eaDir", 1)
    images(top / "Chapter 1.5")
    original = (top / "Chapter 1" / "10.png").read_bytes()
    scan()
    before = books("Zip Inner")
    first = before["Zip Inner/Chapter 1"][0]
    assert on.put(f"/api/books/{first}/progress", json={"page": 7}).status_code == 200

    got = on.get(f"{API}/folders", params={"q": "zip inner"}).json()
    assert got["folders"] == 2 and got["files"] == 15
    assert [f["target"] for f in got["series"][0]["folders"]] == [
        "Zip Inner/Chapter 1.cbz",
        "Zip Inner/Chapter 1.5.cbz",
    ]
    zip_it(on, *(b[0] for b in before.values()))

    assert files(top) == ["Chapter 1.5.cbz", "Chapter 1.cbz"]
    with zipfile.ZipFile(top / "Chapter 1.cbz") as z:
        assert sorted(z.namelist()) == sorted([*(f"{i}.png" for i in range(1, 13)), "ComicInfo.xml"])
        assert z.read("10.png") == original
    after = books("Zip Inner")
    assert after["Zip Inner/Chapter 1.cbz"] == (first, "zip", 12)  # the same book
    scan()
    assert books("Zip Inner") == after
    with SessionLocal() as db:
        assert db.query(Progress).filter_by(book_id=first).one().page == 7
    assert on.get(f"/api/books/{first}/pages/9").status_code == 200
    assert on.get(f"{API}/folders", params={"q": "zip inner"}).json()["folders"] == 0


def test_a_series_that_is_one_folder(on):
    """Its .cbz goes in the folder, or takes its place where files in the library folder are series."""
    from app.db import SessionLocal
    from app.models import Library, Series

    images(ROOT / "Zip One")
    images(ROOT / "Zip Two")
    scan()
    [(one, _, _)], [(two, _, _)] = books("Zip One").values(), books("Zip Two").values()
    zip_it(on, one)
    assert files(ROOT / "Zip One") == ["Zip One.cbz"]
    assert books("Zip One") == {"Zip One/Zip One.cbz": (one, "zip", 3)}

    def root_files(value):
        with SessionLocal() as db:
            db.query(Library).filter_by(root_path=str(ROOT)).one().root_files = value
            db.commit()

    root_files(True)
    try:
        zip_it(on, two)
        assert not (ROOT / "Zip Two").exists() and (ROOT / "Zip Two.cbz").is_file()
        scan()
        assert books("Zip Two") == {"Zip Two.cbz": (two, "zip", 3)}
        with SessionLocal() as db:
            series = db.query(Series).filter_by(folder_name="Zip Two").one()
            assert series.folder_path == str(ROOT / "Zip Two.cbz") and series.missing_since is None
    finally:
        (ROOT / "Zip Two.cbz").unlink(missing_ok=True)
        root_files(False)


def test_a_folder_with_more_in_it_stays(on):
    """A cover next to the chapters: the series' folder isn't a book to zip."""
    top = ROOT / "Zip Cover"
    images(top, 1)
    images(top / "Chapter 1")
    scan()
    got = on.get(f"{API}/folders", params={"q": "zip cover"}).json()["series"]
    assert [f["name"] for s in got for f in s["folders"]] == ["Zip Cover/Chapter 1"]
    ids = [b[0] for b in books("Zip Cover").values()]
    zip_it(on, *ids)
    assert files(top) == ["1.png", "Chapter 1.cbz"]
    assert on.post(f"{API}/zip", json={"books": ids}).status_code == 409


def test_what_cannot_be_zipped_says_why(on):
    top = ROOT / "Zip Taken"
    images(top / "Chapter 1")
    images(top / "Chapter 2")
    scan()
    (top / "Chapter 1.cbz").write_bytes(b"something else")  # not scanned yet
    (top / "Chapter 2" / "notes").mkdir()
    zip_it(on, *(b[0] for b in books("Zip Taken").values()))
    [s] = on.get(f"{API}/folders", params={"q": "zip taken"}).json()["series"]
    assert [bool(f["error"]) for f in s["folders"]] == [True, True]
    assert (top / "Chapter 1.cbz").read_bytes() == b"something else"
    assert len(list((top / "Chapter 1").iterdir())) == 3 and (top / "Chapter 2" / "notes").is_dir()


def test_a_folder_that_changed_waits_for_a_scan(on):
    folder = images(ROOT / "Zip Changed" / "Chapter 1")
    scan()
    images(folder, 5)  # still being copied in
    zip_it(on, *(b[0] for b in books("Zip Changed").values()))
    assert len(files(folder)) == 5
    assert on.get(f"{API}/status").json()["later"] == 1


@pytest.mark.parametrize("step", ["rename", "signature", "gone"])
def test_a_failed_swap_changes_nothing(on, monkeypatch, step):
    from app.plugins.builtin.zip_folders import swap

    top = ROOT / f"Zip Fail {step}"
    images(top / "Chapter 1")
    scan()
    before, was = files(top), books(top.name)
    [(bid, _, _)] = was.values()
    real_signature = swap.walker.signature

    def place(temp, target):
        if step == "rename":
            raise OSError("no")
        # "gone": the share says yes, but the file isn't there

    def signature(path, fmt):
        if fmt == "zip":
            raise OSError("no")
        return real_signature(path, fmt)

    if step == "signature":
        monkeypatch.setattr(swap.walker, "signature", signature)
    else:
        monkeypatch.setattr(swap, "_place", place)
    with pytest.raises(OSError):
        swap.zip_book(bid)
    assert files(top) == before and books(top.name) == was and swap.unsettled() == []
    monkeypatch.undo()
    assert swap.zip_book(bid) == (2, 0)  # and it works the next time


class PowerCut(BaseException):
    """Nothing after it runs: no `except Exception`."""


# where the power goes, and whether the database forgot its last commit
CUTS = [("noted", False), ("placed", False), ("saved", False), ("saved", True)]
CUTS += [("deleting", False), ("deleting", True), ("deleted", False), ("deleted", True)]


def cut_at(monkeypatch, step):
    """zip_book() ends with a PowerCut at this step of the swap."""
    from app.plugins.builtin.zip_folders import swap

    real_place, real_unlink, unlinked = swap._place, swap.os.unlink, []

    def cut(*a, **kw):
        raise PowerCut

    def place(temp, target):
        if step == "placed":
            real_place(temp, target)
        raise PowerCut

    def unlink(path, *a, **kw):
        if str(path).endswith(".png"):
            unlinked.append(path)
            if len(unlinked) == 2:
                raise PowerCut
        return real_unlink(path, *a, **kw)

    if step in ("noted", "placed"):
        monkeypatch.setattr(swap, "_place", place)
    elif step == "saved":
        monkeypatch.setattr(swap, "_delete", cut)
    elif step == "deleting":
        monkeypatch.setattr(swap.os, "unlink", unlink)
    else:
        monkeypatch.setattr(swap, "_drop_note", cut)


def interrupted(monkeypatch, top, step, name="Chapter 1"):
    """A series with one folder, zipped until `step`: (its book's id, the folder, the .cbz, {name: bytes})."""
    from app.plugins.builtin.zip_folders import swap

    folder = images(top / name)
    scan()
    bid = books(top.name)[f"{top.name}/{name}"][0]
    pages = {p.name: p.read_bytes() for p in folder.iterdir()}
    with monkeypatch.context() as m:
        cut_at(m, step)
        with pytest.raises(PowerCut):
            swap.zip_book(bid)
    assert len(swap.unsettled()) == 1
    return bid, folder, top / "Chapter 1.cbz", pages


def forget_the_commit(bid, folder):
    from app.db import SessionLocal
    from app.models import Book

    with SessionLocal() as db:
        book = db.get_one(Book, bid)
        book.path, book.file_name, book.format = str(folder), folder.name, "folder"
        db.commit()


@pytest.mark.parametrize(("step", "forgotten"), CUTS)
def test_a_power_cut_loses_no_page(on, monkeypatch, step, forgotten):
    from app.plugins.builtin.zip_folders import swap

    top = ROOT / f"Zip Cut {step} {forgotten}"
    bid, folder, target, pages = interrupted(monkeypatch, top, step)
    if forgotten:
        forget_the_commit(bid, folder)
    swap.recover()
    assert swap.unsettled() == []
    if step in ("noted", "placed") or (step, forgotten) == ("saved", True):  # undone
        assert {p.name: p.read_bytes() for p in folder.iterdir()} == pages and not target.exists()
        path, fmt = folder, "folder"
    else:  # finished
        assert files(top) == ["Chapter 1.cbz"]
        with zipfile.ZipFile(target) as z:
            assert {n: z.read(n) for n in z.namelist()} == pages
        path, fmt = target, "zip"
    scan()
    assert books(top.name) == {path.relative_to(ROOT).as_posix(): (bid, fmt, 3)}


def test_a_lost_cbz_is_undone(on, monkeypatch):
    """The book was saved, but the drive forgot the .cbz's name: the images are still there."""
    from app.plugins.builtin.zip_folders import swap

    top = ROOT / "Zip Lost"
    bid, folder, target, pages = interrupted(monkeypatch, top, "saved")
    target.unlink()
    swap.recover()
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == pages
    assert books(top.name) == {"Zip Lost/Chapter 1": (bid, "folder", 3)} and swap.unsettled() == []


def test_nothing_is_deleted_when_no_copy_is_whole(on, monkeypatch):
    from app.plugins.builtin.zip_folders import swap

    top = ROOT / "Zip Broken"
    _, folder, target, _ = interrupted(monkeypatch, top, "deleting")
    data = bytearray(target.read_bytes())
    data[60] ^= 0xFF  # one wrong byte in a page
    target.write_bytes(data)
    left = [f for f in files(top) if not f.startswith(swap.TEMP)]  # on Linux it's another name of the same file
    assert "Chapter 1.cbz" in left and len(files(folder)) == 2
    swap.recover()
    assert files(top) == left and swap.unsettled() == []


def test_a_hidden_cbz_is_kept_while_the_other_cannot_be_read(on, monkeypatch):
    from app.plugins.builtin.zip_folders import swap

    top = ROOT / "Zip Kept"
    bid, folder, target, pages = interrupted(monkeypatch, top, "deleting")
    temp, data = top / f"{swap.TEMP}{bid}.tmp", target.read_bytes()
    temp.unlink(missing_ok=True)
    temp.write_bytes(data)
    target.write_bytes(data[:100])
    swap._write_json(swap._notes() / f"writing-{bid}.json", {"root": str(ROOT), "temp": str(temp)})
    swap.recover()
    with zipfile.ZipFile(temp) as z:
        assert {n: z.read(n) for n in z.namelist()} == pages
    assert len(files(folder)) == 2 and len(swap.unsettled()) == len(swap.unfinished()) == 1
    target.unlink()  # the owner removes the broken one: the whole one takes its place
    swap._not_before.clear()
    swap.recover()
    assert files(top) == ["Chapter 1.cbz"] and target.read_bytes() == data
    assert swap.unsettled() == swap.unfinished() == []


@pytest.mark.parametrize("how", ["missing", "empty"])
def test_an_interrupted_folder_waits_for_its_library(on, monkeypatch, tmp_path, how):
    """While the share isn't there its note stays, and the others can be zipped."""
    import json

    from app.plugins.builtin.zip_folders import swap

    _, folder, target, _ = interrupted(monkeypatch, ROOT / f"Zip Away {how}", "deleting")
    [note] = swap.unsettled()
    real = json.loads(note.read_text("utf-8"))
    away = tmp_path / "share"
    if how == "empty":
        away.mkdir()
    gone = {k: str(v).replace(str(ROOT), str(away)) for k, v in real.items() if k in ("root", "folder", "target")}
    note.write_text(json.dumps({**real, **gone}), "utf-8")
    other = ROOT / f"Zip Other {how}"
    images(other / "Chapter 1")
    scan()
    zip_it(on, *(b[0] for b in books(other.name).values()))
    assert files(other) == ["Chapter 1.cbz"]
    assert swap.unsettled() == [note] and target.is_file()

    note.write_text(json.dumps(real), "utf-8")  # it's back
    swap.recover()
    assert files(folder.parent) == ["Chapter 1.cbz"] and swap.unsettled() == []


@pytest.mark.parametrize("whole_series", [False, True])
def test_a_deleted_book_does_not_come_back(on, monkeypatch, whole_series):
    """Deleted in the app while its swap wasn't settled, with the hidden .cbz still there."""
    from app.db import SessionLocal
    from app.models import Book
    from app.plugins.builtin.zip_folders import swap

    top = ROOT / f"Zip Unwanted {whole_series}"
    make_zip(top / "Zip Unwanted ch02.cbz")
    bid, _, target, _ = interrupted(monkeypatch, top, "deleted", "Chapter 1")
    temp = top / f"{swap.TEMP}{bid}.tmp"
    temp.write_bytes(target.read_bytes())
    with SessionLocal() as db:
        sid = db.get_one(Book, bid).series_id
    if whole_series:
        assert on.delete(f"/api/series/{sid}").status_code == 200
    else:
        r = on.post(f"/api/series/{sid}/books/delete", json={"ids": [bid]})
        assert r.status_code == 200, r.text
    assert swap.unsettled() == [] and not temp.exists()
    swap.recover()
    assert not target.exists()


def test_an_interrupted_series_that_was_deleted(on, monkeypatch):
    from app.plugins.builtin.zip_folders import swap

    interrupted(monkeypatch, ROOT / "Zip Deleted", "deleting")
    shutil.rmtree(ROOT / "Zip Deleted")
    swap.recover()
    assert swap.unsettled() == []


@pytest.mark.parametrize("step", ["lost", "undone"])
def test_a_scan_before_an_interrupted_swap_is_settled(on, monkeypatch, step):
    """The scan makes a new book of what it finds: the old one takes its place again, with its reading."""
    from app.db import SessionLocal
    from app.models import Book, Progress
    from app.plugins.builtin.zip_folders import swap

    top = ROOT / f"Zip Scanned {step}"
    bid, folder, target, _ = interrupted(monkeypatch, top, "saved" if step == "lost" else "deleting")
    if step == "lost":
        target.unlink()
    else:
        forget_the_commit(bid, folder)
    with SessionLocal() as db:
        db.add(Progress(user_id=1, book_id=bid, page=1))
        db.commit()
    scan()
    new = {b[0] for b in books(top.name).values()} - {bid}
    assert new  # the scan's own
    swap.recover()
    scan()
    end = {"lost": ("Chapter 1", "folder"), "undone": ("Chapter 1.cbz", "zip")}[step]
    assert books(top.name) == {f"{top.name}/{end[0]}": (bid, end[1], 3)}
    with SessionLocal() as db:
        assert db.query(Progress).filter_by(book_id=bid).one().page == 1
        assert not db.query(Book).filter(Book.id.in_(new)).count() and swap.unsettled() == []


def test_a_series_scanned_before_its_swap_is_settled(on, monkeypatch):
    """The same for a series that is one folder: the scan makes a whole new series."""
    from app.db import SessionLocal
    from app.models import Library, Series
    from app.plugins.builtin.zip_folders import swap

    def root_files(value):
        with SessionLocal() as db:
            db.query(Library).filter_by(root_path=str(ROOT)).one().root_files = value
            db.commit()

    folder, target = images(ROOT / "Zip Whole"), ROOT / "Zip Whole.cbz"
    scan()
    [(bid, _, _)] = books("Zip Whole").values()
    root_files(True)
    try:
        with monkeypatch.context() as m:
            cut_at(m, "saved")
            with pytest.raises(PowerCut):
                swap.zip_book(bid)
        target.unlink()
        scan()
        with SessionLocal() as db:
            assert db.query(Series).filter_by(folder_name="Zip Whole").count() == 2
        swap.recover()
        scan()
        assert books("Zip Whole") == {"Zip Whole": (bid, "folder", 3)}
        with SessionLocal() as db:
            series = db.query(Series).filter_by(folder_name="Zip Whole").one()
            assert series.folder_path == str(folder) and series.missing_since is None
    finally:
        root_files(False)


@pytest.mark.parametrize("forgotten", [False, True])
def test_the_hidden_cbz_is_the_only_whole_copy(on, monkeypatch, forgotten):
    """A drive without hard links that kept the deletions, but forgot the .cbz's new name."""
    import json

    from app.plugins.builtin.zip_folders import swap

    top = ROOT / f"Zip Hidden {forgotten}"
    bid, folder, target, pages = interrupted(monkeypatch, top, "deleting")
    if forgotten:
        forget_the_commit(bid, folder)
    temp = top / f"{swap.TEMP}{bid}.tmp"
    temp.unlink(missing_ok=True)
    target.rename(temp)
    swap._write_json(swap._notes() / f"writing-{bid}.json", {"root": str(ROOT), "temp": str(temp)})
    assert json.loads(swap.unsettled()[0].read_text("utf-8"))["temp"] == str(temp)
    swap.recover()
    assert files(top) == ["Chapter 1.cbz"] and swap.unsettled() == swap.unfinished() == []
    with zipfile.ZipFile(target) as z:
        assert {n: z.read(n) for n in z.namelist()} == pages
    assert books(top.name) == {f"{top.name}/Chapter 1.cbz": (bid, "zip", 3)}


@pytest.mark.parametrize("step", ["placed", "saved"])
def test_reading_in_the_copy_that_goes(on, monkeypatch, step):
    """A scan made a second book of the copy that is deleted, and someone read it meanwhile."""
    from app.db import SessionLocal
    from app.models import Progress
    from app.plugins.builtin.zip_folders import swap

    top = ROOT / f"Zip Read {step}"
    bid, *_ = interrupted(monkeypatch, top, step)
    scan()
    [second] = {b[0] for b in books(top.name).values()} - {bid}
    with SessionLocal() as db:
        db.add(Progress(user_id=1, book_id=second, page=2, completed=True))
        db.commit()
    swap.recover()
    with SessionLocal() as db:
        assert db.query(Progress).filter_by(book_id=bid).one().completed
    scan()
    assert [b[0] for b in books(top.name).values()] == [bid]


def test_a_chapter_added_to_a_series_before_its_swap_is_settled(on, monkeypatch):
    """The scan made a new series of the folder, and it got another book since: both are the old series' again."""
    from app.db import SessionLocal
    from app.models import Library, Series
    from app.plugins.builtin.zip_folders import swap

    def root_files(value):
        with SessionLocal() as db:
            db.query(Library).filter_by(root_path=str(ROOT)).one().root_files = value
            db.commit()

    folder, target = images(ROOT / "Zip Grown"), ROOT / "Zip Grown.cbz"
    scan()
    [(bid, _, _)] = books("Zip Grown").values()
    with SessionLocal() as db:
        sid = db.query(Series).filter_by(folder_name="Zip Grown").one().id
    root_files(True)
    try:
        with monkeypatch.context() as m:
            cut_at(m, "saved")
            with pytest.raises(PowerCut):
                swap.zip_book(bid)
        target.unlink()
        make_zip(folder / "Zip Grown ch02.cbz")
        scan()
        swap.recover()
        scan()
        got = books("Zip Grown")
        assert got["Zip Grown"][0] == bid and len(got) == 2 and swap.unsettled() == []
        with SessionLocal() as db:
            assert [s.id for s in db.query(Series).filter_by(folder_name="Zip Grown")] == [sid]
    finally:
        root_files(False)


@pytest.mark.parametrize("error", [NotImplementedError, RuntimeError, UnicodeDecodeError])
def test_a_cbz_python_cannot_read_is_not_whole(tmp_path, monkeypatch, error):
    from app.plugins.builtin.zip_folders import swap

    def unreadable(path):
        raise error("utf-8", b"", 0, 1, "x") if error is UnicodeDecodeError else error("x")

    monkeypatch.setattr(swap.zipfile, "ZipFile", unreadable)
    assert swap._holds(tmp_path / "x.cbz", {}) is swap._opens(tmp_path / "x.cbz") is False


def test_what_is_left_alone_is_told(on, monkeypatch):
    """The .cbz was changed before the last images were deleted: nothing more is, and the owner hears where."""
    from app.db import SessionLocal
    from app.models import Notification
    from app.plugins import Context, manager
    from app.plugins.builtin.zip_folders import core, swap

    top = ROOT / "Zip Told"
    _, folder, target, _ = interrupted(monkeypatch, top, "deleting")
    with zipfile.ZipFile(target, "a") as z:
        z.writestr("ComicInfo.xml", "<ComicInfo/>")
    plugin = manager.get("zip-folders")
    assert plugin is not None
    swap.left_alone.clear()  # the other tests'
    with SessionLocal() as db:
        core.look(Context(plugin, db))
    wait()
    assert len(files(folder)) == 2 and target.is_file() and swap.unsettled() == swap.left_alone == []
    with SessionLocal() as db:
        [n] = db.query(Notification).filter_by(key=f"left:{folder}"[:200])
        assert n.values is not None and n.values["folder"] == str(folder)


def test_an_undo_that_cannot_remove_the_cbz_is_no_success(on, monkeypatch):
    from app.plugins.builtin.zip_folders import swap

    top = ROOT / "Zip Undo"
    images(top / "Chapter 1")
    scan()
    [(bid, _, _)], real = books(top.name).values(), swap.os.unlink

    def unlink(path, *a, **kw):
        if str(path).endswith((".png", ".cbz")):
            raise PermissionError("no")
        return real(path, *a, **kw)

    with monkeypatch.context() as m:
        m.setattr(swap.time, "sleep", lambda s: None)
        m.setattr(swap.os, "unlink", unlink)
        with pytest.raises(swap.Skip, match="can't be deleted"):
            swap.zip_book(bid)
    assert books(top.name) == {f"{top.name}/Chapter 1": (bid, "folder", 3)} and len(swap.unsettled()) == 1
    swap.recover()
    assert len(files(top / "Chapter 1")) == 3 and not (top / "Chapter 1.cbz").exists() and swap.unsettled() == []


def test_images_that_cannot_be_deleted(on, monkeypatch):
    """None of them: the swap is undone, and the page says why. Some: it's zipped, and the rest goes later."""
    from app.plugins.builtin.zip_folders import swap

    real, allowed = swap.os.unlink, [0]

    def unlink(path, *a, **kw):
        if str(path).endswith(".png"):
            if not allowed[0]:
                raise PermissionError("no")
            allowed[0] -= 1
        return real(path, *a, **kw)

    top = ROOT / "Zip Stuck"
    images(top / "Chapter 1")
    scan()
    before, was = files(top), books("Zip Stuck")
    monkeypatch.setattr(swap.time, "sleep", lambda s: None)
    with monkeypatch.context() as m:
        m.setattr(swap.os, "unlink", unlink)
        with pytest.raises(swap.Skip, match="can't be deleted"):
            swap.zip_book(next(iter(was.values()))[0])
        assert files(top) == before and books("Zip Stuck") == was and swap.unsettled() == []
        allowed[0] = 1
        assert swap.zip_book(next(iter(was.values()))[0]) == (0, 2)
        swap.recover()  # still not
        assert len(swap.unsettled()) == 1 and len(files(top / "Chapter 1")) == 2
    swap.recover()
    assert len(swap.unsettled()) == 1  # not every time: it reads the whole .cbz
    swap._not_before.clear()
    swap.recover()
    assert files(top) == ["Chapter 1.cbz"] and swap.unsettled() == []


def test_read_only_images_are_deleted(on):
    top = ROOT / "Zip Readonly"
    folder = images(top / "Chapter 1")
    scan()
    for p in folder.iterdir():
        p.chmod(0o444)
    zip_it(on, *(b[0] for b in books(top.name).values()))
    assert files(top) == ["Chapter 1.cbz"]


def test_the_drive_goes_while_deleting(on, monkeypatch):
    """The images only seem to be gone: the note stays."""
    from app.plugins.builtin.zip_folders import swap

    top = ROOT / "Zip Gone"
    images(top / "Chapter 1")
    scan()
    [(bid, _, _)] = books(top.name).values()

    def away(root):
        raise swap.Away("gone")

    def delete(*a):
        monkeypatch.setattr(swap, "_reach", away)
        return 0

    with monkeypatch.context():
        real_delete, real_reach = swap._delete, swap._reach
        monkeypatch.setattr(swap, "_delete", delete)
        assert swap.zip_book(bid).stuck == 3
    monkeypatch.setattr(swap, "_delete", real_delete)
    monkeypatch.setattr(swap, "_reach", real_reach)
    assert len(swap.unsettled()) == 1
    swap.recover()
    assert files(top) == ["Chapter 1.cbz"] and swap.unsettled() == []


def test_a_file_that_got_the_name_first_is_kept(on, monkeypatch):
    from app.plugins.builtin.zip_folders import swap

    top = ROOT / "Zip First"
    images(top / "Chapter 1")
    scan()
    [(bid, _, _)], real = books(top.name).values(), swap._place

    def place(temp, target):
        target.write_bytes(b"a download that just ended")
        real(temp, target)

    monkeypatch.setattr(swap, "_place", place)
    with pytest.raises(swap.Skip, match="new name already"):
        swap.zip_book(bid)
    assert (top / "Chapter 1.cbz").read_bytes() == b"a download that just ended"
    assert len(files(top / "Chapter 1")) == 3 and swap.unsettled() == []


@pytest.mark.parametrize("how", ["damaged", "changed"])
def test_a_cbz_that_is_not_what_it_was(on, monkeypatch, how):
    """Damaged by the power cut: it goes, and the folder can be zipped again. Changed by someone since: it stays."""
    import os

    from app.plugins.builtin.zip_folders import swap

    top = ROOT / f"Zip Not {how}"
    bid, folder, target, _ = interrupted(monkeypatch, top, "saved")
    at = target.stat().st_mtime_ns
    if how == "damaged":
        data = bytearray(target.read_bytes())
        data[60] ^= 0xFF
        target.write_bytes(data)
        os.utime(target, ns=(at, at))
    else:
        with zipfile.ZipFile(target, "a") as z:
            z.writestr("ComicInfo.xml", "<ComicInfo/>")
    swap.recover()
    assert len(files(folder)) == 3 and swap.unsettled() == []
    if how == "damaged":
        assert not target.exists() and books(top.name)[f"{top.name}/Chapter 1"][0] == bid
        assert swap.zip_book(bid) == (2, 0)
    else:
        assert target.is_file() and books(top.name)[f"{top.name}/Chapter 1.cbz"][0] == bid


def test_a_half_written_cbz_is_removed(on):
    from app.plugins.builtin.zip_folders import swap

    temp = ROOT / "Zip Half" / f"{swap.TEMP}7.tmp"
    temp.parent.mkdir()
    temp.write_bytes(b"half")
    swap._write_json(swap._notes() / "writing-7.json", {"root": str(ROOT), "temp": str(temp)})
    swap.recover()
    assert not temp.exists() and swap.unfinished() == []


def test_by_itself_does_not_repeat_itself(on, monkeypatch):
    """A library that can't be written is left alone for a day, and told about once."""
    from app.db import SessionLocal
    from app.models import Notification
    from app.plugins import Context, manager
    from app.plugins.builtin.zip_folders import core, swap

    images(ROOT / "Zip Quiet" / "Chapter 1")
    scan()
    tried = []

    def blocked(book_id, should_stop):
        tried.append(book_id)
        raise swap.Blocked(swap.READ_ONLY)

    def told():
        with SessionLocal() as db:
            n = db.query(Notification).filter_by(plugin="zip-folders", key="done").one()
            read, n.read_at = n.read_at, core_now()
            title = n.title
            db.commit()
            return read is None, title

    def core_now():
        from app.times import now

        return now()

    def look():
        plugin = manager.get("zip-folders")
        assert plugin is not None
        with SessionLocal() as db:
            core.look(Context(plugin, db))
        wait()

    monkeypatch.setattr(swap, "zip_book", blocked)
    on.put(f"{API}/auto", json={"on": True})
    look()
    look()
    assert len(tried) == 1 and told() == (True, "No folder could be zipped")
    look()
    look()
    assert len(tried) == 1
    monkeypatch.setattr(core, "RETRY_AFTER", 0)  # a day later
    look()
    look()
    assert len(tried) > 1 and told()[0] is False  # the same again: nothing new to tell
    core._blocked.clear()


def test_the_swap_is_saved_for_good(client):
    """A power cut can lose the app's other newest commits (synchronous=NORMAL), not this one."""
    from sqlalchemy import text

    from app.db import SessionLocal
    from app.plugins.builtin.zip_folders import swap

    with swap._flushed_session() as db:
        assert db.execute(text("PRAGMA synchronous")).scalar() == 2
    with SessionLocal() as db:  # the same connection: the pool gives the one used last
        assert db.execute(text("PRAGMA synchronous")).scalar() == 1


def test_one_library(on, comics):
    """The library picked on the page: its folders' series and the ones moved to it, and Zip all only zips those."""
    here, moved, other = ROOT / "Zip Lib Here", ROOT / "Zip Lib Moved", TMP / "comics" / "Zip Lib Other"
    for top in (here, moved, other):
        images(top / "Chapter 1")
    scan()
    manga, com = shelf_named(on, "manga")["id"], shelf_named(on, "comics")["id"]
    assert move(on, names(on)["Zip Lib Moved"], com).status_code == 200

    def listed(**params):
        r = on.get(f"{API}/folders", params={"q": "zip lib", **params})
        assert r.status_code == 200, r.text
        return {s["title"] for s in r.json()["series"]}, r.json()

    every, answer = listed()
    assert every == {here.name, moved.name, other.name}
    assert {x["name"] for x in answer["libraries"]} >= {"manga", "comics"}
    assert listed(library=manga)[0] == {here.name}
    titles, answer = listed(library=com)
    assert titles == {moved.name, other.name} and answer["folders"] == 2

    # the plugin off for a library, and a library with a password
    shelf = f"{L}/shelves/{com}"
    assert on.patch(shelf, json={"plugins_off": ["zip-folders"]}).status_code == 200
    assert listed()[0] == {here.name} and listed(library=com)[0] == set()
    assert on.patch(shelf, json={"plugins_off": []}).status_code == 200
    assert on.put(f"{shelf}/password", json={"password": "secret"}).status_code == 200
    on.cookies.clear()
    assert listed()[0] == {here.name} and listed(library=com)[0] == set()
    assert on.post(f"{shelf}/unlock", json={"password": "secret"}).status_code == 200

    titles, answer = listed(library=com)
    assert titles == {moved.name, other.name}
    assert on.post(f"{API}/zip", json={"all": answer["all"], **answer["filters"]}).json()["queued"] == 2
    wait()
    assert files(moved) == files(other) == ["Chapter 1.cbz"] and len(files(here)) == 4


def test_zip_all_takes_what_was_counted(on):
    images(ROOT / "Zip All A" / "Chapter 1")
    scan()
    got = on.get(f"{API}/folders", params={"q": "zip all"}).json()
    assert got["folders"] == 1 and got["filters"] == {"library": None, "q": "zip all"}
    body = {"all": got["all"], **got["filters"]}
    images(ROOT / "Zip All B" / "Chapter 1")
    scan()
    assert on.post(f"{API}/zip", json=body).status_code == 409
    assert on.post(f"{API}/zip", json={**body, "q": ""}).status_code == 409  # other filters than it was counted with
    body["all"] = on.get(f"{API}/folders", params={"q": "zip all"}).json()["all"]
    assert on.post(f"{API}/zip", json=body).json()["queued"] == 2
    wait()
    assert files(ROOT / "Zip All A") == files(ROOT / "Zip All B") == ["Chapter 1.cbz"]


def test_a_failure_is_tried_again(on):
    """Zip all takes the ones that couldn't be zipped too: the cause may be gone."""
    top = ROOT / "Zip Again"
    images(top / "Chapter 1")
    scan()
    (top / "Chapter 1.cbz").write_bytes(b"x")
    zip_it(on, *(b[0] for b in books("Zip Again").values()))
    (top / "Chapter 1.cbz").unlink()
    got = on.get(f"{API}/folders", params={"q": "zip again"}).json()
    assert got["folders"] == 1 and got["series"][0]["folders"][0]["error"]
    assert on.post(f"{API}/zip", json={"all": got["all"], **got["filters"]}).status_code == 200
    wait()
    assert files(top) == ["Chapter 1.cbz"]


def test_a_library_that_cannot_be_written(on, monkeypatch):
    """Its folders are left out with one message, and none is remembered as one that can't be zipped."""
    from app.plugins.builtin.zip_folders import core, swap

    top = ROOT / "Zip Blocked"
    images(top / "Chapter 1")
    images(top / "Chapter 2")
    scan()
    ids, tried = [b[0] for b in books("Zip Blocked").values()], []

    def blocked(book_id, should_stop):
        tried.append(book_id)
        raise swap.Blocked(swap.NO_PERMISSION)

    with monkeypatch.context() as m:
        m.setattr(swap, "zip_book", blocked)
        zip_it(on, *ids)
    status = on.get(f"{API}/status").json()
    assert len(tried) == 1 and status["blocked"] and status["failed"] == 0 and not core._queue
    zip_it(on, *ids)
    assert files(top) == ["Chapter 1.cbz", "Chapter 2.cbz"] and not on.get(f"{API}/status").json()["blocked"]


def test_the_queue_goes_on_after_a_busy_scanner_or_database(on, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from app.plugins.builtin.zip_folders import core, swap

    images(ROOT / "Zip Busy" / "Chapter 1")
    scan()
    real_zip, real_recover = swap.zip_book, swap.recover
    troubles = [core.ScanBusy("scanning"), OperationalError("x", {}, Exception("locked"))]
    busy = [core.ScanBusy("scanning")]

    def zip_book(*a):
        if troubles:
            raise troubles.pop()
        return real_zip(*a)

    def recover():
        if busy:
            raise busy.pop()
        real_recover()

    monkeypatch.setattr(core, "TRY_AGAIN", 0.05)
    monkeypatch.setattr(swap, "zip_book", zip_book)
    monkeypatch.setattr(swap, "recover", recover)
    zip_it(on, *(b[0] for b in books("Zip Busy").values()))
    assert not troubles and not busy and files(ROOT / "Zip Busy") == ["Chapter 1.cbz"]


def test_what_is_left_in_the_queue_is_started_again(on):
    """However its thread ended: asking for the same folder again starts it, and so does the next look."""
    from app.plugins.builtin.zip_folders import core

    images(ROOT / "Zip Left" / "Chapter 1")
    scan()
    [(bid, _, _)] = books("Zip Left").values()
    core._queue[bid] = None
    [s] = on.get(f"{API}/folders", params={"q": "zip left"}).json()["series"]
    assert s["folders"][0]["waiting"] is False  # nothing runs, so it isn't waiting for anything
    zip_it(on, bid)
    assert files(ROOT / "Zip Left") == ["Chapter 1.cbz"]


def test_stop_also_switches_by_itself_off(on):
    from app.db import SessionLocal
    from app.plugins import Context, manager
    from app.plugins.builtin.zip_folders import core

    on.put(f"{API}/auto", json={"on": True})
    assert on.get(f"{API}/status").json()["auto"] is True
    stops = core.state["stops"]
    assert on.post(f"{API}/stop").json()["auto"] is False
    assert on.get(f"{API}/status").json()["auto"] is False
    plugin = manager.get("zip-folders")
    assert plugin is not None
    with SessionLocal() as db:  # a look that was under way then adds nothing
        assert core.add(Context(plugin, db), [1], stops) == 0
    assert not core._queue


def test_by_itself(on):
    """Only when it's on, and only what two looks find the same."""
    from app.db import SessionLocal
    from app.plugins import Context, manager
    from app.plugins.builtin.zip_folders import core

    folder = images(ROOT / "Zip Auto" / "Chapter 1")
    scan()
    only = {b[0] for b in books("Zip Auto").values()}

    def look():
        plugin = manager.get("zip-folders")
        assert plugin is not None
        with SessionLocal() as db:
            core.look(Context(plugin, db))
        wait()

    real = core.zippable
    try:
        core.zippable = lambda db, *c: [r for r in real(db, *c) if r.id in only]  # the other tests' folders stay
        look()
        look()
        assert folder.is_dir()
        assert on.put(f"{API}/auto", json={"on": True}).json() == {"auto": True}
        look()
        assert folder.is_dir()
        images(folder, 4)
        scan()
        look()
        assert folder.is_dir()  # it changed since the last look
        look()
        assert files(folder.parent) == ["Chapter 1.cbz"]
    finally:
        core.zippable = real
        on.put(f"{API}/auto", json={"on": False})


def test_a_library_it_is_off_for(on, monkeypatch):
    from sqlalchemy import false

    from app.plugins.builtin.zip_folders import core

    images(ROOT / "Zip Off" / "Chapter 1")
    scan()
    monkeypatch.setattr(core, "plugin_series", lambda db, pid: [false()])
    assert on.get(f"{API}/folders").json()["folders"] == 0
    assert on.post(f"{API}/zip", json={"all": on.get(f"{API}/folders").json()["all"]}).status_code == 409
