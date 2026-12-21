/* Recommendations: anilistRecs() is the two rows at the end of the series page (panel.html), "If you
   liked this" (AniList and MangaBaka combined) and "Readers also like" (MangaBaka). It asks the plugin's
   API for the series shown, again when another series is opened or its match changes. */
MangaVibe.onStart(() => {
  Alpine.data("anilistRecs", () => ({
    items: [],
    readers: [],
    shown: null,  // the series (and match) the rows are for
    loading: false,  // the sites are being asked (it can take seconds): a row with a spinner meanwhile

    init() {
      this.load();
      this.$watch("$store.series.loads", () => this.load());
    },

    async load() {
      const s = MangaVibe.series.s;
      if (!s) return;
      const key = `${s.id}:${s.metadata_source?.provider || ""}:${s.metadata_source?.id || ""}`;
      if (key === this.shown) return;
      this.shown = key;
      this.items = [];
      this.readers = [];
      this.loading = true;
      try {
        const r = await MangaVibe.api(`/api/plugins/anilist-recommendations/api/series/${s.id}`);
        if (this.shown === key) {
          this.items = r.items;
          this.readers = r.readers || [];
        }
      } catch {
        // the sites or the plugin can't answer: the page just shows no recommendations
      } finally {
        if (this.shown === key) this.loading = false;
      }
    },

    rails() {
      const sites = new Set(this.items.flatMap((r) => r.sites || [r.site]));
      const liked = sites.has("MangaBaka")
        ? (sites.has("AniList") ? MangaVibe.t("From AniList readers' recommendations and MangaBaka's similar series.")
          : MangaVibe.t("From MangaBaka's similar series."))
        : MangaVibe.t("From AniList readers' recommendations.");
      return [
        { key: "liked", head: MangaVibe.t("If you liked this"), items: this.items, source: liked },
        { key: "readers", head: MangaVibe.t("Readers also like"), items: this.readers,
          source: MangaVibe.t("From what MangaBaka readers of this series also have in their libraries.") },
      ];
    },

    sub(r) {
      return [MangaVibe.ui.kind({ format: r.format, country_of_origin: r.country }) || MangaVibe.t("Manga"), r.year]
        .filter(Boolean).join(" · ");
    },

    status(r) {
      return MangaVibe.ui.publication(r.status);  // "Finished", "Releasing", ...
    },

    // what's out, short enough for the card: "18 vol. · 162 ch."; "" when neither site knows
    count(r) {
      return [r.volumes && MangaVibe.tn("{n} vol.", "{n} vol.", r.volumes),
        r.chapters && MangaVibe.tn("{n} ch.", "{n} ch.", r.chapters)].filter(Boolean).join(" · ");
    },
  }));
});
