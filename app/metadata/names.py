"""What a series' folder name is searched as: the owner's own replacements first (Settings → Metadata, the
search_replace setting), then the matcher's cleaning (brackets, year...). Only for the search: no file is renamed."""

import math
import re
from typing import Any

from sqlalchemy.orm import Session

from app.db import get_setting
from app.i18n import t
from app.metadata import matcher

MAX_RULES = 50
MAX_LENGTH = 200  # of each text
MAX_NAME = 200  # as much of a name as a regular expression gets: a slow one takes far longer on a longer name
MAX_WAYS = 100_000_000  # to match a name; trying them all takes about half a second
MANY = 20  # a repeat that can go on longer than this counts as endless (_ways())
# re's own reader of patterns (no public one); Any, as it isn't in the type stubs
_sre: Any = getattr(re, "_parser")  # noqa: B009 - a private name, which the type checker doesn't know


class RuleError(ValueError):
    """A replacement that can't be used; the text is shown to the person."""


def _ways(tree: Any) -> tuple[int, int]:
    """How many ways there are to try a pattern at one place of a name: (ways, endless repeats). The endless ones are
    counted apart, as those in a row share the name's length (_too_slow()). Never too low, and often too high."""
    ways, endless = 1, 0
    for op, arg in tree:
        name = str(op)
        w, k = 1, 0
        if name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
            low, high, sub = arg
            w, k = _ways(sub)
            if high > 1 and sub.getwidth()[0] == 0:
                w = max(w, 2)  # what can match nothing can be repeated without getting on in the name
            high = min(high, MAX_NAME)
            choices = max(high - low, 0) + 1
            if w == 1 and k == 0:
                w, k = (1, 1) if choices > MANY else (choices, 0)
            else:
                w, k = choices * w**high, k * high
        elif name == "BRANCH":
            w, k = _either(arg[1])
        elif name == "GROUPREF_EXISTS":
            w, k = _either([b for b in arg[1:] if b is not None])
        elif name in ("ASSERT", "ASSERT_NOT"):
            w, k = _ways(arg[1])
            w, k = w * MAX_NAME ** min(k, 5), 0  # it takes nothing of the name, so it doesn't share its length
        elif name == "SUBPATTERN":
            w, k = _ways(arg[-1])
        elif name == "ATOMIC_GROUP":
            w, k = _ways(arg)
        ways = min(ways * w, MAX_WAYS + 1)  # no need for the size of a number that's too large anyway
        endless += k
    return ways, endless


def _either(branches: list[Any]) -> tuple[int, int]:
    each = [_ways(b) for b in branches]
    return sum(w for w, _ in each), max(k for _, k in each)


def _too_slow(tree: Any) -> bool:
    """Whether a pattern could take more than about a second on one name, like (a+)+ or .*.*.*.*.*x. Some take hours,
    and Python can't stop them: the whole app would hang."""
    ways, endless = _ways(tree)
    first = tree[0] if len(tree) else None
    if first is None or str(first[0]) != "AT" or str(first[1]) not in ("AT_BEGINNING", "AT_BEGINNING_STRING"):
        endless += 1  # tried at every place of the name, not only at its start
    return ways * math.comb(MAX_NAME + min(endless, MAX_NAME), min(endless, MAX_NAME)) > MAX_WAYS


def _pattern(rule: dict) -> re.Pattern[str]:
    return re.compile(rule["find"] if rule["regex"] else re.escape(rule["find"]), re.I)


def _checked(rule: Any) -> dict:
    if not isinstance(rule, dict) or not isinstance(rule.get("regex", False), bool):
        raise RuleError(t("Replace before searching: a list of what to find and what to put there"))
    find, to = rule.get("find"), rule.get("replace", "")
    if not isinstance(find, str) or not isinstance(to, str) or not find:
        raise RuleError(t("Replace before searching: every line needs something to find"))
    if max(len(find), len(to)) > MAX_LENGTH:
        raise RuleError(t("Replace before searching: at most {n} characters", n=MAX_LENGTH))
    out = {"find": find, "replace": to, "regex": rule.get("regex", False)}
    if out["regex"]:
        try:
            pattern = _pattern(out)
            tree = _sre.parse(find, re.I)
        except (re.error, IndexError, OverflowError, RecursionError) as e:
            raise RuleError(t("“{pattern}” isn't a valid regular expression: {error}", pattern=find, error=e)) from None
        try:
            _sre.parse_template(to, pattern)
        except (re.error, IndexError) as e:
            raise RuleError(
                t(
                    "“{text}” can't be used in Replace with: {error}. Type the text itself there, e.g. a real space "
                    "instead of \\s, or \\1 for the first part in ( ) of what's found",
                    text=to,
                    error=e,
                )
            ) from None
        if _too_slow(tree):
            raise RuleError(
                t(
                    "“{pattern}” could take for ever: it has too many repeats or choices, or one inside another",
                    pattern=find,
                )
            )
    return out


def clean_rules(value: Any) -> list[dict]:
    """The replacements as they're saved: [{"find", "replace", "regex"}]. RuleError when one can't be used."""
    if not isinstance(value, list):
        raise RuleError(t("Replace before searching: a list of what to find and what to put there"))
    if len(value) > MAX_RULES:
        raise RuleError(t("Replace before searching: at most {n} lines", n=MAX_RULES))
    return [_checked(rule) for rule in value]


def replaced(name: str, rules: list[dict]) -> str:
    """The name after every replacement, one after the other. As it was when they leave nothing of it."""
    out = name
    for rule in rules:
        to = rule["replace"]
        if rule["regex"]:
            out = _pattern(rule).sub(to, out[:MAX_NAME])
        else:
            out = _pattern(rule).sub(lambda _, to=to: to, out)
        out = out[:1000]
    return out if out.strip() else name


def search_name(db: Session, folder_name: str, rules: list[dict] | None = None) -> tuple[str, int | None]:
    """(what to search for, the year or None). `rules`: instead of the saved ones."""
    name = replaced(folder_name, get_setting(db, "search_replace", []) or [] if rules is None else rules)
    query, year = matcher.clean_query(name)
    if not query:  # all of it in brackets, e.g. "[Oshi no Ko] (2020)": that's the title
        query, year = matcher.clean_query(re.sub(r"[\[\]{}]", " ", name))
    return query or name, year
