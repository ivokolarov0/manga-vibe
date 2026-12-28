// The picked library in the address (#645), run by tests/test_library_address.py:
// node library_address.js <libraries.js>
const assert = require("node:assert");
const fs = require("node:fs");

// just enough of a browser, Alpine and MangaVibe: a history, the app's route(), and the effects run again after it
let entries, at, shelves, kept, offline = false;
let waiting = [];      // the hashchange event's listeners
let askedWith = null;  // the library in the app's params when the lists were told to load again
const effects = [], clicks = [], handlers = {}, parts = {}, stores = { app: { view: null, params: {} } };
const location = {
  get hash() { return entries[at]; },
  set hash(h) { if (h !== entries[at]) { entries = [...entries.slice(0, at + 1), h]; at++; } },
  replace(h) {
    entries[at] = h;
    setTimeout(() => { route(); waiting.splice(0).forEach((fn) => fn()); });
  },
};
const Alpine = { store: (k, v) => (v ? (stores[k] = v) : stores[k]), data: (name, fn) => (parts[name] = fn),
  effect: (fn) => effects.push(fn) };
async function api(url, { method = "GET" } = {}) {
  if (method === "GET" && offline) throw new Error("offline");
  if (url.endsWith("/unlock")) Object.assign(shelves[2], { locked: false, open_for: null });
  if (url.startsWith("/api/books/") && shelves[2].locked) throw Object.assign(new Error("locked"), { status: 403 });
  return structuredClone(shelves);
}
const loaded = [];  // what was told to load again
let reading = null;  // the open book
const series = { s: null, reload: () => loaded.push("series") };
const reader = { where: () => reading, refresh: () => loaded.push("reader") };
const MangaVibe = { onStart: (fn) => fn(), api, series, reader, setListScope() {}, listsChanged: () => (askedWith = stores.app.params.shelf),
  settingsPage() {}, on: (id, event, fn) => (handlers[event] = fn), t: (s) => s, toast() {} };
const localStorage = { getItem: () => kept, setItem: (k, v) => (kept = v) };
const sessionStorage = { getItem: () => "1", setItem() {} };
const document = { addEventListener: (name, fn) => clicks.push(fn) };
const window = { addEventListener: (name, fn) => waiting.push(fn) };
new Function("MangaVibe", "Alpine", "location", "localStorage", "sessionStorage", "document", "window",
  fs.readFileSync(process.argv[2], "utf8"))(MangaVibe, Alpine, location, localStorage, sessionStorage, document, window);
const store = stores.libraries;

function route() {
  const [path, query] = location.hash.slice(1).split("?");
  Object.assign(stores.app, { view: path.split("/")[1] || "home", params: Object.fromEntries(new URLSearchParams(query)) });
}
// what the app does after the address changed, until it stays the same
async function settle() {
  for (let before = null, i = 0; before !== location.hash; i++) {
    assert.ok(i < 5, "the address keeps changing");
    before = location.hash;
    route();
    effects.forEach((fn) => fn());
    await new Promise((ok) => setTimeout(ok));
  }
}
// the password dialog, with the right password
const unlock = () => go(() => Object.assign(parts.libraryUnlock(), { password: "pw" }).submit());
async function open(hash, last = null, list = [{ id: 1 }, { id: 2 }, { id: 3, has_password: true, locked: true }]) {
  Object.assign(store, { list: [], picked: +last || 0, unlock: { open: false } });
  Object.assign(stores.app, { view: null, params: {} });
  [entries, at, shelves, kept] = [[hash], 0, list, last];
  await handlers.start();
  await settle();
}
const go = async (fn) => { await fn(); await settle(); };
const back = () => go(() => at--);
const shows = (hash, id) => assert.deepEqual([location.hash, store.picked], [hash, id]);

(async () => {
  // no library in the address: the last one, without an entry of its own
  await open("#/library?genre=Isekai&page=2", "2");
  shows("#/library?genre=Isekai&page=2&shelf=2", 2);
  assert.equal(entries.length, 1);

  for (const view of ["library", "continue"]) {
    // a pick is an entry, and Back returns to the one before; the filters stay, the page doesn't
    await open(`#/${view}?q=a&page=3`);
    await go(() => store.choose(2));
    shows(`#/${view}?q=a&shelf=2`, 2);
    await go(() => store.choose(1));
    await back();
    shows(`#/${view}?q=a&shelf=2`, 2);
    await back();
    shows(`#/${view}?q=a&page=3&shelf=`, 0);
  }
  // from another page: the Library
  await open("#/");
  await go(() => store.choose(2));
  shows("#/library?shelf=2", 2);
  // the menu's Library, pressed there: nothing new
  const link = { getAttribute: () => "#/library" };
  await go(() => clicks.forEach((fn) => fn({ target: { closest: () => link }, preventDefault() {} })));
  assert.equal(entries.length, 2);

  // gone, not shared or not a number: All, and the last pick isn't changed by it
  for (const dead of ["99", "x"]) {
    await open("#/library", "2");
    await go(() => (location.hash = `#/library?shelf=${dead}`));
    shows("#/library?shelf=", 0);
    await open(`#/library?shelf=${dead}`, "2");
    shows("#/library?shelf=", 0);
    assert.equal(kept, "2");
  }
  await open("#/library?shelf=", "2");  // All, asked for
  assert.equal(kept, "0");

  // locked: asks, with what's shown in the address until it's open
  await open("#/library?shelf=3&q=a", "2");
  shows("#/library?shelf=2&q=a", 2);
  assert.deepEqual([store.unlock.open, store.unlock.id], [true, 3]);
  await unlock();
  shows("#/library?shelf=3&q=a", 3);
  assert.equal(entries.length, 1);
  // "Lock now" goes to All and doesn't ask at once; the last pick is kept. The lists load once the app knows
  shelves[2].locked = true;
  await go(() => store.lockNow());
  shows("#/library?shelf=&q=a", 0);
  assert.deepEqual([store.unlock.open, kept, askedWith], [false, "3", ""]);
  // Back while it asks: the page gone to keeps its entry
  await open("#/");
  await go(() => (location.hash = "#/library?shelf=3"));
  await back();
  await unlock();
  shows("#/library?shelf=3", 3);
  assert.deepEqual(entries, ["#/", "#/library?shelf=3"]);
  // the right password, but the list doesn't load after it: not asked again
  await open("#/library");
  await go(() => store.choose(3));
  offline = true;
  await unlock();
  offline = false;
  shows("#/library?shelf=3", 3);
  assert.equal(store.unlock.open, false);

  // its time unlocked runs out (#636): the page goes to All and asks, and the password leads back to where it was
  const timed = () => [{ id: 1 }, { id: 2 }, { id: 3, has_password: true, locked: false, open_for: 0 }];
  const runOut = () => go(async () => {
    shelves[2].locked = true;
    // the clock is a little behind the timer, as in browsers: it still has to lock
    const now = Date.now;
    Date.now = () => now() - 20;
    await new Promise((ok) => setTimeout(ok, 1200));
    Date.now = now;
  });
  await open("#/library?shelf=3&q=a", null, timed());
  shows("#/library?shelf=3&q=a", 3);
  await runOut();
  shows("#/library?shelf=&q=a", 0);
  assert.deepEqual([store.unlock.open, store.unlock.id], [true, 3]);
  await unlock();
  shows("#/library?shelf=3&q=a", 3);
  // a series or a book of it is loaded again, which asks; another library's, and any other page, isn't
  for (const [address, shelf, book, asked] of [["#/series/7", 3, null, ["series"]], ["#/series/7", 2, null, []],
    ["#/read/9", null, { book: 9 }, ["reader"]], ["#/", null, null, []]]) {
    loaded.length = 0;
    series.s = { plugin_data: { libraries: { shelf: { id: shelf } } } };
    reading = book;
    await open(address, null, timed());
    await runOut();
    assert.deepEqual([loaded, store.unlock.open, location.hash], [asked, false, address]);
  }
  reading = null;
  // on another page the series shown last goes from memory, so Back to it asks the server; another library's stays
  for (const [shelf, kept] of [[3, false], [2, true]]) {
    loaded.length = 0;
    Object.assign(series, { s: { plugin_data: { libraries: { shelf: { id: shelf } } } }, loadedFor: "7|" });
    await open("#/", null, timed());
    await runOut();
    assert.deepEqual([!!series.s, series.loadedFor, loaded], [kept, kept ? "7|" : null, []]);
  }
  series.s = null;
  // unlocked again meanwhile in another tab: nothing happens
  await open("#/library?shelf=3", null, timed());
  shelves[2].open_for = 900;
  await new Promise((ok) => setTimeout(ok, 1100));
  shows("#/library?shelf=3", 3);
  assert.equal(store.unlock.open, false);
  shelves[2].open_for = null;
  await store.load();  // no timer left

  // a single library isn't in the address
  await open("#/library?shelf=1&q=a", null, [{ id: 1 }]);
  shows("#/library?q=a", 1);
  // nor touched while the plugin is off
  await open("#/library?shelf=2", null, []);
  shows("#/library?shelf=2", 0);
})().catch((e) => { console.error(e); process.exit(1); });
