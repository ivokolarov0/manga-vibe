/* Settings: settingsView(), the component around all its pages. Its rows and small parts are settings-parts.js.
   Loaded after app.js, whose header says what is in which script. */
"use strict";

/* The theme and the look (#604) are shown at once and saved one after the other (settingsView's changeLook()).
   saved: what the server has. Not in Alpine's data: a Promise can't be proxied. */
const LOOK_KEYS = ["theme", "look", "accent_color", "corners", "ui_font"];
const lookNow = () => Object.fromEntries(LOOK_KEYS.map((k) => [k, settings[k]]));
const lookSaving = { queue: Promise.resolve(), pending: 0, failed: false, saved: {} };

function settingsView() {
  let providerSaving = Promise.resolve();  // the sources' order saves, one after the other (moveProvider)
  let providerPending = 0;  // how many of them haven't answered yet
  let autoSaving = Promise.resolve(), autoPending = 0;  // the automatic backups' saves, likewise (saveAutoBackup)
  let nameId = 0, nameSeq = 0;  // the replacements' lines, and the last name tried (tryName)
  let cronTimer = null, cronSeq = 0;  // the automatic backups' cron expression, read as it's typed (readCron)
  const adminLoader = pageLoader({ loading: "adminLoading", failed: "adminError" });  // js/loader.js
  const availLoader = pageLoader({ loading: "availBusy", failed: "availError" });
  return {
    // everything for an admin; for others (accounts) only their own pages (Reader...), not the app's
    get nav() {
      const app = this.$store.app;
      return app.admin ? app.settingsNav : app.settingsNav.filter((x) => x[4] || PERSONAL_PAGES.has(x[0]));
    },
    get attNav() { return this.$store.app.admin ? ATT_TABS : []; },
    // the pages and, with any lists, Needs attention: one page in Library, its lists as tabs (issue #435)
    get pages() {
      const pages = this.attNav.length ? [...this.nav, ["attention", t("Needs attention"), "alert", "", false, settingsCategory("library")]] : this.nav;
      return [...this.outside, ...pages];  // in a category: the pages you use first, then its settings
    },
    // plugins' own pages (#/p/<key>, Plugin API 66) listed in a category: rows that open them, so they can be
    // found on phones too (#434), by name. Everyone's; a Settings page with the same key wins
    get outside() {
      const own = new Set(this.$store.app.settingsNav.map(([k]) => k));
      return this.$store.app.pages.filter((p) => p.category && !own.has(p.key))
        .sort((a, b) => a.label.localeCompare(b.label, LANG))
        .map((p) => [p.key, p.label, p.icon, p.plugin, true, settingsCategory(p.category), true]);
    },
    // where a row of the overview goes: its Settings page, or a plugin's own page
    pageHref(k) { return this.outside.some(([key]) => key === k) ? `#/p/${k}` : `#/settings/${k}`; },
    rows: SETTING_ROWS,  // the plain dropdown settings of each page
    // Display: all of it for an admin, only the personal rows for others (a card whose first row they don't
    // see keeps its title: it goes to the first one they do)
    get displayRows() {
      if (this.$store.app.admin) return SETTING_ROWS.display;
      let group = "";
      return SETTING_ROWS.display.flatMap((r) => {
        group = r.group || group;
        if (!r.personal) return [];
        const row = group && !r.group ? { ...r, group } : r;
        group = "";
        return [row];
      });
    },
    // the rows in cards: a row with a group starts a card with that title (setting_groups in ui/macros.html)
    groupRows(rows) {
      const groups = [];
      for (const r of rows) {
        if (r.group || !groups.length) groups.push({ title: r.group || "", rows: [] });
        groups.at(-1).rows.push(r);
      }
      return groups;
    },
    // the open section; "overview" for #/settings and #/settings/category-<key> (the cards, issue #436)
    get section() {
      const s = this.$store.app.sub || "";
      return !s || s.startsWith("category-") ? "overview" : s.startsWith("plugin-") ? "plugin" : s;
    },
    // ---- the overview: a card for each category with its sections; breadcrumbs on a section's page ----
    // the categories this person has something in, each { key, label, icon, description, pages }
    get categories() {
      return SETTINGS_CATEGORIES.map((c) => ({ ...c, pages: this.pages.filter((x) => x[5] === c.key) }))
        .filter((c) => c.pages.length);
    },
    // what needs a look on a section (the red count next to it): Plugins' updates and failures, the rows of
    // the Needs attention lists that are problems (alert)
    pageAlerts(k) {
      return k === "plugins" ? this.pluginLook
        : k === "attention" ? this.attNav.filter((a) => a[3]).reduce((n, [key]) => n + this.attCount(key), 0) : 0;
    },
    // the rows of all the Needs attention lists (its count on the overview)
    get attTotal() { return this.attNav.reduce((n, [k]) => n + this.attCount(k), 0); },
    // and on a category's heading: its sections'
    categoryAlerts(c) { return c.pages.reduce((n, [k]) => n + this.pageAlerts(k), 0); },
    // the open section's category and its own entry: [key, label, icon] (a plugin's page: its name). Only
    // what this person may see: an admin's page opened by someone else has none (Settings is the only crumb)
    get here() {
      const s = this.section;
      if (s === "plugin") {
        return this.nav.some(([k]) => k === "plugins")
          ? { cat: "plugins", page: ["plugin", this.plugin?.name || t("Plugin"), "blocks"] } : null;
      }
      const n = this.pages.find(([k]) => k === s);
      return n ? { cat: n[5], page: n } : null;
    },
    // the breadcrumbs: Settings › its category › the page; a plugin's page: Settings › Plugins › its name.
    // Each { label, href } (no href: this page). A category crumb only when its card is on the overview
    get crumbs() {
      const here = this.here;
      if (!here) return [{ label: t("Settings"), href: "#/settings" }];  // a page that isn't there (for them)
      const cat = this.categories.find((c) => c.key === here.cat);
      const out = [{ label: t("Settings"), href: "#/settings" }];
      if (this.section === "plugin") out.push({ label: t("Plugins"), href: "#/settings/plugins" });
      else if (cat) out.push({ label: cat.label, href: `#/settings/category-${cat.key}` });
      out.push({ label: here.page[1] });
      return out;
    },
    // the other sections in the open one's category, for the last crumb's menu: [href, label, icon]
    get neighbours() {
      const here = this.here;
      if (this.section === "plugin") return [];  // a plugin's page: Plugins' other pages aren't its neighbours
      const c = here && this.categories.find((x) => x.key === here.cat);
      if (!c) return [];
      // Settings' own pages: a plugin's page of its own isn't a step inside Settings
      return c.pages.filter((x) => !x[6]).map(([k, label, icon]) => [`#/settings/${k}`, label, icon, k]);
    },
    // #/settings/category-<key>: the overview, scrolled to that category's card
    showCategory() {
      const s = this.$store.app.sub || "";
      if (this.$store.app.view !== "settings" || !s.startsWith("category-")) return;
      // after the route's own scroll to the top (it runs on the next frame too)
      this.$nextTick(() => requestAnimationFrame(() => requestAnimationFrame(() =>
        document.getElementById(`settings-cat-${s.slice(9)}`)?.scrollIntoView({ block: "start" }))));
    },
    // the plugin whose page is open (#/settings/plugin-<id>)
    get plugin() {
      const s = this.$store.app.sub || "";
      return s.startsWith("plugin-") ? this.plugins.find((p) => p.id === s.slice(7)) || null : null;
    },
    // ---- Settings → Plugins: grouped by category, with a search and All / Added / Built in ----
    // tab: Your plugins ("installed") or Get more ("get"); scope: All, Added or Built in. Both are kept per
    // browser, the searches (q: your plugins, qGet: the sources') aren't
    pf: { tab: "installed", scope: "all", q: "", qGet: "", ...loadPluginView() },
    pluginSetupOpen: false,  // the Sources & setup dialog
    pluginCats: {},  // category key -> label, in order (GET /api/plugins)
    // the GitHub token for private plugin repos: where it comes from ("settings", "env", ""), never
    // the token itself; ghToken is only what's being typed
    ghTokenFrom: "", ghToken: "",
    savePluginView() {
      const { tab, scope } = this.pf;
      try { localStorage.setItem(PLUGIN_VIEW_KEY, JSON.stringify({ tab, scope })); } catch {}
    },
    setPluginFilter(key, value) {
      this.pf[key] = value;
      if (key === "scope") this.pf.q = "";
      this.savePluginView();
    },
    // Get more: how many of the sources' plugins aren't installed yet
    get availNew() { return this.avail.plugins.filter((a) => !a.installed).length; },
    catLabel(c) { return t(this.pluginCats[c] || c); },  // the labels are marked N_() on the server
    catIcon(c) { return PLUGIN_CAT_ICONS[c] || "blocks"; },
    hasUpdate(p) { return !!(p.update.available && !p.update.skipped); },
    get pluginUpdates() { return this.plugins.filter((p) => this.hasUpdate(p)).length; },
    get pluginErrorCount() { return Object.keys(this.pluginErrors).length; },
    // what needs a look on the Plugins page (the count on Plugins in the Settings menu)
    get pluginLook() { return this.pluginUpdates + this.pluginErrorCount + this.pluginsMoved.length; },
    // what Your plugins shows, worked out in one pass by an x-effect whenever the plugins or the filters
    // change (not again for every binding that reads it): the groups by category, each { cat, rows },
    // and how many plugins All, Added and Built in have
    pview: { groups: [], counts: { all: 0, added: 0, builtin: 0 } },
    computePluginView() {
      const { scope } = this.pf;
      const q = this.pf.q.trim().toLowerCase();
      const matches = (p) => `${p.name} ${p.description} ${p.id} ${this.catLabel(p.category)}`.toLowerCase().includes(q);
      // a search looks through every plugin, whatever All / Added / Built in says
      const shown = (p) => (q ? matches(p) : scope === "all" || (scope === "builtin") === p.builtin);
      // plugins that do the same exclusive job (Navigation: the top bar or the sidebar) are one row of the
      // list instead, named after the job, that opens to pick one of them. It's listed when one of them
      // is shown, always with all of them (so the others can be picked from any view). A plugin doing two
      // such jobs is in both rows
      const rows = [], grouped = new Set();
      for (const job of this.pluginJobs) {
        if (!job.exclusive || job.plugins.length < 2) continue;
        job.plugins.forEach((id) => grouped.add(id));
        const members = this.plugins.filter((p) => job.plugins.includes(p.id)).sort((a, b) => a.name.localeCompare(b.name));
        if (!members.length || !(members.some(shown) || (q && t(job.label).toLowerCase().includes(q)))) continue;
        const current = members.find((p) => p.enabled && !p.blocked) || null;
        rows.push({ choice: true, id: `job:${job.key}`, name: t(job.label), job, members, current,
                    category: (current || members[0]).category, builtin: members.every((p) => p.builtin),
                    update: members.some((p) => this.hasUpdate(p)) });
      }
      rows.push(...this.plugins.filter((p) => !grouped.has(p.id) && shown(p)));
      // in each category: the pick-one rows, then the plugins you added, then the built-in ones
      const rank = (r) => (r.choice ? 0 : r.builtin ? 2 : 1);
      rows.sort((a, b) => (rank(a) - rank(b)) || a.name.localeCompare(b.name));
      // a plugin is listed under its main category; the server's order, any other category after them
      const cats = [...new Set([...Object.keys(this.pluginCats), ...rows.map((r) => r.category)])];
      const groups = cats.map((cat) => ({ cat, rows: rows.filter((r) => r.category === cat) })).filter((g) => g.rows.length);
      const added = this.plugins.filter((p) => !p.builtin).length;
      return { groups, counts: { all: this.plugins.length, added, builtin: this.plugins.length - added } };
    },
    // the updates of every plugin that has one, one after the other, once the owner said yes
    async installAllPluginUpdates() {
      const list = this.plugins.filter((p) => this.hasUpdate(p));
      if (!list.length || !await kit.confirm({
        title: tn("Install {n} update?", "Install {n} updates?", list.length), confirm: t("Update all"),
        text: list.map((p) => `${p.name} ${p.update.latest}`).join("\n") })) return;
      for (const p of list) await this.putInPluginVersion(p, "install", null, p.update.latest);
    },
    openPlugin(p) { location.hash = `#/settings/plugin-${p.id}`; },
    go(sec) { location.hash = `#/settings/${sec}`; },
    // Settings → Android app
    appServer: androidApp?.server() || "",
    appVersion: androidApp?.version() || "",
    apkUrl,
    openAndroidApp,
    changeServer() { androidApp?.changeServer(); },
    attCount,
    st: {}, libs: [], plugins: [], providers: [], pluginErrors: {}, pluginsMoved: [], pluginJobs: [], pageJobs: [],
    adminLoaded: false,  // the folders, plugins and sources came once (until then their pages say "Loading…")
    adminLoading: false,
    adminError: "",      // why they couldn't be loaded the last time (their pages say so, with Try again)
    get safe() { return Alpine.store("app").safe; },
    scan: {}, scanText: "", scanTimer: null, metaText: "", timers: [],
    metaWorking: false, metaTimer: null, searchingAgain: false, stoppingMeta: false,  // pollMeta(), searchAgain(), stopMeta()
    searchNote: "",  // why searchAgain() started nothing, or left series out: stays under its button
    searchWith: [],  // the ids of the sources ticked for searchAgain()
    // ...the ones of them it searches (none: all of them, in their order): not those the picked library doesn't use
    get searchPicked() { return this.searchSources.filter((p) => this.searchWith.includes(p.id)); },
    get searchMissing() {
      const [one, more] = this.searchPicked;
      return more ? t("Missing at least one of these sources") : one ? t("Missing {source}", { source: one.name }) : t("Missing any source");
    },
    // the ones to pick from: with a library picked, that library's, in its order (#650)
    get searchSources() {
      const all = this.providers.filter((p) => p.enabled);
      const library = this.searchLibraries.find((l) => String(l.id) === this.searchIn);
      if (!library) return all;
      const own = library.metadata_sources;
      return Alpine.store("libraries").sourcesInOrder(library, all.filter((p) => !own || own.includes(p.id)));
    },
    searchIn: "",    // ...and the library's id ("": all of them)
    searchSeries: "unmatched",  // ...and which series: also "missing" (matched, nothing from the source yet), "all"
    // the libraries to pick from (the libraries plugin's); [] when there's nothing to pick
    get searchLibraries() {
      const list = Alpine.store("libraries")?.list || [];
      return list.length > 1 ? list.filter((l) => !l.locked) : [];
    },
    init() {
      this.$watch("$store.app.view", (v) => (v === "settings" ? this.load() : this.stop()));
      // #/settings/category-<key>: scrolled to that category's card
      this.$watch("$store.app.sub", () => this.showCategory());
      this.showCategory();
      window.addEventListener("libraries-changed", () => this.load());
      this.load();
    },
    async load() {
      if (this.$store.app.view !== "settings") return;
      document.title = t("Settings");
      // selects compare strings, so keep every value as text here; save() converts back
      const strings = () => Object.fromEntries(Object.entries(settings).map(([k, v]) => [k, String(v)]));
      if (!this.$store.app.admin) {  // accounts: only their own pages (Reader)
        this.st = strings();
        return emitPlugins("settings-open");
      }
      this.st = strings();
      if (!this.namesChanged && !this.nameRules?.some((r) => !r.find && !r.replace)) this.showNames();  // not over lines that aren't saved yet, or a new one
      // e.g. no connection (offline reading: the personal pages still work): the admin pages say why, with Try
      // again, instead of "Loading…" for ever (what's on screen from before stays)
      await adminLoader.load(this, (opts) => Promise.all([api("/api/libraries", opts), api("/api/plugins", opts),
        api("/api/metadata/providers", opts), emitPlugins("settings-open")]), ([libs, plug, providers]) => {
        Object.assign(this, { libs, providers, adminLoaded: true });
        this.setPlugins(plug);
        if (!this.avail.loaded) this.loadAvailable();  // asks the sources: not waited for
        this.stop();
        this.pollScan();
        this.pollMeta();
        this.pollPluginStatus();
      });
    },
    stop() { this.timers.forEach(clearTimeout); this.timers = []; clearTimeout(this.statusTimer); },
    // the plugins' status lines (e.g. "Queue: 12 pages") stay live while a plugins page is open: asked
    // every 3 s, every 15 s after a minute without a change. Only the status lines (GET /api/plugins/status,
    // not the whole list: #533), so a setting being typed isn't touched.
    statusTimer: null, statusSame: 0,
    async pollPluginStatus() {
      const app = this.$store.app;
      if (app.view !== "settings") return;
      if (!document.hidden && (this.section === "plugins" || this.section === "plugin")) {
        const r = await api("/api/plugins/status").catch(() => null);
        if (app.view !== "settings") return;
        let changed = false;
        for (const [id, status] of Object.entries(r?.status || {})) {
          const p = this.plugins.find((x) => x.id === id);
          if (p && p.status !== status) { p.status = status; changed = true; }
        }
        this.statusSame = changed ? 0 : this.statusSame + 1;
      }
      clearTimeout(this.statusTimer);
      this.statusTimer = setTimeout(() => this.pollPluginStatus(), this.statusSame >= 20 ? 15000 : 3000);
    },
    async save(key) {
      const picked = this.st[key];
      let v = picked;
      if (v === "true" || v === "false") v = v === "true";
      else if (typeof v === "string" && /^\d+(\.\d+)?$/.test(v)) v = +v;  // e.g. 0.5 seconds
      if (LOOK_KEYS.includes(key)) return this.setLook({ [key]: v });
      try {
        await api("/api/settings", { method: "PUT", body: { [key]: v } });
      } catch (e) {
        // not saved: say why and show what is, unless something else was picked meanwhile
        if (this.st[key] === picked) this.st[key] = String(settings[key]);
        toast(e.message, 6000, "error");
        return;
      }
      // the page is drawn in its language on the server: draw it again, staying where we are
      if (key === "language") { location.reload(); return; }
      await loadSettings();
      toast(t("Saved"));
    },
    /* ---- the look (#604): shown at once, then saved; when that fails it goes back to what's saved ---- */
    get ownAccent() {
      const v = this.st.accent_color;
      return !!v && !SETTING_ROWS.display.find((r) => r.key === "accent_color").options.some(([x]) => x === v);
    },
    // a look made for one theme brings that theme along, unless the theme follows the device
    withTheme(values) {
      const theme = MVLook.HOME[values.look];
      return theme && settings.theme !== "auto" && settings.theme !== theme ? { ...values, theme } : values;
    },
    pickLook(look) { return this.setLook(this.withTheme({ look })); },
    showLook(values) {
      Object.assign(settings, values);
      for (const [k, v] of Object.entries(values)) this.st[k] = String(v);
      setTheme(settings.theme);
    },
    /* The colour of one's own, in the browser's picker. It starts at the accent in use; while it's open a colour
       is shown, not saved. Closing it with the colour it started at, or cancelling, is no pick: what's picked
       shows again. Browsers say a cancel in their own ways, so the field getting or losing the focus does it
       too: after a real pick that changes nothing, since the pick is in the settings by then. */
    accentFrom: "",
    startAccent(field) {
      const v = settings.accent_color, shown = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim();
      field.value = this.accentFrom = [v, shown, "#ff7a45"].find((c) => /^#[0-9a-f]{6}$/i.test(c)).toLowerCase();
    },
    previewAccent(accent_color) {
      if (accent_color === this.accentFrom) this.endAccent();
      else MVLook.apply({ ...settings, accent_color });
    },
    endAccent() { MVLook.apply(settings); },
    pickAccent(accent_color) {
      if (accent_color === this.accentFrom) this.endAccent();
      else this.setLook({ accent_color });
    },
    /* One change of the look: its values show at once and `send` saves it, one after the other. When the last one
       is through, what shows is what the server has: a change that failed is gone, the ones after it aren't.
       Whether it was saved, and nothing before it in this row failed. */
    changeLook(send, values = {}) {
      if (!lookSaving.pending++) Object.assign(lookSaving, { saved: lookNow(), failed: false });
      if (Object.keys(values).length) this.showLook(values);
      const turn = lookSaving.queue.then(async () => {
        try {
          const now = await send();
          for (const k of LOOK_KEYS) if (k in now) lookSaving.saved[k] = now[k];
        } catch (e) {
          lookSaving.failed = true;
          toast(e.message, 6000, "error");
        }
        lookSaving.pending--;
        const { saved, pending, failed } = lookSaving;
        if (!pending && LOOK_KEYS.some((k) => settings[k] !== saved[k])) this.showLook(saved);
        return !failed;
      });
      lookSaving.queue = turn;
      return turn;
    },
    async setLook(values) {
      const saved = await this.changeLook(() => api("/api/settings", { method: "PUT", body: values }).then(() => values), values);
      if (saved && !lookSaving.pending) toast(t("Saved"));
    },
    async importLook(ev) {
      const file = ev.target.files[0];
      ev.target.value = "";  // picking the same file again is a change too
      if (!file) return;
      let look = null;
      try { if (file.size < 10000) look = JSON.parse(await file.text()); } catch { /* not JSON: said below */ }
      if (!look || typeof look !== "object" || Array.isArray(look)) {
        return toast(t("This file isn't a look saved from MangaVibe"), 6000, "error");
      }
      // the server checks every value
      if (!await this.changeLook(() => api("/api/look", { method: "PUT", body: look }))) return;
      const more = this.withTheme({ look: settings.look });
      if (more.theme) await this.setLook(more);
      else toast(t("Saved"));
    },
    async resetLook() {
      if (await this.changeLook(() => api("/api/look", { method: "DELETE" }))) toast(t("The default look is back"));
    },
    async rescan(lib) {
      const r = await api(lib ? `/api/libraries/${lib.id}/scan` : "/api/scan", { method: "POST" })
        .catch((e) => { toast(e.message, 6000); return null; });
      if (!r) return;
      if (!r.started) toast(t("A scan is already running. Try again when it has finished."), 5000);
      this.pollScan();
    },
    // progress for one folder's row while that folder is being scanned, or waits for another scan
    libScanText(l) {
      const st = this.scan;
      if (!st.running || st.scanning_id !== l.id) {
        return st.waiting_ids?.includes(l.id) ? t("Waiting for another scan to finish…") : "";
      }
      return st.library_id != null ? t("Scanning {done}/{total}…", { done: st.done, total: st.total }) : t("Scanning…");
    },
    async setLibraryHostPath(l, v) {
      v = v.trim();
      if (v === (l.host_path || "")) return;
      try {
        await api(`/api/libraries/${l.id}`, { method: "PATCH", body: { host_path: v } });
        l.host_path = v || null;
        toast(v ? t("Saved") : t("Cleared: the series page shows the path inside Docker"));
      } catch (e) { toast(e.message, 6000, "error"); }
    },
    // each file directly in the folder is a series (#628): the server scans the folder, which adds or hides them
    async setLibraryRootFiles(l, on) {
      try {
        const r = await api(`/api/libraries/${l.id}`, { method: "PATCH", body: { root_files: on } });
        l.root_files = on;
        toast(!r.available ? t("Saved. The folder isn't there now: this takes effect at the next scan once it's back.")
          : on ? t("Saved. Scanning…")
            : t("Saved. The series made from files are hidden, and their progress is kept for 30 days."), 6000);
        this.scan = { ...this.scan, waiting: true };  // a quick scan may be over at the first look
        this.pollScan();
        return true;
      } catch (e) { toast(e.message, 6000, "error"); return false; }
    },
    async removeLibrary(l) {
      if (!await kit.confirm({ title: t("Remove this folder?"), danger: true, confirm: t("Remove folder"),
          text: t("Remove “{name}” ({path}) from MangaVibe?", { name: l.name, path: l.root_path }) + "\n\n"
            + tn("Your files are not touched. Its {n} series and their reading progress are removed from the app.",
                 "Your files are not touched. Its {n} series and their reading progress are removed from the app.", l.series) })) return;
      try { await api(`/api/libraries/${l.id}`, { method: "DELETE" }); }
      catch (e) { return toast(e.message, 6000, "error"); }  // e.g. its library is locked
      toast(t("Folder removed"));
      await emitPlugins("folders-changed");  // e.g. its library goes too when nothing else is in it
      this.load();
    },
    checking: false,
    get upd() { return this.$store.app.update; },
    get downloadText() { return downloadFor(this.upd?.install); },
    versionText(v) {
      const win = isDesktop(this.upd?.install);  // a desktop app: its code came with the installer
      if (!v?.sha) return win ? t("Built-in version (from the installer)") : t("Built-in version (from the Docker image)");
      return v.short + (v.date ? ` · ${fmtDate(v.date)}` : "") + (v.message ? ` · ${v.message}` : "")
        + (v.builtin ? " " + (win ? t("(came with the installer)") : t("(built into the image)")) : "");
    },
    get checkedText() {
      const at = this.upd?.status?.checked_at;
      return at ? t("Last checked {when}", { when: fmtDateTime(at * 1000) }) : t("Not checked yet");
    },
    refreshUpdate,  // Try again when GET /api/update failed (Settings → Updates)
    async checkUpdate() {
      this.checking = true;
      try {
        this.$store.app.update = await api("/api/update/check", { method: "POST" });
        const u = this.$store.app.update;
        if (u.status.error) toast(u.status.error, 6000, "error");
        else toast(u.available ? t("A new version is available") : t("You have the newest version"));
      } catch (e) {
        toast(e.message, 6000, "error");
        this.$store.app.update = { ...this.upd };  // not saved: the select shows the saved channel again
      } finally { this.checking = false; }
    },
    async skipUpdate() {
      this.$store.app.update = await api("/api/update/skip", { method: "POST", body: { sha: this.upd.available.sha } });
    },
    async unskipUpdate() { this.$store.app.update = await api("/api/update/skip", { method: "DELETE" }); },
    // the update channel (issue #354): the server saves it and asks GitHub again right away
    async setChannel(channel) {
      if (channel === "main" && !await kit.confirm({ title: t("Follow the development version?"),
          confirm: t("Follow main"), danger: true,
          text: t("You'll be offered the newest code on main, before it is released. It may be broken, and the database changes it makes stay: a later release has to accept them. Go back to an earlier version if something breaks.") })) {
        this.$store.app.update = { ...this.upd };  // the select shows the saved channel again
        return;
      }
      this.checking = true;
      try {
        this.$store.app.update = await api("/api/update/channel", { method: "PUT", body: { channel } });
        this.older = null;  // pre-releases are listed or not with the channel
        const u = this.$store.app.update;
        if (u.status.error) toast(u.status.error, 6000, "error");
        else toast(u.available ? t("A new version is available") : t("You have the newest version"));
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.checking = false; }
    },
    installUpdate() { installUpdate(this.upd.available.sha); },
    // ---- going back to an earlier version (GET /api/update/versions, only when asked: it asks GitHub)
    older: null, olderError: "", loadingOlder: false,
    async loadOlder() {
      this.loadingOlder = true;
      try {
        const r = await api("/api/update/versions");
        this.older = r.versions;
        this.olderError = r.error || "";
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.loadingOlder = false; }
    },
    olderText(v) {
      const kind = this.upd?.install, win = isDesktop(kind);
      const here = kind === "windows" ? t("Still on this PC, no download") : t("Still on this computer, no download");
      const where = v.builtin ? (win ? t("Came with the installer, no download") : t("Built into the Docker image, no download"))
        : v.on_disk ? (win ? here : t("Still on the server, no download")) : t("Downloaded from GitHub");
      return [v.date && fmtDate(v.date), v.message, where].filter(Boolean).join(" · ");
    },
    async goBack(v) {
      const cur = this.upd?.current?.short || t("the running version");
      if (!await kit.confirm({ title: t("Go back to an older version?"), confirm: t("Go back to {version}", { version: v.short }),
          text: t("Go back to {version}? MangaVibe restarts with it. {current} won't be offered again until a newer version is out.",
                  { version: v.short, current: cur }) })) return;
      installUpdate(v.sha, { rollback: true, label: v.short });
    },
    // ---- Settings → Backup (app/backup.py)
    // backupPrivate: { plugin id: "true" | "false" }, a plugin's private tables in the file (Plugin API 74)
    backupTokens: "false", backupPrivate: {}, exporting: false, importing: false,
    // the plugins with private tables (the activity log...), each a row on the Backup page while it runs
    privatePlugins() { return this.plugins.filter((p) => p.private && p.enabled); },
    uploaded: null,  // while an import's file goes up: 0-100; null once the server works on it
    // the server makes the file first (a spinner meanwhile: it can take a while), then the browser
    // downloads the ready file
    async exportBackup() {
      if (this.exporting || this.importing) return;
      this.exporting = true;
      try {
        const private_ = this.privatePlugins().filter((p) => this.backupPrivate[p.id] === "true").map((p) => p.id);
        const q = new URLSearchParams({ tokens: this.backupTokens, private: private_.join(",") });
        const r = await api(`/api/backup/export?${q}`, { method: "POST" });
        const a = document.createElement("a");
        a.href = `/api/backup/download/${encodeURIComponent(r.id)}`;
        a.download = r.file;
        document.body.append(a);
        a.click();
        a.remove();
        toast(t("Downloading {file}", { file: r.file }));
      } catch (err) {
        toast(err.message, 10000, "error");
      } finally {
        this.exporting = false;
      }
    },
    importText() {
      if (!this.importing) return t("Import…");
      return this.uploaded === null ? t("Importing…") : t("Uploading… {percent}%", { percent: this.uploaded });
    },
    // the file itself as the body (not a form), so the server writes it straight to the data volume;
    // XMLHttpRequest, not fetch, to show how much of it went up
    uploadBackup(file) {
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", "/api/backup/import");
        xhr.setRequestHeader("Content-Type", "application/zip");
        xhr.upload.onprogress = (e) => {
          if (e.lengthComputable) this.uploaded = Math.min(99, Math.floor((e.loaded / e.total) * 100));
        };
        xhr.upload.onload = () => { this.uploaded = null; };  // sent: the server imports it now
        xhr.onload = () => {
          let body = {};
          try { body = JSON.parse(xhr.responseText); } catch { /* not JSON: the status text says it */ }
          if (xhr.status >= 200 && xhr.status < 300) resolve(body);
          else reject(new Error(body.detail || xhr.statusText || t("The import failed")));
        };
        xhr.onerror = () => reject(new Error(t("The server couldn't be reached")));
        xhr.send(file);
      });
    },
    async importBackup(e) {
      const file = e.target.files[0];
      e.target.value = "";  // the same file can be picked again
      if (!file || this.importing || this.exporting) return;
      if (!await kit.confirm({ title: t("Import this backup?"), danger: true, confirm: t("Import"),
          text: t("Import {file}? It replaces this server's library data, reading progress, accounts and settings with the file's. The current database is copied to /data/backups first.",
                  { file: file.name }) })) return;
      this.uploaded = 0;
      this.importing = true;
      try {
        const r = await this.uploadBackup(file);
        toast(t("Imported {series} and {books}. Reloading…", { series: tn("{n} series", "{n} series", r.series),
                                                               books: tn("{n} book", "{n} books", r.books) }), 4000);
        // everything changed (and with accounts, the login may have too): start again from the top
        setTimeout(() => { location.hash = "#/"; location.reload(); }, 1500);
      } catch (err) {
        toast(err.message, 10000, "error");
        this.importing = false;
        this.uploaded = null;
      }
    },
    // ---- Settings → Backup → Automatic backups (app/auto_backup.py, #594)
    // auto: GET /api/backup/auto; autoForm: its settings as the fields hold them (text), apart from it so that
    // looking again (every 30 s while the page is open) doesn't change what's being typed
    auto: null, autoForm: {}, autoOwnDays: false, autoError: "", autoCronError: "", autoTimer: null,
    AUTO_DAYS: ["0", "7", "30", "90", "180", "365"],  // "Delete backups older than" has these; others are Custom
    async loadAutoBackup() {
      clearTimeout(this.autoTimer);
      const open = () => this.$store.app.view === "settings" && this.section === "backup" && this.$store.app.admin;
      if (!open()) return;
      if (!document.hidden || !this.auto) {
        try {
          const r = await api("/api/backup/auto");
          if (!this.auto) this.showAutoBackup(r);
          else this.auto = r;
          this.autoError = "";
        } catch (e) { this.autoError = e.message; }
      }
      clearTimeout(this.autoTimer);
      if (open()) this.autoTimer = setTimeout(() => this.loadAutoBackup(), 30000);
    },
    showAutoBackup(r) {
      this.auto = r;
      const s = r.settings;
      this.autoForm = { ...s, weekday: String(s.weekday), monthday: String(s.monthday), keep: s.keep ? String(s.keep) : "",
                        older_days: String(s.older_days) };
      this.autoOwnDays = !this.AUTO_DAYS.includes(this.autoForm.older_days);
      this.autoCronError = "";
    },
    // save some of the settings; a stricter clean-up asks first, saying how many backups it deletes
    // The saves go one after the other; only the last one's answer goes into the fields, so an earlier one doesn't
    // undo what was changed since. changes: the settings, or a function that works them out when its turn comes
    saveAutoBackup(changes) {
      autoPending++;
      autoSaving = autoSaving.then(() => this.sendAutoBackup(changes));
      return autoSaving;
    },
    async sendAutoBackup(changes) {
      let failed = null;
      try {
        const body = typeof changes === "function" ? await changes() : changes;
        const put = (n) => api(`/api/backup/auto?delete=${n}`, { method: "PUT", body });
        try { this.auto = await put(0); } catch (e) {
          const n = e.status === 409 && e.detail?.delete;
          if (!n) throw e;
          if (await kit.confirm({ title: t("Delete old backups?"), danger: true, confirm: t("Delete"),
              text: tn("With this, {n} backup is deleted now.", "With this, {n} backups are deleted now.", n) })) this.auto = await put(n);
          else failed = "";
        }
      } catch (e) { failed = e.message; }
      autoPending--;
      const cronFailed = failed && "cron" in changes;
      if (cronFailed) this.autoCronError = failed;  // what was typed stays, to be corrected
      else if (!autoPending) this.showAutoBackup(this.auto);
      if (failed === null) toast(t("Saved"));
      else if (failed && !cronFailed) toast(failed, 8000, "error");
    },
    saveAutoDays(v) {
      this.autoOwnDays = v === "custom";
      if (this.autoOwnDays) {  // a field for the number shows; nothing changes until it does
        if (this.autoForm.older_days === "0") this.autoForm.older_days = "";
        this.$nextTick(() => this.$refs.autoDays?.focus());
      } else this.saveAutoBackup({ older_days: v });
    },
    saveAutoPrivate(id, on) {
      const changed = (ids) => [...ids.filter((x) => x !== id), ...(on ? [id] : [])];
      this.autoForm.private = changed(this.autoForm.private);
      // the saved list is asked for again: only this one changes in it, whatever was saved since the page opened
      return this.saveAutoBackup(async () => ({ private: changed((await api("/api/backup/auto")).settings.private) }));
    },
    // 1: Monday, in the page's language (1 January 2024 was one)
    weekdayName: (n) => fmtDate(Date.UTC(2024, 0, n), { weekday: "long", timeZone: "UTC" }),
    // ---- the cron expression: its fields and what they mean, as it's typed (the server reads it)
    cronNames: [t("Minute"), t("Hour"), t("Day"), t("Month"), t("Weekday")],
    cronMeans: null,  // GET /api/backup/auto/cron's numbers; null while it isn't a whole expression
    readCron(text) {
      clearTimeout(cronTimer);
      const seq = ++cronSeq;
      cronTimer = setTimeout(async () => {
        const r = await api(`/api/backup/auto/cron?${new URLSearchParams({ text })}`).catch(() => null);
        if (!r || seq !== cronSeq) return;
        this.cronMeans = r.error ? null : r;
        // red only once it was tried to be saved, not while it's still being typed
        if (this.autoCronError) this.autoCronError = r.error || "";
      }, 200);
    },
    // "Weekdays at 9:00 AM", "Every day, every 15 minutes, in January and June"
    cronText({ minutes, hours, days, months, weekdays, either }) {
      const list = (xs, type = "conjunction") => new Intl.ListFormat(LANG, { type }).format(xs.map(String));
      const week = [...weekdays].sort((a, b) => (a || 7) - (b || 7));  // Monday first
      const names = (type) => list(week.map((d) => this.weekdayName(d || 7)), type);
      // with either kind of day enough, all of one kind is every day, whatever the other says
      const all = either && (days.length === 31 || week.length === 7);
      const someDays = !all && days.length < 31, someWeek = !all && week.length < 7;
      const on = someDays && someWeek
        ? (either ? t("Day {days} of the month and every {weekdays}", { days: list(days), weekdays: names() })
          : t("Day {days} of the month, if it's a {weekdays}", { days: list(days), weekdays: names("disjunction") }))
        : someDays ? t("Day {days} of the month", { days: list(days) })
          : !someWeek ? t("Every day")
            : week.join() === "1,2,3,4,5" ? t("Weekdays")
              : week.join() === "6,0" ? t("Weekends") : t("Every {weekdays}", { weekdays: names() });
      const at = (h, m) => fmtTime(Date.UTC(2024, 0, 1, h, m), { timeStyle: "short", timeZone: "UTC" });
      const n = minutes.length, step = 60 / n, count = n * hours.length;
      const even = n > 1 && minutes.every((m, i) => m === i * step);
      let when;
      if (count <= 6) when = t("{days} at {times}", { days: on, times: list(hours.flatMap((h) => minutes.map((m) => at(h, m)))) });
      else if (hours.length === 24 && n === 60) when = t("{days}, every minute", { days: on });
      else if (hours.length === 24 && even) when = t("{days}, every {n} minutes", { days: on, n: step });
      else if (hours.length === 24 && n === 1) {
        when = minutes[0] ? tn("{days}, every hour, {n} minute past", "{days}, every hour, {n} minutes past", minutes[0], { days: on })
          : t("{days}, every hour", { days: on });
      } else when = t("{days}, {n} times between {from} and {to}", { days: on, n: count, from: at(hours[0], minutes[0]), to: at(hours.at(-1), minutes.at(-1)) });
      if (months.length === 12) return when;
      const month = (m) => fmtDate(Date.UTC(2024, m - 1, 1), { month: "long", timeZone: "UTC" });
      return t("{when}, in {months}", { when, months: list(months.map(month)) });
    },
    // the server's clock, not this browser's: its local time is shown as it is
    autoDueText() {
      if (this.auto?.making) return t("A backup is being made now.");
      if (!this.auto?.due) return t("Off: no backups are made by themselves.");
      const when = fmtDateTime(this.auto.due + "Z", { dateStyle: "full", timeStyle: "short", timeZone: "UTC" });
      return t("Next backup: {when} ({zone}, the server's time)", { when, zone: this.auto.time_zone });
    },
    autoFailText() {
      const e = this.auto?.error;
      return e ? t("The backup of {when} failed: {error}", { when: fmtDateTime(e.at, { dateStyle: "medium", timeStyle: "short" }), error: e.text }) : "";
    },
    autoFileDate: (f) => fmtDateTime(f.at, { dateStyle: "medium", timeStyle: "short" }),
    autoFileUrl: (f) => `/api/backup/auto/files/${encodeURIComponent(f.name)}`,
    async deleteAutoFile(f) {
      if (!await kit.confirm({ title: t("Delete this backup?"), danger: true, confirm: t("Delete"),
          text: t("The backup of {when} is deleted from the server.", { when: this.autoFileDate(f) }) })) return;
      try {
        this.auto = await api(this.autoFileUrl(f), { method: "DELETE" });
        toast(t("Backup deleted"));
      } catch (e) {
        toast(e.message, 6000, "error");
        this.loadAutoBackup();
      }
    },
    async loadProviders() { this.providers = await api("/api/metadata/providers").catch(() => this.providers); },
    // the sources or their order changed: the list here, and the Filter sheet's "Missing metadata from"
    sourcesChanged() { return Promise.all([this.loadProviders(), loadLibrarySchema()]); },
    // Settings → Metadata → Sources (#502): move an enabled source up or down; the first is the main one.
    // The whole order is saved: the enabled ones take the places enabled ones had in it ("order", from
    // the server), so a disabled one keeps its place for when it's switched on again. The saves go one
    // after the other, each sending the list as it is when its turn comes (with every move made so
    // far), and the list is fetched again only after the last one: quick clicks don't undo each other
    moveProvider(i, by) {
      const j = i + by, ps = this.providers;
      if (j < 0 || !ps[j]?.enabled || !ps[i]?.enabled) return;
      const [p] = ps.splice(i, 1);
      ps.splice(j, 0, p);
      ps.filter((x) => x.enabled).forEach((x, k) => (x.role = k === 0 ? "main" : "fallback"));
      providerPending++;
      providerSaving = providerSaving.then(async () => {
        const enabled = this.providers.filter((x) => x.enabled).map((x) => x.id);
        const metadata_order = [...this.providers].sort((a, b) => a.order - b.order)
          .map((x) => (x.enabled ? enabled.shift() : x.id));
        let ok = true;
        try {
          await api("/api/settings", { method: "PUT", body: { metadata_order } });
        } catch (e) { ok = false; toast(e.message, 6000, "error"); }
        if (--providerPending > 0 && ok) return;
        await this.sourcesChanged();
        // the Fix match dialog's sources and the series page's "tried again" note follow the order (the series'
        // own list of them, so the one loaded before is loaded again)
        dataChanged("settings");
        Alpine.store("app").providers = await api("/api/providers").catch(() => Alpine.store("app").providers);
        if (ok) {
          toast(j === 0 ? t("{source} is the main source now", { source: p.name })
            : t("Moved: {source} is number {n} now", { source: p.name, n: fmtNum(j + 1) }));
        }
      });
    },
    // the plugins doing one of p's exclusive jobs now, which switching p on replaces (Plugin API 15)
    replacedBy(p) {
      const out = [];
      for (const job of this.pluginJobs) {
        if (!job.exclusive || !(job.key in (p.provides || {}))) continue;
        for (const id of job.doing) {
          const q = this.plugins.find((x) => x.id === id);
          if (q && q.id !== p.id) out.push([q, job]);
        }
      }
      return out;
    },
    jobLabel(key) { return t(this.pluginJobs.find((j) => j.key === key)?.label || key); },
    jobsText(p) { return Object.keys(p.provides || {}).map((k) => this.jobLabel(k)).join(", "); },
    // the only plugin doing a job MangaVibe needs: it can't be switched off until another one does it
    requiredText(p) {
      const jobs = (p.required_for || []).map((k) => this.jobLabel(k)).join(", ");
      return jobs && t("MangaVibe needs {jobs}. To switch {plugin} off, switch on another plugin that does it.",
                       { jobs, plugin: p.name });
    },
    // the "pick one" rows (computePluginView) that are open, by job key
    choiceOpen: {},
    toggleChoice(key) { this.choiceOpen = { ...this.choiceOpen, [key]: !this.choiceOpen[key] }; },
    // a "pick one" row's Use button: p switched on, which switches the row's other one off; or, for a job
    // the app can do without, null for none of them
    pickPlugin(job, p) {
      const current = this.plugins.find((x) => x.enabled && job.plugins.includes(x.id));
      const target = p || current;
      if (!target || (p && target === current)) return;
      target.enabled = !!p;
      this.togglePlugin(target, job.key);
    },
    // picked: the job key when p was picked in that job's "pick one" row
    async togglePlugin(p, picked = null) {
      // picked from a row, it's clear what it replaces there: only ask about the other jobs it takes over
      const replaced = p.enabled ? this.replacedBy(p).filter(([, job]) => job.key !== picked) : [];
      if (replaced.length && !await kit.confirm({ title: t("Switch {plugin} on?", { plugin: p.name }), confirm: t("Switch on"),
          list: replaced.map(([q, job]) => t("{plugin} replaces {other} ({job}).", { plugin: p.name, other: q.name, job: t(job.label) })) })) {
        return (p.enabled = false);
      }
      let r;
      try { r = await api(`/api/plugins/${p.id}`, { method: "PUT", body: { enabled: p.enabled } }); }
      catch (e) {  // e.g. Libraries while one has a password, or the only plugin doing a job the app needs
        p.enabled = !p.enabled;
        if (picked) this.refreshPlugins();  // the radio buttons show what's on again
        return toast(e.message, 8000, "error");
      }
      // a view (the cards, a page, a dialog, a Settings section...) is drawn when the page is put together:
      // load the page again to show the other one
      // so is a page of its own that another running plugin has too (r.reload): who has it is worked out then
      const ids = [...(r.started || []), ...(r.stopped || [])];
      if (r.reload || ids.some((id) => Object.keys(this.plugins.find((x) => x.id === id)?.provides || {})
        .some((j) => this.pageJobs.includes(j)))) {
        return location.reload();
      }
      // what it adds to the page (e.g. Saved searches), and the plugins it replaced or that start or stop
      // with it: show that, or take it away. Safe mode leaves out the owner's own plugins
      const shown = (id) => !this.safe || this.plugins.find((x) => x.id === id)?.builtin;
      try {
        for (const id of r.ui_stopped || []) await removePluginUi(id);
        for (const id of r.ui_started || []) if (shown(id)) await addPluginUi(id);
      } catch (e) {
        if (e.status === 401) return location.reload();  // e.g. Accounts: from now on, logging in first
        toast(t("Reload the page to see the change ({error})", { error: e.message }), 6000, "error");
      }
      const changed = [...(r.started || []), ...(r.stopped || [])].map((id) => this.plugins.find((x) => x.id === id));
      // its badges and buttons, and (Libraries) which plugins are off for a series (#649)
      if (changed.length) MangaVibe.listsChanged();
      if (changed.some((x) => x?.provider)) this.sourcesChanged();
      // another plugin filters and sorts the library now: its sheets, and the grid as it lists it
      if (changed.some((x) => x?.provides?.["library-query"])) {
        await loadLibrarySchema();
        dataChanged("series");
      }
      this.refreshPlugins();  // a switched-on plugin shows its settings and status
    },
    async refreshPlugins() {
      const r = await api("/api/plugins").catch(() => null);
      if (r) this.setPlugins(r);
    },
    // a GET /api/plugins answer (also what reload and update install return)
    setPlugins(r) {
      this.plugins = r.plugins;
      this.pluginErrors = r.errors;
      this.pluginsMoved = r.moved || [];
      if (r.jobs) this.pluginJobs = r.jobs;
      if (r.page_jobs) this.pageJobs = r.page_jobs;
      if ("github_token" in r) this.ghTokenFrom = r.github_token;
      if (r.categories) this.pluginCats = r.categories;
    },
    async savePluginSetting(p, f) {
      try {
        const fresh = await api(`/api/plugins/${p.id}/settings`, { method: "PUT", body: { [f.key]: f.value } });
        Object.assign(p, fresh);
        if (p.provides?.["library-query"]) {  // e.g. what the search box suggests, without a reload
          await loadLibrarySchema();
          dataChanged("series");
        }
        toast(t("Saved"));
      } catch (e) { toast(e.message, 6000, "error"); }
    },
    pluginUpdateText(p) {
      const u = p.update;
      if (u.error) return u.error + (u.retry_at ? " · " + t("next try {when}", { when: fmtDateTime(u.retry_at * 1000) }) : "");
      const when = " · " + (u.checked_at ? t("last checked {when}", { when: fmtDateTime(u.checked_at * 1000) }) : t("not checked yet"));
      if (u.skipped) return t("You skipped version {version}. A newer one will show here", { version: u.latest }) + when;
      if (u.available) return t("Version {version} is available (you have {current})", { version: u.latest, current: p.version }) + when;
      return t("Up to date. New versions come from {url}", { url: `github.com/${u.repo}` }) + when;
    },
    async skipPluginUpdate(p, on) {
      try {
        Object.assign(p, await api(`/api/plugins/${p.id}/updates/skip`, { method: on ? "POST" : "DELETE" }));
      } catch (e) { toast(e.message, 6000, "error"); }
    },
    async checkPluginUpdate(p) {
      this.busyAction = p.id + ":update";
      try {
        Object.assign(p, await api(`/api/plugins/${p.id}/updates/check`, { method: "POST" }));
        if (p.update.error) toast(p.update.error, 6000, "error");
        else toast(p.update.available ? t("Version {version} is available", { version: p.update.latest })
          : t("{plugin} is up to date", { plugin: p.name }));
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.busyAction = ""; }
    },
    async saveGitHubToken(clear) {
      const token = clear ? "" : this.ghToken.trim();
      if (!clear && !token) return;
      try {
        const r = await api("/api/plugins/github-token", { method: "PUT", body: { token } });
        this.ghTokenFrom = r.github_token; this.ghToken = "";
        toast(clear ? t("GitHub token removed") : t("GitHub token saved"));
      } catch (e) { toast(e.message, 6000, "error"); }
    },
    // install a version of p from GitHub, once the owner said yes
    askInstallVersion(p, version) {
      return kit.confirm({ title: t("Install {plugin} {version}?", { plugin: p.name, version }), confirm: t("Install"),
                           text: t("Install {plugin} {version} from {url}?", { plugin: p.name, version, url: `github.com/${p.update.repo}` }) });
    },
    async installPluginUpdate(p) {
      if (!await this.askInstallVersion(p, p.update.latest)) return;
      this.putInPluginVersion(p, "install", null, p.update.latest);
    },
    // going back: a copy in plugins/.backup (no download), or any release picked from the list
    async restorePluginVersion(p, version) {
      if (!await kit.confirm({ title: t("Go back to {plugin} {version}?", { plugin: p.name, version }), confirm: t("Go back"),
                               text: t("Go back to {plugin} {version}? It's the copy kept when you updated it.", { plugin: p.name, version }) })) return;
      this.putInPluginVersion(p, "restore", version, version);
    },
    pluginReleases: {},  // plugin id -> its releases on GitHub, once "Other versions" was pressed
    pluginPick: {},      // plugin id -> the release picked in that list
    releasesBusy: "",    // the plugin whose releases are being asked for: a spinner on its "Other versions…"
    async loadPluginReleases(p) {
      this.busyAction = p.id + ":update";
      this.releasesBusy = p.id;
      try {
        const r = await api(`/api/plugins/${p.id}/updates/releases`);
        this.pluginReleases[p.id] = r.releases.filter((x) => x.version.replace(/^v/, "") !== p.version.replace(/^v/, ""));
        this.pluginPick[p.id] = this.pluginReleases[p.id][0]?.version || "";
        if (!this.pluginReleases[p.id].length) toast(t("No other release found"));
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.busyAction = ""; this.releasesBusy = ""; }
    },
    async installPluginRelease(p) {
      const version = this.pluginPick[p.id];
      if (!version || !await this.askInstallVersion(p, version)) return;
      this.putInPluginVersion(p, "install", version, version);
    },
    async putInPluginVersion(p, what, version, label) {
      this.busyAction = p.id + ":update";
      const send = (accept) => api(`/api/plugins/${p.id}/updates/${what}`,
                                   { method: "POST", body: { accept_permissions: accept, version } });
      try {
        // that version may ask for permissions the installed one doesn't have
        const r = await sendApproved(send, t("{plugin} {version} asks for new permissions:", { plugin: p.name, version: label }));
        if (!r) return;
        this.setPlugins(r);
        delete this.pluginReleases[p.id];
        toast(r.message);
        this.sourcesChanged();
      } catch (e) { toast(e.message, 8000, "error"); } finally { this.busyAction = ""; }
    },
    // delete a plugin the owner added; back to the list. What it added to the page goes with it
    async uninstallPlugin(p) {
      if (!await kit.confirm({ title: t("Uninstall {plugin}?", { plugin: p.name }), confirm: t("Uninstall"), danger: true,
                               text: t("{plugin} is switched off and deleted from the plugins folder. Its settings and the files it saved are kept, for when you install it again.", { plugin: p.name }) })) return;
      const hadUi = p.enabled && p.ui;
      this.busyAction = p.id + ":uninstall";
      try {
        const r = await api(`/api/plugins/${p.id}/uninstall`, { method: "POST" });
        this.setPlugins(r);
        if (this.avail.loaded) this.loadAvailable();  // Get more shows it as not installed again
        location.hash = "#/settings/plugins";
        toast(r.message);
        // a page of its own another running plugin has too: that one's shows after a reload (Plugin API 66)
        if (r.reload) return location.reload();
        if (hadUi) {
          try { await removePluginUi(p.id); } catch { return location.reload(); }
        }
        this.sourcesChanged();
      } catch (e) { toast(e.message, 8000, "error"); } finally { this.busyAction = ""; }
    },
    // ---- Settings → Plugins → Get plugins: what the plugin sources list ----
    avail: { loaded: false, sources: [], plugins: [] },
    availBusy: false, availError: "", availInstalling: "", newSource: "",
    // the sources' plugins that match the search; not installed ones first
    get availList() {
      const q = this.pf.qGet.trim().toLowerCase();
      const names = Object.fromEntries(this.avail.sources.map((s) => [s.url, s]));
      return this.avail.plugins
        .filter((a) => !q || `${a.name} ${a.description} ${a.id} ${a.repo} ${this.catLabel(a.category)}`.toLowerCase().includes(q))
        .map((a) => ({ ...a, official: !!names[a.source]?.official, sourceName: names[a.source]?.name || "" }))
        .sort((a, b) => (a.installed - b.installed) || a.name.localeCompare(b.name));
    },
    // ---- a plugin's screenshots (#510): what it adds, outlined over the picture ----
    // the big view (settings/plugin.html): its title, the screenshots, the one shown, whether it's at its own
    // size, and the source's plugin when it's opened from Get more (its Install button)
    shots: { open: false, title: "", list: [], i: 0, zoom: false, avail: null },
    openShots(title, list, i = 0, avail = null) {
      this.shots = { open: true, title, list, i, zoom: false, avail };
    },
    // a click on the big view's picture: zoom in or out, the spot clicked staying under the pointer (on a
    // phone the zoomed picture is several screens wide, and its left edge is often only a margin)
    zoomShot(e) {
      const frame = e.currentTarget, img = frame.querySelector("img");
      // the loader or the error is showing: nothing to zoom in on (out still works)
      if (!img || (!this.shots.zoom && getComputedStyle(img).visibility === "hidden")) return;
      const r = img.getBoundingClientRect(), fx = (e.clientX - r.left) / r.width, fy = (e.clientY - r.top) / r.height;
      this.shots.zoom = !this.shots.zoom;
      this.$nextTick(() => {
        const f = frame.getBoundingClientRect();
        frame.scrollLeft = fx * img.offsetWidth - (e.clientX - f.left);
        frame.scrollTop = fy * img.offsetHeight - (e.clientY - f.top);
      });
    },
    // a source's plugin: the pictures come from its repo at the newest release, through the server. v: when the
    // source was read, so after Refresh a new release's outlines don't go over the old one's picture
    availShots(a) {
      return (a.screenshots || []).map((s, n) => ({
        ...s, src: `/api/plugins/available/screenshot?${new URLSearchParams({ source: a.source, plugin: a.id, n, v: a.read_at })}` }));
    },
    // the open plugin page's: its own (a folder plugin's), else the ones its source lists
    get pluginShots() {
      const p = this.plugin;
      if (!p) return [];
      if (p.screenshots?.length) {
        return p.screenshots.map((s, n) => ({
          ...s, src: `/api/plugins/${encodeURIComponent(p.id)}/screenshots/${n}?v=${encodeURIComponent(p.version)}` }));
      }
      const a = this.avail.plugins.find((x) => x.id === p.id && x.screenshots?.length);
      return a ? this.availShots(a) : [];
    },
    // the outlines over a screenshot: an SVG as big as the picture (0–100 both ways, like the rectangles'
    // percent), the rest dimmed by a path with a hole per rectangle
    shotOverlay(s) {
      const boxes = (s?.highlight || []).map((b) => [b.x, b.y, b.w, b.h].map(Number))
        .filter((b) => b.every(Number.isFinite));
      if (!boxes.length) return "";
      const holes = boxes.map(([x, y, w, h]) => `M${x} ${y}h${w}v${h}h${-w}z`).join("");
      const rings = boxes.map(([x, y, w, h]) =>
        `<rect class="ring" x="${x}" y="${y}" width="${w}" height="${h}" vector-effect="non-scaling-stroke"/>`).join("");
      return `<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">`
        + `<path class="dim" d="M0 0H100V100H0z${holes}"/>${rings}</svg>`;
    },
    // without the loader's time limit: the server asks GitHub for each source, which may take longer
    async loadAvailable(refresh = false) {
      await availLoader.load(this, () => api(`/api/plugins/available${refresh ? "?refresh=1" : ""}`), (answer) => {
        this.avail = { loaded: true, ...answer };
        if (!refresh) return;
        const bad = this.avail.sources.filter((s) => s.error);
        toast(bad.length ? `${bad[0].name}: ${bad[0].error}` : t("Plugin sources refreshed"), bad.length ? 8000 : 3000,
              bad.length ? "error" : "");
      }, (e) => { if (refresh) toast(e.message, 6000, "error"); });
    },
    // why Get more has no plugins to show: the list didn't come, or the server couldn't read the sources. "" when
    // it has some (Sources & setup says which source has a problem then), or when they really list none
    get availWhy() {
      if (!this.avail.loaded) return this.availError;
      if (this.avail.plugins.length) return "";
      return this.avail.sources.filter((s) => s.error).map((s) => `${s.name}: ${s.error}`).join(" · ");
    },
    async addSource() {
      const url = this.newSource.trim();
      if (!url) return;
      if (!await kit.confirm({ title: t("Add this plugin source?"), confirm: t("Add source"), text: url + "\n\n"
          + t("Plugins from this source run inside MangaVibe with full access to its data. Only add sources you trust. Add it?") })) return;
      this.availBusy = true;
      try {
        this.avail = { loaded: true, ...await api("/api/plugins/sources", { method: "POST", body: { url } }) };
        this.newSource = "";
        toast(t("Source added"));
      } catch (e) { toast(e.message, 8000, "error"); } finally { this.availBusy = false; }
    },
    async removeSource(s) {
      if (!await kit.confirm({ title: t("Remove this plugin source?"), danger: true, confirm: t("Remove source"),
          text: t("Remove the source {name}? Plugins you installed from it stay.", { name: s.name }) })) return;
      try {
        this.avail = { loaded: true, ...await api("/api/plugins/sources/remove", { method: "POST", body: { url: s.url } }) };
      } catch (e) { toast(e.message, 6000, "error"); }
    },
    async installAvailable(a) {
      if (!await kit.confirm({ title: t("Install {plugin}?", { plugin: a.name }), confirm: t("Install"),
          text: t("Install {plugin} from {url}?", { plugin: a.name, url: `github.com/${a.repo}` })
            + (a.official ? "" : "\n\n" + t("It's listed by {source}, not by MangaVibe.", { source: a.sourceName })) })) return;
      this.availInstalling = a.source + " " + a.id;
      const send = (accept) => api("/api/plugins/available/install",
                                   { method: "POST", body: { source: a.source, id: a.id, accept_permissions: accept } });
      try {
        const r = await sendApproved(send, t("{plugin} asks for these permissions:", { plugin: a.name }));
        if (!r) return;
        const p = r.plugins.find((x) => x.id === a.id);
        // a plugin that adds to the page shows once the page loads again
        if (p?.ui && p.enabled) { toast(r.message); return setTimeout(() => location.reload(), 800); }
        this.setPlugins(r);
        this.avail = { loaded: true, ...r.available };
        toast(r.message);
        this.sourcesChanged();
      } catch (e) { toast(e.message, 8000, "error"); } finally { this.availInstalling = ""; }
    },
    busyAction: "",
    actionPicks: {},  // plugin id + action key -> what's picked in that button's dropdown
    actionOption(p, a) {  // the picked one (the first at first, or once the picked one is gone), or undefined
      return a.options.find((o) => o.value === this.actionPicks[p.id + a.key]) || a.options[0];
    },
    async runGlobalAction(p, a) {
      const picked = this.actionOption(p, a), confirm = picked?.confirm || a.confirm;
      if (confirm && !await confirmAction({ label: picked?.button || a.label, confirm })) return;
      this.busyAction = p.id + a.key;
      try {
        await showActionResult(await api(`/api/plugins/${p.id}/actions/${a.key}`,
          { method: "POST", body: { option: picked?.value || "" } }));
      }
      catch (e) { toast(e.message, 6000, "error"); }
      finally { this.busyAction = ""; }
      this.refreshPlugins();
      this.statusSame = 0;  // a button was pressed: watch its status closely again
    },
    async reloadPlugins() {
      const before = this.plugins.some((p) => p.ui && p.enabled);
      const r = await api("/api/plugins/reload", { method: "POST" });
      // a plugin that adds to the page: load it again so its new version shows
      if (before || r.plugins.some((p) => p.ui && p.enabled)) return location.reload();
      this.setPlugins(r);
      this.sourcesChanged();
      this.loadAvailable();  // which of the sources' plugins are installed now
    },
    // no answer, e.g. the server restarts for an update: ask again, or the progress would be gone until Settings is
    // opened anew
    pollAgain(e, timer, poll) {
      if (this.$store.app.view !== "settings" || (e.status && e.status < 500)) return;
      clearTimeout(this[timer]);
      this.timers.push(this[timer] = setTimeout(poll, 5000));
    },
    async pollScan() {
      const st = await api("/api/scan/status").catch((e) => { this.pollAgain(e, "scanTimer", () => this.pollScan()); });
      if (!st || this.$store.app.view !== "settings") return;
      // also one that ran between two looks (after a scan that was waiting for its turn)
      const finished = (this.scan.running || this.scan.waiting) && !st.running && !st.waiting;
      this.scan = st;
      if (finished) {  // new series counts, here and in what plugins show (e.g. the libraries in the menu)
        this.libs = await api("/api/libraries").catch(() => this.libs);
        emitPlugins("folders-changed");
      }
      this.scanText = st.running ? t("Scanning {done}/{total}: {current}", { done: st.done, total: st.total, current: st.current || "" })
        : st.finished_at ? [t("Last scan finished {when}", { when: fmtDateTime(st.finished_at) }),
                            st.new_books && tn("{n} new book", "{n} new books", st.new_books),
                            st.errors && tn("{n} error", "{n} errors", st.errors)].filter(Boolean).join(" · ") : "";
      clearTimeout(this.scanTimer);  // one round of asking at a time, also when a button started one
      if (st.running || st.waiting) {
        dataChanged("series");
        this.timers.push(this.scanTimer = setTimeout(() => this.pollScan(), 1000));
      }
    },
    async pollMeta() {
      const st = await api("/api/metadata/status").catch((e) => { this.pollAgain(e, "metaTimer", () => this.pollMeta()); });
      if (!st || this.$store.app.view !== "settings") return;
      this.$store.app.meta = st;  // the progress bar (Metadata, Missing metadata)
      const parts = [];
      if (st.matched || st.failed) parts.push(t("{matched} matched, {failed} need attention", { matched: st.matched, failed: st.failed }));
      parts.push(...this.metaDown(st));
      this.metaText = parts.join(" · ") || (st.current || st.queued ? ""
        : t("Idle. New series are matched automatically after each scan."));
      const working = !!(st.current || st.queued);
      if (this.metaWorking && !working) refreshAttentionCount();  // done: Missing metadata shows what's left
      this.metaWorking = working;
      clearTimeout(this.metaTimer);  // one round of asking at a time, also when searchAgain() started one
      if (working) {
        dataChanged("series");
        this.timers.push(this.metaTimer = setTimeout(() => this.pollMeta(), 2000));
      }
    },
    // what can't be searched now: any source at all, or the ones picked for a search of their own (searchAgain);
    // or why a source didn't want to search, in its own words
    metaDown(st) {
      const name = (id) => this.providers.find((p) => p.id === id)?.name || id;
      return [st?.providers_down_until && t("Metadata sources not reachable; retrying at {time}", { time: fmtTime(st.providers_down_until) }),
        st?.put_off && t("{source} not reachable; searched again at {time}",
          { source: st.put_off.sources.map(name).join(", "), time: fmtTime(st.put_off.until) }),
        ...(st?.refused || [])].filter(Boolean);
    },
    /* ---- what's replaced in the folders' names before they're searched (the search_replace setting) ---- */
    nameRules: null,     // the lines as they're edited: [{find, replace, regex, id}]; null until the settings came
    nameTry: "", nameResult: "", nameError: "", namesSaving: false,
    namesPlain() { return (this.nameRules || []).filter((r) => r.find || r.replace).map(({ find, replace, regex }) => ({ find, replace, regex })); },
    get namesChanged() { return !!this.nameRules && JSON.stringify(this.namesPlain()) !== JSON.stringify(settings.search_replace || []); },
    showNames() { this.nameRules = (settings.search_replace || []).map((r) => ({ ...r, id: ++nameId })); },
    addName() {
      this.nameRules.push({ find: "", replace: "", regex: false, id: ++nameId });
      this.$nextTick(() => [...document.querySelectorAll(".name-rule")].at(-1)?.querySelector("input").focus());
    },
    // what the name typed in is searched as with these lines, saved or not
    async tryName() {
      const seq = ++nameSeq, name = this.nameTry.trim();
      this.nameError = "";
      if (!name) { this.nameResult = ""; return; }
      try {
        const rules = this.namesPlain().filter((r) => r.find);
        const r = await api("/api/metadata/search-name", { method: "POST", body: { name, rules } });
        if (seq === nameSeq) this.nameResult = r.year ? `${r.query} (${r.year})` : r.query;
      } catch (e) { if (seq === nameSeq) { this.nameResult = ""; this.nameError = e.message; } }
    },
    async saveNames() {
      if (this.namesSaving) return;
      this.namesSaving = true;
      const sent = JSON.stringify(this.nameRules);
      try {
        await api("/api/settings", { method: "PUT", body: { search_replace: this.namesPlain() } });
        await loadSettings();
        if (JSON.stringify(this.nameRules) === sent) this.showNames();  // not over what was typed meanwhile
        toast(t("Saved. Use Search again for the series that weren't found."), 6000);
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.namesSaving = false; }
    },
    // stop looking up metadata, e.g. when something was set wrong: what's still waiting isn't searched. A scan starts
    // it again while "Find metadata automatically" is on, so that can be turned off right there
    async stopMeta() {
      if (this.stoppingMeta) return;
      this.stoppingMeta = true;
      try {
        const { stopped } = await api("/api/metadata/stop", { method: "POST" });
        await this.pollMeta();
        const auto = this.st.auto_match === "true";
        toast([tn("Stopped, with {n} series still waiting.", "Stopped, with {n} series still waiting.", stopped),
          auto && t("The next scan searches the unmatched ones again.")].filter(Boolean).join(" "), auto ? 12000 : 5000, "",
        auto ? { label: t("Turn that off"), run: () => { this.st.auto_match = "false"; this.save("auto_match"); } } : null);
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.stoppingMeta = false; }
    },
    // search the sources again for the series without a match (#626), or the matched ones too, which keep their match
    // (Settings → Metadata, Missing metadata)
    async searchAgain() {
      if (this.searchingAgain) return;
      this.searchingAgain = true;
      this.searchNote = "";
      try {
        const picked = this.searchPicked;
        const library = this.searchLibraries.find((l) => String(l.id) === this.searchIn);
        const r = await api("/api/metadata/search-again",
          { method: "POST", body: { providers: picked.map((p) => p.id), library: library?.id ?? null, series: this.searchSeries } });
        const matchedToo = this.searchSeries !== "unmatched";
        await this.pollMeta();
        const byHand = r.by_hand && tn("{n} matched series was left out: the picked source can only be added to it by hand, in Fix match.",
          "{n} matched series were left out: the picked source can only be added to them by hand, in Fix match.", r.by_hand);
        if (!r.queued && !r.waiting) {  // no progress bar comes, so this stays by the button
          const why = byHand || (matchedToo ? t("There are no such series.")
            : t("No series is without a match. To search the matched ones too, pick them under Series."));
          this.searchNote = (library ? library.name + " · " : "") + t("No search was started.") + " " + why;
          return;
        }
        this.searchNote = byHand || "";
        toast([library?.name, r.queued && picked.length ? tn("Searching {source} for {n} series", "Searching {source} for {n} series", r.queued, { source: new Intl.ListFormat(LANG, { type: "conjunction" }).format(picked.map((p) => p.name)) })
          : r.queued ? tn("Searching again for {n} series", "Searching again for {n} series", r.queued)
          : matchedToo ? t("These series are waiting to be searched already")
            : t("Every series without a match is waiting to be searched already"),
        ...this.metaDown(this.$store.app.meta),
        ].filter(Boolean).join(" · "), 5000);
      } catch (e) { this.searchNote = e.message; toast(e.message, 6000, "error"); } finally { this.searchingAgain = false; }
    },
  };
}
