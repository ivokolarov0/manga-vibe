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

   "Offline" is the server out of reach, not the device without a network (#536). A request that fails, gets a
   reverse proxy's 502/503/504 or has no answer within WAIT (an address of the home network, asked from
   elsewhere, can take minutes to fail) makes it ask /api/health; only when that fails too is the server
   down, so one slow or broken answer affects that request alone. While it's down nothing waits for it:
   copies are used at once, the API's other requests fail at once, and one that changes something asks
   /api/health first. The app's pages hear it ({down: true}) and ask until the server is back. */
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
const WAIT = 3000;        // an answer that takes longer: is the server there?
const HEALTH_WAIT = 3000;  // how long /api/health may take
const HEALTH_WAIT_DOWN = 2000;  // the same for a server that was out of reach just now
const DOWN_FOR = 30000;   // how long the server counts as out of reach after /api/health failed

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
    // the app's start can wait for one too (libraries lock on a new tab), so not sent into nothing for
    // minutes; once the server is there it takes as long as it takes (an upload, a restore)
    if (url.pathname.startsWith("/api/") && isDown()) {
      e.respondWith(probe().then((there) => (there ? fetch(req) : Response.error())));
    }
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
  // /branding/: the server's own logo and icon (#603)
  if (["/static/", "/plugins/", "/branding/"].some((p) => url.pathname.startsWith(p)) || START.includes(url.pathname)) {
    // under the address alone: a new version (?v=) takes the old one's place
    e.respondWith(fresh(req, SHELL, url.pathname, { copyFirst: isDown() }));
    return;
  }
  if (url.pathname === HEALTH) {
    // always asked: this is how it's found to be back
    e.respondWith(probe().then((there) => (there
      ? new Response('{"ok":true}', { headers: { "Content-Type": "application/json" } }) : Response.error())));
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

const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

function tellPages() {
  self.clients.matchAll({ type: "window" }).then((all) => all.forEach((c) => c.postMessage({ down: true })));
}

function setDown() {
  const was = isDown();
  downUntil = Date.now() + DOWN_FOR;
  if (!was) tellPages();
}

/* is the server there? The only thing that decides it's down (one question at a time for all who ask) */
let probing = null;
function probe() {
  return probing ||= isMangaVibe(isDown() ? HEALTH_WAIT_DOWN : HEALTH_WAIT).then((there) => {
    probing = null;
    if (there) downUntil = 0;
    else setDown();
    return there;
  });
}

/* the server's answer; throws when there's none (a proxy's 502-504 is the error's `answer`). A slow one is
   waited for only while the server is there, and with a copy to use instead (`copy`) not for long even then */
async function ask(req, copy = false) {
  let done = false;
  const answer = fetch(req).then((r) => {
    if (GATEWAY.includes(r.status)) throw Object.assign(new Error("no answer from the server"), { answer: r });
    if (r.ok) downUntil = 0;
    return r;
  }).catch(async (err) => {
    if (err.name !== "AbortError") await probe();  // aborted: the page changed its mind
    throw err;
  }).finally(() => { done = true; });
  const late = (async () => {
    do await sleep(WAIT);
    while (!done && (await probe()) && !copy);
    throw new TypeError("the server doesn't answer");
  })();
  return Promise.race([answer, late]);
}

/* with no copy to use: the proxy's own answer, or the error */
function answerOf(err) {
  if (err.answer) return err.answer;
  throw err;
}

/* is it MangaVibe that answers? Some proxies say 404 for a server that's down, and nothing saved on the
   device may be removed for that */
async function isMangaVibe(wait = HEALTH_WAIT) {
  try {
    const r = await fetch(HEALTH, { cache: "no-store", signal: AbortSignal.timeout(wait) });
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
    // from a server that's only slow, no copy that could be another version's: the page itself, or a script
    // under another address (?v=)
    const r = await ask(req, !!kept && !html && kept.url === req.url);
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
    return await ask(req);  // a big page can take the server a while to prepare
  } catch (err) {
    return (await any()) || answerOf(err);
  }
}

/* a saved book's details or cover: the network (they may have changed), the saved copy when offline */
async function savedIfOffline(req, key) {
  const kept = await (await caches.open(SAVED)).match(key);
  if (isDown()) return kept || Response.error();
  try {
    return await ask(req, !!kept);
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
  let data = {};
  try { data = JSON.parse(await req.clone().text()); } catch {}
  const book = +url.pathname.split("/")[3];
  const reading = data.completed || (data.reader && data.completed !== false);  // else Mark unread: goes back
  try {
    if (isDown() && !(await probe())) throw new TypeError("offline");
    const r = await ask(req);
    if (r.ok && !reading) {
      // what waited to be sent is from before this: it mustn't bring the old place back
      const user = await run("me", (s) => s.get("user")).catch(() => null);
      if (user != null) await run("progress", (store) => store.delete([user, book])).catch(() => {});
    }
    return r;
  } catch (err) {
    // offline: keep the furthest page per book and account, and say it was saved. Only forward is sent
    // later, so a change that goes back would be lost: that one fails, and the app says so
    if (!reading) return answerOf(err);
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
    if (!isDown()) tellPages();  // only this answer failed: the page has it sent again now
    return new Response(JSON.stringify({ page: data.page || 0, completed: !!data.completed, offline: true }),
      { headers: { "Content-Type": "application/json" } });
  }
}

/* send what `user` read offline, only forward; what fails stays for next time, other accounts' wait for them.
   { flushed: how many were saved, left: whether some of this account's still wait } */
async function flush(user) {
  const waiting = async () => ((await run("progress", (store) => store.getAll())) || []).filter((x) => x.user === user);
  let sent = 0;
  for (const p of await waiting()) {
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
  return { flushed: sent, left: (await waiting()).length > 0 };
}

self.addEventListener("message", (e) => {
  const m = e.data || {};
  if (m.user !== undefined) e.waitUntil(run("me", (s) => s.put(m.user, "user")));
  if (m.flush != null) e.waitUntil(flush(m.flush).then((done) => e.source && e.source.postMessage(done)));
});
