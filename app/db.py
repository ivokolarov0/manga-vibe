"""SQLite engine, sessions, first-start setup and small hand-written migrations."""

import json
import logging
import sys
import unicodedata
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.orm import Session, SessionTransaction, sessionmaker

from app import config
from app.models import BOOK_NUMBERS_COLUMNS, Base, Setting, lower_names

log = logging.getLogger("mangavibe")

engine: Engine | None = None
SessionLocal = sessionmaker(expire_on_commit=False)
# how much of the database file the connections read through shared memory (PRAGMA mmap_size, #533): a big
# library's database; past it SQLite reads as before. Address space only (what isn't read isn't loaded)
MMAP_SIZE = 256 * 1024 * 1024

# Each entry runs once, in order. Add new ones at the end, never edit old ones.
# Example: lambda conn: conn.execute(text("ALTER TABLE series ADD COLUMN foo TEXT"))
MIGRATIONS = [
    # 1: metadata matching (phase 2)
    lambda conn: [
        conn.execute(text(f"ALTER TABLE series ADD COLUMN {c}"))
        for c in ("match_candidates JSON", "metadata_source JSON", "banner_url VARCHAR")
    ],
    # 2: manual chapter ranges per file
    lambda conn: conn.execute(text("ALTER TABLE book ADD COLUMN override_chapter_end FLOAT")),
    # 3: a reading direction per library folder, for its series that aren't matched
    lambda conn: conn.execute(text("ALTER TABLE library ADD COLUMN reader_mode VARCHAR")),
    # 4: no more right to left: every paged series reads like a digital comic (next page on the right)
    lambda conn: [
        conn.execute(text(q))
        for q in (
            "UPDATE series SET reader_mode='paged' WHERE reader_mode IN ('rtl', 'ltr')",
            "UPDATE library SET reader_mode='paged' WHERE reader_mode IN ('rtl', 'ltr')",
            "UPDATE setting SET value='\"paged\"' WHERE key='reader_mode' AND value IN ('\"rtl\"', '\"ltr\"')",
            "DELETE FROM setting WHERE key='reader_tap_invert'",
        )
    ],
    # 5: indexes for big libraries (see Book and Progress in app/models.py)
    lambda conn: [
        conn.execute(text(q))
        for q in (
            f"CREATE INDEX IF NOT EXISTS ix_book_numbers ON book ({', '.join(BOOK_NUMBERS_COLUMNS)})",
            "CREATE INDEX IF NOT EXISTS ix_book_error ON book (series_id) WHERE error IS NOT NULL",
            "CREATE INDEX IF NOT EXISTS ix_book_duplicate ON book (series_id) WHERE duplicate_flag IS 1",
            "CREATE INDEX IF NOT EXISTS ix_progress_book_state ON progress (book_id, completed, page)",
        )
    ],
    # 6: the books' numbering stored per series (filled in by fill_numbering() at start)
    lambda conn: conn.execute(text("ALTER TABLE series ADD COLUMN numbering JSON")),
    # 7: a collection marked complete by hand (omnibus editions)
    lambda conn: conn.execute(text("ALTER TABLE series ADD COLUMN collection_complete BOOLEAN DEFAULT 0")),
    # 8: editions (omnibus, kanzenban...): the list from MangaUpdates, the owner's pick, and the
    # pages per file in the numbering (cleared so fill_numbering() works it out again)
    lambda conn: [
        conn.execute(text(q))
        for q in (
            "ALTER TABLE series ADD COLUMN editions JSON",
            "ALTER TABLE series ADD COLUMN edition_volumes INTEGER",
            "UPDATE series SET numbering = NULL",
            "DROP INDEX IF EXISTS ix_book_numbers",
            f"CREATE INDEX ix_book_numbers ON book ({', '.join(BOOK_NUMBERS_COLUMNS)})",
        )
    ],
    # 9: chapter titles no longer make a file an extra ("Chapter 333 - Something Special"):
    # the next scan reads the files marked extra again
    lambda conn: conn.execute(text("UPDATE book SET mtime = -1 WHERE extra = 1")),
    # 10: extras are no longer guessed from file names (only the owner marks them): the next scan
    # reads the files that were guessed as extras again, to give them their chapter number
    lambda conn: conn.execute(text("UPDATE book SET mtime = -1 WHERE extra = 1")),
    # 11: extras with a chapter or volume number stay in their place: the next scan sorts the
    # series that have extras again (a sort_index of 0 makes it)
    lambda conn: conn.execute(text("UPDATE book SET sort_index = 0 WHERE COALESCE(override_extra, extra) = 1")),
    # 12: each library folder's path outside Docker, for the series page's "Copy path"
    lambda conn: conn.execute(text("ALTER TABLE library ADD COLUMN host_path VARCHAR")),
    # 13: the numbering marks one-file series (one-shots) for the collection check, so it's worked
    # out again; and the next scan reads the files without a number again: ones read before the
    # parser knew names like "001 Read Online" kept no number, as unchanged files aren't re-read
    lambda conn: [
        conn.execute(text(q))
        for q in (
            "UPDATE series SET numbering = NULL",
            "UPDATE book SET mtime = -1 WHERE volume IS NULL AND chapter IS NULL",
        )
    ],
    # 14: libraries (Manga, Comics...) apart from the folders: the shelf table comes from create_all;
    # each folder gets one, named like it and with its reading mode (shelves.ensure_folder_shelves())
    lambda conn: [
        conn.execute(text(q))
        for q in (
            "ALTER TABLE library ADD COLUMN shelf_id INTEGER REFERENCES shelf(id) ON DELETE SET NULL",
            "ALTER TABLE series ADD COLUMN shelf_id INTEGER REFERENCES shelf(id) ON DELETE SET NULL",
            "CREATE INDEX IF NOT EXISTS ix_series_shelf_id ON series (shelf_id)",
        )
    ],
    # 15: a user's own reading (app/users.py): progress gets a user, and the reading status set by
    # hand, favorite and last read move to series_state (table from create_all). Everything there is
    # now is the owner's (user 1; with accounts, the first admin). progress is rebuilt: SQLite can't
    # drop its one-row-per-book rule otherwise.
    lambda conn: [
        conn.execute(text(q))
        for q in (
            "INSERT INTO series_state (user_id, series_id, reading_status, favorite, last_read_at) "
            "SELECT 1, id, reading_status, COALESCE(favorite, 0), last_read_at FROM series "
            "WHERE reading_status IS NOT NULL OR favorite = 1 OR last_read_at IS NOT NULL",
            "DROP INDEX IF EXISTS ix_series_last_read_at",
            "ALTER TABLE series DROP COLUMN reading_status",
            "ALTER TABLE series DROP COLUMN favorite",
            "ALTER TABLE series DROP COLUMN last_read_at",
            "CREATE TABLE progress_new (id INTEGER NOT NULL PRIMARY KEY, user_id INTEGER NOT NULL DEFAULT 1, "
            "book_id INTEGER NOT NULL REFERENCES book (id) ON DELETE CASCADE, page INTEGER NOT NULL, "
            "completed BOOLEAN NOT NULL, updated_at DATETIME NOT NULL)",
            "INSERT INTO progress_new (id, user_id, book_id, page, completed, updated_at) "
            "SELECT id, 1, book_id, page, completed, updated_at FROM progress",
            "DROP TABLE progress",
            "ALTER TABLE progress_new RENAME TO progress",
            "CREATE UNIQUE INDEX ix_progress_user_book ON progress (user_id, book_id)",
            "CREATE INDEX ix_progress_user_state ON progress (user_id, book_id, completed, page)",
            "CREATE INDEX ix_progress_book_id ON progress (book_id)",
            "CREATE INDEX ix_progress_updated_at ON progress (updated_at)",
        )
    ],
    # 16: books sort by volume, then chapter ("v07 c01" after "v06", not after all volume-only
    # books): the next scan sorts the series that have volume numbers again
    lambda conn: conn.execute(
        text("UPDATE book SET sort_index = 0 WHERE COALESCE(override_volume, volume) IS NOT NULL")
    ),
    # 17: text EPUBs (light novels) are books now, read by a plugin's reader (Plugin API 14): the next
    # scan reads the ones that were listed under "Not supported" again
    lambda conn: conn.execute(text("UPDATE book SET mtime = -1 WHERE error LIKE 'Text EPUB%'")),
    # 18: saved searches belong to the saved-searches job, not to the plugin (Plugin API 22, #209): the
    # owner's saved_searches and each account's user:<id>:saved_searches move to ...jobs:saved-searches
    lambda conn: conn.execute(
        text(
            "UPDATE setting SET key = substr(key, 1, length(key) - length(:old)) || :new "
            "WHERE key = :old OR (key LIKE :each AND key NOT LIKE :done)"
        ),
        {"old": "saved_searches", "new": "jobs:saved-searches", "each": "user:%:saved_searches", "done": "%jobs:%"},
    ),
    # 19: the reading counts per series and user, kept by triggers from now on (READING_COUNT_TRIGGERS);
    # the tables come from create_all, this fills them from what's read so far
    lambda conn: rebuild_reading_counts(conn),
    # 20: when a series last got new books (Home's Recently updated, #291). Until now only updated_at was
    # kept, which books going missing set too: the series it set more than an hour after they were added
    # are taken as updated then
    lambda conn: add_books_added_at(conn),
    # 21: a series' ids on other sites are rows of series_external_id (table from create_all, #332), so a
    # provider can give any site's: the four id columns move there
    lambda conn: move_external_ids(conn),
    # 22: each person's view of a series' books (grid, list or shelf), kept per series instead of per browser
    lambda conn: add_columns(conn, {"series_state": {"book_view": "VARCHAR"}}),
    # 23: the shelf's spine pictures (#337, step 3): the series' and a book's cover choice, a book's own
    lambda conn: add_columns(
        conn, {"series": {"spine_from": "VARCHAR"}, "book": {"spine_from": "VARCHAR", "spine_picture": "JSON"}}
    ),
    # 24: which chapters make up each volume (#337, step 4): the owner's own split, MangaDex's list
    lambda conn: add_columns(conn, {"series": {"volume_split": "JSON", "volume_list": "JSON"}}),
    # 25: the shelf's cover pictures, the books' fronts (#351, step 3): as the spines' (23), apart from them
    lambda conn: add_columns(
        conn, {"series": {"cover_from": "VARCHAR"}, "book": {"cover_from": "VARCHAR", "cover_picture": "JSON"}}
    ),
    # 26: a series' content rating (#404): what its metadata says, worked out for every series now, and the
    # owner's own
    lambda conn: add_content_rating(conn),
    # 27: which device saved a book's place last (#430): another device's place isn't overwritten by an
    # older page from a device that didn't see it
    lambda conn: add_columns(conn, {"progress": {"device": "VARCHAR"}}),
    # 28: Home's Recently updated row takes the newest 10 by books_added_at: without an index every Home load
    # sorted the whole series table for them (#533)
    lambda conn: conn.execute(text("CREATE INDEX IF NOT EXISTS ix_series_books_added_at ON series (books_added_at)")),
    # 29: a library's own picture, colour and icon (#608). A deleted series' id can be a new one's later, so the
    # picked series is forgotten with it
    lambda conn: add_columns(
        conn,
        {
            "shelf": {
                "picture": "VARCHAR",
                "picture_series_id": "INTEGER REFERENCES series(id) ON DELETE SET NULL",
                "picture_version": "VARCHAR",
                "color": "VARCHAR",
                "icon": "VARCHAR",
            }
        },
    ),
    # 30: a library folder's option to make each book file directly in it a series (#628)
    lambda conn: add_columns(conn, {"library": {"root_files": "BOOLEAN DEFAULT 0"}}),
    # 31: the metadata sources a library's series are searched in
    lambda conn: add_columns(conn, {"shelf": {"metadata_sources": "JSON"}}),
    # 32: a library's own order of the metadata sources (#650)
    lambda conn: add_columns(conn, {"shelf": {"metadata_order": "JSON"}}),
    # 33: the plugins that are off for a library (#649)
    lambda conn: add_columns(conn, {"shelf": {"plugins_off": "JSON"}}),
    # 34: a library with a password: where its series stay out of, and how long it stays unlocked (#636)
    lambda conn: add_columns(conn, {"shelf": {"hidden_from": "JSON", "unlock_minutes": "INTEGER"}}),
    # 35: genres, tags and authors in lower case, the ones that only differed in that put together
    lambda conn: lower_case_names(conn),
]


def lower_case_names(conn: Connection) -> None:
    """Migration 35. Of the tags with one name the oldest stays and gets the others' series. It's a genre or tag
    when a site's one of them has series, a genre before a tag: as the owner's own (custom) it would stay on all
    of those for good, as set_tags() never takes a custom one off."""
    same: dict[str, list[tuple[int, str, str]]] = {}
    for tid, name, kind in conn.execute(text("SELECT id, name, kind FROM tag ORDER BY id")).all():
        same.setdefault(name.strip().lower(), []).append((tid, name, kind))
    used = {tid for (tid,) in conn.execute(text("SELECT DISTINCT tag_id FROM series_tag"))}
    for lower, tags in same.items():
        keep, name, kind = tags[0]
        for old, _, _ in tags[1:]:
            ids = {"old": old, "keep": keep}
            # a series that had both: a spoiler when either was, and the rank there is
            conn.execute(
                text(
                    "UPDATE series_tag AS kept SET rank = coalesce(kept.rank, gone.rank), "
                    "is_spoiler = max(coalesce(kept.is_spoiler, 0), coalesce(gone.is_spoiler, 0)) "
                    "FROM series_tag AS gone "
                    "WHERE kept.tag_id = :keep AND gone.tag_id = :old AND gone.series_id = kept.series_id"
                ),
                ids,
            )
            conn.execute(text("UPDATE OR IGNORE series_tag SET tag_id = :keep WHERE tag_id = :old"), ids)
            conn.execute(text("DELETE FROM series_tag WHERE tag_id = :old"), ids)  # series that had both
            conn.execute(text("DELETE FROM tag WHERE id = :old"), ids)
        kinds = {k for _, _, k in tags}
        if "custom" in kinds and any(k != "custom" and tid in used for tid, _, k in tags):
            kinds.discard("custom")
        new_kind = next((k for k in ("custom", "genre", "tag") if k in kinds), kind)
        if (name, kind) != (lower, new_kind):
            conn.execute(
                text("UPDATE tag SET name = :name, kind = :kind WHERE id = :id"),
                {"name": lower, "kind": new_kind, "id": keep},
            )
    for sid, saved in conn.execute(text("SELECT id, authors FROM series WHERE authors IS NOT NULL")).all():
        people = json.loads(saved)
        if isinstance(people, list) and (lowered := lower_names(people)) != people:
            conn.execute(
                text("UPDATE series SET authors = :authors WHERE id = :id"),
                {"authors": json.dumps(lowered), "id": sid},
            )


def add_content_rating(conn: Connection) -> None:
    """Migration 26."""
    from app.metadata import rating

    add_columns(conn, {"series": {"content_rating": "VARCHAR", "content_rating_manual": "VARCHAR"}})
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_series_content_rating ON series (content_rating)"))
    rating.fill_all(conn)


def add_columns(conn: Connection, tables: dict[str, dict[str, str]]) -> None:
    """{table: {column: type}}: the columns a table doesn't have yet (a database create_all made at an
    older version may have them already)."""
    for table, columns in tables.items():
        have = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
        for col, kind in columns.items():
            if col not in have:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {kind}"))


OLD_ID_COLUMNS = {
    "anilist_id": "anilist",
    "mal_id": "mal",
    "mangaupdates_id": "mangaupdates",
    "mangadex_id": "mangadex",
}


def move_external_ids(conn: Connection) -> None:
    """Migration 21. Only the columns that are there (a database made by create_all has none)."""
    cols = {row[1] for row in conn.execute(text("PRAGMA table_info(series)"))}
    for col, site in OLD_ID_COLUMNS.items():
        if col not in cols:
            continue
        conn.execute(
            text(
                f"INSERT OR REPLACE INTO series_external_id (series_id, site, value) "
                f"SELECT id, :site, trim(CAST({col} AS TEXT)) FROM series "
                f"WHERE {col} IS NOT NULL AND trim(CAST({col} AS TEXT)) != ''"
            ),
            {"site": site},
        )
        conn.execute(text(f"ALTER TABLE series DROP COLUMN {col}"))
    # the source's own id, which apply() keeps from now on (MangaBaka's had no column)
    conn.execute(
        text(
            "INSERT OR IGNORE INTO series_external_id (series_id, site, value) "
            "SELECT id, json_extract(metadata_source, '$.provider'), json_extract(metadata_source, '$.id') "
            "FROM series WHERE json_extract(metadata_source, '$.provider') IS NOT NULL "
            "AND json_extract(metadata_source, '$.id') IS NOT NULL"
        )
    )


def add_books_added_at(conn: Connection) -> None:
    """Migration 20. Only adds the column when it isn't there: a database made by create_all (or a test that
    winds the version back) has it already."""
    cols = {row[1] for row in conn.execute(text("PRAGMA table_info(series)"))}
    if "books_added_at" not in cols:
        conn.execute(text("ALTER TABLE series ADD COLUMN books_added_at DATETIME"))
    conn.execute(
        text(
            "UPDATE series SET books_added_at = updated_at WHERE books_added_at IS NULL "
            "AND julianday(updated_at) - julianday(added_at) > 1.0 / 24"
        )
    )


# ---------------------------------------------------------------- reading counts (series_total, series_read)
# What a book adds to its series' counts, as SQL on a book row (`b` is new, old or an alias): it's shown,
# and it isn't an extra. What a progress row adds: the book is read, or started and not read.
def _shown(b: str) -> str:
    return f"({b}.missing_since IS NULL AND {b}.hidden IS 0)"


def _main(b: str) -> str:
    return f"({_shown(b)} AND coalesce({b}.override_extra, {b}.extra) IS 0)"


def _done(p: str) -> str:
    return f"({p}.completed IS 1)"


def _started(p: str) -> str:
    return f"({p}.completed IS NOT 1 AND {p}.page > 0)"


def _book_of(p: str, what: str) -> str:
    """`what` (SQL on book row b) for the progress row p's book."""
    return f"(SELECT {what} FROM book b WHERE b.id = {p}.book_id)"


def _add_progress(p: str, sign: str) -> list[str]:
    """Statements adding (sign "+") or taking off ("-") progress row p's share of its series' counts.
    Taking off never makes a row: the series may be going (a cascade), and its rows with it."""
    made = (
        []
        if sign == "-"
        else [
            f"INSERT OR IGNORE INTO series_read (user_id, series_id, done, started, done_main) "
            f"SELECT {p}.user_id, b.series_id, 0, 0, 0 FROM book b WHERE b.id = {p}.book_id"
        ]
    )
    return made + [
        f"UPDATE series_read SET done = done {sign} {_book_of(p, _shown('b'))} * {_done(p)}, "
        f"started = started {sign} {_book_of(p, _shown('b'))} * {_started(p)}, "
        f"done_main = done_main {sign} {_book_of(p, _main('b'))} * {_done(p)} "
        f"WHERE user_id = {p}.user_id AND series_id = {_book_of(p, 'b.series_id')}"
    ]


def _add_book(b: str, sign: str) -> list[str]:
    """Statements adding or taking off book row b's share: of its series' totals, and of each reader's
    counts (one progress row per reader)."""
    reader = f"(SELECT {{}} FROM progress p WHERE p.book_id = {b}.id AND p.user_id = series_read.user_id)"
    made = (
        []
        if sign == "-"
        else [  # taking off never makes a row (see _add_progress)
            f"INSERT OR IGNORE INTO series_total (series_id, total, main) VALUES ({b}.series_id, 0, 0)",
            f"INSERT OR IGNORE INTO series_read (user_id, series_id, done, started, done_main) "
            f"SELECT p.user_id, {b}.series_id, 0, 0, 0 FROM progress p WHERE p.book_id = {b}.id",
        ]
    )
    return made + [
        f"UPDATE series_total SET total = total {sign} {_shown(b)}, main = main {sign} {_main(b)} "
        f"WHERE series_id = {b}.series_id",
        f"UPDATE series_read SET done = done {sign} {_shown(b)} * {reader.format(_done('p'))}, "
        f"started = started {sign} {_shown(b)} * {reader.format(_started('p'))}, "
        f"done_main = done_main {sign} {_main(b)} * {reader.format(_done('p'))} "
        f"WHERE series_id = {b}.series_id AND user_id IN (SELECT user_id FROM progress WHERE book_id = {b}.id)",
    ]


def _trigger(name: str, when: str, body: list[str]) -> tuple[str, str]:
    return name, f"CREATE TRIGGER {name} {when} BEGIN {'; '.join(body)}; END"


# SQLite keeps the counts itself, whatever writes the rows (the API, a scan, a plugin, removing an account).
# They're made again at every start (migrate()), so a change here takes effect without a migration; one
# that counts differently needs rebuild_reading_counts() in a migration too. So does a migration that
# rebuilds the book or progress table (that drops their triggers).
READING_COUNT_TRIGGERS = [
    _trigger("mv_progress_insert", "AFTER INSERT ON progress", _add_progress("new", "+")),
    _trigger("mv_progress_delete", "AFTER DELETE ON progress", _add_progress("old", "-")),
    _trigger(
        "mv_progress_update",
        "AFTER UPDATE OF user_id, book_id, page, completed ON progress",
        _add_progress("old", "-") + _add_progress("new", "+"),
    ),
    _trigger("mv_book_insert", "AFTER INSERT ON book", _add_book("new", "+")),
    # before: its progress rows go first (taking their share off while the book is still there), so the
    # database's own cascade finds none
    _trigger(
        "mv_book_delete",
        "BEFORE DELETE ON book",
        ["DELETE FROM progress WHERE book_id = old.id"] + _add_book("old", "-"),
    ),
    _trigger(
        "mv_book_update",
        "AFTER UPDATE OF series_id, missing_since, hidden, extra, override_extra ON book",
        _add_book("old", "-") + _add_book("new", "+"),
    ),
]


def rebuild_reading_counts(conn: Connection) -> None:
    """Count everything again (the migration that added the counts, and after rebuilding a table)."""
    conn.execute(text("DELETE FROM series_total"))
    conn.execute(text("DELETE FROM series_read"))
    conn.execute(
        text(
            f"INSERT INTO series_total (series_id, total, main) "
            f"SELECT series_id, sum({_shown('book')}), sum({_main('book')}) FROM book GROUP BY series_id"
        )
    )
    conn.execute(
        text(
            f"INSERT INTO series_read (user_id, series_id, done, started, done_main) "
            f"SELECT p.user_id, b.series_id, sum({_shown('b')} * {_done('p')}), "
            f"sum({_shown('b')} * {_started('p')}), sum({_main('b')} * {_done('p')}) "
            f"FROM progress p JOIN book b ON b.id = p.book_id GROUP BY p.user_id, b.series_id"
        )
    )


CUSTOM_CSS_TEMPLATE = """/*
 * Your own styles for MangaVibe. Edit this file (docker/mangavibe/custom.css on the NAS),
 * then reload the page. No restart needed.
 *
 * Rules here always win over the built-in styles, so you don't need !important.
 * The easiest changes are the design tokens (see app/web/static/css/tokens.css), for example:
 *
 * :root {
 *   --accent: #4f8cff;        main colour (buttons, active tabs)
 *   --card: 130px;            minimum width of library cards
 *   --poster-width: 340px;    series page poster on desktop
 *   --radius: 4px;            rounder or sharper corners
 * }
 *
 * .card-title {
 *   font-weight: 600;
 * }
 */
"""


def ensure_data_dir() -> None:
    """Create /data folders. Exit with a plain-English hint if /data is not writable."""
    try:
        for d in (config.DATA_DIR, config.COVERS_DIR, config.THUMBS_DIR, config.PAGES_DIR, config.PLUGINS_DIR):
            d.mkdir(parents=True, exist_ok=True)
        if not config.CUSTOM_CSS.exists():
            config.CUSTOM_CSS.write_text(CUSTOM_CSS_TEMPLATE, encoding="utf-8")
        probe = config.DATA_DIR / ".write-test"
        probe.write_text("ok")
        probe.unlink()
    except OSError as e:
        log.error(
            "Cannot write to the data folder %s (%s).\n"
            "  Fix: give the user the container runs as (PUID:PGID, or root) read and write access to the\n"
            "  folder mounted as /data, e.g. `chown -R 1000:1000 <folder>`, or on a NAS in the folder's\n"
            "  permission settings. Then restart the container.",
            config.DATA_DIR,
            e,
        )
        sys.exit(1)


def _adopt_old_database() -> None:
    """The app used to be called MangaShelf: keep its database (progress, metadata) on upgrade."""
    old = config.DATA_DIR / "mangashelf.db"
    if config.DB_PATH.exists() or not old.exists():
        return
    for suffix in ("", "-wal", "-shm"):  # SQLite's side files must move with the database
        src = old.with_name(old.name + suffix)
        if src.exists():
            src.rename(config.DB_PATH.with_name(config.DB_PATH.name + suffix))
    log.info("Renamed the old MangaShelf database to %s", config.DB_PATH.name)


def init_db() -> None:
    global engine
    ensure_data_dir()
    _adopt_old_database()
    first = not config.DB_PATH.exists()
    # Every request holds a connection while it runs, and the web server runs up to 40 at once
    # (anyio's thread limit), plus the scanner, metadata and plugin threads. SQLAlchemy's default
    # pool (5 + 10 overflow) ran dry when 15 requests were slow, and every other request then waited
    # 30 s for a connection and failed: the site froze. SQLite connections are cheap, so the pool
    # keeps as many as the threads that can use them (opening extra ones per burst re-ran the PRAGMAs
    # below each time), with room for the background threads on top.
    engine = make_engine(f"sqlite:///{config.DB_PATH}")
    SessionLocal.configure(bind=engine)
    migrate(engine)
    refresh_stats()
    log.info("%s database at %s", "Created" if first else "Opened", config.DB_PATH)


def fold(value: str | None) -> str | None:
    """A text for comparing without upper and lower case, in every alphabet, and with é as one character, however
    it was written (a Mac keeps it in file names as e and an accent). In SQL: func.fold()."""
    if value is None or value.isascii():
        return value and value.lower()
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", value).casefold())


def make_engine(url: str) -> Engine:
    """The app's engine for a database file (init_db; tests make their own to look at the pool)."""
    # The pool hands out the connection used last (LIFO), not the one that waited longest (#533): each
    # connection has its own page cache, and taking turns through up to 40 of them meant every request,
    # after a pause, started with a cold one (the first calls took 1–2.6 s on a NAS, the same ones 0.1 s).
    eng = create_engine(
        url,
        pool_size=40,
        max_overflow=20,
        pool_use_lifo=True,
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(eng, "connect")
    def _pragmas(conn: DBAPIConnection, _: object) -> None:
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA synchronous=NORMAL")
        # the database file read through memory the system shares between all connections (and keeps
        # between requests), instead of each connection copying the pages it reads into its own small cache
        # first. The OS only maps what is read; the page caches stay at SQLite's 2 MB (up to 60 connections)
        cur.execute(f"PRAGMA mmap_size={MMAP_SIZE}")
        cur.execute("PRAGMA temp_store=MEMORY")  # sorts and temporary indexes in memory, not in a file
        cur.close()
        # deterministic: SQLite works out fold() of the text searched for once, not for each row
        conn.create_function("fold", 1, fold, deterministic=True)

    return eng


def refresh_stats() -> None:
    """Numbers about the tables and indexes for SQLite's query planner (ANALYZE, from a sample of each
    index, so it takes milliseconds even on a big library). Without them it picks the progress index
    that isn't covering, and the reading-status filters and sorts took ~40% longer. Run at start and
    after each scan; a failure only costs speed."""
    if engine is None:
        return
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA analysis_limit=400")
            conn.exec_driver_sql("ANALYZE")
    except Exception:  # e.g. the database is busy: next time
        log.warning("Could not update the database statistics", exc_info=True)


def migrate(eng: Engine) -> None:
    """Bring a database up to date: the tables from the models, then the migrations it hasn't had.
    Also used on an imported database before it replaces this one (app/backup.py)."""
    Base.metadata.create_all(eng)
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER)"))
        row = conn.execute(text("SELECT version FROM schema_version")).fetchone()
        if row is None:
            # brand-new DB already has the latest tables from create_all
            conn.execute(text("INSERT INTO schema_version VALUES (:v)"), {"v": len(MIGRATIONS)})
        else:
            for i in range(row[0], len(MIGRATIONS)):
                log.info("Running database migration %d", i + 1)
                MIGRATIONS[i](conn)
                conn.execute(text("UPDATE schema_version SET version=:v"), {"v": i + 1})
        for name, trigger in READING_COUNT_TRIGGERS:  # a brand-new database gets them here too
            conn.execute(text(f"DROP TRIGGER IF EXISTS {name}"))
            conn.execute(text(trigger))


def get_engine() -> Engine:
    """The engine init_db() made; an error before that."""
    if engine is None:
        raise RuntimeError("The database isn't set up yet")
    return engine


def db_file() -> Path:
    """The SQLite database's file, once init_db() made the engine."""
    name = get_engine().url.database
    if not name:
        raise RuntimeError("The database has no file")
    return Path(name)


def dispose() -> None:
    """Close the pooled connections, so the next query opens the database file anew."""
    if engine is not None:
        engine.dispose()


# What prefetch_settings() read for a request that reads many settings (#533): GET /api/settings asked one
# query per setting (85), GET /api/plugins two per plugin (124), because db.get() only remembers the saved
# ones and asked again for every missing one. Only there: a plain get_setting() asks the database as before,
# so a long-running session (a plugin's thread) sees what's saved meanwhile. Forgotten when the session's
# transaction ends (commit, rollback, close).
MISSING_SETTINGS = "mangavibe.missing_settings"
PREFETCHED_SETTINGS = "mangavibe.prefetched_settings"  # the saved ones it read (the identity map holds rows weakly)


def get_setting(db: Session, key: str, default: Any = None) -> Any:
    """A saved setting (anything JSON can hold: what was saved under `key`), or `default`."""
    if key in db.info.get(MISSING_SETTINGS, ()):
        return default
    row = db.get(Setting, key)
    return default if row is None else row.value


def prefetch_settings(db: Session, keys: Iterable[str]) -> None:
    """Read these settings in one query, so the get_setting() calls for them that follow in this transaction ask
    nothing (for a request that reads many). The saved ones are kept in the session, the rest remembered as
    missing; one this session added and hasn't written yet (no autoflush) isn't taken as missing."""
    wanted = set(keys)
    if not wanted:
        return
    rows = db.query(Setting).filter(Setting.key.in_(wanted)).all()
    db.info.setdefault(PREFETCHED_SETTINGS, []).extend(rows)
    pending = {o.key for o in db.new if isinstance(o, Setting)}
    db.info.setdefault(MISSING_SETTINGS, set()).update(wanted - {row.key for row in rows} - pending)


def forget_prefetched_settings(db: Session) -> None:
    """After settings were changed around get_setting() (a bulk delete): ask the database again."""
    db.info.pop(MISSING_SETTINGS, None)
    db.info.pop(PREFETCHED_SETTINGS, None)


def set_setting(db: Session, key: str, value: Any) -> None:
    db.info.get(MISSING_SETTINGS, set()).discard(key)
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value


@event.listens_for(Session, "after_transaction_end")
def _forget_prefetched_settings(session: Session, transaction: SessionTransaction) -> None:
    if transaction.parent is None:  # the session's own transaction, not a savepoint inside it
        forget_prefetched_settings(session)


def has_table(db: Session, name: str) -> bool:
    """Whether the database has this table yet (e.g. a plugin's own, made the first time it ran), asked on
    the session's own connection so it sees what the session made and didn't commit yet."""
    found = db.execute(text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :t"), {"t": name})
    return found.first() is not None


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
