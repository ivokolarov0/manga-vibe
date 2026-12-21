/* Runs the Offline reading plugin's service worker (its path is the argument) with a made-up browser around
   it, and a server that answers as `server` says. Prints what came out as JSON (test_offline_reading.py). */
const fs = require("fs"), vm = require("vm");

const ORIGIN = "https://manga.test";
let server;  // (path) => Response; throws for no connection
const deleted = [], told = [], on = {};

const kept = new Map([["/", "app"], ["/static/js/app.js", "script"], ["/api/books/1", "book"]]);
const cache = {
  match: async (key) => (kept.has(key) ? new Response(kept.get(key)) : undefined),
  put: async () => {},
};
const context = vm.createContext({
  URL, Response, setTimeout, clearTimeout, console,
  fetch: async (req) => server(new URL(typeof req === "string" ? req : req.url, ORIGIN).pathname),
  caches: { open: async () => cache, delete: async (name) => deleted.push(name) },
  indexedDB: { deleteDatabase: (name) => deleted.push(name) },
  self: {
    location: new URL(ORIGIN + "/api/plugins/offline-reading/api/sw.js"),
    addEventListener: (name, fn) => (on[name] = fn),
    clients: { matchAll: async () => [{ postMessage: (m) => told.push(m) }] },
    registration: { unregister: async () => {} },
  },
});
vm.runInContext(fs.readFileSync(process.argv[2], "utf-8"), context);

/* what the worker answers for a request: "status text", "error", or null when it leaves it to the browser */
async function ask(path, mode = "cors") {
  let answer = null;
  const later = [];
  on.fetch({ request: { url: ORIGIN + path, method: "GET", mode },
             respondWith: (r) => (answer = Promise.resolve(r)), waitUntil: (p) => later.push(p) });
  const r = answer && await answer.catch(() => null);
  await Promise.all(later);
  if (!answer) return null;
  return !r || r.type === "error" ? "error" : `${r.status} ${await r.text()}`;
}

const says = (status, body = "proxy") => () => new Response(body, { status });
const health = (path) => (path === "/api/health" ? new Response('{"ok":true}') : new Response("{}", { status: 404 }));

(async () => {
  const out = {};
  server = says(200, "new");
  out.up = await ask("/", "navigate");
  out.upOther = await ask("/api/series");
  for (const status of [502, 503, 504]) {
    server = says(status);
    out[status] = await ask("/", "navigate");
  }
  out.told = told.length;
  out.script = await ask("/static/js/app.js");
  out.book = await ask("/api/books/1");
  out.notSaved = await ask("/api/books/2");
  out.other = await ask("/api/series");  // known to be down: fails at once
  server = says(200, '{"ok":true}');
  await ask("/api/health");
  out.backOther = await ask("/api/series");
  server = says(404);  // a proxy's, for a server that's down
  await ask("/", "navigate");
  out.proxy404 = [...deleted];
  server = health;  // MangaVibe's own: the plugin was switched off
  await ask("/", "navigate");
  out.off = [...deleted].sort();
  console.log(JSON.stringify(out));
  process.exit(0);
})();
