"""Release calendar (#403): MangaUpdates' release lists, the next chapter estimated from them, and the page."""

from datetime import date, datetime, timedelta, UTC

from app.db import SessionLocal
from app.models import Series, SeriesExternalId
from app.plugins import Context
from app.plugins import manager as plugins
from app.plugins.builtin import release_calendar as rc
from app.plugins.builtin.release_calendar import cadence

API = "/api/plugins/release-calendar/api"
TODAY = date(2026, 12, 13)


def weekly(last: date, first_chapter: int, n: int, groups="Viz, MANGA Plus"):
    """n weekly releases, the last on `last`, newest first (as MangaUpdates gives them)."""
    return [
        {"chapter": str(first_chapter + n - 1 - i), "volume": None, "groups": groups, "date": last - timedelta(weeks=i)}
        for i in range(n)
    ]


def test_parse_keeps_dated_rows_newest_first():
    rows = cadence.parse(
        [
            {"record": {"chapter": "1200", "volume": None, "release_date": "2026-11-29", "groups": [{"name": "Viz"}]}},
            {
                "record": {
                    "chapter": "1201",
                    "volume": "",
                    "release_date": "2026-12-06",
                    "groups": [{"name": "Viz"}, {"name": "MANGA Plus"}],
                }
            },
            {"record": {"chapter": "1199", "release_date": ""}},  # no date: left out
            {"record": {"volume": "110", "release_date": "2026-12-01T00:00:00", "groups": []}},
        ]
    )
    assert [(r["chapter"], r["volume"], r["date"].isoformat()) for r in rows] == [
        ("1201", None, "2026-12-06"),
        (None, "110", "2026-12-01"),
        ("1200", None, "2026-11-29"),
    ]
    assert rows[0]["groups"] == "Viz, MANGA Plus"
    assert cadence.number("10-12") == 12 and cadence.number("Extra") is None and cadence.number("12.5") == 12.5


def test_a_weekly_series_comes_a_week_after_its_last_chapter():
    rows = weekly(date(2026, 12, 10), 1190, 10)
    # another group's copy of an old chapter, later, doesn't count; nor does a chapter going back
    rows.append({"chapter": "1195", "volume": None, "groups": "Fans", "date": date(2026, 12, 11)})
    guess = cadence.estimate(rows, TODAY)
    assert guess == {"date": date(2026, 12, 17), "chapter": 1200, "every": 7}


def test_an_estimate_in_the_past_moves_on_by_whole_gaps():
    guess = cadence.estimate(weekly(date(2026, 11, 26), 10, 6), TODAY)  # 17 days ago, still within a break's limit
    assert guess is not None and guess["date"] == date(2026, 12, 17) and guess["chapter"] == 16


def test_no_estimate_for_a_break_or_too_little():
    assert cadence.estimate(weekly(date(2026, 9, 1), 10, 8), TODAY) is None  # over 3 months: a break
    assert cadence.estimate(weekly(date(2026, 12, 10), 10, 2), TODAY) is None  # two chapters only
    # a whole batch on one day is one release
    batch = [{"chapter": str(i), "volume": None, "groups": "", "date": date(2026, 12, 1)} for i in range(1, 30)]
    assert cadence.estimate(batch, TODAY) is None


def test_after_a_half_chapter_comes_the_next_whole_one():
    rows = weekly(date(2026, 12, 3), 48, 4)  # 48 ... 51
    rows.insert(0, {"chapter": "51.5", "volume": None, "groups": "", "date": date(2026, 12, 10)})
    assert (cadence.estimate(rows, TODAY) or {}).get("chapter") == 52
    assert cadence.roll(date(2026, 12, 1), 7, TODAY) == date(2026, 12, 15)
    assert cadence.roll(date(2026, 12, 20), 7, TODAY) == date(2026, 12, 20)


def test_have_by_chapter_or_volume():
    by_chapter = {"unit": "chapter", "chapters": [[1, 52]], "have": [[1, 52]]}
    by_volume = {"unit": "volume", "chapters": [], "have": [[1, 10]]}
    assert rc._have(by_chapter, "52", None) is True and rc._have(by_chapter, "53", None) is False
    assert rc._have(by_chapter, None, "3") is None  # counted in chapters: a volume can't be told
    assert rc._have(by_volume, "100", "12") is False and rc._have(by_volume, "90", "9") is True
    assert rc._have(by_volume, "100", None) is None


def _ctx(db):
    return Context(plugins.plugins[rc.ID], db)


def test_series_are_asked_and_shown(client, monkeypatch):
    """A series matched on MangaUpdates is asked (once a day while followed), its releases kept; the page
    shows the estimate and what came out, with what the library doesn't have."""
    today = date.today()
    asked = []

    def fake(http, mu_id):
        asked.append(mu_id)
        rows = weekly(today - timedelta(days=2), 46, 8)  # chapters 46 ... 53, the last two days ago
        return rows

    monkeypatch.setattr(cadence, "releases", fake)
    with SessionLocal() as db:
        rc.ensure_tables(db)
        db.execute(rc.release.delete())
        db.execute(rc.release_series.delete())
        s = db.query(Series).filter(Series.folder_name == "Hana to Akuma").one()
        sid, status = s.id, s.publication_status
        s.publication_status = "RELEASING"  # other tests' matching may have left it finished
        db.merge(SeriesExternalId(series_id=sid, site="mangaupdates", value="12345"))
        db.commit()
    try:
        with SessionLocal() as db:
            assert (sid, "12345") in rc.due(db)
            assert rc.round_(_ctx(db)) >= 1
            assert "12345" in asked
            assert (sid, "12345") not in rc.due(db)  # asked: not again today
            # tomorrow: due again if someone follows it, else in a week
            later = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=2)
            assert ((sid, "12345") in rc.due(db, later)) == (sid in rc.followed_ids(db))
        r = client.get(f"{API}/releases", params={"scope": "all"}).json()
        up = [x for x in r["upcoming"] if x["series"] == sid]
        assert up and up[0]["chapter"] == 54 and up[0]["estimate"] and up[0]["every"] == 7
        assert up[0]["date"] == (today + timedelta(days=5)).isoformat()
        out = {x["date"]: x for x in r["recent"] if x["series"] == sid}
        # the library has up to chapter 52: 53 is out but not here, 52 is here
        assert out[(today - timedelta(days=2)).isoformat()]["have"] is False
        assert out[(today - timedelta(days=9)).isoformat()]["have"] is True
        assert out[(today - timedelta(days=2)).isoformat()]["chapters"] == ["53"]
        # "mine": not followed yet; a favorite: shown, and on Home
        client.patch(f"/api/series/{sid}", json={"favorite": True})
        favorites = client.get(f"{API}/releases", params={"scope": "favorites"}).json()["upcoming"]
        assert any(x["series"] == sid for x in favorites)
        assert any(x["series"] == sid for x in client.get(f"{API}/releases").json()["upcoming"])
        home = {s["id"]: s for s in client.get("/api/home").json()["sections"]}
        tile = next(x for x in home["release-calendar:coming"]["items"] if x["id"] == str(sid))
        assert tile["subtitle"] == "Ch 54 · in 5 days" and tile["href"] == f"#/series/{sid}"
        # an estimate that passed before the series was asked again: moved on by its gap, never in the past
        with SessionLocal() as db:
            db.execute(
                rc.release_series.update()
                .where(rc.release_series.c.series_id == sid)
                .values(next_date=today - timedelta(days=3))
            )
            db.commit()
        everything = client.get(f"{API}/releases", params={"scope": "all"}).json()["upcoming"]
        up = [x for x in everything if x["series"] == sid]
        assert up[0]["date"] == (today + timedelta(days=4)).isoformat()
        # finished: never asked again, and forgotten at the next round
        with SessionLocal() as db:
            db.get_one(Series, sid).publication_status = "FINISHED"
            db.commit()
            assert all(x[0] != sid for x in rc.due(db, later))
            assert rc.prune(db) >= 1
            db.commit()
        r = client.get(f"{API}/releases", params={"scope": "all"}).json()
        assert all(x["series"] != sid for x in r["upcoming"] + r["recent"])
    finally:
        client.patch(f"/api/series/{sid}", json={"favorite": False})
        with SessionLocal() as db:
            db.get_one(Series, sid).publication_status = status
            db.query(SeriesExternalId).filter_by(series_id=sid, site="mangaupdates").delete()
            db.execute(rc.release.delete())
            db.execute(rc.release_series.delete())
            db.commit()


def test_the_check_now_action(client, monkeypatch):
    with SessionLocal() as db:
        rc.ensure_tables(db)
        monkeypatch.setattr(rc, "due", lambda db, now=None: [])
        assert plugins.plugins[rc.ID].run_global_action(_ctx(db), "check") == "Every series is up to date"
        monkeypatch.setattr(rc, "due", lambda db, now=None: [(1, "1"), (2, "2")])
        rc._wake.clear()
        assert plugins.plugins[rc.ID].run_global_action(_ctx(db), "check") == "Checking 2 series in the background"
        assert rc._wake.is_set()
        rc._wake.clear()
