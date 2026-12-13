/* MangaVibe's service worker (the Offline reading plugin, #406): served at
   /api/plugins/offline-reading/api/sw.js with Service-Worker-Allowed: / so it works for the whole app.

   - The page itself and the app's and plugins' scripts and styles: from the network, a copy kept each time,
     used when there's no connection (the app opens offline).
   - A few answers the app needs to start (the settings, the library's filters): the same.
   - Saved books (offline.js puts them in the "mv-offline" cache): each page, the book's details and its
     cover picture, under the address without its query (the reader asks for a width that fits the screen;
     offline any saved width will do). Saved pages come from the cache first, so reading them never waits
     for the network.
   - The reader's progress saved while offline is kept (IndexedDB) and sent when the page tells it the
     connection is back ("flush"), each only forward (only_forward), so nothing goes backwards. */
"use strict";

const SHELL = "mv-shell";
const SAVED = "mv-offline";
// asked at start: a copy for offline (custom.css: the plugins' styles and the owner's own)
const START = ["/api/settings", "/api/library/schema", "/custom.css", "/manifest.json"];
// the addresses it looks after (strings: a regex literal reads like the app's globals to the SDK check)
const PROGRESS = new RegExp("^/api/books/\\d+/progress$");
const PAGE = new RegExp("^/api/books/\\d+/pages/\\d+$");
const BOOK = new RegExp("^/api/books/\\d+(/thumbnail)?$");

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("fetch", (e) => {
  const req = e.request, url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (req.method === "PUT" && PROGRESS.test(url.pathname)) {
    e.respondWith(progress(req, url));
    return;
  }
  if (req.method !== "GET") return;
  if (req.mode === "navigate") {
    e.respondWith(fresh(req, SHELL, "/"));
    return;
  }
  if (url.pathname.startsWith("/static/") || url.pathname.startsWith("/plugins/") || START.includes(url.pathname)) {
    e.respondWith(fresh(req, SHELL, url.pathname + url.search));
    return;
  }
  if (PAGE.test(url.pathname)) {
    e.respondWith(savedFirst(req, url.pathname));
    return;
  }
  if (BOOK.test(url.pathname)) {
    e.respondWith(savedIfOffline(req, url.pathname));
  }
});

/* the network, and a copy kept under `key`; with no connection, the copy */
async function fresh(req, cacheName, key) {
  const cache = await caches.open(cacheName);
  try {
    const r = await fetch(req);
    if (r.ok) cache.put(key, r.clone());
    return r;
  } catch (err) {
    const kept = await cache.match(key);
    if (kept) return kept;
    throw err;
  }
}

/* a saved book's page: the saved copy, else the network */
async function savedFirst(req, key) {
  const kept = await (await caches.open(SAVED)).match(key);
  return kept || fetch(req);
}

/* a saved book's details or cover: the network (they may have changed), the saved copy when offline */
async function savedIfOffline(req, key) {
  try {
    return await fetch(req);
  } catch (err) {
    const kept = await (await caches.open(SAVED)).match(key);
    if (kept) return kept;
    throw err;
  }
}

/* ---------------- progress made offline ---------------- */

function db() {
  return new Promise((done, fail) => {
    const open = indexedDB.open("mv-offline-queue", 1);
    open.onupgradeneeded = () => open.result.createObjectStore("progress", { keyPath: "book" });
    open.onsuccess = () => done(open.result);
    open.onerror = () => fail(open.error);
  });
}

async function queue(fn) {
  const d = await db();
  return new Promise((done, fail) => {
    const tx = d.transaction("progress", "readwrite"), store = tx.objectStore("progress");
    const out = fn(store);
    tx.oncomplete = () => done(out && out.result);
    tx.onerror = () => fail(tx.error);
  });
}

async function progress(req, url) {
  const body = await req.clone().text();
  try {
    return await fetch(req);
  } catch {
    // offline: keep the furthest page per book, and say it was saved
    let data = {};
    try { data = JSON.parse(body); } catch {}
    const book = +url.pathname.split("/")[3];
    await queue((store) => {
      const get = store.get(book);
      get.onsuccess = () => {
        const had = get.result;
        if (!had || data.completed || (!had.completed && (data.page || 0) >= had.page)) {
          store.put({ book, page: data.page || 0, completed: !!data.completed || !!(had && had.completed) });
        }
      };
      return get;
    });
    return new Response(JSON.stringify({ page: data.page || 0, completed: !!data.completed, offline: true }),
      { headers: { "Content-Type": "application/json" } });
  }
}

/* send what was saved offline, only forward; what fails stays for next time */
async function flush() {
  const all = await queue((store) => store.getAll());
  let sent = 0;
  for (const p of all || []) {
    try {
      const r = await fetch(`/api/books/${p.book}/progress`, { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ page: p.page, completed: p.completed || null, reader: true, only_forward: true }) });
      if (r.ok || r.status === 404) {
        await queue((store) => store.delete(p.book));
        sent += r.ok ? 1 : 0;
      }
    } catch {
      break;  // still offline
    }
  }
  return sent;
}

self.addEventListener("message", (e) => {
  if (e.data === "flush") e.waitUntil(flush().then((n) => e.source && e.source.postMessage({ flushed: n })));
});
