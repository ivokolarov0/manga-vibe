"""on_series_merged (Plugin API 126): series put in one folder let every loaded plugin keep its own rows about them."""

from sqlalchemy import Column, Integer, MetaData, Table, select, update

from app.db import SessionLocal
from app.models import PluginSeriesData, Series
from app.plugins import Context, Plugin, manager
from app.scanner import merging
from tests.test_merge_series import NAME, pair  # noqa: F401 - a fixture

own = Table("own_series_rows", MetaData(), Column("id", Integer, primary_key=True), Column("series_id", Integer))


class Owner(Plugin):
    """A third-party plugin with rows about series in a table of its own, and data the app keeps for it."""

    id = "own-series-test"

    def __init__(self) -> None:
        self.heard: list[tuple] = []

    def on_series_merged(self, ctx: Context, series: Series, into: Series, /) -> None:
        self.heard.append(("merged", series.id, into.id, len(series.books), len(into.books)))
        ctx.db.execute(update(own).where(own.c.series_id == series.id).values(series_id=into.id))

    def on_series_deleted(self, ctx: Context, series: Series, /) -> None:
        self.heard.append(("deleted", series.id))
        ctx.clear_series_data(series)  # as docs/PLUGIN-REFERENCE.md does


class Broken(Plugin):
    """Changes the rows, then fails: that's undone, and the series are still merged."""

    id = "broken-merge-test"

    def on_series_merged(self, ctx: Context, series: Series, into: Series, /) -> None:
        ctx.db.execute(update(own).values(series_id=0))
        raise RuntimeError("no")


def run(pair, off):
    stays, goes = pair
    owner, broken = Owner(), Broken()
    manager.plugins[broken.id] = broken  # before the owner: a failing plugin doesn't stop the rest
    manager.plugins[owner.id] = owner
    if off:
        manager.disabled.add(owner.id)
    try:
        with SessionLocal() as db:
            own.create(db.get_bind(), checkfirst=True)
            db.execute(own.insert(), [{"series_id": goes}, {"series_id": 4711}])
            db.add(PluginSeriesData(plugin=owner.id, series_id=goes, key="note", value="kept"))
            db.commit()
        merging.merge_series(pair, NAME)
        with SessionLocal() as db:
            assert sorted(db.scalars(select(own.c.series_id))) == sorted([stays, 4711])
            [data] = db.query(PluginSeriesData).filter_by(plugin=owner.id)
            assert (data.series_id, data.value) == (stays, "kept")  # not cleared with the series that went
        return owner.heard
    finally:
        manager.disabled.discard(owner.id)
        del manager.plugins[owner.id], manager.plugins[broken.id]
        with SessionLocal() as db:
            own.drop(db.get_bind(), checkfirst=True)


def test_a_plugin_keeps_its_rows(client, pair):
    stays, goes = pair
    assert run(pair, off=False) == [("merged", goes, stays, 2, 2), ("deleted", goes)]


def test_a_plugin_that_is_switched_off_keeps_them_too(client, pair):
    stays, goes = pair
    assert run(pair, off=True) == [("merged", goes, stays, 2, 2)]
