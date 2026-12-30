"""Matching, providers (recorded responses, no network), metadata API and filters."""

import io
import json

import httpx
import pytest
from PIL import Image

from app.metadata import http, matcher

# ---------------------------------------------------------------- recorded provider responses

HANA_AL = {
    "id": 30002,
    "idMal": 2002,
    "siteUrl": "https://anilist.co/manga/30002",
    "title": {"romaji": "Hana to Akuma", "english": "The Flower and the Demon", "native": "花と悪魔"},
    "synonyms": ["Devil with Flower"],
    "description": "Vivi, a demon...<br><br><i>(Source)</i>",
    "status": "FINISHED",
    "format": "MANGA",
    "countryOfOrigin": "JP",
    "chapters": 54,
    "volumes": 10,
    "averageScore": 77,
    "startDate": {"year": 2007},
    "genres": ["Romance", "Comedy"],
    "tags": [
        {"name": "Shoujo", "rank": 90, "isMediaSpoiler": False},
        {"name": "Demons", "rank": 80, "isMediaSpoiler": False},
        {"name": "Twist Ending", "rank": 60, "isMediaSpoiler": True},
    ],
    "coverImage": {"extraLarge": "https://img.test/hana.jpg"},
    "bannerImage": None,
    "staff": {"edges": [{"role": "Story & Art", "node": {"name": {"full": "Hisamu Oto"}}}]},
    "externalLinks": [{"site": "Official Site", "url": "https://example.jp/hana", "type": "INFO"}],
}
OTHER_AL = {
    **HANA_AL,
    "id": 99,
    "title": {"romaji": "Hanako-kun", "english": None, "native": None},
    "synonyms": [],
    "siteUrl": "https://anilist.co/manga/99",
    "idMal": None,
}
MU_SEARCH = {
    "results": [
        {
            "hit_title": "Hana to Akuma",
            "record": {
                "series_id": 39643425366,
                "title": "Hana to Akuma",
                "url": "https://www.mangaupdates.com/series/i7mo6s6/hana-to-akuma",
                "image": {"url": {"original": "https://img.test/mu.jpg"}},
                "type": "Manga",
                "year": "2007",
            },
        }
    ]
}
MU_SERIES = {
    "series_id": 39643425366,
    "title": "Hana to Akuma",
    "url": "https://www.mangaupdates.com/series/i7mo6s6/hana-to-akuma",
    "associated": [{"title": "Devil with Flower"}, {"title": "花と悪魔"}, {"title": "花与恶魔"}],
    "description": "15-years-ago Vivi, the demon...<BR>",
    "image": {"url": {"original": "https://img.test/mu.jpg"}},
    "type": "Manga",
    "year": "2007",
    "bayesian_rating": 8.56,
    "status": "10 Volumes (Complete)\n5 Kanzenban Volumes (Complete)",
    "completed": True,
    "genres": [{"genre": "Fantasy"}, {"genre": "Romance"}],
    "categories": [{"category": "Adopted Protagonist", "votes": 16}],
    "authors": [{"name": "OTO Hisamu", "type": "Author"}, {"name": "OTO Hisamu", "type": "Artist"}],
}

MB_SERIES = {
    "id": 10776,
    "state": "active",
    "merged_with": None,
    "canonical_url": "https://mangabaka.org/manga/10776/Hana-to-Akuma",
    "title": "Hana to Akuma",
    "native_title": "花と悪魔",
    "romanized_title": "Hana to Akuma",
    "secondary_titles": {
        "en": [{"type": "official", "title": "The Flower and the Demon", "note": None}],
        "ko": [{"type": "official", "title": "꽃과 악마", "note": None}],
    },
    "cover": {"raw": {"url": "https://img.test/mb.jpg"}, "x350": {"x2": "https://img.test/mb-350.jpg"}},
    "authors": ["OTO Hisamu"],
    "artists": ["OTO Hisamu"],
    "description": "Vivi, a demon...<br>",
    "year": 2007,
    "status": "completed",
    "content_rating": "safe",
    "type": "manga",
    "original_language": "ja",
    "rating": 77.4,
    "final_volume": "10",
    "total_chapters": "54",
    "genres": ["romance", "slice_of_life"],
    "tags_v2": [{"name": "Demons", "is_spoiler": False}, {"name": "Twist Ending", "is_spoiler": True}],
    "source": {
        "anilist": {"id": 30002},
        "my_anime_list": {"id": 2002},
        "manga_updates": {"id": "i7mo6s6"},
        "kitsu": {"id": None},
    },
}
MB_MERGED = {"id": 5, "state": "merged", "merged_with": 10776}

state = {"anilist_up": True, "mu_up": True, "mb_up": False, "al_results": [HANA_AL], "calls": []}


def _png():
    b = io.BytesIO()
    Image.new("RGB", (460, 650), (200, 30, 30)).save(b, "JPEG")
    return b.getvalue()


def handler(request: httpx.Request):
    state["calls"].append(request.url.host)
    if request.url.host == "graphql.anilist.co":
        if not state["anilist_up"]:
            return httpx.Response(403, json={"errors": [{"message": "API disabled", "status": 403}]})
        body = json.loads(request.content)
        if "$id" in body["query"]:
            m = next(x for x in [HANA_AL, OTHER_AL] if x["id"] == body["variables"]["id"])
            return httpx.Response(200, json={"data": {"Media": m}})
        return httpx.Response(200, json={"data": {"Page": {"media": state["al_results"]}}})
    if request.url.host == "api.mangaupdates.com":
        if not state["mu_up"]:
            return httpx.Response(503)
        if request.url.path.endswith("/series/search"):
            return httpx.Response(200, json=MU_SEARCH)
        return httpx.Response(200, json=MU_SERIES)
    if request.url.host == "api.mangabaka.org":  # off unless a test turns it on (state["mb_up"])
        if not state.get("mb_up"):
            return httpx.Response(503)
        state.setdefault("mb_requests", []).append(request)
        if request.url.path.endswith("/series/search"):
            return httpx.Response(200, json={"status": 200, "data": [MB_SERIES, MB_MERGED]})
        found = {"10776": MB_SERIES, "5": MB_MERGED}.get(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, json={"status": 200, "data": found}) if found else httpx.Response(404)
    if request.url.host == "img.test":
        return httpx.Response(200, content=_png())
    return httpx.Response(404)


@pytest.fixture(autouse=True)
def mock_http():
    from app.metadata import service

    service._down_until.clear()
    http.transport = httpx.MockTransport(handler)
    state.update(anilist_up=True, mu_up=True, mb_up=False, mb_requests=[], al_results=[HANA_AL], calls=[])
    yield
    state["mb_up"] = False
    http.transport = None


# ---------------------------------------------------------------- matcher units


@pytest.mark.parametrize(
    "folder,query,year",
    [
        ("[Group] Berserk (1989) (Digital)", "Berserk", 1989),
        ("Hana_to_Akuma", "Hana to Akuma", None),
        ("One Piece {tags} (Official)", "One Piece", None),
        ("20th Century Boys", "20th Century Boys", None),
    ],
)
def test_clean_query(folder, query, year):
    assert matcher.clean_query(folder) == (query, year)


def test_scoring_and_pick():
    assert matcher.score("Hana to Akuma", ["Hana to Akuma!"]) == 100
    assert matcher.score("hana to akuma", ["Devil with Flower", "花と悪魔", "Hana to Akuma"]) == 100
    assert matcher.score("Berserk", ["Berserk"], cand_format="NOVEL") == 85
    assert matcher.score("Berserk", ["Berserk"], 1989, 2016) == 90
    assert matcher.pick([(100, "a"), (95, "b")]) is None  # not 10 points ahead
    assert matcher.pick([(100, "a"), (60, "b")]) == "a"
    assert matcher.pick([(85, "a")]) is None  # below threshold


def test_mangaupdates_url_ids():
    from app.plugins.builtin.mangaupdates import MangaUpdates

    assert MangaUpdates().id_from_url("https://www.mangaupdates.com/series/i7mo6s6/hana") == "39643425366"


def test_mangabaka_record():
    from app.plugins.builtin.mangabaka import MangaBaka, normalize

    d = normalize(MB_SERIES)
    assert (d["title_romaji"], d["title_english"], d["title_native"]) == ("Hana to Akuma", None, "花と悪魔")
    assert d["synonyms"] == ["The Flower and the Demon", "꽃과 악마"]
    assert (d["publication_status"], d["format"], d["country_of_origin"]) == ("FINISHED", "MANGA", "JP")
    assert (d["chapters_total"], d["volumes_total"], d["average_score"], d["start_year"]) == (54, 10, 77, 2007)
    assert d["authors"] == [{"name": "OTO Hisamu", "role": "Author, Artist"}]
    assert d["genres"] == ["Romance", "Slice of Life"]  # written as AniList does
    assert d["tags"][1] == {"name": "Twist Ending", "rank": None, "spoiler": True}
    # the ids it knows on the other sites; MangaUpdates' base-36 id becomes the API's decimal one
    assert d["ids"] == {"mangabaka": 10776, "anilist": 30002, "mal": 2002, "mangaupdates": "39643425366"}
    assert [link["site"] for link in d["links"]] == ["MangaBaka", "AniList", "MyAnimeList", "MangaUpdates"]
    assert d["cover_url"] == "https://img.test/mb.jpg"
    # a malformed id is left out instead of breaking the record; a decimal MangaUpdates id stays as it is
    odd = normalize(
        {
            **MB_SERIES,
            "source": {"anilist": {"id": "abc"}, "my_anime_list": {"id": ""}, "manga_updates": {"id": "39643425366"}},
        }
    )
    assert odd["ids"] == {"mangabaka": 10776, "mangaupdates": "39643425366"}
    assert [link["url"] for link in odd["links"]][1:] == ["https://www.mangaupdates.com/series/i7mo6s6"]
    p = MangaBaka()
    assert p.id_from_url("https://mangabaka.org/manga/10776/Hana-to-Akuma") == "10776"
    assert p.id_from_url("https://mangabaka.org/10776") == "10776"
    assert p.id_from_url("https://anilist.co/manga/10776") is None


# ---------------------------------------------------------------- matching against the test library


def hana(client):
    items = client.get("/api/series?q=hana").json()["items"]
    return next(s for s in items if "Hana" in s["title"] or "Flower" in s["title"])["id"]


def run_auto_match(sid):
    from app.db import SessionLocal
    from app.metadata import service
    from app.models import Series

    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        s.match_status = "unmatched"
        ok = service.auto_match(db, s)
        db.commit()
        return ok


def test_auto_match_anilist(client):
    sid = hana(client)
    client.post(f"/api/series/{sid}/unmatch")
    assert run_auto_match(sid) is True
    s = client.get(f"/api/series/{sid}").json()
    assert s["title"] == "The Flower and the Demon"  # English title preferred
    assert s["titles"]["native"] == "花と悪魔"
    assert s["description"] == "Vivi, a demon...\n\n(Source)"  # html cleaned
    assert s["match_status"] == "auto" and s["match_confidence"] == 100
    sites = {link["site"] for link in s["links"]}
    assert {"AniList", "MyAnimeList", "MangaUpdates", "Official Site"} <= sites
    assert {"romance", "shoujo"} <= {t["name"] for t in s["tags"]}
    assert next(t for t in s["tags"] if t["name"] == "twist ending")["spoiler"] is True
    assert client.get(s["poster"]).headers["content-type"] == "image/webp"
    assert client.get(s["poster_large"]).headers["content-type"] == "image/jpeg"


def test_downloads_happen_before_database_writes(client):
    """The cover and the MangaUpdates lookup must not run while this match holds SQLite's single
    write lock: everything else (a manual match, saving progress) would wait for the network."""
    import sqlite3
    from app import config

    free = []

    def check(request):
        if request.url.host in ("img.test", "api.mangaupdates.com"):
            other = sqlite3.connect(config.DB_PATH, timeout=0)
            try:
                other.execute("BEGIN IMMEDIATE")  # fails at once if someone else is writing
                other.rollback()
                free.append(True)
            except sqlite3.OperationalError:
                free.append(False)
            finally:
                other.close()
        return handler(request)

    http.transport = httpx.MockTransport(check)
    sid = hana(client)
    client.post(f"/api/series/{sid}/unmatch")
    assert run_auto_match(sid) is True
    match = {"provider": "anilist", "provider_id": "30002"}
    assert client.post(f"/api/series/{sid}/match", json=match).status_code == 200
    assert client.post(f"/api/series/{sid}/refresh").status_code == 200
    assert free and all(free)
    assert "MangaUpdates" in {link["site"] for link in client.get(f"/api/series/{sid}").json()["links"]}


def test_owner_requests_go_before_the_background_worker(monkeypatch):
    host = "graphql.anilist.co"  # 2 s apart on average: 30 a minute, the worker may use 21
    monkeypatch.setattr(http, "_sent", {host: __import__("collections").deque()})
    monkeypatch.setattr(http, "_waiting", {})
    t = 1000.0
    http._sent[host].extend([t - 50 + i * 2.5 for i in range(20)])  # the worker's last minute
    now = t - 50 + 19 * 2.5 + 0.1  # just after its last request
    assert http._delay(host, False, now) == pytest.approx(0.4)  # owner: only a short gap
    assert http._delay(host, True, now) == pytest.approx(2.857 - 0.1, abs=0.01)
    http._waiting[host] = 1
    assert http._delay(host, True, now + 5) is None  # worker waits for the owner
    http._waiting[host] = 0
    http._sent[host].extend([now + i for i in range(10)])  # 30 in the last minute: full
    wait = http._delay(host, False, now + 10)
    assert wait is not None and wait > 0


def test_title_language_setting(client):
    sid = hana(client)
    client.post(f"/api/series/{sid}/match", json={"provider": "anilist", "provider_id": "30002"})
    client.put("/api/settings", json={"title_language": "native"})
    assert client.get(f"/api/series/{sid}").json()["title"] == "花と悪魔"
    client.put("/api/settings", json={"title_language": "english"})


def test_fallback_to_mangaupdates_when_anilist_down_then_upgrade(client):
    from app.db import SessionLocal
    from app.metadata import service
    from app.models import Series

    sid = hana(client)
    client.post(f"/api/series/{sid}/unmatch")
    state["anilist_up"] = False
    assert run_auto_match(sid) is True
    s = client.get(f"/api/series/{sid}").json()
    assert s["metadata_source"]["provider"] == "mangaupdates" and s["metadata_source"]["retry_primary"]
    assert s["publication_status"] == "FINISHED" and s["titles"]["native"] == "花と悪魔"
    assert s["average_score"] == 86

    state["anilist_up"] = True
    service._down_until.clear()
    with SessionLocal() as db:
        assert service.upgrade_to_primary(db, db.get_one(Series, sid)) is True
        db.commit()
    s = client.get(f"/api/series/{sid}").json()
    assert s["metadata_source"] == {"provider": "anilist", "id": "30002"}
    assert "MangaUpdates" in {link["site"] for link in s["links"]}


def test_fallback_to_mangabaka_when_anilist_and_mangaupdates_down(client):
    sid = hana(client)
    client.post(f"/api/series/{sid}/unmatch")
    state.update(anilist_up=False, mu_up=False, mb_up=True)
    assert run_auto_match(sid) is True
    s = client.get(f"/api/series/{sid}").json()
    assert s["metadata_source"]["provider"] == "mangabaka" and s["metadata_source"]["retry_primary"]
    assert s["titles"]["native"] == "花と悪魔" and s["publication_status"] == "FINISHED"
    assert {"MangaBaka", "AniList", "MangaUpdates"} <= {link["site"] for link in s["links"]}
    search = state["mb_requests"][0].url.params
    assert search["q"] == "Hana to Akuma" and search["not_content_rating"] == "pornographic"
    assert "x-api-key" not in state["mb_requests"][0].headers


def test_mangabaka_link_match_follows_merges_and_sends_the_key(client):
    sid = hana(client)
    state["mb_up"] = True
    try:
        assert client.put("/api/plugins/mangabaka/settings", json={"api_key": "mb-test"}).status_code == 200
        assert "mb-test" not in client.get("/api/plugins").text  # a secret: never sent back
        r = client.post(f"/api/series/{sid}/match", json={"url": "https://mangabaka.org/manga/5/Old-Entry"})
        assert r.status_code == 200 and r.json()["match_status"] == "manual"
        s = client.get(f"/api/series/{sid}").json()
        assert s["metadata_source"] == {"provider": "mangabaka", "id": "5"}
        assert s["titles"]["native"] == "花と悪魔"  # from 10776, the entry 5 was merged into
        assert [r.url.path for r in state["mb_requests"]] == ["/v1/series/5", "/v1/series/10776"]
        # its own id is kept too (the entry it is now), next to the other sites' (#332)
        assert s["ids"] == {"mangabaka": "10776", "anilist": "30002", "mal": "2002", "mangaupdates": "39643425366"}
        # what only MangaBaka has (#332 step 2): kept, and shown with its label and the value's
        assert s["meta"] == {"mangabaka": {"content_rating": "safe"}}
        assert s["extra"] == [
            {"source": "mangabaka", "key": "content_rating", "label": "Content rating", "value": "safe", "text": "Safe"}
        ]
        assert all(r.headers["x-api-key"] == "mb-test" for r in state["mb_requests"])
        for _ in range(2):  # a refresh keeps one MangaUpdates link, not one more each time
            assert client.post(f"/api/series/{sid}/refresh").status_code == 200
        sites = [link["site"] for link in client.get(f"/api/series/{sid}").json()["links"]]
        assert sites.count("MangaUpdates") == 1
    finally:
        client.put("/api/plugins/mangabaka/settings", json={"api_key": ""})
        client.post(f"/api/series/{sid}/match", json={"url": "https://anilist.co/manga/30002"})


def test_external_ids_any_site(client):
    """#332: a provider's ids are kept for any site, not only the four that were columns; the old key names
    still work, the old attributes still read them (also in SQL), and unmatching forgets them."""
    from app.db import SessionLocal
    from app.metadata import service
    from app.models import Series, SeriesExternalId

    with SessionLocal() as db:
        s = db.query(Series).filter_by(folder_name="Series B").one()
        sid = s.id
        data = {"title_english": "B", "ids": {"kitsu": 42, "anilist_id": 30013, "mal": None, "mangadex": " "}}
        service.apply(db, s, data, "example", "e1")
        db.commit()
        assert s.ids == {"example": "e1", "kitsu": "42", "anilist": "30013"}
        assert (s.anilist_id, s.mal_id, s.external_id("kitsu")) == (30013, None, "42")  # as before API 42
        assert db.query(Series.id).filter(Series.anilist_id == 30013).all() == [(sid,)]
        assert db.query(Series.id).filter(Series.has_external_id("kitsu", [42, 7])).all() == [(sid,)]
        # matched again by hand (cleared, then written in one go): the same sites, no clash
        service.clear_metadata(db, s)
        service.apply(db, s, {"ids": {"kitsu": "43"}}, "example", "e1")
        db.commit()
        assert s.ids == {"example": "e1", "kitsu": "43"}
        # a provider's own id gets the same key as its ids; an AniList id that isn't a number is left out
        service.clear_metadata(db, s)
        service.apply(db, s, {"ids": {"kitsu": "43", "anilist_id": "abc", "MAL": 12}}, "Kitsu", "43")
        db.commit()
        assert s.ids == {"kitsu": "43", "mal": "12"} and s.anilist_id is None and s.mal_id == 12
        with pytest.raises(NotImplementedError, match="set_external_id"):
            db.query(Series).filter(Series.id == sid).update({"mal_id": None})
        db.rollback()
    assert client.post(f"/api/series/{sid}/unmatch").status_code == 200
    with SessionLocal() as db:
        assert db.query(SeriesExternalId).filter_by(series_id=sid).count() == 0
    s = client.get(f"/api/series/{sid}").json()
    assert s["ids"] == {} and s["match_status"] == "unmatched"


def test_series_meta_belongs_to_its_source(client):
    """#332 step 2: a provider's "extra" is kept per source; a refresh replaces that source's, the owner's
    locked ones stay, and unmatching empties them."""
    from app.db import SessionLocal
    from app.metadata import service
    from app.models import Series, SeriesMeta

    with SessionLocal() as db:
        s = db.query(Series).filter_by(folder_name="Series B").one()
        sid = s.id
        # left out, not failing the match: None, an empty key, a key with spaces around it, a value JSON
        # can't hold
        import datetime

        service.apply(
            db,
            s,
            {
                "extra": {
                    "rating": "safe",
                    "serialization": ["Ribon"],
                    "gone": None,
                    "": 1,
                    " rating": "erotica",
                    "date": datetime.date(2020, 1, 1),
                }
            },
            "example",
            "e1",
        )
        service.set_meta(s, "other", {"rating": "x"})  # another source's: a refresh of "example" leaves it
        db.commit()
        assert s.meta == {"example": {"rating": "safe", "serialization": ["Ribon"]}, "other": {"rating": "x"}}
        assert (s.meta_value("serialization"), s.meta_value("rating", "other")) == (["Ribon"], "x")
        assert s.meta_value("rating") == "safe"  # the metadata source's ("example") before "other"
    # the owner locks one key through the API
    r = client.put(f"/api/series/{sid}/metadata", json={"lock": ["extra:rating"]})
    assert r.status_code == 200 and r.json()["locked_fields"] == ["extra:rating"]
    assert client.put(f"/api/series/{sid}/metadata", json={"lock": ["title_english"]}).status_code == 422
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        service.apply(db, s, {"extra": {"rating": "erotica", "new": 2}}, "example", "e1")
        db.commit()
        assert s.meta == {"example": {"rating": "safe", "new": 2}, "other": {"rating": "x"}}
        service.clear_metadata(db, s)  # the locked key stays, whichever source gave it
        db.commit()
        assert s.meta == {"example": {"rating": "safe"}, "other": {"rating": "x"}}
        s.locked_fields = []
        db.commit()
    assert client.post(f"/api/series/{sid}/unmatch").status_code == 200
    with SessionLocal() as db:
        assert db.query(SeriesMeta).filter_by(series_id=sid).count() == 0
    s = client.get(f"/api/series/{sid}").json()
    assert (s["meta"], s["extra"], s["match_status"]) == ({}, [], "unmatched")


def test_old_id_columns_move_to_their_table(tmp_path):
    """Migration 21: the four id columns become series_external_id rows and go; a source's own id is kept."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import Session

    from app import db as database
    from app.models import Library, Series

    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    database.migrate(eng)
    with Session(eng) as db:
        db.add(Library(id=1, name="m", root_path="/m"))
        for sid, src in (
            (1, {"provider": "anilist", "id": "30002"}),
            (2, {"provider": "mangabaka", "id": "10776"}),
            (3, None),
        ):
            db.add(
                Series(
                    id=sid, library_id=1, folder_path=f"/m/{sid}", folder_name="a", sort_title="a", metadata_source=src
                )
            )
        db.commit()
    with eng.begin() as c:  # as before: the ids in columns of their own
        for col in ("anilist_id INTEGER", "mal_id INTEGER", "mangaupdates_id VARCHAR", "mangadex_id VARCHAR"):
            c.execute(text(f"ALTER TABLE series ADD COLUMN {col}"))
        c.execute(
            text("UPDATE series SET anilist_id = 30002, mal_id = 2002, mangaupdates_id = '39643425366' WHERE id = 1")
        )
        c.execute(text("UPDATE series SET mangaupdates_id = '' WHERE id = 2"))
        c.execute(text("UPDATE schema_version SET version = 20"))
    database.migrate(eng)
    with eng.connect() as c:
        rows = c.execute(text("SELECT series_id, site, value FROM series_external_id ORDER BY 1, 2")).all()
        assert rows == [
            (1, "anilist", "30002"),
            (1, "mal", "2002"),
            (1, "mangaupdates", "39643425366"),
            (2, "mangabaka", "10776"),
        ]
        cols = {r[1] for r in c.execute(text("PRAGMA table_info(series)"))}
        assert not cols & {"anilist_id", "mal_id", "mangaupdates_id", "mangadex_id"}
    eng.dispose()


def test_mangabaka_merge_loop_is_an_error_not_empty_metadata():
    from app.db import SessionLocal
    from app.plugins import Context
    from app.plugins.builtin import mangabaka

    loop = {"5": {"id": 5, "state": "merged", "merged_with": 6}, "6": {"id": 6, "state": "merged", "merged_with": 5}}
    p = mangabaka.MangaBaka()
    p._get = lambda ctx, path, **kw: loop[path.rsplit("/", 1)[-1]]
    with SessionLocal() as db, pytest.raises(http.ProviderError):
        p.fetch(Context(p, db), "5")


def test_all_providers_down_keeps_unmatched(client):
    from app.metadata.service import AllProvidersDown

    sid = hana(client)
    client.post(f"/api/series/{sid}/unmatch")
    state.update(anilist_up=False, mu_up=False)
    with pytest.raises(AllProvidersDown):
        run_auto_match(sid)
    assert client.get(f"/api/series/{sid}").json()["match_status"] == "unmatched"


def test_ambiguous_goes_to_needs_attention_then_fix(client):
    from app.db import SessionLocal
    from app.models import Book, Series
    from app.scanner.archives import TEXT_BOOK

    sid = hana(client)
    client.post(f"/api/series/{sid}/unmatch")
    state["al_results"] = [OTHER_AL]  # only a poor match on AniList
    state["mu_up"] = False
    assert run_auto_match(sid) is False
    att = client.get("/api/attention").json()
    item = next(m for m in att["matches"] if m["series_id"] == sid)
    assert item["candidates"][0]["title"] == "Hanako-kun"
    assert [p["name"] for p in item["candidates"][0]["creators"]] == ["Hisamu Oto"]
    assert (item["candidates"][0]["volumes"], item["candidates"][0]["chapters"]) == (
        HANA_AL["volumes"],
        HANA_AL["chapters"],
    )
    assert item["cover"].startswith(f"/api/series/{sid}/poster?size=sm&v=")  # your copy, to compare with
    assert client.get(item["cover"]).status_code == 200
    with SessionLocal() as db:
        shown = (
            Book.series_id == sid,
            Book.missing_since.is_(None),
            Book.hidden.is_(False),
        )  # not the older of two versions
        books = db.query(Book).filter(*shown).order_by(Book.id).all()
        assert item["books"] == len(books) and item["pages"] == sum(b.page_count for b in books) > 0
        # what Fix match shows of your copy is the same
        copy = client.get(f"/api/series/{sid}").json()
        length = copy["length"]
        assert length == {k: item[k] for k in length} and length["chapters"] > 1 and length["volumes"] is None
        loose = [b for b in books if b.eff_extra or (b.eff_volume is None and b.eff_chapter is None)]  # the omake
        assert length["unnumbered"] == len(loose)
        # matched to a much shorter entry, which may be the wrong one: still all that is here
        s = db.get_one(Series, sid)
        was_total, s.chapters_total = s.chapters_total, 1
        db.commit()
        try:
            short = client.get(f"/api/series/{sid}").json()
        finally:
            s.chapters_total = was_total
            db.commit()
        assert short["collection"]["owned"] == 1 and short["length"] == length
        # a text book counts as a book, but its page_count is sections, not pages
        first, was = books[0], books[0].format
        first.format = TEXT_BOOK
        db.commit()
        try:
            text = next(m for m in client.get("/api/attention").json()["matches"] if m["series_id"] == sid)
        finally:
            first.format = was
            db.commit()
        assert text["books"] == item["books"] and text["pages"] == item["pages"] - first.page_count

    r = client.post(f"/api/series/{sid}/match", json={"url": "https://anilist.co/manga/30002/Hana-to-Akuma"})
    assert r.status_code == 200 and r.json()["match_status"] == "manual"
    assert sid not in [m["series_id"] for m in client.get("/api/attention").json()["matches"]]


def test_a_results_pages(client, monkeypatch):
    """A source of single works says how many pages a result has (Plugin API 122)."""
    from app.metadata import service
    from app.plugins import Candidate

    p = service.provider("anilist")
    assert p is not None
    monkeypatch.setattr(p, "search", lambda ctx, query, year=None: [Candidate("1", "Hana to Akuma", pages=24)])
    [c] = client.post(f"/api/series/{hana(client)}/match/search", json={"query": "hana to akuma"}).json()
    assert c["creators"] is None  # the search didn't say
    assert (c["pages"], c["volumes"], c["chapters"]) == (24, None, None)


def test_search_unmatch_ignore(client):
    sid = hana(client)
    res = client.post(f"/api/series/{sid}/match/search", json={"query": "hana to akuma"}).json()
    assert res[0]["provider_id"] == "30002" and res[0]["score"] == 100
    mu = client.post(
        f"/api/series/{sid}/match/search", json={"query": "hana to akuma", "provider": "mangaupdates"}
    ).json()
    assert mu[0]["provider_id"] == "39643425366"
    assert res[0]["pages"] is None and mu[0]["pages"] is None  # they don't say
    assert res[0]["creators"] == [{"name": "Hisamu Oto", "roles": ["Story & Art"]}]
    assert mu[0]["creators"] is None  # MangaUpdates only says so of one entry
    entry = {"provider": "mangaupdates", "provider_id": mu[0]["provider_id"]}
    assert client.get("/api/metadata/creators", params=entry).json() == [
        {"name": "OTO Hisamu", "roles": ["Author", "Artist"]}
    ]
    assert client.get("/api/metadata/creators", params={**entry, "provider": "gone"}).status_code == 400
    state["mu_up"] = False
    assert client.get("/api/metadata/creators", params=entry).status_code == 503
    state["anilist_up"] = False
    assert client.post(f"/api/series/{sid}/match/search", json={"query": "x"}).status_code == 503
    client.post(f"/api/series/{sid}/ignore-match")
    s = client.get(f"/api/series/{sid}").json()
    assert s["match_status"] == "ignored" and s["title"] == "Hana to Akuma" and s["links"] == []
    assert s["tags"] == []


def test_a_plugin_matches_like_fix_match(client):
    """ctx.search_metadata / match / auto_match / unmatch / refresh_metadata (Plugin API 77, #484)."""
    from app import activity
    from app.db import SessionLocal
    from app.models import Series
    from app.plugins import Context, Plugin
    from app.plugins.sdk import AllProvidersDown

    class Matcher(Plugin):
        id = "matcher-test"

    logged = []
    real = activity.log
    activity.log = lambda kind, summary="", target=None, details=None: logged.append((kind, details))
    sid = hana(client)
    try:
        with SessionLocal() as db:
            s = db.get_one(Series, sid)
            ctx = Context(Matcher(), db)
            found = ctx.search_metadata(s, "anilist")  # the folder name's search
            assert found[0]["provider_id"] == "30002" and found[0]["score"] == 100
            ctx.unmatch(s, ignore=True)
            assert s.match_status == "ignored" and logged == []  # logged with the commit
            db.commit()
            assert logged[-1] == ("metadata.unmatched", {"ignore": True, "plugin": "matcher-test"})
            with pytest.raises(ValueError):
                ctx.auto_match(s)  # the owner's Ignore stays

            ctx.match(s, url="https://anilist.co/manga/30002/Hana-to-Akuma")
            db.commit()
            assert s.match_status == "manual" and s.title_english == "The Flower and the Demon"
            assert logged[-1][0] == "metadata.matched" and logged[-1][1]["provider"] == "anilist"

            ctx.refresh_metadata(s)
            db.commit()
            assert logged[-1] == ("metadata.refetched", {"provider": "anilist", "plugin": "matcher-test"})
            with pytest.raises(ValueError):
                ctx.auto_match(s)  # matched: unmatch it first

            # a rolled-back unmatch puts the provider's poster files back
            from app.posters import poster_files

            assert s.poster_source == "provider"
            cover = poster_files(sid)[0].read_bytes()
            ctx.unmatch(s)
            assert not poster_files(sid)[0].exists()
            db.rollback()
            assert poster_files(sid)[0].read_bytes() == cover
            s = db.get_one(Series, sid)

            ctx.unmatch(s)
            assert ctx.auto_match(s) is True and s.match_status == "auto"
            db.commit()
            assert logged[-1][1]["auto"] is True

            with pytest.raises(ValueError):
                ctx.match(s, "no-such-provider", "1")
            state.update(anilist_up=False, mu_up=False)
            with pytest.raises(http.ProviderError):
                ctx.search_metadata(s, "anilist", "hana")
            ctx.unmatch(s)
            with pytest.raises(AllProvidersDown):
                ctx.auto_match(s)
            n = len(logged)
            db.rollback()  # a rolled-back unmatch is never logged
            db.commit()
            assert len(logged) == n
    finally:
        activity.log = real


# ---------------------------------------------------------------- filters


def test_collection_marked_complete(client):
    """Omnibus editions: the owner marks the collection complete; it stays through a refresh."""
    sid = hana(client)
    client.post(f"/api/series/{sid}/match", json={"provider": "anilist", "provider_id": "30002"})
    ids = lambda q: [s["id"] for s in client.get(f"/api/series?{q}").json()["items"]]
    assert sid in ids("have=incomplete")
    r = client.put(f"/api/series/{sid}/metadata", json={"collection_complete": True})
    assert r.status_code == 200 and "collection_complete" not in r.json()["locked_fields"]
    assert sid in ids("have=complete") and sid not in ids("have=incomplete") + ids("have=unknown")
    card = next(s for s in client.get("/api/series").json()["items"] if s["id"] == sid)
    assert card["incomplete"] is False
    assert client.post(f"/api/series/{sid}/refresh").status_code == 200
    s = client.get(f"/api/series/{sid}").json()
    assert s["chapters_total"] == 54  # the series' own length is untouched
    assert (s["collection"]["state"], s["collection"]["manual"]) == ("complete", True)
    client.put(f"/api/series/{sid}/metadata", json={"collection_complete": False})
    assert sid in ids("have=incomplete")
    assert client.get(f"/api/series/{sid}").json()["collection"]["manual"] is False


def test_editions_stored_and_picked_by_hand(client):
    """A match stores the editions MangaUpdates lists; the owner can pick one in Edit, and both
    survive a refresh."""
    sid = hana(client)
    client.post(f"/api/series/{sid}/match", json={"provider": "anilist", "provider_id": "30002"})
    s = client.get(f"/api/series/{sid}").json()
    assert s["editions"] == [{"volumes": 10, "names": []}, {"volumes": 5, "names": ["Kanzenban"]}]
    assert s["edition_volumes"] is None
    r = client.put(f"/api/series/{sid}/metadata", json={"edition_volumes": 5})
    assert r.status_code == 200 and "edition_volumes" not in r.json()["locked_fields"]
    assert client.post(f"/api/series/{sid}/refresh").status_code == 200
    s = client.get(f"/api/series/{sid}").json()
    assert (s["edition_volumes"], s["volumes_total"], len(s["editions"])) == (5, 10, 2)
    client.put(f"/api/series/{sid}/metadata", json={"edition_volumes": 0})  # back to automatic
    assert client.get(f"/api/series/{sid}").json()["edition_volumes"] is None


def test_editions_filled_in_for_older_matches(client):
    from app.db import SessionLocal
    from app.metadata import service
    from app.models import Series

    sid = hana(client)
    client.post(f"/api/series/{sid}/match", json={"provider": "anilist", "provider_id": "30002"})
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        s.editions = None
        state["mu_up"] = False
        with pytest.raises(http.ProviderError):
            service.fill_editions(db, s)
        assert s.editions is None  # tried again at the next start
        state["mu_up"] = True
        service.fill_editions(db, s)
        assert [e["volumes"] for e in s.editions or []] == [10, 5]


def test_filters(client):
    sid = hana(client)
    client.post(f"/api/series/{sid}/match", json={"provider": "anilist", "provider_id": "30002"})
    ids = lambda q: [s["id"] for s in client.get(f"/api/series?{q}").json()["items"]]
    assert ids("genre=Romance") == [sid]
    total = client.get("/api/series").json()["total"]
    assert sid not in ids("exclude=Romance") and len(ids("exclude=Romance")) == total - 1
    assert ids("pub=FINISHED") == [sid]
    # finished, 54 chapters on AniList, only a few here
    assert ids("have=incomplete") == [sid] and ids("have=complete") == []
    assert sid not in ids("have=unknown") and len(ids("have=unknown")) == total - 1
    assert sorted(ids("have=incomplete,unknown")) == sorted(ids(""))
    card = next(s for s in client.get("/api/series").json()["items"] if s["id"] == sid)
    assert card["incomplete"] is True
    have = client.get(f"/api/series/{sid}").json()["collection"]  # other tests edit these books
    assert (have["unit"], have["total"], have["state"]) == ("chapter", 54, "incomplete") and have["owned"] < 54
    assert ids("match=matched") == [sid]
    # length: the published total (54 chapters); the rest have no total, so only match with length_unknown
    assert ids("chapters_min=54") == [sid] and ids("chapters_min=10&chapters_max=60") == [sid]
    assert ids("chapters_min=55") == [] and ids("chapters_max=53") == []
    assert sid not in ids("chapters_max=53&length_unknown=true")
    assert len(ids("chapters_max=53&length_unknown=true")) == total - 1
    assert sorted(ids("chapters_min=54&length_unknown=true")) == sorted(ids(""))
    assert ids("format=manhwa") == []
    assert ids("q=Devil") == [sid]  # synonym search
    assert ids("q=Oto") == [sid]  # author search
    assert sid in ids("read=unread")
    book = client.get(f"/api/series/{sid}/books").json()[0]
    client.put(f"/api/books/{book['id']}/progress", json={"page": 2})
    assert sid in ids("read=reading") and sid not in ids("read=unread")
    assert ids("sort=score")[0] == sid
    # first letter of the displayed title ("The Flower and the Demon" in English, "Hana to Akuma" in Romaji)
    assert sid in ids("letter=T") and sid not in ids("letter=H") and sid not in ids("letter=%23")
    client.put("/api/settings", json={"title_language": "romaji"})
    assert sid in ids("letter=h") and sid not in ids("letter=T")
    client.put("/api/settings", json={"title_language": "native"})
    assert sid in ids("letter=%23")  # 花と悪魔: not A-Z
    client.put("/api/settings", json={"title_language": "english"})
    assert "Series B" in [s["title"] for s in client.get("/api/series?letter=s").json()["items"]]  # folder name
    assert ids("letter=T&genre=Romance&read=reading") == [sid]
    tags = {t["name"]: t["count"] for t in client.get("/api/tags").json()}
    assert tags["romance"] == 1


def test_metadata_providers_order_and_toggle(client):
    ps = client.get("/api/metadata/providers").json()
    assert [(p["id"], p["role"]) for p in ps] == [
        ("anilist", "main"),
        ("mangaupdates", "fallback"),
        ("mangabaka", "fallback"),
    ]
    assert ps[0]["url"] == "https://anilist.co" and ps[0]["description"]
    try:
        client.put("/api/plugins/anilist", json={"enabled": False})
        ps = client.get("/api/metadata/providers").json()
        assert [(p["id"], p["role"], p["enabled"]) for p in ps] == [
            ("mangaupdates", "main", True),
            ("mangabaka", "fallback", True),
            ("anilist", None, False),
        ]
        client.put("/api/plugins/mangaupdates", json={"enabled": False})
        client.put("/api/plugins/mangabaka", json={"enabled": False})
        assert not any(p["enabled"] for p in client.get("/api/metadata/providers").json())
    finally:
        client.put("/api/plugins/anilist", json={"enabled": True})
        client.put("/api/plugins/mangaupdates", json={"enabled": True})
        client.put("/api/plugins/mangabaka", json={"enabled": True})


def test_metadata_sources_can_be_reordered(client):
    """#502: the owner's order (metadata_order) decides the main source; one not in it goes last."""
    try:
        r = client.put("/api/settings", json={"metadata_order": ["mangabaka", "anilist", "mangabaka", "gone"]})
        assert r.status_code == 200 and r.json()["metadata_order"] == ["mangabaka", "anilist", "gone"]
        ps = client.get("/api/metadata/providers").json()
        assert [(p["id"], p["role"]) for p in ps] == [
            ("mangabaka", "main"),
            ("anilist", "fallback"),
            ("mangaupdates", "fallback"),
        ]
        assert [p["id"] for p in client.get("/api/providers").json()] == ["mangabaka", "anilist", "mangaupdates"]
        for bad in ("anilist", [1], [""], ["x" * 65]):
            assert client.put("/api/settings", json={"metadata_order": bad}).status_code == 400

        # a disabled source is listed last, but "order" gives its place among them all, so the page can
        # keep it there when the others are moved
        client.put("/api/plugins/mangabaka", json={"enabled": False})
        ps = client.get("/api/metadata/providers").json()
        assert [(p["id"], p["role"], p["order"]) for p in ps] == [
            ("anilist", "main", 1),
            ("mangaupdates", "fallback", 2),
            ("mangabaka", None, 0),
        ]
    finally:
        client.put("/api/plugins/mangabaka", json={"enabled": True})
        client.put("/api/settings", json={"metadata_order": []})
    assert client.get("/api/metadata/providers").json()[0]["id"] == "anilist"


def test_auto_match_uses_the_owners_main_source(client):
    from app.db import SessionLocal
    from app.metadata import service
    from app.models import Series

    sid = hana(client)
    try:
        client.put("/api/settings", json={"metadata_order": ["mangaupdates", "anilist", "mangabaka"]})
        client.post(f"/api/series/{sid}/unmatch")
        assert run_auto_match(sid) is True
        src = client.get(f"/api/series/{sid}").json()["metadata_source"]
        assert src["provider"] == "mangaupdates" and not src.get("retry_primary")

        # the main source (MangaUpdates now) down: AniList stands in and MangaUpdates is tried again later
        client.post(f"/api/series/{sid}/unmatch")
        state["mu_up"] = False
        assert run_auto_match(sid) is True
        src = client.get(f"/api/series/{sid}").json()["metadata_source"]
        assert src["provider"] == "anilist" and src["retry_primary"]

        # the owner makes AniList the main source meanwhile: nothing to upgrade, the flag goes
        client.put("/api/settings", json={"metadata_order": ["anilist", "mangaupdates", "mangabaka"]})
        state["mu_up"] = True
        service._down_until.clear()
        with SessionLocal() as db:
            assert service.upgrade_to_primary(db, db.get_one(Series, sid)) is False
            db.commit()
        assert client.get(f"/api/series/{sid}").json()["metadata_source"] == {"provider": "anilist", "id": "30002"}
    finally:
        state["mu_up"] = True
        service._down_until.clear()
        client.put("/api/settings", json={"metadata_order": []})


def test_status_counts_the_current_run(monkeypatch):
    """The progress bar's numbers: a new run starts counting when the queue was idle."""
    import queue
    from app.metadata import worker

    monkeypatch.setattr(worker, "_q", queue.Queue())
    monkeypatch.setattr(worker, "_pending", set())
    monkeypatch.setitem(worker.status, "current", None)
    monkeypatch.setitem(worker.status, "batch_done", 7)
    monkeypatch.setitem(worker.status, "batch_started", None)
    worker.enqueue("match", 1)
    worker.enqueue("match", 2)
    assert worker.status["batch_done"] == 0 and worker.status["batch_started"]
    assert worker.status["queued"] == 2


def test_one_pause_while_providers_are_down(monkeypatch):
    """No provider answers: the worker puts the series back and waits. Series queued during the wait
    stay in the queue, once each; they used to fail at once and start pauses (and retries) of their own."""
    import queue
    import threading
    import time
    from app.metadata import worker

    monkeypatch.setattr(worker, "_q", queue.Queue())
    monkeypatch.setattr(worker, "_pending", set())
    monkeypatch.setitem(worker.status, "providers_down_until", None)
    t = threading.Thread(target=worker._pause, args=("match", 1))
    t.start()
    deadline = time.monotonic() + 5
    while not worker.status["providers_down_until"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert worker.status["providers_down_until"]
    for sid in (1, 2, 2):  # e.g. a scan finishing during the pause
        worker.enqueue("match", sid)
    assert list(worker._q.queue) == [("match", 1), ("match", 2)]
    assert t.is_alive()  # still waiting: nothing is tried meanwhile
    worker._resume.set()
    t.join(5)
    assert not t.is_alive() and worker.status["providers_down_until"] is None


@pytest.fixture
def idle_worker(monkeypatch):
    """The worker's queue, empty and with no thread taking from it."""
    import queue
    from app.metadata import worker

    monkeypatch.setattr(worker, "_q", queue.Queue())
    monkeypatch.setattr(worker, "_pending", set())
    monkeypatch.setattr(worker, "_working", None)
    monkeypatch.setattr(worker, "_put_off", set())
    monkeypatch.setattr(worker, "_asked", set())
    monkeypatch.setattr(worker, "_logged", set())
    idle = {"current": None, "queued": 0, "put_off": None, "refused": []}
    monkeypatch.setattr(worker, "status", {**worker.status, **idle})
    return worker


@pytest.fixture
def unmatched_series(client):
    """Series in every state a match can be in: {name: id}. Only these are in play: the others are ignored."""
    from app.db import SessionLocal
    from app.models import Library, Series
    from app.times import now

    states = {"failed": "failed", "new": "unmatched", "auto": "auto", "manual": "manual", "ignored": "ignored"}
    with SessionLocal() as db:
        before = {s.id: s.match_status for s in db.query(Series)}
        db.query(Series).update({"match_status": "ignored"})
        lib = db.query(Library).first()
        assert lib is not None
        made = {
            name: Series(
                library_id=lib.id,
                folder_name=f"Hana {name}",
                folder_path=f"/x/{name}",
                sort_title=name,
                match_status=st,
            )
            for name, st in {**states, "gone": "failed"}.items()
        }
        made["gone"].missing_since = now()
        db.add_all(made.values())
        db.commit()
        ids = {name: s.id for name, s in made.items()}
    yield ids
    with SessionLocal() as db:
        for sid in ids.values():
            db.delete(db.get_one(Series, sid))
        for sid, st in before.items():
            db.get_one(Series, sid).match_status = st
        db.commit()


def test_search_again_queues_the_series_without_a_match(client, idle_worker, unmatched_series, monkeypatch):
    """#626: failed and unmatched ones, once each, also with automatic matching off; one log entry."""
    from app import activity
    from app.db import SessionLocal
    from app.models import Series

    ids, logged = unmatched_series, []
    client.put("/api/settings", json={"auto_match": False})
    monkeypatch.setattr(
        activity, "log", lambda kind, summary="", target=None, details=None: logged.append((kind, details))
    )
    try:
        assert client.post("/api/metadata/search-again").json() == {"queued": 2, "waiting": 0}
        assert list(idle_worker._q.queue) == [("search-again", ids["failed"]), ("search-again", ids["new"])]
        assert client.post("/api/metadata/search-again").json() == {"queued": 0, "waiting": 2}
        assert idle_worker._q.qsize() == 2
        assert logged == [("metadata.searched_again", {"count": 2})]
        with SessionLocal() as db:  # it stays in Needs attention until it's searched
            assert db.get_one(Series, ids["failed"]).match_status == "failed"
    finally:
        client.put("/api/settings", json={"auto_match": True})


def test_search_again_counts_what_the_worker_has_already(client, idle_worker, unmatched_series, monkeypatch):
    ids = unmatched_series
    idle_worker.enqueue("match", ids["new"])  # e.g. after a scan
    monkeypatch.setattr(idle_worker, "_working", ("search-again", ids["failed"]))  # being searched now
    assert client.post("/api/metadata/search-again").json() == {"queued": 0, "waiting": 2}
    # a "match" job skips a failed series, so that one doesn't count
    monkeypatch.setattr(idle_worker, "_working", None)
    idle_worker.enqueue("match", ids["failed"])
    assert client.post("/api/metadata/search-again").json() == {"queued": 1, "waiting": 1}


def test_search_again_job(client, idle_worker, unmatched_series, monkeypatch):
    """It searches failed and unmatched series, and leaves alone what changed while it waited."""
    from app.db import SessionLocal
    from app.metadata import service
    from app.models import Series

    searched = []

    def auto_match(db, s, only=None, refused=None, down=None, search=None):
        searched.append((s.id, only))
        s.match_status = "failed"
        s.match_candidates = [{"title": "New"}]
        return False

    monkeypatch.setattr(service, "auto_match", auto_match)
    for sid in unmatched_series.values():
        idle_worker._handle("search-again", sid)
    assert searched == [(unmatched_series["failed"], None), (unmatched_series["new"], None)]
    searched.clear()
    idle_worker._handle("search-again:mangabaka", unmatched_series["failed"])
    idle_worker._handle("search-again:gone", unmatched_series["failed"])  # switched off meanwhile: no pause
    assert searched == [(unmatched_series["failed"], {"mangabaka"})]
    with SessionLocal() as db:
        s = db.get_one(Series, unmatched_series["failed"])
        assert s.match_status == "failed" and s.match_candidates == [{"title": "New"}]


@pytest.fixture
def saved_queue(client, idle_worker, monkeypatch):
    """What the metadata_queue setting holds, by calling it; and nothing of it is left behind."""
    from app.db import SessionLocal, get_setting, set_setting

    def saved():
        with SessionLocal() as db:
            return get_setting(db, idle_worker.QUEUE_KEY)

    monkeypatch.setattr(idle_worker, "_is_saved", False)
    monkeypatch.setattr(idle_worker, "_dropped", None)
    client.put("/api/settings", json={"auto_match": False})
    yield saved
    client.put("/api/settings", json={"auto_match": True})
    with SessionLocal() as db:
        set_setting(db, idle_worker.QUEUE_KEY, None)
        db.commit()


def restarted(w):
    """The worker's memory as a new process has it."""
    w.clear()
    w._working = None
    w.status.update(batch_done=0, batch_started=None)
    w._is_saved = False


def test_a_search_again_goes_on_after_a_restart(client, idle_worker, unmatched_series, saved_queue):
    import time

    w, (failed, new) = idle_worker, (unmatched_series["failed"], unmatched_series["new"])
    assert client.post("/api/metadata/search-again").json() == {"queued": 2, "waiting": 0}
    assert saved_queue()["jobs"] == [["search-again", [failed, new]]]  # already when it's pressed

    # one is being searched, one waits for a source that's down, and there's work that every start queues by itself
    assert w._q.get() == ("search-again", failed)
    w._pending.discard(("search-again", failed))
    w._working = ("search-again", failed)
    w.enqueue("look-up:mangabaka", 7)
    w.enqueue("editions", 8)
    w._put_off.add(("search-again:anilist/", 9))
    w.status.update(batch_done=40, batch_started=time.time() - 100)
    w.save_queue()
    restarted(w)
    w.restore_queue()
    jobs = [("search-again", failed), ("search-again", new), ("look-up:mangabaka", 7), ("search-again:anilist/", 9)]
    assert list(w._q.queue) == jobs
    assert w.status["batch_done"] == 40 and 95 < time.time() - w.status["batch_started"] < 130  # the bar goes on

    # stopped: not after a restart either, nor the one that was just being searched
    w._working = w._q.get()
    w._pending.discard(w._working)
    assert client.post("/api/metadata/stop").json() == {"stopped": 3}
    assert saved_queue() is None
    # the same series asked for again while it's finished: that's a new one
    w.enqueue("search-again", failed)
    w.save_queue()
    assert saved_queue()["jobs"] == [["search-again", [failed]]]
    w.stop()
    restarted(w)
    w.restore_queue()
    assert w._q.empty() and w.status["batch_done"] == 0


def test_automatic_matching_after_a_restart(client, idle_worker, unmatched_series, saved_queue):
    """It's queued by every start, if it's still on: only its progress is saved. What the owner asked for as well is
    theirs, and isn't there twice."""
    w, new = idle_worker, unmatched_series["new"]
    w.enqueue("match", new)
    w.enqueue("match", 99999)
    w.status.update(batch_done=40)
    w.save_queue()
    assert (saved_queue()["jobs"], saved_queue()["done"]) == ([], 40)
    restarted(w)
    w.restore_queue()  # turned off meanwhile
    assert w._q.empty() and w.status["batch_done"] == 0
    client.put("/api/settings", json={"auto_match": True})
    w.restore_queue()
    assert ("match", new) in w._q.queue and w.status["batch_done"] == 40

    assert client.post("/api/metadata/search-again").json()["waiting"] >= 1  # its "match" job does it
    [[kind, ids]] = saved_queue()["jobs"]
    assert kind == "search-again" and new in ids
    restarted(w)
    w.restore_queue()
    assert ("search-again", new) in w._q.queue and ("match", new) not in w._q.queue


def test_an_import_drops_a_search_again_under_way(client, idle_worker, unmatched_series, saved_queue, monkeypatch):
    """It read its series from the database before the import."""
    w, uses = idle_worker, idle_worker.service.uses

    def imported(*args):
        w.clear()
        return uses(*args)

    monkeypatch.setattr(w.service, "uses", imported)
    w.enqueue_search_again()
    assert w._q.empty() and not saved_queue()


def test_the_queue_is_saved_while_it_works(client, idle_worker, saved_queue, monkeypatch):
    """Now and then, and once it's empty; never when there was nothing to keep."""
    w = idle_worker
    seen = []
    monkeypatch.setattr(w.service.http, "run_in_background", lambda: None)

    def handle(kind, sid, generation=None):
        if sid == 4:
            raise SystemExit  # ends the loop
        seen.append(saved_queue() and [ids for _, ids in saved_queue()["jobs"]])
        if sid == 2:
            monkeypatch.setattr(w, "_saved_at", w._saved_at - w.SAVE_SECONDS)

    monkeypatch.setattr(w, "_handle", handle)
    monkeypatch.setattr(w, "_saved_at", w.time.monotonic())
    for sid in (1, 2, 3, 4):
        w.enqueue("look-up", sid)
    with pytest.raises(SystemExit):
        w._run()
    assert seen == [None, None, [[3, 4]]]
    w.clear()
    w._working = None
    w._save_now_and_then(w._generation - 1)  # an import came in between: not into the other database
    assert saved_queue()
    w._save_now_and_then(w._generation)
    assert saved_queue() is None


def test_a_saved_queue_that_cannot_be_read(client, idle_worker, saved_queue):
    from app.db import SessionLocal, set_setting

    for bad in ({"jobs": 5}, {"jobs": [["look-up", ["x"]]], "done": 1, "seconds": 1}, ["match"]):
        with SessionLocal() as db:
            set_setting(db, idle_worker.QUEUE_KEY, bad)
            db.commit()
        idle_worker.restore_queue()
        assert idle_worker._q.empty()


def test_search_again_in_one_source(client, idle_worker, unmatched_series):
    """The owner picks the source: only that one is searched, and it's a search of its own in the queue."""
    ids = unmatched_series
    idle_worker.enqueue("match", ids["new"])  # searches all of them, so it doesn't stand in for one source
    one = {"provider": "mangaupdates"}
    assert client.post("/api/metadata/search-again", json=one).json() == {"queued": 2, "waiting": 0}
    assert client.post("/api/metadata/search-again", json=one).json() == {"queued": 0, "waiting": 2}
    assert list(idle_worker._q.queue)[1:] == [("search-again:mangaupdates", ids[n]) for n in ("failed", "new")]
    assert client.post("/api/metadata/search-again", json={"provider": "gone"}).status_code == 400


def test_auto_match_with_only_one_source(client, unmatched_series, monkeypatch):
    from app.db import SessionLocal
    from app.metadata import service
    from app.models import Series

    with SessionLocal() as db:
        s = db.get_one(Series, unmatched_series["failed"])
        s.folder_name = "Something Else Entirely"
        old = {"provider": "anilist", "provider_id": "1", "title": "Old", "score": 88}
        s.match_candidates, s.match_confidence = [old], 88
        state["calls"].clear()
        assert service.auto_match(db, s, frozenset({"mangaupdates"})) is False
        assert set(state["calls"]) == {"api.mangaupdates.com"}
        # the better one another source found before stays, first
        assert [c["provider"] for c in s.match_candidates or []] == ["anilist", "mangaupdates"]
        assert s.match_confidence == 88

        s.folder_name = "Hana to Akuma"
        assert service.auto_match(db, s, frozenset({"mangaupdates"})) is True
        assert s.metadata_source is not None and s.metadata_source["provider"] == "mangaupdates"
        db.rollback()


def test_no_confident_match_keeps_the_best_of_every_source(client, unmatched_series, monkeypatch):
    """The candidates of all the sources that answered, best first; one that's down keeps its old ones."""
    from app.db import SessionLocal
    from app.metadata import service
    from app.models import Series

    old = {"provider": "anilist", "provider_id": "1", "title": "Old", "score": 88}
    with SessionLocal() as db:
        s = db.get_one(Series, unmatched_series["failed"])
        s.folder_name = "Something Else Entirely"
        s.match_candidates = [old]
        assert service.auto_match(db, s) is False
        now = s.match_candidates or []
        assert old not in now and {c["provider"] for c in now} == {"anilist", "mangaupdates"}
        assert [c["score"] for c in now] == sorted((c["score"] for c in now), reverse=True)
        assert s.match_confidence == now[0]["score"]

        s.match_candidates = [old]
        monkeypatch.setitem(state, "anilist_up", False)
        assert service.auto_match(db, s) is False
        assert (s.match_candidates or [])[0] == old and s.match_confidence == 88
        db.rollback()


@pytest.mark.parametrize("folder", ["Hana to Akuma", "Something Else Entirely"])
def test_the_owners_choice_during_a_search_stays(client, unmatched_series, monkeypatch, folder):
    """Ignored (or matched) by hand while the worker waits for the sources: nothing is written over it."""
    from app.db import SessionLocal
    from app.metadata import service
    from app.models import Series

    sid = unmatched_series["failed"]
    with SessionLocal() as db:
        db.get_one(Series, sid).folder_name = folder
        db.commit()
    pick = matcher.pick

    def pick_while_the_owner_ignores(*args):
        with SessionLocal() as other:
            other.get_one(Series, sid).match_status = "ignored"
            other.commit()
        return pick(*args)

    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        monkeypatch.setattr(matcher, "pick", pick_while_the_owner_ignores)
        assert service.auto_match(db, s) is None
        db.commit()
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        assert s.match_status == "ignored" and s.metadata_source is None


def test_one_source_down_doesnt_stop_the_others(client, idle_worker, unmatched_series, monkeypatch):
    """A search in a source that's down is put off by itself; the worker goes on with the rest."""
    import threading
    import time

    def wait_for(done):
        deadline = time.monotonic() + 10
        while not done() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert done()

    w, ids = idle_worker, unmatched_series
    monkeypatch.setitem(state, "mu_up", False)
    monkeypatch.setitem(w.status, "done", 0)
    w.enqueue("search-again:mangaupdates", ids["failed"])
    w.enqueue("search-again:anilist", ids["new"])
    threading.Thread(target=w._run, daemon=True).start()
    wait_for(lambda: w.status["done"] == 1)  # AniList's
    assert w.status["put_off"]["sources"] == ["mangaupdates"] and w.status["providers_down_until"] is None
    assert w._put_off == {("search-again:mangaupdates", ids["failed"])}
    # asked for once more: it's waiting already
    r = client.post("/api/metadata/search-again", json={"provider": "mangaupdates"}).json()
    assert r["waiting"] >= 1 and w._put_off == {("search-again:mangaupdates", ids["failed"])}

    from app.metadata import service

    state["mu_up"] = True
    service._down_until.clear()
    done = w.status["done"]
    w._take_up(w._generation)
    wait_for(lambda: w.status["done"] > done and not w._put_off)
    assert w.status["put_off"] is None

    w._put_off_job("search-again:mangaupdates", ids["failed"], w._generation - 1)  # from before an import
    assert not w._put_off


REASON = "Turn it on first"


@pytest.fixture
def refusing(monkeypatch):
    """MangaUpdates doesn't want to search (http.SearchRefused); it's the only source. Gives it."""
    from app.metadata import http, service

    def refuse(*args):
        raise http.SearchRefused(REASON)

    mu = service.provider("mangaupdates")
    assert mu is not None
    monkeypatch.setattr(mu, "search", refuse)
    monkeypatch.setattr(service, "ordered_providers", lambda *a: [mu])
    monkeypatch.setattr(service, "_down_until", {})
    return mu


def test_a_source_that_refuses_isnt_down(client, idle_worker, unmatched_series, refusing):
    """Not tried again later, the series keeps its status, and the page says why."""
    from app.db import SessionLocal
    from app.metadata import service
    from app.models import Series
    from app.plugins import sdk

    w, sid = idle_worker, unmatched_series["new"]
    assert w._handle("search-again:mangaupdates", sid) is None  # not "down"
    assert client.get("/api/metadata/status").json()["refused"] == [REASON]
    r = client.post(f"/api/series/{sid}/match/search", json={"provider": "mangaupdates", "query": "x"})
    assert r.status_code == 409 and r.json()["detail"] == REASON  # without "Provider unavailable"
    assert not service._is_down("mangaupdates")
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        assert s.match_status == "unmatched"
        with pytest.raises(sdk.AllProvidersRefused, match=REASON):
            service.auto_match(db, s)


def test_the_reason_is_told_whatever_the_other_sources_say(
    client, idle_worker, unmatched_series, refusing, monkeypatch
):
    from app.metadata import service

    w, ids = idle_worker, unmatched_series
    anilist = service.provider("anilist")
    assert anilist is not None
    monkeypatch.setattr(service, "ordered_providers", lambda *a: [anilist, refusing])
    monkeypatch.setattr(anilist, "search", lambda *a: [])
    assert w._handle("search-again", ids["failed"]) is None and w.status["refused"] == [REASON]
    w.status["refused"] = []
    service._down_until["anilist"] = float("inf")
    assert w._handle("search-again", ids["new"]) == "down" and w.status["refused"] == [REASON]


def test_the_reason_stays_until_the_next_search_again(client, idle_worker, unmatched_series, refusing):
    """Also when the worker is done with the first series before the last is queued; and a new Search again
    forgets it while other work is still queued."""
    w, ids = idle_worker, unmatched_series
    w._handle("search-again:mangaupdates", ids["new"])
    w.enqueue("search-again:mangaupdates", ids["failed"])  # the worker was idle, the same Search again goes on
    assert w.status["refused"] == [REASON]
    assert client.post("/api/metadata/search-again", json={"provider": "mangaupdates"}).status_code == 200
    assert w.status["refused"] == []


def test_the_reason_for_series_a_scan_queued(client, idle_worker, unmatched_series, refusing, caplog):
    """After a scan it's only logged, once; when the owner then asks for the same series, it's told."""
    w, ids = idle_worker, unmatched_series
    w.enqueue("match", ids["new"])
    w._handle("match", ids["new"])
    w._handle("match", ids["new"])
    assert w.status["refused"] == [] and caplog.text.count(REASON) == 1
    r = client.post("/api/metadata/search-again").json()
    assert r["waiting"] == 1  # the "match" job is still queued
    w._handle("match", ids["new"])
    assert w.status["refused"] == [REASON] and not w._asked


def test_stop(client, idle_worker, unmatched_series, monkeypatch):
    """Nothing that's queued or put off is done any more; the series keep their status and can be queued again."""
    from app import activity
    from app.db import SessionLocal
    from app.models import Series

    w, ids, logged = idle_worker, unmatched_series, []
    monkeypatch.setattr(
        activity, "log", lambda kind, summary="", target=None, details=None: logged.append((kind, details))
    )
    assert client.post("/api/metadata/stop").json() == {"stopped": 0} and logged == []
    w.enqueue("match", ids["new"])
    w.enqueue("refresh", ids["auto"])
    monkeypatch.setattr(w, "_put_off", {("search-again:anilist", ids["failed"])})
    w.status["put_off"] = {"sources": ["anilist"], "until": "later"}
    taken = w._generation  # of a job the worker has taken already
    assert client.post("/api/metadata/stop").json() == {"stopped": 3}
    assert logged == [("metadata.stopped", {"count": 3})]
    now = client.get("/api/metadata/status").json()
    assert now["queued"] == 0 and now["put_off"] is None and w._q.empty()
    # a job under way whose source didn't answer isn't put back, and doesn't start a wait
    w._pause("match", ids["new"], taken)
    w._put_off_job("search-again:anilist", ids["failed"], taken)
    assert w._q.empty() and not w._put_off and not w.status["providers_down_until"]
    with SessionLocal() as db:
        assert [db.get_one(Series, ids[n]).match_status for n in ("new", "failed")] == ["unmatched", "failed"]
    assert client.post("/api/metadata/search-again").json() == {"queued": 2, "waiting": 0}


def test_stop_ends_the_wait_for_the_sources(client, idle_worker, monkeypatch):
    import threading
    import time

    w = idle_worker
    monkeypatch.setitem(w.status, "providers_down_until", None)
    for _ in range(2):  # the second wait isn't cut short by the first stop
        t = threading.Thread(target=w._pause, args=("match", 1, w._generation), daemon=True)
        t.start()
        deadline = time.monotonic() + 5
        while w._q.empty() and time.monotonic() < deadline:
            time.sleep(0.01)
        t.join(0.1)
        assert t.is_alive() and w.status["providers_down_until"]
        assert client.post("/api/metadata/stop").json() == {"stopped": 1}
        t.join(5)
        assert not t.is_alive() and w.status["providers_down_until"] is None and w._q.empty()


def test_search_again_with_nothing_to_do(client, idle_worker, unmatched_series, monkeypatch):
    from app.db import SessionLocal
    from app.metadata import service
    from app.models import Series

    with SessionLocal() as db:
        for name in ("failed", "new"):
            db.get_one(Series, unmatched_series[name]).match_status = "ignored"
        db.commit()
    assert client.post("/api/metadata/search-again").json() == {"queued": 0, "waiting": 0}
    monkeypatch.setattr(service, "main_provider", lambda db: None)
    assert client.post("/api/metadata/search-again").status_code == 400
