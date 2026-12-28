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
  const src = read("app.js"), from = src.indexOf("function continueController(");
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

loader().then(continueReading).catch((e) => { console.error(e); process.exit(1); });
