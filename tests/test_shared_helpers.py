"""What several parts of the app share (#554, #556): times, the copy of a database, a series' card."""

import sqlite3
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app import times
from app.sqlite_copy import copy_db

NAIVE = datetime(2026, 12, 22, 10, 0, 5, 700)


def test_aware():
    assert times.aware(None) is None
    assert times.aware(NAIVE) == NAIVE.replace(tzinfo=UTC)
    tokyo = NAIVE.replace(tzinfo=timezone(timedelta(hours=9)))
    assert times.aware(tokyo) is tokyo


@pytest.mark.parametrize(
    ("value", "want"),
    [
        ("2026-12-22T10:00:00Z", datetime(2026, 12, 22, 10)),
        ("2026-12-22T19:00:00+09:00", datetime(2026, 12, 22, 10)),
        ("2026-12-22T10:00:00", datetime(2026, 12, 22, 10)),  # no time zone: UTC already
        (datetime(2026, 12, 22, 19, tzinfo=timezone(timedelta(hours=9))), datetime(2026, 12, 22, 10)),
        (NAIVE, NAIVE),
    ],
)
def test_stored_time(value, want):
    got = times.stored_time(value)
    assert got == want and got.tzinfo is None


def test_stored_time_refuses_what_is_no_time():
    with pytest.raises(ValueError):
        times.stored_time("yesterday")


def test_stored_now_and_text():
    assert times.stored_now().tzinfo is None
    assert abs(times.aware(times.stored_now()) - times.now()) < timedelta(seconds=5)
    assert times.iso_seconds(NAIVE) == times.iso_seconds(NAIVE.replace(tzinfo=UTC)) == "2026-12-22T10:00:05Z"


def test_copy_db_replaces_what_was_there(tmp_path):
    for name, rows in (("a.db", 3), ("b.db", 1)):
        db = sqlite3.connect(tmp_path / name)
        db.execute("create table t (n)")
        db.executemany("insert into t values (?)", [(i,) for i in range(rows)])
        db.commit()
        db.close()
    copy_db(tmp_path / "a.db", str(tmp_path / "b.db"))
    db = sqlite3.connect(tmp_path / "b.db")
    assert db.execute("select count(*) from t").fetchone() == (3,)
    db.close()
    (tmp_path / "b.db").unlink()  # nothing holds it open (Windows)


def test_home_and_the_library_show_the_same_card(client):
    library = {s["id"]: s for s in client.get("/api/series?limit=100").json()["items"]}
    sections = {s["id"]: s for s in client.get("/api/home").json()["sections"]}
    cards = sections["added"]["items"]
    assert cards
    for card in cards:
        assert card == library[card["id"]]


def test_a_zero_by_hand_stays_a_zero(client):
    """_clean() leaves "" and spaces out, not 0; no status is UNKNOWN and no synonyms an empty list."""
    sid = client.get("/api/series").json()["items"][0]["id"]
    before = client.get(f"/api/series/{sid}").json()["locked_fields"]
    sent = {"average_score": 0, "publication_status": None, "synonyms": None}
    try:
        r = client.put(f"/api/series/{sid}/metadata", json=sent)
        assert r.status_code == 200, r.text
        assert set(sent) <= set(r.json()["locked_fields"])
        s = client.get(f"/api/series/{sid}").json()
        assert s["average_score"] == 0 and s["publication_status"] == "UNKNOWN"
    finally:
        client.put(
            f"/api/series/{sid}/metadata",
            json={"average_score": None, "unlock": [f for f in sent if f not in before]},
        )
