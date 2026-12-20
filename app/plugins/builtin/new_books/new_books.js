/* New books (built-in plugin, see __init__.py): $store.newBooks (how many new books in your series since you
   last looked, for the Sidebar's count) and its page, #/p/new-books (newBooksPage: the feed by day). Uses
   window.MangaVibe (app.js); the words: MV.t() (#263). */
MangaVibe.onStart(() => {
  const MV = MangaVibe, ID = "new-books", API = "/api/plugins/new-books/api";
  const tz = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch { return ""; } })();
  const EVERY = 5 * 60 * 1000;  // the count is asked again this often (and when the tab comes back)

  Alpine.store("newBooks", {
    unseen: 0,
    async refresh() {
      if (document.hidden) return;
      try { this.unseen = (await MV.api(`${API}/unseen`)).unseen; } catch {}
    },
  });
  const S = () => Alpine.store("newBooks");
  let timer = null, on = false;  // on: the plugin is on (it asks nothing while it's off)
  MV.on(ID, "start", () => {
    on = true;
    S().refresh();
    clearInterval(timer);
    timer = setInterval(() => on && S().refresh(), EVERY);
  });
  MV.on(ID, "stop", () => {
    on = false;
    clearInterval(timer);
    S().unseen = 0;
  });
  document.addEventListener("visibilitychange", () => on && S().refresh());

  Alpine.data("newBooksPage", () => ({
    // shown: the scope whose feed is on screen (null before the first one came). Until the chosen scope's
    // feed comes, the lists are hidden and "Loading…" shows; coming back to the page keeps them meanwhile
    days: [], shown: null, scope: "mine", behind: [], asked: 0, failed: false,
    get loading() { return this.shown !== this.scope && !this.failed; },
    init() {
      try { this.scope = localStorage.getItem("new-books-scope") === "all" ? "all" : "mine"; } catch {}
      this.$watch("page", (v) => { if (v === "new-books") this.load(); });
      if (this.page === "new-books") this.load();
    },
    async load() {
      const n = ++this.asked, scope = this.scope;  // switched again meanwhile: the older answer is dropped
      this.failed = false;
      try {
        const [r, b] = await Promise.all([MV.api(`${API}/feed?scope=${scope}&tz=${encodeURIComponent(tz)}`),
          MV.api(`${API}/behind?scope=${scope}`).catch(() => ({ series: [] }))]);
        if (n !== this.asked) return;
        this.days = r.days;
        this.behind = b.series;
        this.shown = scope;
        // looked: seen up to the feed's time (what came in meanwhile still counts)
        await MV.api(`${API}/seen`, { method: "POST", body: { at: r.at } });
        if (S()) S().unseen = 0;
      } catch (e) {
        if (n !== this.asked) return;
        // back to the scope on screen; nothing there yet: no endless "Loading…" (the toast says why)
        if (this.shown) this.scope = this.shown;
        else this.failed = true;
        MV.toast(e.message, 5000, "error");
      }
    },
    setScope(v) {
      this.scope = v;
      try { localStorage.setItem("new-books-scope", v); } catch {}
      this.load();
    },
    dayName(date) {
      const [y, m, d] = date.split("-").map(Number);
      const day = new Date(y, m - 1, d), today = new Date();
      today.setHours(0, 0, 0, 0);
      const diff = Math.round((today - day) / 86400000);
      if (diff === 0) return MV.t("Today");
      if (diff === 1) return MV.t("Yesterday");
      return day.toLocaleDateString(document.documentElement.lang || undefined, { weekday: "long", day: "numeric", month: "long" });
    },
  }));
});
