"""Want to read (#396): a list of series you don't have yet."""

from datetime import datetime

from app.db import SessionLocal
from app.models import Series
from app.plugins.builtin import want_to_read as w

API = "/api/plugins/want-to-read/api"


def clean():
    with SessionLocal() as db:
        w.ensure_table(db)
        db.execute(w.table.delete())
        db.commit()


def entry(**kw):
    return {
        "title": {"english": "Far Away", "romaji": "Tooi"},
        "cover": "https://img.example/c.jpg",
        "status": "RELEASING",
        "volumes": 4,
        "chapters": 30,
        "url": "https://anilist.co/manga/990001",
        "site": "AniList",
        "ids": {"anilist_id": 990001, "mal_id": 5},
        **kw,
    }


def test_add_list_remove_export(client):
    clean()
    try:
        a = client.post(f"{API}/items", json=entry()).json()
        assert a["title"] == "Far Away" and a["ids"] == {"anilist": "990001", "mal": "5"}
        # the same series again (one id in common, from another site): not twice
        again = client.post(f"{API}/items", json=entry(ids={"mangabaka": 7, "mal": 5}, site="MangaBaka")).json()
        assert again["id"] == a["id"]
        b = client.post(f"{API}/items", json=entry(title={"english": "Another"}, ids={"mangabaka": 8})).json()
        listed = client.get(f"{API}/items", params={"sort": "title"}).json()
        assert [x["title"] for x in listed["items"]] == ["Another", "Far Away"] and listed["arrived"] == []
        csv = client.get(f"{API}/export.csv").text
        assert "Far Away" in csv and "https://anilist.co/manga/990001" in csv
        # checks
        assert client.post(f"{API}/items", json=entry(ids={})).status_code == 400
        assert client.post(f"{API}/items", json=entry(title={})).status_code == 400
        assert client.post(f"{API}/items", json=entry(cover="javascript:x", ids={"anilist": 1})).status_code == 400
        assert client.delete(f"{API}/items/{b['id']}").json() == {"ok": True}
        assert client.delete(f"{API}/items/{b['id']}").status_code == 404
    finally:
        clean()


def test_it_leaves_the_list_when_it_turns_up(client):
    clean()
    with SessionLocal() as db:
        s = db.query(Series).filter(Series.folder_name == "Series B").one()
        before = (s.ids.get("anilist"), s.reading_status)
        s.set_external_id("anilist", "990002")
        s.reading_status = None
        db.commit()
        sid = s.id
    try:
        client.post(f"{API}/items", json=entry(ids={"anilist": 990001}))
        # in the library already: not added
        assert client.post(f"{API}/items", json=entry(ids={"anilist": 990002})).status_code == 409
        with SessionLocal() as db:  # wanted before it arrived
            db.execute(
                w.table.insert().values(
                    user_id=1, title={"english": "B"}, ids={"anilist": "990002"}, added_at=datetime(2026, 1, 1)
                )
            )
            db.commit()
        r = client.get(f"{API}/items").json()
        assert r["arrived"] == [{"title": "B", "series": sid}]
        assert [x["ids"] for x in r["items"]] == [{"anilist": "990001"}]
        assert client.get(f"/api/series/{sid}").json()["manual_reading_status"] == "plan_to_read"
        assert client.get(f"{API}/items").json()["arrived"] == []  # once
    finally:
        with SessionLocal() as db:
            s = db.get_one(Series, sid)
            s.reading_status = before[1]
            if before[0]:
                s.set_external_id("anilist", before[0])
            else:
                s.external_ids[:] = [x for x in s.external_ids if x.site != "anilist"]
            db.commit()
        clean()


def test_search_merges_and_limits(client, monkeypatch):
    """The same series from both sites is one result with both ids; an account with a content limit (#404)
    doesn't see results above it."""
    from types import SimpleNamespace
    from app import users
    from app.plugins import manager

    def cand(pid, ids, genres=(), extra=None):
        d = {"title_english": f"T{pid}", "ids": ids, "genres": list(genres), "extra": extra or {}}
        return SimpleNamespace(data=d, provider_id=pid, url=None, cover_url=None)

    monkeypatch.setattr(
        manager.plugins["anilist"],
        "search",
        lambda ctx, q, year=None: [cand("10", {"anilist": 10}), cand("11", {"anilist": 11}, ["Hentai"])],
    )
    monkeypatch.setattr(
        manager.plugins["mangabaka"],
        "search",
        lambda ctx, q, year=None: [cand("5", {"anilist": 10}, extra={"content_rating": "safe"})],
    )
    clean()
    r = client.get(f"{API}/search", params={"q": "x"}).json()["results"]
    assert [x["ids"] for x in r] == [{"anilist": "10", "mangabaka": "5"}, {"anilist": "11"}]
    assert [x["rating"] for x in r] == ["safe", "mature"]
    # a kid's account limited to Safe (the Content rating limits plugin is on by default)
    client.put("/api/plugins/content-limits/api/limits/42", json={"max": "safe"})
    token = users._current.set(users.User(id=42, name="Kid", can_manage=False))
    try:
        from app.db import SessionLocal

        with SessionLocal() as db:
            assert w._limit(db) == ["safe"]
    finally:
        users._current.reset(token)
        client.put("/api/plugins/content-limits/api/limits/42", json={"max": None})


def test_cover_and_csv_guards(client):
    assert client.get(f"{API}/cover", params={"u": "https://evil.example/x.jpg"}).status_code == 404
    assert client.get(f"{API}/cover", params={"u": "http://s4.anilist.co/x.jpg"}).status_code == 404
    assert w._cell("=HYPERLINK(1)") == "'=HYPERLINK(1)" and w._cell("Berserk") == "Berserk" and w._cell(None) == ""


def test_search_by_link(client, monkeypatch):
    """An AniList address: that one series, fetched (no network here: the provider's fetch is faked)."""
    from app.plugins import manager

    p = manager.plugins["anilist"]
    monkeypatch.setattr(
        p,
        "fetch",
        lambda ctx, pid: {
            "title_english": "Linked",
            "ids": {"anilist": int(pid)},
            "authors": [{"name": "A"}],
            "volumes_total": 2,
        },
    )
    clean()
    r = client.get(f"{API}/search", params={"q": "https://anilist.co/manga/990003/Linked"}).json()
    assert [x["shown"] for x in r["results"]] == ["Linked"]
    assert r["results"][0]["ids"] == {"anilist": "990003"} and r["results"][0]["authors"] == "A"
    assert r["results"][0]["have"] is None and r["results"][0]["wanted"] is False


def test_search_doesnt_show_an_exceptions_text(client, monkeypatch):
    from app.plugins import manager

    def broken(ctx, q, year=None):
        raise KeyError("internal detail")

    for pid in w.PROVIDERS:
        monkeypatch.setattr(manager.plugins[pid], "search", broken)
    r = client.get(f"{API}/search", params={"q": "x"})
    assert len(r.json()["errors"]) == 2 and "unexpected shape" in r.text and "internal detail" not in r.text
