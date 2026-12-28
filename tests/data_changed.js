// The one signal for "this changed" (#646) and what the library and the series page do on it, run by
// tests/test_data_changed.py: node data_changed.js <folder of the app's scripts>
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const read = (name) => fs.readFileSync(path.join(process.argv[2], name), "utf8");
function part(file, from, to) {
  const src = read(file), a = src.indexOf(from), b = src.indexOf(to, a);
  assert.ok(a > 0 && b > a, from);
  return src.slice(a, b);
}
const tick = () => new Promise((ok) => setTimeout(ok, 0));

// Alpine's effects, the simple way: all of them run again once what's running is done
const effects = [];
const app = { view: "library", id: null, params: {}, query: "", brand: { title: "" }, listKey: "", changes: { series: 0, progress: 0, lists: 0, settings: 0 } };
const Alpine = { store: () => app, effect: (fn) => { effects.push(fn); fn(); }, nextTick: tick };
async function flush() {
  await tick();
  effects.forEach((fn) => fn());
  await tick();
}
const { dataChanged, onDataChanged, watchValue } = new Function("Alpine",
  `${read("changes.js")}; return { dataChanged, onDataChanged, watchValue };`)(Alpine);

const pageLoader = new Function("LOAD_TIMEOUT", `${read("loader.js")}; return pageLoader;`)(1);
const asked = [];
const api = (url) => new Promise((ok, no) => asked.push({ url, ok, no }));
const settings = { title_language: "english" };

async function signal() {
  let n = 0;
  onDataChanged(["series", "lists"], () => n++);
  await flush();
  assert.equal(n, 0);  // not at first
  dataChanged("progress");
  await flush();
  assert.equal(n, 0);
  // several in one go: once
  dataChanged("series"); dataChanged("series"); dataChanged("lists");
  await flush();
  assert.equal(n, 1);
  assert.throws(() => dataChanged("serie"), /Unknown change/);
}

async function library() {
  const make = new Function("Alpine", "watchValue", "onDataChanged", "settings", "api", "document", "innerHeight", "pageLoader",
    `const PAGE_SIZES = [], VISIT_SEED = "1", TIME_ZONE = "", lib = () => ({ sortInfo: {}, dates: [] }), scopeEntries = () => [];
     ${part("library.js", "function libraryController(", "/* ---------------- filter sheet")}; return libraryController();`);
  const page = make(Alpine, watchValue, onDataChanged, settings, api, { getElementById: () => null }, 0, pageLoader);
  page.endSelect = () => {};
  page.init();
  await flush();
  assert.equal(asked.length, 1);

  // the series change while the first cards are on their way: asked again, and the old answer is dropped
  dataChanged("series");
  await flush();
  assert.equal(asked.length, 2);
  asked[0].ok({ items: [{ id: 1 }], next_cursor: null, total: 1 });
  await tick();
  assert.deepEqual([page.items, page.loading], [[], true]);
  asked[1].ok({ items: [{ id: 2 }], next_cursor: null, total: 1 });
  await tick();
  assert.deepEqual([page.items, page.loading], [[{ id: 2 }], false]);

  // a setting that has nothing to do with the list leaves it; the titles' language and the listing don't
  settings.theme = "light";
  dataChanged("settings");
  await flush();
  assert.equal(asked.length, 2);
  settings.title_language = "romaji";
  dataChanged("settings");
  await flush();
  assert.equal(asked.length, 3);
  settings.library_listing = "paged";
  dataChanged("settings");
  await flush();
  assert.equal(asked.length, 4);

  // changed while another page is open: when it's opened again. Read on as well: still loaded once
  app.view = "settings";
  dataChanged("series");
  dataChanged("progress");
  await flush();
  assert.equal(asked.length, 4);
  app.view = "library";
  await flush();
  assert.equal(asked.length, 5);
  asked[4].ok({ items: [{ id: 2 }], next_cursor: null, total: 1 });
  await tick();
  dataChanged("series");
  dataChanged("progress");
  await flush();
  assert.equal(asked.length, 6);
  asked[5].ok({ items: [{ id: 2 }], next_cursor: null, total: 1 });
  await tick();
  // only read on: the cards stay until the new ones are here
  dataChanged("progress");
  await flush();
  assert.deepEqual([asked.length, page.items], [7, [{ id: 2 }]]);
  asked[6].ok({ items: [{ id: 3 }], next_cursor: null, total: 1 });
  await tick();
  assert.deepEqual(page.items, [{ id: 3 }]);
  app.view = null;
  await flush();
}

async function series() {
  const Bookcase = { DEFAULTS: {}, look: () => ({}) };
  const make = new Function("Alpine", "onDataChanged", "settings", "Bookcase", "window", "pageLoader",
    `${part("series.js", "function seriesController(", "    show(id, tab) {")} }; }; return seriesController();`);
  const page = make(Alpine, onDataChanged, settings, Bookcase, { addEventListener() {} }, pageLoader);
  let shown = 0, reloads = 0;
  Object.assign(page, { show: () => shown++, reload: () => reloads++, loadedFor: "7|" });
  page.init();
  await flush();

  // elsewhere: any change makes it load again when it's opened, and nothing before that
  for (const kind of ["series", "progress", "lists", "settings"]) {
    page.loadedFor = "7|";
    dataChanged(kind);
    await flush();
    assert.deepEqual([page.loadedFor, reloads], [null, 0], kind);
  }
  // open: again after reading and for the settings, not for its own changes
  Object.assign(app, { view: "series", id: "7" });
  await flush();
  assert.ok(shown > 0);
  for (const [kind, n] of [["series", 0], ["lists", 0], ["progress", 1], ["settings", 2]]) {
    page.loadedFor = "7|";
    dataChanged(kind);
    await flush();
    assert.deepEqual([page.loadedFor, reloads], ["7|", n], kind);
  }
}

signal().then(library).then(series).catch((e) => { console.error(e); process.exit(1); });
