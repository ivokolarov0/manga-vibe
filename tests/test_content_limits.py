"""Content ratings and each account's limit (#404)."""
import pytest

from app import users
from app.db import SessionLocal
from app.metadata import rating
from app.models import Series
from app.plugins.builtin import content_limits as cl

API = "/api/plugins/content-limits/api"


def test_rate():
    assert rating.rate(False, None, []) is None                        # no metadata: unrated
    assert rating.rate(True, None, ["Action"]) == "safe"               # matched, nothing more: safe
    assert rating.rate(True, None, ["Ecchi", "Comedy"]) == "suggestive"
    assert rating.rate(True, "safe", ["Hentai"]) == "mature"           # the strictest wins
    assert rating.rate(True, "erotica", []) == "suggestive"            # MangaBaka's erotica: mainstream seinen too
    assert rating.rate(True, "pornographic", []) == "mature"
    assert rating.rate(False, "suggestive", []) == "suggestive"        # MangaBaka's, even unmatched
    assert rating.allowed("suggestive") == ["safe", "suggestive"]


@pytest.fixture
def kid(client):
    """Series rated safe / mature / unrated, and a kid's account (not an admin) with a Safe limit."""
    with SessionLocal() as db:
        ids = [s.id for s in db.query(Series).order_by(Series.id).limit(3)]
        old = {s.id: (s.content_rating, s.content_rating_manual) for s in db.query(Series).filter(Series.id.in_(ids))}
        for sid, r in zip(ids, ["safe", "mature", None], strict=True):
            s = db.get_one(Series, sid)
            s.content_rating, s.content_rating_manual = r, None
        db.commit()
    client.put(f"{API}/limits/42", json={"max": "safe", "unrated": "hide"})
    kid = users.User(id=42, name="Kid", can_manage=False)
    yield ids, kid
    client.put(f"{API}/limits/42", json={"max": None})
    with SessionLocal() as db:
        for sid, (a, m) in old.items():
            s = db.get_one(Series, sid)
            s.content_rating, s.content_rating_manual = a, m
        db.commit()
    cl.invalidate()


def test_limit_condition(client, kid):
    ids, user = kid
    with SessionLocal() as db:
        limit = cl.limit_of(db, user)
        assert limit is not None and limit == (["safe"], False)
        seen = {sid for (sid,) in db.query(Series.id).filter(Series.id.in_(ids), cl.condition(limit))}
        assert seen == {ids[0]}  # not mature, not unrated
        seen = {sid for (sid,) in db.query(Series.id).filter(Series.id.in_(ids), cl.condition((["safe"], True)))}
        assert seen == {ids[0], ids[2]}  # unrated shown when asked
        # an admin has no limit; a hand-set rating wins over the metadata's
        assert cl.limit_of(db, users.User(id=42, name="Kid", can_manage=True)) is None
    # the guard on series, book and page addresses
    token = users._current.set(user)
    try:
        cl.invalidate()
        assert cl._refused("series", ids[1]) is True and cl._refused("series", ids[2]) is True
        assert cl._refused("series", ids[0]) is False and cl._refused("series", 999999) is False
    finally:
        users._current.reset(token)
    assert client.put(f"{API}/series/{ids[1]}", json={"rating": "safe"}).json()["content_rating"] == "safe"
    with SessionLocal() as db:
        limit = cl.limit_of(db, user)
        assert limit is not None
        seen = {sid for (sid,) in db.query(Series.id).filter(Series.id.in_(ids), cl.condition(limit))}
        assert seen == {ids[0], ids[1]}
    client.put(f"{API}/series/{ids[1]}", json={"rating": None})


def test_api_checks(client):
    assert client.put(f"{API}/limits/42", json={"max": "adult"}).status_code == 400
    assert client.put(f"{API}/limits/42", json={"max": "safe", "unrated": "maybe"}).status_code == 400
    assert client.put(f"{API}/series/1", json={"rating": "x"}).status_code == 400
    assert client.put(f"{API}/limits/42", json={"max": None}).json() == {"ok": True, "limit": None}
    # the series page says it; the library filters on it
    s = client.get("/api/series/1").json()
    assert "content_rating" in s and "content_rating_auto" in s
    assert client.get("/api/series", params={"rating": "safe,unrated"}).status_code == 200


def test_metadata_sets_it(client):
    """A match works the rating out; Ecchi added by hand in Edit raises it; unmatched it's unrated again.
    On a series of its own (the shared library's stay as they are)."""
    from app.metadata import service
    from app.models import Library
    with SessionLocal() as db:
        lib = db.query(Library).first()
        assert lib is not None
        s = Series(library_id=lib.id, folder_name="Rating Test", folder_path=lib.root_path + "/Rating Test",
                   sort_title="rating test")
        db.add(s)
        db.flush()
        version = rating.version
        service.apply(db, s, {"genres": ["Comedy"], "tags": []}, "anilist", "999001", "manual")
        assert s.content_rating == "safe" and rating.version > version
        db.commit()
        sid = s.id
    try:
        assert client.put(f"/api/series/{sid}/metadata", json={"genres": ["Comedy", "Ecchi"]}).status_code == 200
        with SessionLocal() as db:
            s = db.get_one(Series, sid)
            assert s.content_rating == "suggestive"
            s.locked_fields = []
            service.unmatch(db, s)
            assert s.content_rating is None
    finally:
        with SessionLocal() as db:
            db.delete(db.get_one(Series, sid))
            db.commit()
