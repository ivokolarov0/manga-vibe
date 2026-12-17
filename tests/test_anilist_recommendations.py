"""Recommendations (issue #244): the built-in plugin that shows "If you liked this" (AniList and MangaBaka
combined) and "Readers also like" (MangaBaka) at the end of the series page. Recorded answers, no network."""

import io
import json

import httpx
import pytest
from PIL import Image

from app.metadata import http
from app.models import PluginSeriesData, Series

PID = "anilist-recommendations"
API = f"/api/plugins/{PID}/api"
HANA_AL, B_AL = 70001, 50001


def media(mid, title, rating, adult=False, cover=True):
    out = cover  # a series without a cover in these answers is one still coming out: no totals yet
    return {
        "rating": rating,
        "mediaRecommendation": {
            "id": mid,
            "type": "MANGA",
            "isAdult": adult,
            "siteUrl": f"https://anilist.co/manga/{mid}",
            "format": "MANGA",
            "countryOfOrigin": "KR",
            "startDate": {"year": 2015},
            "status": "FINISHED" if out else "RELEASING",
            "volumes": 10 if out else None,
            "chapters": 90 if out else None,
            "title": {"romaji": f"{title} romaji", "english": title, "native": None},
            "coverImage": {"large": f"https://s4.anilist.co/file/{mid}.jpg" if cover else None},
        },
    }


RECS = [
    media(B_AL, "Series B on AniList", 40),
    media(50002, "Elsewhere", 30),
    media(50003, "Not liked", 0),
    media(50004, "Adult", 20, adult=True),
    media(50005, "No cover", 10, cover=False),
    {"rating": 5, "mediaRecommendation": None},
]
HANA_MB = 900


def baka(mid, title, al=None, mu=None, rating="safe", state="active", cover=True):
    """One series of a MangaBaka rail."""
    return {
        "score": 0.5,
        "series": {
            "id": mid,
            "state": state,
            "title": title,
            "romanized_title": f"{title} romaji",
            "native_title": None,
            "type": "manhwa",
            "original_language": "ko",
            "year": 2019,
            "content_rating": rating,
            "status": "releasing",
            "total_chapters": "120",
            "final_volume": None,
            "canonical_url": f"https://mangabaka.org/manhwa/{mid}/x",
            "cover": {"x350": {"x2": f"https://cdn.mangabaka.dev/imgproxy/{mid}"}} if cover else {},
            "source": {"anilist": {"id": al}, "manga_updates": {"id": mu}},
        },
    }


SIMILAR = [
    baka(901, "Self", al=HANA_AL),
    baka(902, "No cover on AniList", al=50005),
    baka(903, "Only on MangaBaka"),
    baka(904, "Porn", rating="pornographic"),
    baka(905, "Merged away", state="merged"),
    baka(906, "Series B by its MU id", mu="abc1"),
    baka(907, "Not liked on AniList", al=50003),
]
READERS = [baka(911, "Also read"), baka(912, "Series B again", al=B_AL)]
state = {"up": True, "calls": [], "mb": False}


def jpeg():
    b = io.BytesIO()
    Image.new("RGB", (46, 65), (30, 30, 200)).save(b, "JPEG")
    return b.getvalue()


def handler(request: httpx.Request):
    state["calls"].append(request.url.host)
    if request.url.host == "graphql.anilist.co":
        if not state["up"]:
            return httpx.Response(500)
        body = json.loads(request.content)
        if body["variables"]["id"] != HANA_AL:
            return httpx.Response(
                404, json={"data": {"Media": None}, "errors": [{"message": "Not Found.", "status": 404}]}
            )
        return httpx.Response(200, json={"data": {"Media": {"recommendations": {"nodes": RECS}}}})
    if request.url.host in ("s4.anilist.co", "cdn.mangabaka.dev"):
        return httpx.Response(200, content=jpeg())
    if request.url.host == "api.mangabaka.org" and state["mb"]:
        if not state["up"]:
            return httpx.Response(500)
        path = request.url.path
        if path == f"/v1/source/anilist/{HANA_AL}":
            return httpx.Response(200, json={"status": 200, "data": {"series": [{"id": HANA_MB, "state": "active"}]}})
        if path == f"/v1/series/{HANA_MB}/similar":
            return httpx.Response(200, json={"status": 200, "data": SIMILAR})
        if path == f"/v1/series/{HANA_MB}/readers-also-like":
            return httpx.Response(200, json={"status": 200, "data": READERS})
    return httpx.Response(404, json={"status": 404, "message": "Not Found"})


@pytest.fixture
def series(client):
    """Hana to Akuma matched on AniList, Series B too (as one of its recommendations); nothing saved."""
    from app.db import SessionLocal

    http.transport = httpx.MockTransport(handler)
    state.update(up=True, calls=[], mb=False)
    with SessionLocal() as db:
        hana = db.query(Series).filter_by(folder_name="Hana to Akuma").one()
        b = db.query(Series).filter_by(folder_name="Series B").one()
        old = {hana.id: (hana.anilist_id, hana.mangaupdates_id), b.id: (b.anilist_id, b.mangaupdates_id)}
        hana.anilist_id, b.anilist_id = HANA_AL, B_AL
        b.mangaupdates_id = str(int("abc1", 36))
        db.query(PluginSeriesData).filter_by(plugin=PID).delete()
        db.commit()
        ids = {"hana": hana.id, "b": b.id}
    client.post(f"/api/plugins/{PID}/actions/clear")
    yield ids
    http.transport = None
    client.put(f"/api/plugins/{PID}/settings", json={"covers": "", "count": "", "days": "", "mangabaka": ""})
    with SessionLocal() as db:
        for sid, (aid, mu) in old.items():
            db.get_one(Series, sid).anilist_id, db.get_one(Series, sid).mangaupdates_id = aid, mu
        db.query(PluginSeriesData).filter_by(plugin=PID).delete()
        db.commit()


def test_on_by_default_with_its_panel(client):
    info = next(p for p in client.get("/api/plugins").json()["plugins"] if p["id"] == PID)
    assert info["enabled"] is True and info["warnings"] == []
    assert any("graphql.anilist.co" in x for x in info["permissions"])
    page = client.get("/").text
    assert 'x-data="anilistRecs()"' in page


def test_recommendations(client, series):
    items = client.get(f"{API}/series/{series['hana']}").json()["items"]
    assert [i["id"] for i in items] == [str(B_AL), "50002", "50005"]  # no zero rating, no adult, no empty entry
    assert {i["site"] for i in items} == {"AniList"}
    here, there, bare = items
    assert here["local"] and here["href"] == f"#/series/{series['b']}"
    assert here["cover"].startswith(f"/api/series/{series['b']}/poster")  # its own poster
    assert not there["local"] and there["href"] == "https://anilist.co/manga/50002"
    assert there["title"] == "Elsewhere" and there["year"] == 2015 and there["country"] == "KR"
    assert (there["status"], there["volumes"], there["chapters"]) == ("FINISHED", 10, 90)
    assert (bare["status"], bare["volumes"], bare["chapters"]) == ("RELEASING", None, None)
    assert there["cover"] == f"{API}/covers/50002?series={series['hana']}"  # saved on the server by default
    assert bare["cover"] is None
    # kept: the second view doesn't ask AniList
    calls = len(state["calls"])
    assert client.get(f"{API}/series/{series['hana']}").json()["items"] == items
    assert len(state["calls"]) == calls


def test_covers_are_saved_on_the_server(client, series):
    client.get(f"{API}/series/{series['hana']}")
    r = client.get(f"{API}/covers/50002?series={series['hana']}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert "max-age" in r.headers["cache-control"]
    calls = len(state["calls"])
    assert client.get(f"{API}/covers/50002?series={series['hana']}").content == r.content
    assert len(state["calls"]) == calls  # from the server's copy
    # only covers the series recommends
    assert client.get(f"{API}/covers/12345?series={series['hana']}").status_code == 404
    assert "covers" in client.get("/api/plugins").text  # the status line counts them


def test_hotlinked_covers(client, series):
    assert client.put(f"/api/plugins/{PID}/settings", json={"covers": "hotlink"}).status_code == 200
    here, there, _ = client.get(f"{API}/series/{series['hana']}").json()["items"]
    assert here["local"] and here["cover"].startswith("/api/series/")  # still its own poster
    assert there["cover"] == "https://s4.anilist.co/file/50002.jpg"
    assert client.put(f"/api/plugins/{PID}/settings", json={"count": "1"}).status_code == 400  # not an option


def test_how_many(client, series, monkeypatch):
    monkeypatch.setitem(globals(), "RECS", [media(60000 + n, f"Rec {n}", 50 - n) for n in range(8)])
    assert client.put(f"/api/plugins/{PID}/settings", json={"count": "5"}).status_code == 200
    assert len(client.get(f"{API}/series/{series['hana']}").json()["items"]) == 5


def test_no_match_or_anilist_down_shows_nothing(client, series):
    nothing = {"items": [], "readers": []}
    assert client.get(f"{API}/series/{series['b']}").json() == nothing  # AniList: no such manga
    hana = client.get(f"/api/series/{series['hana']}").json()
    from app.db import SessionLocal

    with SessionLocal() as db:
        db.get_one(Series, series["hana"]).anilist_id = None
        db.commit()
    calls = len(state["calls"])
    assert client.get(f"{API}/series/{series['hana']}").json() == nothing  # not matched: not asked
    assert len(state["calls"]) == calls
    with SessionLocal() as db:
        db.get_one(Series, series["hana"]).anilist_id = HANA_AL
        db.commit()
    state["up"] = False
    r = client.get(f"{API}/series/{series['hana']}")
    assert r.status_code == 200 and r.json() == nothing
    calls = len(state["calls"])
    client.get(f"{API}/series/{series['hana']}")
    assert len(state["calls"]) == calls  # not asked again on every view while it's down
    assert hana["title"]


def test_an_older_save_is_asked_again(client, series):
    """Saved before AniList's answer had a status and totals: asked for again on the next view, not
    shown without them until it expires."""
    import time
    from app.db import SessionLocal

    old = {
        "id": 50002,
        "rating": 30,
        "adult": False,
        "title": {"english": "Elsewhere"},
        "format": "MANGA",
        "country": "KR",
        "year": 2015,
        "cover": None,
        "url": "https://anilist.co/manga/50002",
    }
    with SessionLocal() as db:
        db.add(
            PluginSeriesData(
                plugin=PID,
                series_id=series["hana"],
                key="recs",
                value={"for": HANA_AL, "until": time.time() + 86400, "items": [old]},
            )
        )
        db.commit()
    items = client.get(f"{API}/series/{series['hana']}").json()["items"]
    assert "graphql.anilist.co" in state["calls"]
    assert next(i for i in items if i["id"] == "50002")["status"] == "FINISHED"


def test_an_older_save_is_kept_while_anilist_is_down(client, series):
    import time
    from app.db import SessionLocal

    old = {
        "id": 50002,
        "rating": 30,
        "adult": False,
        "title": {"english": "Elsewhere"},
        "format": "MANGA",
        "country": "KR",
        "year": 2015,
        "cover": None,
        "url": "https://anilist.co/manga/50002",
    }
    with SessionLocal() as db:
        db.add(
            PluginSeriesData(
                plugin=PID,
                series_id=series["hana"],
                key="recs",
                value={"for": HANA_AL, "until": time.time() - 1, "items": [old]},
            )
        )
        db.commit()
    state["up"] = False
    items = client.get(f"{API}/series/{series['hana']}").json()["items"]
    assert [i["id"] for i in items] == ["50002"]  # what it had, not nothing
    state["up"] = True
    calls = len(state["calls"])
    client.get(f"{API}/series/{series['hana']}")
    assert len(state["calls"]) == calls  # and not asked again on every view


def test_an_odd_mangabaka_answer_leaves_anilist_alone(client, series):
    state["mb"] = True

    def odd(request):
        if request.url.host == "api.mangabaka.org":
            state["calls"].append(request.url.host)
            return httpx.Response(200, json={"status": 200, "data": [{"series": "not an object"}]})
        return handler(request)

    http.transport = httpx.MockTransport(odd)
    r = client.get(f"{API}/series/{series['hana']}")
    assert r.status_code == 200
    assert [i["id"] for i in r.json()["items"]] == [str(B_AL), "50002", "50005"] and r.json()["readers"] == []
    calls = len(state["calls"])
    client.get(f"{API}/series/{series['hana']}")
    assert len(state["calls"]) == calls  # retried later, like MangaBaka being down


def test_a_series_matched_only_on_mangabaka_is_found_in_the_library(client, series):
    from app.db import SessionLocal

    state["mb"] = True
    with SessionLocal() as db:
        b = db.get_one(Series, series["b"])
        old = b.metadata_source
        b.metadata_source = {"provider": "mangabaka", "id": "911"}
        b.set_external_id("mangabaka", "911")  # what a MangaBaka match keeps (#332)
        db.commit()
    try:
        readers = client.get(f"{API}/series/{series['hana']}").json()["readers"]
        # 911 has no id but MangaBaka's: still Series B here (and 912, Series B by AniList id, not twice)
        assert [i["id"] for i in readers] == ["mb911"]
        assert readers[0]["local"] and readers[0]["href"] == f"#/series/{series['b']}"
    finally:
        with SessionLocal() as db:
            db.get_one(Series, series["b"]).metadata_source = old
            db.get_one(Series, series["b"]).set_external_id("mangabaka", None)
            db.commit()


def test_mangabaka_fills_in_and_adds(client, series):
    state["mb"] = True
    r = client.get(f"{API}/series/{series['hana']}").json()
    # both name 50005: first, once. Then AniList's and MangaBaka's own in turns. Not this series itself,
    # nothing adult, nothing merged away, and Series B once although MangaBaka names it by its MU id.
    # AniList's rating-0 entry is left out, so MangaBaka's for the same series is its own row
    assert [i["id"] for i in r["items"]] == ["50005", str(B_AL), "50002", "mb903", "mb907"]
    both, here, _, mb_only, _ = r["items"]
    assert both["site"] == "AniList" and both["cover"] == f"{API}/covers/50005?series={series['hana']}"
    # AniList has no chapter count for a series still coming out; MangaBaka's fills it in
    assert (both["status"], both["volumes"], both["chapters"]) == ("RELEASING", None, 120)
    assert (mb_only["status"], mb_only["chapters"]) == ("RELEASING", 120)
    assert here["local"] and here["href"] == f"#/series/{series['b']}"
    assert not mb_only["local"] and mb_only["site"] == "MangaBaka"
    assert mb_only["href"] == "https://mangabaka.org/manhwa/903/x" and mb_only["title"] == "Only on MangaBaka"
    assert mb_only["country"] == "KR" and mb_only["year"] == 2019
    # Readers also like: MangaBaka's own row, with the series you have linked here
    assert [i["id"] for i in r["readers"]] == ["mb911", "mb912"]
    assert r["readers"][1]["local"] and r["readers"][1]["href"] == f"#/series/{series['b']}"
    # the cover AniList didn't have comes from MangaBaka's image server, then from the server's copy
    cover = client.get(f"{API}/covers/50005?series={series['hana']}")
    assert cover.status_code == 200 and cover.headers["content-type"] == "image/jpeg"
    assert client.get(f"{API}/covers/mb911?series={series['hana']}").status_code == 200
    # the cover route builds the rows as the page does: mb907 isn't merged into AniList's unliked 50003
    assert client.get(f"{API}/covers/mb907?series={series['hana']}").status_code == 200
    assert client.get(f"{API}/covers/mb999?series={series['hana']}").status_code == 404  # not recommended
    assert client.get(f"{API}/covers/..%2Fx?series={series['hana']}").status_code == 404
    # kept: the second view asks neither site
    calls = len(state["calls"])
    assert client.get(f"{API}/series/{series['hana']}").json() == r
    assert len(state["calls"]) == calls


def test_mangabaka_hotlinked_covers(client, series):
    state["mb"] = True
    assert client.put(f"/api/plugins/{PID}/settings", json={"covers": "hotlink"}).status_code == 200
    r = client.get(f"{API}/series/{series['hana']}").json()
    assert r["items"][0]["cover"] == "https://cdn.mangabaka.dev/imgproxy/902"
    assert r["readers"][0]["cover"] == "https://cdn.mangabaka.dev/imgproxy/911"


def test_anilist_only(client, series):
    state["mb"] = True
    assert client.put(f"/api/plugins/{PID}/settings", json={"mangabaka": "off"}).status_code == 200
    r = client.get(f"{API}/series/{series['hana']}").json()
    assert [i["id"] for i in r["items"]] == [str(B_AL), "50002", "50005"] and r["readers"] == []
    assert "api.mangabaka.org" not in state["calls"]


def test_matched_on_mangabaka_only(client, series):
    from app.db import SessionLocal

    state["mb"] = True
    with SessionLocal() as db:
        hana = db.get_one(Series, series["hana"])
        old = hana.metadata_source
        hana.anilist_id, hana.metadata_source = None, {"provider": "mangabaka", "id": str(HANA_MB)}
        hana.set_external_id("mangabaka", HANA_MB)  # what a MangaBaka match keeps (#332)
        db.commit()
    try:
        r = client.get(f"{API}/series/{series['hana']}").json()
        assert "graphql.anilist.co" not in state["calls"]  # no AniList match: AniList isn't asked
        assert {i["site"] for i in r["items"]} == {"MangaBaka"} and "mb903" in [i["id"] for i in r["items"]]
        assert [i["id"] for i in r["readers"]] == ["mb911", "mb912"]
    finally:
        with SessionLocal() as db:
            hana = db.get_one(Series, series["hana"])
            hana.anilist_id, hana.metadata_source = HANA_AL, old
            hana.set_external_id("mangabaka", None)
            db.commit()


def test_mangabaka_down_still_shows_anilist(client, series):
    state["mb"] = True

    def handler_down(request):
        if request.url.host == "api.mangabaka.org":
            state["calls"].append(request.url.host)
            return httpx.Response(500)
        return handler(request)

    http.transport = httpx.MockTransport(handler_down)
    r = client.get(f"{API}/series/{series['hana']}").json()
    assert [i["id"] for i in r["items"]] == [str(B_AL), "50002", "50005"] and r["readers"] == []
    calls = len(state["calls"])
    client.get(f"{API}/series/{series['hana']}")
    assert len(state["calls"]) == calls  # not asked again on every view while it's down


def test_switched_off_shows_nothing(client, series):
    assert client.put(f"/api/plugins/{PID}", json={"enabled": False}).status_code == 200
    try:
        assert 'x-data="anilistRecs()"' not in client.get("/").text
        assert client.get(f"{API}/series/{series['hana']}").status_code == 404
    finally:
        client.put(f"/api/plugins/{PID}", json={"enabled": True})
