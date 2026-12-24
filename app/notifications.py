"""Notifications (#513): what the app and plugins tell people, kept in each one's inbox until they read or delete it.

    from app import notifications
    notifications.send(db, "updates", N_("MangaVibe {version} is out"), values={"version": "1.9"}, key="app")

A plugin sends with ctx.notify(), which fills in who sent it. A notification goes to one person (a user id),
everyone ("all") or the admins ("admins"); for several people it's a row each (models.Notification), so each
reads and deletes their own. Sending again with the same `key` replaces that person's earlier one, unread again,
instead of adding another: "MangaVibe 1.9 is out" replaces "1.8 is out", "3 new series" becomes "5 new series".

Texts are English with {name} placeholders, marked N_(), and `values` fills them in, so each person reads it in
their language (a plugin's texts come from its own i18n/<lang>.po, else stay English). A title can be a pair
(singular, plural): values["n"] picks the form, e.g. (N_("{n} new series"), N_("{n} new series")).

Categories: the app's own (CATEGORIES) and the ones plugins declare (Plugin.notification_categories), named
"<plugin id>.<key>". Read ones go after KEEP_DAYS (prune(), once a day); a removed account's with it (users.forget).
"""

import logging
import re
import threading
import time
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import update
from sqlalchemy.dialects.sqlite import insert

from app.i18n import N_, catalog, current as current_language, fill
from app.models import Notification
from app.times import iso_seconds, now

if TYPE_CHECKING:  # types only: app.plugins imports this module
    from sqlalchemy.orm import Session

    from app.plugins import Plugin

log = logging.getLogger("mangavibe.notifications")

# the app's own categories, in the order the inbox shows them: key -> (label, icon)
CATEGORIES = {
    "updates": (N_("Updates"), "download"),  # a new MangaVibe, plugin updates
    "plugins": (N_("Plugins"), "blocks"),  # a plugin failed, was switched off...
    "library": (N_("Library"), "books"),  # new series and books after a scan
    "problems": (N_("Problems"), "alert"),  # duplicates, unreadable files, failed scans and backups
    "backups": (N_("Backups"), "upload"),  # an automatic backup was made (#594)
}
KEEP_DAYS = 90  # read notifications older than this are removed
MAX_TITLE = 200
MAX_BODY = 2000
MAX_KEY = 200
MAX_LINK = 2000
KEY_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")  # a plugin's category key
# where clicking one goes: an address in the app (#/series/3, /api/...) or a web page; never javascript: or //host,
# and no backslash anywhere (a browser reads /\host as //host)
LINK = re.compile(r"^(#/|/(?![/\\])|https?://)[^\s\\]*$", re.I)
Recipients = str | int  # "all", "admins" or a user id


def _plugin_categories(plugin: "Plugin") -> dict[str, tuple[str, str]]:
    """A plugin's own categories ({key, label, icon} each), by their full name "<plugin id>.<key>"; bad ones are
    left out with a warning."""
    out: dict[str, tuple[str, str]] = {}
    for c in getattr(plugin, "notification_categories", None) or []:
        key = c.get("key") if isinstance(c, dict) else None
        if not isinstance(key, str) or not KEY_NAME.match(key):
            log.warning("Plugin %s: a notification category needs a key of a-z, 0-9, - and _: %r", plugin.id, c)
            continue
        label = c.get("label") or key
        out[f"{plugin.id}.{key}"] = (str(label), str(c.get("icon") or ""))
    return out


def categories() -> dict[str, tuple[str, str]]:
    """Every category: the app's, then the switched-on plugins' ({name: (label, icon)})."""
    from app.plugins import manager

    out = dict(CATEGORIES)
    for p in manager.enabled():
        out.update(_plugin_categories(p))
    return out


def category_of(category: str, plugin: "Plugin | None" = None) -> str:
    """The full name of a category a sender gives: one of the app's, or (from a plugin) one of its own by its key
    or full name. ValueError for any other."""
    if category in CATEGORIES:
        return category
    if plugin is not None:
        own = _plugin_categories(plugin)
        for name in (f"{plugin.id}.{category}", category):
            if name in own:
                return name
    raise ValueError(
        f"Not a notification category: {category!r} (one of {', '.join(CATEGORIES)}, or the plugin's own "
        "notification_categories)"
    )


def recipients(db: "Session", to: Recipients) -> list[int]:
    """The user ids `to` means: "all" (every account), "admins" or one user id. Without accounts it's the owner.
    The accounts come from the plugin that keeps them (manager.list_users, which raises when it can't list them)."""
    from app import users
    from app.plugins import manager

    if isinstance(to, bool) or not isinstance(to, (int, str)):
        raise ValueError(f"Send a notification to 'all', 'admins' or a user id, not {to!r}")
    if isinstance(to, int):
        if manager.find_user(db, to) is None:  # a row nobody could ever see (or prune: it's never read)
            raise ValueError(f"No account has the id {to}")
        return [to]
    if to not in ("all", "admins"):
        raise ValueError(f"Send a notification to 'all', 'admins' or a user id, not {to!r}")
    try:
        people = manager.list_users(db) or [users.OWNER]  # accounts on but none made yet: the owner uses the app
    except LookupError as e:  # an accounts plugin from before Plugin API 73 can't list them
        raise ValueError(f"The accounts can't be listed: {e}") from e
    return [u.id for u in people if to == "all" or u.can_manage]


MUTED = "notifications_muted"  # each person's own setting (users.personal_key_for): the categories they don't get
MAX_MUTED = 200
CATEGORY_NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,119}$")


def _names(found: object) -> set[str]:
    return {c for c in found if isinstance(c, str)} if isinstance(found, list) else set()


def muted(db: "Session", user_id: int) -> set[str]:
    """The categories this person muted (step 5 of #513): nothing new in them reaches them. Their own only: unlike
    the app's personal settings, the owner's choice is nobody else's default."""
    return muted_of(db, [user_id]).get(user_id, set())


def muted_of(db: "Session", user_ids: Iterable[int]) -> dict[int, set[str]]:
    """{user id: muted categories} for several people, in one query (send() asks for everyone it sends to)."""
    from app import users
    from app.models import Setting

    keys = {users.personal_key_for(uid, MUTED): uid for uid in user_ids}
    if not keys:
        return {}
    rows = db.query(Setting.key, Setting.value).filter(Setting.key.in_(list(keys))).all()
    return {keys[k]: _names(v) for k, v in rows}


def set_muted(db: "Session", user_id: int, names: Iterable[str]) -> list[str]:
    """Save the categories this person mutes, at most MAX_MUTED. Only categories there are: the app's, the running
    plugins', the ones their notifications have, and ones they muted before (a plugin that's off keeps its mute);
    other names are left out. Not committed."""
    from app import users
    from app.db import set_setting

    known = set(categories()) | muted(db, user_id)
    known |= {c for (c,) in db.query(Notification.category).filter(Notification.user_id == user_id).distinct()}
    found = sorted({c for c in names if isinstance(c, str) and CATEGORY_NAME.match(c) and c in known})
    if len(found) > MAX_MUTED:
        raise ValueError(f"At most {MAX_MUTED} muted categories")
    set_setting(db, users.personal_key_for(user_id, MUTED), found)
    return found


def _text(value: object, most: int, what: str) -> str:
    """The text as given (a title or body is a msgid: cut or changed, its translation wouldn't be found)."""
    if not isinstance(value, str):
        raise ValueError(f"A notification's {what} is text, not {value!r}")
    if len(value) > most:
        raise ValueError(f"A notification's {what} is at most {most} characters, not {len(value)}")
    return value


def send(
    db: "Session",
    category: str,
    title: str | tuple[str, str],
    body: str = "",
    link: str = "",
    to: Recipients = "admins",
    key: str | None = None,
    values: dict | None = None,
    plugin: "Plugin | None" = None,
) -> int:
    """Put a notification in the inbox of everyone `to` means; how many it reached. Not committed. `plugin`: the
    sender (ctx.notify gives it), else the app. ValueError for a category, link or recipients it doesn't know.

    Someone who muted the category isn't reached (not counted): nothing new is added for them. A notification with
    this `key` they have already is still brought up to date ("1.8 is out" becoming "1.9 is out"), as read or unread
    as it was, so it never stays behind; muting doesn't delete what they have."""
    category = category_of(category, plugin)
    if isinstance(title, str):
        singular, plural = _text(title, MAX_TITLE, "title"), None
    elif isinstance(title, (tuple, list)) and len(title) == 2:
        singular, plural = _text(title[0], MAX_TITLE, "title"), _text(title[1], MAX_TITLE, "title")
    else:
        raise ValueError(f"A notification's title is a text or a pair (singular, plural), not {title!r}")
    if not singular.strip():
        raise ValueError("A notification needs a title")
    body = _text(body, MAX_BODY, "body")
    link = _text(link, MAX_LINK, "link").strip()
    if link and not LINK.match(link):
        raise ValueError(f"A notification's link is an address in the app (#/...) or a web page, not {link!r}")
    if key is not None and not _text(key, MAX_KEY, "key").strip():
        key = None
    if values is not None and not isinstance(values, dict):
        raise ValueError(f"A notification's values are a dict, not {values!r}")
    clean = {str(k): v if isinstance(v, (int, float, str)) else str(v) for k, v in (values or {}).items()}
    sender = plugin.id if plugin is not None else ""
    everyone = recipients(db, to)
    mutes = muted_of(db, everyone)
    people = [uid for uid in everyone if category not in mutes.get(uid, ())]
    quiet = [uid for uid in everyone if category in mutes.get(uid, ())]
    fields = {
        "category": category,
        "title": singular,
        "plural": plural,
        "body": body,
        "values": clean or None,
        "link": link,
        "created_at": now(),
        "read_at": None,
    }
    for uid in people:
        row = {"user_id": uid, "plugin": sender, "key": key, **fields}
        if key is None:
            db.execute(insert(Notification).values(**row))
        else:  # one statement, so two senders at once can't both add one (the unique index on user, plugin, key)
            db.execute(
                insert(Notification)
                .values(**row)
                .on_conflict_do_update(index_elements=["user_id", "plugin", "key"], set_=fields)
            )
    if key is not None and quiet:  # muted: only what they have is brought up to date, its read state kept
        same = {k: v for k, v in fields.items() if k not in ("created_at", "read_at")}
        db.execute(
            update(Notification)
            .where(Notification.user_id.in_(quiet), Notification.plugin == sender, Notification.key == key)
            .values(**same)
        )
    if key is not None:  # a replaced row this session already holds is read again (sessions don't expire on commit)
        touched = set(everyone)
        for obj in list(db.identity_map.values()):
            if isinstance(obj, Notification) and obj.plugin == sender and obj.key == key and obj.user_id in touched:
                db.expire(obj)
    db.flush()
    return len(people)


# --- what the inbox shows ---------------------------------------------------------------------------


def _iso(d: datetime | None) -> str | None:
    return None if d is None else iso_seconds(d)


def said(n: Notification) -> tuple[str, str]:
    """Its title and body in the current language, the values put in."""
    words = catalog(current_language())
    values = dict(n.values or {})
    count = values.get("n")
    if n.plural and isinstance(count, (int, float)):
        title = words.ngettext(n.title, n.plural, count)
    else:
        title = words.gettext(n.title)
    return fill(title, values), fill(words.gettext(n.body), values) if n.body else ""


def as_dict(n: Notification) -> dict:
    title, body = said(n)
    return {
        "id": n.id,
        "category": n.category,
        "title": title,
        "body": body,
        "link": n.link or "",
        "plugin": n.plugin or "",
        "key": n.key,  # with plugin "": the app's own, e.g. "app" (a new version: the panel's Update now)
        "created_at": _iso(n.created_at),
        "read": n.read_at is not None,
    }


def category_list(names: Iterable[str] = ()) -> list[dict]:
    """The categories as the inbox lists them, in the current language: every known one, then any other a
    notification still has (a plugin that's gone or off), under its own name."""
    words = catalog(current_language())
    known = categories()
    out = [{"key": k, "label": words.gettext(label), "icon": icon} for k, (label, icon) in known.items()]
    out += [{"key": k, "label": k, "icon": ""} for k in dict.fromkeys(names) if k not in known]
    return out


# --- upkeep -----------------------------------------------------------------------------------------


def prune(db: "Session", days: int = KEEP_DAYS) -> int:
    """Remove the read notifications older than `days`; how many. Committed."""
    before = now() - timedelta(days=days)
    gone = db.query(Notification).filter(Notification.read_at < before).delete(synchronize_session=False)
    db.commit()
    return gone


def forget(db: "Session", user_id: int) -> None:
    """A removed account's notifications (users.forget). Not committed."""
    db.query(Notification).filter(Notification.user_id == user_id).delete(synchronize_session=False)


def daily_loop() -> None:
    """Background thread: prune() once a day."""
    from app import db as database

    while True:
        try:
            with database.SessionLocal() as s:
                gone = prune(s)
            if gone:
                log.info("Removed %d read notifications older than %d days", gone, KEEP_DAYS)
        except Exception:
            log.exception("Removing old notifications failed")
        time.sleep(24 * 3600)


def start() -> None:
    threading.Thread(target=daily_loop, daemon=True, name="notifications-upkeep").start()
