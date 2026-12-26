"""Needs attention in pages (Plugin API 111, issue #647): one page of one list with every list's counts, a series
never split over two, and lists longer than SQLite's limit of values in a query."""

import pytest
from sqlalchemy import insert, text

from app.api.attention import pages_of
from app.db import SessionLocal, get_setting, set_setting
from app.models import Book, Library, Series
from app.plugins import Plugin

FAILED = 120  # series without a match; each 40th has broken files too


@pytest.fixture
def many(client):
    """Series and broken files that are only in the database. Gives the library's id."""
    with SessionLocal() as db:
        lib = Library(root_path="/pages-test", name="Pages")
        db.add(lib)
        db.flush()
        rows = [
            {
                "library_id": lib.id,
                "folder_path": f"/pages-test/{i:03}",
                "folder_name": f"Paged {i:03}",
                "sort_title": "paged",
                "match_status": "failed",
            }
            for i in range(FAILED)
        ]
        db.execute(insert(Series), rows)
        ids = [i for (i,) in db.query(Series.id).filter(Series.library_id == lib.id).order_by(Series.folder_name)]
        for sid in ids[::40]:
            for n in range(4):
                path = f"/pages-test/{sid}/{n}.cbz"
                db.add(Book(series_id=sid, path=path, file_name=f"{n}.cbz", format="zip", error="Broken"))
        ignored = get_setting(db, "attention_ignored", [])
        db.commit()
        lib_id = lib.id
    yield lib_id
    with SessionLocal() as db:
        db.execute(text("DELETE FROM book WHERE path LIKE '/pages-test/%'"))
        db.execute(text("DELETE FROM series WHERE library_id = :id"), {"id": lib_id})
        db.execute(text("DELETE FROM library WHERE id = :id"), {"id": lib_id})
        set_setting(db, "attention_ignored", ignored)
        db.commit()


def page(client, key, n=1, **params):
    r = client.get("/api/attention", params={"list": key, "page": n, **params})
    assert r.status_code == 200, r.text
    return r.json()


def test_pages_hold_the_whole_list_once(client, many):
    full = client.get("/api/attention").json()
    for key in ("matches", "unreadable", "duplicates", "gaps", "same", "unsupported"):
        first = page(client, key, size=7)
        rows = [r for n in range(1, first["pages"] + 1) for r in page(client, key, n, size=7)["rows"]]
        # the same rows, in full, as the answer with everything
        assert sorted(rows, key=str) == sorted(full[key], key=str), key
        assert first["total"] == first["counts"][key] == len(full[key]), key
        assert (first["count"], first["lists"]) == (full["count"], full["lists"])


def test_first_last_and_past_the_end(client, many):
    first = page(client, "matches")
    assert first["page"] == 1 and first["pages"] == -(-first["total"] // 50) and len(first["rows"]) == 50
    last = page(client, "matches", first["pages"])
    assert page(client, "matches", 999) == last and last["page"] == first["pages"] and last["rows"]
    assert client.get("/api/attention?list=matches&page=0").status_code == 422
    assert client.get("/api/attention?list=nope").status_code == 404


def test_counts_without_rows(client, many):
    a = client.get("/api/attention?counts=true").json()
    assert "rows" not in a and a["counts"]["matches"] >= FAILED
    assert a["count"] == client.get("/api/attention/count").json()["count"]


def test_a_series_isnt_split(client, many):
    pages = page(client, "unreadable", size=5)["pages"]
    seen: set[int] = set()
    for n in range(1, pages + 1):
        here = {r["series_id"] for r in page(client, "unreadable", n, size=5)["rows"]}
        assert here and not here & seen
        seen |= here


def test_ignoring_several_at_once(client, many):
    before = page(client, "unreadable")
    sid = next(r["series_id"] for r in before["rows"] if r["series"].startswith("Paged"))
    keys = [r["key"] for r in before["rows"] if r["series_id"] == sid]
    body = {"keys": [*keys, "err:99999999"], "list": "unreadable"}  # one is gone meanwhile
    assert client.post("/api/attention/ignore", json=body).json() == {"ok": True}
    after = page(client, "unreadable")
    assert after["total"] == after["counts"]["unreadable"] == before["total"] - 4
    assert after["count"] == before["count"] - 4 and after["ignored_counts"]["unreadable"] == 4
    assert not {r["key"] for r in after["rows"]} & set(keys)
    shown = page(client, "unreadable", ignored=True)
    assert shown["total"] == before["total"] and shown["counts"] == after["counts"]
    assert {r["key"] for r in shown["rows"] if r["ignored"]} == set(keys)
    assert client.post("/api/attention/ignore", json={"keys": ["err:99999999"]}).status_code == 403
    assert client.post("/api/attention/ignore", json={}).status_code == 400
    with SessionLocal() as db:
        assert "err:99999999" not in get_setting(db, "attention_ignored")


def test_hidden_series_are_on_no_page(client, many, monkeypatch):
    """What a plugin's series_filter() hides (a locked library, a content limit) is in no page and no count."""
    from app.plugins import manager

    counted = page(client, "matches")["total"]
    monkeypatch.setattr(manager, "series_conditions", lambda db, request: [Series.library_id != many])
    a = page(client, "matches")
    assert a["total"] == a["counts"]["matches"] == counted - FAILED
    for key in ("matches", "unreadable"):
        assert not [r for r in page(client, key, size=200)["rows"] if r["series"].startswith("Paged")]


class Plain(Plugin):
    """A list without the paging hooks."""

    id = "plain-list"
    provides = {"attention:list": 1}
    attention_lists = [{"key": "plain", "label": "Plain", "alert": True}, {"key": "empty", "label": "Empty"}]

    def attention_rows(self, ctx, key, request):
        return [] if key == "empty" else [{"key": f"plain:{i}", "series": f"P{i:03}"} for i in range(120)]


class Broken(Plain):
    def attention_index(self, ctx, key, request):
        return self.attention_rows(ctx, key, request)

    def attention_details(self, ctx, key, request, rows):
        raise ValueError("no")


def use(monkeypatch, plugin):
    from app.api import attention

    lists = attention.attention_lists([plugin])
    monkeypatch.setattr(attention, "attention_lists", lambda running=None: lists)


def test_a_plugin_without_paging(client, monkeypatch):
    use(monkeypatch, Plain())
    a = page(client, "plain", 3)
    assert (a["page"], a["pages"], a["total"], a["count"]) == (3, 3, 120, 120)
    assert [r["series"] for r in a["rows"]] == [f"P{i:03}" for i in range(100, 120)]
    empty = page(client, "empty", 4)
    assert (empty["page"], empty["pages"], empty["total"], empty["rows"]) == (1, 1, 0, [])


def test_a_page_that_fails_isnt_empty(client, monkeypatch):
    """The page shows an error with Try again, not "Nothing here", and the lists' counts still come."""
    use(monkeypatch, Broken())
    a = page(client, "plain")
    assert "couldn't be loaded" in a["error"] and a["rows"] == []
    assert a["counts"] == {"plain": 120, "empty": 0} and a["count"] == 120
    assert "error" not in page(client, "empty")


def test_the_badge_counts_like_the_lists(client, many):
    """attention_count() reads no titles; it still says what the lists say, ignored rows left out."""
    from app.contracts import AttentionCounter
    from app.plugins import Context, background_request, manager
    from app.users import User

    p = manager.plugins["attention-lists"]
    assert isinstance(p, AttentionCounter)
    key = page(client, "unreadable")["rows"][0]["key"]
    counts = client.get("/api/attention?counts=true").json()["counts"]
    with SessionLocal() as db:
        for name, n in counts.items():
            got = p.attention_count(Context(p, db), name, background_request(User(1)), {key})
            assert got == n - (name == "unreadable"), name


def test_pages_of():
    def rows(*series):
        return [{"key": f"k:{i}", "series_id": s, "series": f"S{s}"} for i, s in enumerate(series)]

    sizes = [len(p) for p in pages_of(rows(1, 1, 2, 2, 3, 4, 4, 4, 4, 4, 5), 3)]
    assert sizes == [2, 3, 5, 1]  # early when the next series doesn't fit, longer for one with more
    # two series with the same name: the rows of each stay together
    twins = [{"key": f"k:{i}", "series_id": i % 2 + 1, "series": "Same"} for i in range(6)]
    assert [{r["series_id"] for r in p} for p in pages_of(twins, 3)] == [{1}, {2}]
    assert pages_of([], 3) == []


def test_more_series_than_a_query_takes_values(client, many):
    """SQLite refuses more than 32,766 values in a query; the lists came back empty."""
    n = 33_000
    with SessionLocal() as db:
        rows = [
            {
                "library_id": many,
                "folder_path": f"/pages-test/big/{i}",
                "folder_name": f"Big {i}",
                "sort_title": "big",
                "match_status": "failed",
                "numbering": {"unit": "chapter", "have": [], "chapters": [[1, 2], [5, 6]]},
            }
            for i in range(n)
        ]
        db.execute(insert(Series), rows)
        db.commit()
    a = page(client, "matches")
    assert a["total"] >= n + FAILED and len(a["rows"]) == 50
    assert page(client, "gaps")["total"] >= n
    assert len(client.get("/api/attention").json()["matches"]) == a["total"]
    with SessionLocal() as db:
        db.execute(text("UPDATE series SET numbering = NULL WHERE library_id = :id"), {"id": many})
        db.commit()
    from app.api.common import numberings

    with SessionLocal() as db:
        series = db.query(Series.id, Series.numbering).filter(Series.library_id == many).all()
        assert len(numberings(db, series)) == n + FAILED
