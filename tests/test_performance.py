"""Performance (#533): settings looked up once per session, the Plugins page's status poll, the database's
connections (warm first, shared memory map) and the index behind Home's Recently updated row."""

from sqlalchemy import event, text

from app import db as database
from app.db import MMAP_SIZE, SessionLocal, get_setting, set_setting


class Queries:
    """Counts the SQL statements run while it's open."""

    def __enter__(self) -> "Queries":
        self.n = 0
        event.listen(database.get_engine(), "before_cursor_execute", self._count)
        return self

    def __exit__(self, *_: object) -> None:
        event.remove(database.get_engine(), "before_cursor_execute", self._count)

    def _count(self, *_: object) -> None:
        self.n += 1


def test_a_missing_setting_is_asked_for_once_per_session(client):
    with SessionLocal() as db, Queries() as q:
        for _ in range(5):
            assert get_setting(db, "perf-test:missing", "default") == "default"
        assert q.n == 1


def test_a_setting_saved_after_it_was_missing_is_found(client):
    with SessionLocal() as db:
        assert get_setting(db, "perf-test:later") is None
        set_setting(db, "perf-test:later", 7)
        assert get_setting(db, "perf-test:later") == 7
        db.rollback()


def test_what_another_session_saves_is_seen_after_commit_or_rollback(client):
    with SessionLocal() as reader:
        assert get_setting(reader, "perf-test:other") is None  # remembered as missing
        with SessionLocal() as writer:
            set_setting(writer, "perf-test:other", "yes")
            writer.commit()
        reader.rollback()  # the transaction ends: what it remembered as missing is forgotten
        assert get_setting(reader, "perf-test:other") == "yes"
        with SessionLocal() as db:
            db.execute(text("DELETE FROM setting WHERE key = 'perf-test:other'"))
            db.commit()


def test_settings_answer_without_a_query_per_key(client):
    client.get("/api/settings")
    with Queries() as q:
        assert client.get("/api/settings").status_code == 200
    assert q.n <= 3  # one (was 85: one per setting, two per personal one)


def test_the_plugin_list_reads_the_plugins_settings_in_one_query(client):
    client.get("/api/plugins")
    with SessionLocal() as db, Queries() as q:
        from app.api.system import list_plugins

        list_plugins(db)
        settings = q.n
    # a status() line may ask the library; the settings were 2 queries per plugin (43 plugins: 86+)
    assert settings < 60


def test_plugins_status_has_only_the_status_lines(client):
    full = {p["id"]: p["status"] for p in client.get("/api/plugins").json()["plugins"]}
    r = client.get("/api/plugins/status")
    assert r.status_code == 200
    status = r.json()["status"]
    assert status  # the built-in plugins with a status line (e.g. anilist-recommendations' covers)
    assert all(status[pid] == full[pid] for pid in status)


def test_connections_share_a_memory_map_and_the_warm_one_is_used_first(client):
    eng = database.get_engine()
    # three handed back one after the other: the next one asked for is the last one back (still warm)
    held = [eng.raw_connection() for _ in range(3)]
    ids = [id(c.dbapi_connection) for c in held]
    for c in held:
        c.close()
    again = eng.raw_connection()
    assert id(again.dbapi_connection) == ids[-1]
    again.close()
    with eng.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA mmap_size").scalar() == MMAP_SIZE
        assert conn.exec_driver_sql("PRAGMA cache_size").scalar() == -16000


def test_recently_updated_reads_its_index(client):
    with SessionLocal() as db:
        plan = db.execute(
            text(
                "EXPLAIN QUERY PLAN SELECT id FROM series WHERE books_added_at IS NOT NULL "
                "ORDER BY books_added_at DESC, id DESC LIMIT 10"
            )
        ).all()
    detail = " ".join(str(row[-1]) for row in plan)
    assert "ix_series_books_added_at" in detail
    assert "TEMP B-TREE" not in detail  # no sorting of every series
