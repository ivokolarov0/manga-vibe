"""visible_series_for (Plugin API 72, #479): what someone may see outside a request."""

import pytest
from sqlalchemy import select

from app import users
from app.db import SessionLocal
from app.models import Series
from app.plugins import BACKGROUND, Context, Plugin, manager
from app.plugins.builtin import content_limits as cl
from app.plugins.sdk import visible_series_for

LIMITS = "/api/plugins/content-limits/api/limits"
SHELVES = "/api/plugins/libraries/api/shelves"


def seen(db, ids, user):
    return {sid for (sid,) in db.query(Series.id).filter(Series.id.in_(ids), *visible_series_for(db, user))}


class Asked(Plugin):
    """A third-party filter: asked as the person, with a request of nothing."""

    id = "asked-filter-test"
    calls: list[tuple[int, object, int, int]] = []
    scopes: list[tuple[bool, object]] = []

    def series_filter(self, ctx: Context, request, /) -> list:
        self.calls.append(
            (users.current_id(), request.scope.get(BACKGROUND), len(request.cookies), len(request.query_params))
        )
        self.scopes.append((request.app is not None and request.client is None, request.scope.get(users.SCOPE_KEY)))
        return []


KID = users.User(id=42, name="Kid", can_manage=False)
BOSS = users.User(id=43, name="Boss", can_manage=True)


class People(Plugin):
    """Accounts, as the accounts plugin would answer find_user."""

    id = "people-test"

    def find_user(self, ctx: Context, user_id: int, /) -> users.User | None:
        return {1: users.OWNER, KID.id: KID, BOSS.id: BOSS}.get(user_id)


@pytest.fixture
def people():
    p = People()
    manager.plugins[p.id] = p
    manager._found = (None, {})  # the enabled list is worked out again
    yield
    del manager.plugins[p.id]
    manager._found = (None, {})


def test_a_rating_limit_counts_outside_a_request(client, people):
    with SessionLocal() as db:
        ids = [s.id for s in db.query(Series).order_by(Series.id).limit(2)]
        old = {s.id: (s.content_rating, s.content_rating_manual) for s in db.query(Series).filter(Series.id.in_(ids))}
        for sid, r in zip(ids, ["safe", "mature"], strict=True):
            s = db.get_one(Series, sid)
            s.content_rating, s.content_rating_manual = r, None
        db.commit()
    client.put(f"{LIMITS}/42", json={"max": "safe", "unrated": "hide"})
    try:
        with SessionLocal() as db:
            assert seen(db, ids, KID) == {ids[0]} == seen(db, ids, KID.id)
            # looked up again: a User made by hand (admin by default) still has the kid's rights
            assert seen(db, ids, users.User(KID.id)) == {ids[0]}
            assert seen(db, ids, BOSS.id) == set(ids)  # an admin: no limit
            assert seen(db, ids, users.OWNER.id) == set(ids)
            assert seen(db, ids, 99999) == set() == seen(db, ids, users.User(99999))  # nobody: nothing
        assert users.current_id() == users.OWNER.id  # asked as the kid only for the call
    finally:
        client.put(f"{LIMITS}/42", json={"max": None})
        with SessionLocal() as db:
            for sid, (a, m) in old.items():
                s = db.get_one(Series, sid)
                s.content_rating, s.content_rating_manual = a, m
            db.commit()
        cl.invalidate()


def test_a_library_with_a_password_is_locked_outside_a_request(client):
    shelf = client.post(SHELVES, json={"name": "Locked for threads"}).json()["id"]
    client.put(f"{SHELVES}/{shelf}/password", json={"password": "pw-4471"})
    with SessionLocal() as db:
        sid = db.scalars(select(Series.id).order_by(Series.id)).first()
        assert sid is not None
        db.get_one(Series, sid).shelf_id = shelf
        db.commit()
    try:
        with SessionLocal() as db:
            other = db.scalars(select(Series.id).where(Series.id != sid)).first()
            assert other is not None
            assert seen(db, [sid, other], users.OWNER) == {other}  # no browser has unlocked it here
    finally:
        with SessionLocal() as db:
            db.get_one(Series, sid).shelf_id = None
            db.commit()
        client.put(f"{SHELVES}/{shelf}/password", json={"current": "pw-4471", "password": ""})
        client.delete(f"{SHELVES}/{shelf}")


def test_a_plugins_own_filter_is_asked_as_the_person(client, people):
    asked = Asked()
    asked.calls, asked.scopes = [], []
    manager.plugins[asked.id] = asked
    manager._found = (None, {})
    try:
        with SessionLocal() as db:
            visible_series_for(db, KID.id)
        assert asked.calls == [(KID.id, True, 0, 0)]
        assert asked.scopes == [(True, KID)]  # request.app works, and the person is in the scope
    finally:
        del manager.plugins[asked.id]
        manager._found = (None, {})
