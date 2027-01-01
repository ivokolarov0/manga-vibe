"""What the series cards show (Settings → Display → Series cards, issue #607): the settings, what the cards are sent
for the line under the title, and what app.js and the built-in card make of them."""

import json
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path

import pytest
from sqlalchemy import event, text

from app.api.cards import library_cards
from app.api.common import load_states, page_counts, series_card, series_counts
from app.api.system import DEFAULT_SETTINGS, PERSONAL_SETTINGS
from app.db import MIGRATIONS, SessionLocal, refresh_stats
from app.models import Book, Series
from app.plugins import API_VERSION
from app.scanner.archives import TEXT_BOOK
from tests.conftest import found

ROOT = Path(__file__).resolve().parent.parent
APP_JS = ROOT / "app" / "web" / "static" / "js" / "app.js"
DEFAULTS = {
    "card_title": True,
    "card_line": "status",
    "card_pages": True,
    "card_unread": True,
    "card_progress": True,
    "card_marks": True,
    "card_favorite": True,
    "card_incomplete": True,
}


def test_everything_shows_by_default_and_is_each_persons_own(client):
    assert {k: v for k, v in DEFAULT_SETTINGS.items() if k in DEFAULTS} == DEFAULTS
    assert set(DEFAULTS) <= PERSONAL_SETTINGS
    try:
        new = {**dict.fromkeys(DEFAULTS, False), "card_line": "author"}
        got = client.put("/api/settings", json=new).json()
        assert {k: got[k] for k in DEFAULTS} == new
        assert client.put("/api/settings", json={"card_line": "genre"}).status_code == 400
    finally:
        client.put("/api/settings", json=DEFAULTS)


@pytest.fixture
def described(client):
    """A series with an author, a year and a score, put back afterwards."""
    with SessionLocal() as db:
        s = db.query(Series).filter(Series.missing_since.is_(None)).order_by(Series.id).first()
        assert s is not None
        sid, before = s.id, (s.authors, s.start_year, s.average_score)
        s.authors = [
            {"name": "Ana", "role": "Story"},
            {"name": "Lou", "role": "Translator"},
            {"name": "Bo", "role": "Art"},
            {"name": "Cy", "role": "Art"},
        ]
        s.start_year, s.average_score = 1999, 87
        db.commit()
    yield sid
    with SessionLocal() as db:
        s = db.get_one(Series, sid)
        s.authors, s.start_year, s.average_score = before
        db.commit()


def test_the_cards_say_the_author_year_and_score(client, described):
    items = client.get("/api/series", params={"limit": 200}).json()["items"]
    card = next(s for s in items if s["id"] == described)
    assert (card["author"], card["start_year"], card["average_score"]) == ("ana, bo", 1999, 87)  # not the translator
    home = client.get("/api/home").json()["sections"]
    cards = [s for row in home if row["id"] in ("added", "updated") for s in row["items"]]
    assert cards and all({"author", "start_year", "average_score"} <= set(s) for s in cards)


def test_the_cards_say_how_many_pages(client):
    """The visible books' pages together, as the series page says; a text book's sections aren't pages."""

    def card() -> dict:
        items = client.get("/api/series", params={"limit": 200}).json()["items"]
        return next(s for s in items if s["id"] == sid)

    with SessionLocal() as db:
        rows = db.query(Book).filter(Book.missing_since.is_(None), Book.hidden.is_(False), Book.page_count > 0)
        sid = next(sid for sid, n in Counter(b.series_id for b in rows).items() if n > 1)
        books = rows.filter(Book.series_id == sid).order_by(Book.id).all()
        first, total = books[0], sum(b.page_count for b in books)
        bid, pages, kind = first.id, first.page_count, first.format
    assert card()["page_count"] == total > pages
    assert client.get(f"/api/series/{sid}").json()["length"]["pages"] == total
    try:
        for hidden, fmt in ((True, kind), (False, TEXT_BOOK)):
            with SessionLocal() as db:
                book = db.get_one(Book, bid)
                book.hidden, book.format = hidden, fmt
                db.commit()
            assert card()["page_count"] == total - pages
    finally:
        with SessionLocal() as db:
            book = db.get_one(Book, bid)
            book.hidden, book.format = False, kind
            db.commit()


def test_the_pages_are_added_up_from_the_index_alone(client):
    """Also in a database from before the index had the format: reading every book's row is slow on a big library."""
    asked = []

    def note(conn, cursor, statement, parameters, *args):
        asked.append((statement, parameters))

    with SessionLocal() as db:
        conn = db.connection()
        conn.execute(text("DROP INDEX ix_book_numbers"))
        conn.execute(text("CREATE INDEX ix_book_numbers ON book (series_id, missing_since, hidden, page_count)"))
        MIGRATIONS[36](conn)
        db.commit()
    refresh_stats()  # as the app does at start, after the migrations
    with SessionLocal() as db:
        event.listen(db.get_bind(), "before_cursor_execute", note)
        try:
            page_counts(db, [1, 2])
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", note)
        [(statement, parameters)] = asked
        plan = db.connection().exec_driver_sql("EXPLAIN QUERY PLAN " + statement, parameters).all()
    assert any("COVERING INDEX ix_book_numbers" in row[3] for row in plan), plan


def test_continue_readings_cards_say_them_too(client, described):
    """They're made from series_card() alone, and a plugin's card may use ui.cardSub(s) there as well."""
    with SessionLocal() as db:
        s = db.get_one(Series, described)
        load_states(db, [s])
        card = series_card(s, series_counts(db, [s.id])[s.id], "english")
    assert (card["author"], card["start_year"], card["average_score"]) == ("ana, bo", 1999, 87)


def test_the_api_version_in_the_docs():
    text = (ROOT / "docs" / "PLUGINS.md").read_text(encoding="utf-8")
    assert found(r"`app\.plugins\.API_VERSION`, (\d+) now", text)[1] == str(API_VERSION)


def test_more_cards_ask_no_more_queries(client):
    """The author, year and score are in the rows already: a big page costs as many queries as a small one."""

    def queries(n: int) -> int:
        asked = []
        with SessionLocal() as db:
            series = db.query(Series).filter(Series.missing_since.is_(None)).order_by(Series.id).limit(n).all()
            assert len(series) == n

            def count(*args):
                asked.append(args)

            engine = db.get_bind()
            event.listen(engine, "before_cursor_execute", count)
            try:
                for s in series:
                    _ = (s.authors, s.start_year, s.average_score)
                assert asked == []
                library_cards(db, series, "english")
            finally:
                event.remove(engine, "before_cursor_execute", count)
        return len(asked)

    assert queries(3) <= queries(2)


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_line_under_the_title(tmp_path):
    js = APP_JS.read_text(encoding="utf-8")
    code = found(r"^const CARD_PARTS = .*?^function cardSub\(.*?^}\n", js, re.S | re.M)[0]
    script = tmp_path / "line.js"
    script.write_text(
        f"""
const settings = {{}}, app = {{}};
const Alpine = {{ store: () => app }}, STATUS_LABELS = {{ completed: "Completed", reading: "Reading" }};
const pct = (n) => n + "%", tn = (one, many, n) => n + " books";
{code}
const s = {{ reading_status: "reading", book_count: 10, unread_count: 7,
  author: "Ana", start_year: 1999, average_score: 87 }};
const bare = {{ reading_status: "completed", author: "", start_year: null, average_score: null }};
const out = {{ all: (app.card = cardShows()) }};
for (const line of ["status", "author", "year", "score", "none"]) {{
  settings.card_line = line;
  app.card = cardShows();
  out[line] = [cardSub(s), cardSub(bare)];
}}
settings.card_title = false;
out.untitled = cardShows();
console.log(JSON.stringify(out));
""",
        encoding="utf-8",
    )
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    parts = dict.fromkeys(["title", "pages", "unread", "progress", "marks", "favorite", "incomplete"], True)
    assert out["all"] == {"line": "status", **parts}  # before the settings are loaded
    assert out["status"] == ["Reading · 3/10", "Completed"]
    assert out["author"] == ["Ana", ""] and out["year"] == ["1999", ""] and out["score"] == ["★ 87%", ""]
    assert out["none"] == ["", ""]
    assert out["untitled"] == {"line": "none", **parts, "title": False}


def test_the_page_has_the_switches_and_the_sample_cards(client):
    page = client.get("/").text
    samples = page.split('x-data="cardSamples()"', 1)[1].split("cards-samples", 1)[0]
    assert 'x-for="s in samples"' in samples and "MangaVibe.ui.cardSub(s)" in samples  # the card view itself
    # a title that's off is still the link's name: hidden by its class, never taken out
    titles = re.findall(r'<div class="card-title"[^>]*x-text="s\.title"[^>]*>', page)
    assert titles and all("off: !MangaVibe.ui.card.title" in x and "x-show" not in x for x in titles)
    settings_js = APP_JS.with_name("settings-parts.js").read_text(encoding="utf-8")
    rows = found(r"^  cards: \[\n.*?^  \],", settings_js, re.S | re.M)[0]
    assert re.findall(r'key: "(\w+)"', rows) == list(DEFAULTS)
    assert rows.count("personal: true") == len(DEFAULTS)
