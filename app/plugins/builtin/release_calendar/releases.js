/* Release calendar (built-in plugin, see __init__.py): its page, #/p/releases (releasesPage): Coming up (the
   estimated next chapters, by day, as a list or a month) and Out lately. Uses window.MangaVibe (app.js); the
   words: MV.t() (#263). */
MangaVibe.onStart(() => {
  const MV = MangaVibe, API = "/api/plugins/release-calendar/api";
  const AHEAD = 92, BACK = 62;  // days asked for: the month view goes a month back and two ahead
  const LIST_BACK = 14;          // the list's Out lately: days back
  const lang = () => document.documentElement.lang || undefined;
  const parse = (iso) => { const [y, m, d] = iso.split("-").map(Number); return new Date(y, m - 1, d); };
  const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const store = (key, value) => { try { localStorage.setItem(key, value); } catch {} };
  const stored = (key) => { try { return localStorage.getItem(key); } catch { return null; } };

  Alpine.data("releasesPage", () => ({
    data: null, scope: "mine", view: "list", month: null,
    loading: false, asked: 0,  // a feed on its way; only the newest ask's answer counts (quick scope switches)
    dataScope: null,           // the scope `data` is for: another one picked hides it until its own comes
    failed: "",                // why the first load failed (the page says so, with Try again)
    // "Loading…" instead of the list: the first load, or another scope's list is on screen (coming back to
    // the page keeps the list while it refreshes)
    get waiting() { return this.loading && (!this.data || this.dataScope !== this.scope); },
    init() {
      this.scope = ["mine", "favorites", "all"].includes(stored("releases-scope")) ? stored("releases-scope") : "mine";
      this.view = stored("releases-view") === "month" ? "month" : "list";
      this.$watch("page", (v) => { if (v === "releases") this.load(); });
      if (this.page === "releases") this.load();
    },
    async load() {
      const mine = ++this.asked;
      this.loading = true;
      this.failed = "";
      try {
        const data = await MV.api(`${API}/releases?scope=${this.scope}&days=${AHEAD}&back=${BACK}`);
        if (mine !== this.asked) return;
        this.data = data;
        this.dataScope = this.scope;
        if (!this.month) {
          const t0 = parse(this.data.today);
          this.month = new Date(t0.getFullYear(), t0.getMonth(), 1);
        }
      } catch (e) {
        if (mine !== this.asked) return;
        if (!this.data) { this.failed = e.message || String(e); return; }  // nothing on screen: said there
        MV.toast(e.message, 5000, "error");
        // the list on screen is for another scope: its button goes back on, so they match
        if (this.dataScope && this.dataScope !== this.scope) {
          this.scope = this.dataScope;
          store("releases-scope", this.scope);
        }
      } finally {
        if (mine === this.asked) this.loading = false;
      }
    },
    setScope(v) { this.scope = v; store("releases-scope", v); this.load(); },
    setView(v) { this.view = v; store("releases-view", v); },

    // ---- the list: the next ones by day
    get days() {
      const out = [];
      for (const r of this.data?.upcoming || []) {
        let d = out.find((x) => x.date === r.date);
        if (!d) out.push(d = { date: r.date, items: [] });
        d.items.push(r);
      }
      return out;
    },
    // the list's Out lately: the last two weeks (the month view shows further back)
    get recentList() {
      const from = parse(this.data.today);
      from.setDate(from.getDate() - LIST_BACK);
      return (this.data?.recent || []).filter((r) => parse(r.date) >= from);
    },
    dayName(date) {
      const diff = Math.round((parse(date) - parse(this.data.today)) / 86400000);
      if (diff === 0) return MV.t("Today");
      if (diff === 1) return MV.t("Tomorrow");
      if (diff === -1) return MV.t("Yesterday");
      return parse(date).toLocaleDateString(lang(), { weekday: "long", day: "numeric", month: "long" });
    },
    nextText(r) {
      const parts = [];
      if (r.chapter) parts.push(MV.t("Ch {n}", { n: MV.fmtNum(r.chapter) }));
      if (r.every) parts.push(MV.tn("about every {n} day", "about every {n} days", Math.round(r.every), { n: MV.fmtNum(Math.round(r.every)) }));
      return parts.join(" · ");
    },
    recentText(r) {
      const parts = [];
      if (r.volumes.length) parts.push(MV.t("Vol {n}", { n: r.volumes.join(", ") }));
      if (r.chapters.length) parts.push(MV.t("Ch {n}", { n: r.chapters.join(", ") }));
      if (r.groups.length) parts.push(r.groups.join(", "));
      return parts.join(" · ");
    },

    // ---- the month: weeks of days, each with what comes (estimates) or came out that day
    get monthName() {
      return this.month ? this.month.toLocaleDateString(lang(), { month: "long", year: "numeric" }) : "";
    },
    get weekdays() {
      // Monday first; the names in the person's language
      return Array.from({ length: 7 }, (_, i) => new Date(2024, 0, 1 + i).toLocaleDateString(lang(), { weekday: "short" }));
    },
    get weeks() {
      if (!this.month || !this.data) return [];
      const y = this.month.getFullYear(), m = this.month.getMonth();
      const start = new Date(y, m, 1 - ((new Date(y, m, 1).getDay() + 6) % 7));
      const by = {};
      for (const r of this.data.recent) (by[r.date] ||= []).push({ ...r, out: true });
      for (const r of this.data.upcoming) (by[r.date] ||= []).push({ ...r, out: false });
      const weeks = [];
      for (let w = 0, d = new Date(start); w < 6; w++) {
        const week = [];
        for (let i = 0; i < 7; i++, d.setDate(d.getDate() + 1)) {
          const key = iso(d);
          week.push({ key, n: d.getDate(), inMonth: d.getMonth() === m, today: key === this.data.today, items: by[key] || [] });
        }
        if (w > 3 && !week.some((x) => x.inMonth)) break;
        weeks.push(week);
      }
      return weeks;
    },
    canMove(step) {
      if (!this.month || !this.data) return false;
      const t0 = parse(this.data.today), to = new Date(this.month.getFullYear(), this.month.getMonth() + step, 1);
      const months = (to.getFullYear() - t0.getFullYear()) * 12 + to.getMonth() - t0.getMonth();
      return months >= -1 && months <= 2;  // what was asked for: BACK and AHEAD days
    },
    move(step) {
      if (this.canMove(step)) this.month = new Date(this.month.getFullYear(), this.month.getMonth() + step, 1);
    },
    dayLabel(day) {
      const date = parse(day.key).toLocaleDateString(lang(), { weekday: "long", day: "numeric", month: "long" });
      return day.items.length ? `${date}: ${day.items.map((r) => r.title).join(", ")}` : date;
    },
  }));
});
