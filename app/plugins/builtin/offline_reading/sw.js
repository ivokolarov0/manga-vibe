/* MangaVibe's service worker (the Offline reading plugin, #406): served at
   /api/plugins/offline-reading/api/sw.js with Service-Worker-Allowed: / so it works for the whole app.

   - The app's page (/) and the app's and plugins' scripts and styles: from the network, a copy kept each
     time, used when there's no connection (the app opens offline).
   - A few answers the app needs to start (the settings, the library's filters): the same.
   - Saved books (offline.js puts them in the "mv-offline" cache): each page under its address with the
     book's version (?v=), the book's details and its cover picture. A plain page (the reader's width, no
     crop, half or turn) of the saved version comes from the cache first, so reading it never waits for the
     network; anything else goes to the network, and to any saved copy of the page when offline.
   - The reader's progress saved while offline is kept (IndexedDB) with the account it was read by, and
     sent when that account's page tells it the connection is back ({flush: user}), each only forward
     (only_forward), so nothing goes backwards.

   "Offline" is the server out of reach, not the device without a network (#536): no answer, a reverse
   proxy's 502/503/504 for a MangaVibe that's down, or nothing within WAIT where there's a copy to use
   instead (an address of the home network, asked from elsewhere, can take minutes to fail). For a while
   after that nothing waits for the server: copies are used at once and the API's other requests fail at
   once (one that changes something is still tried, for WAIT_DOWN). The app's pages hear it ({down: true}) and ask /api/health until the server is back. */
"use strict";

const SHELL = "mv-shell";
const SAVED = "mv-offline";
// asked at start: a copy for offline (custom.css: the plugins' styles and the owner's own)
const START = ["/api/settings", "/api/library/schema", "/custom.css", "/manifest.json"];
// the addresses it looks after (strings: a regex literal reads like the app's globals to the SDK check)
const PROGRESS = new RegExp("^/api/books/\\d+/progress$");
const PAGE = new RegExp("^/api/books/\\d+/pages/\\d+$");
const BOOK = new RegExp("^/api/books/\\d+(/thumbnail)?$");
const HEALTH = "/api/health";
const GATEWAY = [502, 503, 504];  // a reverse proxy's answers for a server that's down
const WAIT = 5000;        // how long an answer may take when there's a copy to use instead
const WAIT_DOWN = 2000;   // the same for asking a server that was out of reach just now
const DOWN_FOR = 30000;  // how long the server counts as out of reach after a try that failed

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("fetch", (e) => {
  const req = e.request, url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (req.method === "PUT" && PROGRESS.test(url.pathname)) {
    e.respondWith(progress(req, url));
    return;
  }
  if (req.method !== "GET") {
    // the app's start can wait for one too (libraries lock on a new tab): tried, but not for minutes
    if (url.pathname.startsWith("/api/") && isDown()) e.respondWith(ask(req, WAIT_DOWN).catch(answerOf));
    return;
  }
  if (req.mode === "navigate") {
    // only the app itself is kept for offline: not a download, the UI kit or a plugin's own page
    if (url.pathname === "/") {
      // ?offline: the Android app's Read offline, which has just tried the server: the copy at once
      if (url.searchParams.has("offline")) setDown();
      e.respondWith(fresh(req, SHELL, "/", { html: true, copyFirst: url.searchParams.has("offline") }));
      e.waitUntil(stillOn());
    }
    return;
  }
  if (url.pathname.startsWith("/static/") || url.pathname.startsWith("/plugins/") || START.includes(url.pathname)) {
    // under the address alone: a new version (?v=) takes the old one's place
    e.respondWith(fresh(req, SHELL, url.pathname, { copyFirst: isDown() }));
    return;
  }
  if (url.pathname === HEALTH) {
    // always asked: this is how it's found to be back. Known to be away: the app's start waits less for it
    e.respondWith(ask(req, isDown() ? WAIT_DOWN : WAIT).catch(answerOf));
    return;
  }
  if (PAGE.test(url.pathname)) {
    e.respondWith(page(req, url));
    return;
  }
  if (BOOK.test(url.pathname)) {
    e.respondWith(savedIfOffline(req, url.pathname));
    return;
  }
  // nothing kept for it: an error now, rather than the app waiting minutes for one
  if (url.pathname.startsWith("/api/") && isDown()) e.respondWith(Response.error());
});

/* ---------------- is the server there? ---------------- */

let downUntil = 0;
const isDown = () => Date.now() < downUntil;

function setDown() {
  const was = isDown();
  downUntil = Date.now() + DOWN_FOR;
  if (!was) self.clients.matchAll({ type: "window" }).then((all) => all.forEach((c) => c.postMessage({ down: true })));
}

/* the server's answer; throws when it's out of reach (a proxy's 502-504 is the error's `answer`), or after
   `wait` ms (0: as long as it takes) */
async function ask(req, wait = 0) {
  const answer = fetch(req).then((r) => {
    if (GATEWAY.includes(r.status)) {
      setDown();
      throw Object.assign(new Error("the server is down"), { answer: r });
    }
    downUntil = 0;
    return r;
  }, (err) => {
    if (err.name !== "AbortError") setDown();  // aborted: the page changed its mind
    throw err;
  });
  if (!wait) return answer;
  let timer;
  const late = new Promise((_, fail) => {
    timer = setTimeout(() => { setDown(); fail(new TypeError("the server doesn't answer")); }, wait);
  });
  return Promise.race([answer, late]).finally(() => clearTimeout(timer));
}

/* with no copy to use: the proxy's own answer, or the error */
function answerOf(err) {
  if (err.answer) return err.answer;
  throw err;
}

/* is it MangaVibe that answers? Some proxies say 404 for a server that's down, and nothing saved on the
   device may be removed for that */
async function isMangaVibe() {
  try {
    const r = await fetch(HEALTH, { cache: "no-store" });
    return r.ok && (await r.json()).ok === true;
  } catch {
    return false;
  }
}

/* the plugin switched off on the server (its address answers 404): what this device saved goes, and the
   worker too (a device that wasn't open when it was switched off) */
async function stillOn() {
  let r;
  try { r = await fetch(self.location.href, { cache: "no-store" }); } catch { return; }  // offline
  if (r.status !== 404 || !(await isMangaVibe())) return;
  await Promise.all([caches.delete(SHELL), caches.delete(SAVED)]);
  for (const name of ["mv-offline-books", "mv-offline-queue"]) indexedDB.deleteDatabase(name);
  await self.registration.unregister();
  setTimeout(() => caches.delete(SHELL), 3000);  // the page being loaded keeps its copy just now: that too
}

/* the network, and a copy kept under `key` (html: only a page); with no connection, the copy.
   copyFirst: the server is known to be out of reach, so the copy without asking */
async function fresh(req, cacheName, key, { html = false, copyFirst = false } = {}) {
  const cache = await caches.open(cacheName);
  const kept = await cache.match(key);
  if (kept && copyFirst) return kept;
  try {
    // a script that's only slow isn't swapped for another version's copy (?v=)
    const r = await ask(req, kept && (html || kept.url === req.url) ? WAIT : 0);
    if (r.ok && (!html || (r.headers.get("content-type") || "").startsWith("text/html"))) cache.put(key, r.clone());
    return r;
  } catch (err) {
    return kept || answerOf(err);
  }
}

/* a book's page: the saved copy when it's the same version and asked plainly (the reader's width, nothing
   else); otherwise the network, and offline any saved copy (better than nothing) */
async function page(req, url) {
  const cache = await caches.open(SAVED);
  const q = url.searchParams, plain = [...q.keys()].every((k) => k === "v" || k === "w") && q.get("w") !== "0";
  if (plain && q.has("v")) {
    const kept = await cache.match(`${url.pathname}?v=${q.get("v")}`);
    if (kept) return kept;
  }
  const any = () => cache.match(url.pathname, { ignoreSearch: true });
  if (isDown()) return (await any()) || Response.error();
  try {
    return await ask(req);  // no limit: a big page can take the server a while to prepare
  } catch (err) {
    return (await any()) || answerOf(err);
  }
}

/* a saved book's details or cover: the network (they may have changed), the saved copy when offline */
async function savedIfOffline(req, key) {
  const kept = await (await caches.open(SAVED)).match(key);
  if (isDown()) return kept || Response.error();
  try {
    return await ask(req, kept ? WAIT : 0);
  } catch (err) {
    return kept || answerOf(err);
  }
}

/* ---------------- progress made offline ---------------- */

function db() {
  return new Promise((done, fail) => {
    const open = indexedDB.open("mv-offline-queue", 1);
    open.onupgradeneeded = () => {
      open.result.createObjectStore("progress", { keyPath: ["user", "book"] });
      open.result.createObjectStore("me");  // who the app's page last said is reading (key "user")
    };
    open.onsuccess = () => done(open.result);
    open.onerror = () => fail(open.error);
  });
}

async function run(storeName, fn) {
  const d = await db();
  return new Promise((done, fail) => {
    const tx = d.transaction(storeName, "readwrite"), store = tx.objectStore(storeName);
    const out = fn(store);
    tx.oncomplete = () => done(out && out.result);
    tx.onerror = () => fail(tx.error);
  });
}

async function progress(req, url) {
  const body = await req.clone().text();
  try {
    if (isDown()) throw new TypeError("offline");
    return await ask(req, WAIT);
  } catch (err) {
    // offline: keep the furthest page per book and account, and say it was saved
    let data = {};
    try { data = JSON.parse(body); } catch {}
    const book = +url.pathname.split("/")[3];
    const user = await run("me", (s) => s.get("user"));
    if (user == null) return answerOf(err);  // the account isn't known: nobody to keep it for
    await run("progress", (store) => {
      const get = store.get([user, book]);
      get.onsuccess = () => {
        const had = get.result;
        if (!had || data.completed || (!had.completed && (data.page || 0) >= had.page)) {
          // device and since: the reader's, sent along later (#430), so its own reading isn't taken for
          // another device's, and only reading done elsewhere after what it knew keeps this from being saved
          store.put({ user, book, page: data.page || 0, completed: !!data.completed || !!(had && had.completed),
                      device: data.device || null, since: data.since || null });
        }
      };
      return get;
    });
    return new Response(JSON.stringify({ page: data.page || 0, completed: !!data.completed, offline: true }),
      { headers: { "Content-Type": "application/json" } });
  }
}

/* send what `user` read offline, only forward; what fails stays for next time, other accounts' wait for them */
async function flush(user) {
  const all = await run("progress", (store) => store.getAll());
  let sent = 0;
  for (const p of (all || []).filter((x) => x.user === user)) {
    try {
      const r = await fetch(`/api/books/${p.book}/progress`, { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ page: p.page, completed: p.completed || null, reader: true, only_forward: true,
                               device: p.device || null, since: p.since || null }) });
      if (!r.ok && !(await isMangaVibe())) break;  // down again: a proxy's answer
      if (r.ok || r.status === 403 || r.status === 404) {
        await run("progress", (store) => store.delete([p.user, p.book]));
        sent += r.ok ? 1 : 0;
      }
    } catch {
      break;  // still offline
    }
  }
  return sent;
}

self.addEventListener("message", (e) => {
  const m = e.data || {};
  if (m.user !== undefined) e.waitUntil(run("me", (s) => s.put(m.user, "user")));
  if (m.flush != null) e.waitUntil(flush(m.flush).then((n) => e.source && e.source.postMessage({ flushed: n })));
});
