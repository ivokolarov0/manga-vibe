"""Reading stats (#394): sessions from the pages read, and the numbers the Stats page shows."""

from datetime import date, datetime, timedelta, UTC

from app.db import SessionLocal
from app.plugins import manager as plugins
from app.plugins.builtin.reading_stats import store

API = "/api/plugins/reading-stats/api"


def ev(at, page, previous, book=900, series=1, user=1, completed=False, kind="chapter"):
    return {
        "at": at.isoformat(),
        "user_id": user,
        "book_id": book,
        "series_id": series,
        "page": page,
        "previous": previous,
        "pages": 40,
        "completed": completed,
        "kind": kind,
    }


def fresh(db):
    store.ensure_table(db)
    db.execute(store.table.delete())
    db.commit()


def rows(db):
    return db.execute(store.table.select().order_by(store.table.c.id)).all()


def test_sessions_from_pages(client):  # client: the database is set up
    t0 = datetime(2026, 3, 2, 20, 0, tzinfo=UTC)
    with SessionLocal() as db:
        fresh(db)
        store.record(db, ev(t0, 0, None))  # opened
        store.record(db, ev(t0 + timedelta(seconds=30), 1, 0))  # a page each 30 s
        store.record(db, ev(t0 + timedelta(seconds=60), 2, 1))
        store.record(db, ev(t0 + timedelta(seconds=70), 30, 2))  # a slider jump: not 28 pages read
        store.record(db, ev(t0 + timedelta(seconds=100), 39, 30, completed=True))
        # a long break: a new session, the break not counted
        store.record(db, ev(t0 + timedelta(minutes=30), 0, 39))
        store.record(db, ev(t0 + timedelta(minutes=31), 1, 0))
        # another book, another session
        store.record(db, ev(t0 + timedelta(minutes=32), 0, None, book=901, kind="volume"))
        db.commit()
        r = rows(db)
        assert len(r) == 3
        a, b, c = r
        assert a.seconds == 100 and a.chapters == 1 and a.volumes == 0
        assert a.pages == 1 + 1 + 12 + 9  # 1, 1, then the jump at most 2 + 10 (1 a second), then 9
        assert (b.seconds, b.pages) == (60, 1)
        assert (c.book_id, c.seconds, c.pages) == (901, 0, 0)
        fresh(db)


def test_streaks():
    d = date(2026, 5, 10)
    days = {
        d,
        d - timedelta(days=1),
        d - timedelta(days=2),
        d - timedelta(days=10),
        d - timedelta(days=11),
        d - timedelta(days=12),
        d - timedelta(days=13),
    }
    assert store.streaks(days, d) == {"current": 3, "longest": 4}
    # nothing yet today: the streak up to yesterday still counts
    assert store.streaks(days - {d}, d)["current"] == 2
    assert store.streaks(set(), d) == {"current": 0, "longest": 0}


def test_summary_and_year(client):
    sid = next(s["id"] for s in client.get("/api/series", params={"q": "Hana to Akuma"}).json()["items"])
    book = client.get(f"/api/series/{sid}/books").json()[0]["id"]
    now = datetime.now(UTC)
    with SessionLocal() as db:
        fresh(db)
        for page in range(5):  # five pages a minute apart, today
            store.record(
                db,
                ev(
                    now - timedelta(minutes=5 - page),
                    page,
                    page - 1 if page else None,
                    book=book,
                    series=sid,
                    completed=page == 4,
                ),
            )
        store.record(db, ev(now - timedelta(days=3), 0, None, book=book, series=sid))
        store.record(db, ev(now - timedelta(days=3) + timedelta(seconds=40), 1, 0, book=book, series=sid))
        db.commit()
    try:
        s = client.get(f"{API}/summary", params={"tz": "Europe/Sofia"}).json()
        assert s["periods"]["today"]["seconds"] == 240 and s["periods"]["today"]["pages"] == 4
        assert s["periods"]["today"]["chapters"] == 1
        assert s["periods"]["all"]["seconds"] == 280 and s["periods"]["all"]["sessions"] == 2
        assert s["streak"]["current"] >= 1 and s["since"]
        assert len(s["days"]) == 2 and s["years"]
        assert s["top"]["series"][0]["id"] == sid and s["top"]["series"][0]["seconds"] == 280
        y = client.get(f"{API}/year", params={"year": s["years"][0], "tz": "Europe/Sofia"}).json()
        assert y["seconds"] >= 240 and y["days"] >= 1 and len(y["months"]) == 12
        assert [x["id"] for x in y["started"]] == [sid] or y["year"] != datetime.now().year
        assert y["busiest_month"]["seconds"] > 0
        # a bad time zone falls back to UTC (a folder of zones too); someone else's stats need an admin
        assert client.get(f"{API}/summary", params={"tz": "Mars/Base"}).status_code == 200
        assert client.get(f"{API}/summary", params={"tz": "America"}).status_code == 200
        assert client.get(f"{API}/year", params={"year": 9999}).status_code == 422
        assert client.get(f"{API}/summary", params={"user": "all"}).json()["user"] == "all"
        assert client.get(f"{API}/summary", params={"user": "x"}).status_code == 400
        assert client.get(f"{API}/people").json()[0]["id"] == 1
        # clearing
        assert client.delete(f"{API}/mine").json()["removed"] == 2
        s = client.get(f"{API}/summary").json()
        assert s["since"] is None and s["periods"]["all"]["seconds"] == 0
    finally:
        with SessionLocal() as db:
            fresh(db)


def test_empty_sessions_and_finished_by_year(client):
    """A book opened and closed without reading counts nowhere; a series read over two years is finished
    in the second."""
    sid = next(s["id"] for s in client.get("/api/series", params={"q": "Hana to Akuma"}).json()["items"])
    now = datetime.now(UTC)
    with SessionLocal() as db:
        fresh(db)
        store.record(db, ev(now - timedelta(days=1), 3, 3, series=sid))  # nothing read
        db.commit()
        assert store.summary(db, 1, UTC)["streak"]["current"] == 0
        assert store.summary(db, 1, UTC)["periods"]["all"]["sessions"] == 0
        assert store.first_sessions(db, 1) == {}
        # finished: chapters in an earlier year, the last one this year
        store.record(db, ev(datetime(now.year - 1, 6, 1, tzinfo=UTC), 39, 38, book=901, series=sid, completed=True))
        store.record(db, ev(datetime(now.year, 1, 2, tzinfo=UTC), 39, 38, book=902, series=sid, completed=True))
        db.commit()
        last = store.last_finished(db, 1)[sid]
        assert last.year == now.year
        fresh(db)


def test_the_reader_sends_pages(client):
    """PUT progress (the reader's save) reaches the plugin, a book finished by its reader too; the Read
    button doesn't."""
    sid = next(s["id"] for s in client.get("/api/series", params={"q": "Hana to Akuma"}).json()["items"])
    book = client.get(f"/api/series/{sid}/books").json()[1]["id"]
    with SessionLocal() as db:
        fresh(db)
    try:
        client.put(f"/api/books/{book}/progress", json={"page": 0, "reader": True})
        client.put(f"/api/books/{book}/progress", json={"page": 1, "reader": True})
        client.put(f"/api/books/{book}/progress", json={"page": 2, "completed": True})  # a button
        plugins.wait_idle()
        with SessionLocal() as db:
            r = rows(db)
            assert len(r) == 1 and r[0].book_id == book and r[0].last_page == 1 and r[0].pages == 1
        # a text book's reader marks it read itself: that's reading, and a book finished
        client.put(f"/api/books/{book}/progress", json={"page": 0, "completed": False})
        client.put(f"/api/books/{book}/progress", json={"page": 2, "completed": True, "reader": True})
        plugins.wait_idle()
        with SessionLocal() as db:
            assert sum(x.chapters + x.volumes for x in rows(db)) == 1
    finally:
        client.put(f"/api/books/{book}/progress", json={"page": 0, "completed": False})
        with SessionLocal() as db:
            fresh(db)
