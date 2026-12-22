"""The guards in front of the routes (app/guards.py): a series, book or link however its id is written, and the
names the server answers to."""

import pytest

from app import config, guards, users
from app.db import SessionLocal
from app.models import Book, Link, Series
from app.plugins.builtin import content_limits as cl
from app.plugins.builtin.libraries import core as shelves

from .test_accounts import A, accounts_on  # noqa: F401 - a fixture

L = "/api/plugins/libraries/api"
C = "/api/plugins/content-limits/api"


def spellings(item_id: int) -> list[str]:
    """The ways of writing an id that FastAPI's routes take."""
    return [
        f"{item_id}",
        f"+{item_id}",
        f"%2B{item_id}",
        f"{item_id}.0",
        f"%20{item_id}",
        f"0{item_id}",
        f"0_{item_id}",
    ]


def addresses(sid: int, bid: int, lid: int) -> list[str]:
    """Every kind of thing the guards refuse, in every spelling."""
    out = [f"/api/series/{i}{rest}" for i in spellings(sid) for rest in ("", "/books", "/poster", "/bookmarks")]
    out += [f"/api/books/{i}{rest}" for i in spellings(bid) for rest in ("", "/pages/0", "/thumbnail", "/progress")]
    return out + [f"/api/links/{i}/icon" for i in spellings(lid)]


@pytest.fixture
def item(client):
    """(series, book, link) ids of one series."""
    with SessionLocal() as db:
        book = db.query(Book).join(Series).filter(Series.folder_name == "Hana to Akuma", Book.error.is_(None)).first()
        assert book is not None
        link = Link(series_id=book.series_id, site="x", url="https://x.example/")
        db.add(link)
        db.commit()
        ids = book.series_id, book.id, link.id
    yield ids
    with SessionLocal() as db:
        db.query(Link).filter(Link.id == ids[2]).delete()
        db.commit()


def test_an_id_is_read_as_the_route_reads_it(client, item):
    sid = item[0]
    for i in spellings(sid):
        r = client.get(f"/api/series/{i}")
        assert r.status_code in (200, 422), i  # not one the guards have to know about, or the same series
        if r.status_code == 200:
            assert r.json()["id"] == sid
    assert guards.item_of("/api/books/+3/pages/0") == guards.item_of("/api/books/3.0") == ("books", 3)
    for path in ("/api/series", "/api/series/bulk", "/api/series/3x", "/api/plugins/x/api/series/3", "/api/books/"):
        assert guards.item_of(path) is None, path


def test_a_locked_library_stays_locked_however_the_id_is_written(client, item):
    shelf = client.post(f"{L}/shelves", json={"name": "Guarded"}).json()["id"]
    sid = item[0]
    with SessionLocal() as db:
        old = db.get_one(Series, sid).shelf_id
        db.get_one(Series, sid).shelf_id = shelf
        db.get_one(shelves.Shelf, shelf).password_hash = shelves.hash_password("secret")
        db.commit()
    shelves.invalidate()
    shelves.protected_hint = None
    try:
        for path in addresses(*item):
            assert client.get(path).status_code in (403, 422), path
        assert client.get(f"/api/series/+{sid}").status_code == 403
        assert client.post(f"/api/series/{sid}.0/mark-read").status_code == 403  # changes too
    finally:
        with SessionLocal() as db:
            db.get_one(Series, sid).shelf_id = old
            db.delete(db.get_one(shelves.Shelf, shelf))
            db.commit()
        shelves.invalidate()
    assert client.get(f"/api/series/{sid}").status_code == 200


def test_an_accounts_limits_hold_however_the_id_is_written(client, accounts_on, item):
    kid = accounts_on
    client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret-1"})
    uid = client.post(f"{A}/accounts", json={"name": "Kid", "password": "secret-2"}).json()["id"]
    assert kid.post(f"{A}/login", json={"name": "Kid", "password": "secret-2"}).status_code == 200
    sid = item[0]
    assert kid.get(f"/api/series/+{sid}").status_code == 200
    # the highest content rating (#404): the series has none, and those are hidden
    assert client.put(f"{C}/limits/{uid}", json={"max": "safe", "unrated": "hide"}).status_code == 200
    assert client.put(f"{C}/series/{sid}", json={"rating": "mature"}).status_code == 200
    try:
        for path in addresses(*item):
            assert kid.get(path).status_code in (403, 422), path
        assert kid.get(f"/api/series/+{sid}").status_code == 403
    finally:
        client.put(f"{C}/limits/{uid}", json={"max": None})
        client.put(f"{C}/series/{sid}", json={"rating": None})
        cl.invalidate()
    # the libraries it sees: none
    assert client.put(f"{L}/access/{uid}", json={"shelves": []}).status_code == 200
    for path in addresses(*item):
        assert kid.get(path).status_code in (403, 422), path
    assert kid.get(f"/api/series/+{sid}").status_code == 403


@pytest.mark.parametrize(
    "host",
    [
        "",  # not a browser
        "localhost:8090",
        "nas",
        "192.168.1.5:8090",
        "[fe80::1]:8090",
        "nas.local",
        "MangaVibe.home.arpa.",
        "nas.tail1234.ts.net",
    ],
)
def test_own_names(host):
    assert guards.own_host(host)


@pytest.mark.parametrize(
    "host",
    ["evil.example", "evil.example.:8090", "192.168.1.5.evil.example", "notlocal.com", "local.evil.com", "[x.com]"],
)
def test_names_that_may_be_a_websites(host, monkeypatch):
    assert not guards.own_host(host)
    monkeypatch.setattr(config, "ALLOWED_HOSTS", {"manga.example.com"})
    assert guards.own_host("Manga.example.com:443") and not guards.own_host(host)
    monkeypatch.setattr(config, "ALLOWED_HOSTS", {"*"})
    assert guards.own_host(host)


def test_a_website_that_points_at_the_server_gets_nothing(client, monkeypatch):
    """DNS rebinding: to the browser its page and MangaVibe are the same site."""
    evil = {"Host": "evil.example:8090", "Origin": "http://evil.example:8090", "Sec-Fetch-Site": "same-origin"}
    before = client.get("/api/settings").json()
    r = client.put("/api/settings", json={"title_language": "native"}, headers=evil)
    assert r.status_code == 403 and "ALLOWED_HOSTS=evil.example " in r.json()["detail"]["message"]
    assert client.get("/api/settings").json() == before
    assert client.get("/api/series", headers=evil).status_code == 403  # reading too
    page = client.get("/", headers=evil)
    assert page.status_code == 403 and "ALLOWED_HOSTS=evil.example " in page.text
    assert client.get("/api/health", headers=evil).status_code == 200  # the Android app then shows that page
    # a name that isn't one never gets into the page
    page = client.get("/", headers={"Host": "<script>.example"})
    assert page.status_code == 403 and "<script>" not in page.text
    monkeypatch.setattr(config, "ALLOWED_HOSTS", {"evil.example"})  # the owner says it's theirs
    assert client.get("/api/series", headers=evil).status_code == 200


def test_with_a_login_any_name_works_but_the_first_account_needs_an_own_one(client, accounts_on):
    named = {"Host": "manga.example.com"}
    assert client.get("/", headers=named).status_code == 200
    first = {"name": "Ivo", "password": "secret-1"}
    assert client.post(f"{A}/setup", json=first, headers=named).status_code == 403
    assert client.post(f"{A}/setup", json=first).status_code == 200
    other = accounts_on
    other.headers["Host"] = "manga.example.com"
    assert other.get("/api/series").status_code == 401
    r = other.post(f"{A}/login", json=first)
    assert r.status_code == 200
    cookie = {"Cookie": r.headers["set-cookie"].split(";")[0]}
    assert other.get("/api/series", headers=cookie).status_code == 200
    assert users.current() is users.OWNER  # nothing left over
