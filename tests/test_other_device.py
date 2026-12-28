"""Reading on several devices (#430): a reader left open on an older page doesn't overwrite the place another
device read to, and, back on screen, it hears where that is."""

import re
from pathlib import Path

import pytest


@pytest.fixture
def books(client):
    sid = next(s["id"] for s in client.get("/api/series", params={"q": "Hana to Akuma"}).json()["items"])
    books = [b for b in client.get(f"/api/series/{sid}/books").json() if b["page_count"] >= 3 and not b["error"]]
    assert len(books) >= 2 and books[0]["page_count"] >= 7  # in reading order: Vol 1 Ch 1 has 10 pages
    yield books
    for b in books:
        client.put(f"/api/books/{b['id']}/progress", json={"page": 0, "completed": False})


def _open(client, book):
    """What a reader gets when it opens the book: the newest place in the series (read_at)."""
    return client.get(f"/api/books/{book['id']}").json()["read_at"]


def test_an_old_page_from_another_device_isnt_kept(client, books):
    book = books[0]
    url = f"/api/books/{book['id']}/progress"
    # the phone opens the book and reads to page 2
    phone = _open(client, book)
    saved = client.put(url, json={"page": 2, "reader": True, "device": "phone", "since": phone}).json()
    assert saved["saved"] and saved["page"] == 2
    phone = saved["updated_at"]
    # the tablet opens it and reads on to page 4
    tablet = _open(client, book)
    assert tablet == phone
    assert client.put(url, json={"page": 4, "reader": True, "device": "tablet", "since": tablet}).json()["saved"]
    # the phone, still open on page 2, turns to page 3: the tablet's page 4 stays
    r = client.put(url, json={"page": 3, "reader": True, "device": "phone", "since": phone}).json()
    assert r["kept"] and not r["saved"] and r["page"] == 4
    assert r["moved"] == {"book_id": book["id"], "label": book["label"], "page": 4} and r["read_at"] > phone
    assert client.get(url).json()["page"] == 4
    # further than the tablet is kept, of course
    r = client.put(url, json={"page": 5, "reader": True, "device": "phone", "since": phone}).json()
    assert r["saved"]
    # and once it knows the newest place (its own save, or a reader opened since), it may go back (a re-read)
    r = client.put(url, json={"page": 1, "reader": True, "device": "phone", "since": r["updated_at"]}).json()
    assert r["saved"] and r["page"] == 1
    # the same device going back is a re-read, whatever it sent as since
    assert client.put(url, json={"page": 0, "reader": True, "device": "phone", "since": phone}).json()["saved"]
    # a save without a device (an older page, a script) works as before
    assert client.put(url, json={"page": 3, "reader": True}).json()["page"] == 3


def test_a_place_saved_without_a_device_is_kept_too(client, books):
    """Offline reading sent later from an older app, or a script: no device, still another device's place."""
    book = books[0]
    url = f"/api/books/{book['id']}/progress"
    phone = _open(client, book)
    client.put(url, json={"page": 6, "reader": True, "only_forward": True})
    r = client.put(url, json={"page": 2, "reader": True, "device": "phone", "since": phone}).json()
    assert r["kept"] and r["page"] == 6


def test_marked_read_elsewhere_isnt_the_readers_own_place(client, books):
    """Mark read (or an import) writes the place for nobody's reader: the one that saved it last still hears."""
    first = books[0]
    url = f"/api/books/{first['id']}/progress"
    tablet = _open(client, first)
    tablet = client.put(url, json={"page": 2, "reader": True, "device": "tablet", "since": tablet}).json()["updated_at"]
    client.post(f"/api/series/{first['series_id']}/mark-read", params={"before_book": books[1]["id"]})
    r = client.put(url, json={"page": 3, "reader": True, "device": "tablet", "since": tablet}).json()
    assert r["kept"] and r["completed"] and r["moved"]["book_id"] == books[1]["id"]


def test_a_later_book_read_on_another_device_is_kept(client, books):
    first, second = books[0], books[1]
    phone = _open(client, first)
    client.put(f"/api/books/{second['id']}/progress", json={"page": 1, "reader": True, "device": "tablet"})
    # the phone, still on the first book, turns a page: refused, and told where the tablet is
    r = client.put(
        f"/api/books/{first['id']}/progress", json={"page": 3, "reader": True, "device": "phone", "since": phone}
    ).json()
    assert r["kept"] and r["moved"] == {"book_id": second["id"], "label": second["label"], "page": 1}
    assert client.get(f"/api/books/{first['id']}/progress").json()["updated_at"] is None
    # staying there (it knows the newest place now): its reading is saved again
    r = client.put(
        f"/api/books/{first['id']}/progress", json={"page": 3, "reader": True, "device": "phone", "since": r["read_at"]}
    ).json()
    assert r["saved"]


def test_a_book_finished_on_another_device_stays_read(client, books):
    book = books[0]
    url = f"/api/books/{book['id']}/progress"
    phone = _open(client, book)
    last = book["page_count"] - 1
    assert client.put(url, json={"page": last, "reader": True, "device": "tablet", "since": phone}).json()["completed"]
    r = client.put(url, json={"page": 2, "reader": True, "device": "phone", "since": phone}).json()
    assert r["kept"] and r["completed"]
    # marking it unread by hand (no device) still works
    client.put(url, json={"page": 0, "completed": False})
    assert client.get(url).json() == {"page": 0, "completed": False, "updated_at": None}


def test_back_on_screen_the_reader_hears_where_another_device_read_to(client, books):
    first, second = books[0], books[1]
    url = f"/api/books/{first['id']}/progress"
    client.put(url, json={"page": 1, "reader": True, "device": "phone", "since": None})
    phone = _open(client, first)

    def check(page=1, since=None, device="phone", book=first):
        return client.get(
            f"/api/books/{book['id']}/progress", params={"page": page, "since": since or phone, "device": device}
        ).json()

    r = check()
    assert r["moved"] is None and r["read_at"] == phone  # nothing new
    # the tablet reads on in the same book
    client.put(url, json={"page": 3, "reader": True, "device": "tablet", "since": phone})
    r = check()
    assert r["moved"] == {"book_id": first["id"], "label": first["label"], "page": 3} and r["read_at"] > phone
    assert check(page=4)["moved"] is None  # not further than the page shown here
    assert check(device="tablet")["moved"] is None  # its own reading
    assert check(since=r["read_at"])["moved"] is None  # known already
    # the tablet finishes the book and reads the next one: the phone goes there
    client.put(url, json={"page": first["page_count"] - 1, "reader": True, "device": "tablet", "since": phone})
    client.put(f"/api/books/{second['id']}/progress", json={"page": 1, "reader": True, "device": "tablet"})
    assert check()["moved"] == {"book_id": second["id"], "label": second["label"], "page": 1}
    # read back to an earlier book there: not further, nothing to go to
    client.put(f"/api/books/{second['id']}/progress", json={"page": 0, "completed": False})
    client.put(url, json={"page": 0, "reader": True, "device": "tablet", "since": None})
    assert check(page=2)["moved"] is None
    # the plain progress answer is as before (and says when)
    plain = client.get(url).json()
    assert set(plain) == {"page", "completed", "updated_at"}


def test_opening_the_page_another_device_is_on_doesnt_take_its_place(client, books):
    """A save of the same page (a book opened, a reader moved there) changes nothing: the device really reading
    can still turn back a page."""
    book = books[0]
    url = f"/api/books/{book['id']}/progress"
    phone = _open(client, book)
    phone = client.put(url, json={"page": 5, "reader": True, "device": "phone", "since": phone}).json()["updated_at"]
    # the tablet opens the book on the phone's page: its save of that page keeps the phone's place
    r = client.put(url, json={"page": 5, "reader": True, "device": "tablet", "since": _open(client, book)}).json()
    assert r["saved"] and r["updated_at"] == phone
    # the phone turns back a page: its own place, not refused
    r = client.put(url, json={"page": 4, "reader": True, "device": "phone", "since": phone}).json()
    assert r["saved"] and r["page"] == 4


def test_marked_unread_the_reader_hears_the_newest_place_left(client, books):
    first, second = books[0], books[1]
    client.put(f"/api/books/{first['id']}/progress", json={"page": 2, "reader": True, "device": "tablet"})
    r = client.put(
        f"/api/books/{second['id']}/progress", json={"page": 0, "completed": False, "reader": True, "device": "phone"}
    ).json()
    assert r["saved"] and r["updated_at"] is None and r["read_at"] == _open(client, first)


def test_the_last_book_finished_elsewhere_isnt_turned_back_by_an_old_page(client, books):
    book = books[-1]
    url = f"/api/books/{book['id']}/progress"
    last = book["page_count"] - 1
    phone = _open(client, book)
    phone = client.put(url, json={"page": 0, "reader": True, "device": "phone", "since": phone}).json()["updated_at"]
    assert client.put(url, json={"page": last, "reader": True, "device": "tablet", "since": phone}).json()["completed"]
    # the phone, left open on the first page, turns to the second: refused, and sent to the end
    r = client.put(url, json={"page": 1, "reader": True, "device": "phone", "since": phone}).json()
    assert r["kept"] and r["moved"] == {"book_id": book["id"], "label": book["label"], "page": last}
    assert client.get(url).json()["page"] == last


def test_a_book_says_where_continue_goes_now(client, books):
    """A Continue link from a page that's out of date names an old page, or an old book (#644): the reader asks
    for that book, and hears the newest place in the series."""
    first, second = books[0], books[1]

    def goes_on(book):
        return client.get(f"/api/books/{book['id']}").json()["continue"]

    client.put(f"/api/books/{first['id']}/progress", json={"page": 4, "reader": True, "device": "pc"})
    assert goes_on(first) == {"book_id": first["id"], "page": 4}
    client.put(f"/api/books/{second['id']}/progress", json={"page": 1, "reader": True, "device": "pc"})
    assert goes_on(first) == goes_on(second) == {"book_id": second["id"], "page": 1}


def test_continue_links_ask_for_the_newest_place():
    """Every link with Continue's page built in says it's one (continue=), or the reader opens that old page."""
    builtin = Path(__file__).parent.parent / "app" / "plugins" / "builtin"
    links = [
        link
        for f in builtin.rglob("*.html")
        for link in re.findall(r"#/read/\$\{\w+\.continue\.book_id\}[^`\"]*", f.read_text(encoding="utf-8"))
    ]
    assert len(links) >= 3
    assert all("&continue=1" in link for link in links), links
