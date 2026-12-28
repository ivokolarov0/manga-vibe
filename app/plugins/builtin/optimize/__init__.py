"""Optimize (built-in plugin): makes books smaller by converting their PNG, JPEG, BMP and TIFF pages to
JPEG XL (or AVIF, WebP), lossy. "Optimize this series" on a series page, or "Optimize all series" (or
one library's) in Settings -> Plugins -> Optimize. Starts switched off: it replaces the owner's files.

How it converts and swaps files safely is in core.py, the notification at the end in notices.py.

MangaVibe shows every format in any browser
(pages are sent to the reader as WebP), but other comic apps may not open JPEG XL or AVIF.
"""

from pathlib import Path

from app.plugins import Action, ActionOption, ActionResult, Context, Plugin, Screenshot, SettingDef
from app.plugins.sdk import N_, Book, Library, Series, Shelf, display_title, plugin_series, t, title_lang, tn
from app.plugins.builtin.optimize import core, notices

FORMAT_OPTIONS = [("jxl", "JPEG XL (smallest)"), ("avif", "AVIF"), ("webp", "WebP (opens in the most apps)")]
QUALITY_OPTIONS = [("high", "High (bigger files)"), ("normal", "Normal"), ("small", "Small (smaller files)")]
REPLACES = (
    "Pages are converted to {fmt} and the old files are replaced. The original pages can't be brought back. Continue?"
)


def settings_of(ctx: Context) -> tuple[str, int]:
    """(format, quality number) from the plugin's settings."""
    fmt = ctx.setting("format") if ctx.setting("format") in core.FORMATS else "jxl"
    level = ctx.setting("quality") if ctx.setting("quality") in core.QUALITY[fmt] else "normal"
    return fmt, core.QUALITY[fmt][level]


def _percent(rec: dict) -> int:
    before, after = rec.get("before") or 0, rec.get("after") or 0
    return round(100 * (before - after) / before) if before else 0


class Optimize(Plugin):
    id = "optimize"
    name = "Optimize"
    category = ["library", "system"]  # listed under Library; tagged System (maintenance)
    version = "1.0"
    description = (
        "Makes books smaller: converts PNG and JPEG pages to JPEG XL (or AVIF, WebP), lossy. "
        "For one series from its page, or for all of them here. It replaces your files. Built in."
    )
    screenshots = [  # taken with demo/plugin_shots.py from screenshots.json
        Screenshot(
            "shots/series-page.webp",
            N_("On a series' page: make its books smaller (JPEG XL, AVIF or WebP pages)"),
            [{"x": 60.94, "y": 46.81, "w": 13.87, "h": 6.5}],
        ),
    ]
    permissions = [
        "Replaces book files in your manga folder when you ask it to (never on its own)",
        "Connects to nothing",
    ]
    enabled_by_default = False
    per_library = True  # Optimize all leaves out the libraries it's off for (core.series_to_optimize)
    settings_fields = [
        SettingDef(
            "format",
            "Convert pages to",
            options=FORMAT_OPTIONS,
            default="jxl",
            help="MangaVibe shows all three in every browser. Other comic apps may not open JPEG XL or AVIF.",
        ),
        SettingDef(
            "quality",
            "Quality",
            options=QUALITY_OPTIONS,
            default="normal",
            help="Lossy: Normal looks the same as the original when reading.",
        ),
    ]
    actions = [
        Action(
            "optimize",
            "Optimize this series",
            confirm=REPLACES.format(fmt="the format picked in Settings → Plugins → Optimize"),
        )
    ]
    global_actions = [
        Action(
            "all",
            "Optimize all series",
            confirm=REPLACES.format(fmt="the format picked above") + " This can take hours; reading works meanwhile.",
            options_label="Library to optimize",
        ),
        Action("stop", "Stop"),
    ]

    def on_start(self, ctx: Context, /) -> None:
        if core.queue():  # the app restarted (or plugins were reloaded) during "Optimize all": carry on
            core.start(ctx)

    def run_action(self, ctx: Context, action_key: str, series: Series, /) -> ActionResult:
        books = [b for b in series.books if core.candidate(b)]
        if not books:
            return "This series has no books that can be optimized (EPUB and PDF aren't)"
        try:
            core.writable(core.folder_of(series))
        except core.Skip as e:
            return str(e)
        recs = core.records(ctx, series)
        if not any(core.todo(b, recs.get(str(b.id)), retry=True) for b in books):
            return "This series is optimized already"
        ctx.set_series_data(series, "retry", True)
        ctx.db.commit()  # before the worker looks (it may be optimizing this series right now)
        name = display_title(series, title_lang(ctx.db))
        core.add_to_queue([series.id], core.new_job("series", series.id, name), first=True)
        core.start(ctx)
        return "Optimizing started. Each book shows how much it saved"

    def action_progress(self, ctx: Context, series: Series, /) -> dict[str, str]:
        """What the button says while the series is being optimized, whoever started it, or waits after it was
        pressed. One that only waits as part of Optimize all can still be pressed: that puts it first."""
        s = core.state
        if not core.running():  # whatever is still queued: the button must work, it starts the worker again
            return {}
        if s["series_id"] == series.id:
            if s["book"]:
                return {"optimize": t("Optimizing… {book} of {books}", book=s["book"], books=s["books"])}
            return {"optimize": t("Optimizing…")}
        if core.asked_for(ctx.db, series.id):
            busy = s["series_id"] is not None  # else it's about to start
            return {"optimize": t("Waiting to optimize") if busy else t("Optimizing…")}
        return {}

    @staticmethod
    def _libraries(ctx: Context) -> list[Shelf]:
        """The libraries one can be picked from, without the ones Optimize is off for (#649): none when there's only
        one library, or the Libraries plugin is off."""
        if core.plugins_manager().get("libraries") is None:
            return []
        shelves = ctx.db.query(Shelf).order_by(Shelf.id).all()
        return [s for s in shelves if "optimize" not in (s.plugins_off or [])] if len(shelves) > 1 else []

    def action_options(self, ctx: Context, action_key: str, /) -> list[ActionOption]:
        shelves = self._libraries(ctx) if action_key == "all" else []
        if not shelves:
            return []
        return [ActionOption("", t("All libraries"))] + [
            ActionOption(
                str(s.id),
                s.name,
                t(
                    "Optimize the library {library}? Pages are converted to the format picked above and the old "
                    "files are replaced. The original pages can't be brought back. This can take hours; reading "
                    "works meanwhile.",
                    library=s.name,
                ),
                t("Optimize this library"),
            )
            for s in shelves
        ]

    def run_global_action(self, ctx: Context, action_key: str, /) -> ActionResult:
        if action_key == "stop":
            if not core.running() and not core.queue():
                return "Nothing is being optimized"
            core.stop()
            return "Stopping after the page being converted"
        shelf = ctx.db.get(Shelf, int(ctx.option)) if ctx.option else None  # one of action_options()
        ids = core.series_to_optimize(ctx.db, shelf.id if shelf else None)
        if not ids and shelf:
            return t("Every series in {library} is optimized already", library=shelf.name)
        if not ids and (here := plugin_series(ctx.db, self.id)):  # it's off for some libraries (#649)
            if ctx.db.query(Series.id).filter(Series.missing_since.is_(None), *here).first() is None:
                return t("Optimize is off for every library with series. Change that in Settings → Libraries.")
            return t("Every series is optimized already, except in the libraries Optimize is off for")
        if not ids:
            return t("Every series is optimized already")
        ids, why = self._writable(ctx, ids)
        blocked = " ".join(why)
        if not ids:
            return blocked
        reason = why[0] if why else ""
        job = core.new_job("library", shelf.id, shelf.name, reason) if shelf else core.new_job("all", blocked=reason)
        added = core.add_to_queue(ids, job)
        core.start(ctx)
        if not added:
            return t("Optimizing is running already")
        started = tn("Optimizing {n} series", "Optimizing {n} series", len(ids))
        return t("{started}. Left out: {blocked}", started=started, blocked=blocked) if blocked else started

    @staticmethod
    def _writable(ctx: Context, ids: list[int]) -> tuple[list[int], list[str]]:
        """The series whose library folder can be written, and why the others can't."""
        roots = dict(
            ctx.db.query(Series.id, Library.root_path)
            .join(Library, Series.library_id == Library.id)
            .filter(Series.id.in_(ids))
        )
        why: dict[str, str] = {}
        for root in set(roots.values()):
            try:
                core.writable(Path(root))
            except core.Skip as e:
                why[root] = str(e)
        ok = [i for i in ids if roots.get(i) not in why]
        return ok, sorted(set(why.values()))

    def status(self, ctx: Context, /) -> str:
        """In the language of the person asking (#263)."""
        totals = core.totals(ctx.db)
        saved = totals.get("before", 0) - totals.get("after", 0)
        done = (
            tn("Saved {size} in {n} book", "Saved {size} in {n} books", totals["books"], size=notices.size(saved))
            if totals.get("books")
            else t("Nothing optimized yet")
        )
        if not core.running():
            return done
        waiting = max(0, len(core.queue()) - 1)
        s = core.state
        parts = [
            t(
                "Optimizing {series}, book {book} of {books}",
                series=s["series"] or "…",
                book=s["book"],
                books=s["books"],
            )
        ]
        if waiting:
            parts.append(tn("{n} series waiting", "{n} series waiting", waiting))
        return " · ".join(parts + [done])

    def book_badges(self, ctx: Context, books: list[Book], /) -> dict[int, str]:
        if not books:
            return {}
        recs = core.records(ctx, books[0].series_id)
        out: dict[int, str] = {}
        for b in books:
            rec = recs.get(str(b.id))
            if core.running() and core.state["book_id"] == b.id:
                out[b.id] = "Optimizing…"
            elif rec and rec.get("size") == b.file_size and rec.get("mtime") == b.mtime:
                if "error" in rec:
                    out[b.id] = "Not optimized"
                elif _percent(rec) > 0:
                    out[b.id] = f"−{_percent(rec)}%"
        return out
