/* Offline reading (built-in plugin, see __init__.py). $store.offline: what's saved on this device (IndexedDB
   "mv-offline-books", the pictures in the "mv-offline" cache that the service worker answers from), saving
   and removing, the series page's Save for offline dialog (save_dialog.html) and Settings → Downloads
   (settings.html). Uses window.MangaVibe (plugins.js); the words: MV.t() (#263). */
MangaVibe.onStart(() => {
  const MV = MangaVibe, ID = "offline-reading", SW = "/api/plugins/offline-reading/api/sw.js";
  const CACHE = "mv-offline";
  const WIDTHS = [720, 1080, 1440, 1800, 2160, 2880];  // the reader's page widths (image_reader.js)
  const AT_ONCE = 3;  // pages downloaded at the same time
  const supported = "serviceWorker" in navigator && window.isSecureContext && "caches" in window && "indexedDB" in window;

  /* ---- the saved books' list: IndexedDB ---- */
  function idb() {
    return new Promise((done, fail) => {
      const open = indexedDB.open("mv-offline-books", 1);
      open.onupgradeneeded = () => open.result.createObjectStore("books", { keyPath: "id" });
      open.onsuccess = () => done(open.result);
      open.onerror = () => fail(open.error);
    });
  }
  async function tx(mode, fn) {
    const d = await idb();
    return new Promise((done, fail) => {
      const tx = d.transaction("books", mode), req = fn(tx.objectStore("books"));
      tx.oncomplete = () => done(req?.result);
      tx.onerror = () => fail(tx.error);
    });
  }

  // the width a page is saved at: the reader's for this screen (a two-page spread shares it: still sharp)
  const width = () => WIDTHS.find((w) => w >= innerWidth * (devicePixelRatio || 1)) || WIDTHS[WIDTHS.length - 1];
  /* who is reading: from the settings (online, or the service worker's copy); null when not known (offline
     with no copy yet), then nothing is filtered or removed by account */
  let meId;
  async function whoAmI() {
    if (meId == null) meId = await MV.api("/api/settings").then((s) => s.me?.id ?? null).catch(() => null);
    return meId;
  }
  /* what the app needs to start offline, kept with the first saved book. The service worker keeps it as it's
     loaded, but this page's own scripts and styles were loaded before it was there if this is the first
     visit (#536). Under the addresses sw.js looks for: the path alone; what it has already stays. Without
     the page, its scripts and styles and the settings nothing opens, so the book isn't saved; the rest (what
     else this page loaded: fonts, a plugin switched off since) is kept if it's there */
  async function keepApp() {
    const cache = await caches.open("mv-shell");
    const keep = async (url, needed) => {
      const u = new URL(url, location.origin);
      if (u.origin !== location.origin || await cache.match(u.pathname)) return;
      const r = await fetch(u).catch(() => null);
      if (r?.ok) await cache.put(u.pathname, r);
      else if (needed) throw new Error(MV.t("The book couldn't be saved"));
    };
    await keep("/", true);
    const page = new DOMParser().parseFromString(await (await cache.match("/")).text(), "text/html");
    const needed = [...page.querySelectorAll('script[src], link[rel="stylesheet"][href]')]
      .map((el) => el.getAttribute("src") || el.getAttribute("href"));
    const loaded = performance.getEntriesByType("resource").map((r) => r.name)
      .filter((name) => ["/static/", "/plugins/", "/branding/"].some((p) => new URL(name).pathname.startsWith(p)));
    await Promise.all(["/api/settings", "/api/library/schema", ...needed].map((url) => keep(url, true)));
    await Promise.all(["/custom.css", "/manifest.json", ...loaded].map((url) => keep(url, false)));
  }
  const store = {
    supported, books: [], saving: {}, usage: null, quota: null, auto: 0,
    dialog: { open: false, series: null, books: [], mode: "next", count: 3 },

    async load() {
      if (!supported) return;
      const user = await whoAmI();
      this.books = ((await tx("readonly", (s) => s.getAll()).catch(() => [])) || [])
        .filter((b) => user == null || b.user === user).sort((a, b) => (a.series_title + a.sort).localeCompare(b.series_title + b.sort));
      try {
        const e = await navigator.storage.estimate();
        Object.assign(this, { usage: e.usage, quota: e.quota });
      } catch {}
    },
    saved(id) { return this.books.some((b) => b.id === id); },

    // save one book: its details, cover and every page (at this screen's width); true when it worked
    async save(id) {
      if (!supported || this.saving[id] !== undefined || this.saved(id)) return false;
      this.saving = { ...this.saving, [id]: 0 };
      const user = await whoAmI();
      try {
        if (user == null) throw new Error(MV.t("The book couldn't be saved"));
        if (navigator.storage?.persist) navigator.storage.persist().catch(() => {});  // not cleared to make room
        const cache = await caches.open(CACHE);
        const r = await fetch(`/api/books/${id}`);
        if (!r.ok) throw new Error(MV.t("The book couldn't be loaded"));
        const book = await r.json();
        // without `after` and `continue`, where Continue goes (#643, #644): by the time it's read that's old
        await cache.put(`/api/books/${id}`, new Response(JSON.stringify({ ...book, after: undefined, continue: undefined }),
          { headers: { "Content-Type": "application/json" } }));
        const thumb = await fetch(book.thumbnail);
        if (thumb.ok) await cache.put(`/api/books/${id}/thumbnail`, thumb);
        const w = width();
        // each page under its address with the book's version: the service worker answers the reader from it
        let bytes = 0, done = 0, next = 0, failed = null;
        const one = async () => {
          while (next < book.page_count && !failed) {
            const n = next++;
            const p = await fetch(`/api/books/${id}/pages/${n}?v=${book.version}&w=${w}`);
            if (!p.ok) throw new Error(MV.t("Page {n} couldn't be saved", { n: n + 1 }));
            bytes += +(p.headers.get("content-length") || 0) || (await p.clone().blob()).size;
            if (failed) return;  // another download failed: this book is being removed
            await cache.put(`/api/books/${id}/pages/${n}?v=${book.version}`, p);
            done++;
            this.saving = { ...this.saving, [id]: done / book.page_count };
          }
        };
        // the first error stops the others; all have finished before the saved pages are removed
        const runs = await Promise.allSettled(Array.from({ length: AT_ONCE }, () => one().catch((e) => {
          failed = failed || e;
          throw e;
        })));
        if (failed || runs.some((r) => r.status === "rejected")) throw failed;
        await keepApp();
        await tx("readwrite", (s) => s.put({ id, user, series_id: book.series_id, series_title: book.series_title,
          label: book.label, pages: book.page_count, version: book.version, bytes, width: w, saved_at: Date.now(),
          sort: String(book.sort_index ?? id).padStart(8, "0") }));
        return true;
      } catch (e) {
        await this.drop(id);
        MV.toast(e?.message || MV.t("The book couldn't be saved"), 6000, "error");
        return false;
      } finally {
        const s = { ...this.saving };
        delete s[id];
        this.saving = s;
        await this.load();
      }
    },
    async saveMany(ids) {
      let n = 0;
      for (const id of ids) n += (await this.save(id)) ? 1 : 0;  // one book at a time: pages already go three at once
      if (n) MV.toast(MV.tn("{n} book saved for offline", "{n} books saved for offline", n, { n: MV.fmtNum(n) }));
    },
    async drop(id) {
      const cache = await caches.open(CACHE);
      for (const key of await cache.keys()) {
        const path = new URL(key.url).pathname;
        if (path === `/api/books/${id}` || path.startsWith(`/api/books/${id}/`)) await cache.delete(key);
      }
      await tx("readwrite", (s) => s.delete(id)).catch(() => {});
    },
    async remove(id) {
      await this.drop(id);
      await this.load();
    },
    async removeAll() {
      const ok = await MV.confirm({ title: MV.t("Remove every saved book?"), text: MV.t("They stay on the server; only this device's copies go."),
        confirm: MV.t("Remove all"), danger: true });
      if (!ok) return;
      for (const b of this.books) await this.drop(b.id);
      await this.load();
    },

    // the series page's dialog: the next unread books, or all of them
    async openDialog(s) {
      const books = await MV.api(`/api/series/${s.id}/books`);
      Object.assign(this.dialog, { open: true, series: s, books: books.filter((b) => !b.error), mode: "next" });
    },
    get dialogIds() {
      const all = this.dialog.books;
      if (this.dialog.mode === "all") return all.map((b) => b.id);
      return all.filter((b) => !b.completed).slice(0, this.dialog.count).map((b) => b.id);
    },
    async saveDialog() {
      const ids = this.dialogIds.filter((id) => !this.saved(id));
      this.dialog.open = false;
      await this.saveMany(ids);
    },

    // keep the next unread books of the series you're reading saved (this device's setting)
    setAuto(n) {
      this.auto = n;
      try { localStorage.setItem("offline-auto", String(n)); } catch {}
      if (n) this.keepUp();
    },
    async keepUp() {
      if (!this.auto || away) return;
      const series = (await MV.api("/api/continue-reading").catch(() => []))
        .filter((s) => MV.worksOn(ID, s)).slice(0, 10);  // not the libraries it's off for (#649)
      const ids = [];
      for (const s of series) {
        const books = await MV.api(`/api/series/${s.id}/books`).catch(() => []);
        ids.push(...books.filter((b) => !b.completed && !b.error).slice(0, this.auto).map((b) => b.id));
      }
      const todo = ids.filter((id) => !this.saved(id));
      if (todo.length) await this.saveMany(todo);
    },

    // online again: other accounts' books, and ones this account can't read any more, go; a book whose
    // file changed (a new version) is saved again
    async check() {
      if (checking) return;
      checking = true;
      try { await this.checkSaved(); } finally { checking = false; }
    },
    async checkSaved() {
      const user = await whoAmI();
      if (user == null) return;
      const all = (await tx("readonly", (s) => s.getAll()).catch(() => [])) || [];
      const again = [];
      for (const b of all) {
        if (b.user !== user) { await this.drop(b.id); continue; }
        try {
          const r = await fetch(`/api/books/${b.id}`, { cache: "no-store" });
          if (r.status === 403 || r.status === 404) {
            // locked, not for this account, gone; not a proxy's 404 for a server that has just gone down
            if (!(await there())) return;
            await this.drop(b.id);
          } else if (r.ok) {
            const book = await r.json();
            // in a library this is off for (#649) the copy stays as it is, until it's on again
            if (book.version !== b.version && MV.worksOn(ID, book)) {
              await this.drop(b.id);
              again.push(b.id);
            }
          }
        } catch { return; }  // offline after all
      }
      await this.load();
      for (const id of again) await this.save(id);
    },
  };
  Alpine.store("offline", store);
  const S = () => Alpine.store("offline");
  try { store.auto = +localStorage.getItem("offline-auto") || 0; } catch {}

  /* the service worker: on while the plugin is on */
  async function startWorker() {
    if (!supported) return;
    try {
      await navigator.serviceWorker.register(SW, { scope: "/" });
    } catch (e) {
      console.warn("Offline reading: the service worker didn't start", e);
    }
  }
  // the service worker hears who is reading here (it keeps reading done offline per account), and when
  // to send this account's reading done offline; it answers {flushed: n}
  const worker = async () => supported ? (await navigator.serviceWorker.ready).active : null;
  const tell = async () => {
    const user = await whoAmI();
    if (user != null) (await worker())?.postMessage({ user });
  };
  const flush = async () => {
    const user = await whoAmI();
    if (user != null) (await worker())?.postMessage({ flush: user });
  };
  /* is the server there? Asked of the server itself: the device can be online with the server out of reach
     (away from home, or it's down), and the other way round (MangaVibe on this computer) (#536) */
  const LOOK_EVERY = 20000;
  let on = false, away = false, looking = null, missed = false, timer = null, checking = false;
  const there = async () => {
    try {
      const r = await fetch("/api/health", { cache: "no-store", signal: AbortSignal.timeout(8000) });
      return r.ok && (await r.json()).ok === true;  // not e.g. a Wi-Fi login page
    } catch {
      return false;
    }
  };
  /* there: the reading that waited is sent, and if it was away (or this is the start) the saved books are
     looked over; not there: asked again until it is. True when it's there. `answer`: asked already */
  function look(answer = null) {
    clearTimeout(timer);
    if (looking) {
      missed = true;  // something happened since that question: asked once more after it
      return looking;
    }
    return looking = (answer || there()).then((ok) => {
      const again = missed, wasAway = away;
      looking = null;
      missed = false;
      if (!on) return ok;  // switched off meanwhile
      away = !ok;
      if (ok) {
        flush();
        if (wasAway) {
          S().check();
          S().keepUp();
        }
        if (again) look();
      } else {
        timer = setTimeout(lookAgain, LOOK_EVERY);
      }
      return ok;
    });
  }
  function lookAgain() {
    if (document.hidden) timer = setTimeout(lookAgain, LOOK_EVERY);  // nobody is looking: asks nothing
    else look();
  }
  // the Android app's Read offline opens /?offline (sw.js): only for that load, not for a reload later
  const here = new URL(location.href), knownAway = here.searchParams.has("offline");
  if (knownAway) {
    here.searchParams.delete("offline");
    history.replaceState(history.state, "", here);
  }
  // asked now, so the start doesn't wait for it longer than it must (the Android app has just asked)
  let atStart = knownAway ? Promise.resolve(false) : supported ? there() : null;

  if (supported) {
    navigator.serviceWorker.addEventListener("message", (e) => {
      if (e.data?.down && on) look();  // the service worker couldn't reach the server
      if (e.data?.flushed) MV.toast(MV.tn("Reading done offline was saved ({n} book)", "Reading done offline was saved ({n} books)", e.data.flushed, { n: MV.fmtNum(e.data.flushed) }));
    });
    addEventListener("online", () => {
      if (!on) return;
      away = true;  // the device was offline: back from that
      look();
    });
  }

  MV.on(ID, "start", async () => {
    if (!supported) return;
    on = away = true;  // away until it's known: the first look does what waits for the server
    const answer = atStart;
    atStart = null;  // switched off and on again later: asked anew
    startWorker();  // not waited for: it asks the server for a newer sw.js, which may never answer
    await S().load();
    tell();
    if (!(await look(answer)) &&new RegExp("^#?/?(library|continue)?(\\?.*)?$").test(location.hash)) {
      // no server, opened on Home, the library or Continue (they need it): what can be read
      location.hash = "#/settings/downloads";
    }
  });
  // switched off: the reading done offline is sent first (a few seconds at most), then what this device
  // saved goes, and the service worker
  MV.on(ID, "stop", async () => {
    if (!supported) return;
    on = false;
    clearTimeout(timer);
    const user = await whoAmI(), w = navigator.serviceWorker.controller;
    if (w && user != null && !away) {
      await new Promise((done) => {
        const heard = (e) => { if (e.data?.flushed !== undefined) finish(); };
        const finish = () => { navigator.serviceWorker.removeEventListener("message", heard); done(); };
        navigator.serviceWorker.addEventListener("message", heard);
        setTimeout(finish, 5000);
        w.postMessage({ flush: user });
      });
    }
    for (const r of await navigator.serviceWorker.getRegistrations()) {
      if (r.active?.scriptURL.endsWith(SW)) await r.unregister();
    }
    await Promise.all([caches.delete(CACHE), caches.delete("mv-shell")]).catch(() => {});
    for (const name of ["mv-offline-books", "mv-offline-queue"]) indexedDB.deleteDatabase(name);
    S().books = [];
  });

  // Settings → Downloads
  Alpine.data("downloadsPage", () => ({
    init() {
      this.$watch("section", (v) => { if (v === "downloads") S().load(); });
      if (this.section === "downloads") S().load();
    },
    size(bytes) {
      if (bytes == null) return "";
      const mb = bytes / 1048576;
      return mb >= 1024 ? MV.t("{n} GB", { n: MV.fmtNum(mb / 1024, { maximumFractionDigits: 1 }) })
        : MV.t("{n} MB", { n: MV.fmtNum(mb, { maximumFractionDigits: mb < 10 ? 1 : 0 }) });
    },
    get total() { return S().books.reduce((n, b) => n + (b.bytes || 0), 0); },
    get groups() {
      const out = [];
      for (const b of S().books) {
        let g = out.find((x) => x.series === b.series_id);
        if (!g) out.push(g = { series: b.series_id, title: b.series_title, books: [] });
        g.books.push(b);
      }
      return out;
    },
  }));

  MV.on(ID, "start", () => {
    const nav = Alpine.store("app").settingsNav, reader = nav.findIndex(([k]) => k === "reader");
    MV.settingsPage(ID, "downloads", MV.t("Downloads"), "download", reader < 0 ? Infinity : reader + 1,
      { personal: true, category: "preferences" });
  });
});
