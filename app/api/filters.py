"""What decides which series a list shows: what plugins allow (e.g. the libraries plugin: one library,
never a locked one), and the SQL pieces the library filters use. The filters themselves are the
`library-query` job's (issue #204): app/plugins/builtin/library_query/, reached through
app/plugins/query.py."""

from collections.abc import Iterable
from typing import Any

from fastapi import Request
from sqlalchemy import ColumnElement, Subquery, and_, case, func, or_, select
from sqlalchemy.orm import Session

from app import users
from app.api.common import TITLE_FIELDS, collection_of, get_or_404, my_state, not_found, numberings
from app.models import Book, Series, SeriesRead, SeriesTotal
from app.plugins import manager as plugins


def collections(db: Session, series: Iterable[Any]) -> dict[int, dict]:
    """{series_id: collection} for these series (rows with id, numbering, totals and publication
    status), from the numbering stored on each series."""
    nums = numberings(db, series)
    return {s.id: collection_of(s, nums[s.id]) for s in series}


def reading_aggregates() -> Subquery:
    """Per-series counts of visible books (sid, total, done, started, total_main, done_main), used for
    reading status, unread count and sorting: the stored ones (SeriesTotal, and the current user's
    SeriesRead, kept by the database's triggers), not a count of every book."""
    mine = and_(SeriesRead.series_id == SeriesTotal.series_id, SeriesRead.user_id == users.current_id())
    return (
        select(
            SeriesTotal.series_id.label("sid"),
            SeriesTotal.total.label("total"),
            func.coalesce(SeriesRead.done, 0).label("done"),
            func.coalesce(SeriesRead.started, 0).label("started"),
            SeriesTotal.main.label("total_main"),
            func.coalesce(SeriesRead.done_main, 0).label("done_main"),
        )
        .outerjoin(SeriesRead, mine)
        .subquery()
    )


def title_expr(lang: str) -> ColumnElement[str]:
    """The displayed title (empty fields skipped, like display_title), lower case for sorting."""
    return func.lower(
        func.coalesce(
            *[func.nullif(getattr(Series, f), "") for f in TITLE_FIELDS.get(lang, TITLE_FIELDS["english"])],
            Series.folder_name,
        )
    )


def status_expr(agg: Subquery) -> ColumnElement[str]:
    total_c, done_c = func.coalesce(agg.c.total, 0), func.coalesce(agg.c.done, 0)
    manual = my_state("reading_status")
    return case(
        (manual.is_not(None), manual),
        (and_(total_c > 0, agg.c.total_main > 0, agg.c.done_main == agg.c.total_main), "completed"),
        (or_(done_c > 0, func.coalesce(agg.c.started, 0) > 0), "reading"),
        else_="unread",
    )


def visible_series(db: Session, request: Request, place: str | None = None) -> list:
    """SQL conditions on Series for what this request may see, from the plugins' series_filter()
    (e.g. libraries: only the picked library, never a locked one). [] with no such plugin on.
    place (one of app.plugins.PLACES, Plugin API 116): where the list shows, which may leave out more
    (place_filter(), e.g. a library that stays out of Continue reading). Without it only what may be seen counts."""
    return [*plugins.series_conditions(db, request), *plugins.place_conditions(db, request, place)]


def visible_series_for(db: Session, user: users.User | int, place: str | None = None) -> list:
    """SQL conditions on Series for what this person (a users.User, or an account's id) may see outside a
    request, e.g. in a thread or a job (Plugin API 72, #479): the plugins' series_filter() asked as them,
    with no library unlocked. Only what they may see: the rest of a query (my_state(), their reading)
    still reads users.current(), so run it inside users.acting_as(...) for their numbers. The person is
    looked up again by id; an id nobody has sees nothing. place: as in visible_series()."""
    return plugins.series_conditions_for(db, user, place)


def hidden_from(db: Session, request: Request, series_ids: Iterable[int | None]) -> bool:
    """Whether any of these series is hidden from this request (e.g. in a locked library). Ids of series that
    aren't there count as not hidden."""
    conds = visible_series(db, request)
    ids = {i for i in series_ids if i is not None}
    if not conds or not ids:
        return False
    found = db.query(Series.id).filter(Series.id.in_(ids))
    return found.filter(*conds).count() < found.count()


def get_visible_or_404[M: (Series, Book)](
    db: Session, request: Request, model: type[M], id_: int, missing: bool = False, hidden: bool = False
) -> M:
    """A series or book (by id) the person asking may see, or the same 404 as one that isn't there, so a
    locked library's series aren't given away (Plugin API 80, #487). A series whose folder is gone, or a book
    whose file or series' folder is, counts as not there too, unless `missing`; a book the lists leave out
    (Book.hidden: hidden by the owner, an older revision) unless `hidden`. Only who's asking counts, not the
    list parameters of the request (?shelf=, ?collection=: a plugin's own query means its own things)."""
    row = get_or_404(db, model, id_)
    if isinstance(row, Series):
        series_id, gone = row.id, row.missing_since is not None
    else:
        series = db.get(Series, row.series_id)
        series_id = row.series_id
        gone = row.missing_since is not None or series is None or series.missing_since is not None
    plain = Request({**request.scope, "query_string": b""})  # the same person, cookies and all
    if (gone and not missing) or (isinstance(row, Book) and row.hidden and not hidden):
        raise not_found(model)  # the 404 of a row that isn't there
    if hidden_from(db, plain, [series_id]):
        raise not_found(model)
    return row
