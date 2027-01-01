"""Several series put in one folder (Needs attention → Same match): app/scanner/merging.py and its routes."""

import errno
import os
import shutil
import time

import pytest

from app import activity
from app.db import SessionLocal, get_setting, set_setting
from app.metadata import picks
from app.models import (
    Book,
    Bookmark,
    Library,
    PluginSeriesData,
    Progress,
    Series,
    SeriesState,
    SeriesTag,
    SeriesTotal,
    Tag,
)
from app.scanner import merging, walker
from tests.conftest import TMP, make_zip, png

ROOT, OTHER = TMP / "merge", TMP / "merge-other"
NAME = "[oda eiichiro] one piece"


def wait_for_scan():
    deadline = time.monotonic() + 30
    while walker.status["running"] or walker.status["waiting"] or walker._lock.locked():
        assert time.monotonic() < deadline, "the scan didn't finish"
        time.sleep(0.02)


def shown():
    """{name: series id} of the two folders' series that aren't hidden."""
    with SessionLocal() as db:
        rows = db.query(Series).join(Library, Library.id == Series.library_id)
        rows = rows.filter(Library.root_path.in_([str(ROOT), str(OTHER)]), Series.missing_since.is_(None))
        return {s.folder_name: s.id for s in rows}


def add_folder(client, root, **options):
    wait_for_scan()
    lib = client.post("/api/libraries", json={"root_path": str(root)}).json()["id"]
    wait_for_scan()
    if options:
        assert client.patch(f"/api/libraries/{lib}", json=options).status_code == 200
        wait_for_scan()
    return lib


@pytest.fixture
def pair(client):
    """(the one matched by hand, the other): a folder with two volumes, and one with a third and loose pages."""
    make_zip(ROOT / "One Piece" / "One Piece v01.cbz")
    make_zip(ROOT / "One Piece" / "One Piece v02.cbz")
    make_zip(ROOT / "OP rest" / "sub" / "One Piece v03.cbz")
    (ROOT / "OP rest" / "Vol 4").mkdir()
    (ROOT / "OP rest" / "Vol 4" / "1.png").write_bytes(png((9, 9, 9)))
    libs = [add_folder(client, ROOT, root_files=True)]
    ids = shown()
    with SessionLocal() as db:
        for name, status in (("One Piece", "manual"), ("OP rest", "auto")):
            s = db.get_one(Series, ids[name])
            s.title_english, s.match_status = "One Piece", status
            s.authors = [{"name": "Some Editor", "role": "Editor"}, {"name": "Oda Eiichiro", "role": "Story & Art"}]
            s.set_external_id("anilist", 30013)
        db.commit()
    yield ids["One Piece"], ids["OP rest"]
    wait_for_scan()
    libs += [x["id"] for x in client.get("/api/libraries").json() if x["root_path"] == str(OTHER)]
    for lib in libs:
        client.delete(f"/api/libraries/{lib}")
    for root in (ROOT, OTHER):
        shutil.rmtree(root, ignore_errors=True)


def books(sid):
    with SessionLocal() as db:
        found = db.query(Book).filter(Book.series_id == sid, Book.missing_since.is_(None)).order_by(Book.sort_index)
        return [(b.id, b.path, b.volume) for b in found]


def merge(client, ids, name=NAME):
    return client.post("/api/merge-series", json={"ids": list(ids), "name": name})


def test_the_name_to_start_with(client, pair):
    info = client.get("/api/merge-series", params={"ids": pair}).json()
    assert info == {"name": NAME, "root": str(ROOT), "can_merge": True, "reason": None}
    assert client.get("/api/merge-series", params={"ids": pair[:1]}).status_code == 422
    assert client.get("/api/merge-series", params={"ids": [pair[0], pair[0]]}).status_code == 400
    assert client.get("/api/merge-series", params={"ids": [pair[0], 999999]}).status_code == 404


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("Re:Zero", "Re-Zero"),
        ("Fate: Zero / What?", "Fate - Zero - What"),
        ("Dr. Stone...", "Dr. Stone"),
        ('"Oshi no Ko"', "'Oshi no Ko'"),
        ("x" * 300, "x" * merging.MAX_BYTES),
    ],
)
def test_a_title_as_a_folder_name(title, name):
    assert merging.plain_name(title) == name
    assert merging.check_name(name) == name


def test_they_become_one_series_and_keep_their_progress(client, pair, monkeypatch):
    stays, goes = pair
    before = {b: (path, vol) for b, path, vol in books(stays) + books(goes)}
    read = books(goes)[0][0]
    with SessionLocal() as db:
        db.add_all([Progress(book_id=read, page=2, completed=True), Bookmark(book_id=read, page=1, note="here")])
        db.add(SeriesState(user_id=1, series_id=goes, favorite=True, reading_status="on_hold"))
        tag = db.query(Tag).filter_by(name="merge-test").one_or_none() or Tag(name="merge-test", kind="custom")
        db.add(tag)
        db.flush()
        db.add(SeriesTag(series_id=goes, tag_id=tag.id))
        db.add_all(PluginSeriesData(series_id=s, plugin="p", key=k, value=s) for s, k in ((stays, "a"), (goes, "a")))
        db.add(PluginSeriesData(series_id=goes, plugin="p", key="b", value=goes))
        set_setting(db, "attention_ignored", [f"same:{min(pair)}-{max(pair)}", "gap:999999"])
        db.commit()
    logged = []
    monkeypatch.setattr(activity, "log", lambda kind, *a, **kw: logged.append((kind, a, kw)))

    answer = merge(client, pair)
    new = ROOT / NAME
    assert answer.json() == {"id": stays, "folder": str(new), "moved": 2}

    assert sorted(p.name for p in ROOT.iterdir()) == [NAME]
    assert sorted(p.name for p in new.iterdir()) == ["OP rest", "One Piece"]
    assert shown() == {NAME: stays}
    after = books(stays)
    assert [vol for _, _, vol in after] == [1, 2, 3, 4]  # one order
    assert {b for b, _, _ in after} == set(before)  # the same books
    assert all(os.path.exists(path) for _, path, _ in after)
    with SessionLocal() as db:
        assert db.get(Series, goes) is None
        assert db.query(Progress).filter_by(book_id=read).one().completed
        assert db.query(Bookmark).filter_by(book_id=read).one().note == "here"
        state = db.query(SeriesState).filter_by(series_id=stays, user_id=1).one()
        assert state.favorite and state.reading_status == "on_hold"
        assert db.query(SeriesTag).join(Tag).filter(SeriesTag.series_id == stays, Tag.name == "merge-test").count() == 1
        kept = db.query(PluginSeriesData).filter_by(series_id=stays, plugin="p")
        assert {x.key: x.value for x in kept} == {"a": stays, "b": goes}
        assert get_setting(db, "attention_ignored") == ["gap:999999"]
        assert db.get_one(SeriesTotal, stays).total == 4
    page = client.get(f"/api/series/{stays}").json()
    assert page["title"] == "One Piece" and page["match_status"] == "manual"
    assert client.get(f"/api/books/{read}/thumbnail").status_code == 200
    assert client.get("/api/attention").json()["same"] == []
    [(_, (summary,), entry)] = [x for x in logged if x[0] == "series.merged"]
    assert summary == NAME and entry["details"]["count"] == 2

    walker.scan_all()  # finds nothing new, and hides nothing
    assert shown() == {NAME: stays} and books(stays) == after
    assert walker.status["new_books"] == walker.status["missing_books"] == walker.status["changed_books"] == 0


@pytest.mark.parametrize(
    ("by_hand", "read", "after"),
    [
        (("completed", None), (0, 0), None),  # the other's books are unread
        (("completed", None), (0, 1), None),
        (("completed", None), (0, 2), "completed"),
        (("completed", "completed"), (0, 0), "completed"),
        ((None, "completed"), (0, 0), None),
        ((None, "plan_to_read"), (1, 0), None),  # being read
        (("plan_to_read", None), (0, 1), None),
        ((None, "plan_to_read"), (0, 0), "plan_to_read"),
        (("dropped", None), (0, 0), "dropped"),
        (("dropped", "on_hold"), (0, 0), None),
    ],
)
def test_the_status_by_hand(client, pair, by_hand, read, after):
    """Kept when it's true of both; else the books say it."""
    with SessionLocal() as db:
        for sid, status, n in zip(pair, by_hand, read, strict=True):
            if status:
                db.add(SeriesState(user_id=1, series_id=sid, reading_status=status))
            db.add_all(Progress(book_id=b, completed=True) for b, _, _ in books(sid)[:n])
        db.commit()
    assert merge(client, pair).status_code == 200
    page = client.get(f"/api/series/{pair[0]}").json()
    assert page["manual_reading_status"] == after
    assert page["reading_status"] == (after or ("reading" if any(read) else "unread"))


def test_placed_first_in_the_one_that_goes_is_not_first_of_all(client, pair):
    last = books(pair[1])[-1][0]  # volume 4
    with SessionLocal() as db:
        db.get_one(Book, last).sort_override = 0
        db.commit()
    assert merge(client, pair).status_code == 200
    assert [vol for _, _, vol in books(pair[0])] == [1, 2, 3, 4]


def test_without_a_title_it_is_sorted_by_the_new_folder(client, pair):
    with SessionLocal() as db:
        db.get_one(Series, pair[0]).title_english = None
        db.commit()
    assert merge(client, pair, "New Name").status_code == 200
    with SessionLocal() as db:
        assert db.get_one(Series, pair[0]).sort_title == "new name"


@pytest.mark.parametrize("name", [NAME, "New 3 Name"])
def test_plugins_hear_of_the_scan_once(client, pair, monkeypatch, name):
    scanned = []
    real = walker.plugins.run_hook

    def run_hook(db, hook, *a):
        if hook == "on_series_scanned":
            scanned.append((a[0].id, len(a[1])))
        return real(db, hook, *a)

    if name != NAME:  # its numbers are others after the move
        with SessionLocal() as db:
            db.query(Book).filter(Book.series_id == pair[1]).update({"volume": 99})
            db.commit()
    monkeypatch.setattr(walker.plugins, "run_hook", run_hook)
    assert merge(client, pair, name).status_code == 200
    assert scanned == [(pair[0], 4)]


@pytest.mark.parametrize("which", [0, 1])
def test_into_the_folder_one_of_them_has(client, pair, which):
    name = ("One Piece", "OP rest")[which]
    answer = merge(client, pair, name)
    assert answer.json() == {"id": pair[0], "folder": str(ROOT / name), "moved": 1}
    assert shown() == {name: pair[0]}
    assert [vol for _, _, vol in books(pair[0])] == [1, 2, 3, 4]
    assert [p.name for p in ROOT.iterdir()] == [name]


def test_a_series_that_is_one_file(client, pair):
    make_zip(ROOT / "One Piece v05.cbz")
    walker.scan_all()
    one = shown()["One Piece v05"]
    assert merge(client, (*pair, one)).status_code == 200
    assert (ROOT / NAME / "One Piece v05.cbz").is_file()
    assert [vol for _, _, vol in books(pair[0])] == [1, 2, 3, 4, 5]
    assert shown() == {NAME: pair[0]}


def test_the_same_name_in_two_library_folders(client, pair):
    make_zip(OTHER / "One Piece" / "One Piece v06.cbz")
    add_folder(client, OTHER)
    with SessionLocal() as db:
        other = db.query(Series.id).filter_by(folder_path=str(OTHER / "One Piece")).scalar()
    assert merge(client, (pair[0], other)).status_code == 200
    assert sorted(p.name for p in (ROOT / NAME).iterdir()) == ["One Piece", "One Piece (2)"]
    assert [vol for _, _, vol in books(pair[0])] == [1, 2, 6]
    assert list(OTHER.iterdir()) == []


def unchanged(pair):
    assert shown() == {"One Piece": pair[0], "OP rest": pair[1]}
    assert sorted(p.name for p in ROOT.iterdir()) == ["OP rest", "One Piece"]
    assert all(os.path.exists(path) for sid in pair for _, path, _ in books(sid))


@pytest.mark.parametrize(
    "name", ["", "  ", "a/b", "..", ".hidden", "a\\b", "what?", "CON", "@eaDir", "dot.", "x" * 201]
)
def test_names_that_are_no_folder(client, pair, name):
    assert merge(client, pair, name).status_code == 400
    unchanged(pair)


@pytest.mark.parametrize("name", ["..", "../elsewhere", ".", str(TMP / "elsewhere")])
def test_never_outside_the_library_folder(client, pair, monkeypatch, name):
    """Also when the check of the name lets one through."""
    monkeypatch.setattr(merging, "check_name", lambda n: n)
    assert merge(client, pair, name).status_code == 400
    assert not (TMP / "elsewhere").exists()
    unchanged(pair)


def test_a_folder_that_is_there_already(client, pair):
    (ROOT / "Taken").mkdir()
    r = merge(client, pair, "Taken")
    assert r.status_code == 400 and "Taken" in r.json()["detail"]
    (ROOT / "Taken").rmdir()
    unchanged(pair)


def test_one_that_cannot_be_moved_leaves_everything(client, pair, monkeypatch):
    real, last = os.rename, str(ROOT / "OP rest")

    def rename(old, new):
        if str(old) == last:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real(old, new)

    monkeypatch.setattr(merging.os, "rename", rename)
    r = merge(client, pair)
    assert r.status_code == 400 and "another drive" in r.json()["detail"]
    unchanged(pair)


def test_a_failed_save_puts_the_files_back(client, pair, monkeypatch):
    def broken(*_args):
        raise RuntimeError("no")

    monkeypatch.setattr(merging, "forget", broken)
    with pytest.raises(RuntimeError):
        merging.merge_series(pair, NAME)
    unchanged(pair)
    assert not walker._lock.locked()


def test_read_only_folder_is_explained(client, pair, monkeypatch):
    monkeypatch.setattr(merging, "read_only_mount", lambda _path: True)
    info = client.get("/api/merge-series", params={"ids": pair}).json()
    assert info["can_merge"] is False and ":ro" in info["reason"]
    assert merge(client, pair).status_code == 400
    unchanged(pair)


def test_plugins_and_picks_forget_the_one_that_goes(client, pair, monkeypatch):
    seen, forgotten = [], []
    real = merging.plugins.run_hook

    def run_hook(db, hook, *a):
        if hook == "on_series_deleted":
            seen.append((a[0].id, len(a[0].books)))
        return real(db, hook, *a)

    monkeypatch.setattr(merging.plugins, "run_hook", run_hook)
    monkeypatch.setattr(picks, "forget", forgotten.append)
    assert merge(client, pair).status_code == 200
    assert seen == [(pair[1], 2)] and forgotten == [pair[1]]
