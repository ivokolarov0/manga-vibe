"""A series' metadata out of several sources: what's put together (app/metadata/combine.py), where it's looked up,
and adding or taking away a source by hand."""

import queue
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from app.api import home_rows
from app.db import SessionLocal
from app.metadata import combine, service
from app.models import Library, Series, SeriesSource, SeriesTag, Shelf, Tag
from app.plugins import Plugin, manager
from tests.test_metadata import MB_SERIES, hana, idle_worker, mock_http, run_auto_match, state  # noqa: F401 - fixtures

ANILIST = {"provider": "anilist", "provider_id": "30002"}
MU_ID = "39643425366"


def names(s, kind=None):
    return [t["name"] for t in s["tags"] if kind in (None, t["kind"])]


def sites(s):
    return [link["site"] for link in s["links"]]


def others(s):
    return [(o["provider"], o["id"]) for o in s["other_sources"]]


@pytest.fixture
def sid(client):
    """The Hana to Akuma series, unmatched before and after."""
    found = hana(client)
    client.post(f"/api/series/{found}/unmatch")
    yield found
    client.put(f"/api/series/{found}/metadata", json={"unlock": ["tags", "links", "description"]})
    client.post(f"/api/series/{found}/unmatch")


# ---------------------------------------------------------------- putting it together


def test_one_value_is_the_main_sources_and_only_an_empty_one_is_filled():
    main = {
        "description": "Main",
        "title_native": None,
        "publication_status": "UNKNOWN",
        "authors": [],
        "start_year": 0,
    }
    first = {"description": "First", "title_native": "", "publication_status": "FINISHED", "volumes_total": 3}
    second = {"title_native": "花", "authors": [{"name": "A", "role": ""}], "start_year": 2007}
    out = combine.merge(main, [first, second])
    assert (out["description"], out["title_native"], out["publication_status"]) == ("Main", "花", "FINISHED")
    assert (out["authors"], out["start_year"], out["volumes_total"]) == ([{"name": "A", "role": ""}], 0, 3)
    assert main["title_native"] is None  # what it was given stays as it is


def test_totals_are_only_filled_in_for_a_finished_series():
    # "120 chapters" of a running series is how many are out, not how many there will be
    out = combine.merge({"publication_status": "RELEASING", "chapters_total": None}, [{"chapters_total": 120}])
    assert out["chapters_total"] is None


def test_lists_are_put_together_each_entry_once():
    main = {
        "genres": ["Sci-Fi"],
        "tags": [{"name": "Demons", "rank": 80, "spoiler": False}],
        "synonyms": ["Devil with Flower"],
        "links": [{"site": "AniList", "url": "https://anilist.co/manga/1"}, {"site": "Shop", "url": "https://a.jp/x"}],
        "title_romaji": "Hana to Akuma",
    }
    other = {
        "genres": ["sci fi", "Demons", "Romance"],
        "tags": [{"name": "Romance"}, {"name": "demons", "spoiler": True}, {"name": "Time_Skip", "rank": 5}],
        "synonyms": ["Hana to Akuma!", "devil with flower", "花と悪魔"],
        "links": [
            {"site": "AniList", "url": "https://www.anilist.co/manga/1/Hana"},
            {"site": "Shop", "url": "http://www.a.jp/x/"},
            {"site": "Shop", "url": "https://a.jp/y"},
        ],
    }
    out = combine.merge(main, [other, other], {"timeskip": "Time Skip"})
    assert out["genres"] == ["Sci-Fi", "Romance"]
    assert out["tags"] == [
        {"name": "Demons", "rank": 80, "spoiler": True},  # a spoiler when any of them says so
        {"name": "Time Skip", "rank": None, "spoiler": False},  # written as the library's own tag
    ]
    assert out["synonyms"] == ["Devil with Flower", "花と悪魔"]
    assert [x["url"] for x in out["links"]] == ["https://anilist.co/manga/1", "https://a.jp/x", "https://a.jp/y"]


@pytest.mark.parametrize(
    "a, b, same",
    [
        ("Hisamu Oto", "OTO Hisamu", True),
        ("Jee-Hyung Lee", "LEE Jeehyung", True),
        ("Yūki Satō", "SATOU Yuuki", True),
        ("Tsugumi Ohba", "OOBA Tsugumi", True),
        ("Kohei Horikoshi", "HORIKOSHI Kouhei", True),
        ("尾田栄一郎", "尾田 栄一郎", True),
        ("Ohishi Ken", "Ken Ooishi", True),
        ("Ohuchi Ken", "Oouchi Ken", True),
        ("Ohyama Ken", "Ooyama Ken", True),
        ("Ohinata Ken", "Oohinata Ken", True),
        ("Ohara Ken", "Oohara Ken", True),
        ("Mira Ono", "Mari Ono", False),
        ("Hisamu Oto", "Hisamu Ota", False),
        ("Eri", "Rie", False),  # the same letters turned round, but no word moved
        ("Boichi", "Ichibo", False),
        ("☆", "★", False),
    ],
)
def test_one_person_in_two_spellings(a, b, same):
    assert bool(combine.person_keys(a) & combine.person_keys(b)) is same


def test_authors_are_put_together_each_person_once():
    main = {"authors": [{"name": "Hisamu Oto", "role": "Story & Art"}, {"name": "Ann Lee", "role": "Translator"}]}
    first = {"authors": [{"name": "OTO Hisamu", "role": "Author"}, {"name": "Bo", "role": "Lettering"}]}
    second = {"authors": [{"name": "LEE Ann", "role": "Artist"}, {"name": "Cy", "role": None}, {"name": " "}]}
    out = combine.merge(main, [first, second])
    # another site's staff isn't added; someone who's only staff at the main source but an artist elsewhere is
    assert [a["name"] for a in out["authors"]] == ["Hisamu Oto", "Ann Lee", "LEE Ann", "Cy"]
    assert len(main["authors"]) == 2


def test_another_sources_staff_stays_out_of_an_empty_list_too():
    other = {"authors": [{"name": "Tom", "role": "Translator"}, {"name": "Ann", "role": "Story"}]}
    assert combine.merge({"authors": []}, [other])["authors"] == [{"name": "Ann", "role": "Story"}]


@pytest.mark.parametrize(
    "main, other, both",
    [
        ("Author", "Author, Artist", "Author, Artist"),
        ("Art, Lettering", "Story", "Art, Lettering, Story"),
        ("Story & Art", "Author, Artist", "Story & Art"),  # the same in other words
        ("Original Creator", "Author", "Original Creator"),
        ("", "Artist", "Artist"),
        ("Author", None, "Author"),
    ],
)
def test_a_role_only_another_source_has_is_added(main, other, both):
    data = {"authors": [{"name": "Hisamu Oto", "role": main}]}
    out = combine.merge(data, [{"authors": [{"name": "OTO Hisamu", "role": other}]}])
    assert out["authors"] == [{"name": "Hisamu Oto", "role": both}]
    assert data["authors"][0]["role"] == main  # what it was given stays as it is


def test_the_main_sources_odd_authors_stay_as_they_are():
    odd = [{"name": None, "role": "Art"}, "Bob", {"role": "Art"}, {"name": "Cy", "role": ["Art"]}]
    out = combine.merge({"authors": odd}, [{"authors": [{"name": "Ann", "role": "Art"}]}])
    assert out["authors"] == [*odd, {"name": "Ann", "role": "Art"}]


def test_no_authors_anywhere_says_nothing_about_them():
    # apply() leaves a field that isn't there alone: what a plugin or the owner filled in stays
    assert "authors" not in combine.merge({"title_romaji": "Bare"}, [{"links": [], "authors": []}])


@pytest.mark.parametrize(
    "a, b, same",
    [
        ("Sci-Fi", "sci fi", True),
        ("Murder", "Murder/s", True),  # MangaUpdates' way of writing it
        ("Witch", "Witch/es", True),
        ("Mercenary", "Mercenary/ies", True),
        ("Tomboy", "Tomboys", True),
        ("Boys' Love", "Boys Love", True),
        ("Shounen", "Shoujo", False),
        ("Princess", "Prince", False),
        ("異世界", "魔法", False),
        ("♥", "★", False),
    ],
)
def test_one_tag_in_two_spellings(a, b, same):
    assert (combine.tag_key(a) == combine.tag_key(b)) is same


def test_no_more_than_the_edit_dialog_takes():
    many = {
        "tags": [{"name": f"Tag {n}"} for n in range(300)],
        "links": [{"url": f"https://a.jp/{n}"} for n in range(50)],
    }
    out = combine.merge({"tags": [], "links": []}, [many])
    assert (len(out["tags"]), len(out["links"])) == (combine.MAX_TAGS, combine.MAX_LINKS)


# ---------------------------------------------------------------- matching


def test_a_match_gets_the_other_sources_tags_and_links(client, sid):
    state["mb_up"] = True
    assert run_auto_match(sid) is True
    s = client.get(f"/api/series/{sid}").json()
    assert s["metadata_source"] == {"provider": "anilist", "id": "30002"}
    assert others(s) == [("mangaupdates", MU_ID), ("mangabaka", "10776")]
    # AniList's, then MangaUpdates' Fantasy, then MangaBaka's Slice of Life; Romance once
    assert set(names(s, "genre")) == {"romance", "comedy", "fantasy", "slice of life"}
    assert set(names(s, "tag")) == {"shoujo", "demons", "twist ending", "adopted protagonist"}
    assert len(names(s)) == len(set(names(s)))
    assert sites(s) == ["AniList", "MyAnimeList", "Official Site", "MangaUpdates", "MangaBaka"]
    assert s["description"] == "Vivi, a demon...\n\n(Source)" and s["average_score"] == 77  # the main source's
    assert s["ids"] == {"anilist": "30002", "mal": "2002", "mangaupdates": MU_ID, "mangabaka": "10776"}
    assert s["meta"] == {"mangabaka": {"content_rating": "safe"}}
    assert [e["volumes"] for e in s["editions"]] == [10, 5]

    # a refresh with the others down keeps what they gave, and unmatching takes it all away
    state.update(mb_up=False, mu_up=False)
    assert client.post(f"/api/series/{sid}/refresh").status_code == 200
    again = client.get(f"/api/series/{sid}").json()
    assert names(again) == names(s) and sites(again) == sites(s) and others(again) == others(s)
    assert again["editions"] == s["editions"]
    client.post(f"/api/series/{sid}/unmatch")
    s = client.get(f"/api/series/{sid}").json()
    assert (s["tags"], s["links"], s["other_sources"], s["meta"]) == ([], [], [], {})
    with SessionLocal() as db:
        assert db.query(SeriesSource).filter_by(series_id=sid).count() == 0


def test_a_locked_field_stays(client, sid):
    client.put(f"/api/series/{sid}/metadata", json={"tags": ["Mine"], "genres": []})
    assert run_auto_match(sid) is True
    s = client.get(f"/api/series/{sid}").json()
    assert names(s) == ["mine"] and "MangaUpdates" in sites(s)


def test_an_entry_that_names_another_id_is_another_series(client, sid, monkeypatch):
    state["mb_up"] = True
    monkeypatch.setitem(MB_SERIES, "source", {"anilist": {"id": 7}})  # the same title, another AniList entry
    client.post(f"/api/series/{sid}/match", json=ANILIST)
    s = client.get(f"/api/series/{sid}").json()
    assert others(s) == [("mangaupdates", MU_ID)] and "MangaBaka" not in sites(s)


def test_a_source_that_is_down_is_left_alone_for_a_while(client, sid):
    state["mu_up"] = False
    assert client.post(f"/api/series/{sid}/match", json=ANILIST).status_code == 200
    asked = state["calls"].count("api.mangaupdates.com")
    assert asked and client.post(f"/api/series/{sid}/refresh").status_code == 200
    assert state["calls"].count("api.mangaupdates.com") == asked


class Special(Plugin):
    """A source that doesn't say `combines`: only asked where its entry is certain."""

    id = "special"
    name = "Special"
    is_provider = True

    def search(self, ctx, query, year=None, /):
        raise AssertionError("searched by itself")

    def fetch(self, ctx, provider_id, /):
        if provider_id == "bug":
            raise KeyError("a bug")
        return {"description": "Special", "genres": ["Special genre"], "links": [], "ids": {"special": provider_id}}


@pytest.fixture
def special(monkeypatch):
    monkeypatch.setitem(manager.plugins, "special", Special())


def test_a_source_not_for_combining_is_only_added_by_hand(client, sid, special):
    assert client.post(f"/api/series/{sid}/match", json=ANILIST).status_code == 200
    r = client.put(f"/api/series/{sid}/sources/special", json={"provider_id": "5"})
    assert r.status_code == 200
    assert ("special", "5") in others(r.json()) and "special genre" in names(r.json())
    assert r.json()["description"].startswith("Vivi")
    assert ("special", "5") in others(client.post(f"/api/series/{sid}/refresh").json())  # it stays


def test_a_bug_in_another_source_does_not_stop_the_match(client, sid, special):
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        assert service.look_up_others(db, s, {"ids": {"special": "bug"}}, "anilist", "1") == {}


# ---------------------------------------------------------------- searching again for matched series


URL = "/api/metadata/search-again"


@pytest.fixture
def alone(sid):
    """Hana to Akuma is the only series in play; the others are ignored meanwhile."""
    with SessionLocal() as db:
        before = {s.id: s.match_status for s in db.query(Series).filter(Series.id != sid)}
        db.query(Series).filter(Series.id != sid).update({"match_status": "ignored"})
        db.commit()
    yield sid
    with SessionLocal() as db:
        for other, status in before.items():
            db.get_one(Series, other).match_status = status
        db.commit()


def ask(client, series, provider: str | None = "mangabaka"):
    r = client.post(URL, json={"provider": provider, "series": series})
    assert r.status_code == 200, r.text
    return r.json()["queued"]


def test_a_source_is_added_to_the_matched_series_that_miss_it(client, alone, idle_worker):
    client.post(f"/api/series/{alone}/match", json=ANILIST)  # MangaBaka is down
    before = client.get(f"/api/series/{alone}").json()
    assert others(before) == [("mangaupdates", MU_ID)]
    state["mb_up"] = True
    service._down_until.clear()

    assert ask(client, "unmatched") == 0
    assert ask(client, "missing", "anilist") == 0 and ask(client, "missing", "mangaupdates") == 0
    assert ask(client, "missing") == 1 and ask(client, "missing") == 0  # waiting already
    assert list(idle_worker._q.queue) == [("look-up:mangabaka", alone)]

    state["calls"].clear()
    assert idle_worker._handle("look-up:mangabaka", alone) is None
    assert "api.mangaupdates.com" not in state["calls"]
    s = client.get(f"/api/series/{alone}").json()
    assert others(s) == [("mangaupdates", MU_ID), ("mangabaka", "10776")] and "slice of life" in names(s)
    assert "fantasy" in names(s) and s["editions"] == before["editions"]  # what MangaUpdates gave stays
    assert s["metadata_source"] == before["metadata_source"] and s["match_status"] == "manual"

    idle_worker.clear()
    assert ask(client, "missing") == 0 and ask(client, "missing", None) == 0
    assert ask(client, "all") == 1 and ask(client, "all", "anilist") == 1 and ask(client, "all", None) == 1


def test_missing_takes_the_series_without_a_match_too(client, alone, idle_worker):
    assert ask(client, "missing") == 1
    assert list(idle_worker._q.queue) == [("search-again:mangabaka", alone)]


def test_a_source_taken_away_is_not_missing(client, alone, idle_worker):
    client.post(f"/api/series/{alone}/match", json=ANILIST)
    client.delete(f"/api/series/{alone}/sources/mangaupdates")
    assert ask(client, "missing", "mangaupdates") == 0 and ask(client, "all", "mangaupdates") == 0


def test_a_source_not_for_combining_is_not_missing(client, alone, idle_worker, special):
    client.post(f"/api/series/{alone}/match", json=ANILIST)
    assert ask(client, "missing", "special") == 0


def test_search_again_says_how_many_are_only_added_by_hand(client, alone, idle_worker, special):
    """The filter lists them, so without this Search again looked as if it did nothing."""
    client.post(f"/api/series/{alone}/match", json=ANILIST)

    def asked(provider, series="missing"):
        return client.post(URL, json={"provider": provider, "series": series}).json()

    left_out = {"queued": 0, "waiting": 0, "by_hand": 1}
    assert asked("special") == left_out and asked("special", "all") == left_out
    assert asked("special", "unmatched") == {"queued": 0, "waiting": 0}
    assert asked("anilist") == {"queued": 0, "waiting": 0}  # it has that one
    client.put(f"/api/series/{alone}/sources/special", json={"provider_id": "5"})
    assert asked("special") == {"queued": 0, "waiting": 0}


class OneShots(Special):
    """A source of one kind of work that a series is matched with; it names the author, not the title as others do."""

    authors: list[dict] = []
    title = "Hana to Akuma"

    def fetch(self, ctx, provider_id, /):
        return {**super().fetch(ctx, provider_id), "title_romaji": self.title, "authors": self.authors}


@pytest.fixture
def one_shot(client, alone, monkeypatch):
    """Matches the series with OneShots, by these authors, while the others are down; then they're back."""

    def match(*authors, title="Hana to Akuma"):
        p = OneShots()
        p.title, p.authors = title, [{"name": a, "role": "Artist"} for a in authors]
        monkeypatch.setitem(manager.plugins, "special", p)
        state.update(anilist_up=False, mu_up=False)
        r = client.post(f"/api/series/{alone}/match", json={"provider": "special", "provider_id": "5"})
        assert r.status_code == 200 and others(r.json()) == []
        state.update(anilist_up=True, mu_up=True, mb_up=True)
        service._down_until.clear()
        return alone

    yield match
    client.put(f"/api/series/{alone}/metadata", json={"unlock": ["authors"]})


@pytest.mark.parametrize("author", ["Hisamu Oto", "OTOU Hisamu", "Circle (Oto Hisamu)"])
def test_search_again_adds_a_source_by_the_same_author(client, one_shot, idle_worker, author):
    sid = one_shot(author, title="Another name")  # the folder's name is searched, as in Fix match
    assert ask(client, "missing") == 1
    assert idle_worker._handle("look-up:mangabaka", sid) is None
    s = client.get(f"/api/series/{sid}").json()
    assert others(s) == [("mangabaka", "10776")] and s["metadata_source"]["provider"] == "special"
    assert "special genre" in names(s) and "romance" in names(s)
    assert ask(client, "missing") == 0


def test_the_main_source_is_not_fetched_again_for_one_more(client, one_shot, idle_worker, monkeypatch):
    """What it gave is on the series already; the result is the same as with a fetch."""
    sid = one_shot("Hisamu Oto")
    with SessionLocal() as db:
        db.get_one(Series, sid).poster_source = "provider"
        db.commit()
    main, fetch = manager.plugins["special"], OneShots.fetch
    asked = []
    monkeypatch.setattr(OneShots, "fetch", lambda *a: asked.append(a) or fetch(*a))
    before = client.get(f"/api/series/{sid}").json()
    with SessionLocal() as db:
        matched_at = db.get_one(Series, sid).matched_at

    service._down_until[main.id] = float("inf")  # nor does it have to be up
    assert idle_worker._handle("look-up:mangabaka", sid) is None
    assert not asked
    quick = client.get(f"/api/series/{sid}").json()
    assert others(quick) == [("mangabaka", "10776")] and quick["metadata_source"] == before["metadata_source"]
    assert {"special genre", "romance"} <= set(names(quick)) and quick["description"] == "Special"
    with SessionLocal() as db:
        assert db.get_one(Series, sid).matched_at == matched_at

    service._down_until.clear()
    assert idle_worker._handle("look-up:mangabaka", sid) is None and len(asked) == 1  # not kept apart any more
    full = client.get(f"/api/series/{sid}").json()
    for field in ("titles", "synonyms", "description", "authors", "ids", "meta", "start_year", "publication_status"):
        assert quick[field] == full[field], field
    assert sorted(names(quick)) == sorted(names(full)) and sorted(sites(quick)) == sorted(sites(full))


def test_the_same_title_by_someone_else_is_not_added(client, one_shot, idle_worker):
    sid = one_shot("Someone Else")
    assert ask(client, "missing", None) == 1
    assert idle_worker._handle("look-up:anilist,mangabaka,mangaupdates", sid) is None
    assert others(client.get(f"/api/series/{sid}").json()) == []


def test_the_author_is_asked_of_a_source_whose_search_does_not_name_them(client, one_shot, idle_worker):
    sid = one_shot("Hisamu Oto")
    assert idle_worker._handle("look-up:mangaupdates", sid) is None
    assert others(client.get(f"/api/series/{sid}").json()) == [("mangaupdates", MU_ID)]


def test_odd_authors_name_nobody():
    odd = [{"name": None, "role": "Art"}, "Bob", {"role": "Art"}, {"name": "Cy", "role": ["Art"]}]
    assert service._person_keys(odd) == service._person_keys("Bob") == service._person_keys(None) == set()
    assert service._person_keys([{"name": "Ann", "role": "Translator"}]) == set()


def test_without_a_known_author_it_is_only_added_by_hand(client, one_shot, idle_worker):
    one_shot()
    r = client.post(URL, json={"provider": "mangabaka", "series": "missing"}).json()
    assert r == {"queued": 0, "waiting": 0, "by_hand": 1}


@pytest.mark.parametrize(("title", "author", "found"), [("x", "Kirikaze", 86), ("x", "Kirikaze", 79), ("x", "B", 100)])
def test_the_title_may_differ_more_by_the_same_author(client, one_shot, monkeypatch, title, author, found):
    from app.plugins import Candidate

    sid = one_shot(author, title=title)
    entry = Candidate(provider_id="1", title="Anzu", data={"authors": [{"name": "KIRIKAZE", "role": "Author"}]})
    monkeypatch.setattr(manager.plugins["mangabaka"], "search", lambda *a: [entry])
    monkeypatch.setattr(service.matcher, "score", lambda *a: found)
    with SessionLocal() as db:
        data = {"title_romaji": title, "authors": [{"name": author, "role": "Artist"}]}
        s, p = db.get_one(Series, sid), manager.plugins["mangabaka"]
        assert (service._same_series(db, s, p, data, {}, same_author=True) is entry) == (found == 86)


def missing(client, *sources):
    """What the library's filter "Missing metadata from" lists."""
    return client.get("/api/series", params={"missing": ",".join(sources), "ids_only": "true"}).json()["ids"]


def test_the_filter_lists_the_series_a_source_gave_nothing_for(client, alone, special):
    every = ("anilist", "mangaupdates", "mangabaka", "special")

    def listed():
        return {pid for pid in every if missing(client, pid)}

    assert listed() == set(every)  # no match yet
    client.post(f"/api/series/{alone}/match", json=ANILIST)  # MangaBaka is down
    assert listed() == {"mangabaka", "special"}  # also one that's only added by hand
    assert missing(client, "anilist", "mangabaka") == [alone] and missing(client, "nope", "mangabaka") == [alone]
    client.delete(f"/api/series/{alone}/sources/mangaupdates")
    assert listed() == {"mangabaka", "special"}  # taken away isn't missing
    client.post(f"/api/series/{alone}/ignore-match")
    assert listed() == set()


def test_the_filter_lists_series_whose_main_source_is_not_for_combining(client, alone, idle_worker, special):
    """Nothing is added to them by itself, so a Search again leaves them out, but they do miss the others."""
    r = client.post(f"/api/series/{alone}/match", json={"provider": "special", "provider_id": "5"})
    assert r.status_code == 200, r.text
    assert others(client.get(f"/api/series/{alone}").json()) == []
    for pid in ("anilist", "mangaupdates", "mangabaka"):
        assert missing(client, pid) == [alone] and ask(client, "missing", pid) == 0
    assert missing(client, "special") == []


def test_the_filter_leaves_out_libraries_that_do_not_use_the_source(client, alone):
    with SessionLocal() as db:
        folder = db.get_one(Library, db.get_one(Series, alone).library_id)
        shelf = db.get_one(Shelf, folder.shelf_id)
        before, shelf.metadata_sources = shelf.metadata_sources, ["anilist"]
        db.commit()
        try:
            assert missing(client, "anilist") == [alone] and missing(client, "mangabaka") == []
        finally:
            shelf.metadata_sources = before
            db.commit()


def test_the_filter_offers_the_enabled_sources(client, monkeypatch):
    def offered():
        filters = client.get("/api/library/schema").json()["filters"]
        return next([v for v, _ in f["options"]] for f in filters if f["key"] == "missing")

    assert offered() == [p["id"] for p in client.get("/api/providers").json()]
    monkeypatch.setattr(manager, "providers", list)
    assert offered() == []  # still a filter, so the page can take an older link's away


def test_a_source_that_is_gone_is_said_not_an_empty_list(client, monkeypatch):
    row = client.post("/api/home/rows", json={"name": "No MangaBaka", "query": "missing=mangabaka"}).json()

    def problem():
        return next(s for s in client.get("/api/home/sections").json() if s["id"] == row["id"])["own"]["problem"]

    try:
        assert problem() == ""
        others_on = [p for p in manager.providers() if p.id != "mangabaka"]
        monkeypatch.setattr(manager, "providers", lambda: others_on)
        r = client.get("/api/series", params={"missing": "mangabaka"})
        assert r.status_code == 400 and "MangaBaka" in r.json()["detail"] and "MangaBaka" in problem()
        assert client.get("/api/home").status_code == 200
        r = client.get("/api/series", params={"missing": "nope"})
        assert r.status_code == 400 and "nope" in r.json()["detail"]
    finally:
        with SessionLocal() as db:
            home_rows.save(db, [])


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_filter_on_the_page():
    here = Path(__file__).parent
    js = here.parent / "app" / "web" / "static" / "js"
    args = ["node", str(here / "library_schema.js"), str(js / "app.js"), str(js / "library.js")]
    r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize(("down", "pid"), [("mb_up", "mangabaka"), ("anilist_up", "anilist")])
def test_a_source_that_is_down_is_asked_again_later(client, alone, idle_worker, down, pid):
    """The one picked or the series' main one: nothing is written, and the page names the one that's down."""
    client.post(f"/api/series/{alone}/match", json=ANILIST)
    before = client.get(f"/api/series/{alone}").json()
    service._down_until.clear()
    state.update({"mb_up": True, "anilist_up": True, down: False})
    assert idle_worker._handle("look-up:mangabaka", alone) == f"down:{pid}"
    assert idle_worker._handle("look-up:mangabaka", alone) == f"down:{pid}"  # without asking it
    after = client.get(f"/api/series/{alone}").json()
    assert others(after) == others(before) and after["tags"] == before["tags"]
    idle_worker._put_off_job("look-up:mangabaka", alone, idle_worker._generation, pid)
    assert idle_worker.status["put_off"]["sources"] == [pid]


def test_a_source_that_refuses_says_why(client, alone, idle_worker, monkeypatch):
    client.post(f"/api/series/{alone}/match", json=ANILIST)
    service._down_until.clear()

    def refuse(*args):
        raise service.http.SearchRefused("Turn it on first")

    mb = service.provider("mangabaka")
    assert mb is not None
    monkeypatch.setattr(mb, "search", refuse)
    monkeypatch.setattr(mb, "fetch", refuse)
    assert idle_worker._handle("look-up:mangabaka", alone) is None
    assert idle_worker.status["refused"] == ["Turn it on first"]


def test_all_sources_with_one_down_or_refusing(client, alone, idle_worker, monkeypatch):
    """The rest add what they have now; the one that's down is asked by itself later, a refusal is told."""
    client.post(f"/api/series/{alone}/match", json=ANILIST)
    service._down_until.clear()
    assert idle_worker._handle("look-up", alone) == "later:mangabaka"  # finds out that it's down
    assert idle_worker._handle("look-up", alone) == "later:mangabaka"  # knows it

    def refuse(*args):
        raise service.http.SearchRefused("Turn it on first")

    service._down_until.clear()
    mb = service.provider("mangabaka")
    assert mb is not None
    monkeypatch.setattr(mb, "search", refuse)
    assert idle_worker._handle("look-up", alone) is None
    assert idle_worker.status["refused"] == ["Turn it on first"]


@pytest.mark.parametrize(
    ("result", "job"), [("later", "look-up:mangabaka"), ("search-later", "search-again:mangabaka/")]
)
def test_the_worker_puts_off_only_the_source_that_is_down(client, alone, idle_worker, monkeypatch, result, job):
    class Done(Exception):
        pass

    put_off = []

    def note(kind, sid, *args):
        put_off.append((kind, sid))
        raise Done  # ends the worker's loop

    monkeypatch.setattr(idle_worker, "_handle", lambda *a: f"{result}:mangabaka")
    monkeypatch.setattr(idle_worker, "_put_off_job", note)
    monkeypatch.setattr(service.http, "run_in_background", lambda: None)
    idle_worker.enqueue(job.partition(":")[0], alone)
    with pytest.raises(Done):
        idle_worker._run()
    assert put_off == [(job, alone)]


def ask_in(client, series, *providers):
    r = client.post(URL, json={"providers": providers, "series": series})
    assert r.status_code == 200, r.text
    return r.json()["queued"]


def test_several_sources_can_be_picked(client, alone, idle_worker):
    """A matched series is asked for when it misses one of them; the ones that are down are asked later."""
    client.post(f"/api/series/{alone}/match", json=ANILIST)  # MangaBaka is down
    assert ask_in(client, "missing", "anilist", "mangaupdates") == 0
    assert ask_in(client, "missing", "mangaupdates", "mangabaka") == 1
    assert ask_in(client, "missing", "mangabaka", "mangaupdates") == 0  # the same search, waiting already
    assert list(idle_worker._q.queue) == [("look-up:mangabaka,mangaupdates", alone)]
    assert client.post(URL, json={"providers": ["anilist", "gone"]}).status_code == 400

    service._down_until.clear()
    assert idle_worker._handle("look-up:mangabaka,mangaupdates", alone) == "later:mangabaka"
    state["mb_up"] = True
    service._down_until.clear()
    assert idle_worker._handle("look-up:gone,mangabaka", alone) is None  # one was switched off meanwhile
    s = client.get(f"/api/series/{alone}").json()
    assert others(s) == [("mangaupdates", MU_ID), ("mangabaka", "10776")]


def test_only_the_picked_sources_are_searched_for_a_match(client, alone, idle_worker):
    client.post(f"/api/series/{alone}/unmatch")
    state["mb_up"] = True
    service._down_until.clear()
    state["calls"].clear()
    assert idle_worker._handle("search-again:anilist,mangabaka", alone) is None
    s = client.get(f"/api/series/{alone}").json()
    assert s["metadata_source"]["provider"] == "anilist" and others(s) == [("mangabaka", "10776")]
    assert "api.mangaupdates.com" not in state["calls"]


def test_a_picked_source_that_is_down_is_searched_later(client, alone, idle_worker, monkeypatch):
    """By itself, whether the others found a match or not. All of them down: the whole search waits."""
    client.post(f"/api/series/{alone}/unmatch")
    service._down_until.clear()
    monkeypatch.setitem(state, "anilist_up", False)
    assert idle_worker._handle("search-again:anilist,mangabaka", alone) == "down:anilist,mangabaka"

    mu = service.provider("mangaupdates")
    assert mu is not None
    with monkeypatch.context() as m:
        m.setattr(mu, "search", lambda *a: [])
        assert idle_worker._handle("search-again:mangabaka,mangaupdates", alone) == "search-later:mangabaka"
    assert idle_worker._handle("search-again:mangabaka,mangaupdates", alone) == "later:mangabaka"
    s = client.get(f"/api/series/{alone}").json()
    assert s["metadata_source"]["provider"] == "mangaupdates"
    assert not s["metadata_source"].get("retry_primary")  # the main source wasn't one of those picked


def run_one(worker, monkeypatch, kind, sid):
    """One round of the worker's loop with this job."""

    class Done(Exception):
        pass

    def end(*args):
        raise Done

    monkeypatch.setattr(service.http, "run_in_background", lambda: None)
    q: queue.Queue = queue.Queue()
    monkeypatch.setattr(q, "get", iter([(kind, sid)]).__next__)
    monkeypatch.setattr(worker, "_q", q)
    with pytest.raises((Done, StopIteration)):
        worker._run()


def test_the_sources_that_were_down_are_searched_in_one_go(client, alone, idle_worker, monkeypatch):
    """Later, in the owner's order, and the one that had no match before still adds to what they find."""
    client.post(f"/api/series/{alone}/unmatch")
    service._down_until.clear()
    monkeypatch.setitem(state, "anilist_up", False)
    mu = service.provider("mangaupdates")
    assert mu is not None
    with monkeypatch.context() as m:
        m.setattr(mu, "search", lambda *a: [])
        run_one(idle_worker, monkeypatch, "search-again:anilist,mangabaka,mangaupdates", alone)
    later = "search-again:anilist,mangabaka/anilist,mangabaka,mangaupdates"
    assert idle_worker._put_off == {(later, alone)}
    assert idle_worker.status["put_off"]["sources"] == ["anilist", "mangabaka"]

    state.update(anilist_up=True, mb_up=True)
    service._down_until.clear()
    client.put("/api/settings", json={"metadata_order": ["mangabaka", "anilist", "mangaupdates"]})
    try:
        assert idle_worker._handle(later, alone) is None
        s = client.get(f"/api/series/{alone}").json()
        assert s["metadata_source"]["provider"] == "mangabaka"
        assert {source for source, _ in others(s)} == {"anilist", "mangaupdates"}
    finally:
        client.put("/api/settings", json={"metadata_order": []})


def test_none_picked_searches_the_one_that_was_down_later_too(client, alone, idle_worker, monkeypatch):
    client.post(f"/api/series/{alone}/unmatch")
    service._down_until.clear()
    for pid in ("anilist", "mangaupdates"):
        monkeypatch.setattr(service.provider(pid), "search", lambda *a: [])
    run_one(idle_worker, monkeypatch, "search-again", alone)
    assert idle_worker._put_off == {("search-again:mangabaka/", alone)}
    assert idle_worker._handle("search-again:mangabaka/", alone) == "down:mangabaka"  # still, and no pause of it all


def test_only_a_source_that_is_down_is_named(client, alone, idle_worker, monkeypatch):
    def refuse(*args):
        raise service.http.SearchRefused("Turn it on first")

    client.post(f"/api/series/{alone}/unmatch")
    service._down_until.clear()
    monkeypatch.setattr(service.provider("anilist"), "search", refuse)
    run_one(idle_worker, monkeypatch, "search-again:anilist,mangabaka", alone)
    assert idle_worker._put_off == {("search-again:anilist,mangabaka", alone)}
    assert idle_worker.status["put_off"]["sources"] == ["mangabaka"]


def test_a_picked_source_matching_the_same_entry_keeps_the_rest(client, alone, idle_worker):
    """Its automatic match was tried again without luck, so it still has the metadata from before."""
    client.post(f"/api/series/{alone}/match", json=ANILIST)
    before = client.get(f"/api/series/{alone}").json()
    assert others(before) == [("mangaupdates", MU_ID)]
    with SessionLocal() as db:
        db.get_one(Series, alone).match_status = "failed"
        db.commit()
    assert idle_worker._handle("search-again:anilist", alone) is None
    s = client.get(f"/api/series/{alone}").json()
    assert s["match_status"] == "auto" and others(s) == others(before)
    assert sorted(names(s)) == sorted(names(before)) and s["editions"] == before["editions"]


def test_a_source_that_goes_down_after_its_search(client, alone, idle_worker, monkeypatch):
    client.post(f"/api/series/{alone}/unmatch")
    service._down_until.clear()
    mu, anilist = service.provider("mangaupdates"), service.provider("anilist")
    assert mu is not None and anilist is not None
    found = anilist.search

    def search(*args):
        return [replace(c, data=None) for c in found(*args)]

    def down(*args):
        raise service.http.ProviderError("Bad gateway", 502)

    monkeypatch.setattr(anilist, "search", search)
    monkeypatch.setattr(anilist, "fetch", down)
    assert idle_worker._handle("search-again:anilist", alone) == "down:anilist"
    service._down_until.clear()
    assert idle_worker._handle("search-again:anilist,mangaupdates", alone) == "later:anilist"
    s = client.get(f"/api/series/{alone}").json()
    assert s["metadata_source"]["provider"] == "mangaupdates" and s["metadata_source"]["retry_primary"] is True


def test_an_id_of_an_entry_that_is_gone(client, alone, idle_worker, monkeypatch):
    """Another site named it: the source is searched by title instead, and the series isn't missing it any more."""
    mu = service.provider("mangaupdates")
    assert mu is not None
    client.post(f"/api/series/{alone}/match", json=ANILIST)
    with SessionLocal() as db:
        s = db.get_one(Series, alone)
        s.source_rows.clear()
        s.set_external_id("mangaupdates", "404")
        db.commit()
    fetch = mu.fetch

    def gone(ctx, item, /):
        if item == "404":
            raise service.http.ProviderError("Not found", 404)
        return fetch(ctx, item)

    monkeypatch.setattr(mu, "fetch", gone)
    assert ask(client, "missing", "mangaupdates") == 1
    assert idle_worker._handle("look-up:mangaupdates", alone) is None
    s = client.get(f"/api/series/{alone}").json()
    assert others(s) == [("mangaupdates", MU_ID)] and s["ids"]["mangaupdates"] == MU_ID
    idle_worker.clear()
    assert ask(client, "missing", "mangaupdates") == 0


@pytest.mark.parametrize("kind", ["look-up:mangabaka", "refresh"])
def test_a_fallback_match_stays_one(client, alone, idle_worker, kind):
    """Matched with a fallback while the main source was down: it's still tried there later."""
    client.post(f"/api/series/{alone}/match", json=ANILIST)
    state["mb_up"] = True
    service._down_until.clear()
    with SessionLocal() as db:
        s = db.get_one(Series, alone)
        s.metadata_source = {**(s.metadata_source or {}), "retry_primary": True}
        db.commit()
    assert idle_worker._handle(kind, alone) is None
    with SessionLocal() as db:
        s = db.get_one(Series, alone)
        assert (s.metadata_source or {}).get("retry_primary") and len(s.source_rows) == 2


# ---------------------------------------------------------------- by hand


def test_a_source_taken_away_stays_away_until_added(client, sid):
    client.post(f"/api/series/{sid}/match", json=ANILIST)
    s = client.delete(f"/api/series/{sid}/sources/mangaupdates").json()
    assert others(s) == [] and "fantasy" not in names(s) and "MangaUpdates" not in sites(s)
    assert "mangaupdates" not in s["ids"] and s["editions"] == []
    assert "romance" in names(s) and s["metadata_source"] == {"provider": "anilist", "id": "30002"}
    assert s["match_status"] == "manual"
    s = client.post(f"/api/series/{sid}/refresh").json()
    assert others(s) == [] and "fantasy" not in names(s)

    s = client.put(f"/api/series/{sid}/sources/mangaupdates", json={"provider_id": MU_ID}).json()
    assert others(s) == [("mangaupdates", MU_ID)] and "fantasy" in names(s) and "MangaUpdates" in sites(s)
    assert [e["volumes"] for e in s["editions"]] == [10, 5]

    # matched anew: a source taken away from the entry before counts again
    client.delete(f"/api/series/{sid}/sources/mangaupdates")
    s = client.post(f"/api/series/{sid}/match", json=ANILIST).json()
    assert others(s) == [("mangaupdates", MU_ID)]


def test_a_source_taken_away_during_a_refresh_stays_away(client, sid):
    client.post(f"/api/series/{sid}/match", json=ANILIST)
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        data = {"title_romaji": "Hana to Akuma", "genres": [], "ids": {}}
        extras = service.prepare(db, s, data, "anilist", "30002")
        assert "mangaupdates" in extras["others"]
        db.rollback()
        client.delete(f"/api/series/{sid}/sources/mangaupdates")
        service._lock_or_gone(db, s)
        service.apply(db, s, data, "anilist", "30002", extras=extras)
        db.commit()
    assert others(client.get(f"/api/series/{sid}").json()) == []


def test_what_cannot_be_added(client, sid):
    put = lambda pid: client.put(f"/api/series/{sid}/sources/{pid}", json={"provider_id": "1"}).status_code
    assert put("mangaupdates") == 400  # not matched yet
    client.post(f"/api/series/{sid}/match", json=ANILIST)
    assert put("anilist") == 400  # the main source
    assert put("no-such-source") == 400
    state["mu_up"] = False
    assert put("mangaupdates") == 503
    s = client.get(f"/api/series/{sid}").json()
    assert others(s) == [("mangaupdates", MU_ID)] and "fantasy" in names(s)  # as it was


@pytest.mark.parametrize("used", [True, False])
def test_an_added_tag_is_written_as_other_series_have_it(client, sid, used):
    with SessionLocal() as db:
        tag = Tag(name="fan-tasy", kind="genre")
        db.add(tag)
        db.flush()
        if used:
            other = db.query(Series).filter(Series.id != sid).first()
            assert other is not None
            db.add(SeriesTag(series_id=other.id, tag_id=tag.id))
        db.commit()
        tag_id = tag.id
    try:
        client.post(f"/api/series/{sid}/match", json=ANILIST)
        found = names(client.get(f"/api/series/{sid}").json())
        assert [n for n in found if combine.tag_key(n) == "fantasy"] == ["fan-tasy" if used else "fantasy"]
    finally:
        client.post(f"/api/series/{sid}/unmatch")
        with SessionLocal() as db:
            db.query(SeriesTag).filter_by(tag_id=tag_id).delete()
            db.query(Tag).filter_by(id=tag_id).delete()
            db.commit()


# ---------------------------------------------------------------- what an entry leaves behind


def test_an_automatic_match_again_keeps_nothing_of_the_one_before(client, sid, special):
    client.post(f"/api/series/{sid}/match", json=ANILIST)
    client.put(f"/api/series/{sid}/sources/special", json={"provider_id": "5"})
    client.delete(f"/api/series/{sid}/sources/mangaupdates")
    assert run_auto_match(sid) is True  # its metadata is still there, as after "Try automatic match again"
    s = client.get(f"/api/series/{sid}").json()
    assert others(s) == [("mangaupdates", MU_ID)]  # looked up anew, and Special's entry is gone
    assert "special genre" not in names(s) and "special" not in s["ids"]


@pytest.mark.parametrize("change", ["remove", "replace"])
def test_editions_of_an_entry_changed_during_a_refresh_stay_away(client, sid, change):
    client.post(f"/api/series/{sid}/match", json=ANILIST)
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        data = {"title_romaji": "Hana to Akuma"}
        extras = service.prepare(db, s, data, "anilist", "30002")
        assert extras["editions"]
        db.rollback()
        with SessionLocal() as owner:
            row = owner.get_one(SeriesSource, (sid, "mangaupdates"))
            row.item_id = None if change == "remove" else "7"
            owner.get_one(Series, sid).editions = None
            owner.commit()
        service._lock_or_gone(db, s)
        service.apply(db, s, data, "anilist", "30002", extras=extras)
        assert s.editions is None
        db.rollback()


class Bare(Special):
    """A main source that gives a title and nothing else, not even the keys."""

    id = "bare"

    def fetch(self, ctx, provider_id, /):
        return {"title_romaji": "Bare"}


class Rich(Special):
    """Another source with the things Bare leaves out."""

    id = "rich"
    answer: Any = None

    def fetch(self, ctx, provider_id, /):
        return self.answer or {
            "title_english": "Rich",
            "description": "Rich's",
            "authors": [{"name": "Rich", "role": ""}],
            "synonyms": ["Richer"],
            "publication_status": "FINISHED",
            "cover_url": "https://img.test/rich.jpg",
        }


@pytest.fixture
def bare(client, sid, monkeypatch):
    """The series matched with Bare; the Rich plugin."""
    rich = Rich()
    monkeypatch.setitem(manager.plugins, "bare", Bare())
    monkeypatch.setitem(manager.plugins, "rich", rich)
    assert client.post(f"/api/series/{sid}/match", json={"provider": "bare", "provider_id": "1"}).status_code == 200
    return rich


def test_what_a_source_filled_in_goes_with_it(client, sid, bare):
    s = client.put(f"/api/series/{sid}/sources/rich", json={"provider_id": "1"}).json()
    assert (s["description"], s["authors"], s["synonyms"]) == ("Rich's", [{"name": "rich", "role": ""}], ["Richer"])
    assert (s["poster_source"], s["publication_status"]) == ("provider", "FINISHED")  # its cover too
    s = client.delete(f"/api/series/{sid}/sources/rich").json()
    assert (s["description"], s["authors"], s["synonyms"], s["titles"]["english"]) == (None, [], [], None)
    assert (s["poster_source"], s["publication_status"], s["title"]) == ("first_page", "UNKNOWN", "Bare")


def test_authors_of_two_sources_go_one_by_one(client, sid, bare, monkeypatch):
    more = Rich()
    more.id = "more"
    more.answer = {"authors": [{"name": "Other", "role": "Artist"}, {"name": "Rich", "role": "Artist"}]}
    monkeypatch.setitem(manager.plugins, "more", more)
    made_by = lambda s: {a["name"]: a["role"] for a in s["authors"]}
    client.put(f"/api/series/{sid}/sources/rich", json={"provider_id": "1"})
    s = client.put(f"/api/series/{sid}/sources/more", json={"provider_id": "1"}).json()
    assert made_by(s) == {"rich": "Artist", "other": "Artist"}  # the role is the second source's
    assert made_by(client.delete(f"/api/series/{sid}/sources/more").json()) == {"rich": ""}
    client.put(f"/api/series/{sid}/sources/more", json={"provider_id": "1"})
    assert made_by(client.delete(f"/api/series/{sid}/sources/rich").json()) == {"other": "Artist", "rich": "Artist"}
    assert made_by(client.delete(f"/api/series/{sid}/sources/more").json()) == {}


def test_authors_no_source_names_stay_through_a_refresh(client, sid, bare):
    bare.answer = {"links": [{"site": "Shop", "url": "https://a.jp/x"}]}
    client.put(f"/api/series/{sid}/sources/rich", json={"provider_id": "1"})
    with SessionLocal() as db:
        db.get_one(Series, sid).authors = [{"name": "mine", "role": ""}]  # as ctx.edit_metadata() does: not locked
        db.commit()
    s = client.post(f"/api/series/{sid}/refresh").json()
    assert s["authors"] == [{"name": "mine", "role": ""}]


def test_the_main_sources_cover_stays_when_a_source_goes(client, sid):
    client.post(f"/api/series/{sid}/match", json=ANILIST)
    assert client.delete(f"/api/series/{sid}/sources/mangaupdates").json()["poster_source"] == "provider"


@pytest.mark.parametrize(
    "answer",
    [
        ["no dict"],
        {"tags": [{"rank": 1}]},
        {"links": [{"site": "Shop"}]},
        {"genres": [None]},
        {"ids": [1]},
        {"description": {"en": "x"}},
        {"authors": ["Name"]},
        {"authors": [{"name": "Name", "role": 1}]},
        {"x": object()},
    ],
)
def test_an_answer_that_cannot_be_used_does_not_stop_the_match(client, sid, bare, answer):
    bare.answer = answer
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        assert "rich" not in service.prepare(db, s, {"ids": {"rich": "1"}}, "bare", "1")["others"]
    r = client.put(f"/api/series/{sid}/sources/rich", json={"provider_id": "1"})
    assert r.status_code == 400 and others(client.get(f"/api/series/{sid}").json()) == []


def test_the_cover_is_the_first_sources_in_the_librarys_order(client, sid, monkeypatch):
    state["mb_up"] = True
    asked = []
    monkeypatch.setattr(service, "_download_cover", lambda s, url: asked.append(url))
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        data = {"title_romaji": "Hana to Akuma", "start_year": 2007, "ids": {"anilist": 30002}}
        found = service.prepare(db, s, data, "anilist", "30002")["others"]
    assert list(found) == ["mangabaka", "mangaupdates"]  # looked up in this order
    assert asked == ["https://img.test/mu.jpg"]
