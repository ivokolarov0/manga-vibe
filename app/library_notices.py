"""The library's and the problems' notifications (#513, step 4): what the app tells people after a scan, and admins
when something broke.

- New series and books (category library, to everyone who may see them): after a scan added some, each person gets
  "3 new series" and "12 new books" counting only the series they may see (their libraries, their content limit),
  so nobody learns about a library they can't open. While one is unread, the next scan's add to it.
- New problems in Needs attention (category problems, to the admins): the lists that ask for it (`notify`, a title
  in their spec: the built-in Errors and Duplicates) are compared with what was last seen, per admin; new rows are
  told ("2 new files can't be read"), and add up while unread. The first look only remembers what's there: an
  upgrade doesn't announce every old problem.
- A failed scan and a library folder that isn't there (problems, admins): told once, taken back when it's fixed.
- A plugin that didn't load or start (category plugins, admins): told once per error, taken back when it starts.

Every function opens its own session or takes the caller's, and never raises: a scan or a start must not fail
because of its notification.
"""

import logging
import threading
from collections.abc import Iterable
from typing import TYPE_CHECKING

from app import notifications
from app.i18n import N_, Nn_
from app.models import Notification

if TYPE_CHECKING:  # types only: importing these here would import half the app
    from sqlalchemy.orm import Session

log = logging.getLogger("mangavibe.library_notices")

NAMES = 3  # series named in a notification's body; more are "and more"
MAX_KEPT = 5000  # attention rows remembered per admin and list
ATTENTION_SEEN = "attention_notified"  # {user id: {list key: [row keys]}}
FOLDERS_SENT = "folders_missing_notified"  # [library ids]
PLUGINS_SENT = "plugins_failed_notified"  # {plugin id or file: error}


def _row(db: "Session", user_id: int, key: str) -> Notification | None:
    return (
        db.query(Notification)
        .filter(Notification.user_id == user_id, Notification.plugin == "", Notification.key == key)
        .one_or_none()
    )


def _withdraw(db: "Session", key: str) -> None:
    db.query(Notification).filter(Notification.plugin == "", Notification.key == key).delete(synchronize_session=False)


def _grow(
    db: "Session",
    user_id: int,
    category: str,
    key: str,
    title: str | tuple[str, str],
    link: str,
    n: int,
    names: Iterable[str],
) -> None:
    """Tell `user_id` about `n` more things (named after `names`): added to their notification `key` while it's
    unread, else a new count. The body names the newest few."""
    row = _row(db, user_id, key)
    old = (row.values or {}) if row is not None and row.read_at is None else {}  # read: a new count
    total = n + int(old.get("n") or 0)
    seen = list(dict.fromkeys([*names, *[x for x in str(old.get("all") or "").split("\n") if x]]))
    shown = ", ".join(seen[:NAMES])
    body = N_("{names} and more") if len(seen) > NAMES else N_("{names}")
    values = {"n": total, "names": shown, "all": "\n".join(seen[: NAMES + 1])}
    notifications.send(db, category, title, body, link, to=user_id, key=key, values=values)


# ---------------------------------------------------------------- new series and books


def books_added(event: dict) -> None:
    """After a scan added books (walker._tell_news, the event on_books_added gets): each person's new series and
    books, of what they may see."""
    from app import db as database
    from app.api.common import display_title
    from app.api.filters import visible_series_for
    from app.models import Series
    from app.plugins import manager

    try:
        with database.SessionLocal() as db:
            added = event.get("books") or []
            ids = {int(b["series"]) for b in added}
            series = {s.id: s for s in db.query(Series).filter(Series.id.in_(ids))} if ids else {}
            link = "#/p/new-books" if manager.get("new-books") else "#/library?sort=added"
            for uid in notifications.recipients(db, "all"):
                conds = visible_series_for(db, uid)
                seen = {i for (i,) in db.query(Series.id).filter(Series.id.in_(ids), *conds)} if ids else set()
                # a series gone since (a rescan, the watcher) is left out, not a KeyError that skips everyone
                firsts = dict.fromkeys(b["series"] for b in added if b["new_series"])
                new_series = [series[i] for i in firsts if i in series and i in seen]
                books = [b for b in added if not b["new_series"] and b["series"] in seen]
                if new_series:
                    _grow(
                        db,
                        uid,
                        "library",
                        "new-series",
                        Nn_("{n} new series", "{n} new series"),
                        link,
                        len(new_series),
                        [display_title(s) for s in new_series],
                    )
                if books:
                    names = [display_title(series[i]) for i in dict.fromkeys(b["series"] for b in books) if i in series]
                    _grow(
                        db, uid, "library", "new-books", Nn_("{n} new book", "{n} new books"), link, len(books), names
                    )
            db.commit()
    except Exception:
        log.exception("Could not tell about the new books")


# ---------------------------------------------------------------- Needs attention


_attention_lock = threading.Lock()  # two scans ending together: one reads and writes ATTENTION_SEEN at a time


def attention_news(db: "Session") -> None:
    """After a full scan: the new rows of the Needs attention lists that ask to be told (`notify`), per admin.
    Committed. What's remembered: the rows' keys, ignored ones too (un-ignoring one isn't news), sorted and at most
    MAX_KEPT; a row past that window is never told (else it would be "new" after every scan). Only the admins of now
    are kept: one made admin again later starts with a silent first look."""
    from app import users
    from app.api.attention import _ignored, attention_index, attention_lists
    from app.db import get_setting, set_setting
    from app.plugins import background_request, manager

    with _attention_lock:
        try:
            lists = [(p, spec) for p, spec in attention_lists() if spec.get("notify")]
            if not lists:
                return
            state = get_setting(db, ATTENTION_SEEN, {}) or {}
            skip = _ignored(db)
            kept: dict[str, dict] = {}
            for uid in notifications.recipients(db, "admins"):
                who = manager.find_user(db, uid) or users.User(uid)
                mine = dict(state.get(str(uid)) or {})
                with users.acting_as(who):
                    for p, spec in lists:
                        rows = attention_index(p, spec, db, background_request(who))
                        names = {str(r["key"]): str(r.get("series") or "") for r in rows if r.get("key")}
                        window = sorted(names)[:MAX_KEPT]
                        before = mine.get(spec["key"])
                        mine[spec["key"]] = window
                        if before is None:
                            continue  # the first look: what's there now isn't news
                        prev = set(before)
                        new = [k for k in window if k not in prev and k not in skip]
                        if new:
                            title = spec["notify"]
                            _grow(
                                db,
                                uid,
                                "problems",
                                f"attention:{spec['key']}",
                                tuple(title) if isinstance(title, (list, tuple)) else str(title),
                                f"#/settings/attention/{spec['key']}",
                                len(new),
                                [names[k] for k in new if names[k]],
                            )
                kept[str(uid)] = mine
            set_setting(db, ATTENTION_SEEN, kept)
            db.commit()
        except Exception:
            log.exception("Could not tell about new problems in Needs attention")
            db.rollback()


# ---------------------------------------------------------------- scans and folders


def scan_ended(ok: bool) -> None:
    """A full scan ended: a failed one is told to the admins (once), a good one takes that back."""
    from app import db as database

    try:
        with database.SessionLocal() as db:
            if ok:
                _withdraw(db, "scan-failed")
            elif (
                not db.query(Notification).filter(Notification.plugin == "", Notification.key == "scan-failed").count()
            ):
                notifications.send(
                    db,
                    "problems",
                    N_("A library scan failed"),
                    N_("Some series may be missing or out of date. The log says why; scanning again may help."),
                    "#/settings/library",
                    to="admins",
                    key="scan-failed",
                )
            db.commit()
    except Exception:
        log.exception("Could not tell about the scan")


def folders_checked(db: "Session", checked: dict[int, str], missing: set[int], everything: bool = False) -> None:
    """After a scan looked at these libraries ({id: name}): the ones whose folder wasn't there are told to the
    admins once (it may just be unmounted), and taken back once it's there again. `everything`: the scan looked at
    every library, so one that was told about and isn't one any more (removed) is taken back too. Committed."""
    from app.db import get_setting, set_setting

    try:
        sent = set(get_setting(db, FOLDERS_SENT, []) or [])
        if everything:
            for gone in sent - set(checked):
                _withdraw(db, f"folder-missing:{gone}")
            sent &= set(checked)
        for lib_id, name in checked.items():
            key = f"folder-missing:{lib_id}"
            if lib_id in missing and lib_id not in sent:
                reached = notifications.send(
                    db,
                    "problems",
                    N_("The folder of {library} isn't there"),
                    N_("Is it mounted? Its series are kept until it's back."),
                    "#/settings/library",
                    to="admins",
                    key=key,
                    values={"library": name},
                )
                if reached:  # every admin muted Problems: told at a scan after one turns them on again
                    sent.add(lib_id)
            elif lib_id not in missing and lib_id in sent:
                _withdraw(db, key)
                sent.discard(lib_id)
        set_setting(db, FOLDERS_SENT, sorted(sent))
        db.commit()
    except Exception:
        log.exception("Could not tell about the library folders")
        db.rollback()


# ---------------------------------------------------------------- plugins


def plugin_failed(db: "Session", name: str, label: str, error: str) -> None:
    """A plugin (`name`: its id, or the file that didn't load) failed to load or start: told to the admins, once per
    error. Committed."""
    from app.db import get_setting, set_setting

    try:
        sent = dict(get_setting(db, PLUGINS_SENT, {}) or {})
        first = (error or "").strip().splitlines()[0][:300] if (error or "").strip() else ""
        if sent.get(name) == first:
            return
        reached = notifications.send(
            db,
            "plugins",
            N_("{plugin} didn't start"),
            N_("{error}") if first else "",
            "#/settings/plugins",
            to="admins",
            key=f"plugin-failed:{name}",
            values={"plugin": label, "error": first},
        )
        if reached:  # every admin muted Plugins: told at a start after one turns them on again
            sent[name] = first
            set_setting(db, PLUGINS_SENT, sent)
        db.commit()
    except Exception:
        log.exception("Could not tell that plugin %s failed", name)
        db.rollback()


def plugin_load_errors(db: "Session", errors: dict[str, str]) -> None:
    """The plugin files that didn't load ({file: error}, at the start and after Reload plugins): each told once, and
    the ones that load now taken back. Kept as "file:<name>", apart from the plugins that failed in on_start."""
    from app.db import get_setting

    try:
        for name, error in errors.items():
            plugin_failed(db, f"file:{name}", name, error)
        for name in [n for n in (get_setting(db, PLUGINS_SENT, {}) or {}) if n.startswith("file:")]:
            if name[len("file:") :] not in errors:
                plugin_started(db, name)
    except Exception:  # never stops the start or Reload plugins
        log.exception("Could not tell about the plugin files that didn't load")
        db.rollback()


def plugins_running(db: "Session", enabled: set[str]) -> None:
    """After every enabled plugin was started: the failures of plugins that aren't enabled any more (switched off,
    uninstalled) go, so they're neither left in the inbox nor kept as already told. Files that didn't load are
    plugin_load_errors'. Committed."""
    from app.db import get_setting

    try:
        for name in list(get_setting(db, PLUGINS_SENT, {}) or {}):
            if not name.startswith("file:") and name not in enabled:
                plugin_started(db, name)
    except Exception:
        log.exception("Could not take back the failures of plugins that are off")
        db.rollback()


def plugin_started(db: "Session", name: str) -> None:
    """The plugin started after all: its failure notification goes. Committed."""
    from app.db import get_setting, set_setting

    try:
        sent = dict(get_setting(db, PLUGINS_SENT, {}) or {})
        if name not in sent:
            return
        del sent[name]
        _withdraw(db, f"plugin-failed:{name}")
        set_setting(db, PLUGINS_SENT, sent)
        db.commit()
    except Exception:
        log.exception("Could not take back plugin %s's failure", name)
        db.rollback()
