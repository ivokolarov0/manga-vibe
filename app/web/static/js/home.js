/* Continue reading and Home. Loaded after app.js, whose header says what is in which script. */
"use strict";

/* ---------------- continue reading ---------------- */

/* MangaVibe.continue (Plugin API 19): what's in progress, for the Continue reading view (the view:continue
   plugin's; built in: app/plugins/builtin/continue_page). Loads by itself while that page is shown. */
function continueController() {
  const newLayer = () => ReadPlaces.layer(ReadPlaces.cards, (items) => items);
  let layer = newLayer();  // with the reader's places on top (readerClosed)
  let listKey = null;      // what the cards are of ($store.app.listKey): the library picked
  const loader = pageLoader();  // js/loader.js
  return {
    items: null,  // GET /api/continue-reading: the series in progress, the last read first; null until loaded
    loading: false,  // a load is on its way
    failed: "",      // why the last load didn't come, else ""; the same library's cards from before it stay
    init() {
      const app = () => Alpine.store("app");
      watchValue(() => app().view, (v) => v === "continue" && this.load());
      onDataChanged(["series", "progress", "settings"], () => this.load());
      watchValue(() => app().listKey, () => this.load());  // e.g. another library, or one was unlocked
      queueMicrotask(() => this.load());
    },
    async load() {
      const app = Alpine.store("app");
      if (app.view !== "continue") return;
      document.title = t("Continue reading");
      if (listKey !== app.listKey) {  // another library, or one was locked: its cards go now, not with the answer
        listKey = app.listKey;
        layer = newLayer();
        Object.assign(this, { items: null, failed: "" });
      }
      const saving = unsaved;
      await loader.load(this, (opts) => api(`/api/continue-reading?${scopeParam()}`, opts), (items) => {
        if (saving !== unsaved) return false;  // from before a save: another load follows (readerClosed)
        this.items = layer.loaded(items, unsaved);
      }, (e) => {
        // e.g. its library's time unlocked ran out: its cards go, and its plugin asks for the password
        if (e.status !== 403) return;
        layer = newLayer();
        this.items = null;
        MangaVibe.denied(e, () => this.load());
      });
    },
    // a plugin may know why there's nothing (e.g. libraries: this one stays out of Continue), Plugin API 116
    get emptyText() {
      return collectPlugins("empty-continue")[0] || t("Nothing in progress. Start a series and it shows up here.");
    },
    showPlaces(places) { this.items = layer.add(places); },
    dropPlaces(lost) { this.items = layer.drop(lost); },
  };
}

/* ---------------- home ---------------- */

/* MangaVibe.home (Plugin API 30, issue #291): the Home page's rows, for the view:home plugin's page (built in:
   app/plugins/builtin/home_page). GET /api/home gives every row the person shows, in their order, with the
   newest 10 each; the empty ones are left out. Loads by itself while Home is shown, and again when what it
   shows may have changed (the reader closed, another library, a series matched). */
function homeController() {
  const layer = ReadPlaces.layer(ReadPlaces.sections,  // with the reader's places on top (readerClosed)
    (rows) => rows.filter((r) => r.kind === "series").flatMap((r) => r.items));
  const loader = pageLoader();  // js/loader.js
  return {
    sections: null,  // [{ id, plugin, title, kind ("series" | "tiles"), layout, see_all, items }]; null until loaded
    loading: false,  // a load is on its way
    failed: "",      // why there are no rows: the first load failed. Else "", also when a later one did (the rows stay)
    allHidden: false,  // the person hid every row (Settings → Display → Home page)
    init() {
      const app = () => Alpine.store("app");
      watchValue(() => app().view, (v) => v === "home" && this.load());
      onDataChanged(["series", "progress", "settings"], () => this.load());
      watchValue(() => app().listKey, () => this.load());
      queueMicrotask(() => this.load());
    },
    async load() {
      if (Alpine.store("app").view !== "home") return;
      document.title = t("Home");
      const saving = unsaved;
      // everything the person may see, not the library picked on the Library page (no list scope): Home
      // is across the libraries, its Libraries row opens one (a locked one stays out all the same)
      // (tz: a row of the person's own may filter by day, as the library does)
      await loader.load(this, (opts) => api("/api/home" + (TIME_ZONE ? `?tz=${encodeURIComponent(TIME_ZONE)}` : ""), opts), (r) => {
        if (saving !== unsaved) return false;  // from before a save: another load follows (readerClosed)
        this.allHidden = !!r.all_hidden;
        this.show(layer.loaded(r.sections, unsaved));
      }, () => { if (this.sections !== null) this.failed = ""; });
    },
    show(sections) {
      // the same rows again (e.g. back from a series): left as they are, so nothing is drawn again
      if (JSON.stringify(sections) !== JSON.stringify(this.sections)) this.sections = sections;
    },
    showPlaces(places) { this.show(layer.add(places)); },
    dropPlaces(lost) { this.show(layer.drop(lost)); },
    get emptyText() {
      if (this.allHidden) return t("Every row of Home is hidden. Show them again in Settings → Display → Home page.");
      // a plugin may know why (e.g. libraries: this one is locked), as on the library page
      return collectPlugins("empty-library")[0] || t("No series yet. The first scan may still be running; see Settings.");
    },
    // a row of the person's own from a library query ("genre=Horror&read=unread"), Plugin API 99. Says so, or
    // why not; whether it was added
    async addRow(query, name) {
      try {
        const row = await api("/api/home/rows", { method: "POST", body: { query, name } });
        toast(t("“{row}” is on Home now", { row: row.title }), 5000, "", { label: t("Show"), run: () => { location.hash = "#/"; } });
        return true;
      } catch (e) {
        toast(e.message, 6000, "error");
        return false;
      }
    },
    // a tile of a plugin's row (e.g. a library): the plugin's "home-tile" handler opens it, else its link
    async openTile(e, sec, item) {
      if (!sec.plugin) return;
      e.preventDefault();
      const done = await emitPlugins("home-tile", [item, sec], { only: sec.plugin });
      if (!done.length && item.href) location.hash = item.href;
    },
  };
}
