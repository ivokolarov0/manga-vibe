"""Several series in one folder, as one series (Needs attention → Same match). The work is app/scanner/merging.py's."""

from collections.abc import Iterable, Sequence

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.common import Route
from app.api.filters import get_visible_or_404
from app.db import get_db
from app.i18n import t
from app.models import Series
from app.users import manage

router = APIRouter(prefix="/api", route_class=Route)
MAX_SERIES = 200


def _only_visible(db: Session, request: Request, ids: Iterable[int]) -> None:
    """404 when one isn't there, or is in a library that's locked for whoever asks."""
    for sid in ids:
        get_visible_or_404(db, request, Series, sid)


@router.get("/merge-series", dependencies=[manage])
def merge_info(
    request: Request, ids: list[int] = Query(min_length=2, max_length=MAX_SERIES), db: Session = Depends(get_db)
) -> dict:
    """For the dialog: the folder's name to start with ("[author] title"), the library folder it will be in (root), and
    whether they can be moved (can_merge, else the reason)."""
    from app.scanner import merging

    _only_visible(db, request, ids)
    try:
        return merging.info(db, ids)
    except merging.CannotMerge as e:
        raise HTTPException(400, str(e)) from None


class MergeBody(BaseModel):
    ids: Sequence[int] = Field(min_length=2, max_length=MAX_SERIES)
    name: str = Field(max_length=500)


@router.post("/merge-series", dependencies=[manage])
def merge_series(body: MergeBody, request: Request, db: Session = Depends(get_db)) -> dict:
    """Make the folder and move these series into it: they become one series ({id, folder, moved})."""
    from app.scanner import merging, walker

    _only_visible(db, request, body.ids)
    db.close()  # the move uses its own session, and may wait for a scan first
    try:
        return merging.merge_series(body.ids, body.name)
    except merging.CannotMerge as e:
        raise HTTPException(400, str(e)) from None
    except walker.Busy as e:
        raise HTTPException(409, str(e)) from None
    except KeyError:  # deleted while this waited
        raise HTTPException(404, t("Series not found")) from None
