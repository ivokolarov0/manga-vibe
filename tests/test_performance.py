"""Performance (#533): many settings read in one query, the Plugins page's status poll, the database's
connections (warm first, shared memory map) and the index behind Home's Recently updated row."""

from pathlib import Path

from sqlalchemy import event, text

from app import db as database
from app.db import MMAP_SIZE, SessionLocal, get_setting, make_engine, prefetch_settings, set_setting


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


def _drop(key: str) -> None:
    with SessionLocal() as db:
        db.execute(text("DELETE FROM setting WHERE key = :k"), {"k": key})
        db.commit()


def test_prefetched_settings_are_read_in_one_query(client):
    with SessionLocal() as db:
        set_setting(db, "perf-test:saved", 1)
        db.commit()
    with SessionLocal() as db, Queries() as q:
        prefetch_settings(db, ["perf-test:saved", "perf-test:missing"])
        for _ in range(3):
            assert get_setting(db, "perf-test:saved") == 1
            assert get_setting(db, "perf-test:missing", "default") == "default"
        assert q.n == 1
    _drop("perf-test:saved")


def test_a_plain_get_setting_sees_what_another_session_saves(client):
    # a long-running session (a plugin's thread) that never commits still sees a setting saved meanwhile
    with SessionLocal() as reader:
        assert get_setting(reader, "perf-test:other") is None
        with SessionLocal() as writer:
            set_setting(writer, "perf-test:other", "yes")
            writer.commit()
        assert get_setting(reader, "perf-test:other") == "yes"
    _drop("perf-test:other")


def test_prefetched_missing_ones_are_forgotten_when_the_transaction_ends(client):
    for end in ("commit", "rollback", "close"):
        reader = SessionLocal()
        prefetch_settings(reader, ["perf-test:later"])
        assert get_setting(reader, "perf-test:later") is None
        with SessionLocal() as writer:
            set_setting(writer, "perf-test:later", end)
            writer.commit()
        getattr(reader, end)()
        assert get_setting(reader, "perf-test:later") == end, end
        reader.close()
        _drop("perf-test:later")


def test_a_setting_saved_in_the_session_is_found(client):
    with SessionLocal() as db:
        prefetch_settings(db, ["perf-test:mine"])
        set_setting(db, "perf-test:mine", 7)  # after the prefetch
        assert get_setting(db, "perf-test:mine") == 7
        with db.no_autoflush:  # added, not written yet, before a prefetch: not taken as missing
            set_setting(db, "perf-test:pending", 8)
            prefetch_settings(db, ["perf-test:pending"])
        assert get_setting(db, "perf-test:pending") == 8  # written now (autoflush), and found
        db.rollback()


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


def test_connections_share_a_memory_map_and_the_warm_one_is_used_first(tmp_path: Path):
    # an engine of its own (as the app makes them): the app's background threads take turns on the app's
    eng = make_engine(f"sqlite:///{tmp_path / 'pool.db'}")
    try:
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
            assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
    finally:
        eng.dispose()


def test_removing_an_account_drops_its_prefetched_settings(client):
    from app import users

    with SessionLocal() as db:
        set_setting(db, "user:9999:reader_mode", "rtl")
        db.commit()
        prefetch_settings(db, ["user:9999:reader_mode"])
        users.forget(db, 9999)
        db.expunge_all()  # the bulk delete doesn't touch loaded rows: what the session reads next
        assert get_setting(db, "user:9999:reader_mode") is None
        db.rollback()
    _drop("user:9999:reader_mode")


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
