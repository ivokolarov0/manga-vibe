/* Libraries (built-in plugin, see __init__.py): Manga, Comics... The home screen's tabs pick one (or
   All); the library grid, filters and Continue reading follow it (shelf=<id> on their API calls,
   MangaVibe.setListScope). Needs attention has its own tabs (attention_tabs.html). The address of the library and of Continue says which one it is
   (#/library?shelf=3; #645). A library with a password asks for it first; the server then lets
   this browser in for a while (a cookie), until "Lock now" or a new tab. Uses window.MangaVibe (plugins.js). */
MangaVibe.onStart(() => {
  const MV = MangaVibe, ID = "libraries", API = "/api/plugins/libraries/api";
  const PICK_KEY = "shelf";  // localStorage: the library picked last, for an address that doesn't say one
  const saved = () => { try { return +localStorage.getItem(PICK_KEY) || 0; } catch { return 0; } };

  /* The pages that show one library, with it in the address: shelf=3, or shelf= for All. */
  const LISTS = ["library", "continue"];
  // the page the address is for, and its query. Not $store.app's: that's behind until the hashchange event
  function here() {
    const [path, query] = location.hash.slice(1).split("?");
    return { view: path.split("/")[1] || "", params: new URLSearchParams(query || "") };
  }
  // what the address says for a library; null: nothing, there's only one
  const inAddress = (id) => (store.showAll ? String(id || "") : null);
  // a page's address with this library in it, the rest of its query kept (another library starts at page 1)
  function addressOf(id, view, params) {
    const p = new URLSearchParams(params), shelf = inAddress(id);
    if (p.has("shelf") && p.get("shelf") !== shelf) p.delete("page");
    shelf === null ? p.delete("shelf") : p.set("shelf", shelf);
    const query = p.toString();
    return `#/${view}${query ? `?${query}` : ""}`;
  }

  /* A new tab starts with every library locked again ("until the tab closes"). sessionStorage lives
     as long as the tab, so a reload doesn't lock. */
  async function lockOnNewTab() {
    try {
      if (sessionStorage.getItem("tab")) return;
      sessionStorage.setItem("tab", "1");
    } catch { return; }
    // the server leaves the ones that stay unlocked until "Lock now" open
    await MV.api(`${API}/shelves/lock?new_tab=true`, { method: "POST" }).catch(() => {});
  }

  /* An unlocked library locks by itself after a while (#636). The page shows it then: its series go, and what was
     open asks for the password again instead of failing at the next click. The list says how long each has left
     (open_for); the time is looked at again when the page is back on screen, as timers stop while a device sleeps. */
  let until = 0, timer = null, looking = false;  // until: when the first one locks (Date.now()), 0: none does
  function watchTime() {
    const left = store.list.filter((s) => s.has_password && !s.locked && s.open_for != null).map((s) => s.open_for);
    until = left.length ? Date.now() + (Math.min(...left) + 1) * 1000 : 0;  // + 1: the server counts whole seconds
    waitUntil();
  }
  function waitUntil() {
    clearTimeout(timer);
    if (until) timer = setTimeout(timeUp, Math.max(0, until - Date.now()));
  }
  async function timeUp() {
    if (looking || !until) return;
    // a timer can end a moment before the clock says so
    if (Date.now() < until) return waitUntil();
    looking = true;
    const open = store.list.filter((s) => s.has_password && !s.locked).map((s) => s.id);
    const { view } = here(), link = location.hash, picked = store.picked;
    try {
      const moved = await store.load();
      const locked = store.list.filter((s) => s.locked && open.includes(s.id)).map((s) => s.id);
      if (!locked.length) return;  // unlocked again meanwhile, in another tab
      await store.listsFollow(moved);
      if (LISTS.includes(view)) {
        if (locked.includes(picked)) store.openUnlock(picked, () => { location.hash = link; });
      } else if (view !== "series" && MV.reader.where()) {  // a series page: load() did it (forgetLocked)
        const book = MV.reader.where().book;
        const refused = await MV.api(`/api/books/${book}`).then(() => false, (e) => e.status === 403);
        if (refused && MV.reader.where()?.book === book) MV.reader.refresh();
      }
    } catch {  // the server can't be reached now: a little later again
      until = Date.now() + 30000;
    } finally {
      looking = false;
      waitUntil();  // the next library's time may have run out while this one was dealt with
    }
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) timeUp(); });
  /* The app keeps the last series it showed, so Back to it is instant. Not one of a library that's locked now: on its
     page it's loaded again, which is refused and asks for the password ("denied"); elsewhere it's dropped. */
  function forgetLocked() {
    const series = MV.series, id = series?.s?.plugin_data?.libraries?.shelf?.id;
    if (!store.list.some((s) => s.id === id && s.locked)) return;
    if (here().view === "series") series.reload();
    else Object.assign(series, { s: null, books: [], bookcase: null, loadedFor: null });
  }

  Alpine.store("libraries", {
    // GET /shelves: [{ id, name, reader_mode, metadata_sources, metadata_order, plugins_off, has_password, locked, series, folders,
    //                  color, icon, look, open_for, unlock_minutes, hidden_from }]
    list: [],
    picked: saved(),         // the library the home screen shows: its id, or 0 for All
    unlock: { open: false, id: null, onDone: null },  // the password dialog
    moveOpen: false,         // the multi-select's Move dialog
    moveUrl: `${API}/move`,
    edit: { value: "0", orig: "0", info: null },  // the series Edit dialog's Library field ("0": its folder's)

    picture: { open: false, id: null, current: null, onPick: null },  // the dialog to pick a series' cover (#608)

    name(id) { return this.list.find((s) => s.id === id)?.name || ""; },
    // a library's colour (CSS): the owner's, else one by its place in the list
    autoColor(s) {
      const colors = ["var(--accent)", "#7c8cff", "#4cc38a", "#e879b9", "#f2b84b", "#38bdf8"];
      return colors[Math.max(0, this.list.findIndex((x) => x.id === s.id)) % colors.length];
    },
    color(s) { return s.color || this.autoColor(s); },
    openPicture(s, onPick) {
      this.picture = { open: true, id: s.id, current: s.look?.picture_series?.id ?? null, onPick };
    },
    /* metadata sources (rows with an id, in the general order) in the order this library tries them (#650): its
       own, metadata_order; the ones not in it stay in the general order, after those */
    sourcesInOrder(s, sources) {
      const own = s.metadata_order || [];
      const place = (p) => (own.includes(p.id) ? own.indexOf(p.id) : own.length);
      return [...sources].sort((a, b) => place(a) - place(b));
    },
    // what "Keep away from plugins" does (#636, plugins_off() in __init__.py): the installed ones, but not one that
    // shows reading stats, which has a switch of its own
    keptAway(s, plugin) {
      return s.hidden_from.includes("plugins") && !plugin.builtin && !plugin.places?.includes("stats");
    },
    isOff(s, plugin) { return s.plugins_off.includes(plugin.id) || this.keptAway(s, plugin); },
    // how long the password opens a library for, for its dialog
    lengthText(id) {
      return { 15: MV.t("It locks again after 15 minutes, with “Lock now” or in a new tab."),
        60: MV.t("It locks again after an hour, with “Lock now” or in a new tab."),
        720: MV.t("It locks again after 12 hours, with “Lock now” or in a new tab."),
        0: MV.t("It stays unlocked until “Lock now”.") }[this.list.find((s) => s.id === id)?.unlock_minutes] || "";
    },
    // a plugin's page: the libraries it's used in (#649)
    usedIn(plugin) {
      const on = this.list.filter((s) => !this.isOff(s, plugin));
      return on.length === this.list.length ? MV.t("All libraries")
        : on.map((s) => s.name).join(", ") || MV.t("No library");
    },
    get showAll() { return this.list.length > 1; },
    // one of several, and not locked: Needs attention can show it by itself (attention_tabs.html)
    isOpen(id) { return this.showAll && this.list.some((s) => s.id === id && !s.locked); },
    // unlocked libraries with a password: "Lock now" locks them again
    get anyOpen() { return this.list.some((s) => s.has_password && !s.locked); },

    /* Load the libraries, and keep the picked one if it can be shown: else the only library there is
       (with one library, "All" would be the same), else All. A locked one isn't kept. */
    async load() {
      const list = await MV.api(`${API}/shelves`);
      const wasOpen = this.list.some((s) => s.id === this.picked && !s.locked), was = this.picked;
      this.list = list;
      watchTime();
      forgetLocked();
      const open = this.list.filter((s) => !s.locked);
      let id = open.some((s) => s.id === this.picked) ? this.picked : 0;
      if (this.list.length === 1 && open.length === 1) id = open[0].id;
      this.set(id, false);  // the owner's own pick stays saved for when it's unlocked again
      // the one shown was locked just now ("Lock now"): out of the address, or that would ask for its password
      const { view, params } = here(), address = addressOf(id, view, params);
      if (!wasOpen || id === was || !LISTS.includes(view) || address === location.hash) return false;
      location.replace(address);
      return true;  // the app only knows at the hashchange event (changed)
    },
    set(id, remember = true) {
      if (remember) try { localStorage.setItem(PICK_KEY, String(id)); } catch {}
      this.picked = id;
      MV.setListScope(ID, { shelf: id || null });
    },
    // pick a library, once it's open (a locked one asks for its password first). On the library and Continue it
    // goes into their address, as a new history entry: Back returns to the one before
    pick(id) {
      if (this.list.find((s) => s.id === id)?.locked) return this.openUnlock(id, () => this.pick(id));
      this.set(id);
      const { view, params } = here();
      if (LISTS.includes(view)) location.hash = addressOf(id, view, params);
    },
    /* A library picked anywhere but the library and Continue (Home's tabs and cards, the sidebar on another
       page): show it in the Library. On the library and Continue, picking only switches what they show. */
    choose(id) {
      if (LISTS.includes(here().view)) return this.pick(id);
      if (this.list.find((s) => s.id === id)?.locked) return this.openUnlock(id, () => this.choose(id));
      this.set(id);
      location.hash = addressOf(id, "library");
    },
    // after unlocking, locking, adding or removing a library: everything shown may change
    async changed() { await this.listsFollow(await this.load().catch(() => false)); },
    async listsFollow(moved) {  // moved: load()'s answer
      // the lists would still ask for the library that was locked just now, and be refused
      if (moved) await new Promise((ok) => window.addEventListener("hashchange", ok, { once: true }));
      MV.listsChanged();
    },
    openUnlock(id, onDone) { this.unlock = { open: true, id, onDone }; },
    async add() {
      const name = await MV.prompt({ title: MV.t("New library"), label: MV.t("Name"), placeholder: MV.t("e.g. Comics"),
                                     confirm: MV.t("Add library") });
      if (!name?.trim()) return null;
      try {
        const r = await MV.api(`${API}/shelves`, { method: "POST", body: { name } });
        await this.load();
        MV.toast(MV.t("{name} added. Move series to it with Edit, or several at once: hold a card to select them. A whole folder: Settings → Library folders.",
                      { name: r.name }), 9000);
        return r;
      } catch (e) { MV.toast(e.message, 6000, "error"); return null; }
    },
    async addAndPick() {
      const r = await this.add();
      if (r) this.pick(r.id);
    },
    async lockNow() {
      await MV.api(`${API}/shelves/lock`, { method: "POST" }).catch(() => {});
      MV.toast(MV.t("Locked. The password is needed again."));
      await this.changed();
    },
    movedText(n, id) {
      return id ? MV.tn("Moved {n} series to {library}", "Moved {n} series to {library}", n, { library: this.name(id) })
        : MV.tn("Moved {n} series to their folders' libraries", "Moved {n} series to their folders' libraries", n);
    },
    // Settings → Library folders: the library a folder's series show in
    folderShelf(folderId) { return this.list.find((s) => s.folders.some((f) => f.id === folderId))?.id ?? null; },
    async setFolder(folder, v) {
      try {
        await MV.api(`${API}/folders/${folder.id}`, { method: "PUT", body: { shelf_id: +v } });
        MV.toast(MV.t("Its series show in {library} now", { library: this.name(+v) }));
      } catch (e) { MV.toast(e.message, 6000, "error"); }
      await this.changed();
    },
    // with accounts: which libraries each account sees ({ "<id>": [shelf ids] }; missing: all). Admins only.
    access: {},
    async loadAccess() {
      if (Alpine.store("app").admin) this.access = await MV.api(`${API}/access`).catch(() => this.access);
    },
    sees(accountId, shelfId) {
      const ids = this.access[String(accountId)];
      return !ids || ids.includes(shelfId);
    },
    async setSees(account, shelfId, on) {
      const all = this.list.map((s) => s.id);
      const now = new Set(this.access[String(account.id)] || all);
      on ? now.add(shelfId) : now.delete(shelfId);
      const shelves = all.every((id) => now.has(id)) ? null : [...now];  // all ticked: no limit
      try {
        await MV.api(`${API}/access/${account.id}`, { method: "PUT", body: { shelves } });
        MV.toast(on ? MV.t("{account} sees {library} now", { account: account.name, library: this.name(shelfId) })
          : MV.t("{account} doesn't see {library} now", { account: account.name, library: this.name(shelfId) }));
      } catch (e) { MV.toast(e.message, 6000, "error"); }
      await this.loadAccess();
    },
    // the series Edit dialog's choices: [value, label]; "0" follows the folder
    get editOptions() {
      const own = this.edit.info?.folder_shelf?.name;
      return [["0", own ? MV.t("Like its folder: {library}", { library: own }) : MV.t("Like its folder")],
        ...this.list.map((x) => [String(x.id), x.name + (x.locked ? " 🔒" : "")])];
    },
  });
  const store = Alpine.store("libraries");

  // for an assistant or voice control (the Remote control plugin, Plugin API 13): the home screen's tabs
  MV.screenCommand?.(ID, "list", {
    description: "The libraries (Manga, Comics...) this screen can show, which one it shows, and which are locked",
  }, async () => {
    await store.load();
    return { showing: store.picked ? store.name(store.picked) : "All",
      libraries: store.list.map((s) => ({ id: s.id, name: s.name, locked: s.locked, series: s.series })),
      hint: "library_search takes more: {shelf: <id>} for one library" };
  });
  MV.screenCommand?.(ID, "pick", {
    description: "Show one library on the home screen (its name or id; All for every library). A locked one "
      + "asks for its password on the screen",
    params: { library: { type: "string" } }, required: ["library"],
  }, async ({ library }) => {
    await store.load();
    const want = String(library ?? "").trim().toLowerCase();
    if (want === "all" || want === "0") { store.pick(0); return { showing: "All" }; }
    const s = store.list.find((x) => String(x.id) === want || x.name.toLowerCase() === want)
      || store.list.find((x) => x.name.toLowerCase().includes(want));
    if (!s) throw new Error(`No library "${library}": ${store.list.map((x) => x.name).join(", ")}`);
    store.pick(s.id);
    return s.locked ? { asking_for_password: s.name } : { showing: s.name };
  });

  /* the password dialog of a locked library (store.openUnlock) */
  Alpine.data("libraryUnlock", () => ({
    password: "", error: "", busy: false,
    get name() { return store.name(store.unlock.id) || MV.t("This library"); },
    init() {
      this.$watch("$store.libraries.unlock.open", (open) => {
        if (!open) return;
        Object.assign(this, { password: "", error: "", busy: false });
        this.$nextTick(() => this.$refs.pw?.focus());
      });
    },
    close() { store.unlock.open = false; },
    async submit() {
      if (this.busy || !this.password) return;
      const u = store.unlock;
      this.busy = true;
      this.error = "";
      try {
        await MV.api(`${API}/shelves/${u.id}/unlock`, { method: "POST", body: { password: this.password } });
        this.close();
        // known here already: if the list can't be loaded now, onDone mustn't ask for the password again
        const opened = store.list.find((s) => s.id === u.id);
        if (opened) opened.locked = false;
        await store.changed();
        u.onDone?.();
      } catch (e) {
        this.error = e.message;
        this.password = "";
      } finally { this.busy = false; }
    },
  }));

  /* the series whose cover a library shows on Home (store.openPicture, #608) */
  Alpine.data("libraryPicture", () => ({
    q: "", items: null, total: 0, failed: "", seq: 0,
    get name() { return store.name(store.picture.id); },
    init() {
      this.$watch("$store.libraries.picture.open", (open) => {
        if (!open) return;
        Object.assign(this, { q: "", items: null, total: 0 });
        this.load();
      });
    },
    close() { store.picture.open = false; },
    async load() {
      const seq = ++this.seq;  // only the newest search's answer shows
      this.failed = "";
      const p = new URLSearchParams({ shelf: store.picture.id, limit: 60, sort: "title" });
      if (this.q.trim()) p.set("q", this.q.trim());
      try {
        const r = await MV.api(`/api/series?${p}`);
        if (seq === this.seq) Object.assign(this, { items: r.items, total: r.total });
      } catch (e) {
        if (seq === this.seq) Object.assign(this, { items: null, failed: e.message });
      }
    },
    pick(s) {
      this.close();
      store.picture.onPick?.(s.id);
    },
  }));

  /* Settings → Libraries */
  let saving = Promise.resolve();  // one change after the other, so the last one picked is the one kept
  let cardsAsked = {};  // library id -> its newest request for a card's picture; an older one's answer is dropped
  Alpine.data("librarySettings", () => ({
    get store() { return store; },
    pw: null,  // the password form of one library: { id, current, password, again }
    // how a library looks (#608)
    cards: {},   // library id -> the picture on its card on Home, for the preview
    uploading: {},  // library id -> true while a picture is being uploaded for it
    // where the browser's colour field starts while the colour is automatic: not a colour anyone is likely to want,
    // because a field closed with the colour it started at says nothing (no change event)
    noColor: "#7f8081",
    colors: [["#e5484d", MV.t("Red")], ["#f0883e", MV.t("Orange")], ["#f2c037", MV.t("Yellow")], ["#3fb868", MV.t("Green")],
      ["#14b8b0", MV.t("Teal")], ["#4f8cff", MV.t("Blue")], ["#a673f1", MV.t("Purple")], ["#ec5fa3", MV.t("Pink")]],
    // look.ICONS
    icons: [["books", MV.t("Books")], ["book-open", MV.t("Open book")], ["bookmark", MV.t("Bookmark")], ["star", MV.t("Star")],
      ["heart", MV.t("Heart")], ["smile", MV.t("Smile")], ["bolt", MV.t("Lightning")], ["moon", MV.t("Moon")],
      ["globe", MV.t("Globe")], ["palette", MV.t("Palette")], ["image", MV.t("Picture")], ["phone", MV.t("Phone")],
      ["users", MV.t("People")], ["shield", MV.t("Shield")]],
    init() {
      // the page opens, or its libraries change (one unlocked, added): a card's picture only where there's none yet.
      // Asked for again the next time the page opens
      Alpine.effect(() => {
        if (this.section !== "shelves") {
          cardsAsked = {};
          this.cards = {};
        } else for (const s of store.list) if (s.look && !cardsAsked[s.id]) this.loadCard(s.id);
      });
    },
    async loadCard(id) {
      if (this.section !== "shelves") return;  // left meanwhile: asked for when the page opens again
      const mine = cardsAsked[id] = {};
      const r = await MV.api(`${API}/shelves/${id}/card`).catch(() => null);
      if (r && cardsAsked[id] === mine) this.cards = { ...this.cards, [id]: r.image };
    },
    // not saved: the field goes back to what is, so the same colour can be picked again
    async pickColor(s, field) {
      if (!await this.patch(s, { color: field.value })) field.value = s.color || this.noColor;
    },
    ownColor(s) { return !!s.color && !this.colors.some(([c]) => c === s.color); },
    // its picture changed: the preview, and Home the next time it shows
    async pictureChanged(s) {
      await this.loadCard(s.id);
      MV.listsChanged();
    },
    async pickRandom(s) { if (await this.patch(s, { picture: "random" })) await this.pictureChanged(s); },
    pickSeries(s) {
      store.openPicture(s, async (id) => {
        if (await this.patch(s, { picture: "series", picture_series: id })) await this.pictureChanged(s);
      });
    },
    // the one uploaded before, else a new one
    async pickOwn(s, el) {
      if (!s.look.own) return this.pickFile(el);
      if (await this.patch(s, { picture: "own" })) await this.pictureChanged(s);
    },
    pickFile(el) { el.closest(".look-control").querySelector('input[type="file"]').click(); },
    async upload(s, file) {
      if (!file) return;
      if (file.size > 10 * 1024 * 1024) return MV.toast(MV.t("The image is larger than 10 MB"), 7000, "error");
      const body = new FormData();
      body.append("file", file);
      this.uploading[s.id] = true;
      const saved = await this.send(() => MV.api(`${API}/shelves/${s.id}/picture`, { method: "POST", body }));
      this.uploading[s.id] = false;
      if (saved) await this.pictureChanged(s);
    },
    patch(s, body, msg) {
      return this.send(() => MV.api(`${API}/shelves/${s.id}`, { method: "PATCH", body }), msg);
    },
    async setBookView(s, field) {
      if (await this.patch(s, { book_view: field.value })) MV.changed("series");  // the one shown last loads again
      else field.value = s.book_view || "default";
    },
    /* the metadata sources its series are searched in: metadata_sources, null for all of them. `providers` is
       Settings' own list, in the general order; a library can have its own, metadata_order (null: the general) */
    get sources() { return this.providers.filter((p) => p.enabled); },
    sourcesOf(s) { return store.sourcesInOrder(s, this.sources); },
    usedSources(s) { return this.sourcesOf(s).filter((p) => this.usesSource(s, p.id)); },
    usesSource(s, id) { return !s.metadata_sources || s.metadata_sources.includes(id); },
    sourcesHint(s) {
      if (!s.metadata_sources) return MV.t("Where its series are looked up. All are ticked, so new sources are used too.");
      return this.sources.some((p) => this.usesSource(s, p.id)) ? MV.t("Its series are only looked up in the ticked ones")
        : MV.t("None: its series aren't looked up. Fix match still takes a link.");
    },
    async setSource(s, id, on) {
      const saved = await this.send(() => {
        const now = store.list.find((x) => x.id === s.id) || s;  // with the ticks saved just before this one
        // the ones switched off now count too: a picked one stays picked, and one that was left out isn't
        // brought back by "all"
        const every = this.providers.map((p) => p.id);
        const picked = new Set(now.metadata_sources || every);
        on ? picked.add(id) : picked.delete(id);
        const metadata_sources = every.every((x) => picked.has(x)) ? "all" : [...picked];
        return MV.api(`${API}/shelves/${s.id}`, { method: "PATCH", body: { metadata_sources } });
      });
      if (!saved) return;
      // Needs attention's count: without any source its series leave it. And the series page says where it's looked up
      MV.listsChanged();
    },
    /* move a ticked source past the ticked one before (-1) or after (1) it; the server keeps the others' places.
       Worked out when its turn comes, from what's saved by then, so quick clicks don't undo each other */
    async moveSource(s, p, by, button) {
      let msg = "";
      const saved = await this.send(async () => {
        const now = store.list.find((x) => x.id === s.id) || s;
        const ids = this.usedSources(now).map((x) => x.id), i = ids.indexOf(p.id), j = i + by;
        if (i < 0 || j < 0 || j >= ids.length) return;
        ids.splice(i, 1);
        ids.splice(j, 0, p.id);
        await MV.api(`${API}/shelves/${s.id}`, { method: "PATCH", body: { metadata_order: ids } });
        msg = j === 0 ? MV.t("{source} is the main source of {library} now", { source: p.name, library: now.name })
          : MV.t("Moved: {source} is number {n} now", { source: p.name, n: MV.fmtNum(j + 1) });
      }, () => msg);
      if (saved && msg) MV.changed("settings");  // the series page has its sources in this order
      // its row may have been moved in the page, which takes the focus from the button
      this.$nextTick(() => { if (document.activeElement === document.body) button.focus(); });
    },
    async useGeneralOrder(s, button) {
      if (!await this.patch(s, { metadata_order: "general" })) return;
      MV.changed("settings");
      // the button goes away with the order: the first source has the focus then
      this.$nextTick(() => button.closest(".lib-option").querySelector(".source-row input")?.focus());
    },
    /* the plugins that can be off for a library (#649): the running ones with something about a series. Which are
       off is kept (plugins_off), so one installed later is on */
    pluginsOpen: null,  // the library whose list of them is open
    get limitable() {
      return this.plugins.filter((p) => p.per_library && p.enabled && !p.blocked)
        .sort((a, b) => a.name.localeCompare(b.name, MV.lang));
    },
    pluginsHint(s) {
      const off = this.limitable.filter((p) => store.isOff(s, p)).map((p) => p.name);
      if (s.hidden_from.includes("plugins")) {
        return off.length ? MV.t("Off here: {plugins}. “Keep away from plugins” below keeps the installed ones off.", { plugins: off.join(", ") })
          : MV.t("“Keep away from plugins” below keeps the ones you install off");
      }
      return off.length ? MV.t("Off here: {plugins}", { plugins: off.join(", ") })
        : MV.t("All of them are on, also ones you install later");
    },
    async setPlugin(s, p, field) {
      const on = field.checked;
      const saved = await this.send(() => {
        const now = store.list.find((x) => x.id === s.id) || s;  // with the switch flipped just before this one
        const off = new Set(now.plugins_off);
        on ? off.delete(p.id) : off.add(p.id);
        return MV.api(`${API}/shelves/${s.id}`, { method: "PATCH", body: { plugins_off: [...off] } });
      }, on ? MV.t("{plugin} is on for {library} now", { plugin: p.name, library: s.name })
        : MV.t("{plugin} is off for {library} now. What it saved is kept.", { plugin: p.name, library: s.name }));
      if (!saved) { field.checked = !on; return; }
      MV.listsChanged();  // its badges on the cards, its rows on Home, its parts of a series page
    },
    /* a library with a password: where its series stay out of while it's unlocked (hidden_from), and how long it is
       (#636) */
    hiding: [
      ["continue", MV.t("Hide from Continue reading"), MV.t("Its books never show in Continue reading, on its page or on Home")],
      ["home", MV.t("Hide from Home and All"), MV.t("Its series show only when you open the library itself: not in Home's other rows, in All or in a search across libraries")],
      ["stats", MV.t("Hide from reading stats"), MV.t("Its series, time and pages aren't in the stats. Reading is still saved, so switching this off brings them back.")],
      ["plugins", MV.t("Keep away from plugins"), MV.t("The plugins you installed don't get its series, for example to sync or recommend them. To keep only some away, switch this off and pick them under Plugins. Metadata sources (picked above) and plugins about the whole app aren't kept away, and one that isn't made for this may still use the library.")],
    ],
    // Reading stats is on, but from before it could leave a library out
    get oldStats() {
      return this.plugins.some((p) => p.id === "reading-stats" && p.enabled && !p.places?.includes("stats"));
    },
    async setHidden(s, key, field) {
      const on = field.checked;
      const saved = await this.send(() => {
        const now = store.list.find((x) => x.id === s.id) || s;  // with the switch flipped just before this one
        const hidden = new Set(now.hidden_from);
        on ? hidden.add(key) : hidden.delete(key);
        return MV.api(`${API}/shelves/${s.id}`, { method: "PATCH", body: { hidden_from: [...hidden] } });
      });
      if (!saved) { field.checked = !on; return; }
      MV.listsChanged();  // also the plugins' parts of a series page
    },
    async setLength(s, field) {
      if (!await this.patch(s, { unlock_minutes: +field.value })) field.value = String(s.unlock_minutes);
    },
    // whether it was saved. `msg`: what to say then, or a function that gives it ("": nothing)
    send(ask, msg = MV.t("Saved")) {
      saving = saving.then(async () => {
        let ok = true;
        try {
          await ask();
          const text = typeof msg === "function" ? msg() : msg;
          if (text) MV.toast(text);
        } catch (e) {
          ok = false;
          MV.toast(e.message, 6000, "error");
        }
        await store.load().catch(() => {});
        return ok;
      });
      return saving;
    },
    rename(s, v) {
      v = v.trim();
      if (v && v !== s.name) this.patch(s, { name: v }, MV.t("Renamed to {name}", { name: v }));
    },
    async remove(s) {
      if (s.locked) return store.openUnlock(s.id, () => this.remove(store.list.find((x) => x.id === s.id)));
      if (store.list.length < 2) return MV.toast(MV.t("This is the only library. Add another one first."), 5000);
      if (!await MV.confirm({ title: MV.t("Delete the library “{name}”?", { name: s.name }), danger: true,
          confirm: MV.t("Delete library"),
          text: MV.t("No series or files are deleted: its folders and the series moved to it show in another library.") })) return;
      try {
        const r = await MV.api(`${API}/shelves/${s.id}`, { method: "DELETE" });
        MV.toast(MV.t("Deleted. Its series are in {library} now.", { library: r.moved_to.name }), 5000);
        await store.changed();
      } catch (e) { MV.toast(e.message, 6000, "error"); }
    },
    openPassword(s) { this.pw = { id: s.id, current: "", password: "", again: "" }; },
    async savePassword(s, remove = false) {
      const f = this.pw;
      if (!remove && !f.password) return MV.toast(MV.t("Type the new password"));
      if (!remove && f.password !== f.again) return MV.toast(MV.t("The two new passwords are different"));
      try {
        await MV.api(`${API}/shelves/${s.id}/password`, { method: "PUT",
          body: { current: f.current, password: remove ? "" : f.password } });
        this.pw = null;
        const first = !remove && !s.has_password;
        MV.toast(remove ? MV.t("Password removed. The library shows everywhere again.")
          : first ? MV.t("Password saved. This browser stays unlocked for now; below the password you can pick where the library stays hidden.")
            : MV.t("Password saved. This browser stays unlocked for now."), 6000);
        await store.changed();  // also the plugins' parts of a series page
      } catch (e) { MV.toast(e.message, 6000, "error"); }
    },
    async lock(s) {
      await MV.api(`${API}/shelves/${s.id}/lock`, { method: "POST" }).catch(() => {});
      MV.toast(MV.t("{library} is locked", { library: s.name }));
      await store.changed();
    },
    folders(s) { return s.folders.map((f) => f.root_path).join(", ") || MV.t("No folders: only series moved here by hand"); },
  }));

  /* Show the library the address says (#645): a tab picked, Back, a link, "See all" of a row on Home (#605). One
     that's gone, or not shared with this account, is All. An address that says none gets the one picked last put in
     (no history entry of its own), so Back to it later still means that one. */
  function followAddress() {
    const { view, params } = here();
    if (!LISTS.includes(view) || !store.list.length) return;  // [] too while the plugin is off
    const asked = params.get("shelf");
    if (asked !== null) {
      const id = +asked || 0, found = store.list.find((s) => s.id === id);
      if (found?.locked) {  // what's shown stays, in the address too, until the password is right
        const link = location.hash, shown = addressOf(store.picked, view, params);
        // the link takes that address' place again; gone elsewhere meanwhile (Back), it's a new entry
        store.openUnlock(id, () => {
          if (location.hash === shown) location.replace(link);
          else location.hash = link;
        });
      } else if (found || store.showAll) {
        const shown = found ? id : 0;
        // a dead link isn't a pick to remember
        if (shown !== store.picked) store.set(shown, !!found || ["", "0"].includes(asked));
      }
    }
    if (params.get("shelf") !== inAddress(store.picked)) location.replace(addressOf(store.picked, view, params));
  }
  // whenever the address or the list of libraries changes: in a new tab either can come first
  Alpine.effect(() => {
    const app = Alpine.store("app");
    if (LISTS.includes(app.view) && app.params && store.list.length) queueMicrotask(followAddress);
  });
  /* Needs attention shows one library and the counts just loaded don't have it: nothing to fix there, or it was locked
     meanwhile (in another tab, or after its hours). The list of libraries says which; a locked one then makes way for
     All (attention_tabs.html). In a microtask, so only new counts or another address run this again */
  Alpine.effect(() => {
    const { view, sub, params, att } = Alpine.store("app");
    if (view === "settings" && sub === "attention" && params.part && att?.parts_by === ID && !att.parts[params.part]) {
      queueMicrotask(() => store.load().catch(() => {}));
    }
  });
  // the menu's Library and Continue (and other links to just the page) with the library in them at once: pressed
  // on that page they'd else add the same address again, and Back would seem to do nothing
  document.addEventListener("click", (e) => {
    if (e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || !store.list.length) return;
    const view = LISTS.find((v) => e.target.closest?.("a[href]")?.getAttribute("href") === `#/${v}`);
    if (!view) return;
    e.preventDefault();
    location.hash = addressOf(store.picked, view);
  });

  /* ---- what the app asks (MangaVibe.on): only while the plugin is on ---- */
  MV.on(ID, "start", async () => {
    await lockOnNewTab();
    MV.settingsPage(ID, "shelves", MV.t("Libraries"), "books", 0, { category: "library" });
    await store.load().catch(() => {});
  });
  MV.on(ID, "stop", () => {
    Object.assign(store, { list: [], moveOpen: false });
    store.unlock.open = store.picture.open = false;
  });
  // the series counts; with accounts, who sees which
  MV.on(ID, "settings-open", () => Promise.all([store.load().catch(() => {}), store.loadAccess()]));
  MV.on(ID, "folders-changed", () => store.changed());  // a folder gets its library, or its library goes
  // a locked library's series, book or page: ask for the password, then try again
  MV.on(ID, "denied", (detail, retry) => {
    if (!detail?.shelf) return null;
    store.openUnlock(detail.shelf, retry);
    return true;
  });
  // the series page: which library it shows in, once there is more than one
  MV.on(ID, "series-info", (s) => {
    const info = s.plugin_data?.libraries;
    if (!info?.shelf || store.list.length < 2) return null;
    return [[MV.t("Library"), info.shelf.name
      + (info.shelf_override ? " " + MV.t("(moved here; its folder's is {library})", { library: info.folder_shelf?.name || MV.t("gone") }) : "")]];
  });
  // Home's Libraries row (#291): a library's card shows that library in the Library (a locked one asks first)
  MV.on(ID, "home-tile", (item) => {
    store.choose(+item.id);
    return true;
  });
  // the library page with nothing to show: say why
  MV.on(ID, "empty-library", () => {
    const list = store.list;
    // every library is locked (e.g. the only one has a password): nothing can be shown until one is opened
    if (list.length && list.every((s) => s.locked)) {
      return list.length === 1 ? MV.t("{library} is locked. Tap its tab above to unlock it.", { library: list[0].name })
        : MV.t("Every library is locked. Tap a tab above to unlock it.");
    }
    if (store.picked && list.length > 1) {
      return MV.t("Nothing in {library} yet. Move series here with Edit, or select several (hold a card) and use ⋯ → Move to library. A whole folder: Settings → Library folders.",
                  { library: store.name(store.picked) });
    }
    return null;
  });
  // Continue reading of a library that stays out of it (#636)
  MV.on(ID, "empty-continue", () => {
    const s = store.list.find((x) => x.id === store.picked);
    return s?.hidden_from.includes("continue")
      ? MV.t("{library} stays out of Continue reading (Settings → Libraries)", { library: s.name }) : null;
  });
  // the series Edit dialog's Library field
  MV.on(ID, "edit-open", (s) => {
    const info = s.plugin_data?.libraries || null;
    const value = String(info?.shelf_override ? info.shelf?.id || 0 : 0);
    store.edit = { value, orig: value, info };
  });
  MV.on(ID, "edit-changed", () => store.edit.value !== store.edit.orig);
  MV.on(ID, "edit-save", async (s) => {
    if (store.edit.value === store.edit.orig) return null;
    const id = +store.edit.value;
    // not metadata: which library it shows in (survives rescans and refreshes)
    await MV.api(`${API}/series/${s.id}`, { method: "PUT", body: { shelf_id: id } });
    await store.load().catch(() => {});  // the series counts
    const target = store.list.find((x) => x.id === id);
    if (target?.locked) return { leave: true, message: MV.t("Saved. It's in {library} now, which is locked.", { library: target.name }) };
    return { message: target ? MV.t("Saved. It shows in {library} now.", { library: target.name })
      : MV.t("Saved. It shows in its folder's library now.") };
  });
});
