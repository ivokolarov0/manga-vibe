"""What a file name says (Parsed) and the order of a series' books. Reading the numbers from the name
is the `scanner:parser` job (#210): parse() asks the plugin doing it, built in
app/plugins/builtin/filename_parser/. The order stays the core's."""

from collections.abc import Iterable
from dataclasses import dataclass

from natsort import natsort_keygen, ns

natural_key = natsort_keygen(alg=ns.IGNORECASE)  # "file2" < "File10"


def parse(filename: str, series_title: str = "") -> "Parsed":
    """The numbers in a book's file name (series_title: its folder's name), from the parser plugin."""
    from app.plugins import ask_job

    p = ask_job("scanner:parser", "parse_name", filename, series_title, fallback=_builtin_parse)
    return p if isinstance(p, Parsed) else _builtin_parse(filename, series_title)  # not the contract


def _builtin_parse(filename: str, series_title: str = "") -> "Parsed":
    from app.plugins.builtin.filename_parser import parse as builtin

    return builtin(filename, series_title)


@dataclass
class Parsed:
    name: str
    volume: float | None = None
    chapter: float | None = None
    chapter_end: float | None = None
    version: int = 1
    extra: bool = False
    extra_index: float | None = None
    ref: object = None  # caller's object (e.g. a Book row), carried through order()

    def sort_key(self) -> tuple[int, float, float, int, object]:
        """Groups: numbered books, extras, unnumbered (spec 4.3). Numbered books sort by volume,
        then chapter: a whole volume comes before its chapters, chapters without a volume after
        all volumes. An extra with a chapter or volume number stays in its place, right after
        that chapter or volume (after the volume's chapters)."""
        inf = float("inf")
        name = natural_key(self.name)
        after = 1 if self.extra else 0
        if self.chapter is not None or self.volume is not None:
            vol = self.volume if self.volume is not None else inf
            if self.chapter is not None:
                ch = self.chapter
            else:
                ch = inf if self.extra else -inf
            return (0, vol, ch, after, name)
        if self.extra:
            return (2, self.extra_index if self.extra_index is not None else inf, 0, 0, name)
        return (3, 0, 0, 0, name)

    def group_key(self) -> tuple:
        """The same for files that are the same book: revisions of it, or duplicates."""
        if self.extra or (self.chapter is None and self.volume is None):
            return ("file", self.name)
        if self.chapter is not None:
            return ("ch", self.volume, self.chapter, self.chapter_end)  # v01 c01 and v07 c01 aren't the same
        return ("vol", self.volume)

    def label(self) -> str:
        if self.extra and self.chapter is None and self.volume is None:
            return f"Extra{'' if self.extra_index is None else ' ' + _fmt(self.extra_index)}"
        parts = []
        if self.volume is not None:
            parts.append(f"Vol {_fmt(self.volume)}")
        if self.chapter is not None:
            c = f"Ch {_fmt(self.chapter)}"
            if self.chapter_end is not None:
                c += f"-{_fmt(self.chapter_end)}"
            parts.append(c)
        if self.version > 1:
            parts.append(f"(v{self.version} revision)")
        if self.extra:
            parts.append("extra")
        return " ".join(parts) or "?"


type Ordered = tuple[list[Parsed], list[Parsed], list[list[Parsed]]]


def _fmt(n: float) -> str:
    return str(int(n)) if float(n).is_integer() else str(n)


def order(files: Iterable[str], series_title: str = "") -> Ordered:
    """Return (ordered, skipped, duplicates).

    A file is only skipped when a newer revision (v2, v3...) of the same
    chapter exists. Same-numbered files without a revision difference are all
    kept and reported as duplicates, never hidden.
    """
    return order_parsed([parse(f, series_title) for f in files])


def order_parsed(parsed: Iterable[Parsed]) -> Ordered:
    """Same as order(), for already-parsed (possibly overridden) items."""
    groups: dict[tuple, list[Parsed]] = {}
    for p in parsed:
        groups.setdefault(p.group_key(), []).append(p)

    kept: list[Parsed] = []
    skipped: list[Parsed] = []
    duplicates: list[list[Parsed]] = []
    for items in groups.values():
        top = max(i.version for i in items)
        newest = [i for i in items if i.version == top]
        skipped += [i for i in items if i.version < top]
        kept += newest
        if len(newest) > 1:
            duplicates.append(newest)
    kept.sort(key=Parsed.sort_key)
    return kept, skipped, duplicates
