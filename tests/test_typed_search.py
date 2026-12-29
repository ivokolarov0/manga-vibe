"""Filters typed into the search box: tag:isekai -tag:harem year:>2015 (library_query/typed.py)."""

import json
import shutil
import subprocess
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.db import SessionLocal
from app.models import Book, Series, SeriesTag, Tag
from app.plugins.builtin.library_query.typed import ALIASES, FIELDS, MAX_VALUES, Typed, Value, split

SUGGEST = Path(__file__).parent.parent / "app" / "web" / "static" / "js" / "suggest.js"

NOW = datetime.now(UTC).replace(tzinfo=None)
FAR = "typed-search"  # their folders, to tell them from the test library's

SERIES = {
    "saga": {
        "title_english": "Dragon Saga",
        "title_native": "竜の物語",
        "synonyms": ["Tale of the Wyrm", "ドラゴン"],
        "authors": [{"name": "Mori Hana", "role": "Story & Art"}, {"name": "Tom Inker", "role": "Touch-up Art"}],
        "start_year": 2018,
        "average_score": 85,
        "chapters_total": 40,
        "volumes_total": 5,
        "publication_status": "FINISHED",
        "content_rating": "safe",
        "added_at": NOW - timedelta(days=3),
        "tags": ["Isekai", "Slice of Life", "Action"],
        "pages": [100, 60],
    },
    "love": {
        "title_english": "Re:Dragon 100%",
        "authors": [{"name": "Mori Hanae", "role": "Story"}, {"name": "Ito Rin", "role": "Art, Translator"}],
        "start_year": 2010,
        "average_score": 60,
        "publication_status": "RELEASING",
        "country_of_origin": "KR",
        "content_rating": "mature",
        "added_at": NOW - timedelta(days=40),
        "tags": ["Boys' Love", "Isekai", "Male Harem"],
        "pages": [20],
    },
    "bare": {
        "title_english": None,
        "authors": [{"name": "Tom Inker", "role": "Art (vol 1-3)"}, {"name": " Kai Norole ", "role": ""}],
        "added_at": datetime(2020, 5, 10, 22, 30),
        "tags": ["Love"],
        "pages": [],
    },
}


@pytest.fixture(scope="module")
def ids(client):
    """{name: id} of three series with metadata, gone again after the tests."""
    made = {}
    with SessionLocal() as db:
        library = db.query(Series.library_id).limit(1).scalar()
        tags, new_tags = {}, []
        for name in {n for s in SERIES.values() for n in map(str.lower, s["tags"])}:
            tags[name] = db.query(Tag).filter_by(name=name).one_or_none()
            if tags[name] is None:
                tags[name] = Tag(name=name, kind="genre" if name == "action" else "tag")
                db.add(tags[name])
                new_tags.append(name)
        db.flush()
        for key, spec in SERIES.items():
            fields = {k: v for k, v in spec.items() if k not in ("tags", "pages")}
            folder = f"{FAR} {key}"
            s = Series(library_id=library, folder_path=folder, folder_name=folder, sort_title=folder, **fields)
            db.add(s)
            db.flush()
            db.add_all([SeriesTag(series_id=s.id, tag_id=tags[n.lower()].id) for n in spec["tags"]])
            for i, pages in enumerate(spec["pages"]):
                name = f"{key} v0{i}.zip"
                path = f"{folder}/{name}"
                db.add(Book(series_id=s.id, path=path, file_name=name, format="zip", page_count=pages))
            made[key] = s.id
        db.commit()
    assert client.patch(f"/api/series/{made['saga']}", json={"favorite": True}).status_code == 200
    yield made
    with SessionLocal() as db:
        for sid in made.values():
            db.delete(db.get_one(Series, sid))
        db.flush()
        for name in new_tags:
            db.delete(db.query(Tag).filter_by(name=name).one())
        db.commit()


def search(client, ids, q, **params):
    """Which of the three the search finds."""
    r = client.get("/api/series", params={"q": q, "ids_only": "true", **params})
    assert r.status_code == 200, r.text
    return {key for key, sid in ids.items() if sid in r.json()["ids"]}


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        # plain words, as before
        ("dragon", {"saga", "love"}),
        ("mori", {"saga", "love"}),
        ("Re:Dragon", {"love"}),
        # titles
        ("title:dragon", {"saga", "love"}),
        ("title:mori", set()),
        ("title:wyrm", {"saga"}),
        ("title:ドラゴン", {"saga"}),
        ('title:"dragon saga"', {"saga"}),
        ('title:"dragon s"', {"saga"}),  # part of a title, also in quotes
        ('title:"Re:Dragon"', {"love"}),
        ("title:100%", {"love"}),
        ("title:d%n", set()),  # not a wildcard
        ("title:typed-search", {"bare"}),  # the folder's name is a title only when it's the one shown
        ("jtitle:竜", {"saga"}),
        ("jtitle:dragon", set()),
        # files and folders, whatever title the series was matched to
        ("file:v01.zip", {"saga"}),
        ('filename:"OVE v00"', {"love"}),  # part of a name, also in quotes
        ("file:typed-search", {"saga", "love", "bare"}),  # the folder
        ("file:typed-search -file:v00.zip", {"bare"}),
        ('file:"typed-search love/love"', set()),  # one name, not the path
        ("file:dragon", set()),
        ("file:%.zip", set()),  # not a wildcard
        # tags and genres
        ("tag:isekai", {"saga", "love"}),
        ("TAG:ISEK", {"saga", "love"}),
        ('tag:"slice of life"', {"saga"}),
        ("tag:“slice of life”", {"saga"}),
        ("tag:love", {"love", "bare"}),
        ('tag:"love"', {"bare"}),
        ('tag:"lov', {"love", "bare"}),  # still being typed
        ("tag:action", {"saga"}),
        ("genre:action", {"saga"}),
        ("category:action", {"saga"}),
        ("genre:isekai", set()),
        # people
        ("author:mori", {"saga", "love"}),
        ('author:"mori hana"', {"saga"}),
        ("artist:mori", {"saga"}),
        ("artist:ito", {"love"}),
        ("artist:tom", {"bare"}),  # a note in the role there; other staff in "saga"
        ("author:tom", {"bare"}),
        ('author:"Kai Norole"', {"bare"}),
        ("artist:kai", set()),
        # options
        ("pub:finished", {"saga"}),
        ("pub:rel", {"love"}),
        ("format:manhwa", {"love"}),
        ("rating:safe", {"saga"}),
        ("rating:unrated", {"bare"}),
        ("rating:safe,unrated", {"saga", "bare"}),
        ("status:unread", {"saga", "love", "bare"}),
        ("status:completed", set()),
        ("fav:yes", {"saga"}),
        ("fav:no", {"love", "bare"}),
        # numbers
        ("year:2018", {"saga"}),
        ("year:>2010", {"saga"}),
        ("year:>=2010", {"saga", "love"}),
        ("year:≥2010", {"saga", "love"}),
        ("year:<2018", {"love"}),
        ("year:<=2018", {"saga", "love"}),
        ("year:2009-2012", {"love"}),
        ("year:2009..2012,2018", {"saga", "love"}),
        ("score:>80", {"saga"}),
        ("chapters:<50", {"saga"}),
        ("volumes:5", {"saga"}),
        ("pages:160", {"saga"}),
        ("pages:<50", {"love"}),
        # when it was added
        ("added:7d", {"saga"}),
        ("added:<2w", {"saga"}),
        ("added:>1m", {"love", "bare"}),
        ("added:2020-05-10", {"bare"}),
        ("added:<2020-05-10", set()),
        ("added:<=2020-05-10", {"bare"}),
        ("added:>2020-05-10", {"saga", "love"}),
        # combined
        ("tag:isekai tag:action", {"saga"}),
        ("tag:action,harem", {"saga", "love"}),
        ("tag:isekai -tag:harem", {"saga"}),
        ("-tag:harem,action", {"bare"}),
        ("-year:>2015", {"love", "bare"}),  # no year isn't after 2015
        ("tag:isekai saga year:>2000", {"saga"}),
        ("dragon tag:isekai saga", {"saga"}),  # the words around a filter are one search: "dragon saga"
        # still being typed, or can't be read
        ("tag:", {"saga", "love", "bare"}),
        ("saga tag:", {"saga"}),
        ("saga year:>", {"saga"}),
        ('tag:"', {"saga", "love", "bare"}),
        ("year:soon", set()),
        ("-year:soon", set()),
        ("status:whatever", set()),
        ("added:2020-13-40", set()),
        ("added:>9999y", set()),
    ],
)
def test_search(client, ids, q, expected):
    assert search(client, ids, q) == expected


def test_a_day_is_the_persons_own(client, ids):
    """22:30 UTC is already the next day in Sofia."""
    assert search(client, ids, "added:2020-05-11", tz="Europe/Sofia") == {"bare"}
    assert search(client, ids, "added:2020-05-11") == set()


def test_together_with_the_filter_window(client, ids):
    assert search(client, ids, "tag:isekai", pub="FINISHED") == {"saga"}


def test_pages_are_those_of_the_books_shown(client, ids):
    with SessionLocal() as db:
        book = db.query(Book).filter_by(series_id=ids["saga"], page_count=60).one()
        book.hidden = True
        db.commit()
        try:
            assert search(client, ids, "pages:100") == {"saga"}
        finally:
            book.hidden = False
            db.commit()


def test_files_hidden_are_found_and_missing_ones_not(client, ids):
    with SessionLocal() as db:
        book = db.query(Book).filter_by(series_id=ids["saga"], page_count=60).one()
        book.hidden = True
        db.commit()
        try:
            assert search(client, ids, "file:v01.zip") == {"saga"}
            book.missing_since = NOW
            db.commit()
            assert search(client, ids, "file:v01.zip") == set()
        finally:
            book.hidden, book.missing_since = False, None
            db.commit()


@pytest.mark.parametrize("kept", ["NFC", "NFD"])  # NFD: as a Mac writes it, an accent apart from its letter
@pytest.mark.parametrize("typed", ["NFC", "NFD"])
@pytest.mark.parametrize("where", ["file", "folder"])
def test_file_names_in_any_alphabet(client, ids, where, kept, typed):
    name = unicodedata.normalize(kept, "Наруто Й Pokémon ドラ")
    with SessionLocal() as db:
        row = db.get_one(Series, ids["saga"])
        column = "folder_name"
        if where == "file":
            row, column = db.query(Book).filter_by(series_id=ids["saga"], page_count=60).one(), "file_name"
        before = getattr(row, column)
        setattr(row, column, name)
        db.commit()
        try:
            for part in ("наруто", "НАРУТО й", "POKÉMON", "ドラ"):
                assert search(client, ids, f'file:"{unicodedata.normalize(typed, part)}"') == {"saga"}, part
        finally:
            setattr(row, column, before)
            db.commit()


@pytest.mark.parametrize("kept", ["NFC", "NFD"])
@pytest.mark.parametrize("column", ["title_english", "title_native", "synonyms", "authors"])
def test_titles_in_any_alphabet(client, ids, column, kept):
    name = unicodedata.normalize(kept, "Наруто [Й] Pokémon* 100%")
    before = {"synonyms": [name], "authors": [{"name": name, "role": "Story"}]}.get(column, name)
    with SessionLocal() as db:
        row = db.get_one(Series, ids["saga"])
        value, before = before, getattr(row, column)
        setattr(row, column, value)
        db.commit()
        try:
            for part in ("наруто", "НАРУТО [й]", "POKÉMON* 1", "É", "100%"):
                expected = {"saga", "love"} if part == "100%" else {"saga"}  # "Re:Dragon 100%"
                assert search(client, ids, part) == expected, part
                if column != "authors":
                    assert search(client, ids, f'title:"{part}"') == expected, part
            if column == "title_native":
                assert search(client, ids, "jtitle:НАРУТО") == {"saga"}
            for part in ("н*о", "нар?то", "[н]аруто", "н%о", "П"):  # not wildcards
                assert search(client, ids, part) == set(), part
        finally:
            setattr(row, column, before)
            db.commit()


@pytest.mark.parametrize(
    ("kept", "typed"),
    [
        ("\ufa19田", "\ufa19田"),  # a character Unicode has twice: as it is, and the usual one for it
        ("\ufa19田", "\u795e田"),
        ("\u795e田", "\ufa19田"),
        ("e\u0301t\u00e9", "e\u0301t\u00e9"),  # both ways to write é in one name
        ("οδος", "ΟΔΟΣ"),  # ς only ends a word
        ("ΟΔΟΣ", "οδος"),
        ("οδος", "οδοσ"),
        ("STRASSE", "straße"),
        ("Straße", "strasse"),
        ("Straße", "STRASSE"),
        ("Straẞe", "straße"),
    ],
)
def test_letters_written_in_more_ways(client, ids, kept, typed):
    with SessionLocal() as db:
        book = db.query(Book).filter_by(series_id=ids["saga"], page_count=60).one()
        row = db.get_one(Series, ids["saga"])
        before = book.file_name, row.title_native
        book.file_name, row.title_native = f"{kept} v01.cbz", f"{kept} 1"
        db.commit()
        try:
            for q in (f"file:{typed}", f"title:{typed}", f"jtitle:{typed}", typed):
                assert search(client, ids, q) == {"saga"}, q
        finally:
            book.file_name, row.title_native = before
            db.commit()


@pytest.mark.parametrize("kept", ["NFC", "NFD"])
@pytest.mark.parametrize("typed", ["NFC", "NFD"])
def test_names_with_accents(client, ids, kept, typed):
    name, asked = unicodedata.normalize(kept, "josé niño"), unicodedata.normalize(typed, "JOSÉ NIÑO")
    with SessionLocal() as db:
        row = db.get_one(Series, ids["saga"])
        before = row.authors
        row.authors = [{"name": name, "role": "Story & Art"}]
        tag = Tag(name=name, kind="genre")
        db.add(tag)
        db.flush()
        link = SeriesTag(series_id=row.id, tag_id=tag.id)
        db.add(link)
        db.commit()
        try:
            for field in ("author", "artist", "tag", "genre"):
                assert search(client, ids, f"{field}:{asked.split()[0]}") == {"saga"}, field
                assert search(client, ids, f'{field}:"{asked}"') == {"saga"}, field
                assert search(client, ids, f'{field}:"{asked.split()[0]}"') == set(), field  # not the whole name
        finally:
            row.authors = before
            db.delete(link)
            db.flush()
            db.delete(tag)
            db.commit()


def test_nothing_found(client, ids):
    for cursor in (0, 60):
        r = client.get("/api/series", params={"q": "file:no-such-file", "cursor": cursor})
        assert r.json() == {"items": [], "next_cursor": None, "total": 0}


def test_sqlite_compares_by_itself(client, ids):
    """No Python function called for each row: that took 6 seconds on the owner's server."""
    from sqlalchemy import event

    from app import db

    sent = []
    note = lambda conn, cursor, statement, *_: sent.append(statement.lower())
    event.listen(db.get_engine(), "before_cursor_execute", note)
    try:
        search(client, ids, "file:наруто title:наруто наруто")
    finally:
        event.remove(db.get_engine(), "before_cursor_execute", note)
    asked = next(s for s in sent if "book.file_name" in s)
    assert " glob " in asked and "fold(" not in asked


@pytest.mark.parametrize("title", ["Re:Zero", "Artist: A Story", "mytag:x", "  two  spaces ", "Title : x", ""])
def test_a_search_without_filters_stays_as_it_is(title):
    assert split(title) == ([], title)


def test_split():
    assert split('one -tag:"a, b",c piece') == (
        [Typed("tag", [Value("a, b", True), Value("c")], exclude=True)],
        "one piece",
    )


def test_too_many_filters_are_refused(client):
    many = "tag:" + ",".join(["x"] * MAX_VALUES)
    assert client.get("/api/series", params={"q": many}).status_code == 200
    assert client.get("/api/series", params={"q": many + ",x"}).status_code == 422


# --- the plugin's Search box setting ---


@pytest.fixture
def search_box(client):
    """Sets how the search box works; back to the default after the test."""

    def pick(value):
        r = client.put("/api/plugins/library-query/settings", json={"search": value})
        assert r.status_code == 200, r.text

    yield pick
    pick("")


def test_without_suggestions(client, ids, search_box):
    search_box("typed")
    filters = client.get("/api/library/schema").json()["filters"]
    assert not any("typed" in f for f in filters)
    assert search(client, ids, "tag:isekai") == {"saga", "love"}


def test_plain_search(client, ids, search_box):
    search_box("plain")
    assert not any("typed" in f for f in client.get("/api/library/schema").json()["filters"])
    assert search(client, ids, "tag:isekai") == set()  # words like any other
    assert search(client, ids, "dragon") == {"saga", "love"}
    assert search(client, ids, "Re:Dragon") == {"love"}
    assert search(client, ids, "dragon", genre="Isekai", pub="FINISHED") == {"saga"}  # the Filter window still works
    search_box("suggest")
    assert suggested(client) and search(client, ids, "tag:isekai") == {"saga", "love"}


# --- the suggestions ---


def suggested(client):
    filters = client.get("/api/library/schema").json()["filters"]
    return next(f["typed"] for f in filters if f["kind"] == "text")


def test_every_filter_is_suggested(client, ids):
    fields = suggested(client)
    assert {f["word"] for f in fields} == set(FIELDS) and len(fields) == len(FIELDS)
    assert {a: f["word"] for f in fields for a in f["aliases"]} == ALIASES
    everything = set(ids)
    for f in fields:
        assert f["label"]
        for example in f.get("examples", []):  # each one is read: also "not" finds something else than all
            q = f"{f['word']}:{example}"
            assert not search(client, ids, q) & search(client, ids, f"-{q}"), q
            assert search(client, ids, q) | search(client, ids, f"-{q}") == everything, q
        for value, _ in f.get("options", []):
            q = f"{f['word']}:{value}"
            assert search(client, ids, q) | search(client, ids, f"-{q}") == everything, q


def test_a_name_finds_as_many_as_its_suggestion_says(client, ids):
    for f in suggested(client):
        if "source" not in f:
            continue
        names = [n for n in client.get(f["source"]).json() if f.get("only") in (None, n.get("kind"))]
        assert names, f["word"]
        for n in names:
            found = client.get("/api/series", params={"q": f'{f["word"]}:"{n["name"]}"', "ids_only": "true"})
            assert len(found.json()["ids"]) == n["count"], (f["word"], n["name"])


def test_artists(client, ids):
    drew = {a["name"] for a in client.get("/api/authors", params={"art": True}).json()}
    assert {"mori hana", "ito rin", "tom inker"} <= drew and not {"mori hanae", "kai norole"} & drew


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_what_is_suggested(client, tmp_path):
    fields = tmp_path / "typed.json"
    fields.write_text(json.dumps(suggested(client)), encoding="utf-8")
    script = Path(__file__).with_name("search_suggest.js")
    cmd = ["node", str(script), str(SUGGEST), str(fields)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
