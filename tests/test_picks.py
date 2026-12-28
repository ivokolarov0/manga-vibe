"""The queue of picks in Needs attention (#666): app/metadata/picks.py, its routes, and the page's part in
attention.js."""

import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import activity, users
from app.db import SessionLocal
from app.metadata import http, picks, service, worker
from app.models import Library, Series

ROOT = Path(__file__).parent.parent


@pytest.fixture
def three(client):
    """Three series without a confident match: their ids."""
    with SessionLocal() as db:
        lib = db.query(Library).first()
        assert lib is not None
        made = [
            Series(
                library_id=lib.id,
                folder_name=f"Pick {n}",
                folder_path=f"/picks/{n}",
                sort_title=f"pick {n}",
                match_status="failed",
                match_candidates=[{"provider": "anilist", "provider_id": str(n), "title": f"Title {n}"}],
            )
            for n in range(3)
        ]
        db.add_all(made)
        db.commit()
        ids = [s.id for s in made]
    picks.clear()
    yield ids
    picks.clear()
    with SessionLocal() as db:
        for s in db.query(Series).filter(Series.id.in_(ids)):
            db.delete(s)
        db.commit()


@pytest.fixture
def source(monkeypatch):
    """AniList, answering from here: `asked` the ids it was asked for, `during` runs while it's asked."""
    src = SimpleNamespace(id="anilist", name="AniList", combines=False, asked=[], during=lambda item: None)

    def fetch(ctx, item):
        src.asked.append(item)
        src.during(item)
        return {"title_english": f"Title {item}"}

    src.fetch = fetch
    monkeypatch.setattr(service, "provider", lambda pid: src if pid == "anilist" else None)
    return src


def pick(client, sid, item):
    r = client.post(f"/api/series/{sid}/pick", json={"provider": "anilist", "provider_id": item})
    assert r.status_code == 200, r.text
    return r.json()["picks"]


def listed(client):
    return client.get("/api/metadata/picks").json()["picks"]


def match_next():
    picks._handle(picks._take())


def series(sid):
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        return s.match_status, s.title_english


def test_in_the_order_they_were_pressed(client, three, source):
    a, b, c = three
    for sid, item in ((c, "1"), (a, "2"), (b, "3")):
        pick(client, sid, item)
    # twice on the same series: queued once
    assert [(p["series_id"], p["state"]) for p in pick(client, a, "2")] == [(sid, "waiting") for sid in (c, a, b)]

    states = []
    source.during = lambda item: states.append([p["state"] for p in listed(client)])
    for _ in three:
        match_next()
    assert source.asked == ["1", "2", "3"]
    assert states == [["matching", "waiting", "waiting"], ["matching", "waiting"], ["matching"]]
    assert listed(client) == []
    assert [series(sid) for sid in three] == [("manual", f"Title {n}") for n in (2, 3, 1)]


def test_beside_the_main_queue(client, three, source, monkeypatch):
    """Automatic matching being busy, paused or stopped is nothing to a pick."""
    monkeypatch.setitem(worker.status, "providers_down_until", "2099-01-01T00:00:00")
    pick(client, three[0], "1")
    client.post("/api/metadata/stop")
    assert len(listed(client)) == 1
    with worker.busy:
        t = threading.Thread(target=match_next)
        t.start()
        t.join(10)
        assert not t.is_alive()
    assert series(three[0]) == ("manual", "Title 1")


def test_one_that_fails_stays_and_the_rest_goes_on(client, three, source):
    a, b, _ = three

    def down(item):
        if item == "1":
            raise http.ProviderError("anilist answered 500")
        if item == "2":
            raise RuntimeError("a bug")

    source.during = down
    for sid, item in ((a, "1"), (b, "2"), (three[2], "3")):
        pick(client, sid, item)
    for _ in three:
        match_next()
    first, second = listed(client)
    assert (first["series_id"], first["state"]) == (a, "failed") and "anilist answered 500" in first["error"]
    assert (second["series_id"], second["state"]) == (b, "failed") and "a bug" not in second["error"]
    assert series(a) == ("failed", None) and series(three[2]) == ("manual", "Title 3")

    source.during = lambda item: None
    assert [(p["series_id"], p["state"]) for p in pick(client, a, "1")] == [(b, "failed"), (a, "waiting")]
    match_next()
    assert series(a) == ("manual", "Title 1")
    assert client.delete(f"/api/series/{b}/pick").json()["picks"] == []


def test_cancel(client, three, source):
    a, b, _ = three
    pick(client, a, "1")
    pick(client, b, "2")
    assert [p["series_id"] for p in client.delete(f"/api/series/{a}/pick").json()["picks"]] == [b]
    # one being matched is finished
    source.during = lambda item: client.delete(f"/api/series/{b}/pick")
    match_next()
    assert source.asked == ["2"] and series(b) == ("manual", "Title 2") and series(a) == ("failed", None)


@pytest.mark.parametrize("when", ["waiting", "matching"])
def test_what_the_owner_did_since_counts(client, three, source, when):
    """Deleted, ignored, or matched by hand, before the pick's turn or while its source is asked."""
    gone, ignored, fixed = three

    def delete():
        with SessionLocal() as db:
            db.delete(db.get_one(Series, gone))
            db.commit()

    def fix():
        during, source.during = source.during, lambda item: None
        body = {"provider": "anilist", "provider_id": "99"}
        assert client.post(f"/api/series/{fixed}/match", json=body).status_code == 200
        source.during = during

    does = {gone: delete, ignored: lambda: client.post(f"/api/series/{ignored}/ignore-match"), fixed: fix}
    for sid, do in does.items():
        pick(client, sid, "5")
        if when == "matching":
            source.during = lambda item, do=do: do()
            match_next()
        else:
            do()
            if picks._picks:
                match_next()
        source.during = lambda item: None
        assert not picks._picks
    with SessionLocal() as db:
        assert db.get(Series, gone) is None
    assert series(ignored) == ("ignored", None) and series(fixed) == ("manual", "Title 99")


def test_wins_over_an_automatic_match(client, three, source):
    """Matched automatically while the pick's source was asked: nothing of that match stays."""
    sid = three[0]

    def auto(item):
        with SessionLocal() as db:
            s = db.get_one(Series, sid)
            s.match_status, s.title_english, s.title_romaji = "auto", "Wrong", "Wrong too"
            db.commit()

    source.during = auto
    pick(client, sid, "1")
    match_next()
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        assert (s.match_status, s.title_english, s.title_romaji) == ("manual", "Title 1", None)


def replace(sid):
    """The series is deleted and a new one gets its id, as SQLite does with the newest one's."""
    with SessionLocal() as db:
        old = db.get_one(Series, sid)
        lib = old.library_id
        db.delete(old)
        db.commit()
        db.add(
            Series(
                id=sid,
                library_id=lib,
                folder_name="Another",
                folder_path="/picks/another",
                sort_title="another",
                match_status="failed",
            )
        )
        db.commit()


@pytest.mark.parametrize("when", ["waiting", "matching"])
def test_not_another_series_with_the_same_id(client, three, source, when):
    sid = three[2]
    pick(client, sid, "1")
    if when == "matching":
        source.during = lambda item: replace(sid)
    else:
        replace(sid)
        assert listed(client) == []  # the new one's row doesn't say it's waiting
    match_next()
    assert series(sid) == ("failed", None)
    assert client.get("/api/metadata/picks").json()["matched"] == []


def test_deleting_a_series_forgets_its_pick(client, three):
    from app.scanner.deleting import remove_cached_files

    with SessionLocal() as db:
        picks.add(db.get_one(Series, three[0]), "anilist", "1")
    remove_cached_files(three[0], [])
    assert not picks._picks


@pytest.mark.parametrize("then", ["match", "unmatch"])
def test_a_pick_done_during_fix_match_is_cleared_completely(client, three, source, then):
    """Fix match (or Unmatch) read the series before the pick was written: nothing of the pick's stays."""
    sid = three[0]
    source.fetch = lambda ctx, item: {"title_english": f"Title {item}", "title_romaji": "Wrong", "banner_url": "x"}
    pick(client, sid, "1")
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        assert s.title_romaji is None and s.banner_url is None and s.match_status == "failed"
        if then == "match":

            def fetch(ctx, item):  # the pick is matched while Fix match is on the network
                source.fetch = lambda ctx, item: {"title_romaji": "Wrong", "banner_url": "x"}
                match_next()
                return {"title_english": "Right"}

            source.fetch = fetch
            service.manual_match(db, s, "anilist", "99")
        else:
            match_next()
            service.unmatch(db, s)
        db.commit()
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        assert (s.title_romaji, s.banner_url) == (None, None)
        assert s.title_english == ("Right" if then == "match" else None)


@pytest.mark.parametrize("how", ["pick", "refresh"])
def test_a_poster_uploaded_meanwhile_stays(client, three, source, monkeypatch, how):
    sid = three[0]
    if how == "refresh":
        pick(client, sid, "1")
        match_next()

    def prepare(db, s, data, *args, **kw):
        with SessionLocal() as other:  # the owner's upload, while the cover is downloaded
            x = other.get_one(Series, sid)
            x.poster_source, x.locked_fields = "upload", ["poster"]
            other.commit()
        return {"cover": b"the provider's", "others": {}, "editions": None}

    saved = []
    monkeypatch.setattr(service, "prepare", prepare)
    monkeypatch.setattr(service, "save_poster_bytes", lambda *a: saved.append(a))
    if how == "refresh":
        assert client.post(f"/api/series/{sid}/refresh").status_code == 200
    else:
        pick(client, sid, "1")
        match_next()
    assert saved == [] and series(sid) == ("manual", "Title 1")
    with SessionLocal() as db:
        assert db.get_one(Series, sid).poster_source == "upload"


def test_the_answer_says_what_became_of_a_pick(client, three, source):
    a, b, _ = three

    def answer():
        return client.get("/api/metadata/picks").json()

    first = pick(client, a, "1")[0]
    pick(client, b, "2")
    before = answer()
    assert before["matched"] == [] and first["id"] > before["since"]
    assert answer()["revision"] == before["revision"]  # nothing changed
    match_next()
    client.delete(f"/api/series/{b}/pick")
    after = answer()
    assert after["revision"] > before["revision"]
    assert after["picks"] == [] and after["matched"] == [{"id": first["id"], "title": "Title 1"}]


def test_an_import_waits_and_forgets_the_picks(client, three, source):
    pick(client, three[0], "1")
    taken = picks._take()
    with picks.busy:  # an import
        t = threading.Thread(target=picks._handle, args=(taken,))
        t.start()
        picks.clear()
    t.join(10)
    assert not t.is_alive() and source.asked == [] and series(three[0]) == ("failed", None)


def test_the_log_says_who_picked_it(client, three, source, monkeypatch):
    logged = []
    monkeypatch.setattr(
        activity, "log", lambda kind, summary="", **kw: logged.append((kind, summary, users.current().name))
    )
    with users.acting_as(users.User(1, "Ann")), SessionLocal() as db:
        picks.add(db.get_one(Series, three[0]), "anilist", "1")
    match_next()
    assert logged == [("metadata.matched", "Pick 0", "Ann")]


def test_refused(client, three, source):
    url = f"/api/series/{three[0]}/pick"
    assert client.post(url, json={"provider": "gone", "provider_id": "1"}).status_code == 400
    assert client.post(url, json={"provider": "anilist", "provider_id": ""}).status_code == 422
    assert client.post("/api/series/999999/pick", json={"provider": "anilist", "provider_id": "1"}).status_code == 404
    with users.acting_as(users.User(2, "Ben", can_manage=False)):
        assert client.get("/api/metadata/picks").status_code == 403
        assert client.post(url, json={"provider": "anilist", "provider_id": "1"}).status_code == 403
        assert client.delete(url).status_code == 403
    assert not picks._picks


def test_only_of_series_the_request_may_see(client, three, source, monkeypatch):
    from app.api import series as api

    pick(client, three[0], "1")
    pick(client, three[1], "2")
    monkeypatch.setattr(api, "visible_series", lambda db, request: [Series.id != three[0]])
    assert [p["series_id"] for p in listed(client)] == [three[1]]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_page():
    js = ROOT / "app" / "web" / "static" / "js" / "attention.js"
    script = Path(__file__).with_name("pick_queue.js")
    r = subprocess.run(["node", str(script), str(js)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
