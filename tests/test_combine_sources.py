"""A series' metadata out of several sources: what's put together (app/metadata/combine.py), where it's looked up,
and adding or taking away a source by hand."""

from typing import Any

import pytest

from app.db import SessionLocal
from app.metadata import combine, service
from app.models import Series, SeriesSource, SeriesTag, Tag
from app.plugins import Plugin, manager
from tests.test_metadata import MB_SERIES, hana, mock_http, run_auto_match, state  # noqa: F401 - a fixture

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
