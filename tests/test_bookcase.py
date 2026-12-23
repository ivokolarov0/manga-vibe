"""bookcase(): a series' books as a shelf holds them, one spine per volume (issue #337)."""

import shutil
import subprocess
from itertools import count
from pathlib import Path

import pytest

from app.bookcase import as_json, bookcase
from app.models import Book, Series

_ids = count(1)


def book(volume=None, chapter=None, chapter_end=None, extra=False, pages=20):
    return Book(
        id=next(_ids),
        volume=volume,
        chapter=chapter,
        chapter_end=chapter_end,
        extra=extra,
        hidden=False,
        page_count=pages,
    )


def series(volumes=None, chapters=None, status="FINISHED", editions=None, picked=None):
    return Series(
        volumes_total=volumes,
        chapters_total=chapters,
        publication_status=status,
        collection_complete=False,
        editions=editions,
        edition_volumes=picked,
    )


def kinds(case):
    return [(i["kind"], i.get("number")) for i in case["items"]]


def test_one_file_per_volume_with_gaps_up_to_the_total():
    books = [book(volume=v, pages=200) for v in (1, 2, 4)]
    case = bookcase(series(volumes=6), books)
    assert case["total"] == 6
    assert kinds(case) == [("volume", 1), ("volume", 2), ("missing", 3), ("volume", 4), ("missing", 5), ("missing", 6)]
    v1 = case["items"][0]
    assert v1["books"] == [books[0]] and v1["source"] == "file" and v1["pages"] == 200 and v1["also"] == []
    # no total from the metadata: only the gaps
    assert kinds(bookcase(series(), books)) == [("volume", 1), ("volume", 2), ("missing", 3), ("volume", 4)]


def test_chapter_files_with_a_volume_number_make_one_spine():
    books = [book(volume=1, chapter=c, pages=30) for c in (1, 2, 3)] + [book(volume=2, chapter=4, chapter_end=6)]
    case = bookcase(series(volumes=2), books)
    assert kinds(case) == [("volume", 1), ("volume", 2)]
    v1, v2 = case["items"]
    assert v1["books"] == books[:3] and v1["source"] == "chapters" and v1["chapters"] == [1, 3] and v1["pages"] == 90
    assert v2["chapters"] == [4, 6]


def test_volumes_and_chapters_together_show_nothing_twice():
    whole = book(volume=5, pages=190)
    inside = [book(volume=5, chapter=c) for c in (33, 34)]  # v05 c33: already in the volume file
    later = [book(volume=6, chapter=c) for c in (41, 42)]
    stray = book(chapter=42.5)  # no volume, but inside volume 6's chapters? no
    within = book(chapter=41.5)  # no volume, inside volume 6's chapters: yes
    new = [book(chapter=c) for c in (60, 61)]
    case = bookcase(series(volumes=21), [whole, *inside, later[0], within, later[1], stray, *new])
    v5, v6 = [i for i in case["items"] if i["kind"] == "volume"]
    assert v5["books"] == [whole] and v5["also"] == inside and v5["pages"] == 190
    assert v6["books"] == [later[0], within, later[1]]  # in reading order
    assert v6["chapters"] == [41, 42]
    loose = case["items"][-1]
    assert loose["kind"] == "loose" and loose["books"] == [stray, *new] and loose["chapters"] == [42.5, 61]
    # loose chapters may be the missing volumes: no empty slots after the last one here
    assert ("missing", 7) not in kinds(case) and ("missing", 1) in kinds(case)


def test_only_chapters_is_one_pile_for_now():
    books = [book(chapter=c) for c in range(1, 18)]
    case = bookcase(series(volumes=3), books)
    assert kinds(case) == [("loose", None)] and case["total"] is None  # counted by chapter
    assert case["items"][0]["chapters"] == [1, 17]


def test_extras_and_files_without_numbers():
    v1, omake, v2, bonus, odd = book(volume=1), book(volume=1, extra=True), book(volume=2), book(extra=True), book()
    case = bookcase(series(), [v1, omake, v2, bonus, odd])
    assert kinds(case) == [("volume", 1), ("extra", None), ("volume", 2), ("extra", None), ("book", None)]
    assert case["items"][1]["books"] == [omake] and case["items"][3]["books"] == [bonus]


def test_a_one_shot_without_a_number_is_volume_one():
    one = book(pages=180)
    assert kinds(bookcase(series(volumes=1), [one])) == [("volume", 1)]
    assert kinds(bookcase(series(volumes=4), [one])) == [("book", None)]  # maybe an omnibus: no slots
    # a file without numbers next to numbered volumes: gaps only, not up to the total
    assert kinds(bookcase(series(volumes=4), [book(volume=1), book(volume=3), one])) == [
        ("volume", 1),
        ("missing", 2),
        ("volume", 3),
        ("book", None),
    ]


def test_half_volumes_and_the_owners_edition():
    books = [book(volume=v) for v in (1, 1.5, 2)]
    case = bookcase(series(volumes=10, picked=3), books)  # the owner picked a 3-volume edition
    assert kinds(case) == [("volume", 1), ("volume", 1.5), ("volume", 2), ("missing", 3)]


def test_chapter_files_with_volume_numbers_still_count_volumes():
    # numbering() calls this series "chapter", but its files say which volume they're in
    books = [book(volume=v, chapter=c) for v, c in ((1, 1), (1, 2), (2, 3), (3, 4))]
    case = bookcase(series(volumes=5), books)
    assert case["total"] == 5
    assert kinds(case)[-2:] == [("missing", 4), ("missing", 5)]


def test_a_wild_volume_number_doesnt_fill_the_shelf():
    books = [book(volume=v) for v in (1, 2, 3, 2019)]  # a year read as a volume
    case = bookcase(series(volumes=10), books)
    assert len(case["items"]) < 40 and kinds(case)[-1] == ("volume", 2019)
    assert kinds(bookcase(series(), books))[-1] == ("volume", 2019)


def test_loose_ranges_join_a_volume_only_when_wholly_inside():
    v6 = [book(volume=6, chapter=c) for c in (41, 48)]
    inside, before = book(chapter=43, chapter_end=45), book(chapter=40, chapter_end=45)
    after = book(chapter=47, chapter_end=55)
    case = bookcase(series(), [*v6, inside, before, after])
    vol = next(i for i in case["items"] if i["kind"] == "volume")
    assert inside in vol["books"] and before not in vol["books"] and after not in vol["books"]
    assert case["items"][-1]["books"] == [before, after]


def test_also_is_in_reading_order():
    whole, c33, c34, c35 = book(volume=5), book(volume=5, chapter=33), book(chapter=34), book(volume=5, chapter=35)
    vol = bookcase(series(), [whole, c33, c34, c35])["items"][-1]
    assert vol["books"] == [whole] and vol["also"] == [c33, c34, c35]


def test_as_json_gives_ids():
    whole, inside = book(volume=1), book(volume=1, chapter=2)
    out = as_json(bookcase(series(), [whole, inside]))
    assert out["items"][0]["books"] == [whole.id] and out["items"][0]["also"] == [inside.id]


def test_the_series_page_has_the_shelf_next_to_grid_and_list():
    root = Path(__file__).parent.parent / "app"
    page = (root / "plugins/builtin/series_page/templates/views/series.html").read_text(encoding="utf-8")
    for view in ("grid", "list", "shelf"):
        assert f"setBookView('{view}')" in page
    assert ':style="caseStyle"' in page and "shelfItems" in page and "bookcaseError" in page
    assert '@import url("bookcase.css");' in (root / "web/static/css/main.css").read_text(encoding="utf-8")


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_whole_books_fit_in_the_bookcase():
    """The sizes on a phone, and the sample books of the Settings preview at any width (#577)."""
    here = Path(__file__).parent
    script, js = here / "bookcase_fit.js", here.parent / "app/web/static/js/bookcase.js"
    r = subprocess.run(["node", str(script), str(js)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr


def test_spine_of_picks_the_books_choice_then_the_series():
    from app.bookcase import spine_of

    s = Series(id=7, spine_from=None)
    b = Book(id=3, mtime=12.5, spine_from=None, spine_picture=None)
    assert spine_of(s, b, 99) == {
        "from": "volume",
        "chosen": None,
        "cover": "/api/books/3/thumbnail?v=12",
        "picture": None,
        "ratio": None,
    }
    s.spine_from = "series"
    assert spine_of(s, b, 99)["cover"] == "/api/series/7/poster?size=sm&v=99"
    b.spine_from = "volume"  # the book says otherwise
    assert spine_of(s, b, 99)["from"] == "volume" and spine_of(s, b, 99)["chosen"] == "volume"
    b.spine_picture = {"ratio": 0.12, "v": 5}
    assert spine_of(s, b)["picture"] == "/api/books/3/spine?v=5" and spine_of(s, b)["ratio"] == 0.12


def test_front_of_is_chosen_apart_from_the_spine():
    """The book's front (#351 step 3): its own choices, whatever the spine's are."""
    from app.bookcase import front_of

    s = Series(id=7, spine_from="series", cover_from=None)
    b = Book(
        id=3, mtime=12.5, spine_from="series", spine_picture={"ratio": 0.1, "v": 1}, cover_from=None, cover_picture=None
    )
    assert front_of(s, b, 99) == {
        "from": "volume",
        "chosen": None,
        "cover": "/api/books/3/thumbnail?v=12",
        "picture": None,
    }
    s.cover_from = "series"
    assert front_of(s, b, 99)["cover"] == "/api/series/7/poster?size=sm&v=99"
    b.cover_from = "volume"  # the book says otherwise
    assert front_of(s, b, 99)["from"] == "volume" and front_of(s, b, 99)["chosen"] == "volume"
    b.cover_picture = {"ratio": 0.7, "v": 5}
    assert front_of(s, b)["picture"] == "/api/books/3/cover?v=5"


def test_cover_pictures_api(client):
    from tests.conftest import png

    sid = next(
        s["id"]
        for s in client.get("/api/series", params={"limit": 200}).json()["items"]
        if s["title"] == "Hana to Akuma"
    )
    case = lambda: client.get(f"/api/series/{sid}/bookcase").json()
    first = case()["items"][0]
    book = first["books"][0]
    assert case()["cover_from"] == "volume" and first["front"]["from"] == "volume"
    assert first["front"]["cover"].startswith(f"/api/books/{book}/thumbnail")
    try:
        # the series' fronts from its poster, the spines untouched; then one book back to its own cover
        assert client.patch(f"/api/series/{sid}/bookcase", json={"cover_from": "series"}).status_code == 200
        assert case()["cover_from"] == "series" and case()["spine_from"] == "volume"
        assert case()["items"][0]["front"]["cover"].startswith(f"/api/series/{sid}/poster")
        assert case()["items"][0]["spine"]["from"] == "volume"
        assert client.patch(f"/api/books/{book}/cover", json={"cover_from": "volume"}).status_code == 200
        assert case()["items"][0]["front"] | {"cover": ""} == {
            "from": "volume",
            "chosen": "volume",
            "cover": "",
            "picture": None,
        }
        assert client.patch(f"/api/series/{sid}/bookcase", json={"cover_from": "sideways"}).status_code == 422

        # its own picture: upright, re-encoded, kept apart from a spine picture; a strip is refused
        assert client.get(f"/api/books/{book}/cover").status_code == 404
        r = client.post(
            f"/api/books/{book}/cover", files={"file": ("c.png", png((30, 200, 30), (420, 600)), "image/png")}
        )
        assert r.status_code == 200, r.text
        front = case()["items"][0]["front"]
        assert front["picture"].startswith(f"/api/books/{book}/cover?v=")
        got = client.get(front["picture"])
        assert got.status_code == 200 and got.headers["content-type"] == "image/webp"
        assert case()["items"][0]["spine"]["picture"] is None
        from app import config

        assert (config.COVERS_DIR / f"cover-{book}.webp").is_file() and not list(config.COVERS_DIR.glob("cover-*.tmp"))
        strip = client.post(
            f"/api/books/{book}/cover", files={"file": ("s.png", png((1, 2, 3), (60, 600)), "image/png")}
        )
        assert strip.status_code == 400 and "cover" in strip.json()["detail"]
        wide = client.post(
            f"/api/books/{book}/cover", files={"file": ("w.png", png((1, 2, 3), (900, 300)), "image/png")}
        )
        assert wide.status_code == 400
        assert client.delete(f"/api/books/{book}/cover").status_code == 200
        assert client.get(f"/api/books/{book}/cover").status_code == 404
        assert case()["items"][0]["front"]["picture"] is None
    finally:
        client.patch(f"/api/series/{sid}/bookcase", json={"cover_from": "volume"})
        client.patch(f"/api/books/{book}/cover", json={"cover_from": None})
        client.delete(f"/api/books/{book}/cover")


def test_a_books_pictures_go_with_it(tmp_path, monkeypatch):
    """Both of a book's own pictures, spine and cover, go when the book does."""
    from app import config, spines

    monkeypatch.setattr(config, "COVERS_DIR", tmp_path)
    for kind in ("spine", "cover"):
        spines.path_of(5, kind).write_bytes(b"x")
    spines.remove_spine_files([5])
    assert not list(tmp_path.iterdir())


def test_spine_pictures_api(client):
    from tests.conftest import png

    sid = next(
        s["id"]
        for s in client.get("/api/series", params={"limit": 200}).json()["items"]
        if s["title"] == "Hana to Akuma"
    )
    case = lambda: client.get(f"/api/series/{sid}/bookcase").json()
    first = case()["items"][0]
    book = first["books"][0]
    assert case()["spine_from"] == "volume" and first["spine"]["from"] == "volume"
    assert first["spine"]["cover"].startswith(f"/api/books/{book}/thumbnail")
    try:
        # the series' spines from its poster, then one book back to its own cover
        assert client.patch(f"/api/series/{sid}/bookcase", json={"spine_from": "series"}).status_code == 200
        assert case()["spine_from"] == "series"
        assert case()["items"][0]["spine"]["cover"].startswith(f"/api/series/{sid}/poster")
        assert client.patch(f"/api/books/{book}/spine", json={"spine_from": "volume"}).status_code == 200
        assert case()["items"][0]["spine"] | {"cover": ""} == {
            "from": "volume",
            "chosen": "volume",
            "cover": "",
            "picture": None,
            "ratio": None,
        }
        assert client.patch(f"/api/series/{sid}/bookcase", json={"spine_from": "sideways"}).status_code == 422

        # its own picture: tall and narrow, re-encoded; a cover-shaped one is refused
        assert client.get(f"/api/books/{book}/spine").status_code == 404
        r = client.post(
            f"/api/books/{book}/spine", files={"file": ("s.png", png((200, 30, 30), (60, 600)), "image/png")}
        )
        assert r.status_code == 200, r.text
        spine = case()["items"][0]["spine"]
        assert spine["ratio"] == 0.1 and spine["picture"].startswith(f"/api/books/{book}/spine?v=")
        got = client.get(spine["picture"])
        assert got.status_code == 200 and got.headers["content-type"] == "image/webp"
        # another one at once gets another version (the picture is cached for a year), leaves no temp file
        again = client.post(
            f"/api/books/{book}/spine", files={"file": ("s.png", png((9, 9, 9), (60, 600)), "image/png")}
        )
        assert again.json()["spine_picture"]["v"] > int(spine["picture"].rsplit("=", 1)[1])
        from app import config

        assert not list(config.COVERS_DIR.glob("spine-*.tmp"))
        wide = client.post(f"/api/books/{book}/spine", files={"file": ("c.png", png((1, 2, 3)), "image/png")})
        assert wide.status_code == 400 and "spine" in wide.json()["detail"]
        # wider than the shelf draws a spine (70 px on 196): refused, not squashed
        squat = client.post(
            f"/api/books/{book}/spine", files={"file": ("q.png", png((1, 2, 3), (90, 200)), "image/png")}
        )
        assert squat.status_code == 400
        junk = client.post(f"/api/books/{book}/spine", files={"file": ("x.png", b"not an image", "image/png")})
        assert junk.status_code == 400
        assert client.delete(f"/api/books/{book}/spine").status_code == 200
        assert client.get(f"/api/books/{book}/spine").status_code == 404
        assert case()["items"][0]["spine"]["picture"] is None
    finally:
        client.patch(f"/api/series/{sid}/bookcase", json={"spine_from": "volume"})
        client.patch(f"/api/books/{book}/spine", json={"spine_from": None})
        client.delete(f"/api/books/{book}/spine")


def test_api(client):
    sid = next(
        s["id"]
        for s in client.get("/api/series", params={"limit": 200}).json()["items"]
        if s["title"] == "Hana to Akuma"
    )
    books = {b["id"]: b for b in client.get(f"/api/series/{sid}/books").json()}
    r = client.get(f"/api/series/{sid}/bookcase")
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    # (then Hana_to_Akuma_Omake, a file without numbers, unless an earlier test hid it)
    assert [i["kind"] for i in items][:2] == ["volume", "loose"]
    v1 = items[0]
    assert v1["number"] == 1 and v1["source"] == "chapters" and v1["chapters"] == [1, 3]
    assert [books[i]["chapter"] for i in v1["books"]] == [1, 3]  # the older revision of ch 3 is hidden
    assert v1["pages"] == sum(books[i]["page_count"] for i in v1["books"])
    assert 52 in [books[i]["chapter"] for i in items[1]["books"]]  # other tests may add chapters here
    assert client.get("/api/series/999999/bookcase").status_code == 404
