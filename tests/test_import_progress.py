"""Import reading (#405): Komga, Kavita and Mihon backups, matched to the library, only forward."""

import gzip
from types import SimpleNamespace

import httpx
import pytest

from app.db import SessionLocal
from app.models import Book, Progress
from app.plugins.builtin.import_progress import mihon, servers

from .test_accounts import A, accounts_on  # noqa: F401 - a fixture

API = "/api/plugins/import-progress/api"


def hana(client):
    sid = next(s["id"] for s in client.get("/api/series", params={"q": "Hana to Akuma"}).json()["items"])
    return sid, client.get(f"/api/series/{sid}/books").json()


@pytest.fixture
def unread(client):
    """Hana to Akuma's books unread before and after."""
    sid, books = hana(client)

    def reset():
        for b in books:
            client.put(f"/api/books/{b['id']}/progress", json={"page": 0, "completed": False})

    reset()
    yield sid, books
    reset()


def backup(series):
    """A Mihon backup (gzip'd protobuf) of [(title, [(chapter number, read, page)], {site: id})]."""
    f = mihon.field
    out = b""
    for title, chapters, trackers in series:
        body = f(1, 2) + f(2, "/manga/x") + f(3, title)
        for n, read, page in chapters:
            body += f(16, f(1, "/c") + f(2, f"Ch {n}") + f(4, read) + f(6, page) + f(9, float(n)))
        for site, media in trackers.items():
            sync = {"mal": 1, "anilist": 2, "mangaupdates": 7}[site]
            body += f(18, f(1, sync) + f(2, 0) + f(100, int(media)) + f(6, 0.0))
        out += f(1, body)
    return gzip.compress(out)


def test_mihon_reader():
    data = backup([("Some Title", [(1, True, 0), (2.5, False, 7)], {"anilist": 42})])
    [m] = mihon.read_backup(data)
    assert m["title"] == "Some Title" and m["ids"] == {"anilist": "42"}
    assert [(c["number"], c["read"], c["page"]) for c in m["chapters"]] == [(1.0, True, 0), (2.5, False, 7)]
    with pytest.raises(mihon.BadBackup):
        mihon.read_backup(b"\x1f\x8b not gzip at all")


def test_mihon_preview_and_import(client, unread):
    sid, books = unread
    chapters = sorted({b["chapter"] for b in books if b["chapter"] is not None})
    assert chapters, "the test library's Hana to Akuma has chapter files"
    data = backup([("hana TO akuma!", [(c, True, 0) for c in chapters[:1]], {}), ("Nowhere Here", [(1, True, 0)], {})])
    r = client.post(f"{API}/preview/mihon", files={"file": ("b.tachibk", data)}).json()
    assert r["counts"]["matched"] == 1 and r["counts"]["unmatched"] == 1 and r["counts"]["read"] >= 1
    assert r["series"][0]["match"]["id"] == sid and r["series"][1]["match"] is None
    done = client.post(f"{API}/apply", json={"token": r["token"]}).json()
    assert done["read"] == r["counts"]["read"]
    # the plan is used once
    assert client.post(f"{API}/apply", json={"token": r["token"]}).status_code == 410
    assert client.post(f"{API}/preview/mihon", files={"file": ("x", b"nope")}).status_code == 400


class FakeHttp:
    """http.request for the servers, answering from a table: (method, path) -> JSON."""

    ProviderError = Exception

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def request(self, method, url, retries=1, **kw):
        path = "/api/" + url.split("/api/", 1)[1]
        self.calls.append((method, path, kw))
        answer = self.answers[(method, path)]
        if callable(answer):
            answer = answer(kw)
        return SimpleNamespace(status_code=200, json=lambda: answer)


def test_komga(client, unread, monkeypatch):
    sid, books = unread
    first, second = books[0], books[1]
    fake = FakeHttp(
        {
            ("GET", "/api/v1/books"): {
                "last": True,
                "content": [
                    {
                        "seriesId": "s1",
                        "seriesTitle": "Hana to Akuma",
                        "url": "/komga/Hana/" + first["file_name"],
                        "metadata": {"number": "1"},
                        "readProgress": {"page": 3, "completed": True},
                    },
                    {
                        "seriesId": "s1",
                        "seriesTitle": "Hana to Akuma",
                        "url": "/komga/Hana/" + second["file_name"],
                        "metadata": {"number": "2"},
                        "readProgress": {"page": 2, "completed": False},
                    },
                ],
            }
        }
    )
    from app.plugins.builtin import import_progress as ip

    monkeypatch.setattr(ip, "CLIENT", fake)
    r = client.post(f"{API}/preview/komga", json={"url": "http://komga.local", "key": "k"}).json()
    assert r["counts"]["read"] == 1 and r["counts"]["pages"] == 1
    assert fake.calls[0][2]["headers"] == {"X-API-Key": "k"}
    client.post(f"{API}/apply", json={"token": r["token"]})
    with SessionLocal() as db:
        p1 = db.query(Progress).filter_by(book_id=first["id"], user_id=1).one()
        p2 = db.query(Progress).filter_by(book_id=second["id"], user_id=1).one()
        assert p1.completed and not p2.completed and p2.page == 1  # Komga's page 2 is page 1 from 0
    # only forward: an import saying less changes nothing
    fake.answers[("GET", "/api/v1/books")]["content"][1]["readProgress"] = {"page": 1, "completed": False}
    r = client.post(f"{API}/preview/komga", json={"url": "http://komga.local", "key": "k"}).json()
    assert client.post(f"{API}/apply", json={"token": r["token"]}).json()["pages"] == 0
    with SessionLocal() as db:
        assert db.query(Progress).filter_by(book_id=second["id"], user_id=1).one().page == 1
    assert client.post(f"{API}/preview/komga", json={"url": "http://komga.local"}).status_code == 400


def test_kavita(client, unread, monkeypatch):
    sid, books = unread
    vol = next(b for b in books if b["volume"] is not None)
    fake = FakeHttp(
        {
            ("POST", "/api/Plugin/authenticate"): {"token": "jwt"},
            ("POST", "/api/Series/all-v2"): [
                {"id": 7, "name": "Hana to Akuma", "pagesRead": 5},
                {"id": 8, "name": "Series B", "pagesRead": 0},
            ],
            ("POST", "/api/want-to-read/v2"): [{"id": 8}],
            ("GET", "/api/Series/volumes"): [
                {
                    "minNumber": vol["volume"],
                    "chapters": [
                        {
                            "minNumber": -100000,
                            "pagesRead": 10,
                            "pages": 10,
                            "files": [{"filePath": "/k/" + vol["file_name"]}],
                        }
                    ],
                }
            ],
        }
    )
    from app.plugins.builtin import import_progress as ip

    monkeypatch.setattr(ip, "CLIENT", fake)
    r = client.post(f"{API}/preview/kavita", json={"url": "http://kavita.local", "key": "k"}).json()
    titles = {x["title"]: x for x in r["series"]}
    assert titles["Hana to Akuma"]["read"] == 1 and titles["Series B"]["want"] is True
    assert fake.calls[1][2]["headers"] == {"Authorization": "Bearer jwt"}


def test_server_errors():
    class Down:
        class ProviderError(Exception):
            def __init__(self, msg, status=None):
                super().__init__(msg)
                self.status = status

        def request(self, *a, **kw):
            raise self.ProviderError("x answered 401", 401)

    with pytest.raises(servers.ServerError, match="refused the login"):
        servers.komga(Down(), "http://komga.local", key="bad")
    assert servers._number("-100000") == -100000.0 and servers._number("Vol 3") == 3.0


def test_damaged_backup_and_twin_entries(client, unread):
    """A damaged backup is refused with a message; the same series twice (a source moved) counts its books
    once."""
    sid, books = unread
    good = backup([("Hana to Akuma", [(1, True, 0)], {})])
    damaged = good[:20] + bytes(b ^ 0xFF for b in good[20:40]) + good[40:]
    assert client.post(f"{API}/preview/mihon", files={"file": ("b.tachibk", damaged)}).status_code == 400
    chapters = sorted({b["chapter"] for b in books if b["chapter"] is not None})
    twice = backup([("Hana to Akuma", [(chapters[0], True, 0)], {}), ("hana to akuma", [(chapters[0], True, 0)], {})])
    r = client.post(f"{API}/preview/mihon", files={"file": ("b.tachibk", twice)}).json()
    one = backup([("Hana to Akuma", [(chapters[0], True, 0)], {})])
    single = client.post(f"{API}/preview/mihon", files={"file": ("b.tachibk", one)}).json()
    assert r["counts"]["matched"] == 2 and r["counts"]["read"] == single["counts"]["read"]


def test_raise_progress_is_the_persons_own(client, unread):
    """For another person: their progress and their Continue reading, not the asker's."""
    from app.api.common import raise_progress
    from app.models import SeriesState

    sid, books = unread
    with SessionLocal() as db:
        b = db.get_one(Book, books[0]["id"])
        try:
            assert raise_progress(db, 77, b, completed=True) == "read"
            assert raise_progress(db, 77, b, page=1) is None  # read already: nothing moves back
            db.flush()
            assert db.get_one(SeriesState, (77, sid)).last_read_at is not None
            assert db.query(Progress).filter_by(book_id=b.id, user_id=1).first() is None
        finally:
            db.rollback()


def test_only_admins_name_any_server(client, accounts_on, monkeypatch):
    from app.plugins.builtin import import_progress as ip

    kid = accounts_on
    client.post(f"{A}/setup", json={"name": "Ivo", "password": "secret-1"})
    client.post(f"{A}/accounts", json={"name": "Kid", "password": "secret-2"})
    assert kid.post(f"{A}/login", json={"name": "Kid", "password": "secret-2"}).status_code == 200
    fake = FakeHttp({("GET", "/api/v1/books"): {"last": True, "content": []}})
    monkeypatch.setattr(ip, "CLIENT", fake)

    def ask(who, url):
        return who.post(f"{API}/preview/komga", json={"url": url, "key": "k"}).status_code

    assert ask(client, "http://komga:25600") == 200
    asked = len(fake.calls)
    assert ask(kid, "http://komga:25600") == 403
    assert kid.post(f"{API}/preview/kavita", json={"url": "http://komga:25600", "key": "k"}).status_code == 403
    assert kid.put("/api/plugins/import-progress/settings", json={"servers": "http://x"}).status_code == 403
    saved = client.put("/api/plugins/import-progress/settings", json={"servers": "http://Komga:25600/, https://k.lan"})
    assert saved.status_code == 200, saved.text
    try:
        for url in ("http://komga:25600", "http://KOMGA:25600/base/", "https://k.lan:443"):
            assert ask(kid, url) == 200, url
        assert len(fake.calls) == asked + 3
        for url in (
            "http://komga:8080",
            "https://komga:25600",
            "http://k.lan",
            "http://komga:25600@router.lan",
            "http://komga:25600.evil.example",
            "http://192.168.1.1",
        ):
            assert ask(kid, url) in (400, 403), url
        assert len(fake.calls) == asked + 3  # none of those was asked
    finally:
        client.put("/api/plugins/import-progress/settings", json={"servers": ""})


def test_a_redirect_stays_on_the_server(monkeypatch):
    seen = []

    def answer(request):
        seen.append(str(request.url))
        to = {
            "/away": "http://router.lan/admin",
            "/port": "http://komga:8080/x",
            "/slash": "/slash/",
            "/tls": "https://komga/tls",
            "/loop": "/loop",
        }.get(request.url.path)
        if to and request.url.scheme == "http":
            return httpx.Response(302, headers={"Location": to})
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(servers, "transport", httpx.MockTransport(answer))
    for path, why in (("/away", "another address"), ("/port", "another address"), ("/loop", "too many times")):
        with pytest.raises(servers.Direct.ProviderError, match=why):
            servers.direct.request("GET", "http://komga:25600" + path, headers={"X-API-Key": "k"})
    assert all(u.startswith("http://komga:25600/") for u in seen)
    for path in ("/slash", "/tls", "/plain"):
        assert servers.direct.request("GET", "http://komga:25600" + path).json() == {"ok": True}
