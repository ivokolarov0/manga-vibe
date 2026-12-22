"""Times. The app works in UTC. SQLite keeps no time zone, so a stored time comes back without one ("naive"): it's
UTC. Compare a stored time with now() only through aware(), or with stored_now() as it is."""

from datetime import UTC, datetime
from typing import overload


def now() -> datetime:
    return datetime.now(UTC)


def stored_now() -> datetime:
    """Now the way a stored time comes back: UTC, without its time zone."""
    return now().replace(tzinfo=None)


@overload
def aware(d: datetime) -> datetime: ...
@overload
def aware(d: None) -> None: ...
def aware(d: datetime | None) -> datetime | None:
    """A stored time with its time zone."""
    return d if d is None or d.tzinfo else d.replace(tzinfo=UTC)


def stored_time(value: datetime | str) -> datetime:
    """A time, or an ISO text of one ("2026-12-22T10:00:00Z"), the way it's stored: UTC, without its time zone.
    One without a time zone is UTC already."""
    d = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    return (d.astimezone(UTC) if d.tzinfo else d).replace(tzinfo=None)


def iso_seconds(d: datetime) -> str:
    """A time as text for a page: "2026-12-22T10:00:00Z"."""
    return aware(d).isoformat(timespec="seconds").replace("+00:00", "Z")
