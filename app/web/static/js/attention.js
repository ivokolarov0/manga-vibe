/* Needs attention; its counts and rows are loaded by refreshAttentionCount() in app.js. Loaded after app.js, whose
   header says what is in which script. */
"use strict";

/* ---------------- needs attention (a part of Settings) ---------------- */

// One Settings page (#/settings/attention, issue #435) with a tab for each list: #/settings/attention/<list>
// (or ?tab=<list>) opens one. Without one (or with a list that isn't there, e.g. its plugin is off), the
// first list with rows, alerts first, once the counts are in; all empty: the first list.
// ?page=2 is a page of the list (issue #647): only that page's rows are loaded ($store.app.attPage), with the
// counts of all the lists ($store.app.att), by refreshAttentionCount().
// ?part=3 shows one part of every list, e.g. a library's (issue #634); without it, everything. Which parts there are
// is a plugin's (attention_part(), Plugin API 114), with their tabs in the attention-tabs slot.
function attentionAddress(list, page = 1, part = "") {
  const query = new URLSearchParams({ ...(part && { part }), ...(page > 1 && { page }) }).toString();
  return `#/settings/attention/${list}${query ? `?${query}` : ""}`;
}
// the list, part and page the address asks for, { list, part, page }; null outside this page, or with no list there is
function attentionAsk(app) {
  if (app.view !== "settings" || app.sub !== "attention" || !app.admin) return null;
  const list = [app.sub2, app.params.tab].find((k) => k && ATT_TABS.some(([key]) => key === k));
  return list ? { list, part: app.params.part || "", page: Math.min(Math.max(1, parseInt(app.params.page) || 1), 1e6) } : null;
}
function attentionView() {
  return {
    get a() { return this.$store.app.att; },
    get lists() { return this.$store.app.admin ? ATT_TABS : []; },
    get here() { return this.$store.app.view === "settings" && this.$store.app.sub === "attention"; },
    get open() { return this.here && this.lists.length > 0; },
    // the list the address asks for, if there is one (the path's, else ?tab=; one that isn't there is skipped)
    get asked() { return attentionAsk(this.$store.app)?.list || null; },
    // the page of it: the address's (?page=)
    get page() { return attentionAsk(this.$store.app)?.page || 1; },
    // the part shown (?part=, e.g. a library's id); "": everything
    get part() { return this.here ? this.$store.app.params.part || "" : ""; },
    // the part's own counts, like GET /api/attention's; everything's too when no plugin splits the page
    get counted() { return this.part && this.a?.parts ? this.a.parts[this.part] : this.a; },
    // for the tabs in the attention-tabs slot: a part's problems, "" for everything's (Settings' red number)
    partCount(k) { return (k ? this.a?.parts?.[k]?.count : this.a?.count) || 0; },
    // whether the parts are this plugin's: only one can split the page. True too until the counts are here
    splitBy(id) { return !this.a || this.a.parts_by === id; },
    // the open list stays; its first page
    pickPart(k) { if (this.open) location.replace(attentionAddress(this.kind || "", 1, String(k))); },
    pages() {
      const p = this.$store.app.attPage;
      return p?.list === this.kind && p.part === this.part ? p.pages : 1;
    },
    get pageNums() { return pageList(this.page, this.pages()); },
    goPage(n) {  // a new history entry, so Back returns to the last page
      location.hash = attentionAddress(this.kind, Math.min(Math.max(1, n), this.pages()), this.part);
      scrollTo(0, 0);
    },
    // the page asked for is here (else it's on its way, or couldn't be loaded: attError)
    get ready() {
      const p = this.$store.app.attPage;
      return !!p && p.list === this.kind && p.part === this.part && p.page === this.page
        && p.ignored === this.$store.app.showIgnored;
    },
    // the open list: the one asked for, else (while the counts load: none) the one to start with
    get kind() {
      if (!this.open) return null;
      return this.asked || (this.a ? this.firstList() : null);
    },
    firstList() {
      const has = ([k]) => this.count(k) > 0;
      return (this.lists.find((l) => l[3] && has(l)) || this.lists.find(has) || this.lists[0])[0];
    },
    // the list picked without asking goes into the address: it stays open while its last rows are fixed
    // (instead of jumping to the next list with rows), and the address can be shared
    // Nothing to show (not an admin, or no plugin has lists; e.g. an old bookmark of a list): Settings
    pinList() {
      if (this.here && !this.open) return location.replace("#/settings");
      if (this.open && !this.asked && this.kind) this.pick(this.kind);
    },
    pick(k) { location.replace(attentionAddress(k, 1, this.part)); },  // its first page; a tab isn't a step back
    count(k) { return this.counted?.counts?.[k] || 0; },
    // the open tab in sight in each row of them that scrolls sideways (.scroll; a narrow screen)
    // (scrollLeft, not scrollIntoView: that would scroll the page too)
    showTab() {
      this.$nextTick(() => {
        for (const row of this.$root.querySelectorAll(".scroll")) {
          const b = row.querySelector(":scope > :is(.active, .on)");
          if (!b) continue;
          const r = row.getBoundingClientRect(), tab = b.getBoundingClientRect();
          if (tab.left < r.left || tab.right > r.right) row.scrollLeft += tab.left - r.left - (r.width - tab.width) / 2;
        }
      });
    },
    get help() { return ATT_TABS.find(([k]) => k === this.kind)?.[2] || ""; },
    get rows() { return this.ready ? this.$store.app.attPage.rows : []; },  // the open page's
    get ignoredCount() { return this.counted?.ignored_counts?.[this.kind] || 0; },
    // files of one series together (a series is never split over two pages), with one shared message if all
    // are the same. kind: the open list; another one has no rows here
    groups(kind = this.kind) {
      const map = new Map();
      for (const x of kind === this.kind ? this.rows : []) {
        if (!map.has(x.series_id)) map.set(x.series_id, { series_id: x.series_id, series: x.series, files: [] });
        map.get(x.series_id).files.push(x);
      }
      return [...map.values()].map((g) => ({
        ...g,
        sameError: new Set(g.files.map((f) => f.error)).size === 1,
        folder: g.files[0].path.slice(0, g.files[0].path.length - g.files[0].file.length),
      }));
    },
    async ignore(key, on = true) {
      await api("/api/attention/ignore", { method: "POST", body: { key, ignore: on, list: this.kind } });
      toast(on ? t("Hidden from this list. “Show ignored” brings it back.") : t("Restored"));
      refreshAttentionCount();
    },
    async ignoreAll(g) {
      const keys = g.files.filter((f) => !f.ignored).map((f) => f.key);
      await api("/api/attention/ignore", { method: "POST", body: { keys, ignore: true, list: this.kind } });
      toast(tn("{n} file hidden from this list", "{n} files hidden from this list", g.files.length));
      refreshAttentionCount();
    },
    toggleIgnored() {
      this.$store.app.showIgnored = !this.$store.app.showIgnored;
      if (this.page > 1) this.pick(this.kind);  // from page 1 again; the new address loads it
      else refreshAttentionCount();
    },
    async hideFile(f) {
      await api(`/api/books/${f.book_id}`, { method: "PATCH", body: { hidden: !f.hidden } });
      toast(f.hidden ? t("File shown again") : t("File hidden from reading (it stays on disk)"));
      this.afterChange();
    },
    matching: null,  // {series_id, provider_id} while a "Use" runs: a spinner on it, the row's buttons off
    async use(x, c) {
      if (this.matching) return;
      this.matching = { series_id: x.series_id, provider_id: c.provider_id };
      try {
        await api(`/api/series/${x.series_id}/match`, { method: "POST", body: { provider: c.provider, provider_id: c.provider_id } });
        toast(t("Matched: {title}", { title: c.title }));
        dataChanged("series");
        await refreshAttentionCount();  // keep the spinner until the row is gone
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.matching = null; }
    },
    isMatching(x, c) { return this.matching?.series_id === x.series_id && (!c || this.matching.provider_id === c.provider_id); },
    fix(x) { this.$store.app.openFix(x.series_id, () => refreshAttentionCount()); },
    sharedLabel(g) { return t("Same {ids}", { ids: g.shared.map((x) => `${ID_NAMES[x.site] || x.site} #${x.id}`).join(", ") }); },
    async dontMatch(x) {
      await api(`/api/series/${x.series_id}/ignore-match`, { method: "POST" });
      this.afterChange();
    },
    rescanning: {},  // series id -> true while its rescan runs
    async rescan(seriesId) {
      if (this.rescanning[seriesId]) return;
      this.rescanning = { ...this.rescanning, [seriesId]: true };
      try {
        const r = await api(`/api/series/${seriesId}/rescan`, { method: "POST" });
        toast(r.removed ? t("The series folder is gone, so the series was removed from the library")
          : r.errors ? t("Rescanned: {files}, {errors} with errors", { files: tn("{n} file", "{n} files", r.books), errors: r.errors })
            : t("Rescanned: {files}", { files: tn("{n} file", "{n} files", r.books) }));
        this.afterChange();
      } catch (e) { toast(e.message, 6000, "error"); } finally {
        const { [seriesId]: _, ...rest } = this.rescanning;
        this.rescanning = rest;
      }
    },
    /* ---- delete a row's series and its folder, after asking (the delete_series() macro's button) ---- */
    deleting: {},  // series id -> "asking" from the click, "deleting" once confirmed
    // the row's series is being matched, rescanned or deleted: its buttons are off. "asking" too, but not for
    // Delete series itself (deleteBusy): the dialog gives the focus back to it
    deleteBusy(x) { return this.isMatching(x) || !!this.rescanning[x.series_id] || this.deleting[x.series_id] === "deleting"; },
    rowBusy(x) { return this.deleteBusy(x) || !!this.deleting[x.series_id]; },
    async deleteSeries(x) {
      const { series_id: id, series: title } = x, list = this.kind, part = this.part;
      if (this.rowBusy(x)) return;
      this.deleting = { ...this.deleting, [id]: "asking" };
      try {
        const info = await api(`/api/series/${id}/delete-info`);
        if (!this.open || this.kind !== list || this.part !== part) return;  // left while a big folder was being counted
        if (!info.can_delete) return toast(info.reason, 10000, "error");
        if (!await kit.confirm({ title: t("Delete the series “{name}”?", { name: title }), danger: true,
            confirm: info.is_file ? t("Delete series and file") : t("Delete series and files"),
            text: t("This is deleted from the drive and from MangaVibe:"),
            list: [info.is_file ? t("the file {file}, and nothing else in its folder", { file: info.folder })
                : t("the folder {folder}", { folder: info.folder }),
              `${tn("{n} file", "{n} files", info.files)}, ${MangaVibe.ui.fileSize(info.size)}`,
              t("its reading progress, metadata and poster")],
            note: t("{warning} The files don't go to a recycle bin.", { warning: t("This can't be undone.") }) })) return;
        this.deleting = { ...this.deleting, [id]: "deleting" };
        try {
          await api(`/api/series/${id}`, { method: "DELETE" });
          toast(t("Deleted: {title}", { title }));
        } catch (e) { toast(e.message, 8000, "error"); }
        // after an error too: some of its files may be gone. Awaited: the buttons stay off until the row is gone
        dataChanged("series");
        await refreshAttentionCount();
      } catch (e) {
        toast(e.message, 8000, "error");
        if (e.status === 404) this.afterChange();  // deleted somewhere else: its row goes too
      } finally {
        const { [id]: _, ...rest } = this.deleting;
        this.deleting = rest;
      }
    },
    afterChange() { refreshAttentionCount(); dataChanged("series"); },
    scoreCls,
  };
}
