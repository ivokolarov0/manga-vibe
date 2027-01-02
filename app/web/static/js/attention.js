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
/* The queue of picks (#666): the server matches them one after another. While some wait it's asked for again and
   again, on every page, as what's shown there changes too. */
const PICKS_EVERY = 1500;
let picksRevision = 0, picksTimer = null, picksSent = Promise.resolve();
const picksCancelled = new Set();  // series ids, while they're being cancelled

// one after another, so the server gets them in the order they were pressed
async function sendPick(id, { provider, provider_id }) {
  const before = picksSent;
  let sent;
  picksSent = new Promise((done) => { sent = done; });
  await before;
  try {
    await loadPicks(`/api/series/${id}/pick`, { method: "POST", body: { provider, provider_id } }, sent);
  } catch (e) {
    loadPicks().catch(() => {});  // no answer in time: the server may have it all the same
    throw e;
  }
}
// `path`: any of the requests that answer with the queue. `answered`: called once it's answered, or failed.
// With a timeout: one that hangs would hold up the picks after it, and the polling
async function loadPicks(path = "/api/metadata/picks", opts = {}, answered = () => {}) {
  const app = Alpine.store("app");
  try {
    const queue = await api(path, { timeout: LOAD_TIMEOUT, ...opts }).finally(answered);
    if (queue.revision < picksRevision) return;  // from before the one that's shown
    picksRevision = queue.revision;
    await showPicks(app, queue);
  } catch (e) {
    if (e.status === 401 || e.status === 403) app.picks = [];  // logged out: no more asking
    throw e;
  } finally {
    if (app.picks.some((p) => p.state !== "failed")) {
      clearTimeout(picksTimer);
      picksTimer = setTimeout(pollPicks, PICKS_EVERY);
    }
  }
}
function pollPicks() {
  // a tab in the background asks nothing: its lists wouldn't load either
  if (document.hidden) picksTimer = setTimeout(pollPicks, PICKS_EVERY);
  else loadPicks().catch(() => {});  // tried again while some wait
}
/* Rows that are done with go at once, and the numbers with them: on a big library the answer that says so takes
   seconds. Call refreshAttentionCount() right after it, for the rows that take their place. `list`: only when that
   one is open; null: any (the series is gone), also as one of a Same match group's */
function dropAttentionRows(seriesIds, list = "matches") {
  const gone = (x) => seriesIds.includes(x.series_id);
  // the row without them, or null: a group of one isn't a match any more
  const left = (x) => {
    if (!x.members?.some(gone)) return gone(x) ? null : x;
    const members = x.members.filter((m) => !gone(m));
    return members.length > 1 ? { ...x, members } : null;
  };
  changeAttentionRows(left, list);
}
/* The same for one file of a Duplicates card: the card goes with it when only one is left */
function dropDuplicate(key, bookId) {
  changeAttentionRows((x) => {
    if (x.key !== key) return x;
    const files = x.files.filter((f) => f.book_id !== bookId);
    return files.length > 1 ? { ...x, files } : null;
  }, "duplicates");
}
// `left`: what a row is now, or null when it's done with
function changeAttentionRows(left, list) {
  const app = Alpine.store("app"), p = app.attPage;
  if (!p || (list && p.list !== list)) return;
  const now = p.rows.map(left), rows = now.filter(Boolean);
  if (now.every((x, i) => x === p.rows[i])) return;
  // a tab in the background doesn't load the page that comes next (refreshAttentionCount): the row stays until then
  if (!rows.length && p.pages > 1 && document.hidden) return;
  const less = p.rows.filter((x, i) => !now[i] && !x.ignored).length;
  const alert = ATT_TABS.find(([k]) => k === p.list)?.[3];
  for (const c of [app.att, p.part && app.att?.parts?.[p.part]]) {
    if (!c?.counts) continue;
    c.counts = { ...c.counts, [p.list]: Math.max(0, (c.counts[p.list] || 0) - less) };
    if (alert) c.count = Math.max(0, c.count - less);
  }
  if (alert) app.attentionCount = Math.max(0, app.attentionCount - less);
  app.attPage = rows.length || p.pages <= 1 ? { ...p, rows } : null;  // none left, but more pages: "Loading…"
}
/* A row that goes away closes up first, so the ones under it slide up instead of jumping to where it was pressed.
   Whatever took it out of the list (a match, Delete, Ignore, a new answer), it's gone from the data at once: here its
   element is put back, in a box that closes (.att-leaving, attention.css) and can't be pressed. Not when another
   list, part or page is opened: then all the rows are others. `view`: the page's section */
const ATT_ROWS = ".item, .att-card, .att-row, .dup-group";
function slideRowsAway(view) {
  const app = Alpine.store("app"), shownNow = () => JSON.stringify([attentionAsk(app), app.showIgnored]);
  let shown = shownNow();
  new MutationObserver((changes) => {
    const before = shown;
    shown = shownNow();
    // no page and none on its way: the list couldn't be loaded, so its rows aren't done with
    const lost = !app.attPage && !app.attLoading;
    if (shown !== before || lost) return view.querySelectorAll(".att-leaving").forEach((box) => box.remove());
    if (document.hidden) return;
    const boxes = new Map(), placeOf = (n) => boxes.get(n) || n;
    // the last one taken out first: what was beside each of them is back in the list by then
    for (const { target, removedNodes, previousSibling, nextSibling } of changes.reverse()) {
      for (const row of [...removedNodes].reverse()) {
        // only moved, or its whole list went away, or a box that has closed
        if (row.parentNode || !target.isConnected || row.matches?.(".att-leaving")) continue;
        const next = placeOf(nextSibling), prev = placeOf(previousSibling);
        // Alpine empties a row before it takes it out (its candidates, "Matching…"): they go back in, so it closes
        // from its full height
        if (target.closest(".att-leaving")) {
          if (next?.parentNode === target) next.before(row);
          else if (prev?.parentNode === target) prev.after(row);
          continue;
        }
        if (!row.matches?.(ATT_ROWS)) continue;
        const box = document.createElement("div");
        box.className = "att-leaving";
        box.inert = true;
        box.setAttribute("x-ignore", "");  // Alpine is done with it
        box.style.setProperty("--gap", getComputedStyle(target).rowGap.replace("normal", "0px"));
        if (next?.parentNode === target) next.before(box);
        else if (prev?.parentNode === target) prev.after(box);
        else continue;
        box.append(document.createElement("div"));
        box.firstChild.append(row);
        boxes.set(row, box);
        box.addEventListener("animationend", (e) => { if (e.target === box) box.remove(); });
        setTimeout(() => box.remove(), 1000);  // no animation, or it was cut short
      }
    }
  }).observe(view, { childList: true, subtree: true });
}
async function showPicks(app, { picks, matched, since }) {
  const left = app.picks.filter((p) => p.state !== "failed" && !picksCancelled.has(p.series_id)
    && !picks.some((q) => q.id === p.id)).map((p) => ({ ...p, state: "matching" }));
  app.picks = picks;
  if (!left.length) return;
  const done = matched.filter((m) => left.some((p) => p.id === m.id)), lost = left.filter((p) => p.id < since).length;
  if (lost) {
    toast(tn("{n} series wasn't matched, because MangaVibe was restarted. Press Use again.",
      "{n} series weren't matched, because MangaVibe was restarted. Press Use again.", lost), 8000, "error");
  } else if (done.length && app.view !== "read") {  // nothing over a page that's being read
    toast(done.length === 1 ? t("Matched: {title}", { title: done[0].title })
      : tn("{n} series matched", "{n} series matched", done.length));
  }
  const ids = left.map((p) => p.series_id);
  app.picksLeft = [...app.picksLeft, ...left];
  dropAttentionRows(left.filter((p) => done.some((m) => m.id === p.id)).map((p) => p.series_id));
  dataChanged("series");
  try { await refreshAttentionCount(); } finally {  // their buttons stay off until the rows are gone
    app.picksLeft = app.picksLeft.filter((p) => !ids.includes(p.series_id));
  }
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
    /* ---- "Use": the pick goes into the server's queue, so the next row's can be pressed right away (#666) ---- */
    asking: {},  // series id -> its pick, from the click until the server has it
    async use(x, c) {
      const id = x.series_id;
      if (this.rowBusy(x)) return;
      this.asking = { ...this.asking, [id]: { series_id: id, provider: c.provider, provider_id: c.provider_id, state: "waiting" } };
      try {
        await sendPick(id, c);
      } catch (e) {
        toast(e.message, 6000, "error");
        if (e.status === 404) this.afterChange();  // deleted somewhere else: its row goes too
      } finally {
        const { [id]: _, ...rest } = this.asking;
        this.asking = rest;
      }
    },
    // the row's pick; with c, only if it's this candidate
    pickOf(x, c) {
      const app = this.$store.app, its = (p) => p.series_id === x.series_id;
      const p = this.asking[x.series_id] || app.picks.find(its) || app.picksLeft.find(its);
      return p && (!c || (p.provider === c.provider && p.provider_id === c.provider_id)) ? p : null;
    },
    isWaiting(x, c) { return this.pickOf(x, c)?.state === "waiting"; },
    // without c: also when it's Fix match that is matching it
    isMatching(x, c) { return this.pickOf(x, c)?.state === "matching" || (!c && this.isFixing(x)); },
    // what the row says while its series is matched, or waits for that: green with a check mark (.matching)
    matchText(x) { return this.isMatching(x) ? t("Matching…") : this.isWaiting(x) ? t("Waiting…") : ""; },
    pickLabel(x, c) {
      return this.isMatching(x, c) ? t("Matching…") : this.isWaiting(x, c) ? t("Waiting…")
        : this.pickOf(x, c) ? t("Try again") : t("Use");
    },
    canCancel(x, c) { return this.isWaiting(x, c) && !this.asking[x.series_id]; },
    async cancelPick(x, button) {
      const id = x.series_id;
      picksCancelled.add(id);  // gone from the queue isn't done then, whichever answer says so first
      try {
        await loadPicks(`/api/series/${id}/pick`, { method: "DELETE" });
        // Cancel is gone: the focus goes on to Use beside it
        this.$nextTick(() => button.nextElementSibling?.focus({ preventScroll: true }));
      } catch (e) { toast(e.message, 6000, "error"); } finally { picksCancelled.delete(id); }
    },
    init() {
      if (this.open) loadPicks().catch(() => {});  // picked before a reload, or in another tab
      this.$watch("open", (open) => { if (open) loadPicks().catch(() => {}); });
    },
    // Fix match's own button keeps the focus its dialog gives back when it's closed meanwhile: aria-disabled, and
    // nothing happens here
    isFixing(x) { return this.$store.app.fixing.includes(x.series_id); },
    fix(x) { if (!this.rowBusy(x)) this.$store.app.openFix(x.series_id); },  // it loads the list again by itself
    sharedLabel(g) { return t("Same {ids}", { ids: g.shared.map((x) => `${ID_NAMES[x.site] || x.site} #${x.id}`).join(", ") }); },
    async dontMatch(x) {
      await api(`/api/series/${x.series_id}/ignore-match`, { method: "POST" });
      dropAttentionRows([x.series_id]);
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
    deleting: {},  // series id -> "checking" from the click (its files are counted), "asking" while the
    // dialog is open, "deleting" once confirmed
    // the row's series is being matched (or waits for it), rescanned or deleted: its buttons are off. "checking" and
    // "asking" too, but not for Delete series itself (deleteBusy): the dialog gives the focus back to it
    deleteBusy(x) {
      return this.isWaiting(x) || this.isMatching(x) || !!this.rescanning[x.series_id] || !!this.merging[x.series_id]
        || this.deleting[x.series_id] === "deleting" || this.fileDeleting[x.series_id]?.state === "deleting";
    },
    rowBusy(x) { return this.deleteBusy(x) || !!this.deleting[x.series_id] || !!this.fileDeleting[x.series_id]; },
    /* ---- Duplicates: delete one of a card's files, after asking (#694) ---- */
    fileDeleting: {},  // series id -> { book, state }: one of its files at a time, with `deleting`'s states
    fileState(f) { return Object.values(this.fileDeleting).find((x) => x.book === f.book_id)?.state || ""; },
    async deleteFile(d, f) {
      const id = d.series_id, list = this.kind, part = this.part, url = `/api/series/${id}/books/delete`;
      if (this.rowBusy(d)) return;
      const opts = { method: "POST", body: { ids: [f.book_id] } };
      const state = (s) => { this.fileDeleting = { ...this.fileDeleting, [id]: { book: f.book_id, state: s } }; };
      const done = () => {
        const { [id]: _, ...rest } = this.fileDeleting;
        this.fileDeleting = rest;
      };
      state("checking");
      try {
        const info = await api(`${url}-info`, opts);
        if (!this.open || this.kind !== list || this.part !== part) return;  // no dialog over another page
        state("asking");
        const said = await askDeleteFiles(info, { title: t("Delete this file of {name}?", { name: `${d.series}, ${d.label}` }), confirm: t("Delete file") });
        if (said === "series") {
          done();  // else the row is busy
          return await this.deleteSeries(d);
        }
        if (!said) return;
        state("deleting");
        try {
          await api(url, opts);
          toast(t("Deleted: {title}", { title: f.file }));
          dropDuplicate(d.key, f.book_id);
        } catch (e) { toast(e.message, 8000, "error"); }
        dataChanged("series");
        await refreshAttentionCount();  // awaited: the buttons stay off until what's shown is right
      } catch (e) {
        toast(e.message, 8000, "error");
        if (e.status === 404) this.afterChange();  // deleted somewhere else
      } finally { done(); }
    },
    /* ---- Same match: all of a group's series in one folder, after asking for its name: they become one series ---- */
    merging: {},  // series id -> "checking" from the click, "asking" while the dialog is open, "moving" after it
    mergeState(g) { return this.merging[g.members[0]?.series_id] || ""; },
    // something else is done with one of them. Not while it's its own: the dialog gives the focus back to the button
    mergeBusy(g) { return !this.mergeState(g) && g.members.some((m) => this.rowBusy(m)); },
    async mergeSeries(g) {
      if (this.mergeState(g) || this.mergeBusy(g)) return;
      const ids = g.members.map((m) => m.series_id), list = this.kind, part = this.part;
      const left = () => !this.open || this.kind !== list || this.part !== part;  // no dialog over another page
      const state = (s) => { this.merging = { ...this.merging, ...Object.fromEntries(ids.map((id) => [id, s])) }; };
      state("checking");
      try {
        const info = await api(`/api/merge-series?${new URLSearchParams(ids.map((id) => ["ids", id]))}`);
        if (left()) return;
        if (!info.can_merge) return toast(info.reason, 10000, "error");
        let name = info.name, refused = "";
        for (;;) {
          state("asking");
          name = await kit.prompt({ title: t("Put these series in one folder"), label: t("Name of the folder"), value: name,
            confirm: t("Create and move"),
            text: refused || t("They are moved into this folder in {folder} and become one series. Their reading progress is kept.", { folder: info.root }),
            list: g.members.map((m) => m.folder) });
          if (name === null) return;
          state("moving");
          try {
            const done = await api("/api/merge-series", { method: "POST", body: { ids, name } });
            toast(t("Moved to {folder}", { folder: done.folder }));
            dropAttentionRows(ids, "same");
            break;
          } catch (e) {
            if ((e.status !== 400 && e.status !== 409) || left()) throw e;
            refused = e.message;  // e.g. there's a folder with this name: asked again, with what was typed
          }
        }
        dataChanged("series");
        await refreshAttentionCount();  // awaited: the buttons stay off until the card is gone
      } catch (e) {
        toast(e.message, 8000, "error");
        this.afterChange();  // one may be gone, or the answer didn't come: what's there now
      } finally {
        this.merging = Object.fromEntries(Object.entries(this.merging).filter(([id]) => !ids.includes(Number(id))));
      }
    },
    async deleteSeries(x) {
      const { series_id: id, series: title } = x, list = this.kind, part = this.part;
      if (this.rowBusy(x)) return;
      this.deleting = { ...this.deleting, [id]: "checking" };
      try {
        const info = await api(`/api/series/${id}/delete-info`);
        if (!this.open || this.kind !== list || this.part !== part) return;  // left while a big folder was being counted
        if (!info.can_delete) return toast(info.reason, 10000, "error");
        this.deleting = { ...this.deleting, [id]: "asking" };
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
          dropAttentionRows([id], null);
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
