/* Runs the Offline reading plugin's service worker (its path is the argument) with a made-up browser around
   it, and a server that answers as `server` says. Its waits are 50 times shorter. Prints what came out as
   JSON (test_offline_reading.py). */
const fs = require("fs"), vm = require("vm");

const ORIGIN = "https://manga.test", FASTER = 50;
let server;  // (path) => Response or a promise of one; throws for no connection
let asked = [];
const deleted = [], told = [], on = {};

const kept = new Map([["/", "app"], ["/static/js/app.js", "script"], ["/api/books/1", "book"]]);
const cache = {
  match: async (key) => {
    if (!kept.has(key)) return undefined;
    return Object.defineProperty(new Response(kept.get(key)), "url", { value: ORIGIN + key });
  },
  put: async () => {},
};

/* IndexedDB, as much of it as the worker uses: stores of rows by their key as text */
const stores = { progress: new Map(), me: new Map([['"user"', 7]]) };
const request = (result) => {
  const req = { result };
  setImmediate(() => req.onsuccess && req.onsuccess());
  return req;
};
const objectStore = (name) => ({
  get: (key) => request(stores[name].get(JSON.stringify(key))),
  getAll: () => request([...stores[name].values()]),
  put: (row, key) => request(void stores[name].set(JSON.stringify(key || [row.user, row.book]), row)),
  delete: (key) => request(void stores[name].delete(JSON.stringify(key))),
});
const indexedDB = {
  deleteDatabase: (name) => deleted.push(name),
  open: () => request({ transaction: () => {
    const tx = { objectStore };
    setTimeout(() => tx.oncomplete(), 5);
    return tx;
  } }),
};

async function fakeFetch(req, init = {}) {
  const path = new URL(typeof req === "string" ? req : req.url, ORIGIN).pathname;
  asked.push(path);
  const answer = Promise.resolve().then(() => server(path));
  if (!init.signal) return answer;
  return Promise.race([answer, new Promise((_, fail) => init.signal.addEventListener("abort", () => fail(init.signal.reason)))]);
}

vm.runInContext(fs.readFileSync(process.argv[2], "utf-8"), vm.createContext({
  URL, Response, console, indexedDB, fetch: fakeFetch,
  setTimeout: (fn, ms) => setTimeout(fn, ms / FASTER), clearTimeout,
  AbortSignal: { timeout: (ms) => AbortSignal.timeout(ms / FASTER) },
  caches: { open: async () => cache, delete: async (name) => deleted.push(name) },
  self: {
    location: new URL(ORIGIN + "/api/plugins/offline-reading/api/sw.js"),
    addEventListener: (name, fn) => (on[name] = fn),
    clients: { matchAll: async () => [{ postMessage: (m) => told.push(m) }] },
    registration: { unregister: async () => {} },
  },
}));

/* what the worker answers for a request: "status text", "error", or null when it leaves it to the browser */
async function ask(path, { mode = "cors", method = "GET", body = null } = {}) {
  let answer = null;
  const later = [];
  on.fetch({ request: { url: ORIGIN + path, method, mode, clone: () => ({ text: async () => JSON.stringify(body) }) },
             respondWith: (r) => (answer = Promise.resolve(r)), waitUntil: (p) => later.push(p) });
  const r = answer && await answer.catch(() => null);
  await Promise.all(later);
  if (!answer) return null;
  return !r || r.type === "error" ? "error" : `${r.status} ${await r.text()}`;
}
const open = (path = "/") => ask(path, { mode: "navigate" });
const put = (body) => ask("/api/books/1/progress", { method: "PUT", body });

const says = (status, body = "proxy") => () => new Response(body, { status });
const wait = (ms) => new Promise((done) => setTimeout(done, ms / FASTER));
/* a server that's there, with `rest` for everything but /api/health */
const there = (rest) => (path) => (path === "/api/health" ? new Response('{"ok":true}') : rest(path));
const fine = there(says(200, "new"));

setInterval(() => {}, 1000);  // AbortSignal.timeout alone doesn't keep Node running

(async () => {
  const out = {};
  server = fine;
  out.up = await open();
  out.upOther = await ask("/api/series");
  for (const status of [502, 503, 504]) {
    server = says(status);
    out[status] = await open();
  }
  await wait(100);
  out.told = told.length;
  out.script = await ask("/static/js/app.js");
  out.book = await ask("/api/books/1");
  out.notSaved = await ask("/api/books/2");
  out.other = await ask("/api/series");
  out.write = await ask("/api/series", { method: "POST" });
  server = fine;
  out.health = await ask("/api/health");
  out.backOther = await ask("/api/series");

  // one slow or broken answer from a server that's there: only that request
  server = there(async () => { await wait(20000); return new Response("slow"); });
  out.slowSaved = await ask("/api/books/1");
  out.slowPage = await open();
  out.slowUnsaved = await ask("/api/books/2");
  server = there(says(504));
  out.brokenSaved = await ask("/api/books/1");
  out.stillUp = await ask("/api/series");
  out.toldSlow = told.length;

  // no answer for a minute: the copy long before that
  server = async () => { await wait(60000); throw new TypeError("no connection"); };
  const start = Date.now();
  open().catch(() => {});  // (its own check of the plugin waits the minute out)
  out.hang = await ask("/static/js/app.js");
  out.hangTook = (Date.now() - start) * FASTER;
  out.hangOther = await ask("/api/series");

  // known to be down, but back: a change that takes long isn't cut off
  server = there(async () => { await wait(20000); return new Response("done"); });
  out.longWrite = await ask("/api/series", { method: "POST" });

  // progress: reading waits to be sent, Mark unread fails rather than being lost
  server = says(502);
  await open();
  out.read = await put({ page: 4, reader: true });
  out.unread = await put({ page: 0, completed: false });
  out.unreadInReader = await put({ page: 0, completed: false, reader: true });
  out.waiting = [...stores.progress.values()].map((p) => p.page);
  // sent when the page says so: it hears whether some still waits (the reader's Continue goes by it, #644)
  const flush = () => new Promise((done) => on.message({ data: { flush: 7 }, source: { postMessage: done }, waitUntil() {} }));
  out.flushDown = await flush();
  server = fine;
  out.flushUp = await flush();
  server = says(502);
  await open();
  await put({ page: 4, reader: true });
  server = fine;  // back, though the worker doesn't know yet
  asked = [];
  out.unreadBack = await put({ page: 0, completed: false });
  out.askedFirst = asked[0];
  out.waitingAfter = stores.progress.size;

  deleted.length = 0;
  server = says(404);  // a proxy's, for a server that's down
  await open();
  out.proxy404 = [...deleted];
  server = there(says(404));  // MangaVibe's own: the plugin was switched off
  await open();
  out.off = [...deleted].sort();
  console.log(JSON.stringify(out));
  process.exit(0);
})();
