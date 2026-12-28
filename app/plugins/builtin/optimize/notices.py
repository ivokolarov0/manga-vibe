"""The notification at the end of what the owner started (#638): one per press of a button, for a series, a
library or everything. What happened is counted in the job while it runs (core.new_job)."""

import logging
from typing import Any

from app.plugins import Context
from app.plugins.sdk import N_, Nn_, Series, all_users, visible_series_for
from app.users import OWNER

log = logging.getLogger("mangavibe.plugin.optimize")

# kind -> the title when books got smaller and nothing went wrong, when they did but others failed or couldn't
# be written, when no book had anything to gain, and when none could be converted. "hidden" is "series" for
# someone who may not see it (a locked library): it doesn't name it
type Title = str | tuple[str, str]
TITLES: dict[str, tuple[Title, Title, Title, Title]] = {
    "series": (
        Nn_("{name} is optimized: {n} book, {size} saved", "{name} is optimized: {n} books, {size} saved"),
        Nn_(
            "{name} is only partly optimized: {n} book, {size} saved",
            "{name} is only partly optimized: {n} books, {size} saved",
        ),
        N_("{name} is optimized: no book could be made smaller"),
        N_("{name} couldn't be optimized"),
    ),
    "hidden": (
        Nn_("A series is optimized: {n} book, {size} saved", "A series is optimized: {n} books, {size} saved"),
        Nn_(
            "A series is only partly optimized: {n} book, {size} saved",
            "A series is only partly optimized: {n} books, {size} saved",
        ),
        N_("A series is optimized: no book could be made smaller"),
        N_("A series couldn't be optimized"),
    ),
    "library": (
        Nn_(
            "The library {name} is optimized: {n} book, {size} saved",
            "The library {name} is optimized: {n} books, {size} saved",
        ),
        Nn_(
            "The library {name} is only partly optimized: {n} book, {size} saved",
            "The library {name} is only partly optimized: {n} books, {size} saved",
        ),
        N_("The library {name} is optimized: no book could be made smaller"),
        N_("The library {name} couldn't be optimized"),
    ),
    "all": (
        Nn_("All series are optimized: {n} book, {size} saved", "All series are optimized: {n} books, {size} saved"),
        Nn_(
            "Not all series could be optimized: {n} book, {size} saved",
            "Not all series could be optimized: {n} books, {size} saved",
        ),
        N_("All series are optimized: no book could be made smaller"),
        N_("The series couldn't be optimized"),
    ),
}
FAILED = N_("Books that couldn't be optimized: {failed}")
FAILED_AND_BLOCKED = N_(
    "Books that couldn't be optimized: {failed}. Others weren't tried, because of a folder that can't be written, "
    "a full drive, an error, or Optimize being switched off for their library."
)


def size(n: float) -> str:
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def words(job: dict[str, Any], hidden: bool = False) -> tuple[Title, str]:
    """(title, body) for a job that is done: English texts for ctx.notify, their values filled in there."""
    books, failed, blocked = job["books"], len(job["failed"]), job["blocked"]
    done, partly, nothing, couldnt = TITLES["hidden" if hidden else job["kind"]]
    if books:
        title = partly if blocked or failed else done
    else:
        title = couldnt if blocked or failed else nothing
    if failed:
        return title, FAILED_AND_BLOCKED if blocked else FAILED
    return title, blocked


def send(ctx: Context, job: dict[str, Any]) -> None:
    """Tell the admins. The same series (or library, or everything) optimized again replaces its earlier one.
    A series in a locked library is named to nobody: an inbox shows without the password. Its link asks for it.
    (A library's name isn't a secret: its tab shows while it's locked.)"""
    one = job["kind"] == "series"
    values = {"n": job["books"], "size": size(max(0, job["saved"])), "failed": len(job["failed"])}
    try:
        for user in all_users(ctx.db) or [OWNER]:  # accounts are on but there are none yet: the owner
            if not user.can_manage:
                continue
            seen = ctx.db.query(Series.id).filter(Series.id == job["target"]) if one else None
            hidden = seen is not None and seen.filter(*visible_series_for(ctx.db, user)).first() is None
            title, body = words(job, hidden)
            ctx.notify(
                "library",
                title,
                body,
                link=f"#/series/{job['target']}" if one else "#/settings/plugin-optimize",
                to=user.id,
                key=f"{job['kind']}:{job['target'] or ''}",
                values=values if hidden else {**values, "name": job["name"]},
            )
        ctx.db.commit()
    except Exception:  # e.g. the accounts can't be listed: the next series is optimized all the same
        ctx.db.rollback()
        log.exception("No notification sent for %s", job["name"] or "every series")
