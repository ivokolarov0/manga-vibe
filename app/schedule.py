"""When something is due: a time of day on some days, or a cron expression (the automatic backups, #594).

Times are the server's (`TZ` in Docker, the computer's own in the apps), also when the clocks change: a time that is
skipped (02:30 when 02:00 becomes 03:00) comes as much later as the clocks moved, and one that comes twice counts
the first time only. So "every day at 02:30" is once on both of those days.

A cron expression has the usual five fields (minute, hour, day of the month, month, day of the week), each `*`, a
number, a range `1-5`, a list `1,4` or a step `*/15`; months and days of the week can be names (`jan`, `mon`) and
Sunday is 0 or 7. With both kinds of day given, either is enough, as in cron itself.
"""

from collections.abc import Callable
from datetime import date, datetime, time, timedelta, tzinfo, UTC
from typing import NamedTuple

from app.i18n import N_, t

DAYS_AHEAD = 366 * 9  # 29 February can be 8 years away (2096 to 2104)


class CronError(ValueError):
    """Not a cron expression; the text says why, in the language of the person asking."""


class Times(NamedTuple):
    """The hours and minutes something happens at, on the days `on` says yes to."""

    hours: tuple[int, ...]
    minutes: tuple[int, ...]
    on: Callable[[date], bool]


class _Field(NamedTuple):
    label: str
    low: int
    high: int
    names: tuple[str, ...] = ()  # the first is `low`


_FIELDS = (
    _Field(N_("minute"), 0, 59),
    _Field(N_("hour"), 0, 23),
    _Field(N_("day of the month"), 1, 31),
    _Field(N_("month"), 1, 12, ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")),
    _Field(N_("day of the week"), 0, 7, ("sun", "mon", "tue", "wed", "thu", "fri", "sat")),
)


def every_day(at: time) -> Times:
    return Times((at.hour,), (at.minute,), lambda d: True)


def every_week(at: time, weekday: int) -> Times:
    """`weekday`: 1 is Monday, 7 is Sunday."""
    return Times((at.hour,), (at.minute,), lambda d: d.isoweekday() == weekday)


def every_month(at: time, day: int) -> Times:
    """On that day of the month, or on the last one of a shorter month."""

    def on(d: date) -> bool:
        return d.day == day or (d.day < day and (d + timedelta(days=1)).day == 1)

    return Times((at.hour,), (at.minute,), on)


def _number(text: str, field: _Field) -> int:
    if text.lower() in field.names:
        return field.names.index(text.lower()) + field.low
    if text.isascii() and text.isdigit() and len(text) < 5 and field.low <= int(text) <= field.high:
        return int(text)
    raise CronError(
        t(
            "“{value}” isn't a {field}: use {min} to {max}.",
            value=text,
            field=t(field.label),
            min=field.low,
            max=field.high,
        )
    )


def _values(text: str, field: _Field) -> set[int]:
    """The numbers one field of a cron expression means."""
    out: set[int] = set()
    for part in text.split(","):
        span, slash, step_text = part.partition("/")
        first, dash, last = span.partition("-")
        low, high = field.low, field.high
        if span != "*":
            low = _number(first, field)
            high = _number(last, field) if dash else (field.high if slash else low)
            if field.high == 7 and high == 0 and low > 0:
                high = 7  # fri-sun
        step = int(step_text) if step_text.isascii() and step_text.isdigit() and len(step_text) < 5 else 0
        if low > high or (slash and step < 1):
            raise CronError(t("“{value}” isn't a valid {field}.", value=part, field=t(field.label)))
        out.update(range(low, high + 1, step or 1))
    return out


class Cron(NamedTuple):
    """What the five fields of a cron expression mean, the numbers in order (`weekdays`: 0 is Sunday)."""

    minutes: tuple[int, ...]
    hours: tuple[int, ...]
    days: tuple[int, ...]
    months: tuple[int, ...]
    weekdays: tuple[int, ...]
    either: bool  # both kinds of day were given: one of them is enough

    def on(self, d: date) -> bool:
        if d.month not in self.months:
            return False
        in_month, in_week = d.day in self.days, d.isoweekday() % 7 in self.weekdays
        return (in_month or in_week) if self.either else (in_month and in_week)


def read_cron(text: str) -> Cron:
    """A five-field cron expression. CronError when it isn't one, or when it never comes (31 February)."""
    parts = text.split()
    if len(parts) != len(_FIELDS):
        raise CronError(
            t(
                "A cron expression has five fields: minute, hour, day of the month, month and day of the week, "
                "for example {example}.",
                example="0 3 * * 1,4",
            )
        )
    minutes, hours, days, months, weekdays = (_values(p, f) for p, f in zip(parts, _FIELDS, strict=True))
    weekdays = {d % 7 for d in weekdays}  # 7 is Sunday too
    either = not parts[2].startswith("*") and not parts[4].startswith("*")
    found = Cron(
        minutes=tuple(sorted(minutes)),
        hours=tuple(sorted(hours)),
        days=tuple(sorted(days)),
        months=tuple(sorted(months)),
        weekdays=tuple(sorted(weekdays)),
        either=either,
    )
    if next_after(Times(found.hours, found.minutes, found.on), datetime.now(UTC)) is None:
        raise CronError(t("“{value}” is a day that never comes.", value=text.strip()))
    return found


def cron(text: str) -> Times:
    """When a cron expression says. CronError as read_cron()."""
    found = read_cron(text)
    return Times(found.hours, found.minutes, found.on)


def _moment(local: datetime, tz: tzinfo | None) -> datetime:
    """A time on the server's clock, in UTC (`tz` None: the computer's own time zone)."""
    return (local if tz is None else local.replace(tzinfo=tz)).astimezone(UTC)


def next_after(times: Times, after: datetime, tz: tzinfo | None = None) -> datetime | None:
    """The first time after `after` (one with a time zone), in UTC; None when there isn't any."""
    first = after.astimezone(tz).date()
    for n in range(DAYS_AHEAD):
        day = first + timedelta(days=n)
        if not times.on(day):
            continue
        # all of the day's, not just the first later one: when the clocks change they aren't in order
        found = [_moment(datetime.combine(day, time(h, m)), tz) for h in times.hours for m in times.minutes]
        later = [at for at in found if at > after]
        if later:
            return min(later)
    return None
