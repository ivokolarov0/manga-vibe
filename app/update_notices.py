"""The Updates notifications (#513, step 3): a new MangaVibe version, and plugin updates, in the admins' inboxes.

They replace the big box a new version used to show. Each is one notification per admin (key "app" and "plugins",
sent by the app), kept in step with what's offered by sync_app() and sync_plugins(): sent once for a version (the
same version found again doesn't mark it unread again), replaced by a newer one, and taken back when nothing is
offered any more (skipped, installed, the channel changed, a failed install). The panel gives the app's one Update
now, Skip this version and Later (notifications.js); both link to where Settings has the same buttons.

Called after anything that changes the offer: the daily checks, Check now, the channel, Skip and Unskip, a plugin's
update, the "Check for updates every day" setting, and the start: a version that was installed is no longer offered,
and one that didn't start is marked failed by docker/entrypoint.sh or desktop/launcher.py before the app starts (a
download that failed leaves it offered: Update now tries again). With update checks off (that setting, or
AUTO_UPDATE=0) there are none, as there was no box. Never raises: an update check must not fail because of its
notification.

What was sent is remembered with whom it reached (APP_SENT, PLUGINS_SENT: {"what", "to": [user ids]}): an admin made
later gets it at the next sync, and one who deleted it doesn't get it back.
"""

import logging
from typing import TYPE_CHECKING

from app import config, notifications
from app.i18n import N_, Nn_
from app.models import Notification

if TYPE_CHECKING:  # types only: importing these here would import half the app
    from sqlalchemy.orm import Session

log = logging.getLogger("mangavibe.update_notices")

APP_KEY = "app"
PLUGINS_KEY = "plugins"
APP_SENT = "update_notified"  # the setting: {"what": the version's sha, "to": [the admins it was sent to]}
PLUGINS_SENT = "plugin_updates_notified"  # the setting: {"what": "name@version,...", "to": [...]}


def _withdraw(db: "Session", key: str) -> None:
    """Take the app's notification with this key back from everyone."""
    db.query(Notification).filter(Notification.plugin == "", Notification.key == key).delete(synchronize_session=False)


def checks_on(db: "Session") -> bool:
    """Whether MangaVibe looks for updates: AUTO_UPDATE isn't 0 and Settings → Updates' "Check for updates every
    day" is on. Off, nothing is announced (and what was is taken back), as the box didn't show then."""
    from app.db import get_setting

    return bool(config.AUTO_UPDATE) and get_setting(db, "auto_update", True) is not False


def _sent(db: "Session", key: str) -> dict:
    from app.db import get_setting

    found = get_setting(db, key)
    return found if isinstance(found, dict) else {"what": None, "to": []}


def _announce(
    db: "Session",
    setting: str,
    what: str,
    key: str,
    title: str | tuple[str, str],
    body: str,
    link: str,
    values: dict,
) -> None:
    """Send the app's notification `key` to the admins who haven't had `what` yet: all of them when it's news, else
    only the ones made admin since (one who deleted it isn't sent it again). Remembers whom it reached."""
    from app.db import set_setting

    sent = _sent(db, setting)
    admins = notifications.recipients(db, "admins")
    had = set(sent["to"]) if sent["what"] == what else set()
    for uid in admins:  # one who muted Updates isn't reached, so not kept: unmuted, the next sync tells them
        if uid not in had and notifications.send(db, "updates", title, body, link, to=uid, key=key, values=values):
            had.add(uid)
    set_setting(db, setting, {"what": what, "to": sorted(had)})


def app_offer(db: "Session") -> dict | None:
    """The version Settings → Updates offers now (updater.info's `available`), unless it's skipped or failed."""
    from app import updater
    from app.db import get_setting

    if not updater.supported():
        return None
    chan = get_setting(db, "update_channel", "stable")
    found = updater.info(get_setting(db, "update_skipped"), chan if chan in updater.CHANNELS else "stable")
    a = found["available"]
    return None if not a or a["skipped"] or a["failed"] else {**a, "install": found["install"]}


def _app_body(a: dict) -> str:
    if not a.get("needs_image"):
        return N_("Update now, skip this version, or update later from Settings → Updates.")
    if a["install"] == "windows":
        return N_("It needs a new installer: see Settings → Updates.")
    if a["install"] in ("mac", "linux"):
        return N_("It needs a new download of the app: see Settings → Updates.")
    return N_("It needs a new Docker image: see Settings → Updates.")


def sync_app(db: "Session") -> None:
    """The admins' "MangaVibe X is out" notification, in step with the offer. Committed."""
    from app.db import get_setting, set_setting

    try:
        a = app_offer(db) if checks_on(db) else None
        if a is None:
            if get_setting(db, APP_SENT) is not None:
                _withdraw(db, APP_KEY)
                set_setting(db, APP_SENT, None)
        else:
            _announce(
                db,
                APP_SENT,
                a["sha"],
                APP_KEY,
                N_("MangaVibe {version} is out"),
                _app_body(a),
                "#/settings/updates",
                {"version": a["short"]},
            )
        db.commit()
    except Exception:
        log.exception("Could not update the notification about a new version")
        db.rollback()


def plugin_offers(db: "Session") -> list[tuple[str, str]]:
    """The plugins with an update offered (not skipped): [(name, version)], by name."""
    from app import plugin_updates
    from app.plugins import manager

    out = []
    for p in manager.plugins.values():
        st = plugin_updates.info(db, p)
        if st["available"] and not st["skipped"]:
            out.append((p.name or p.id, str(st["latest"])))
    return sorted(out)


def sync_plugins(db: "Session") -> None:
    """The admins' "N plugin updates" notification, in step with the offers. A new one, or another version of
    one, sends it again (unread); one fewer (updated, skipped) only changes its text, as read as it was."""
    from app.db import get_setting, set_setting

    try:
        offers = plugin_offers(db) if checks_on(db) else []
        now = ",".join(f"{name}@{version}" for name, version in offers)
        sent = _sent(db, PLUGINS_SENT)
        before = (sent["what"] or "").split(",")
        if not offers:
            if get_setting(db, PLUGINS_SENT) is not None:
                _withdraw(db, PLUGINS_KEY)
                set_setting(db, PLUGINS_SENT, None)
            db.commit()
            return
        names = ", ".join(f"{name} {version}" for name, version in offers)
        values = {"n": len(offers), "names": names}
        if now != sent["what"] and not set(now.split(",")) - set(before):
            # only fewer: the same news, shorter, for whoever has it (read stays read); the same "what" for _announce
            db.query(Notification).filter(Notification.plugin == "", Notification.key == PLUGINS_KEY).update(
                {"values": values}, synchronize_session=False
            )
            set_setting(db, PLUGINS_SENT, {**sent, "what": now})
        _announce(
            db,
            PLUGINS_SENT,
            now,
            PLUGINS_KEY,
            Nn_("{n} plugin update", "{n} plugin updates"),
            N_("New versions: {names}"),
            "#/settings/plugins",
            values,
        )
        db.commit()
    except Exception:
        log.exception("Could not update the notification about plugin updates")
        db.rollback()
