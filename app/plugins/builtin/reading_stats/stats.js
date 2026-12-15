/* Reading stats (built-in plugin, see __init__.py): Settings → Reading stats, and its entry in the Sidebar's
   column. Totals per period, a calendar of the last 53 weeks, streaks, the most read, a year in review.
   Uses window.MangaVibe (app.js); the words: MV.t() / MV.tn() (#263). */
MangaVibe.onStart(() => {
  const MV = MangaVibe, ID = "reading-stats", API = "/api/plugins/reading-stats/api";
  const tz = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch { return ""; } })();
  // a day's square: how long was read that day (minutes) for each step up
  const LEVELS = [1, 15, 30, 60];
  const DAY = 86400000;

  Alpine.data("readingStats", () => ({
    PERIODS: [
      { key: "today", label: MV.t("Today") }, { key: "week", label: MV.t("This week") },
      { key: "month", label: MV.t("This month") }, { key: "year", label: MV.t("This year") },
      { key: "all", label: MV.t("All time") }],
    TOPS: [{ key: "genres", label: MV.t("Genres") }, { key: "tags", label: MV.t("Tags") },
      { key: "authors", label: MV.t("Authors") }],
    s: null, y: null, year: null, who: "", people: [], error: "", loading: false, loads: 0, yearLoads: 0,
    tipText: "", tipStyle: "",

    init() {
      this.$watch("section", (v) => { if (v === "stats") this.load(); });
      if (this.section === "stats") this.load();
    },

    query(extra = {}) {
      const q = new URLSearchParams({ tz, ...extra });
      if (this.who) q.set("user", this.who);
      return q.toString();
    },

    async load() {
      const token = ++this.loads;  // a slower answer for an earlier pick doesn't overwrite a newer one
      this.loading = true;
      this.error = "";
      try {
        if (Alpine.store("app").admin && !this.people.length) {
          this.people = await MV.api(`${API}/people`).catch(() => []);
        }
        const s = await MV.api(`${API}/summary?${this.query()}`);
        if (token !== this.loads) return;
        this.s = s;
        // a narrow screen scrolls the calendar: show the newest weeks first
        this.$nextTick(() => this.$root.querySelectorAll(".heat-scroll").forEach((el) => (el.scrollLeft = el.scrollWidth)));
        if (!this.s.years.includes(this.year)) this.year = this.s.years[0] ?? null;
        this.y = null;
        if (this.year) await this.loadYear();
      } catch (e) {
        this.error = e.message;
      } finally {
        this.loading = false;
      }
    },

    async loadYear() {
      const token = ++this.yearLoads;
      try {
        const y = await MV.api(`${API}/year?${this.query({ year: this.year })}`);
        if (token === this.yearLoads) this.y = y;
      } catch (e) {
        this.error = e.message;
      }
    },

    get otherPeople() {
      const me = Alpine.store("app").me?.id;
      return this.people.filter((p) => p.id !== me);
    },

    // since when there are stats: they start when the plugin was switched on, not with the first page read
    get sinceText() {
      if (!this.s) return "";
      if (!this.s.since) return MV.t("Nothing counted yet. Stats count what's read from when this plugin was switched on; reading before that isn't known.");
      return MV.t("Counted since {date}. Reading before that isn't known.",
        { date: new Date(this.s.since).toLocaleDateString(document.documentElement.lang || undefined, { dateStyle: "long" }) });
    },

    dur(seconds) {
      const m = Math.round((seconds || 0) / 60);
      if (m < 60) return MV.t("{m} min", { m: MV.fmtNum(m) });
      return MV.t("{h} h {m} min", { h: MV.fmtNum(Math.floor(m / 60)), m: MV.fmtNum(m % 60) });
    },
    pagesText(n) { return MV.tn("{n} page", "{n} pages", n, { n: MV.fmtNum(n) }); },
    counts(p) {
      return [this.pagesText(p.pages), MV.tn("{n} chapter", "{n} chapters", p.chapters, { n: MV.fmtNum(p.chapters) }),
        MV.tn("{n} volume", "{n} volumes", p.volumes, { n: MV.fmtNum(p.volumes) })].join(" · ");
    },
    monthName(m, style = "long") {
      return new Date(2000, m - 1, 1).toLocaleDateString(document.documentElement.lang || undefined, { month: style });
    },
    share(x, list) {
      const top = Math.max(...list.map((v) => v.seconds), 1);
      return Math.max(2, Math.round((x.seconds / top) * 100));
    },
    monthShare(m) {
      const top = Math.max(...this.y.months.map((v) => v.seconds), 1);
      return m.seconds ? Math.max(3, Math.round((m.seconds / top) * 100)) : 0;
    },

    // the calendar's squares: 53 weeks, Monday on top, the last column is this week (days after today empty)
    get cells() {
      if (!this.s) return [];
      const byDay = new Map(this.s.days.map((d) => [d.date, d]));
      const [ty, tm, td] = this.s.today.split("-").map(Number);
      const today = Date.UTC(ty, tm - 1, td), weekday = (new Date(today).getUTCDay() + 6) % 7;
      const start = today - (52 * 7 + weekday) * DAY, out = [];
      for (let ms = start; ms < start + 53 * 7 * DAY; ms += DAY) {
        const date = new Date(ms).toISOString().slice(0, 10), d = byDay.get(date);
        const min = d ? d.seconds / 60 : 0, read = d && (d.seconds || d.pages);
        const level = !read ? 0 : LEVELS.filter((l) => min >= l).length || 1;
        const shown = new Date(ms).toLocaleDateString(document.documentElement.lang || undefined, { dateStyle: "medium", timeZone: "UTC" });
        out.push({ date, level, future: ms > today,
          title: read ? `${shown}: ${this.dur(d.seconds)}, ${this.pagesText(d.pages)}` : shown });
      }
      return out;
    },
    get calendarLabel() {
      if (!this.s) return "";
      const days = this.s.days.length;
      return MV.tn("Reading on {n} day in the last year", "Reading on {n} days in the last year", days, { n: MV.fmtNum(days) });
    },

    // a small label by the pointer, for the calendar's days and the months' bars
    tip(e, text) {
      this.tipText = e ? text : "";
      if (!e) return;
      const r = e.target.getBoundingClientRect(), box = this.$root.getBoundingClientRect();
      this.tipStyle = `left: ${r.left - box.left + r.width / 2}px; top: ${r.top - box.top - 8}px`;
    },

    async clearMine() {
      const ok = await MV.confirm({ title: MV.t("Clear your reading stats?"),
        text: MV.t("Everything counted for you so far is removed. Counting goes on from now."),
        confirm: MV.t("Clear stats"), danger: true });
      if (!ok) return;
      try {
        await MV.api(`${API}/mine`, { method: "DELETE" });
        MV.toast(MV.t("Your reading stats were cleared"));
        this.load();
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      }
    },
  }));

  // everyone's own page in Settings, after Reader
  MV.on(ID, "start", () => {
    const nav = Alpine.store("app").settingsNav, reader = nav.findIndex(([k]) => k === "reader");
    MV.settingsPage(ID, "stats", MV.t("Reading stats"), "list", reader < 0 ? Infinity : reader + 1,
      { personal: true, category: "reading" });
  });
});
