"""Numbers and picture files that aren't what the app expects: a chapter range of billions (#540), lost
thumbnails (#541), half-written pictures (#542), and Infinity or NaN as a number (#543)."""

import os
import shutil
import threading
from pathlib import Path

import pytest

from app import config, images
from app.api.common import BookNumbers, collection_of, covered_chapters, numbering
from app.db import SessionLocal
from app.models import Book, Series
from app.scanner import walker
from app.scanner.parser import parse
from tests.conftest import TMP, make_zip, png

HUGE = 2_000_000_000


@pytest.fixture
def series(client):
    """A series of its own with three books: {"id", "books": [ids]}."""
    folder = TMP / "manga" / "Lost And Odd"
    for n in (1, 2, 3):
        make_zip(folder / f"Lost And Odd ch{n:02d}.zip")
    walker.scan_all()
    with SessionLocal() as db:
        s = db.query(Series).filter_by(folder_name="Lost And Odd").one()
        books = [b.id for b in db.query(Book).filter_by(series_id=s.id).order_by(Book.sort_index)]
        yield {"id": s.id, "books": books}
    shutil.rmtree(folder)
    walker.scan_all()


def chapters(*spans):
    return [BookNumbers(None, first, last, False) for first, last in spans]


# ---------------------------------------------------------------- chapter ranges (#540)


def test_ranges_are_merged_not_counted_out():
    assert covered_chapters(chapters((4, 6), (1, 3), (9, None))) == [[1, 6], [9, 9]]
    assert covered_chapters(chapters((1, 10), (3, 4), (8, 12))) == [[1, 12]]  # one inside another, one overlapping
    assert covered_chapters(chapters((2.5, None), (3, None), (3, None))) == [[2, 3]]
    assert covered_chapters(chapters((10, 5))) == [] and covered_chapters([]) == []


def test_a_range_of_billions_takes_no_memory():
    num = numbering(chapters((5, HUGE), (1, None)))  # filled up the memory before
    assert num["chapters"] == num["have"] == [[1, 1], [5, HUGE]]
    assert collection_of(Series(chapters_total=10, publication_status="FINISHED"), num)["owned"] == 7


def test_a_range_no_file_can_have_is_read_as_its_first_chapter():
    p = parse("Foo ch 5-2000000000.zip")
    assert (p.chapter, p.chapter_end, p.volume) == (5, None, None)
    p = parse("Foo ch 1-1100.zip")  # a whole long series in one file
    assert (p.chapter, p.chapter_end) == (1, 1100)


# ---------------------------------------------------------------- lost thumbnails (#541)


def test_a_lost_thumbnail_is_a_404_until_the_next_scan(client, series):
    first, second, _ = series["books"]
    thumb = config.THUMBS_DIR / f"{first}.webp"
    thumb.unlink()
    assert client.get(f"/api/books/{first}/thumbnail").status_code == 404
    poster = client.get(f"/api/series/{series['id']}/poster")
    assert poster.status_code == 200 and poster.headers["content-type"] == "image/png"  # the empty picture
    assert client.get(f"/api/books/{second}/thumbnail").status_code == 200

    walker.scan_all()  # the book's file hasn't changed
    assert client.get(f"/api/books/{first}/thumbnail").content == thumb.read_bytes()
    assert client.get(f"/api/series/{series['id']}/poster").content == thumb.read_bytes()


def test_a_lost_poster_falls_back_to_the_first_page(client, series):
    with SessionLocal() as db:
        db.get_one(Series, series["id"]).poster_path = str(config.COVERS_DIR / "gone.jpg")
        db.commit()
    for size in ("", "?size=sm"):
        r = client.get(f"/api/series/{series['id']}/poster{size}")
        assert r.status_code == 200 and r.content == (config.THUMBS_DIR / f"{series['books'][0]}.webp").read_bytes()


def test_a_thumbnail_that_cant_be_made_now_is_tried_again(client, series, monkeypatch):
    book = series["books"][0]
    thumb = config.THUMBS_DIR / f"{book}.webp"
    thumb.unlink()

    def full(data, book_id):
        raise OSError("No space left on device")

    with monkeypatch.context() as m:
        m.setattr(images, "make_thumbnail", full)
        walker.scan_all()
    assert not thumb.exists()
    walker.scan_all()
    assert thumb.is_file()


# ---------------------------------------------------------------- half-written pictures (#542)


def cached(book_id, page=png((1, 2, 3))):
    return images.cached_resized_page(book_id, 0, 200, 1.0, lambda: page)


def files_of(folder: Path):
    return sorted(p.name for p in folder.iterdir())


def test_a_write_cut_off_halfway_leaves_no_picture(client, monkeypatch):
    whole = cached(990001)
    real = Path.write_bytes

    def cut_off(self, data):
        real(self, data[:20])
        raise OSError("No space left on device")

    with monkeypatch.context() as m:
        m.setattr(Path, "write_bytes", cut_off)
        assert cached(990002) == whole  # still shown, only not kept
        with pytest.raises(OSError, match="No space"):
            images.make_thumbnail(png((1, 2, 3)), 990002)
    assert files_of(config.PAGES_DIR / "990002") == []
    assert not list(config.THUMBS_DIR.glob("990002*"))
    assert cached(990002) == whole and len(files_of(config.PAGES_DIR / "990002")) == 1


def test_a_failed_write_keeps_the_old_thumbnail(client, monkeypatch):
    path = Path(images.make_thumbnail(png((1, 2, 3)), 990003))
    old = path.read_bytes()
    monkeypatch.setattr(images.time, "sleep", lambda s: None)

    def refused(src, dst):
        raise PermissionError("in use")

    with monkeypatch.context() as m:
        m.setattr(os, "replace", refused)
        with pytest.raises(PermissionError):
            images.make_thumbnail(png((200, 2, 3)), 990003)
    assert path.read_bytes() == old and files_of(config.THUMBS_DIR).count("990003.webp") == 1
    assert not list(config.THUMBS_DIR.glob("990003*.tmp"))
    path.unlink()


def test_a_picture_being_read_is_replaced_a_moment_later(client, monkeypatch):
    real, tries = os.replace, []

    def busy_twice(src, dst):
        tries.append(dst)
        if len(tries) < 3:
            raise PermissionError("in use")
        real(src, dst)

    monkeypatch.setattr(os, "replace", busy_twice)
    path = Path(images.make_thumbnail(png((1, 2, 3)), 990004))
    assert len(tries) == 3 and path.is_file()
    path.unlink()


def test_the_same_page_asked_for_at_once_is_whole_every_time(client):
    out = []
    threads = [threading.Thread(target=lambda: out.append(cached(990005))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(out) == 8 and len(set(out)) == 1
    assert len(files_of(config.PAGES_DIR / "990005")) == 1  # and no temporary files


# ---------------------------------------------------------------- Infinity and NaN (#543)


@pytest.mark.parametrize("value", ["Infinity", "-Infinity", "NaN", "1e999", "-1"])
def test_numbers_that_break_the_list_are_refused(client, series, value):
    book, json = series["books"][0], {"content-type": "application/json"}

    def patch(url, body):
        return client.patch(url, content=body, headers=json)

    volume, chapter = "The volume can't be below 0", "The chapter can't be below 0"
    for body, text in (
        (f'{{"volume": {value}}}', volume),
        (f'{{"chapter": {value}}}', chapter),
        (f'{{"chapter": 1, "chapter_end": {value}}}', chapter),
    ):
        r = patch(f"/api/books/{book}", body)
        assert r.status_code == 400 and r.json()["detail"] == text
    r = patch(f"/api/series/{series['id']}/books", f'{{"ids": [{book}], "volume": {value}}}')
    assert r.status_code == 400 and r.json()["detail"] == volume
    listed = client.get(f"/api/series/{series['id']}/books").json()
    assert [b["label"] for b in listed] == ["Ch 1", "Ch 2", "Ch 3"]
    assert client.patch(f"/api/books/{book}", json={"volume": 0, "chapter": 0}).status_code == 200  # 0 is a number
    client.patch(f"/api/books/{book}", json={"reset": True})
