/* Zip folders (built-in plugin, see __init__.py): its page, #/p/zip-folders, for admins. The folders of loose images by
   series; zip one, the selected ones or all the filters show. While it works, its progress is asked every 2 seconds.
   Uses window.MangaVibe (plugins.js); the words: MV.t() (#263). */
MangaVibe.onStart(() => {
  const MV = MangaVibe, API = "/api/plugins/zip-folders/api", KEY = "zip-folders", POLL = 2000;
  const sizeText = (bytes) => (bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(bytes / 1e6))} MB`);

  Alpine.data("zipFolders", () => ({
    data: null, status: null, auto: false, savingAuto: false,
    library: "", q: "", at_page: 1,
    picked: {}, opened: {}, result: "",
    loading: false, failed: "", sending: null, stopping: false,
    timer: null, asked: 0,

    init() {
      this.$watch("page", (p) => (p === KEY ? this.open() : this.close()));
      if (this.page === KEY) this.open();
    },
    destroy() { this.close(); },
    open() { if (this.$store.app.admin) { this.result = ""; this.load(); } },
    close() { clearTimeout(this.timer); this.timer = null; },

    get handled() { const s = this.status; return s ? s.done + s.failed + s.later : 0; },
    get at() { return Math.min(this.handled + 1, this.status?.total || 1); },
    get percent() { return this.status?.total ? Math.round((100 * this.handled) / this.status.total) : 0; },
    get ids() { return Object.keys(this.picked).filter((id) => this.picked[id]).map(Number); },
    get count() { return this.ids.length; },

    query() {
      const p = new URLSearchParams({ page: this.at_page });
      if (this.library) p.set("library", this.library);
      if (this.q.trim()) p.set("q", this.q.trim());
      return p;
    },
    async load() {
      const mine = ++this.asked;
      this.loading = true;
      try {
        const d = await MV.api(`${API}/folders?${this.query()}`);
        if (mine !== this.asked) return;  // the filters changed meanwhile
        this.data = d;
        this.at_page = d.page;
        this.failed = "";
        this.follow(d.status);
      } catch (e) {
        if (mine === this.asked) this.failed = e.message;
      } finally {
        if (mine === this.asked) this.loading = false;
      }
    },
    filter() { this.at_page = 1; this.picked = {}; this.load(); },  // what's selected is always what the filters show
    go(n) { this.at_page = n; this.load(); this.$root.scrollIntoView(); },

    // the progress, for as long as it works and the page is open; then the list again, without what was zipped
    follow(s) {
      const was = this.status?.running;
      this.status = s;
      if (!this.savingAuto) this.auto = s.auto;
      clearTimeout(this.timer);
      if (this.page !== KEY) return;
      if (s.running) { this.timer = setTimeout(() => this.poll(), POLL); return; }
      if (was) { this.stopping = false; this.result = this.summary(s); this.load(); }
    },
    async poll() {
      try { this.follow(await MV.api(`${API}/status`)); }
      catch { if (this.page === KEY) this.timer = setTimeout(() => this.poll(), POLL * 3); }
    },
    summary(s) {
      const parts = [MV.tn("{n} folder zipped", "{n} folders zipped", s.done)];
      if (s.files) parts.push(MV.tn("{n} file fewer", "{n} files fewer", s.files));
      if (s.failed) parts.push(MV.t("{n} couldn't be zipped: the list says why", { n: s.failed }));
      if (s.later) parts.push(MV.t("{n} changed since the last scan: try again after the next one", { n: s.later }));
      if (s.stuck) parts.push(MV.t("{n} still have images that couldn't be deleted: MangaVibe tries again by itself", { n: s.stuck }));
      return parts.join(" · ");
    },

    free(s) { return s.folders.filter((f) => !f.waiting); },
    allPicked(s) { const f = this.free(s); return f.length > 0 && f.every((x) => this.picked[x.id]); },
    somePicked(s) { return !this.allPicked(s) && s.folders.some((f) => this.picked[f.id]); },
    pickSeries(s, on) { for (const f of this.free(s)) this.picked[f.id] = on; },
    isOpen(s) { return !!this.opened[s.id]; },
    toggle(s) { this.opened[s.id] = !this.opened[s.id]; },
    files(s) { return s.folders.reduce((n, f) => n + f.pages, 0); },
    size(s) { return sizeText(s.folders.reduce((n, f) => n + f.size, 0)); },

    sure(title) {
      return MV.confirm({ title, danger: true, confirm: MV.t("Zip"),
        text: MV.t("The images are deleted once the new .cbz is checked. You can keep reading meanwhile.") });
    },
    async zipOne(f) {
      if (await this.sure(MV.t("Zip {name}?", { name: f.name }))) this.send({ books: [f.id] }, f.id);
    },
    async zipPicked() {
      const books = this.ids;
      if (await this.sure(MV.tn("Zip {n} folder?", "Zip {n} folders?", books.length))) this.send({ books }, "picked");
    },
    // the list shown is of other filters than the ones set now: a new one is on its way
    get stale() {
      const f = this.data?.filters;
      return this.loading || !f || f.q !== this.q.trim() || String(f.library ?? "") !== String(this.library);
    },
    async zipAll() {
      if (this.stale) return;
      const d = this.data;  // exactly the folders that were counted: the server refuses when they changed
      if (await this.sure(MV.tn("Zip {n} folder?", "Zip {n} folders?", d.folders))) this.send({ all: d.all, ...d.filters }, "all");
    },
    async send(body, which) {
      this.sending = which;
      this.result = "";
      try {
        const r = await MV.api(`${API}/zip`, { method: "POST", body });
        this.picked = {};
        // at once, before the list is here again: one small folder may be done by then
        this.status = { ...r.status, running: true };
        await this.load();
      } catch (e) {
        MV.toast(e.message, 6000, "error");
        if (e.status === 409) this.load();  // the list isn't what it was
      } finally {
        this.sending = null;
      }
    },
    async stop() {
      this.stopping = true;
      try { this.follow(await MV.api(`${API}/stop`, { method: "POST" })); }
      catch (e) { this.stopping = false; MV.toast(e.message, 6000, "error"); }
    },
    async setAuto(box) {
      const on = box.checked;
      if (on && !(await MV.confirm({ title: MV.t("Zip folders by itself?"), danger: true, confirm: MV.t("Switch on"),
        text: MV.t("Every folder of loose images in all libraries is zipped without asking, now and later, and the images are deleted once the new file is checked. Libraries this plugin is off for are left alone.") }))) {
        box.checked = false;
        return;
      }
      this.savingAuto = true;
      try { this.auto = (await MV.api(`${API}/auto`, { method: "PUT", body: { on } })).auto; }
      catch (e) { box.checked = !on; MV.toast(e.message, 6000, "error"); }
      finally { this.savingAuto = false; }
    },
  }));
});
