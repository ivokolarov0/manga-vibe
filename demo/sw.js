/* The demo's "server": a service worker that answers MangaVibe's requests in the visitor's browser
   from what demo/build.py recorded (rec/), so the real app's page runs with no server behind it.

   - GETs are answered from rec/manifest.json (the same key as build.py's key_of()).
   - GET /api/series (the library) is worked out from rec/list.json: the ids each filter value and
     each sort gave when the demo was built, combined here.
   - GET /api/home and /api/home/sections (the Home page) are the recorded rows, in the order and with
     the rows hidden that the visitor picked in Settings → Display.
   - Plugin switches, settings, the menu's order, names and first page, reading progress, favorites, reading status, bookmarks, New books'
     "seen" and the series taken off Want to read are kept in this worker's memory only: they last
     until the browser stops the worker (closing the tab, or after a while). Nothing is saved anywhere.
   - Everything else that would change something (deleting, editing, installing, uploading...) is
     refused with a message, the way the real server refuses what isn't allowed. */
"use strict";

const BASE = new URL(self.registration.scope).pathname;   // e.g. /manga-vibe/
const REC = `${BASE}rec/`;
const IGNORED = new Set(["v", "w", "_", "tz"]);             // build.py IGNORED_PARAMS
const DEMO = "This is the demo: nothing can be changed or saved here. Install MangaVibe to do this.";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

let loading = null;
let S = null;  // { manifest, list, switches, plugins, settings, progress, series, flipped }

async function getJson(path) {
  const r = await fetch(path, { cache: "no-cache" });
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json();
}

function load() {
  loading ??= (async () => {
    const [manifest, list, switches] = await Promise.all(
      ["manifest.json", "list.json", "switches.json"].map((f) => getJson(REC + f)));
    S = { manifest, list, switches, plugins: null, settings: null, progress: {}, series: {}, flipped: [],
          marks: {}, seen: false, unwanted: [] };
    S.plugins = await recordedJson("GET /api/plugins");
    S.settings = await recordedJson("GET /api/settings");
    S.menu = await recordedJson("GET /api/menu");
    return S;
  })().catch((e) => { loading = null; throw e; });
  return loading;
}

function keyOf(method, url) {
  const q = [...url.searchParams].filter(([k]) => !IGNORED.has(k))
    .sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0));
  const qs = new URLSearchParams(q).toString();
  return `${method} ${url.pathname}${qs ? "?" + qs : ""}`;
}

const json = (body, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { "Content-Type": "application/json" } });
const refuse = (detail = DEMO, status = 403) => json({ detail }, status);

async function recorded(key) {
  const hit = S.manifest[key];
  if (!hit) return null;
  const r = await fetch(`${REC}r/${hit.f}`);
  return new Response(r.body, { status: hit.s, headers: { "Content-Type": hit.t } });
}

async function recordedJson(key) {
  const r = await recorded(key);
  return r ? r.json() : null;
}

/* ------------------------------------------------------------------ the library list */

function seriesList(url) {
  const L = S.list, p = url.searchParams;
  const sort = L.sorts[p.get("sort")] ? p.get("sort") : L.default_sort;
  const order = p.get("order") === "asc" || p.get("order") === "desc" ? p.get("order") : "default";
  let ids = (L.sorts[sort]?.[order] || L.all).slice();
  const keep = (set) => { const s = new Set(set); ids = ids.filter((id) => s.has(id)); };
  for (const [param, byValue] of Object.entries(L.values)) {
    for (const raw of p.getAll(param)) {
      const wanted = param === "genre" ? [raw] : raw.split(",").filter(Boolean);
      if (wanted.length) keep(wanted.flatMap((v) => byValue[v.toLowerCase()] || byValue[v] || []));
    }
  }
  for (const name of p.getAll("exclude")) {
    const out = new Set(L.values.genre?.[name.toLowerCase()] || L.values.genre?.[name] || []);
    ids = ids.filter((id) => !out.has(id));
  }
  for (const [scope, set] of Object.entries(L.scopes)) {
    const [k, v] = scope.split("=");
    if (p.get(k) === v) keep(set);
  }
  const q = (p.get("q") || "").trim().toLowerCase();
  if (q) ids = ids.filter((id) => L.facts[id]?.text.includes(q));
  const num = (k) => (p.get(k) ? Number(p.get(k)) : null);
  const unknown = ["1", "true", "yes", "on"].includes((p.get("length_unknown") || "").toLowerCase());
  for (const [k, field, cmp] of [["year_min", "year", 1], ["year_max", "year", -1], ["score_min", "score", 1]]) {
    const n = num(k);
    if (n) ids = ids.filter((id) => L.facts[id][field] != null && (cmp > 0 ? L.facts[id][field] >= n : L.facts[id][field] <= n));
  }
  for (const unit of ["chapters", "volumes"]) {
    const lo = num(`${unit}_min`), hi = num(`${unit}_max`);
    if (lo == null && hi == null) continue;
    ids = ids.filter((id) => {
      const v = L.facts[id][unit];
      if (v == null) return unknown;
      return (lo == null || v >= lo) && (hi == null || v <= hi);
    });
  }
  if (["1", "true"].includes(p.get("ids_only"))) return json({ ids });
  const cursor = Math.max(0, Number(p.get("cursor")) || 0);
  const limit = Math.max(1, Math.min(200, Number(p.get("limit")) || 60));
  const items = ids.slice(cursor, cursor + limit).map((id) => ({ ...L.cards[id], ...cardPatch(id) }));
  const next = cursor + items.length;
  return json({ items, next_cursor: next < ids.length ? next : null, total: ids.length });
}

function cardPatch(id) {
  const p = S.series[id];
  if (!p) return {};
  return Object.fromEntries(Object.entries(p).filter(([k]) => k in S.list.cards[id]));
}

/* ------------------------------------------------------------------ the Home page */

/* Home's rows (app/api/home.py) as recorded, with what the visitor changed in this visit: the order and the
   hidden rows from Settings → Display (home_layout), the rows of plugins switched off left out, and the
   cards' favorites and reading status. home_sections(): the list Settings shows; home(): the page's rows. */
async function homeRows() {
  const all = (await recordedJson("GET /api/home/sections")) || [];
  const layout = S.settings.home_layout || {};
  const order = Array.isArray(layout.order) ? layout.order : [];
  const hidden = new Set(Array.isArray(layout.hidden) ? layout.hidden : []);
  const on = (s) => !s.plugin || S.plugins.plugins.find((p) => p.id === s.plugin)?.enabled !== false;
  const rank = (s) => (order.includes(s.id) ? order.indexOf(s.id) : order.length);
  return all.filter(on).map((s, i) => ({ ...s, i, hidden: hidden.has(s.id) }))
    .sort((a, b) => rank(a) - rank(b) || a.i - b.i).map(({ i, ...s }) => s);
}

async function homeSections() {
  return json(await homeRows());
}

async function home() {
  const rows = await homeRows();
  const recorded = (await recordedJson("GET /api/home"))?.sections || [];
  const byId = Object.fromEntries(recorded.map((s) => [s.id, s]));
  const sections = rows.filter((s) => !s.hidden && byId[s.id])
    .map((s) => ({ ...byId[s.id], items: byId[s.id].kind === "series"
      ? byId[s.id].items.map((card) => (S.list.cards[card.id] ? { ...card, ...cardPatch(card.id) } : card))
      : byId[s.id].items }));
  return json({ sections, all_hidden: rows.length > 0 && rows.every((s) => s.hidden) });
}

/* ------------------------------------------------------------------ bookmarks (#400) */

/* A book's bookmarks (app/api/bookmarks.py), as recorded until the visitor marks or unmarks a page in it:
   then S.marks[book id] = {series, label, pages, version, list: [bookmark]}. */
async function marksOf(bookId) {
  if (!S.marks[bookId]) {
    const book = await recordedJson(`GET /api/books/${bookId}`);
    if (!book) return null;
    S.marks[bookId] = { series: book.series_id, label: book.label, pages: book.page_count, version: book.version,
                        list: (await recordedJson(`GET /api/books/${bookId}/bookmarks`)) || [] };
  }
  return S.marks[bookId];
}

async function putMark(bookId, page, note) {
  const own = await marksOf(bookId);
  if (!own) return refuse("This isn't part of the demo.", 404);
  if (page < 0 || page >= Math.max(own.pages, 1)) return refuse("No such page", 400);
  let m = own.list.find((x) => x.page === page);
  if (!m) {
    m = { id: -Date.now(), book: Number(bookId), page, note: "", created_at: new Date().toISOString(), moved: false };
    own.list = [...own.list, m].sort((a, b) => a.page - b.page);
  }
  if (typeof note === "string") m.note = note.trim().slice(0, 500);
  return json(m);
}

/* a series' bookmarks by book: the recorded groups, with the books changed in this visit as they are now */
async function seriesMarks(seriesId, url) {
  const groups = ((await recordedJson(keyOf("GET", url))) || []).filter((g) => !S.marks[g.book]);
  for (const [book, own] of Object.entries(S.marks)) {
    if (own.series === Number(seriesId) && own.list.length) {
      groups.push({ book: Number(book), label: own.label, pages: own.pages, version: own.version, bookmarks: own.list });
    }
  }
  const order = (await recordedJson(`GET /api/series/${seriesId}/books?all=1`)) || [];
  const ids = (Array.isArray(order) ? order : order.books || []).map((b) => b.id);
  return json(groups.sort((a, b) => ids.indexOf(a.book) - ids.indexOf(b.book)));
}

/* ------------------------------------------------------------------ plugins */

function switchPlugin(id, enabled) {
  const rec = S.switches[id];
  const plugin = S.plugins.plugins.find((x) => x.id === id);
  if (!rec || !plugin) return refuse("Plugin not found", 404);
  if (rec.s !== 200) return json(rec.body, rec.s);
  if (plugin.enabled === enabled) return json({ ok: true, started: [], stopped: [], ui_started: [], ui_stopped: [] });
  // the recorded switch went from how the demo starts; going back is the same, the other way round
  const forward = !S.flipped.includes(id);
  const b = rec.body;
  const answer = forward ? b : { ok: true, started: b.stopped, stopped: b.started,
                                 ui_started: b.ui_stopped, ui_stopped: b.ui_started };
  plugin.enabled = enabled;
  // the plugins it replaced (an exclusive job): switched off with it, and on again when it goes back
  for (const other of S.plugins.plugins) {
    if (other.id !== id && b.stopped.includes(other.id) && other.enabled !== undefined) other.enabled = !forward;
  }
  S.flipped = forward ? [...S.flipped, id] : S.flipped.filter((x) => x !== id);
  return json(answer);
}

/* ------------------------------------------------------------------ requests */

async function handle(request, url) {
  await load();
  const method = request.method, path = url.pathname;
  let m;
  const body = async () => { try { return await request.json(); } catch { return {}; } };

  if (method === "GET") {
    if (path === "/") return page();
    if (path === "/api/series") return seriesList(url);
    if (path === "/api/plugins") return json(S.plugins);
    if (path === "/api/settings") return json(S.settings);
    if (path === "/api/menu") return json(S.menu);
    if (path === "/api/library/schema") {  // the search here is plain words (seriesList), so no filters to type in it
      const schema = await recordedJson("GET /api/library/schema");
      return json({ ...schema, filters: schema.filters.map(({ typed, ...f }) => f) });
    }
    if (path === "/api/look/file") {  // the look as a file (#604); demo.js saves it
      const { look, accent_color, corners, ui_font } = S.settings;
      return json({ kind: "mangavibe-look", look, accent_color, corners, ui_font });
    }
    if (path === "/api/home") return home();
    if (path === "/api/home/sections") return homeSections();
    if ((m = path.match(/^\/api\/plugins\/([^/]+)\/ui$/)) && S.switches[m[1]]?.ui) return json(S.switches[m[1]].ui);
    if ((m = path.match(/^\/api\/books\/(\d+)\/progress$/)) && S.progress[m[1]]) return json(S.progress[m[1]]);
    if ((m = path.match(/^\/api\/books\/(\d+)\/bookmarks$/)) && S.marks[m[1]]) return json(S.marks[m[1]].list);
    if ((m = path.match(/^\/api\/series\/(\d+)\/bookmarks$/))) return seriesMarks(m[1], url);
    // a page cropped (the reader's Crop borders): the demo has the pages as they are
    if (/^\/api\/books\/\d+\/pages\/\d+$/.test(path) && url.searchParams.has("crop")) {
      const plain = new URL(url);
      plain.searchParams.delete("crop");
      const hit = await recorded(keyOf("GET", plain));
      if (hit) return hit;
    }
    if (path === "/api/plugins/new-books/api/unseen" && S.seen) return json({ unseen: 0 });
    if (path === "/api/plugins/new-books/api/feed" && S.seen) {
      return json({ ...(await recordedJson(keyOf("GET", url))), unseen: 0 });
    }
    if (path === "/api/plugins/want-to-read/api/items") {
      const r = await recordedJson(keyOf("GET", url)) || await recordedJson("GET /api/plugins/want-to-read/api/items?sort=added");
      return json({ ...r, items: (r?.items || []).filter((x) => !S.unwanted.includes(x.id)) });
    }
    if (path === "/api/plugins/want-to-read/api/search") {
      return refuse("The demo can't search AniList or MangaBaka: install MangaVibe to add series here.");
    }
    // a book as the reader opens it: with the reading mode picked for its series in the reader's
    // options (Pages / Vertical) and the progress of this visit. Opened another way than recorded (a
    // reading list it isn't in, say): the book on its own
    if ((m = path.match(/^\/api\/books\/(\d+)$/))) {
      const book = await recordedJson(keyOf("GET", url)) || await recordedJson(`GET ${path}`);
      if (!book) return refuse("This isn't part of the demo.", 404);
      const own = S.series[book.series_id];
      if (own && "reader_mode" in own) book.reader_mode = own.reader_mode || S.settings.reader_mode || "paged";
      if (S.progress[m[1]]) Object.assign(book, S.progress[m[1]]);
      delete book.continue;  // as it was when recorded: the Continue links know this visit's
      return json(book);
    }
    if ((m = path.match(/^\/api\/series\/(\d+)$/)) && S.series[m[1]]) {
      const r = await recordedJson(keyOf("GET", url));
      // the books view's default as Settings has it now (the recording has the one of its day)
      const dflt = S.settings.series_book_view && r?.book_view_from !== "plugin" ? { book_view_default: S.settings.series_book_view } : {};
      return json({ ...r, ...dflt, ...S.series[m[1]] });
    }
    const hit = await recorded(keyOf("GET", url));
    if (hit) return hit;
    // a link's icon comes from its website: the demo doesn't fetch those, so the plain icon shows
    if (/^\/api\/links\/\d+\/icon$/.test(path)) return refuse("No icon", 404);
    console.warn("[MangaVibe demo] not recorded:", keyOf("GET", url));
    return refuse("This isn't part of the demo.", 404);
  }

  if (method === "PUT" && (m = path.match(/^\/api\/plugins\/([^/]+)$/))) {
    return switchPlugin(decodeURIComponent(m[1]), !!(await body()).enabled);
  }
  if (method === "PUT" && path === "/api/settings") {
    const b = await body();
    for (const k of Object.keys(b)) if (k in S.settings && k !== "me") S.settings[k] = b[k];
    return json(S.settings);
  }
  if (method === "PUT" && path === "/api/menu") {  // Settings → Display → Menu; its links are refused below
    Object.assign(S.menu, await body());
    return json(S.menu);
  }
  // the look as a whole (#604): a file's, or the default again
  if (path === "/api/look" && (method === "PUT" || method === "DELETE")) {
    const usual = { look: "default", accent_color: "default", corners: "soft", ui_font: "default" };
    const b = method === "PUT" ? await body() : usual;
    if (method === "PUT" && b.kind !== "mangavibe-look") return refuse("This file isn't a look saved from MangaVibe", 400);
    for (const k of Object.keys(usual)) S.settings[k] = String(b[k] ?? usual[k]);
    return json(S.settings);
  }
  if (method === "PUT" && (m = path.match(/^\/api\/books\/(\d+)\/progress$/))) {
    const b = await body();
    S.progress[m[1]] = { page: Math.max(0, b.page | 0), completed: !!b.completed };
    return json(S.progress[m[1]]);
  }
  if (method === "PATCH" && (m = path.match(/^\/api\/series\/(\d+)$/))) {
    const b = await body(), patch = (S.series[m[1]] ||= {});
    if (b.favorite != null) patch.favorite = !!b.favorite;
    if (b.reading_status) patch.manual_reading_status = b.reading_status;
    if (b.clear_reading_status) patch.manual_reading_status = null;
    if (b.reader_mode) patch.reader_mode = b.reader_mode === "default" ? null : b.reader_mode;
    if (b.book_view) patch.book_view = b.book_view === "default" ? null : b.book_view;
    return json({ ok: true });
  }
  if ((m = path.match(/^\/api\/books\/(\d+)\/bookmarks\/(\d+)$/))) {
    if (method === "PUT") return putMark(m[1], Number(m[2]), (await body()).note);
    if (method === "DELETE") {
      const own = await marksOf(m[1]);
      const before = own ? own.list.length : 0;
      if (own) own.list = own.list.filter((x) => x.page !== Number(m[2]));
      return json({ ok: true, deleted: before - (own ? own.list.length : 0) });
    }
  }
  if (method === "POST" && path === "/api/plugins/new-books/api/seen") {
    S.seen = true;
    return json({ ok: true });
  }
  if (method === "DELETE" && (m = path.match(/^\/api\/plugins\/want-to-read\/api\/items\/(\d+)$/))) {
    S.unwanted.push(Number(m[1]));
    return json({ ok: true });
  }
  // the libraries plugin locks every library when a tab opens: nothing to lock here
  if (method === "POST" && path.endsWith("/shelves/lock")) return json({ ok: true });
  return refuse();
}

/* The app's page, with the demo's badge added. As recorded, or, after switching plugins that change
   the page (a view, a Settings section, the Saved button...), as it was with the last of those switched:
   each one was recorded on its own, so two such switches at once show only the last one. */
async function page() {
  const changing = S.flipped.filter((id) => S.switches[id]?.page);
  const file = changing.length ? S.switches[changing[changing.length - 1]].page : null;
  const r = file ? await fetch(`${REC}r/${file}`) : await recorded("GET /");
  let html = await r.text();
  // the theme and look the visitor picked, on the first paint (the page was recorded with the default ones)
  const look = JSON.stringify(S.settings).replace(/</g, "\\u003c");
  html = html.replace("</head>", () => `<script>MVLook.apply(${look})</script>\n<link rel="stylesheet" href="${BASE}demo.css">\n</head>`)
             .replace("</body>", `<script src="${BASE}demo.js"></script>\n</body>`);
  // the menu as the visitor arranged it, over the recorded one: read when Alpine starts, after the whole page
  const menu = JSON.stringify(S.menu).replaceAll("<", "\\u003c");
  html = html.replace("</body>", () => `<script>window.MV_MENU = ${menu};</script>\n</body>`);
  return new Response(html, { headers: { "Content-Type": "text/html; charset=utf-8" } });
}

const APP_PATHS = /^\/(api\/|plugins\/|custom\.css$|manifest\.json$)/;

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (url.origin !== self.location.origin) return;
  const path = url.pathname;
  // the demo's own page: the app (index.html is only the loader that installs this worker)
  if (e.request.mode === "navigate" && (path === BASE || path === `${BASE}index.html`)) {
    if (url.searchParams.has("loader")) return;
    e.respondWith(handle(new Request("/"), new URL("/", url)).catch(failed));
    return;
  }
  if (path.startsWith(BASE)) return;  // the demo's own files
  if (path.startsWith("/static/")) {
    e.respondWith(fetch(`${REC}${path.slice(1)}`));
    return;
  }
  if (APP_PATHS.test(path)) e.respondWith(handle(e.request, url).catch(failed));
});

function failed(err) {
  console.error("[MangaVibe demo]", err);
  return refuse(`The demo couldn't answer: ${err.message}`, 500);
}
