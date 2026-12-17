"""New books (#395): what a scan adds, as a feed and as a message."""

import zipfile
from datetime import datetime, timedelta, UTC

from app.db import SessionLocal
from app.models import Book, Series
from app.plugins import manager as plugins
from app.plugins.builtin import new_books as nb

API = "/api/plugins/new-books/api"


def clean():
    with SessionLocal() as db:
        nb.ensure_tables(db)
        db.execute(nb.table.delete())
        db.execute(nb.seen.delete())
        db.commit()


def test_a_scan_tells_what_it_added(client, monkeypatch):
    """A new book in a series that was here before is news; the event reaches the plugin, it keeps it and
    sends one message for the scan."""
    from app.scanner import walker
    from tests.conftest import TMP, png

    clean()
    sent = []
    monkeypatch.setattr(nb, "send", lambda ctx, title, body: sent.append((title, body)) or [])
    with SessionLocal() as db:
        s = db.query(Series).filter(Series.folder_name == "Hana to Akuma").one()
        s.added_at = datetime.now(UTC) - timedelta(days=3)  # settled: here before
        db.commit()
        sid = s.id
    folder = TMP / "manga" / "Hana to Akuma"
    new = folder / "Hana_to_Akuma_v09_ch99_[OT].zip"
    with zipfile.ZipFile(new, "w") as z:
        z.writestr("p1.png", png((1, 2, 3)))
    try:
        walker.scan_all()
        plugins.wait_idle()
        with SessionLocal() as db:
            rows = db.execute(nb.table.select()).all()
            book = db.query(Book).filter(Book.path == str(new)).one()
            assert [(r.book_id, r.new_series) for r in rows] == [(book.id, False)]
        import time

        for _ in range(50):  # the message goes out in a thread of its own
            if sent:
                break
            time.sleep(0.1)
        assert len(sent) == 1 and sent[0][1].endswith(": Vol 9 Ch 99")  # "<the series' title>: Vol 9 Ch 99"
        # the feed: all series (the owner follows nothing here yet)
        feed = client.get(f"{API}/feed", params={"scope": "all", "tz": "Europe/Sofia"}).json()
        assert feed["days"][0]["groups"][0]["series"] == book.series_id
        assert feed["days"][0]["groups"][0]["count"] == 1
        # following it (a favorite): in "mine" too, and unseen until looked at
        client.patch(f"/api/series/{book.series_id}", json={"favorite": True})
        assert client.get(f"{API}/unseen").json()["unseen"] == 1
        feed = client.get(f"{API}/feed").json()
        assert feed["days"] and feed["at"]
        # seen up to a time before the book came: still unseen; up to the feed's time: seen
        client.post(f"{API}/seen", json={"at": "2020-01-01T00:00:00+00:00"})
        assert client.get(f"{API}/unseen").json()["unseen"] == 1
        client.post(f"{API}/seen", json={"at": feed["at"]})
        assert client.get(f"{API}/unseen").json()["unseen"] == 0
    finally:
        client.patch(f"/api/series/{sid}", json={"favorite": False})  # even when the scan failed
        new.unlink()
        walker.scan_all()
        clean()


def test_messages(client):
    with SessionLocal() as db:
        hana = db.query(Book).join(Series).filter(Series.folder_name == "Hana to Akuma")
        books = hana.order_by(Book.sort_index).all()[:3]
        rows = [{"book_id": b.id, "series_id": b.series_id, "new_series": False} for b in books]
        three = nb.message(db, rows, only_read=False)
        assert three is not None
        title, body = three
        assert title == "MangaVibe: 3 new books" and body.count("\n") == 0 and body.endswith("(3)")
        one = nb.message(db, rows[:1], only_read=False)
        assert one is not None and one[0] == "MangaVibe: a new book"
        new_series = nb.message(db, [{**rows[0], "new_series": True}], only_read=False)
        assert new_series is not None and new_series[1].startswith("New series: ")
        assert nb.message(db, [], only_read=False) is None


def test_targets(client, monkeypatch):
    """Each target that's set gets the message its way; one that fails doesn't stop the others, and the
    test button says which."""
    calls = []

    def fake(method, url, **kw):
        calls.append((url, kw))
        if "discord" in url:
            raise RuntimeError("down")

    monkeypatch.setattr(nb.http, "request", fake)
    p = plugins.plugins["new-books"]
    from app.plugins import Context

    with SessionLocal() as db:
        ctx = Context(p, db)
        ctx.save_settings(
            {
                "ntfy_url": "https://ntfy.example/t",
                "discord_webhook": "https://discord.example/w",
                "apprise_url": "http://apprise.example/notify/x",
            }
        )
        db.commit()
        try:
            assert p.run_global_action(Context(p, db), "test") == "Not sent to: Discord"
            assert [u for u, _ in calls] == [
                "https://ntfy.example/t",
                "https://discord.example/w",
                "http://apprise.example/notify/x",
            ]
            assert calls[0][1]["params"]["title"] and calls[2][1]["json"]["body"]
        finally:
            Context(p, db).save_settings({})
            db.commit()


def test_youre_behind_with_official_chapters(client, monkeypatch):
    """With the Official chapters plugin's count (its series data "last"), a followed series with more
    chapters out than the library has is listed: Hana to Akuma has up to chapter 52, 55 are out."""
    from app.models import PluginSeriesData

    with SessionLocal() as db:
        sid = db.query(Series.id).filter(Series.folder_name == "Hana to Akuma").scalar()
        db.add(
            PluginSeriesData(
                plugin=nb.OFFICIAL,
                series_id=sid,
                key="last",
                value={"best": {"chapters": 55, "source": "Shonen Jump+", "url": "https://example.org"}},
            )
        )
        # another series' data that isn't what's expected: skipped, not an error
        other = db.query(Series.id).filter(Series.id != sid).limit(1).scalar()
        db.add(PluginSeriesData(plugin=nb.OFFICIAL, series_id=other, key="last", value={"best": 55}))
        db.commit()
    try:
        assert client.get(f"{API}/behind").json()["series"] == []  # Official chapters isn't on
        monkeypatch.setattr(nb, "official_on", lambda: True)
        client.patch(f"/api/series/{sid}", json={"reading_status": "dropped", "favorite": False})
        assert client.get(f"{API}/behind").json()["series"] == []  # not followed (dropped)
        assert [x["series"] for x in client.get(f"{API}/behind", params={"scope": "all"}).json()["series"]] == [sid]
        client.patch(f"/api/series/{sid}", json={"favorite": True})
        found = client.get(f"{API}/behind").json()["series"]
        assert [(x["series"], x["out"], x["have"], x["behind"], x["source"], x["url"]) for x in found] == [
            (sid, 55, 52, 3, "Shonen Jump+", "https://example.org")
        ]
        with SessionLocal() as db:  # the library caught up: nothing to say
            row = db.query(PluginSeriesData).filter_by(plugin=nb.OFFICIAL, series_id=sid).one()
            row.value = {"best": {"chapters": 52}}
            db.commit()
        assert client.get(f"{API}/behind").json()["series"] == []
    finally:
        client.patch(f"/api/series/{sid}", json={"favorite": False, "clear_reading_status": True})
        with SessionLocal() as db:
            db.query(PluginSeriesData).filter_by(plugin=nb.OFFICIAL).delete()
            db.commit()
