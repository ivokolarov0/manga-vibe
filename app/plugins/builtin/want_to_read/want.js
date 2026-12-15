/* Want to read (built-in plugin, see __init__.py). $store.wantToRead: the list (so the recommendations'
   cards know what's on it, and add with toggleRec) and Settings → Want to read (wantPage: the search and
   the list). Uses window.MangaVibe (app.js); the words: MV.t() (#263). */
MangaVibe.onStart(() => {
  const MV = MangaVibe, ID = "want-to-read", API = "/api/plugins/want-to-read/api";
  // the ids an entry is matched by, from {anilist_id: 1} or {anilist: "1"}
  const SITES = ["anilist", "mangabaka", "mal"];
  const idsOf = (ids) => Object.entries(ids || {}).map(([k, v]) => [k.replace(/_id$/, ""), String(v)])
    .filter(([k, v]) => SITES.includes(k) && v && v !== "null" && v !== "undefined");
  const same = (a, b) => { const x = idsOf(a); return idsOf(b).some(([k, v]) => x.some(([k2, v2]) => k === k2 && v === v2)); };

  const store = {
    items: [], loaded: false, sort: "added", loading: null,
    // the list in this order; a load already on its way for the same order is shared (one request)
    load(sort = this.sort) {
      if (this.loading && this.loadingSort === sort) return this.loading;
      this.sort = this.loadingSort = sort;
      this.loading = (async () => {
        try {
          const r = await MV.api(`${API}/items?sort=${sort}`);
          this.items = r.items;
          this.loaded = true;
          for (const a of r.arrived) {
            MV.toast(MV.t("{title} is in your library now: on Plan to read", { title: a.title }), 6000, null,
              { label: MV.t("Open"), run: () => (location.hash = `#/series/${a.series}`) });
          }
        } catch {}  // the recommendations work without the button's state
        finally {
          this.loading = null;
        }
      })();
      return this.loading;
    },
    entry(ids) { return this.items.find((i) => same(i.ids, ids)) || null; },
    has(ids) { return !!this.entry(ids); },
    async add(body) {
      const item = await MV.api(`${API}/items`, { method: "POST", body });
      if (!this.entry(item.ids)) this.items = [item, ...this.items];
      if (this.sort !== "added") this.load();  // in its place in the order picked
      MV.toast(MV.t("{title} is on your Want to read list", { title: item.title }));
      return item;
    },
    async remove(item) {
      await MV.api(`${API}/items/${item.id}`, { method: "DELETE" });
      this.items = this.items.filter((i) => i.id !== item.id);
    },
    // a recommendation card's button
    async toggleRec(r) {
      try {
        const have = this.entry(r.ids);
        if (have) return await this.remove(have);
        await this.add({ title: r.titles || { english: r.title }, cover: r.site_cover || null, status: r.status,
          volumes: r.volumes, chapters: r.chapters, url: r.href, site: r.site, ids: r.ids });
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      }
    },
  };
  // the reactive one: changes through it show on the page. Switched off, there's none (the recommendations'
  // buttons go); on again, it's back
  const S = () => Alpine.store("wantToRead");
  Alpine.store("wantToRead", store);
  MV.on(ID, "start", () => {
    if (!S()) Alpine.store("wantToRead", store);
    S().load();
  });
  MV.on(ID, "stop", () => Alpine.store("wantToRead", null));

  // Settings → Want to read
  Alpine.data("wantPage", () => ({
    q: "", results: [], searching: false, searched: false, errors: [], sort: "added",
    init() {
      this.$watch("section", (v) => { if (v === "want") S().load(this.sort); });
      if (this.section === "want") S().load(this.sort);
    },
    get items() { return S()?.items || []; },
    get loaded() { return !!S()?.loaded; },
    async search() {
      const q = this.q.trim();
      if (!q) return;
      this.searching = true;
      try {
        const r = await MV.api(`${API}/search?q=${encodeURIComponent(q)}`);
        this.results = r.results;
        this.errors = r.errors;
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      } finally {
        this.searching = false;
        this.searched = true;
      }
    },
    async addResult(f) {
      try {
        await S().add({ title: f.title, cover: f.cover, authors: f.authors, status: f.status, volumes: f.volumes,
          chapters: f.chapters, url: f.url, site: f.site, ids: f.ids });
        f.wanted = true;
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      }
    },
    async remove(item) {
      try { await S().remove(item); } catch (e) { MV.toast(e.message, 5000, "error"); }
    },
    resort() { S().load(this.sort); },
    counts(x) {
      const parts = [];
      if (x.volumes) parts.push(MV.tn("{n} volume", "{n} volumes", x.volumes, { n: MV.fmtNum(x.volumes) }));
      if (x.chapters) parts.push(MV.tn("{n} chapter", "{n} chapters", x.chapters, { n: MV.fmtNum(x.chapters) }));
      return parts.join(" · ");
    },
    statusText(s) {
      return { FINISHED: MV.t("Finished"), RELEASING: MV.t("Releasing"), HIATUS: MV.t("Hiatus"),
        CANCELLED: MV.t("Cancelled"), NOT_YET_RELEASED: MV.t("Not yet released") }[s] || "";
    },
  }));

  MV.on(ID, "start", () => {
    const nav = Alpine.store("app").settingsNav;
    const after = Math.max(...["collections", "stats", "reader"].map((k) => nav.findIndex(([x]) => x === k)));
    MV.settingsPage(ID, "want", MV.t("Want to read"), "bookmark", after < 0 ? Infinity : after + 1,
      { personal: true, category: "reading" });
  });
});
