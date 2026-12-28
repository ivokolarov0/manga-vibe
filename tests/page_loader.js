// The shared page loader (#646) and Continue reading on it, run by tests/test_page_loader.py:
// node page_loader.js <folder of the app's scripts>
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const read = (name) => fs.readFileSync(path.join(process.argv[2], name), "utf8");
const pageLoader = new Function("LOAD_TIMEOUT", `${read("loader.js")}; return pageLoader;`)(30000);
const ReadPlaces = new Function(`${read("places.js")}; return ReadPlaces;`)();

// a request answered by hand
function request() {
  const r = {};
  r.promise = new Promise((ok, no) => Object.assign(r, { ok, no }));
  return r;
}

async function loader() {
  const l = pageLoader(), page = { data: "old", loading: false, failed: "" };
  const show = (answer) => { page.data = answer; };
  const state = () => [page.data, page.loading, page.failed];

  // what's shown stays until the answer is here; each request gets the timeout
  let a = request(), opts;
  let done = l.load(page, (o) => { opts = o; return a.promise; }, show);
  assert.deepEqual([state(), opts], [["old", true, ""], { timeout: 30000 }]);
  a.ok("new");
  assert.equal(await done, true);
  assert.deepEqual(state(), ["new", false, ""]);

  // a failed one says why and leaves the data; the error stays until trying again worked
  a = request();
  done = l.load(page, () => a.promise, show);
  a.no(new Error("Too long"));
  assert.equal(await done, false);
  assert.deepEqual(state(), ["new", false, "Too long"]);
  a = request();
  done = l.load(page, () => a.promise, show);
  assert.deepEqual(state(), ["new", true, "Too long"]);
  a.ok("again");
  await done;
  assert.deepEqual(state(), ["again", false, ""]);

  // the page turns an answer down (it will load again): still loading
  assert.equal(await l.load(page, async () => "old news", () => false), false);
  assert.deepEqual(state(), ["again", true, ""]);

  // late: an older load's answer or error changes nothing, before the newest is here or after it
  for (const late of ["ok", "no"]) {
    for (const lateFirst of [true, false]) {
      const older = request(), newer = request(), value = `${late} ${lateFirst}`;
      const before = page.data;
      const one = l.load(page, () => older.promise, show), two = l.load(page, () => newer.promise, show);
      if (lateFirst) {
        older[late](new Error("late"));
        assert.equal(await one, false);
        assert.deepEqual(state(), [before, true, ""]);  // still waiting for the newest
      }
      newer.ok(value);
      assert.equal(await two, true);
      older[late](new Error("late"));
      assert.equal(await one, false);
      assert.deepEqual(state(), [value, false, ""]);
    }
  }

  // one that throws before it asks is a failed load too, not one that never ends
  assert.equal(await l.load(page, () => { throw new Error("No address"); }, show), false);
  assert.deepEqual(state().slice(1), [false, "No address"]);
}

async function continueReading() {
  const src = read("home.js"), from = src.indexOf("function continueController(");
  const to = src.indexOf("/* ---------------- home ---------------- */", from);
  assert.ok(from > 0 && to > from);
  const app = { view: "continue", listKey: "A" }, asked = [];
  const make = new Function("ReadPlaces", "pageLoader", "Alpine", "document", "t", "scopeParam", "api",
    `let unsaved = []; ${src.slice(from, to)}
     return { page: continueController(), save: (places) => { unsaved = places; } };`);
  const { page, save } = make(ReadPlaces, pageLoader, { store: () => app }, {}, (s) => s, () => "shelf=3", (url, opts) => {
    const r = request();
    asked.push({ ...r, ok: r.ok, no: r.no, url, opts });
    return r.promise;
  });
  const card = (id) => ({ id, book_count: 2, unread_count: 2, reading_status: "reading", continue: { book_id: id, page: 0 } });

  // the first load fails: the page can say so, and Try again works
  let done = page.load();
  assert.deepEqual([asked[0].url, asked[0].opts], ["/api/continue-reading?shelf=3", { timeout: 30000 }]);
  asked[0].no(new Error("No connection"));
  await done;
  assert.deepEqual([page.items, page.failed], [null, "No connection"]);
  done = page.load();
  asked[1].ok([card(1)]);
  await done;
  assert.deepEqual([page.items.map((s) => s.id), page.failed], [[1], ""]);

  // elsewhere nothing is asked; back on the page the old cards show until the new ones are here
  app.view = "home";
  await page.load();
  assert.equal(asked.length, 2);
  app.view = "continue";
  done = page.load();
  assert.deepEqual([page.items.map((s) => s.id), page.loading], [[1], true]);
  asked[2].ok([card(2), card(1)]);
  await done;
  assert.deepEqual(page.items.map((s) => s.id), [2, 1]);

  // an answer from before the reader's saves began or ended isn't shown: another load follows (#643)
  done = page.load();
  save([{ series_id: 1 }]);
  asked[3].ok([]);
  await done;
  assert.deepEqual([page.items.map((s) => s.id), page.loading], [[2, 1], true]);
  save([]);
  done = page.load();
  asked[4].no(new Error("No connection"));
  await done;
  assert.deepEqual([page.items.map((s) => s.id), page.loading, page.failed], [[2, 1], false, "No connection"]);

  // another library: the old one's cards and error go at once, also for the reader's places, and a failed load says so
  app.listKey = "B";
  done = page.load();
  assert.deepEqual([page.items, page.loading, page.failed], [null, true, ""]);
  page.showPlaces([]);
  assert.equal(page.items, null);
  asked[5].no(new Error("Too long"));
  await done;
  assert.deepEqual([page.items, page.loading, page.failed], [null, false, "Too long"]);
}

// a controller of one of the app's scripts, with the app around it made up; its requests are answered by hand (asked)
function controller(file, name, more = {}) {
  const src = read(file), from = src.indexOf(`function ${name}(`), next = src.indexOf("\n/* ----------------", from);
  const to = next < 0 ? src.length : next;  // the end of its section
  assert.ok(from > 0, name);
  const app = { view: "", id: null, params: {}, query: "", brand: {}, changes: { lists: 0, series: 0 } }, asked = [], said = [], refused = [];
  const given = {
    pageLoader, Alpine: { store: () => app, nextTick: async () => {} }, settings: {}, unsaved: [], innerHeight: 800, scrollY: 0,
    document: { getElementById: () => null }, window: { addEventListener() {} }, toast: (s) => said.push(s),
    MangaVibe: { denied: (e, retry) => { if (e.status === 403) refused.push(retry); } }, ReadPlaces: { series() {} },
    Bookcase: { DEFAULTS: {}, look: () => ({}) }, PAGE_SIZES: [], STATUS_LABELS: {}, t: (s) => s, TIME_ZONE: "", scopeEntries: () => [],
    lib: () => ({ sortInfo: {}, dates: [] }), clearTimeout() {}, setTimeout: () => 0,
    api: (url, opts) => { const r = request(); asked.push({ ...r, url, opts }); return r.promise; }, ...more,
  };
  const page = new Function(...Object.keys(given), `${src.slice(from, to)}; return ${name}();`)(...Object.values(given));
  return { page, app, asked, said, refused };
}
const settle = () => new Promise((ok) => setTimeout(ok, 0));
const error = (message, status) => Object.assign(new Error(message), { status });

async function library() {
  const { page, app, asked, refused } = controller("library.js", "libraryController");
  const ids = () => page.items.map((s) => s.id);
  const list = (from, to, next) => ({ items: Array.from({ length: to - from }, (_, i) => ({ id: from + i })), next_cursor: next, total: 90 });
  app.view = "library";

  // the first cards fail: Try again, which scrolling doesn't press; the error stays until it worked
  page.sync();
  assert.deepEqual([asked[0].opts, page.loading], [{ timeout: 30000 }, true]);
  asked[0].no(error("Too long"));
  await settle();
  await page.loadMore();
  assert.deepEqual([asked.length, page.failed, page.loading], [1, "Too long", false]);
  page.retry();
  assert.deepEqual([page.failed, page.loading], ["Too long", true]);
  asked[1].ok(list(0, 60, 60));
  await settle();
  assert.deepEqual([page.items.length, page.failed, page.done], [60, "", false]);

  // back from reading while the next cards are on their way: only the reload counts, no card is there twice
  page.loadMore();
  page.stale = true;
  page.refresh();
  asked[3].ok(list(0, 60, 60));
  await settle();
  asked[2].ok(list(60, 90, null));
  await settle();
  assert.deepEqual([ids().length, new Set(ids()).size, page.cursor, page.done, page.loading], [60, 60, 60, false, false]);

  // that reload fails: the cards stay without a word, and it's tried again the next time
  page.stale = true;
  page.refresh();
  asked[4].no(error("No connection"));
  await settle();
  assert.deepEqual([ids().length, page.failed, page.stale, page.loading], [60, "", true, false]);

  // refused: the cards go, and the plugin that asks for the password can go on
  page.refresh();
  asked[5].no(error("Locked", 403));
  await settle();
  assert.deepEqual([ids(), page.failed, refused.length], [[], "Locked", 1]);
  refused[0]();
  asked[6].ok(list(0, 60, 60));
  await settle();
  assert.deepEqual([ids().length, page.failed], [60, ""]);

  // the end of the list is on the screen: more come by themselves, but not once another page is open
  page.end = { getBoundingClientRect: () => ({ top: 0 }) };
  page.loadMore();
  app.view = "home";
  asked[7].ok(list(60, 70, 70));
  await settle();
  assert.equal(asked.length, 8);
  app.view = "library";
  page.loadMore();
  asked[8].ok(list(70, 80, 80));
  await settle();
  assert.equal(asked.length, 10);
}

async function series() {
  const { page, app, asked, said, refused } = controller("series.js", "seriesController");
  page.watchBadges = () => {};
  const open = (id, tab) => {
    Object.assign(app, { view: "series", id, params: { tab } });
    page.show(id, tab);
  };
  // a load asks for the series, its books and (not on the Files tab) the bookcase
  const answer = (from, id, files = false) => {
    asked[from].ok({ id, title: `Series ${id}` });
    asked[from + 1].ok([]);
    if (!files) asked[from + 2].ok({ items: [], total: 0 });
    return settle();
  };

  // the first load fails: says why, and Try again; nothing of another series is left
  open("7", "");
  assert.ok(asked.length === 3 && asked.every((r) => r.opts.timeout === 30000));
  asked[0].no(error("Too long"));
  await settle();
  assert.deepEqual([page.s, page.error, page.loading, page.loadedFor], [null, "Too long", false, null]);
  page.reload();
  assert.deepEqual([page.error, page.loading], ["Too long", true]);
  await answer(3, 7);
  assert.deepEqual([page.s.id, page.error, page.loading, page.loads], [7, "", false, 1]);

  // a reload fails: the page stays and it's said; opened again, it's tried again
  page.reload();
  asked[6].no(error("No connection"));
  await settle();
  assert.deepEqual([page.s.id, page.error, page.failed, said], [7, "", "No connection", ["No connection"]]);
  open("7", "");
  assert.equal(asked.length, 12);
  await answer(9, 7);
  assert.equal(page.failed, "");

  // another series: the old one goes at once, and its late answer is dropped
  page.reload();
  open("8", "");
  assert.equal(page.s, null);
  await answer(15, 8);
  await answer(12, 7);
  assert.deepEqual([page.s.id, page.loads], [8, 3]);

  // its Files tab can't be loaded: that's said in the page, as the books shown aren't what was asked for
  open("8", "files");
  asked[18].no(error("No connection"));
  await settle();
  assert.deepEqual([page.s, page.error], [null, "No connection"]);
  page.reload();
  await answer(20, 8, true);
  assert.deepEqual([page.s.id, page.tab, page.bookcase], [8, "files", null]);

  // gone, or refused now: it goes, and a plugin may ask for the password
  page.reload();
  asked[22].no(error("Locked", 403));
  await settle();
  assert.deepEqual([page.s, page.error, refused.length, said.length], [null, "Locked", 1, 1]);
  refused[0]();
  await answer(24, 8, true);
  page.reload();
  asked[26].no(error("Not found", 404));
  await settle();
  assert.deepEqual([page.s, page.error], [null, "Not found"]);
}

async function home() {
  const layer ={ loaded: (x) => x };
  const { page, app, asked } = controller("home.js", "homeController",
    { ReadPlaces: { layer: () => layer }, t: (s) => s });
  app.view = "home";
  // the first load fails: said until trying again worked. A later one that fails leaves the rows, without a word
  page.load();
  assert.deepEqual(asked[0].opts, { timeout: 30000 });
  asked[0].no(error("No connection"));
  await settle();
  assert.deepEqual([page.sections, page.failed, page.loading], [null, "No connection", false]);
  page.load();
  assert.deepEqual([page.failed, page.loading], ["No connection", true]);
  asked[1].ok({ sections: [1] });
  await settle();
  assert.deepEqual([page.sections, page.failed], [[1], ""]);
  page.load();
  asked[2].no(error("No connection"));
  await settle();
  assert.deepEqual([page.sections, page.failed, page.loading], [[1], "", false]);
  // two at once: the late one is dropped
  page.load();
  page.load();
  asked[4].ok({ sections: [2] });
  asked[3].ok({ sections: [3] });
  await settle();
  assert.deepEqual(page.sections, [2]);
}

async function dialogs() {
  // the folder picker: a folder that can't be opened leaves the list before it, and Try again asks for that one
  let made = controller("dialogs.js", "folderPicker"), page = made.page, asked = made.asked;
  page.open("");
  asked[0].ok({ path: "", parent: null, dirs: [{ path: "/a" }] });
  await settle();
  page.open("/a");
  asked[1].no(error("Can't open this folder", 403));
  await settle();
  assert.deepEqual([page.path, page.dirs.length, page.failed, page.wanted], ["", 1, "Can't open this folder", "/a"]);
  page.open("/b");  // quick clicks: the last one counts, and the error was about another folder
  assert.equal(page.failed, "");
  page.open("/c");
  asked[3].ok({ path: "/c", parent: "/", dirs: [] });
  asked[2].ok({ path: "/b", parent: "/", dirs: [] });
  await settle();
  assert.deepEqual([page.path, page.loading], ["/c", false]);

  // the filter sheet: each list shows as it comes; one that fails says so instead of "no genres yet"
  made = controller("library.js", "filterSheet", { LETTERS: [], scopeParam: () => "shelf=3", getList: () => [] });
  page = made.page;
  asked = made.asked;
  page.$store = { app: { lib: { names: [["author", "Author", "/api/authors"], ["own", "Own", ""]], dates: [] }, query: "" } };
  page.load();
  assert.deepEqual(asked.map((r) => r.url), ["/api/tags?shelf=3", "/api/authors?shelf=3"]);
  asked[1].ok([{ name: "A", count: 1 }]);
  await settle();
  assert.deepEqual([page.nameLists.author.length, page.nameLists.own, page.tagsLoaded, page.loading], [1, [], false, true]);
  asked[0].no(error("No connection"));
  await settle();
  assert.deepEqual([page.tagsLoaded, page.failed, page.loading], [false, "No connection", false]);
  page.load();
  page.load();  // opened again in another library while the lists are on their way
  asked[4].ok([{ name: "Horror", kind: "genre", count: 2 }]);
  asked[5].ok([]);
  asked[2].ok([]);
  asked[3].ok([{ name: "Old", count: 1 }]);
  await settle();
  assert.deepEqual([page.genres.length, page.nameLists.author, page.failed, page.loading], [1, [], "", false]);
}

// the counts and the open list's page of Needs attention, and the number on Settings
async function attention() {
  const src = read("app.js"), from = src.indexOf("  const attLoader = "), to = src.indexOf("  queueMicrotask(async () => {", from);
  assert.ok(from > 0 && to > from);
  const app = { admin: true, view: "home", showIgnored: false, att: null, attPage: null, attError: "", attLoading: false, attentionCount: 0 };
  const asked = [];
  let ask = null;
  const refresh = new Function("pageLoader", "Alpine", "document", "attentionAsk", "api",
    `${src.slice(from, to)}; return refreshAttentionCount;`)(pageLoader, { store: () => app }, {}, () => ask,
    (url, opts) => { const r = request(); asked.push({ ...r, url, opts }); return r.promise; });

  // elsewhere only the number, and an error there is nobody's business
  refresh();
  asked[0].no(error("No connection"));
  await settle();
  assert.deepEqual([asked[0].url, app.attError, app.attLoading], ["/api/attention/count", "", false]);

  // on the page: why it isn't here, until it worked
  Object.assign(app, { view: "settings" });
  ask = { list: "gaps", part: "", page: 1 };
  refresh();
  asked[1].no(error("No connection"));
  await settle();
  assert.deepEqual([app.attPage, app.attError], [null, "No connection"]);
  refresh();
  assert.deepEqual([app.attError, app.attLoading], ["No connection", true]);
  asked[2].ok({ rows: [1], page: 1, pages: 1, count: 4, counts: {} });
  await settle();
  assert.deepEqual([app.attPage.rows, app.attError, app.attLoading, app.attentionCount], [[1], "", false, 4]);

  // only the list's plugin failed: the counts are here. Another list: that error was about this one
  refresh();
  asked[3].ok({ error: "Broken", count: 5, counts: {} });
  await settle();
  assert.deepEqual([app.attPage, app.attError, app.attentionCount], [null, "Broken", 5]);
  ask = { list: "errors", part: "", page: 1 };
  const old = refresh();
  assert.equal(app.attError, "");
  // asked again: the late answer is dropped, and whoever waits, waits for the newest
  let done = false;
  old.then(() => { done = true; });
  refresh();
  asked[4].ok({ rows: [8], page: 1, pages: 1, count: 8, counts: {} });
  await settle();
  assert.deepEqual([done, app.attPage, app.attentionCount], [false, null, 5]);
  asked[5].ok({ rows: [9], page: 1, pages: 1, count: 9, counts: {} });
  await settle();
  assert.deepEqual([done, app.attPage.rows, app.attentionCount], [true, [9], 9]);
}

// Settings → Plugins → Get more: why there are no plugins, when that's not because the sources list none
async function pluginSources() {
  const src = read("settings.js"), from = src.indexOf("    async loadAvailable("), to = src.indexOf("    async addSource(", from);
  assert.ok(from > 0 && to > from);
  const asked = [], said = [];
  const page = new Function("availLoader", "api", "toast", "t",
    `return { avail: { loaded: false, sources: [], plugins: [] }, availBusy: false, availError: "", ${src.slice(from, to)} };`)(
    pageLoader({ loading: "availBusy", failed: "availError" }),
    (url, opts) => { const r = request(); asked.push({ ...r, url, opts }); return r.promise; }, (s) => said.push(s), (s) => s);

  // the list doesn't come, and the server may take its time
  page.loadAvailable();
  assert.equal(asked[0].opts, undefined);
  asked[0].no(error("No connection"));
  await settle();
  assert.deepEqual([page.avail.loaded, page.availWhy, page.availBusy], [false, "No connection", false]);

  // it comes, but the server couldn't read a source
  page.loadAvailable();
  asked[1].ok({ sources: [{ name: "MangaVibe", error: "GitHub can't be reached" }, { name: "Mine", error: null }], plugins: [] });
  await settle();
  assert.deepEqual([page.avail.loaded, page.availWhy], [true, "MangaVibe: GitHub can't be reached"]);

  // with plugins from another one there's something to show; and sources that list none aren't a problem
  page.loadAvailable(true);
  asked[2].ok({ sources: [{ name: "MangaVibe", error: "GitHub can't be reached" }], plugins: [{ id: "a" }] });
  await settle();
  assert.deepEqual([asked[2].url, page.availWhy, said], ["/api/plugins/available?refresh=1", "", ["MangaVibe: GitHub can't be reached"]]);
  page.loadAvailable(true);
  asked[3].ok({ sources: [{ name: "MangaVibe", error: null }], plugins: [] });
  await settle();
  assert.equal(page.availWhy, "");

  // a refresh that fails leaves what's there, with a message
  page.avail.plugins = [{ id: "a" }];
  page.loadAvailable(true);
  asked[4].no(error("No connection"));
  await settle();
  assert.deepEqual([page.avail.plugins.length, page.availWhy, said.at(-1)], [1, "", "No connection"]);
}

loader().then(continueReading).then(library).then(series).then(home).then(dialogs).then(attention).then(pluginSources).catch((e) => { console.error(e); process.exit(1); });
