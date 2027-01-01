/* The library page and its filter, letter and sort sheets. Loaded after app.js, whose header says what is in which
   script. */
"use strict";

/* ---------------- library grid ---------------- */

// Visible page numbers with gaps collapsed, e.g. 1 … 4 5 6 … 20 ("…" entries are gaps).
function pageList(page, pages) {
  const out = [];
  for (let n = 1; n <= pages; n++) {
    if (n === 1 || n === pages || Math.abs(n - page) <= 1 || (page <= 3 && n <= 4) || (page >= pages - 2 && n >= pages - 3)) out.push(n);
    else if (out[out.length - 1] !== "…") out.push("…");
  }
  return out;
}

// a search without its filters: the search box and the sort stay
function withoutFilters(p) {
  for (const k of lib().params) if (k !== "q" && k !== "sort" && k !== "order") p.delete(k);
  return p;
}
// what a shuffled sort is shuffled by (sorts with `shuffle`, e.g. Random): another number, another order
const newSeed = () => String(Math.floor(Math.random() * 2 ** 31));
const VISIT_SEED = newSeed();
// the first letter a search filters by, as LETTERS has it (a link may say letter=a); "" for none
const letterOf= (p) => (p.get("letter") || "").trim().toUpperCase();

/* MangaVibe.library (Plugin API 19, issue #207): the library page's cards, filters, paging and
   multi-select, for the view that draws it (the view:library plugin's; built in:
   app/plugins/builtin/library_page). An Alpine store ($store.library). It loads what the address and the
   plugins' list scope say by itself; a view draws `items` and calls these. */
function libraryController() {
  // js/loader.js: one for the page, the next cards and the ones shown loaded again, so only the newest of them counts
  const loader = pageLoader();
  const cards = (filters, cursor, limit, opts) => api(`/api/series?cursor=${cursor}&limit=${limit}&${filters}`, opts);
  return {
    items: [], cursor: 0, done: false, loading: false, total: null, key: null, stale: false,
    paged: false, page: 1, size: 60, base: null,
    failed: "",  // why the last load didn't come (shown with "Try again"); "" when it did
    layout: "grid",  // grid (poster cards) | list (one series per row): the library_view setting
    end: null,       // the view's element at the end of the cards: near it, more are loaded (watchEnd)
    get quick() { return quickButtons(); },
    get lib() { return Alpine.store("app").lib; },
    init() {
      const app = () => Alpine.store("app");
      // reload when the filters (URL) change; keep cards + scroll position otherwise
      watchValue(() => app().query, () => { this.endSelect(); this.sync(); });
      watchValue(() => app().view, (v) => {
        if (v !== "library") this.endSelect();
        // a look at a series on the way is fine; back on Home or Settings, nobody is picking filters any more
        if (v === "home" || v === "settings") this.homeRow = null;
        this.sync();
        this.refresh();
      });
      // the list's key says whether the series or the settings change it. After reading only: update the cards in
      // place (now, or when the library is next shown)
      let progress = app().changes.progress;
      onDataChanged(["series", "settings", "progress"], () => {
        if (progress !== app().changes.progress) this.stale = true;
        progress = app().changes.progress;
        this.sync();
        this.refresh();
      });
      // a plugin changed what the lists show (e.g. another library, or one was unlocked)
      watchValue(() => app().listKey, () => { this.endSelect(); this.sync(); });
      queueMicrotask(() => this.sync());
    },
    // the view's element after the last card: more are loaded when it comes near the screen
    watchEnd(el) {
      this.end = el;
      new IntersectionObserver((entries) => {
        if (entries[0].isIntersecting && Alpine.store("app").view === "library" && !this.paged) this.loadMore();
      }, { rootMargin: "800px" }).observe(el);
    },
    // the filters without the page number, and what plugins add (e.g. the library picked): what the API
    // gets besides cursor/limit
    get filters() {
      const p = new URLSearchParams(Alpine.store("app").query);
      p.delete("page");
      // a shuffled list needs a seed, or its pages wouldn't fit together: the address's (setSort, a Home row's
      // "See all"), else this visit's
      if (lib().sortInfo[p.get("sort")]?.shuffle && !p.get("seed")) p.set("seed", VISIT_SEED);
      // an address can say it itself (a Home row's "See all": shelf=3, or shelf= for every library) before the
      // plugin has taken it over
      for (const [k, v] of scopeEntries()) if (!p.has(k)) p.set(k, v);
      for (const k of [...p.keys()]) if (!p.get(k)) p.delete(k);
      if (TIME_ZONE && lib().dates.some(([, , from, to]) => p.get(from) || p.get(to))) p.set("tz", TIME_ZONE);
      return p.toString();
    },
    sync() {
      if (Alpine.store("app").view !== "library") return;
      document.title = Alpine.store("app").brand.title;
      const paged = settings.library_listing === "paged";
      const page = paged ? Math.max(1, parseInt(new URLSearchParams(Alpine.store("app").query).get("page")) || 1) : 1;
      this.layout = settings.library_view === "list" ? "list" : "grid";
      // with a fixed column count, a page is whole rows (80 in 6 columns: 84), so the grid's last row is full
      // (the same in the list view, which switches without reloading)
      const pageSize = +settings.library_page_size || 80, cols = +settings.grid_columns || 0;
      const size = cols ? Math.ceil(pageSize / cols) * cols : pageSize;
      // the same filters show something else once the series or the lists changed (dataChanged), or the titles'
      // language: another key, so an answer from before it is dropped
      const { lists, series } = Alpine.store("app").changes;
      const base = `${paged ? "paged" : "lazy"}:${size}:${this.filters}:${lists}:${series}:${settings.title_language}`;
      const key = `${base}:${page}`;
      if (key === this.key) return;
      const pageChange = paged && base === this.base && this.key !== null;  // same list, other page
      // stale: what's loaded now has the new progress too, so refresh() mustn't load it a second time
      Object.assign(this, { cursor: 0, done: false, loading: false, stale: false, failed: "", key, base, paged, page, size, pageSize });
      if (!pageChange) Object.assign(this, { items: [], total: null });  // a new page keeps the old cards until it arrives
      paged ? this.loadPage(pageChange) : this.loadMore();
    },
    async loadPage(scroll, fail = (e) => this.refused(e)) {
      const shown = await loader.load(this, (opts) => cards(this.filters, (this.page - 1) * this.size, this.size, opts), (data) => {
        if (!data.items.length && data.total && this.page > 1) {  // past the end: the last page, which loads then
          this.goPage(this.pages(data.total), true);
          return false;
        }
        Object.assign(this, { items: data.items, total: data.total, done: true });
      }, fail);
      const view = document.getElementById("library-view");  // the page's section around the view
      if (shown && scroll && view) {
        await Alpine.nextTick();
        const top = view.getBoundingClientRect().top + scrollY - 70;  // clear the top bar
        if (scrollY > top) scrollTo({ top: Math.max(0, top) });
      }
    },
    /* reload the cards already shown without clearing them, so the scroll position stays */
    async refresh() {
      if (!this.stale || Alpine.store("app").view !== "library" || this.key === null) return;
      this.stale = false;
      // keep the old cards without a word, and load them again the next time. Not the ones it may not see any more
      const fail = (e) => {
        if (e.status === 403 || !this.items.length) return this.refused(e);
        Object.assign(this, { failed: "", stale: true });
      };
      if (this.paged) return this.loadPage(false, fail);
      const want = Math.max(this.items.length, 60), filters = this.filters;
      const shown = await loader.load(this, async (opts, isNewest) => {
        const items = [];
        let cursor = 0, data;
        do {
          data = await cards(filters, cursor, Math.min(200, want - items.length), opts);
          items.push(...data.items);
          cursor = data.next_cursor;
        } while (isNewest() && cursor !== null && items.length < want);
        return { items, cursor: cursor ?? items.length, done: cursor === null, total: data.total };
      }, (list) => { Object.assign(this, list); }, fail);
      if (shown) await this.fillScreen();  // the next cards may have been on their way: these took their place
    },
    pages(total = this.total) { return Math.max(1, Math.ceil((total || 0) / this.size)); },
    get pageNums() { return pageList(this.page, this.pages()); },
    get pageInfo() {
      return t("Page {page} of {pages}", { page: this.page, pages: this.pages() }) + " · " + tn("{n} series", "{n} series", this.total);
    },
    pageSizes: PAGE_SIZES,
    pageSize: 80,  // the size picked; size is what a page holds (rounded to whole rows)
    async setPageSize(v) {  // the same setting as Settings → Display → Series per page
      await api("/api/settings", { method: "PUT", body: { library_page_size: +v } });
      await loadSettings();  // the size is in the list's key: it reloads
      const p = libParams();
      if (p.has("page")) navigateLibrary(p);  // back to page 1
    },
    async setLayout(v) {  // the same cards, so nothing reloads
      if (v === this.layout) return;
      this.layout = v;
      try {
        await api("/api/settings", { method: "PUT", body: { library_view: v } });
        await loadSettings();
      } catch (e) {
        toast(t("Could not save the view: {error}", { error: e.message }), 3000, "error");
      }
    },
    goPage(n, replace = false) {
      n = Math.min(Math.max(1, n), this.pages());
      const p = libParams();
      n > 1 ? p.set("page", n) : p.delete("page");
      const url = libraryAt(p);
      replace ? location.replace(url) : (location.hash = url);  // a new history entry, so Back returns to the last page
    },
    // refused (e.g. a library's time unlocked ran out): its cards go, and its plugin asks for the password
    refused(e) {
      if (e.status !== 403) return;
      Object.assign(this, { items: [], cursor: 0, done: false, total: null });
      MangaVibe.denied(e, () => this.retry());
    },
    /* "Try again" after a load failed or timed out */
    retry() { return this.paged ? this.loadPage(false) : this.loadNext(); },
    async loadMore() {
      // after a failure only "Try again" loads more (else scrolling would retry it over and over)
      if (this.paged || this.loading || this.done || this.failed || this.key === null) return;
      await this.loadNext();
    },
    async loadNext() {
      const shown = await loader.load(this, (opts) => cards(this.filters, this.cursor, 60, opts), (data) => {
        this.items.push(...data.items);
        this.cursor = data.next_cursor ?? this.cursor;
        this.done = data.next_cursor === null;
        this.total = data.total;
      }, (e) => this.refused(e));
      if (shown) await this.fillScreen();
    },
    async fillScreen() {  // more cards while the end of the list is still near the screen
      await Alpine.nextTick();
      if (Alpine.store("app").view !== "library") return;  // hidden, everything is at the top: watchEnd goes on later
      if (this.end?.getBoundingClientRect().top < innerHeight + 600) this.loadMore();
    },
    get params() { return new URLSearchParams(Alpine.store("app").query); },
    quickOn(v) {
      const p = this.params, read = getList(p, "read");
      if (v === "fav") return p.get("fav") === "1";
      if (v === "") return !read.length && p.get("fav") !== "1";
      return read.length === 1 && read[0] === v;
    },
    setQuick(v) {
      const p = libParams();
      if (v === "fav") p.get("fav") === "1" ? p.delete("fav") : p.set("fav", "1");
      else if (v === "") { p.delete("read"); p.delete("fav"); }
      else p.set("read", v);
      navigateLibrary(p);
    },
    // toolbar: Filter (with count), Sort, Letter
    get filterCount() {
      const p = this.params;
      return lib().listKeys.reduce((a, k) => a + getList(p, k).length, 0) + (lib().fav && p.get("fav") ? 1 : 0)
        + lib().lengthUnits.filter(([u]) => lengthLabel(p, u)).length + lib().dates.filter((f) => datesLabel(p, f)).length;
    },
    get customSort() { return !!this.params.get("sort"); },
    get letter() { return letterOf(this.params); },
    openSheet(kind) { Alpine.store("app").sheet = kind; },  // the library-query plugin's sheets: filter, sort, letter
    // the filters on, without the sort (the sort button says that one), and clearing only them
    get filterChips() { return this.chips.filter((c) => c.k !== "sort"); },
    clearFilters() { navigateLibrary(withoutFilters(libParams())); },
    // what the quick filters say in one line, for a button that opens them (phones)
    get quickLabel() {
      const read = getList(this.params, "read");
      if (read.length > 1) return tn("{n} statuses", "{n} statuses", read.length);
      if (read.length) return lib().groups.find(([k]) => k === "read")?.[2][read[0]] || read[0];
      // fav=1 in an old link, and filters without Favorites: All
      return (this.quick.find(([v]) => v === "fav" && this.quickOn(v)) || this.quick[0])[1];
    },
    // how many filters are on, for the Filter button: all the ones its sheet or the quick filters show
    get filterTotal() { return this.filterCount + (this.letter ? 1 : 0); },
    // the bar (.lib-bar) is .roomy when its quick filters fit beside the rest in one row, measured: a long sort
    // or another language needs more room. Else they're one button with a menu (css/library.css)
    watchBar(bar) {
      const quick = bar.querySelector(".quick");
      const rest = [...bar.children].filter((el) => el !== quick && !el.matches(".lib-status"));
      const fit = () => {
        const width = bar.clientWidth;
        if (!width) return;  // not showing
        const gap = parseFloat(getComputedStyle(bar).columnGap) || 0;
        // the buttons' own width, from the first to the last: the row around them stretches when there's room
        const buttons = quick.querySelectorAll("button"), box = (el) => el.getBoundingClientRect();
        const own = buttons.length ? box(buttons[buttons.length - 1]).right - box(buttons[0]).left : 0;
        // a button's whole width, with what its shortened texts leave out (the sort's, while not .roomy)
        const cut = (el) => [...el.querySelectorAll(":scope > .tool > span")]
          .reduce((sum, s) => sum + s.scrollWidth - s.clientWidth, 0);
        const need = rest.reduce((sum, el) => sum + box(el).width + cut(el) + gap, own);
        bar.classList.toggle("roomy", width >= 520 && Math.ceil(need) <= width);  // 520: phones' layout, as in the CSS
      };
      const sizes = new ResizeObserver(fit);
      [bar, ...rest].forEach((el) => sizes.observe(el));
      new MutationObserver(fit).observe(quick, { childList: true, subtree: true, characterData: true });
      document.fonts?.ready.then(fit);
    },
    get chips() {
      const p = this.params, out = [], read = getList(p, "read"), quick = this.quick.map(([v]) => v);
      for (const group of lib().groups) {
        const [k] = group;
        // a single reading status shows as a quick button, when it has one
        if (k === "read" && read.length === 1 && quick.includes(read[0])) continue;
        for (const v of getList(p, k)) out.push({ k, v, label: choiceLabel(group, v) });
      }
      // Favorites has a quick button too; with a reading status on, a phone's button only names that one
      if (read.length && lib().fav && p.get("fav") === "1") out.push({ k: "fav", v: "1", label: t("Favorites") });
      if (lib().tags) {
        for (const v of getList(p, "genre")) out.push({ k: "genre", v, label: v });
        for (const v of getList(p, "exclude")) out.push({ k: "exclude", v, label: t("not {tag}", { tag: v }), ex: true });
      }
      for (const [k, title] of lib().names) {
        for (const v of getList(p, k)) out.push({ k, v, label: `${title}: ${v}` });
      }
      for (const [u] of lib().lengthUnits) {
        const label = lengthLabel(p, u);
        if (label) out.push({ k: "length", v: u, label: p.get("length_unknown") ? t("{length} or unknown", { length: label }) : label });
      }
      for (const f of lib().dates) {
        const label = datesLabel(p, f);
        if (label) out.push({ k: "dates", v: f[0], label });
      }
      if (letterOf(p)) out.push({ k: "letter", v: letterOf(p), label: t("Starts with {letter}", { letter: letterOf(p) }) });
      const sort = p.get("sort");
      if (sort && sort !== lib().defaultSort) out.push({ k: "sort", v: sort,
        label: t("Sort: {sort}", { sort: lib().sortInfo[sort]?.label || sort }) + (p.get("order") === "asc" ? " ↑" : "") });
      return out;
    },
    removeChip(c) {
      const p = libParams();
      if (c.k === "sort") { p.delete("sort"); p.delete("order"); p.delete("seed"); }
      else if (c.k === "letter") p.delete("letter");
      else if (c.k === "length") {
        p.delete(`${c.v}_min`); p.delete(`${c.v}_max`);
        if (!lib().lengthUnits.some(([u]) => lengthLabel(p, u))) p.delete("length_unknown");
      } else if (c.k === "dates") {
        for (const k of lib().dates.find((f) => f[0] === c.v)?.slice(2) || []) p.delete(k);
      } else setList(p, c.k, getList(p, c.k).filter((x) => x !== c.v));
      navigateLibrary(p);
    },
    clearAll() {
      const q = this.params.get("q");
      navigateLibrary(new URLSearchParams(q ? { q } : {}));
    },

    /* ---- a row of one's own on Home from these filters (#605): ⋯ → Add to Home, or Settings → Display, which
       opens the library to pick them. Then the page has a bar above the cards (page.html) to save or cancel ---- */
    homeRow: null,  // picking filters for a row: { id, name } of the one being changed, { id: null } for a new one
    get homeRowText() {
      if (!this.homeRow) return "";
      return this.homeRow.id ? t("Change the filters and sort of “{row}”, then save", { row: this.homeRow.name })
        : t("Pick the filters and sort for your new row on Home");
    },
    // what a row keeps: the filters and sort, and what plugins add (the library picked)
    get rowQuery() {
      return [searchQuery(this.params), new URLSearchParams(scopeEntries()).toString()].filter(Boolean).join("&");
    },
    // the filters in words, for a name and the dialog. With one library picked of several: that one too
    get rowParts() {
      const libs = Alpine.store("libraries"), one = libs?.showAll && libs.picked ? libs.name(libs.picked) : "";
      return [one, ...searchParts(searchQuery(this.params))].filter(Boolean);
    },
    // open the library to pick the filters: of a row ({ id, name, address: its filters }), or of a new one
    pickForHome(row = null) {
      location.hash = row?.address || "#/library";
      this.homeRow = { id: row?.id || null, name: row?.name || "" };
    },
    cancelHomeRow() {
      this.homeRow = null;
      location.hash = "#/settings/display";
    },
    async addToHome() {
      const parts = this.rowParts;
      if (!parts.length) return toast(t("Pick some filters or a sort first"));
      const query = this.rowQuery, picking = !!this.homeRow;
      const name = await kit.prompt({ title: t("Add to Home"), label: t("Name"), confirm: t("Add"),
        text: t("A row on Home with: {filters}", { filters: parts.join(" · ") }), placeholder: t("e.g. Unread horror"),
        check: (v) => (v.trim().length > 60 ? t("At most {n} characters", { n: 60 }) : "") });
      if (!name?.trim()) return;
      if (await Alpine.store("home").addRow(query, name) && picking) this.cancelHomeRow();
    },
    async saveHomeRow() {
      if (!this.homeRow?.id) return this.addToHome();
      if (!this.rowParts.length) return toast(t("Pick some filters or a sort first"));
      try {
        await api(`/api/home/rows/${this.homeRow.id}`, { method: "PATCH", body: { query: this.rowQuery } });
        toast(t("Saved"));
        this.cancelHomeRow();
      } catch (e) { toast(e.message, 6000, "error"); }
    },

    // any filter or sort on (a plugin can add to their row, e.g. Save search)
    get filtersOn() { return !!searchQuery(this.params); },
    get emptyText() {
      if (this.params.toString()) return t("No series match these filters.");
      // a plugin may know why (e.g. libraries: this one is locked, or nothing was moved here yet)
      return collectPlugins("empty-library")[0] || t("No series yet. The first scan may still be running; see Settings.");
    },

    /* ---- multi-select: hold a card to start, then tap or shift-click to pick more ---- */
    selecting: false,
    sel: {},          // series id -> true
    anchor: null,     // the last card tapped: shift-click picks everything between it and the next
    pressTimer: null, pressAt: null, pressed: false,
    selMenu: false, delOpen: false, working: "",
    get selCount() { return Object.keys(this.sel).length; },
    isSel(s) { return !!this.sel[s.id]; },
    press(e, s) {
      if (e.button > 0 || this.selecting) return;
      this.pressAt = [e.clientX, e.clientY];
      clearTimeout(this.pressTimer);
      this.pressTimer = setTimeout(() => this.startSelect(s), 600);  // held without moving
    },
    startSelect(s) {
      this.pressCancel();
      this.pressed = true;  // the click that ends this hold must not open the series
      this.selecting = true;
      this.sel = { [s.id]: true };
      this.anchor = s.id;
      navigator.vibrate?.(30);
    },
    // a long touch on a phone opens the browser's link menu instead (and cancels the hold): use it
    pressMenu(e, s) {
      if (this.selecting) return e.preventDefault();
      if (!this.pressAt) return;  // a right-click: the normal menu
      e.preventDefault();
      if (e.pointerType !== "mouse") this.startSelect(s);
    },
    pressMove(e) {
      if (this.pressAt && Math.hypot(e.clientX - this.pressAt[0], e.clientY - this.pressAt[1]) > 10) this.pressCancel();
    },
    pressCancel() { clearTimeout(this.pressTimer); this.pressAt = null; },
    // after the hold: its click (if the browser sends one) comes right after pointerup
    pressEnd() {
      this.pressCancel();
      if (this.pressed) setTimeout(() => { this.pressed = false; }, 300);
    },
    cardClick(e, s) {
      this.pressCancel();
      if (this.pressed) { this.pressed = false; e.preventDefault(); return; }  // the hold that started it
      if (!this.selecting) return;  // a normal click opens the series
      e.preventDefault();
      if (e.shiftKey && this.anchor !== null) {
        const ids = this.items.map((x) => x.id);
        const [a, b] = [ids.indexOf(this.anchor), ids.indexOf(s.id)].sort((x, y) => x - y);
        if (a >= 0) {
          const sel = { ...this.sel };
          for (const id of ids.slice(a, b + 1)) sel[id] = true;
          this.sel = sel;
          this.anchor = s.id;
          return;
        }
      }
      const sel = { ...this.sel };
      if (sel[s.id]) delete sel[s.id]; else sel[s.id] = true;
      this.sel = sel;
      this.anchor = s.id;
      if (!this.selCount) this.endSelect();
    },
    endSelect() {
      if (this.working) return;
      Object.assign(this, { selecting: false, sel: {}, anchor: null, selMenu: false, delOpen: false });
    },
    async selectAll() {  // every series matching the filters, also the ones not loaded yet
      this.selMenu = false;
      try {
        const { ids } = await api(`/api/series?ids_only=true&${this.filters}`);
        this.sel = Object.fromEntries(ids.map((id) => [id, true]));
      } catch (e) { toast(e.message, 6000, "error"); }
    },
    // one action for the selected series. Plugin markup in the select-menu slot can use it with its own
    // address: it gets { ids, action, ...extra } and answers { done, skipped } (e.g. libraries' Move)
    async bulk(action, msg, extra = {}, url = "/api/series/bulk") {
      this.selMenu = false;
      this.working = t("Working…");
      try {
        const r = await api(url, { method: "POST", body: { ids: Object.keys(this.sel).map(Number), action, ...extra } });
        toast(msg(r.done) + (r.skipped && action === "refresh" ? " " + t("({n} without metadata skipped)", { n: r.skipped }) : ""));
        this.working = "";
        this.endSelect();
        dataChanged("series");
      } catch (e) { toast(e.message, 6000, "error"); this.working = ""; }
    },
    // the titles the delete dialog names (only loaded cards are known here)
    get selTitles() { return this.items.filter((s) => this.sel[s.id]).map((s) => s.title); },
    async deleteSelected() {
      const ids = Object.keys(this.sel).map(Number);
      let done = 0;
      const failed = [];
      this.delOpen = false;
      for (const [i, id] of ids.entries()) {
        this.working = t("Deleting {done} of {total}…", { done: i + 1, total: ids.length });
        try {
          await api(`/api/series/${id}`, { method: "DELETE" });
          done++;
          const sel = { ...this.sel };
          delete sel[id];
          this.sel = sel;
        } catch (e) {
          failed.push(e.message);
          // a read-only folder or no permission: the rest would fail the same way
          if (/read-only|can't delete files/i.test(e.message)) break;
        }
      }
      this.working = "";
      if (failed.length) toast(t("Deleted {done} of {total}. {error}", { done, total: ids.length, error: failed[0] }), 10000, "error");
      else toast(tn("Deleted {n} series", "Deleted {n} series", done));
      if (!failed.length) this.endSelect();
      dataChanged("series");
      refreshAttentionCount();
    },
  };
}

/* ---------------- filter sheet ---------------- */

function filterSheet() {
  const loader = pageLoader();  // js/loader.js
  return {
    tags: [], tagQuery: "",
    get lib() { return this.$store.app.lib; },
    // the choice groups with their options, and what's picked but not offered any more (a source switched off since),
    // so it can be unticked; a group with nothing in it is left out
    get groups() {
      const p = this.p;
      return this.lib.groups.map(([k, title, labels]) => {
        const gone = getList(p, k).filter((v) => !(v in labels));
        return [k, title, { ...labels, ...Object.fromEntries(gone.map((v) => [v, v])) }];
      }).filter(([, , labels]) => Object.keys(labels).length);
    },
    open: { read: true },  // which groups are unfolded
    loading: false, failed: "",  // the lists below; the ones from the last time stay until the new ones are here
    init() {
      this.$watch("$store.app.sheet", (sheet) => {
        if (sheet !== "filter") return;
        // unfold the groups that have something selected, so nothing chosen is hidden
        for (const [k] of this.groups) if (this.selected(k)) this.open[k] = true;
        for (const k of ["length", "letter"]) if (this.selected(k)) this.open[k] = true;
        for (const [k] of this.lib.dates) if (this.selected(k)) this.open[k] = true;
        for (const [k] of this.lib.names) if (this.selected(k)) this.open[k] = true;
        this.load();
      });
    },
    // the genres and tags, and the names filters' lists: each shows as soon as it's here
    load() {
      return loader.load(this, (opts, isNewest) => {
        const list = (url, show) => api(url, opts).then((x) => { if (isNewest()) show(x); });
        return Promise.all([
          list(`/api/tags?${scopeParam()}`, (tags) => {
            this.tags = tags;
            this.tagsLoaded = true;
            for (const k of ["genres", "tags"]) if (this.selected(k)) this.open[k] = true;
          }),
          ...this.lib.names.map(([k, , source]) => {
            if (!source) { this.nameLists[k] ??= []; return null; }  // nothing to ask: only the names chosen
            return list(`${source}${source.includes("?") ? "&" : "?"}${scopeParam()}`, (names) => { this.nameLists[k] = names; });
          }),
        ]);
      }, () => {});
    },
    // the first letter: in here since the library's bar has no button for it (#582)
    letters: LETTERS,
    get letter() { return letterOf(this.p); },
    pickLetter(l) { this.apply((p) => (letterOf(p) === l ? p.delete("letter") : p.set("letter", l))); },
    tagsLoaded: false,  // the genres came once: until then "Loading…", not "Genres appear once…"
    // the names filters' groups (Author): the names their source lists, the chosen ones first. Not there yet
    // (undefined): "Loading…"
    nameLists: {}, nameQuery: {},
    shownNames(k) {
      const q = (this.nameQuery[k] || "").toLowerCase(), on = getList(this.p, k);
      const all = this.nameLists[k] || [], known = new Set(all.map((n) => n.name));
      const chosen = [...on.filter((v) => !known.has(v)).map((name) => ({ name, count: 0 })),
                      ...all.filter((n) => on.includes(n.name))];
      const rest = all.filter((n) => !on.includes(n.name) && n.name.toLowerCase().includes(q))
        .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name)).slice(0, 60);
      return [...chosen, ...rest];
    },
    toggleGroup(k) { this.open[k] = !this.open[k]; },
    // how many options of a group are on (include and exclude both count)
    selected(k) {
      if (k === "length") return this.lib.lengthUnits.filter(([u]) => lengthLabel(this.p, u)).length;
      if (k === "letter") return this.letter ? 1 : 0;
      const dates = this.lib.dates.find((f) => f[0] === k);
      if (dates) return datesLabel(this.p, dates) ? 1 : 0;
      if (k !== "genres" && k !== "tags") return getList(this.p, k).length;
      const names = new Set(this.tags.filter((t) => (t.kind === "genre") === (k === "genres")).map((t) => t.name));
      return [...getList(this.p, "genre"), ...getList(this.p, "exclude")].filter((n) => names.has(n)).length;
    },
    get p() { return new URLSearchParams(this.$store.app.query); },
    get genres() { return this.tags.filter((t) => t.kind === "genre"); },
    get otherTags() {
      const q = this.tagQuery.toLowerCase();
      return this.tags.filter((t) => t.kind !== "genre" && t.name.toLowerCase().includes(q))
        .sort((a, b) => b.count - a.count).slice(0, 60);
    },
    isOn(k, v) { return getList(this.p, k).includes(v); },
    tagState(name) { return this.isOn("genre", name) ? "on" : this.isOn("exclude", name) ? "ex" : ""; },
    apply(fn) { const p = libParams(); fn(p); navigateLibrary(p); },
    toggle(k, v) {
      this.apply((p) => { const cur = getList(p, k); setList(p, k, cur.includes(v) ? cur.filter((x) => x !== v) : [...cur, v]); });
    },
    clearAll() {
      this.apply(withoutFilters);  // every filter but the search box, and not the sort
    },
    // length range inputs: a whole number of at least 0, or empty for no bound
    get lengthUnits() { return this.lib.lengthUnits; },
    bound(k) { return this.p.get(k) || ""; },
    setBound(k, value) {
      const n = String(value).trim() === "" ? NaN : Math.floor(Number(value));
      this.apply((p) => {
        Number.isFinite(n) && n >= 0 ? p.set(k, n) : p.delete(k);
        if (!this.lib.lengthUnits.some(([u]) => lengthLabel(p, u))) p.delete("length_unknown");
      });
    },
    get lengthUnknown() { return this.p.get("length_unknown") === "true"; },
    setLengthUnknown(on) { this.apply((p) => (on ? p.set("length_unknown", "true") : p.delete("length_unknown"))); },
    // the dates filters' days, for x-date="day[param]": read from the URL, a pick goes into it
    get day() {
      return new Proxy({}, {
        get: (_, k) => (typeof k === "string" ? this.p.get(k) || "" : undefined),  // not Symbol.toPrimitive…
        set: (_, k, v) => {
          if (typeof k === "string") this.apply((p) => (v ? p.set(k, v) : p.delete(k)));
          return true;
        },
      });
    },
    cycleTag(t) {  // include -> exclude -> off
      this.apply((p) => {
        const inc = getList(p, "genre"), exc = getList(p, "exclude");
        if (inc.includes(t)) { setList(p, "genre", inc.filter((x) => x !== t)); setList(p, "exclude", [...exc, t]); }
        else if (exc.includes(t)) setList(p, "exclude", exc.filter((x) => x !== t));
        else setList(p, "genre", [...inc, t]);
      });
    },
  };
}

/* ---------------- first-letter sheet ---------------- */

function letterSheet() {
  return {
    letters: LETTERS,
    get letter() { return letterOf(new URLSearchParams(this.$store.app.query)); },
    pick(l) {  // tap the selected letter again to clear it; like a menu: pick and close
      const p = libParams();
      !l || letterOf(p) === l ? p.delete("letter") : p.set("letter", l);
      navigateLibrary(p);
      this.$store.app.sheet = null;
    },
  };
}

/* ---------------- sort sheet ---------------- */

function sortSheet() {  // the sort sheet, and the library page's sort button with its menu
  return {
    open: false,  // the menu
    get label() { return this.info.label || t("Sort"); },
    get orderLabel() { return this.orderLabels[this.asc ? 0 : 1]; },
    // the library-query plugin's sorts: each says the order it starts in and its order buttons' labels
    get sorts() { return this.$store.app.lib.sorts; },
    get info() { return this.$store.app.lib.sortInfo[this.sort] || {}; },
    get shuffle() { return !!this.info.shuffle; },  // Random: "Shuffle again" in place of the two orders
    get p() { return new URLSearchParams(this.$store.app.query); },
    get sort() { return this.p.get("sort") || this.$store.app.lib.defaultSort; },
    get asc() { return this.p.get("order") === "asc" || (!this.p.get("order") && this.info.order === "asc"); },
    get orderLabels() { return this.info.order_labels || [t("Ascending"), t("Descending")]; },
    setSort(v) {
      const p = libParams();
      v === this.$store.app.lib.defaultSort ? p.delete("sort") : p.set("sort", v);
      p.delete("order");
      // picked again, it's shuffled again. In the address, so Back and the next page keep the order
      this.$store.app.lib.sortInfo[v]?.shuffle ? p.set("seed", newSeed()) : p.delete("seed");
      navigateLibrary(p);
      this.$store.app.sheet = null;  // like a menu: pick and close
      this.open = false;
    },
    setOrder(asc) {
      const p = libParams();
      p.set("order", asc ? "asc" : "desc");
      navigateLibrary(p);
    },
  };
}
