/* Collections and reading lists (built-in plugin, see __init__.py). $store.collections: the picker dialog
   (picker.html: add a series, several or a book to lists; or pick a collection to show in the library), the
   library's bar for the collection shown (banner.html), and its page, #/p/collections (page.html,
   collectionsPage). Uses window.MangaVibe (app.js); the words: MV.t() (#263). */
MangaVibe.onStart(() => {
  const MV = MangaVibe, API = "/api/plugins/collections/api";

  Alpine.store("collections", {
    // the picker: mode "add" (tick lists to put `ids` in, of `kind`) or "filter" (pick a collection for the
    // library); series: the one series it's for (its lists can use its poster as their cover)
    picker: { open: false, mode: "add", kind: "collection", ids: [], series: null, title: "", lists: [],
      loading: false, name: "" },
    names: {},  // collection id -> name, for the library's bar
    version: 0, // goes up when lists change (the Collections page reloads)

    async openFor(kind, ids, { series = null, title = "", url = null } = {}) {
      Object.assign(this.picker, { open: true, mode: "add", kind, ids, series, title, lists: [], loading: true, name: "" });
      try {
        // one series or book: which of your lists hold it; several: all unticked (ticking adds them all)
        const lists = url ? await MV.api(url)
          : (await MV.api(`${API}/lists?kind=${kind}`)).filter((l) => l.mine).map((l) => ({ id: l.id, name: l.name, has: false }));
        this.picker.lists = lists;
      } catch (e) {
        MV.toast(e.message, 5000, "error");
        this.picker.open = false;
      } finally {
        this.picker.loading = false;
      }
    },
    forSeries(s) {
      return this.openFor("collection", [s.id], { series: s.id, title: s.title, url: `${API}/series/${s.id}/collections` });
    },
    forBook(b, s) {
      return this.openFor("list", [b.id], { title: `${s?.title ? s.title + " · " : ""}${b.label}`, url: `${API}/books/${b.id}/lists` });
    },
    forMany(ids) {
      return this.openFor("collection", ids, { title: MV.tn("{n} series", "{n} series", ids.length, { n: MV.fmtNum(ids.length) }) });
    },
    async forFilter() {
      Object.assign(this.picker, { open: true, mode: "filter", kind: "collection", ids: [], series: null, title: "", lists: [], loading: true, name: "" });
      try {
        this.picker.lists = await MV.api(`${API}/lists?kind=collection`);
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      } finally {
        this.picker.loading = false;
      }
    },

    // the library with only this collection's series (null: all of them again), other filters kept
    show(id) {
      const p = new URLSearchParams(Alpine.store("app").view === "library" ? Alpine.store("app").query : "");
      p.delete("page");
      if (id) p.set("collection", id); else p.delete("collection");
      this.picker.open = false;
      location.hash = "#/library" + (p.toString() ? "?" + p : "");
    },

    // tick or untick list `l` for the picker's ids. Several series: unticking takes out only the ones the
    // tick added (l.added), not ones that were in it before
    async toggle(l) {
      const ids = this.picker.ids;
      try {
        if (l.has) {
          const out = ids.length > 1 ? (l.added || []) : ids;
          if (out.length) await MV.api(`${API}/lists/${l.id}/items/remove`, { method: "POST", body: { ids: out } });
          Object.assign(l, { has: false, cover: false, added: [] });
        } else {
          const r = await MV.api(`${API}/lists/${l.id}/items`, { method: "POST", body: { ids } });
          l.has = true;
          l.added = r.ids;
          if (ids.length > 1) MV.toast(MV.t("Added to {name}", { name: l.name }));
        }
        this.changed();
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      }
    },

    // the series' poster as the collection's cover, or the first series' again
    async setCover(l) {
      try {
        await MV.api(`${API}/lists/${l.id}`, { method: "PATCH", body: { cover_series_id: l.cover ? null : this.picker.series } });
        l.cover = !l.cover;
        this.changed();
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      }
    },

    // a new list of the picker's kind, with its ids in it
    async create() {
      const name = this.picker.name.trim();
      if (!name) return;
      try {
        const l = await MV.api(`${API}/lists`, { method: "POST", body: { kind: this.picker.kind, name, ids: this.picker.ids } });
        this.picker.lists.push({ id: l.id, name: l.name, has: this.picker.ids.length > 0, cover: false, added: [...this.picker.ids] });
        this.picker.name = "";
        MV.toast(MV.t("Made {name}", { name: l.name }));
        this.changed();
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      }
    },

    changed() {
      this.version++;
      this.names = {};  // renamed, or gone: the library's bar asks again
      if (Alpine.store("app").params.collection) MV.listsChanged();
    },

    // the library's bar: the collection shown (its name, loaded once)
    get shown() {
      const app = Alpine.store("app");
      return app.view === "library" ? app.params.collection || null : null;
    },
    nameOf(id) {
      if (!(id in this.names)) {
        this.names[id] = "";
        MV.api(`${API}/lists/${id}`).then((l) => (this.names[id] = l.name))
          .catch(() => (this.names[id] = MV.t("A collection you can't see")));
      }
      return this.names[id];
    },
  });

  // its page, #/p/collections: your collections and reading lists, a reading list's books in order
  Alpine.data("collectionsPage", () => ({
    collections: [], lists: [], open: null, books: [], loading: false, drag: null,
    loaded: false,   // the lists came once (until then "Loading…"; later loads keep them on screen)
    failed: "",      // why the first load failed
    opening: null,   // the reading list whose books are on their way: a spinner under it
    init() {
      this.$watch("page", (v) => { if (v === "collections") this.load(); });
      this.$watch("$store.collections.version", () => { if (this.page === "collections") this.load(); });
      if (this.page === "collections") this.load();
    },
    async load() {
      this.loading = true;
      try {
        const all = await MV.api(`${API}/lists`);
        this.collections = all.filter((l) => l.kind === "collection");
        this.lists = all.filter((l) => l.kind === "list");
        // the open list: the same one, as loaded now (so its count follows), or none if it's gone
        this.open = this.open ? this.lists.find((l) => l.id === this.open.id) || null : null;
        this.loaded = true;
        this.failed = "";
        if (this.open) await this.openList(this.open, true);
      } catch (e) {
        // the first time, the page says why (with Try again) instead of "None yet"; later, a toast
        if (this.loaded) MV.toast(e.message, 5000, "error");
        else this.failed = e.message || String(e);
      } finally {
        this.loading = false;
      }
    },
    async create(kind) {
      const name = await MV.prompt({ title: kind === "list" ? MV.t("New reading list") : MV.t("New collection"),
        label: MV.t("Name"), confirm: MV.t("Make it"), required: true });
      if (!name?.trim()) return;
      try {
        await MV.api(`${API}/lists`, { method: "POST", body: { kind, name } });
        this.load();
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      }
    },
    async rename(l) {
      const name = await MV.prompt({ title: MV.t("Rename {name}", { name: l.name }), label: MV.t("Name"), value: l.name,
        confirm: MV.t("Rename"), required: true });
      if (!name?.trim() || name === l.name) return;
      await this.patch(l, { name });
    },
    async share(l) { await this.patch(l, { shared: !l.shared }); },
    async patch(l, body) {
      try {
        Object.assign(l, await MV.api(`${API}/lists/${l.id}`, { method: "PATCH", body }));
        Alpine.store("collections").names = {};  // the library's bar shows the new name
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      }
    },
    async remove(l) {
      const ok = await MV.confirm({ title: MV.t("Delete {name}?", { name: l.name }),
        text: l.kind === "list" ? MV.t("The reading list goes; the books stay in your library.")
          : MV.t("The collection goes; its series stay in your library."),
        confirm: MV.t("Delete"), danger: true });
      if (!ok) return;
      try {
        await MV.api(`${API}/lists/${l.id}`, { method: "DELETE" });
        if (this.open?.id === l.id) this.open = null;
        this.load();
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      }
    },
    showUrl(l) { return `#/library?collection=${l.id}`; },

    // a reading list's books
    async openList(l, again = false) {
      if (this.open?.id === l.id && !again) { this.open = null; return; }
      if (!again) this.opening = l.id;
      try {
        const full = await MV.api(`${API}/lists/${l.id}`);
        if (!again && this.opening !== l.id) return;  // another list was opened meanwhile
        this.open = l;
        this.books = full.books;
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      } finally {
        if (this.opening === l.id) this.opening = null;
      }
    },
    readUrl(b) { return `#/read/${b.id}?list=${this.open.id}`; },
    progressText(b) {
      if (b.completed) return MV.t("Read");
      if (!b.page) return MV.t("Not started");
      return MV.t("Page {page} of {pages}", { page: MV.fmtNum(b.page + 1), pages: MV.fmtNum(b.pages) });
    },
    // the next book to read: the first not read
    get upNext() { return this.books.find((b) => !b.completed) || null; },
    async move(i, by) {
      const j = i + by;
      if (j < 0 || j >= this.books.length) return;
      const books = [...this.books];
      [books[i], books[j]] = [books[j], books[i]];
      await this.saveOrder(books);
      this.$nextTick(() => this.$root.querySelectorAll(".rl-book")[j]?.querySelector(by < 0 ? ".rl-up" : ".rl-down")?.focus());
    },
    async saveOrder(books) {
      const was = this.books;
      this.books = books;
      try {
        await MV.api(`${API}/lists/${this.open.id}/order`, { method: "PUT", body: { items: books.map((b) => b.item) } });
      } catch (e) {
        this.books = was;
        MV.toast(e.message, 5000, "error");
      }
    },
    dragStart(i) { this.drag = i; },
    dragOver(i) {
      if (this.drag === null || this.drag === i) return;
      const books = [...this.books];
      const [b] = books.splice(this.drag, 1);
      books.splice(i, 0, b);
      this.books = books;
      this.drag = i;
    },
    async dragEnd() {
      if (this.drag === null) return;
      this.drag = null;
      await this.saveOrder(this.books);
    },
    async takeOut(b) {
      try {
        await MV.api(`${API}/lists/${this.open.id}/items/remove`, { method: "POST", body: { ids: [b.id] } });
        this.books = this.books.filter((x) => x.item !== b.item);
        this.open.count = this.books.length;
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      }
    },
  }));
});
