"""The person's own notifications (#513; app/notifications.py sends them). Everyone sees and changes only theirs.

- GET /api/notifications?category=&limit=: the newest first, the categories (in the person's language), and how
  many are unread in each (`unread`, `unread_total`); limit=0 gives only the counts (the bell polls that), and
  `version`, which changes whenever the inbox does (added, replaced, read, deleted).
- POST /api/notifications/{id}/read, POST /api/notifications/read (?category=: only that one's): mark read.
- DELETE /api/notifications/{id}, DELETE /api/notifications (?category=: only that one's): delete.
- GET / PUT /api/notifications/muted {"categories": [...]}: the categories the person doesn't get (step 5);
  GET /api/notifications has them too (`muted`).
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Query as Rows, Session

from app import notifications, users
from app.api.common import Route
from app.db import get_db
from app.models import Notification, now

router = APIRouter(route_class=Route)


def _mine(db: Session, category: str | None = None) -> Rows[Notification]:
    q = db.query(Notification).filter(Notification.user_id == users.current_id())
    return q.filter(Notification.category == category) if category else q


def _one(db: Session, notification_id: int) -> Notification:
    n = _mine(db).filter(Notification.id == notification_id).one_or_none()
    if n is None:  # someone else's is as missing as one that isn't there
        raise HTTPException(404, "Notification not found")
    return n


@router.get("/api/notifications")
def list_notifications(
    category: str | None = None, limit: int = Query(100, ge=0, le=500), db: Session = Depends(get_db)
) -> dict:
    """The person's notifications, newest first, with the unread counts per category."""
    counts = dict(
        _mine(db)
        .filter(Notification.read_at.is_(None))
        .with_entities(Notification.category, func.count())
        .group_by(Notification.category)
        .all()
    )
    rows = _mine(db, category).order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit).all()
    names = [c for (c,) in _mine(db).with_entities(Notification.category).distinct()]
    # changes whenever the inbox does: one added (the newest id), replaced by key (its time), deleted (how many),
    # read (the unread count), its values changed in place ("2 plugin updates" becoming 1: their length). The bell's
    # poll compares it, so an open panel or page knows to load again
    total, newest, latest, sizes = (
        _mine(db)
        .with_entities(
            func.count(),
            func.max(Notification.id),
            func.max(Notification.created_at),
            func.total(func.length(Notification.values)),
        )
        .one()
    )
    unread_total = sum(counts.values())
    when = latest.isoformat() if latest else ""
    muted = sorted(notifications.muted(db, users.current_id()))
    return {
        "items": [notifications.as_dict(n) for n in rows],
        "categories": notifications.category_list(names),
        "unread": counts,
        "unread_total": unread_total,
        # the mutes too: switched on another device, an open page's switches follow
        "version": f"{total}.{newest or 0}.{when}.{unread_total}.{int(sizes or 0)}.{','.join(muted)}",
        "muted": muted,
    }


class MutedBody(BaseModel):
    categories: list[str] = Field(max_length=notifications.MAX_MUTED)


@router.get("/api/notifications/muted")
def get_muted(db: Session = Depends(get_db)) -> dict:
    return {"categories": sorted(notifications.muted(db, users.current_id()))}


@router.put("/api/notifications/muted")
def put_muted(body: MutedBody, db: Session = Depends(get_db)) -> dict:
    """The categories the person doesn't want: nothing new in them reaches them (what they have stays, kept up to
    date). Names that aren't a category there is (the app's, a running plugin's, one of their notifications', one
    they muted before) are left out."""
    found = notifications.set_muted(db, users.current_id(), body.categories)
    db.commit()
    return {"categories": found}


@router.post("/api/notifications/{notification_id}/read")
def read_one(notification_id: int, db: Session = Depends(get_db)) -> dict:
    n = _one(db, notification_id)
    if n.read_at is None:
        n.read_at = now()
        db.commit()
    return {"ok": True}


@router.post("/api/notifications/read")
def read_all(category: str | None = None, db: Session = Depends(get_db)) -> dict:
    """Mark all of the person's as read, or one category's."""
    done = (
        _mine(db, category).filter(Notification.read_at.is_(None)).update({"read_at": now()}, synchronize_session=False)
    )
    db.commit()
    return {"read": done}


@router.delete("/api/notifications/{notification_id}")
def delete_one(notification_id: int, db: Session = Depends(get_db)) -> dict:
    db.delete(_one(db, notification_id))
    db.commit()
    return {"deleted": 1}


@router.delete("/api/notifications")
def delete_all(category: str | None = None, db: Session = Depends(get_db)) -> dict:
    """Delete all of the person's, or one category's."""
    gone = _mine(db, category).delete(synchronize_session=False)
    db.commit()
    return {"deleted": gone}
