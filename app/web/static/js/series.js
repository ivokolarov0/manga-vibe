/* The series page's data and actions. Loaded after app.js, whose header says what is in which script. */
"use strict";

/* ---------------- series page ---------------- */

/* MangaVibe.series (Plugin API 18, issue #206): the series page's data and everything it does, for the view
   that draws it (the view:series plugin's; built in: app/plugins/builtin/series_page). An Alpine store, so a
   view reads it reactively: $store.series.s, or MangaVibe.series in a script. It loads the series the route
   shows (#/series/<id>?tab=files) by itself; a view only draws it and calls these. */
function seriesController() {
  const shelfMemo = {};  // outside the store: the join behind `shelf`, not something to react to
  const loader = pageLoader();  // js/loader.js
  let asked = null;      // the series and tab the last load() was for
  // moveBook()'s saves: the order waiting for its timer, the ones in line behind the one being sent (queue;
  // saving: the Promise, count: with that one), and whether a load was left out because a move waited
  const order = { next: null, timer: 0, queue: [], saving: Promise.resolve(), count: 0, held: false };
  window.addEventListener("pagehide", () => Alpine.store("series").flushOrder());
  return {
    s: null,        // GET /api/series/<id>: the series (docs/PLUGINS.md, "The view:series job")
    books: [],      // GET /api/series/<id>/books (with ?all=1 on the Files tab): its books, in reading order
    bookcase: null, // GET /api/series/<id>/bookcase: the books as a shelf holds them, one spine per volume (#337)
    bookcaseError: false,  // the bookcase couldn't be loaded (the page says so instead of "Loading…")
    tab: "",        // "" (books) or "files"
    loading: false, // a load is on its way
    failed: "",     // why the last load didn't come, else ""; the same series from before it may still show
    get error() { return this.s ? "" : this.failed; },  // shown instead of the page, e.g. when its library is locked
    visits: 0,     // +1 each time a series page is opened, but not when the reader opened from it closes (app.js route())
    loads: 0,      // +1 after each load: a view can watch it (e.g. to measure the description)
    // how the Shelf view stands its books (Settings → Display → Bookshelf, #351): { turn, height, overlap,
    // eye, wood }, MangaVibe.bookcase.look() of the person's settings
    bookshelf: { ...Bookcase.DEFAULTS },
    loadedFor: null, badgeTimer: null, badgeSame: 0,
    init() {
      // load what the route shows: a series, its tab
      Alpine.effect(() => {
        const app = Alpine.store("app"), view = app.view, id = app.id, tab = app.params.tab || "";
        if (view === "series") queueMicrotask(() => this.show(id, tab));  // outside the effect: not tracked
      });
      // the one shown last is loaded again when it's opened again; at once if it's open and the reader closed, or
      // the settings changed. The rest is mostly this page's own doing, which loads it again where that's needed
      const open = () => Alpine.store("app").view === "series";
      onDataChanged(["progress", "settings"], () => { open() ? this.reload() : this.loadedFor = null; });
      onDataChanged(["series", "lists"], () => { if (!open()) this.loadedFor = null; });
    },
    show(id, tab) {
      // the default books view may have changed in Settings since (the same series isn't loaded again)
      // unless its library says how
      if (this.s && this.s.book_view_from !== "plugin" && settings.series_book_view) this.s.book_view_default = settings.series_book_view;
      // …and the bookshelf's look: the shelf redraws (and paints its wood) for a new height or wood
      const look = Bookcase.look(settings);
      if (JSON.stringify(look) !== JSON.stringify(this.bookshelf)) this.bookshelf = look;
      if (`${id}|${tab}` !== this.loadedFor) this.load(id, tab);
      else if (!this.badgeTimer) this.watchBadges(true);  // back on the same series: labels may have moved on
    },
    async load(id = Alpine.store("app").id, tab = Alpine.store("app").params.tab || "") {
      const mine = this.loadedFor = `${id}|${tab}`;
      if (mine !== asked) this.failed = "";  // that was about another one
      asked = mine;
      const drop = () => Object.assign(this, { s: null, books: [], bookcase: null });
      // another series: drop the old one now, so the page shows "Loading…" instead of it until the new one is here
      if (this.s && String(this.s.id) !== String(id)) drop();
      let bookcaseError = false;
      // the bookcase only for the books tab, and a page without it still shows
      await loader.load(this, (opts) => Promise.all([api(`/api/series/${id}`, opts),
        api(`/api/series/${id}/books${tab === "files" ? "?all=1" : ""}`, opts),
        tab === "files" ? null : api(`/api/series/${id}/bookcase`, opts).catch(() => { bookcaseError = true; return null; })]),
      ([s, books, bookcase], isNewest) => {
        // null on the Files tab and when it couldn't be loaded: never an older one, maybe another series'
        Object.assign(this, { s, books, tab, bookcase, bookcaseError });
        this.showPlaces(unsaved);
        this.watchVolumes(isNewest);
        this.watchBadges(true);
        document.title = s.title;
        this.loads++;
      }, (e) => {
        this.loadedFor = null;  // opened again: another try
        // the same page is still there: it stays, unless it's gone or refused now
        if (this.s && this.tab === tab && ![403, 404].includes(e.status)) return toast(e.message, 6000, "error");
        drop();
        MangaVibe.denied(e, () => this.reload());  // e.g. a locked library: its plugin asks for the password
      });
    },
    // where the reader got to, before the server has it (readerClosed)
    showPlaces(places) { if (this.s) ReadPlaces.series(this.s, this.books, places); },
    // the server doesn't have these. On the page, the load that follows shows the truth, or why it can't; elsewhere
    // nothing loads until it's opened again, which then starts from "Loading…", not from the wrong progress
    dropPlaces(lost) {
      if (Alpine.store("app").view !== "series" && lost.some((p) => p.series_id === this.s?.id)) Object.assign(this, { s: null, books: [], bookcase: null });
    },
    reload() {
      this.loadedFor = null;  // left meanwhile (e.g. while Edit saved): loaded again when it's opened
      return Alpine.store("app").view === "series" ? this.load() : undefined;
    },
    // the bookcase's items with their books in place of the ids (the books as `books` has them, so
    // reading progress is live), or null before it's loaded. Joined once per bookcase and book list,
    // so the page's bindings get the same objects every time they read it
    get shelf() {
      if (!this.bookcase) return null;
      if (shelfMemo.bookcase === this.bookcase && shelfMemo.books === this.books) return shelfMemo.shelf;
      const byId = new Map(this.books.map((b) => [b.id, b]));
      const pick = (ids) => (ids || []).map((id) => byId.get(id)).filter(Boolean);
      const shelf = { total: this.bookcase.total, spine_from: this.bookcase.spine_from || "volume",
                      cover_from: this.bookcase.cover_from || "volume",
                      volumes: this.bookcase.volumes || null,
                      items: this.bookcase.items.map((it) => ({ ...it, books: pick(it.books), also: pick(it.also) })) };
      Object.assign(shelfMemo, { bookcase: this.bookcase, books: this.books, shelf });
      return shelf;
    },
    // MangaDex's volume list is being asked for in the background: ask for the bookcase again until it's
    // there, so the chapters move into their volumes without a reload (only for the newest load). The ask
    // gives way to the owner's own requests and the rate limits, so it may take a while: waits growing
    // from 3 s to 30 s, about three minutes in all, and not while the tab is hidden
    watchVolumes(isNewest, tries = 0) {
      if (!this.bookcase?.volumes?.pending || tries >= 10) return;
      const wait = [3, 5, 8, 12, 20, 30][Math.min(tries, 5)] * 1000;
      setTimeout(async () => {
        if (!isNewest() || !this.s) return;
        if (document.hidden) { this.watchVolumes(isNewest, tries); return; }
        const fresh = await api(`/api/series/${this.s.id}/bookcase`).catch(() => null);
        if (!isNewest() || !fresh) return;
        this.bookcase = fresh;
        this.watchVolumes(isNewest, tries + 1);
      }, wait);
    },
    // admins: the owner's own split of chapters into volumes, [[first, last], ...] in volume order, or
    // null to go back to MangaDex's list or the guess. true when saved; a reason is shown as a toast
    async setVolumeSplit(ranges) {
      try {
        await api(`/api/series/${this.s.id}/bookcase`, { method: "PATCH", body: { volume_split: ranges } });
      } catch (e) { toast(e.message, 7000, "error"); return false; }
      await this.reload();
      return true;
    },
    /* back to where the series was opened from (the library keeps its place, search and filters);
       opened directly, there's no such page, so go to the library */
    back() {
      const app = Alpine.store("app");
      if (app.seriesBack) history.back();
      else location.replace(libraryAt(app.query));
    },
    get backLabel() { return Alpine.store("app").seriesBack ? t("Back") : t("Library"); },
    // the plugins' labels on the books (e.g. "Translated 12/40") and what their buttons say while they work
    // (a.progress, e.g. "Optimizing… 3 of 12") stay live while the page is open: asked every 3 s, every 30 s
    // after a minute without a change and no button working; a load (e.g. after a plugin button) makes it
    // quick again. Nothing is asked while the tab is hidden or no plugin has either.
    watchBadges(quick) {
      clearTimeout(this.badgeTimer);
      if (quick) this.badgeSame = 0;
      this.badgeTimer = setTimeout(() => this.pollBadges(), this.badgeSame >= 20 ? 30000 : 3000);
    },
    async pollBadges() {
      const app = Alpine.store("app"), key = this.loadedFor;
      this.badgeTimer = null;
      if (app.view !== "series" || !this.s) return;  // left the page: coming back starts it again
      if (document.hidden) return this.watchBadges();
      const r = await api(`/api/series/${this.s.id}/badges${this.tab === "files" ? "?all=1" : ""}`).catch(() => null);
      if (this.loadedFor !== key || app.view !== "series" || this.badgeTimer) return;  // another load took over
      if (r && !r.live) return;
      let changed = false;
      for (const b of r ? this.books : []) {
        const fresh = r.badges[b.id] || [];
        if (JSON.stringify(fresh) !== JSON.stringify(b.badges || [])) { b.badges = fresh; changed = true; }
      }
      for (const a of r ? this.s.actions : []) {
        a.progress = r.actions.find((x) => x.plugin === a.plugin && x.key === a.key)?.progress || "";
        if (a.progress) changed = true;  // until it's done: its button must come back soon after
      }
      this.badgeSame = changed ? 0 : this.badgeSame + 1;
      this.watchBadges();
    },

    get alt() {
      const t = this.s.titles;
      return [t.english, t.romaji, t.native].filter((x, i, all) => x && x !== this.s.title && all.indexOf(x) === i);
    },
    get facts() {
      const s = this.s;
      return [s.start_year, s.average_score && `★ ${pct(s.average_score)}`, PUB_LABELS[s.publication_status], kindOf(s)].filter(Boolean);
    },
    get details() {
      const s = this.s;
      return [
        [t("Author"), (s.creators || []).map((a) => a.name + (a.roles.length ? ` (${a.roles.join(", ")})` : "")).join("\n")],
        [t("Year"), s.start_year], [t("Type"), kindOf(s)], [t("Status"), PUB_LABELS[s.publication_status]],
        [t("Length"), [s.volumes_total && tn("{n} volume", "{n} volumes", s.volumes_total),
                       s.chapters_total && tn("{n} chapter", "{n} chapters", s.chapters_total)].filter(Boolean).join(" · ")],
        [t("You have"), haveText(s.collection)],
        [t("Edition"), editionText(s.collection)],
        [t("Score"), s.average_score && pct(s.average_score)],
        [t("In library"), tn("{n} book", "{n} books", s.book_count) + " · " + t("{n} unread", { n: s.unread_count })],
        // what plugins add, e.g. libraries: which library it shows in
        ...collectPlugins("series-info", s).flat(),
        ...s.plugin_fields.map((f) => [t(f.label), typeof f.value === "object" ? JSON.stringify(f.value) : f.value]),
        // what only its metadata site has, e.g. MangaBaka's content rating (labels translated by the server)
        // (as text, so 0 and false show too)
        ...(s.extra || []).map((f) => [f.label, f.text ?? extraText(f.value)]),
        [s.is_file ? t("File") : t("Folder"), s.folder_path],
      ].filter(([, v]) => v);
    },
    get genres() { return this.s.tags.filter((tag) => tag.kind === "genre"); },
    get tagList() { return this.s.tags.filter((tag) => tag.kind !== "genre"); },  // the other tags (spoiler: tag.spoiler)
    get matchLabel() {
      const s = this.s;
      return { auto: t("Matched automatically · {score}", { score: s.match_confidence != null ? pct(s.match_confidence) : "?" }),
        manual: t("Matched by you"), failed: t("No confident match"), ignored: t("Not matched (your choice)"),
        // its library may use no metadata source: then nobody is looking
        unmatched: s.metadata_sources?.length === 0 ? t("Not looked up: no metadata source is used for it") : t("Looking for metadata…"),
      }[s.match_status] || "";
    },
    tagUrl(name) { return libraryUrl({ genre: name }); },

    async patch(body, reloadAfter = false) {
      await api(`/api/series/${this.s.id}`, { method: "PATCH", body });
      dataChanged("series");
      reloadAfter ? this.reload() : toast(t("Saved"));
    },
    // the reading status picked by hand (reading, completed, plan_to_read, on_hold, dropped); "" = automatic
    setStatus(v) { this.patch(v ? { reading_status: v } : { clear_reading_status: true }); },
    statusLabels: STATUS_LABELS,
    /* ---- the reading mode ---- */
    readerModes: [["", t("Automatic"), ""], ["paged", t("Pages"), t("One page at a time, the next one on the right")],
      ["vertical", t("Vertical"), t("Webtoons, long strips")]],
    get readerModeLabel() {
      const names = { paged: t("Pages"), vertical: t("Vertical") };
      return this.s?.reader_mode ? names[this.s.reader_mode]
        : t("Automatic: {mode}", { mode: names[this.s?.direction?.mode] || names.paged });
    },
    /* what "Automatic" comes to for this series, and why */
    get autoHint() {
      const d = this.s?.direction;
      if (!d) return "";
      const names = { paged: t("Pages"), vertical: t("Vertical") };
      // with a mode set by hand, "Automatic" would be what the library etc. say: not known here
      return d.source === "series" ? t("Its default (e.g. its library's), else Settings → Reader")
        : `${names[d.mode]} · ${t(d.why)}`;
    },
    async setReadingMode(v) {  // "paged", "vertical", or "" for automatic
      await api(`/api/series/${this.s.id}`, { method: "PATCH", body: { reader_mode: v || "default" } });
      this.s.reader_mode = v || null;
      // what it comes to now (Automatic is worked out on the server)
      const fresh = await api(`/api/series/${this.s.id}`).catch(() => null);
      if (fresh) this.s.direction = fresh.direction;
      toast(t("Reading mode: {mode}", { mode: this.readerModeLabel }));
    },
    /* ---- how the books show: "grid", "list", "shelf" (#337) or "pages", each person's own per series ---- */
    get bookView() { return this.s?.book_view || this.s?.book_view_default || "grid"; },
    // the default view (its library's, else Settings → Display) clears the series' own, so it follows the setting again
    async setBookView(v) {  // at once, saved in the background
      const s = this.s;
      if (!s || v === this.bookView) return;
      const was = s.book_view, own = v === s.book_view_default ? null : v;
      s.book_view = own;
      try {
        await api(`/api/series/${s.id}`, { method: "PATCH", body: { book_view: own || "default" } });
      } catch (e) {
        s.book_view = was;
        toast(t("Could not save the view: {error}", { error: e.message }), 3000, "error");
      }
    },
    async toggleFavorite() {  // flip at once, save in the background; nothing else on the page changes
      const on = !this.s.favorite;
      this.s.favorite = on;
      try {
        await api(`/api/series/${this.s.id}`, { method: "PATCH", body: { favorite: on } });
        dataChanged("series");
      } catch (e) {
        this.s.favorite = !on;
        toast(e.message, 6000, "error");
      }
    },
    refreshing: false,
    async refreshMetadata() {
      this.refreshing = true;
      try { await api(`/api/series/${this.s.id}/refresh`, { method: "POST" }); toast(t("Metadata refreshed")); this.reload(); }
      catch (e) { toast(e.message, 6000, "error"); }
      finally { this.refreshing = false; }
    },
    fixMatch() { Alpine.store("app").openFix(this.s.id, () => this.reload()); },
    edit(tab = "info") { Alpine.store("app").openEdit(this.s.id, () => this.reload(), tab); },  // "info" or "poster"
    actionBusy: "",  // plugin + key of the plugin button that is running (it can take a while)
    async runAction(a) {  // one of s.actions: a plugin's button
      if (a.confirm && !await confirmAction(a)) return;
      this.actionBusy = a.plugin + a.key;
      try { await showActionResult(await api(`/api/series/${this.s.id}/actions/${a.plugin}/${a.key}`, { method: "POST" })); }
      catch (e) { toast(e.message, 6000, "error"); }
      finally { this.actionBusy = ""; }
      this.reload();  // the plugin may have changed the status or its fields
    },
    choiceBusy: false,
    async setChoice(c, value) {  // one of s.choices (a plugin's dropdown) and one of its option values
      this.choiceBusy = true;
      try {
        await showActionResult(await api(`/api/series/${this.s.id}/choices/${c.plugin}/${c.key}`,
          { method: "PUT", body: { value } }));
        dataChanged("series");
      } catch (e) { toast(e.message, 6000, "error"); }
      this.choiceBusy = false;
      this.reload();  // shows what was saved (or puts the old value back), and any status change
    },
    setTab(tab) { location.replace(`#/series/${this.s.id}${tab ? "?tab=" + tab : ""}`); },  // "" or "files"

    // "Read", "Page 5 of 20" or "20 pages"; withPages: a read one says its pages too, "Read · 20 pages"
    bookState(b, withPages = false) {
      if (b.error) return "";
      const pages = tn("{n} page", "{n} pages", b.page_count, { n: fmtNum(b.page_count) });
      const state = b.completed ? t("Read") + (withPages ? " · " + pages : "")
        : b.page ? t("Page {page} of {pages}", { page: fmtNum(b.page + 1), pages: fmtNum(b.page_count) }) : pages;
      return state + (b.duplicate ? " · " + t("duplicate") : "");
    },
    async markAll(read) {  // every book read (true) or unread (false, asks first)
      if (!read && !await kit.confirm({ title: t("Clear the progress?"), danger: true, confirm: t("Clear progress"),
          text: t("Clear progress for every book in this series? It will also be removed from Continue reading.") })) return;
      await api(`/api/series/${this.s.id}/${read ? "mark-read" : "mark-unread"}`, { method: "POST" });
      dataChanged("series");
      this.reload();
    },
    async markBooks(books, read) {  // several books read (true) or unread (false), then one reload
      const todo = books.filter((b) => !!b.completed !== read);
      if (!todo.length) return;
      await Promise.all(todo.map((b) => api(`/api/books/${b.id}/progress`, { method: "PUT",
        body: { page: read ? Math.max(0, b.page_count - 1) : 0, completed: read } })));
      dataChanged("series");
      await this.reload();
    },
    /* ---- the shelf's spines (#337): which cover, or a book's own picture; admins ---- */
    // each says why when it fails and gives false (true when done)
    async spineCall(url, opts) {
      try { await api(url, opts); } catch (e) { toast(e.message, 6000, "error"); return false; }
      await this.reload();
      return true;
    },
    setSpineFrom(v) {  // "volume" or "series": the series' spines show each volume's cover or the poster
      return this.spineCall(`/api/series/${this.s.id}/bookcase`, { method: "PATCH", body: { spine_from: v } });
    },
    setBookSpine(b, v) {  // "volume", "series", or null: as the series says
      return this.spineCall(`/api/books/${b.id}/spine`, { method: "PATCH", body: { spine_from: v } });
    },
    uploadSpine(b, file) {  // a picture of the book's spine; true when it was taken
      return this.uploadPicture(`/api/books/${b.id}/spine`, file);
    },
    async uploadPicture(url, file) {
      const form = new FormData();
      form.append("file", file);
      try {
        const res = await fetch(url, { method: "POST", body: form });
        if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
      } catch (e) { toast(e.message, 7000, "error"); return false; }
      await this.reload();
      return true;
    },
    removeSpine(b) {
      return this.spineCall(`/api/books/${b.id}/spine`, { method: "DELETE" });
    },
    /* ---- the books' fronts on the shelf (#351, step 3): the same, chosen apart from the spines ---- */
    setCoverFrom(v) {  // "volume" or "series": the series' books show each volume's cover or the poster
      return this.spineCall(`/api/series/${this.s.id}/bookcase`, { method: "PATCH", body: { cover_from: v } });
    },
    setBookCover(b, v) {  // "volume", "series", or null: as the series says
      return this.spineCall(`/api/books/${b.id}/cover`, { method: "PATCH", body: { cover_from: v } });
    },
    uploadCover(b, file) {  // a picture of the book's front (upright); true when it was taken
      return this.uploadPicture(`/api/books/${b.id}/cover`, file);
    },
    removeCover(b) {
      return this.spineCall(`/api/books/${b.id}/cover`, { method: "DELETE" });
    },
    async toggleBook(b) {  // one book read, or unread again
      await api(`/api/books/${b.id}/progress`, { method: "PUT",
        body: { page: b.completed ? 0 : b.page_count - 1, completed: !b.completed } });
      dataChanged("series");
      this.reload();
    },
    // "Read up to here" only helps when some book before this one (its place in books) is still unread
    unreadBefore(i) {
      return this.books.slice(0, i).some((x) => !x.completed);
    },
    async readUpTo(b) {  // this book and every one before it read
      await api(`/api/series/${this.s.id}/mark-read?before_book=${b.id}`, { method: "POST" });
      await api(`/api/books/${b.id}/progress`, { method: "PUT", body: { page: 0, completed: true } });
      dataChanged("series");
      this.reload();
    },
    bookProgress(b) { return b.page_count ? Math.round((b.page + 1) / b.page_count * 100) : 0; },  // % read
    /* ---- manual chapter numbers for one file (Files tab) ---- */
    numbersForm(b) {  // the form's starting values: the owner's numbers, else the file name's
      const o = b.override, pick = (manual, auto) => (manual ?? auto ?? "");
      return {
        volume: pick(o.volume, b.volume),
        chapter: pick(o.chapter, b.chapter),
        chapter_end: o.chapter !== null ? (o.chapter_end ?? "") : (b.chapter_end ?? ""),
        extra: o.extra ?? b.extra,
        hidden: b.hidden_by_owner,
      };
    },
    async saveNumbers(b, f) {  // true once saved (the list is re-ordered)
      const num = (v) => (v === "" || v === null ? null : +v);
      // only values that differ from what the file name says become manual overrides
      const chapterChanged = num(f.chapter) !== b.chapter || num(f.chapter_end) !== b.chapter_end;
      const body = {
        volume: num(f.volume) !== b.volume ? num(f.volume) : null,
        chapter: chapterChanged ? num(f.chapter) : null,
        chapter_end: chapterChanged ? num(f.chapter_end) : null,
        extra: f.extra !== b.extra ? f.extra : null,
        hidden: f.hidden,
      };
      if (body.chapter === null && chapterChanged && num(f.chapter_end) !== null) {
        toast(t("Enter the first chapter of the range"));
        return false;
      }
      try {
        await api(`/api/books/${b.id}`, { method: "PATCH", body });
        toast(t("Saved. The list is re-ordered."));
        dataChanged("series");
        this.reload();
        return true;
      } catch (e) { toast(e.message, 6000, "error"); return false; }
    },
    async resetNumbers(b) {  // back to the numbers from the file name
      await api(`/api/books/${b.id}`, { method: "PATCH", body: { reset: true } });
      toast(t("Back to the numbers from the file name"));
      this.reload();
    },
    // the same change to several files (the Files tab's selection, #340): { volume } (null: the file
    // names' again), { extra }, { hidden } or { reset: true }. One request; true once saved
    async saveMany(ids, change) {
      try {
        const { done } = await api(`/api/series/${this.s.id}/books`, { method: "PATCH", body: { ids, ...change } });
        toast(tn("Saved {n} file. The list is re-ordered.", "Saved {n} files. The list is re-ordered.", done));
        dataChanged("series");
        this.reload();
        return true;
      } catch (e) { toast(e.message, 6000, "error"); return false; }
    },
    /* ---- the books' order by hand (#530; Files tab, where `books` is every file) ---- */
    // older revisions have no place of their own: they're listed last and can't be moved
    canMove(b) { return !b.older_revision; },
    // the book to place `to` (0: the first). It shows at once and is saved at once, or after `wait` ms
    // without another move (arrow keys: a run of presses is one save)
    moveBook(b, to, wait = 0) {
      const list = this.books.filter((x) => this.canMove(x)), from = list.findIndex((x) => x.id === b.id);
      to = Math.max(0, Math.min(to, list.length - 1));
      if (this.tab !== "files" || from < 0 || from === to) return;
      const id = this.s.id;
      if (order.next && order.next.id !== id) this.saveOrder();  // another series' move still waiting
      // what the waiting move started from: the order, and which of the moved books were placed already
      const before = order.next?.before || list.map((x) => x.id).join(), was = { ...order.next?.was };
      const [moved] = list.splice(from, 1);
      list.splice(to, 0, moved);
      list.forEach((x, i) => { x.sort_index = i + 1; });
      was[moved.id] ??= !!moved.placed;
      moved.placed = true;
      this.books = [...list, ...this.books.filter((x) => !this.canMove(x))];
      clearTimeout(order.timer);
      const ids = list.map((x) => x.id);
      if (ids.join() === before) {  // moved and straight back: nothing to save
        order.next = null;
        for (const x of list) if (x.id in was) x.placed = was[x.id];
        if (order.held && !order.count) this.reloadIfOpen(id);
        return;
      }
      order.next = { id, ids, moved: Object.keys(was).map(Number), before, was,
                     text: t("Moved: {row} is number {n} now", { row: moved.label, n: fmtNum(to + 1) }) };
      if (wait) order.timer = setTimeout(() => this.saveOrder(), wait); else this.saveOrder();
    },
    // keepalive: a save on its way gets there when the page is closed (a browser takes up to 64 KB so)
    sendOrder(move) {
      return api(`/api/series/${move.id}/reorder`, { method: "POST", keepalive: move.ids.length < 4000,
        body: { ids: move.ids, moved: move.moved } });
    },
    // the page closes: what still waits goes out now, for each series the last order with every moved book
    flushOrder() {
      clearTimeout(order.timer);
      const last = new Map();
      for (const m of [...order.queue, order.next].filter(Boolean)) {
        last.set(m.id, { ...m, moved: [...new Set([...(last.get(m.id)?.moved || []), ...m.moved])] });
      }
      Object.assign(order, { queue: [], next: null });
      for (const m of last.values()) this.sendOrder(m).catch(() => {});
    },
    // load the series again if its page is still the one open; else it's loaded when it's opened again
    async reloadIfOpen(id) {
      const app = Alpine.store("app");
      if (app.view === "series" && String(app.id) === String(id)) await this.reload();
      else if (String(this.loadedFor).startsWith(`${id}|`)) this.loadedFor = null;
    },
    // the saves go one after the other, so an older order can't answer last and win; the list is loaded
    // again only once nothing waits any more
    saveOrder() {
      clearTimeout(order.timer);
      const move = order.next;
      order.next = null;
      if (!move) return order.saving;
      order.count++;
      order.queue.push(move);
      order.saving = order.saving.then(async () => {
        if (order.queue.includes(move)) {  // else flushOrder() has sent it
          order.queue = order.queue.filter((m) => m !== move);
          try {
            await this.sendOrder(move);
            dataChanged("series");
            toast(move.text);
          } catch (e) { toast(e.message, 6000, "error"); }
        }
        order.count--;
        order.held = !!order.next;  // the list is loaded again after the move that waits now
        if (!order.count && !order.next) await this.reloadIfOpen(move.id);
      });
      return order.saving;
    },
    async resetPlace(b) {  // a book placed by hand goes back to where its numbers put it
      const id = this.s.id;
      await this.saveOrder();
      try {
        await api(`/api/series/${id}/reorder?book_id=${b.id}`, { method: "DELETE" });
        toast(t("{book} is back in its own place", { book: b.label }));
        dataChanged("series");
      } catch (e) { toast(e.message, 6000, "error"); }
      await this.reloadIfOpen(id);
    },
    async resetOrder() {  // all of them; asks first
      const n = this.books.filter((b) => b.placed).length, id = this.s.id;
      if (!await kit.confirm({ title: t("Reset the manual order?"), danger: true, confirm: t("Reset manual order"),
          text: tn("{n} file you placed by hand goes back to where its numbers put it.",
                   "{n} files you placed by hand go back to where their numbers put them.", n) })) return;
      await this.saveOrder();
      try {
        await api(`/api/series/${id}/reorder`, { method: "DELETE" });
        toast(t("The files are back in their own order"));
        dataChanged("series");
      } catch (e) { toast(e.message, 6000, "error"); }
      await this.reloadIfOpen(id);
    },

    /* ---- the folder path: copy it (to paste into a file manager) ---- */
    get path() { return this.s.host_path || this.s.folder_path; },  // on the NAS when known, else in Docker
    async copyPath() {  // true when copied
      if (await copyText(this.path)) return true;
      toast(t("Couldn't copy. Select the path and copy it by hand."), 5000, "error");
      return false;
    },

    /* ---- re-read this series' folder ---- */
    rescanning: false,
    async rescan() {
      this.rescanning = true;
      try {
        const r = await api(`/api/series/${this.s.id}/rescan`, { method: "POST" });
        if (r.removed) {
          toast(r.option_off ? t("Files in the main folder aren't series any more (Settings → Library folders), so the series was hidden. The file is still there.")
            : this.s.is_file ? t("The series' file is gone, so the series was removed from the library")
              : t("The series folder is gone, so the series was removed from the library"), r.option_off ? 8000 : undefined);
          dataChanged("series");
          refreshAttentionCount();
          location.hash = "#/library";
          return;
        }
        const files = tn("{n} file", "{n} files", r.books);
        toast(r.errors ? t("Rescanned: {files}, {errors} with errors", { files, errors: r.errors }) : t("Rescanned: {files}", { files }));
        dataChanged("series");
        refreshAttentionCount();
        this.reload();
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.rescanning = false; }
    },
    /* ---- delete some of the books' files (#694): asks first ---- */
    deletingBooks: [],  // their ids, from the click until they're gone (or it was cancelled)
    isDeleting(b) { return this.deletingBooks.includes(b.id); },
    // what a book's own button says: a chapter, a whole volume, or neither (an extra, no number in its name)
    // sure: the same in the dialog, without the "…"
    deleteLabel(b, sure = false) {
      if ((b.override.chapter ?? b.chapter) !== null) return sure ? t("Delete chapter") : t("Delete chapter…");
      if ((b.override.volume ?? b.volume) !== null) return sure ? t("Delete volume") : t("Delete volume…");
      return sure ? t("Delete file") : t("Delete file…");
    },
    // true once they're deleted; "series" when they're all the series has and the person would rather delete that
    async deleteBooks(books) {
      if (!books.length || this.deletingBooks.length) return false;
      const id = this.s.id, ids = books.map((b) => b.id), n = ids.length, url = `/api/series/${id}/books/delete`;
      const here = () => Alpine.store("app").view === "series" && this.s?.id === id;
      let sent = false;
      this.deletingBooks = ids;
      try {
        await this.saveOrder();  // a move that still waits
        const info = await api(`${url}-info`, { method: "POST", body: { ids } });
        if (!here()) return false;  // no dialog over another page
        const said = await askDeleteFiles(info, {
          title: n === 1 ? t("Delete “{name}”?", { name: books[0].label }) : tn("Delete {n} file?", "Delete {n} files?", n),
          confirm: n === 1 ? this.deleteLabel(books[0], true) : tn("Delete {n} file", "Delete {n} files", n),
        });
        if (said !== "files") return said === "series" ? said : false;
        sent = true;
        await api(url, { method: "POST", body: { ids } });
        toast(n === 1 ? t("Deleted: {title}", { title: books[0].label }) : tn("{n} file deleted", "{n} files deleted", n));
        return true;
      } catch (e) {
        toast(e.message, 8000, "error");
        sent ||= e.status === 404;  // deleted somewhere else
        return false;
      } finally {
        if (sent) {  // after an error too: some of them may be gone
          dataChanged("series");
          refreshAttentionCount();
          await this.reloadIfOpen(id);
        }
        this.deletingBooks = [];
      }
    },
    /* ---- delete the series and its folder: ask deleteInfo() first and show it, then delete() ---- */
    // { folder, is_file (folder is its one file, #628), files, size, can_delete, reason }, or null (an error was shown)
    async deleteInfo() {
      try { return await api(`/api/series/${this.s.id}/delete-info`); }
      catch (e) { toast(e.message, 6000, "error"); return null; }
    },
    async delete() {  // true once deleted (the app goes back to the library)
      const title = this.s.title;
      try {
        await api(`/api/series/${this.s.id}`, { method: "DELETE" });
        toast(t("Deleted: {title}", { title }));
        dataChanged("series");
        refreshAttentionCount();
        location.hash = "#/library";
        return true;
      } catch (e) {
        toast(e.message, 8000, "error");
        this.reload();  // a partial delete: show what is left
        return false;
      }
    },
  };
}
