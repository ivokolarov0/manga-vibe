"""Which chapters make up each volume (issue #337, step 4): app/volume_lists.py and the shelf using it."""
from itertools import count
from types import SimpleNamespace

import pytest

from app import volume_lists
from app.bookcase import bookcase

_ids = count(1000)


def book(volume=None, chapter=None, chapter_end=None, pages=30, extra=False):
    return SimpleNamespace(id=next(_ids), eff_volume=volume, eff_chapter=chapter, eff_chapter_end=chapter_end,
                           eff_extra=extra, hidden=False, page_count=pages)


def series(volumes=None, chapters=None, split=None, listed=None, status="FINISHED"):
    return SimpleNamespace(id=1, volumes_total=volumes, chapters_total=chapters, publication_status=status,
                           collection_complete=False, editions=None, edition_volumes=None,
                           volume_split=split, volume_list=listed)


def kinds(case):
    return [(i["kind"], i.get("number")) for i in case["items"]]


def test_mangadex_answer():
    data = {"result": "ok", "volumes": {
        "none": {"volume": "none", "chapters": {"60": {}, "61": {}}},
        "2": {"volume": "2", "chapters": {"7": {}, "8": {}, "8.5": {}, "Extra": {}}},
        "1": {"volume": "1", "chapters": {"1": {}, "2": {}}},
        "3": {"volume": "3", "chapters": {}}}}
    assert volume_lists.parse_aggregate(data) == [[1, [1, 2]], [2, [7, 8, 8.5]]]
    assert volume_lists.parse_aggregate({"result": "ok", "volumes": []}) == []


def test_owner_split_is_checked():
    assert volume_lists.check_split([[1, 6], [7, 12.5]]) == [[1, 6], [7, 12.5]]
    for bad in ([[6, 1]], [[1, 6], [5, 9]], [[1]], [["a", 2]], [[1, 2]] * 501):
        with pytest.raises(volume_lists.SplitError):
            volume_lists.check_split(bad)


def test_the_guess_needs_both_counts():
    loose = [book(chapter=c) for c in range(1, 18)]
    assert volume_lists.estimate(series(volumes=3), loose) is None
    assert volume_lists.estimate(series(chapters=17), loose) is None
    # 17 chapters, all here, of equal pages: split by pages
    guess = volume_lists.estimate(series(volumes=3, chapters=17), loose)
    assert [(g["first"], g["last"]) for g in guess] == [(1, 6), (7, 12), (13, 17)]
    # a chapter missing: evenly by number
    guess = volume_lists.estimate(series(volumes=3, chapters=17), loose[1:])
    assert [(g["first"], g["last"]) for g in guess] == [(1, 5), (6, 11), (12, 17)]
    # thick early chapters: the first volume has fewer of them
    thick = [book(chapter=c, pages=90 if c <= 3 else 30) for c in range(1, 13)]
    guess = volume_lists.estimate(series(volumes=2, chapters=12), thick)
    assert guess[0]["last"] < 6


def test_which_list_wins():
    loose = [book(chapter=c) for c in range(1, 18)]
    mdx = {"source": "mangadex", "volumes": [[1, [1, 2, 3]]]}
    assert volume_lists.volume_map(series(volumes=3, chapters=17, split=[[1, 9]], listed=mdx), loose)["source"] == "owner"
    assert volume_lists.volume_map(series(volumes=3, chapters=17, listed=mdx), loose)["source"] == "mangadex"
    assert volume_lists.volume_map(series(volumes=3, chapters=17), loose)["source"] == "estimate"
    assert volume_lists.volume_map(series(), loose) is None


def test_chapters_only_become_volumes_with_partial_and_missing_ones():
    files = [book(chapter=c) for c in (1, 2, 3, 4, 5, 6, 7, 9, 10, 20, 21)]
    s = series(volumes=4)
    vmap = {"source": "mangadex", "volumes": [{"number": 1, "first": 1, "last": 6, "chapters": [1, 2, 3, 4, 5, 6]},
                                              {"number": 2, "first": 7, "last": 12, "chapters": [7, 8, 9, 10, 11, 12]},
                                              {"number": 3, "first": 13, "last": 18, "chapters": None}]}
    case = bookcase(s, files, vmap)
    # no slot for volume 4: the loose chapters 20-21 may be in it
    assert kinds(case) == [("volume", 1), ("volume", 2), ("missing", 3), ("loose", None)]
    v1, v2 = case["items"][:2]
    assert v1["source"] == "mangadex" and v1["chapters"] == [1, 6] and "partial" not in v1 and len(v1["books"]) == 6
    assert v2["partial"] == {"have": 3, "of": 6} and v2["chapters"] == [7, 12]
    assert case["items"][-1]["chapters"] == [20, 21]       # newer than the list: still loose
    assert case["total"] == 4


def test_the_list_folds_chapters_into_a_whole_volume_file():
    whole, c3, c4, c8 = book(volume=1, pages=190), book(chapter=3), book(chapter=4), book(chapter=8)
    vmap = {"source": "owner", "volumes": [{"number": 1, "first": 1, "last": 6, "chapters": None},
                                           {"number": 2, "first": 7, "last": 12, "chapters": None}]}
    case = bookcase(series(), [whole, c3, c4, c8], vmap)
    v1, v2 = case["items"]
    assert v1["books"] == [whole] and v1["also"] == [c3, c4] and v1["source"] == "file"
    assert v2["books"] == [c8] and v2["source"] == "owner" and v2["partial"] == {"have": 1, "of": 6}


def test_estimate_spines_and_ranges_that_only_overlap():
    files = [book(chapter=1, chapter_end=4), book(chapter=5, chapter_end=8)]   # 5-8 crosses the split
    vmap = {"source": "estimate", "volumes": [{"number": 1, "first": 1, "last": 6, "chapters": None},
                                              {"number": 2, "first": 7, "last": 12, "chapters": None}]}
    case = bookcase(series(), files, vmap)
    assert kinds(case) == [("volume", 1), ("missing", 2), ("loose", None)]
    assert case["items"][0]["source"] == "estimate" and case["items"][0]["partial"] == {"have": 4, "of": 6}


def _hana(client):
    """By its folder: other tests may match it to metadata, which changes its title."""
    from app.db import SessionLocal
    from app.models import Series
    with SessionLocal() as db:
        return db.query(Series).filter(Series.folder_name == "Hana to Akuma").one().id


def test_owner_split_api(client):
    sid = _hana(client)
    url = f"/api/series/{sid}/bookcase"
    try:
        bad = client.patch(url, json={"volume_split": [[1, 6], [5, 9]]})
        assert bad.status_code == 400 and "Volume 2" in bad.json()["detail"]
        assert client.patch(url, json={"volume_split": [[1, 9], [10, 20], [50, 60]]}).status_code == 200
        case = client.get(url).json()
        assert case["volumes"]["source"] == "owner" and case["volumes"]["split"] == [[1, 9], [10, 20], [50, 60]]
        by_number = {i.get("number"): (i["kind"], i) for i in case["items"] if "number" in i}
        assert by_number[2][0] == "missing"                    # nothing of chapters 10-20 here
        assert by_number[3][1]["source"] == "owner" and by_number[3][1]["partial"]["of"] == 11   # ch 52
        # the spines' choice is kept when only the split is sent, and the other way round
        assert client.patch(url, json={"spine_from": "series"}).status_code == 200
        assert client.get(url).json()["volumes"]["split"] == [[1, 9], [10, 20], [50, 60]]
    finally:
        client.patch(url, json={"volume_split": None, "spine_from": "volume"})
    assert client.get(url).json()["volumes"]["split"] is None


def test_mangadex_list_is_asked_in_the_background(client, monkeypatch):
    from app.db import SessionLocal
    from app.metadata import http
    from app.models import Series
    sid = _hana(client)
    mdx = "6b8f2a1e-1111-4222-8333-944455556666"
    asked = []

    def fake_get_json(u, **kw):
        asked.append(u)
        return {"result": "ok", "volumes": {"2": {"chapters": {str(c): {} for c in range(7, 13)}},
                                            "9": {"chapters": {str(c): {} for c in range(49, 56)}}}}
    monkeypatch.setattr(http, "get_json", fake_get_json)
    monkeypatch.setattr(volume_lists, "_start", lambda *a: volume_lists._fetch(*a))  # at once, not in a thread
    with SessionLocal() as db:
        db.get(Series, sid).set_external_id("mangadex", mdx)
        db.commit()
    url = f"/api/series/{sid}/bookcase"
    try:
        first = client.get(url).json()
        assert first["volumes"]["pending"] is True and asked == [volume_lists.AGGREGATE.format(id=mdx)]
        case = client.get(url).json()                          # the list is there now: not asked again
        assert len(asked) == 1 and case["volumes"]["source"] == "mangadex" and not case["volumes"]["pending"]
        v9 = next(i for i in case["items"] if i.get("number") == 9)
        assert v9["source"] == "mangadex" and v9["partial"] == {"have": 1, "of": 7}
        # a failed ask isn't repeated at once
        with SessionLocal() as db:
            db.get(Series, sid).volume_list = None
            db.commit()
        monkeypatch.setattr(http, "get_json", lambda u, **kw: (_ for _ in ()).throw(http.ProviderError("down")))
        assert client.get(url).json()["volumes"]["pending"] is True
        assert client.get(url).json()["volumes"]["pending"] is False
    finally:
        volume_lists._failed.clear()
        with SessionLocal() as db:
            s = db.get(Series, sid)
            s.set_external_id("mangadex", None)
            s.volume_list = None
            db.commit()
