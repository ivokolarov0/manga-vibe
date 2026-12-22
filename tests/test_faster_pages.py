"""Posters kept for a year (#544), one stylesheet (#545), book labels asked for at once (#546), many series
marked read together (#547) and a book's neighbours by a query of their own (#549)."""

import os
import re
import shutil

import pytest

from app import config, posters, styles, users
from app.api.common import neighbours, visible_books_query
from app.db import SessionLocal
from app.models import Book, Progress, Series
from app.plugins import manager
from app.scanner import walker
from tests.conftest import TMP, make_zip, png
from tests.test_performance import Queries

NAMES = [f"Fast {n}" for n in range(1, 7)]


@pytest.fixture
def series(client):
    """Six series of four books: {id: [book ids in reading order]}."""
    for name in NAMES:
        for n in range(1, 5):
            make_zip(TMP / "manga" / name / f"{name} ch{n:02d}.zip")
    walker.scan_all()
    with SessionLocal() as db:
        found = db.query(Series).filter(Series.folder_name.in_(NAMES), Series.missing_since.is_(None))
        out = {s.id: [b.id for b in visible_books_query(db, s.id)] for s in found.order_by(Series.id)}
    assert [len(books) for books in out.values()] == [4] * 6
    yield out
    client.post("/api/series/bulk", json={"ids": list(out), "action": "unread"})
    for name in NAMES:
        shutil.rmtree(TMP / "manga" / name)
    walker.scan_all()


def progress(book_ids, user_id=1):
    with SessionLocal() as db:
        rows = db.query(Progress).filter(Progress.book_id.in_(book_ids), Progress.user_id == user_id)
        return {p.book_id: (p.completed, p.page, p.device) for p in rows}


# ---------------------------------------------------------------- posters (#544)


def upload(client, sid, color):
    r = client.post(f"/api/series/{sid}/poster/upload", files={"file": ("p.png", png(color), "image/png")})
    assert r.status_code == 200
    s = client.get(f"/api/series/{sid}").json()
    return s["poster"], s["poster_large"]


def test_a_poster_is_kept_for_a_year_and_a_new_one_shows_at_once(client, series):
    sid = next(iter(series))
    first = upload(client, sid, (200, 10, 10))
    bodies = []
    for url in first:
        r = client.get(url)
        assert "immutable" in r.headers["cache-control"] and "private" in r.headers["cache-control"]
        bodies.append(r.content)
        again = client.get(url, headers={"If-None-Match": r.headers["etag"]})
        assert again.status_code == 304 and not again.content
        assert "immutable" in again.headers["cache-control"] and again.headers["etag"] == r.headers["etag"]
        assert client.get(url, headers={"If-None-Match": 'W/"other"'}).status_code == 200

    second = upload(client, sid, (10, 10, 200))  # within the same second
    for old, new, body in zip(first, second, bodies, strict=True):
        assert old != new and client.get(new).content != body
        # what's served under an address that isn't the poster's now isn't kept
        assert client.get(old).headers["cache-control"] == "private, max-age=86400"
    assert client.get(f"/api/series/{sid}/poster").headers["cache-control"] == "private, max-age=86400"


def test_a_fallback_poster_is_asked_for_again(client, series):
    sid = list(series)[-1]  # one no other test gives a poster
    r = client.get(client.get(f"/api/series/{sid}").json()["poster"])  # its first book's thumbnail
    assert r.status_code == 200 and r.headers["cache-control"] == "private, max-age=86400"
    # a poster of its own whose file is lost
    url = upload(client, sid, (1, 200, 1))[0]
    for path in posters.poster_files(sid):
        path.unlink()
    assert client.get(url).headers["cache-control"] == "private, max-age=86400"


def test_the_small_poster_is_in_place_before_the_version_changes(client, monkeypatch):
    order, real = [], os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (order.append(b.name), real(a, b)))
    posters.write_poster(990100, b"big", b"small")
    assert order == ["990100_sm.webp", "990100.jpg"]
    posters.delete_poster_files(990100)


# ---------------------------------------------------------------- one stylesheet (#545)


def css_files():
    return sorted((config.STATIC_DIR / "css").rglob("*.css"))


def test_the_styles_are_one_file(client):
    r = client.get("/static/css/main.css")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/css")
    css = r.text
    assert "@import" not in css and "/*" not in css
    assert css.startswith("@layer tokens, base, kit, layout, components, pages, reader;")
    for f in css_files():  # every part is in it, whole
        body = styles.COMMENT.sub("", f.read_text(encoding="utf-8"))
        lines = [line.strip() for line in body.splitlines() if line.strip() and "@import" not in line]
        assert "\n".join(lines) in "\n".join(line.strip() for line in css.splitlines()), f.name
    # the addresses in it count from css/, whichever file they were in
    for address in re.findall(r'url\("([^"]+)"\)', css):
        assert address.startswith("data:") or (config.STATIC_DIR / "css" / address).resolve().is_file(), address
    same = client.get("/static/css/main.css", headers={"If-None-Match": r.headers["etag"]})
    assert same.status_code == 304


def test_no_comment_mark_in_a_css_string():
    """Comments are cut out without reading the CSS properly, so a string may not have their marks."""
    for f in css_files():
        css = styles.COMMENT.sub("", f.read_text(encoding="utf-8"))
        assert "/*" not in css and "*/" not in css, f.name
        assert not re.search(r"\"[^\"\n]*/\*[^\"\n]*\"", f.read_text(encoding="utf-8")), f.name


def test_your_own_styles_come_last(client):
    for page in ("/", "/kit"):
        sheets = re.findall(r'<link rel="stylesheet" href="([^"]+)"', client.get(page).text)
        assert sheets == ["/static/css/main.css", "/custom.css"], page


def test_a_changed_part_is_picked_up(tmp_path, monkeypatch):
    (tmp_path / "css").mkdir()
    (tmp_path / "css" / "main.css").write_text('@layer a;\n@import url("one.css");\n', encoding="utf-8")
    part = tmp_path / "css" / "one.css"
    part.write_text("/* note */\n@layer a { p { color: red } }\n", encoding="utf-8")
    monkeypatch.setattr(config, "STATIC_DIR", tmp_path)
    assert styles.stylesheet() == "@layer a;\n@layer a { p { color: red } }\n"
    part.write_text("@layer a { p { color: blue } }\n", encoding="utf-8")
    os.utime(part, (1, 1))
    assert "blue" in styles.stylesheet()


# ---------------------------------------------------------------- labels (#546)


def test_who_labels_books_is_looked_up_once_for_a_list(client, series, monkeypatch):
    asked, real = [], manager.doing
    monkeypatch.setattr(manager, "doing", lambda job: (asked.append(job), real(job))[1])
    books = client.get(f"/api/series/{next(iter(series))}/books").json()
    assert [b["label"] for b in books] == ["Ch 1", "Ch 2", "Ch 3", "Ch 4"]
    assert asked.count("book:label") == 1


# ---------------------------------------------------------------- many series read or unread (#547)


@pytest.fixture
def events(client, monkeypatch):
    heard = []
    monkeypatch.setattr(manager, "emit", lambda hook, *args: heard.append((hook, *args)))
    return heard


def test_many_series_are_marked_together(client, series, events):
    ids = list(series)
    counts = []
    for some in (ids[:1], ids):
        client.post("/api/series/bulk", json={"ids": ids, "action": "unread"})
        with Queries() as q:
            assert client.post("/api/series/bulk", json={"ids": some, "action": "read"}).json()["done"] == len(some)
        counts.append(q.n)
    assert counts[0] == counts[1]  # as many for six as for one


def test_plugins_hear_the_same_as_for_one_series(client, series, events):
    (a, books_a), (b, books_b), (c, books_c) = list(series.items())[:3]
    client.put(f"/api/books/{books_a[1]}/progress", json={"page": 0, "completed": True})
    client.post(f"/api/series/{c}/mark-read")
    events.clear()
    client.post("/api/series/bulk", json={"ids": [b, a, c], "action": "read"})  # in the order they were picked
    assert events == [
        *(("on_book_completed", x) for x in books_b),
        ("on_series_status_changed", b, "unread", "completed"),
        *(("on_book_completed", x) for x in books_a if x != books_a[1]),
        ("on_series_status_changed", a, "reading", "completed"),
    ]
    events.clear()
    client.post("/api/series/bulk", json={"ids": [a, b], "action": "unread"})
    assert events == [
        ("on_series_status_changed", a, "completed", "unread"),
        ("on_series_status_changed", b, "completed", "unread"),
    ]


def test_marking_changes_only_what_it_should(client, series):
    (sid, books), (other, other_books) = list(series.items())[:2]
    client.put(f"/api/books/{books[0]}/progress", json={"page": 1, "device": "tab-1", "reader": True})
    client.patch(f"/api/books/{books[3]}", json={"hidden": True})
    with SessionLocal() as db:  # another person's place
        db.add(Progress(user_id=77, book_id=books[0], page=1))
        db.commit()
    try:
        client.post("/api/series/bulk", json={"ids": [sid], "action": "read"})
        assert progress(books) == dict.fromkeys(books[:3], (True, 2, None))  # not the hidden one
        assert progress(books, 77) == {books[0]: (False, 1, None)} and progress(other_books) == {}
        with SessionLocal() as db:  # the last in reading order is the newest
            rows = db.query(Progress).filter(Progress.book_id.in_(books), Progress.user_id == users.OWNER.id)
            assert [p.book_id for p in rows.order_by(Progress.updated_at, Progress.id)] == books[:3]
        client.post("/api/series/bulk", json={"ids": [sid], "action": "unread"})
        assert progress(books) == {} and progress(books, 77) == {books[0]: (False, 1, None)}
        assert client.get(f"/api/series/{sid}").json()["reading_status"] == "unread"
    finally:
        client.patch(f"/api/books/{books[3]}", json={"reset": True})
        with SessionLocal() as db:
            db.query(Progress).filter_by(user_id=77).delete()
            db.commit()


def test_mark_previous_as_read(client, series):
    (sid, books), (_, other_books) = list(series.items())[:2]
    r = client.post(f"/api/series/{sid}/mark-read?before_book={books[2]}")
    assert r.json() == {"ok": True, "count": 2} and set(progress(books)) == set(books[:2])
    assert client.post(f"/api/series/{sid}/mark-read?before_book={books[0]}").json()["count"] == 0
    assert client.post(f"/api/series/{sid}/mark-read?before_book={other_books[0]}").status_code == 404
    assert progress(other_books) == {}


# ---------------------------------------------------------------- next and previous (#549)


def test_neighbours_are_the_ones_in_reading_order(client, series):
    books = next(iter(series.values()))

    def around():
        with SessionLocal() as db:
            found = [neighbours(db, db.get_one(Book, x)) for x in books]
            return [(p.id if p else None, n.id if n else None) for p, n in found]

    def change(book_id, **values):
        with SessionLocal() as db:
            book = db.get_one(Book, book_id)
            for name, value in values.items():
                setattr(book, name, value)
            db.commit()

    a, b, c, d = books
    assert around() == [(None, b), (a, c), (b, d), (c, None)]
    got = client.get(f"/api/books/{b}").json()
    assert got["prev"] == {"id": a, "label": "Ch 1"} and got["next"] == {"id": c, "label": "Ch 3"}

    change(c, error="broken")  # skipped, and has none itself
    assert around() == [(None, b), (a, d), (None, None), (b, None)]
    change(c, error=None, hidden=True)
    assert around() == [(None, b), (a, d), (None, None), (b, None)]
    change(c, hidden=False)
    with SessionLocal() as db:
        place = db.get_one(Book, a).sort_index
    for x in books:  # the same place: by id, as in the list
        change(x, sort_index=place)
    order = sorted(books)
    assert [x["id"] for x in client.get(f"/api/series/{next(iter(series))}/books").json()] == order
    assert dict(zip(books, around(), strict=True))[order[1]] == (order[0], order[2])
    client.post(f"/api/series/{next(iter(series))}/rescan")
    assert around() == [(None, b), (a, c), (b, d), (c, None)]
