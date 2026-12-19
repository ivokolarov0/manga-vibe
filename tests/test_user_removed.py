"""on_user_removed (Plugin API 71, #478): removing an account lets every loaded plugin delete its own rows."""

import inspect
from datetime import datetime

from sqlalchemy import Column, Integer, MetaData, Table, delete, func, select

from app import users
from app.db import SessionLocal
from app.plugins import Context, Plugin, manager
from app.plugins.builtin import want_to_read
from app.plugins.builtin.reading_stats import store as stats
from app.plugins.sdk import has_table

GONE, KEPT = 4711, 4712

own = Table("own_user_rows", MetaData(), Column("id", Integer, primary_key=True), Column("user_id", Integer))


class Owner(Plugin):
    """A third-party plugin with a table of its own, one row per person."""

    id = "own-rows-test"
    heard: list[int] = []

    def on_user_removed(self, ctx: Context, user_id: int, /) -> None:
        self.heard.append(user_id)
        if has_table(ctx.db, own.name):
            ctx.db.execute(delete(own).where(own.c.user_id == user_id))


class Broken(Plugin):
    id = "broken-forget-test"

    def on_user_removed(self, ctx: Context, user_id: int, /) -> None:
        raise RuntimeError("no")


def _count(db, table, user_id):
    return db.scalar(select(func.count()).select_from(table).where(table.c.user_id == user_id))


def test_every_loaded_plugin_forgets_a_removed_account(client):
    owner, broken = Owner(), Broken()
    manager.plugins[owner.id] = owner
    manager.plugins[broken.id] = broken  # fails first: the others still run
    manager.disabled.add(owner.id)  # switched off, it may still have their data
    now = datetime(2026, 1, 1)
    try:
        with SessionLocal() as db:
            own.create(db.get_bind(), checkfirst=True)
            stats.ensure_table(db)
            want_to_read.ensure_table(db)
            for uid in (GONE, KEPT):
                db.execute(own.insert().values(user_id=uid))
                db.execute(
                    stats.table.insert().values(
                        user_id=uid, book_id=1, series_id=1, started_at=now, ended_at=now, seconds=5
                    )
                )
                db.execute(want_to_read.table.insert().values(user_id=uid, title={}, ids={}, added_at=now))
            db.commit()

            users.forget(db, GONE)
            db.commit()
            for table in (own, stats.table, want_to_read.table):
                assert (_count(db, table, GONE), _count(db, table, KEPT)) == (0, 1), table.name
        assert owner.heard == [GONE]
    finally:
        manager.disabled.discard(owner.id)
        del manager.plugins[owner.id], manager.plugins[broken.id]
        with SessionLocal() as db:
            own.drop(db.get_bind(), checkfirst=True)
            for table in (stats.table, want_to_read.table):
                db.execute(delete(table).where(table.c.user_id.in_([GONE, KEPT])))
            db.commit()


def test_a_plugin_that_never_ran_has_no_table_to_clean():
    with SessionLocal() as db:
        assert not has_table(db, "never_made_table")
        assert has_table(db, "series")


def test_the_app_names_no_plugin_table():
    """users.forget() leaves each plugin's tables to the plugin, so a replacement can do the same."""
    source = inspect.getsource(users.forget)
    for name in ("reading_session", "want_to_read", "collection"):
        assert name not in source
