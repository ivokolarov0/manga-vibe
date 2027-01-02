"""Deleting some of a series' books: their files and what the app keeps about them, and nothing else (issue #694)."""

import shutil
import subprocess
from pathlib import Path

import pytest

from tests.conftest import TMP, make_zip, png
from tests.test_delete import add_everything, make_series, rows


@pytest.fixture
def series(client):
    """series(name, files) -> (folder, id, {file name without the series' name: book id}); gone after the test."""
    made = []

    def make(name, files=("ch01.zip", "ch02.zip", "ch03.zip"), pages=()):
        for p in pages:  # a folder's pictures, by their path in the series' folder
            path = TMP / "manga" / name / p
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(png((9, 9, 9)))
        folder, sid = make_series(client, name, files)
        made.append((folder, sid))
        return folder, sid, {b["file_name"].removeprefix(f"{name} "): b["id"] for b in books(client, sid)}

    yield make
    for folder, sid in made:
        shutil.rmtree(folder, ignore_errors=True)
        client.post(f"/api/series/{sid}/rescan")
        client.delete(f"/api/series/{sid}")


def books(client, sid):
    return client.get(f"/api/series/{sid}/books?all=true").json()


def delete(client, sid, *ids):
    return client.post(f"/api/series/{sid}/books/delete", json={"ids": ids})


def info(client, sid, *ids):
    return client.post(f"/api/series/{sid}/books/delete-info", json={"ids": ids}).json()


def read(client, book_id, page, completed=False):
    assert client.put(f"/api/books/{book_id}/progress", json={"page": page, "completed": completed}).status_code == 200


def test_a_chapter_goes_with_everything_about_it(client, series):
    from app import config
    from app.db import SessionLocal, get_setting
    from app.scanner import walker

    folder, sid, ids = series("Delete One")
    gone = ids["ch02.zip"]
    add_everything(sid, [gone])
    before = rows(sid, [gone])

    said = info(client, sid, gone)
    assert said["can_delete"] is True and said["reason"] is None and said["all_books"] is False
    [f] = said["files"]
    assert f["file"] == "Delete One ch02.zip" and f["path"] == str(folder / f["file"])
    assert f["size"] == said["size"] == (folder / f["file"]).stat().st_size and f["progress_to"] is None

    assert delete(client, sid, gone).json() == {"deleted": 1}

    assert sorted(p.name for p in folder.iterdir()) == ["Delete One ch01.zip", "Delete One ch03.zip"]
    after = rows(sid, [gone])
    assert [after[t] for t in ("book", "progress", "plugin_page", "overlay_hidden")] == [0, 0, 0, 0]
    for table in ("series", "series_tag", "link", "plugin_field", "plugin_series"):  # the series' own all stay
        assert after[table] == before[table], table
    assert (config.COVERS_DIR / f"{sid}.jpg").exists()
    assert not (config.PAGES_DIR / str(gone)).exists() and not (config.THUMBS_DIR / f"{gone}.webp").exists()
    with SessionLocal() as db:
        assert f"err:{gone}" not in (get_setting(db, "attention_ignored") or [])
        assert f"gap:{sid}" in (get_setting(db, "attention_ignored") or [])
    left = books(client, sid)
    assert [(b["label"], b["sort_index"]) for b in left] == [("Ch 1", 1), ("Ch 3", 2)]
    s = client.get(f"/api/series/{sid}").json()
    assert s["book_count"] == 2
    gaps = client.get("/api/attention", params={"list": "gaps", "ignored": "true"}).json()
    assert str(sid) in str(gaps)  # chapter 2 is missing now
    walker.scan_all()  # nothing comes back
    assert len(books(client, sid)) == 2


def test_a_duplicate_hands_its_progress_to_the_copy_that_stays(client, series):
    _, sid, ids = series("Delete Twin", ("ch01.zip", "ch01 (b).zip", "ch02.zip"))
    a, b = ids["ch01.zip"], ids["ch01 (b).zip"]
    assert client.get(f"/api/series/{sid}").json()["has_duplicates"] is True
    read(client, a, 2, completed=True)
    read(client, b, 1)
    assert info(client, sid, b)["files"][0]["progress_to"] is None  # the one that stays was read further
    assert info(client, sid, a)["files"][0]["progress_to"] == "Delete Twin ch01 (b).zip"

    assert delete(client, sid, a).status_code == 200

    left = {x["id"]: x for x in books(client, sid)}
    assert left[b]["completed"] is True and not any(x["duplicate"] for x in left.values())
    s = client.get(f"/api/series/{sid}").json()
    assert s["has_duplicates"] is False and s["unread_count"] == 1
    assert s["continue"]["book_id"] == ids["ch02.zip"]


def test_progress_that_is_behind_isnt_taken_over(client, series):
    _, sid, ids = series("Delete Behind", ("ch01.zip", "ch01 (b).zip", "ch02.zip"))
    a, b = ids["ch01.zip"], ids["ch01 (b).zip"]
    read(client, a, 1)
    read(client, b, 2, completed=True)
    delete(client, sid, a)
    assert next(x for x in books(client, sid) if x["id"] == b)["completed"] is True


def test_an_older_revision_comes_back_when_the_newer_is_deleted(client, series):
    _, sid, ids = series("Delete Revision", ("ch01.zip", "ch01v2.zip", "ch02.zip"))
    older = next(b for b in books(client, sid) if b["older_revision"])
    newer = next(b for b in books(client, sid) if b["chapter"] == 1 and not b["older_revision"])
    read(client, newer["id"], 1)
    assert delete(client, sid, newer["id"]).status_code == 200
    left = books(client, sid)
    assert [b["id"] for b in left] == [older["id"], ids["ch02.zip"]]
    assert left[0]["hidden"] is False and left[0]["page"] == 1


def test_several_at_once_and_books_placed_by_hand(client, series):
    _, sid, ids = series("Delete Several", tuple(f"ch0{i}.zip" for i in range(1, 6)))
    one, two, three, four, five = (ids[f"ch0{i}.zip"] for i in range(1, 6))
    # five is placed right behind two, which goes
    client.post(f"/api/series/{sid}/reorder", json={"ids": [one, two, five, three, four], "moved": [five]})
    assert delete(client, sid, two, four).json() == {"deleted": 2}
    assert [b["id"] for b in books(client, sid)] == [one, five, three]


REVISED = ("c01.zip", "c02.zip", "c02v2.zip", "c03.zip", "c04.zip")


@pytest.mark.parametrize(
    ("name", "order", "moved", "left"),
    [
        ("Behind", ("c01", "c02v2", "c04", "c03"), "c04", ["c01", "c02", "c04", "c03"]),  # 4 is behind the deleted one
        ("Itself", ("c01", "c03", "c04", "c02v2"), "c02v2", ["c01", "c03", "c04", "c02"]),  # the deleted one was moved
    ],
)
def test_an_older_revision_takes_the_place_given_by_hand(client, series, name, order, moved, left):
    _, sid, ids = series(f"Delete Place {name}", REVISED)
    body = {"ids": [ids[f"{f}.zip"] for f in order], "moved": [ids[f"{moved}.zip"]]}
    assert client.post(f"/api/series/{sid}/reorder", json=body).status_code == 200
    assert delete(client, sid, ids["c02v2.zip"]).status_code == 200
    want = [ids[f"{f}.zip"] for f in left]
    assert [b["id"] for b in books(client, sid)] == want
    client.post(f"/api/series/{sid}/rescan")  # and it stays so
    assert [b["id"] for b in books(client, sid)] == want


def test_a_place_behind_the_older_revision_itself(client, series):
    """From before the newer one came: no loop when the older one takes the newer one's place behind that book."""
    from app.db import SessionLocal
    from app.models import Book

    _, sid, ids = series("Delete Place Loop", REVISED)
    with SessionLocal() as db:
        db.get_one(Book, ids["c04.zip"]).sort_override = ids["c02.zip"]
        db.get_one(Book, ids["c02v2.zip"]).sort_override = ids["c04.zip"]
        db.commit()
    client.post(f"/api/series/{sid}/rescan")
    before = [b["id"] for b in books(client, sid) if not b["older_revision"]]
    assert delete(client, sid, ids["c02v2.zip"]).status_code == 200
    assert [b["id"] for b in books(client, sid)] == [ids["c02.zip"] if i == ids["c02v2.zip"] else i for i in before]


def test_a_duplicate_that_stays_keeps_its_own_place(client, series):
    _, sid, ids = series("Delete Place Twin", ("ch01.zip", "ch02.zip", "ch02 (b).zip", "ch03.zip"))
    one, a, b, three = (ids[f] for f in ("ch01.zip", "ch02.zip", "ch02 (b).zip", "ch03.zip"))
    client.post(f"/api/series/{sid}/reorder", json={"ids": [one, b, three, a], "moved": [a]})
    assert delete(client, sid, a).status_code == 200
    assert [x["id"] for x in books(client, sid)] == [one, b, three]


def test_never_all_the_books(client, series):
    """An empty series would stay behind: Delete series is offered instead."""
    folder, sid, ids = series("Delete All")
    said = info(client, sid, *ids.values())
    assert said["can_delete"] is False and said["all_books"] is True and "Delete the series" in said["reason"]
    assert delete(client, sid, *ids.values()).status_code == 400
    assert len(list(folder.iterdir())) == 3


def test_a_series_that_is_a_single_file(client):
    from app.db import SessionLocal
    from app.models import Library
    from app.scanner import walker

    def root_files(on):
        with SessionLocal() as db:
            lib = db.query(Library).filter_by(root_path=str(TMP / "manga")).one()
            lib.root_files = on
            db.commit()

    one = TMP / "manga" / "Delete Single File.zip"
    make_zip(one)
    root_files(True)
    try:
        walker.scan_all()
        [s] = client.get("/api/series", params={"q": "Delete Single File"}).json()["items"]
        [b] = books(client, s["id"])
        assert info(client, s["id"], b["id"])["all_books"] is True
        assert delete(client, s["id"], b["id"]).status_code == 400 and one.is_file()
        assert client.delete(f"/api/series/{s['id']}").status_code == 200
    finally:
        one.unlink(missing_ok=True)
        root_files(False)


def test_loose_pages_dont_take_the_other_books(client, series):
    """Pages directly in the series' folder are a book whose path is that folder."""
    folder, sid, ids = series("Delete Loose", ("ch01.zip",), pages=("p1.png", "p2.png", "Chapter 5/p1.png"))
    (folder / "notes.txt").write_text("mine", encoding="utf-8")
    loose = next(b["id"] for b in books(client, sid) if b["file_name"] == "Delete Loose")
    [f] = info(client, sid, loose)["files"]
    assert f["loose"] is True and f["pages"] == 2
    assert delete(client, sid, loose).status_code == 200
    assert sorted(p.name for p in folder.iterdir()) == ["Chapter 5", "Delete Loose ch01.zip", "notes.txt"]
    assert len(books(client, sid)) == 2


def test_a_folder_of_pages(client, series):
    """The folder goes with its pages, unless something else is in it."""
    pages = ("Chapter 1/p1.png", "Chapter 1/p2.png", "Chapter 2/p1.png", "Chapter 2/Extra 1/p1.png", "Chapter 3/p1.png")
    folder, sid, ids = series("Delete Folders", (), pages=pages)
    (folder / "Chapter 1" / "Thumbs.db").write_bytes(b"x")
    (folder / "Chapter 1" / "@eaDir").mkdir()
    (folder / "Chapter 1" / "@eaDir" / "p1.png").write_bytes(b"x")
    assert info(client, sid, ids["Chapter 1"])["files"][0]["pages"] == 2
    assert delete(client, sid, ids["Chapter 1"], ids["Chapter 2"]).json() == {"deleted": 2}
    assert not (folder / "Chapter 1").exists()
    assert [p.name for p in (folder / "Chapter 2").iterdir()] == ["Extra 1"]  # another book
    assert (folder / "Chapter 2" / "Extra 1" / "p1.png").is_file() and len(books(client, sid)) == 2


def test_a_read_only_folder_is_explained_and_nothing_is_touched(client, series, monkeypatch):
    from app.scanner import deleting

    folder, sid, ids = series("Delete Read Only")
    monkeypatch.setattr(deleting, "read_only_mount", lambda path: True)
    said = info(client, sid, ids["ch01.zip"])
    assert said["can_delete"] is False and ":ro" in said["reason"] and said["files"][0]["size"] > 0
    r = delete(client, sid, ids["ch01.zip"])
    assert r.status_code == 400 and "read-only" in r.json()["detail"]
    monkeypatch.setattr(deleting, "read_only_mount", lambda path: False)
    monkeypatch.setattr(deleting.os, "access", lambda path, mode: False)
    r = delete(client, sid, ids["ch01.zip"])
    assert r.status_code == 400 and "PUID" in r.json()["detail"]
    monkeypatch.undo()
    assert len(list(folder.iterdir())) == 3 and len(books(client, sid)) == 3


def test_a_file_that_is_gone_already(client, series):
    folder, sid, ids = series("Delete Gone")
    (folder / "Delete Gone ch02.zip").unlink()
    assert info(client, sid, ids["ch02.zip"])["can_delete"] is True
    assert delete(client, sid, ids["ch02.zip"]).json() == {"deleted": 1}
    assert rows(sid, [ids["ch02.zip"]])["book"] == 0 and len(books(client, sid)) == 2
    # the whole series' folder isn't there: maybe the share isn't either, so nothing is forgotten
    shutil.move(folder, TMP / "elsewhere")
    try:
        assert delete(client, sid, ids["ch01.zip"]).status_code == 400
        assert rows(sid, [ids["ch01.zip"]])["book"] == 1
    finally:
        shutil.move(TMP / "elsewhere", folder)


def test_a_file_that_cant_be_removed_stays_in_the_library(client, series, monkeypatch):
    from app.scanner import deleting

    folder, sid, ids = series("Delete Stuck")
    real = deleting.os.unlink

    def unlink(path, *a, **kw):
        if str(path).endswith("ch02.zip"):
            raise OSError(16, "Device or resource busy")
        return real(path, *a, **kw)

    monkeypatch.setattr(deleting.os, "unlink", unlink)
    r = delete(client, sid, ids["ch01.zip"], ids["ch02.zip"])
    monkeypatch.undo()
    assert r.status_code == 500 and "1 file could not be deleted" in r.json()["detail"] and "busy" in r.json()["detail"]
    assert [b["label"] for b in books(client, sid)] == ["Ch 2", "Ch 3"]
    assert (folder / "Delete Stuck ch02.zip").is_file()


def test_a_folder_that_cant_be_listed_doesnt_stop_the_others(client, series, monkeypatch):
    from app.scanner import deleting

    pages = ("Chapter 1/p1.png", "Chapter 2/p1.png", "Chapter 3/p1.png", "Chapter 4/p1.png")
    folder, sid, ids = series("Delete Unlisted", (), pages=pages)
    real = deleting._page_files

    def page_files(path):
        if path.name == "Chapter 2":
            raise PermissionError(13, "Permission denied")
        return real(path)

    monkeypatch.setattr(deleting, "_page_files", page_files)
    r = delete(client, sid, *(ids[f"Chapter {i}"] for i in (1, 2, 3)))
    monkeypatch.undo()
    assert r.status_code == 500 and "Chapter 2: Permission denied" in r.json()["detail"]
    assert [b["file_name"] for b in books(client, sid)] == ["Chapter 2", "Chapter 4"]
    assert sorted(p.name for p in folder.iterdir()) == ["Chapter 2", "Chapter 4"]


def test_the_share_goes_away_in_the_middle(client, series, monkeypatch):
    """The files left aren't there then, but they aren't gone: their books and progress stay."""
    from app.scanner import deleting

    folder, sid, ids = series("Delete Unmounted", tuple(f"ch0{i}.zip" for i in range(1, 6)))
    away = TMP / "unmounted"
    read(client, ids["ch02.zip"], 1)
    real = deleting._remove

    def remove(path):
        errors = real(path)
        shutil.move(folder, away)
        return errors

    monkeypatch.setattr(deleting, "_remove", remove)
    try:
        r = delete(client, sid, *(ids[f"ch0{i}.zip"] for i in (1, 2, 3)))
    finally:
        monkeypatch.undo()
        shutil.move(away, folder)
    assert r.status_code == 500 and "2 files" in r.json()["detail"]
    assert [b["label"] for b in books(client, sid)] == ["Ch 2", "Ch 3", "Ch 4", "Ch 5"]
    assert rows(sid, [ids["ch02.zip"]])["progress"] == 1


def test_a_folder_in_a_folder_goes_too(client, series):
    folder, sid, ids = series("Delete Nested", ("ch09.zip",), pages=("Chapter 2/p1.png", "Chapter 2/Extra 1/p1.png"))
    assert delete(client, sid, ids["Chapter 2"], ids["Extra 1"]).json() == {"deleted": 2}
    assert [p.name for p in folder.iterdir()] == ["Delete Nested ch09.zip"]


def test_a_folder_that_lost_some_pages_is_read_again(client, series, monkeypatch):
    from app.scanner import deleting

    _, sid, ids = series("Delete Partly", ("ch09.zip",), pages=("Chapter 1/p1.png", "Chapter 1/p2.png"))
    add_everything(sid, [ids["Chapter 1"]])
    real = deleting.os.unlink

    def unlink(path, *a, **kw):
        if str(path).endswith("p2.png"):
            raise OSError(16, "Device or resource busy")
        return real(path, *a, **kw)

    monkeypatch.setattr(deleting.os, "unlink", unlink)
    r = delete(client, sid, ids["Chapter 1"])
    monkeypatch.undo()
    assert r.status_code == 500
    assert next(b for b in books(client, sid) if b["id"] == ids["Chapter 1"])["page_count"] == 1
    left = rows(sid, [ids["Chapter 1"]])  # a plugin's page data was about the pages as they were
    assert left["plugin_page"] == 0 and left["progress"] == 1


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_page():
    """What the dialog says, and what the series page does after it: node delete_books.js."""
    root = Path(__file__).parent.parent / "app"
    js = (root / "web/static/js/dialogs.js", root / "plugins/builtin/series_page/series_page.js")
    script = Path(__file__).with_name("delete_books.js")
    r = subprocess.run(["node", str(script), *map(str, js)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr


def test_only_files_in_the_series_folder(client, series):
    from app.db import SessionLocal
    from app.models import Book

    folder, sid, ids = series("Delete Outside")
    other = TMP / "manga" / "Hana to Akuma"
    victim = next(p for p in other.rglob("*") if p.is_file())
    for bad in (victim, folder / ".." / "Hana to Akuma" / victim.relative_to(other)):
        with SessionLocal() as db:
            db.get_one(Book, ids["ch01.zip"]).path = f"{bad}" if bad != victim else f"{TMP / 'manga'}/./{victim.name}"
            db.commit()
        r = delete(client, sid, ids["ch01.zip"])
        assert r.status_code == 400 and "series' folder" in r.json()["detail"]
    assert victim.is_file()


def test_ids_of_another_series_or_none(client, series):
    _, sid, ids = series("Delete Mine")
    _, _, others = series("Delete Theirs")
    for path in ("delete", "delete-info"):
        url = f"/api/series/{sid}/books/{path}"
        assert client.post(url, json={"ids": [ids["ch01.zip"], others["ch01.zip"]]}).status_code == 404
        assert client.post(url, json={"ids": []}).status_code == 422
        assert client.post(f"/api/series/999999/books/{path}", json={"ids": [1]}).status_code == 404
    assert len(books(client, sid)) == 3


def test_admins_only():
    from app.api.series import router
    from app.users import manage

    found = [r for r in router.routes if "/books/delete" in getattr(r, "path", "")]
    assert len(found) == 2
    assert all(manage in getattr(r, "dependencies", []) for r in found)


def test_it_is_in_the_activity_log(client, series, monkeypatch):
    from app import activity

    logged = []
    monkeypatch.setattr(activity, "log", lambda kind, *a, **kw: logged.append((kind, a, kw)))
    folder, sid, ids = series("Delete Logged", tuple(f"ch0{i}.zip" for i in range(1, 6)))
    logged.clear()
    delete(client, sid, ids["ch01.zip"])
    delete(client, sid, ids["ch02.zip"], ids["ch03.zip"])
    name = "Delete Logged"
    paths = [str(folder / f"{name} ch0{i}.zip") for i in (1, 2, 3)]
    assert logged == [
        ("books.deleted", (name,), {"target": ("series", sid), "details": {"file": paths[0]}}),
        ("books.deleted", (name,), {"target": ("series", sid), "details": {"count": 2, "files": paths[1:]}}),
    ]


def test_plugins_hear_of_each_book(client, series):
    """on_book_deleted (Plugin API 128): on every loaded plugin, one that fails doesn't stop the delete."""
    from app.models import Book, Series
    from app.plugins import Context, Plugin, manager

    heard = []

    class Broken(Plugin):
        id = "broken-book-test"

        def on_book_deleted(self, ctx: Context, book: Book, series: Series, /) -> None:
            raise RuntimeError("no")

    class Notes(Plugin):
        id = "book-notes-test"

        def on_book_deleted(self, ctx: Context, book: Book, series: Series, /) -> None:
            heard.append((book.id, series.id, ctx.db.query(Book.id).filter_by(id=book.id).count()))

    _, sid, ids = series("Delete Hooked")
    for p in (Broken(), Notes()):
        manager.plugins[p.id] = p
        manager.disabled.add(p.id)  # switched off: it may have data about the book all the same
    try:
        assert delete(client, sid, ids["ch02.zip"]).status_code == 200
    finally:
        for pid in (Broken.id, Notes.id):
            del manager.plugins[pid]
            manager.disabled.discard(pid)
    assert heard == [(ids["ch02.zip"], sid, 1)]


def test_it_goes_ahead_of_a_running_scan(client, series):
    from app.scanner import walker

    _, sid, ids = series("Delete Ahead")
    with walker._full_scan:  # a full scan that pauses: it lets _lock go for who waits
        assert delete(client, sid, ids["ch01.zip"]).status_code == 200
