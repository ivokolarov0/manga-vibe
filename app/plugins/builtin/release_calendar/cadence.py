"""Release calendar (#403): MangaUpdates' release list of a series, and its next release worked out from how
often chapters came out lately (an estimate: no site gives future dates for manga).

- releases(): POST /v1/releases/search for one series, newest first ({chapter, volume, groups, date}).
- estimate(): the next chapter and date from the gaps between recent releases, or None.
"""

import re
import statistics
from datetime import date, timedelta
from collections.abc import Iterable
from itertools import pairwise
from types import ModuleType

API = "https://api.mangaupdates.com/v1"
MIN_RELEASES = 3  # fewer chapters with a date: no estimate
GAPS = 12  # the last this many gaps between chapters count
MIN_GAP = 1  # days: a bunch of chapters on one day is one release
BREAK_FACTOR = 3  # no chapter for this many usual gaps (and BREAK_DAYS): on a break, no estimate
BREAK_DAYS = 45
NUMBER = re.compile(r"\d+(?:\.\d+)?")


def number(text: object) -> float | None:
    """The last number of a chapter or volume text: "1201" -> 1201, "10-12" -> 12, "Extra" -> None."""
    found = NUMBER.findall(str(text or ""))
    return float(found[-1]) if found else None


def parse(results: list[dict] | None) -> list[dict]:
    """MangaUpdates' release search results as [{chapter, volume, groups, date}], newest first; rows without a
    usable date are left out."""
    out: list[dict] = []
    for item in results or []:
        r = item.get("record") or {}
        try:
            day = date.fromisoformat(str(r.get("release_date") or "")[:10])
        except ValueError:
            continue
        out.append(
            {
                "chapter": (str(r["chapter"]).strip() or None) if r.get("chapter") else None,
                "volume": (str(r["volume"]).strip() or None) if r.get("volume") else None,
                "groups": ", ".join(g.get("name", "") for g in r.get("groups") or [] if g.get("name")),
                "date": day,
            }
        )
    out.sort(key=lambda x: x["date"], reverse=True)
    return out


def releases(http: ModuleType, mu_id: str) -> list[dict]:
    """The series' latest releases (MangaUpdates gives up to 40 a page, the newest first)."""
    body = {"search": str(mu_id), "search_type": "series", "orderby": "date", "asc": "desc", "perpage": 40}
    return parse(http.post_json(f"{API}/releases/search", body).get("results"))


def firsts(rows: Iterable[dict]) -> list[tuple[date, float]]:
    """[(date, chapter)] of each chapter's first release (several groups put out the same one), oldest first,
    only chapters going up."""
    first: dict[float, date] = {}
    for r in rows:
        n = number(r.get("chapter"))
        if n is not None and (n not in first or r["date"] < first[n]):
            first[n] = r["date"]
    out: list[tuple[date, float]] = []
    top = None
    for n, day in sorted(first.items(), key=lambda x: (x[1], x[0])):
        if top is None or n > top:
            out.append((day, n))
            top = n
    return out


def estimate(rows: Iterable[dict], today: date) -> dict | None:
    """{date, chapter, every} for the next chapter: the last one's date plus the usual (median) gap between
    the recent ones, moved on by whole gaps while it's in the past; chapter: the last one's whole number plus
    one (after 51.5: 52).
    None: too few dated chapters, or none for a long time (a break, or finished)."""
    days = firsts(rows)
    if len(days) < MIN_RELEASES:
        return None
    # one release per day: several chapters out on one day count as one
    by_day: dict[date, float] = {}
    for day, n in days:
        by_day[day] = max(n, by_day.get(day, n))
    dates = sorted(by_day)[-(GAPS + 1) :]
    gaps = [(b - a).days for a, b in pairwise(dates) if (b - a).days >= MIN_GAP]
    if len(gaps) < MIN_RELEASES - 1:
        return None
    every = statistics.median(gaps)
    last = dates[-1]
    if (today - last).days > max(BREAK_FACTOR * every, BREAK_DAYS):
        return None
    return {
        "date": roll(last + timedelta(days=round(every)), every, today),
        "chapter": int(by_day[last]) + 1,
        "every": every,
    }


def roll(day: date, every: float, today: date) -> date:
    """An estimated date moved on by whole gaps until it isn't in the past."""
    step = timedelta(days=max(1, round(every or 1)))
    while day < today:
        day += step
    return day
