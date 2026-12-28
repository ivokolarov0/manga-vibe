"""Genres, tags and authors are kept in lower case, so one name isn't two filters."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.db import MIGRATIONS, SessionLocal
from app.metadata.service import set_tags
from app.models import Series, SeriesTag, Tag
from tests.conftest import found

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def sid(client):
    with SessionLocal() as db:
        s = db.query(Series).filter(Series.missing_since.is_(None)).first()
        assert s is not None
        sid, authors, locked = s.id, s.authors, s.locked_fields
        tags = [(x.tag_id, x.rank, x.is_spoiler) for x in db.query(SeriesTag).filter_by(series_id=sid)]
    yield sid
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        s.authors, s.locked_fields = authors, locked
        db.query(SeriesTag).filter_by(series_id=sid).delete()
        db.add_all([SeriesTag(series_id=sid, tag_id=t, rank=r, is_spoiler=sp) for t, r, sp in tags])
        db.commit()


def test_names_are_saved_in_lower_case_and_found_however_written(client, sid):
    people = [{"name": "ÉMILE Zed", "role": "Story & Art"}]
    body = {"genres": ["Case Genre", "case genre"], "tags": ["CASE Tag", "Case Genre"], "authors": people}
    assert client.put(f"/api/series/{sid}/metadata", json=body).status_code == 200
    s = client.get(f"/api/series/{sid}").json()
    assert sorted((x["name"], x["kind"]) for x in s["tags"]) == [("case genre", "genre"), ("case tag", "tag")]
    assert s["authors"] == [{"name": "émile zed", "role": "Story & Art"}]  # the role as given
    with SessionLocal() as db:  # another spelling is the same tag
        set_tags(db, db.get_one(Series, sid), ["CASE GENRE"], [{"name": "case TAG"}])
        db.commit()
        assert db.query(Tag).filter(Tag.name.ilike("case %")).count() == 2

    def ids(**params):
        return [x["id"] for x in client.get("/api/series", params=params).json()["items"]]

    for name in ("Case Genre", "case genre"):
        assert ids(genre=name) == [sid]
        assert sid not in ids(exclude=name)
    assert ids(author="Émile Zed") == [sid]
    assert ids(q='author:"ÉMILE ZED"') == ids(q="author:Émile") == ids(q='tag:"Case Tag"') == [sid]
    assert ids(q="Émile") == ids(q="émile z") == [sid]  # the plain search too


def test_the_plain_search_reads_other_titles_and_odd_authors(client, sid):
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        before = s.synonyms
        s.synonyms, s.authors = ["Zażółć gęślą"], ["Only A Name"]  # a plugin's mistake: not {name, role}
        db.commit()
    try:
        r = client.get("/api/series", params={"q": "zażółć", "ids_only": "true"})
        assert r.status_code == 200 and r.json()["ids"] == [sid]
    finally:
        with SessionLocal() as db:
            s = db.get_one(Series, sid)
            s.synonyms, s.authors = before, []
            db.commit()


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_page_reads_an_older_search_the_same_way(client, tmp_path):
    js = ROOT / "app" / "web" / "static" / "js"
    app_js, plugins_js = ((js / n).read_text(encoding="utf-8") for n in ("app.js", "plugins.js"))
    code = "\n".join(
        [
            found(r"^function deriveLib\(.*?^}\n", app_js, re.S | re.M)[0],
            found(r"^function getList\(.*?^}\n", app_js, re.S | re.M)[0],
            found(r"^function searchQuery\(.*?^}\n", plugins_js, re.S | re.M)[0],
        ]
    )
    schema = client.get("/api/library/schema").json()
    other = {
        "filters": [
            {"kind": "names", "label": "Author", "params": ["author"]},
            {"kind": "choice", "label": "Genre", "params": ["genre"], "options": [["A", "A"], ["B", "B"]]},
        ],
        "params": ["author", "genre"],
    }
    script = tmp_path / "query.js"
    script.write_text(
        f"""
const t = (s) => s;
let now;
const lib = () => now;
{code}
const q = (s) => new URLSearchParams(s), out = {{}};
now = deriveLib({json.dumps(schema)});
out.saved = searchQuery(q("genre=Isekai&genre=isekai&author=Hana+Mori&q=Dragon"));
out.genres = getList(q("genre=Isekai&genre=isekai&genre=Magic"), "genre");
now = deriveLib({json.dumps(other)});
out.author = getList(q("author=Hana+Mori"), "author");
out.choice = getList(q("genre=A,B"), "genre");
console.log(JSON.stringify(out));
""",
        encoding="utf-8",
    )
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {
        "saved": "author=hana%20mori&genre=isekai&q=Dragon",
        "genres": ["isekai", "magic"],
        "author": ["Hana Mori"],  # another plugin's names, as it has them
        "choice": ["A", "B"],
    }


def test_the_migration_puts_the_same_names_together():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE tag (id INTEGER PRIMARY KEY, name VARCHAR UNIQUE, kind VARCHAR)"))
        conn.execute(
            text(
                "CREATE TABLE series_tag (series_id INTEGER, tag_id INTEGER, rank INTEGER, is_spoiler BOOLEAN, "
                "PRIMARY KEY (series_id, tag_id))"
            )
        )
        conn.execute(text("CREATE TABLE series (id INTEGER PRIMARY KEY, authors JSON)"))
        conn.execute(
            text(
                "INSERT INTO tag VALUES (1, 'Isekai', 'tag'), (2, 'isekai', 'genre'), (3, 'ISEKAI', 'tag'), "
                "(4, 'Magic', 'tag'), (5, 'Mine', 'genre'), (6, 'mine', 'custom'), "
                "(7, 'Both', 'custom'), (8, 'both', 'tag')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO series_tag VALUES (1, 1, NULL, 0), (1, 2, 80, 1), (2, 2, 5, 0), (3, 3, NULL, 0), "
                "(3, 4, NULL, 0), (4, 6, NULL, 0), (1, 7, NULL, 0), (2, 8, NULL, 0)"
            )
        )
        people = json.dumps([{"name": "Émile ZED", "role": "Art"}, "A Name", {"role": "Art"}])  # two are mistakes
        conn.execute(text("INSERT INTO series VALUES (1, :p), (2, '[]'), (3, NULL), (4, 'null')"), {"p": people})
        for _ in range(2):  # again changes nothing
            MIGRATIONS[34](conn)
            assert conn.execute(text("SELECT * FROM tag ORDER BY id")).all() == [
                (1, "isekai", "genre"),
                (4, "magic", "tag"),
                (5, "mine", "custom"),  # the site's had no series
                (7, "both", "tag"),  # the site's had: a refresh can take it off
            ]
            links = conn.execute(text("SELECT * FROM series_tag ORDER BY series_id, tag_id")).all()
            assert links == [
                (1, 1, 80, 1),  # had both: the rank and the spoiler mark of the one that goes
                (1, 7, None, 0),
                (2, 1, 5, 0),
                (2, 7, None, 0),
                (3, 1, None, 0),
                (3, 4, None, 0),
                (4, 5, None, 0),
            ]
            authors = [json.loads(a) for (a,) in conn.execute(text("SELECT authors FROM series WHERE id < 3"))]
            assert authors == [[{"name": "émile zed", "role": "Art"}, "A Name", {"role": "Art"}], []]
