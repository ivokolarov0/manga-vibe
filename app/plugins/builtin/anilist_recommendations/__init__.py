"""Recommendations (built-in plugin, issue #244): "If you liked this" and "Readers also like", at the end
of the series page.

"If you liked this" puts together the series AniList's readers recommend and MangaBaka's similar series
(the ones sharing its tags): a series both name is shown once, with what one lacks taken from the other.
"Readers also like" is MangaBaka's list of what readers of this series also have in their libraries.
A series is found on AniList by its AniList id (series.external_id("anilist")), on MangaBaka by its
MangaBaka id, or else by its AniList or MyAnimeList id. Each cover; one already in the library links
to its page here, with its own poster, the others to the site that named them. Asked for once per
series and kept for the "days" setting (core.py); the panels are panel.html in the series-end slot,
drawn by recs.js. Covers are saved
on the server by default (ctx.cache_dir), or with Covers: "Loaded from the sites", the browser loads
them itself. Switched off, the series page shows nothing extra. The id stays "anilist-recommendations"
(its first name), so settings and saved answers carry over. See docs/using-plugins.md, "Recommendations".
"""

import shutil
from pathlib import Path

from app.plugins import Action, ActionResult, Context, Plugin, SettingDef
from app.plugins.sdk import PluginSeriesData, t, tn

from . import core
from .api import router as api_router

HERE = Path(__file__).parent


class AniListRecommendations(Plugin):
    id = "anilist-recommendations"
    name = "Recommendations"
    category = ["library", "metadata"]
    version = "1.1"
    description = (
        "“If you liked this” and “Readers also like” at the end of a series page: what AniList's "
        "and MangaBaka's readers recommend, with covers. Series you have open here; the others "
        "on their site. Built in."
    )
    permissions = [
        "Connects to graphql.anilist.co for the series matched on AniList",
        "Connects to api.mangabaka.org for the series it can find there",
        "Downloads covers from AniList's and MangaBaka's image servers (s4.anilist.co, "
        "cdn.mangabaka.dev) and keeps them on the server; with Covers: Loaded from the sites, "
        "your browser loads them from there instead",
    ]
    settings_fields = [
        SettingDef(
            "mangabaka",
            "MangaBaka",
            default="on",
            options=[("on", "Ask MangaBaka too"), ("off", "AniList only")],
            help="MangaBaka adds similar series to “If you liked this”, and a “Readers also like” "
            "row. It finds a series by its MangaBaka match, or its AniList or MyAnimeList id.",
        ),
        SettingDef(
            "covers",
            "Covers",
            default="cache",
            options=[("cache", "Saved on this server"), ("hotlink", "Loaded from the sites")],
            help="Saved: downloaded once and kept, so they show offline and your browser only talks "
            "to MangaVibe. Loaded from the sites: no disk space, but your browser asks AniList "
            "and MangaBaka for every cover.",
        ),
        SettingDef(
            "count",
            "How many",
            default="10",
            options=[("5", "Up to 5"), ("10", "Up to 10"), ("15", "Up to 15"), ("25", "Up to 25")],
            help="In each row.",
        ),
        SettingDef(
            "days",
            "Ask again after",
            default="7",
            options=[("1", "A day"), ("7", "A week"), ("30", "A month")],
            help="Until then a series shows the recommendations it got last time.",
        ),
    ]
    global_actions = [
        Action(
            "clear",
            "Forget saved recommendations and covers",
            confirm="Forget every saved recommendation and cover? They are asked for again when a series page opens.",
        )
    ]
    router = api_router
    html = {"series-end": ((HERE / "panel.html").read_text(encoding="utf-8"), 50)}
    js = (HERE / "recs.js").read_text(encoding="utf-8")
    css = (HERE / "recs.css").read_text(encoding="utf-8")

    def status(self, ctx: Context, /) -> str:
        series = (
            ctx.db.query(PluginSeriesData.series_id)
            .filter(PluginSeriesData.plugin == self.id, PluginSeriesData.key.in_([core.KEY, core.MB_KEY]))
            .distinct()
            .count()
        )
        covers, size = core.cache_size(ctx)
        if not series and not covers:
            return t("Nothing saved yet")
        return " · ".join(
            [
                tn("Saved for {n} series", "Saved for {n} series", series),
                tn("{n} cover ({size} MB)", "{n} covers ({size} MB)", covers, size=f"{size / 1048576:.1f}"),
            ]
        )

    def run_global_action(self, ctx: Context, action_key: str, /) -> ActionResult:
        if action_key == "clear":
            ctx.db.query(PluginSeriesData).filter_by(plugin=self.id).delete(synchronize_session=False)
            shutil.rmtree(core.covers_dir(ctx), ignore_errors=True)
            return "Forgotten"
        return None
