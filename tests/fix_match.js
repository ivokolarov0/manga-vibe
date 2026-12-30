// Fix match shows only the newest search, and a late answer leaves a newer dialog alone: fixMatch, run by
// tests/test_fix_match.py: node fix_match.js <dialogs.js>
const assert = require("node:assert");
const fs = require("node:fs");

const src = fs.readFileSync(process.argv[2], "utf8");
const asked = [], said = [], dropped = [];
let refreshing = Promise.resolve();  // the lists' answer
let deaf = false;  // the next requests answer although they were aborted, as one whose answer just came does
// a request answered by hand; an aborted one fails, as fetch does
const api = (url, opts = {}) => new Promise((ok, no) => {
  asked.push({ url, method: opts.method, body: opts.body, signal: opts.signal, ok, no });
  if (!deaf) opts.signal?.addEventListener("abort", () => no(Object.assign(new Error("aborted"), { name: "AbortError" })));
});
const { fixMatch } = new Function("api", "t", "toast", "scoreCls", "creatorsText", "countText", "dataChanged", "refreshAttentionCount",
  "dropAttentionRows",
  `${src}; return { fixMatch };`)(api, (s, v) => s.replace(/\{(\w+)\}/g, (_, k) => v?.[k]), (m) => said.push(m), null,
  (c) => c.map((p) => p.name).join(), () => "", () => {}, () => refreshing, (ids) => dropped.push(...ids));

const source = (id, available = true) => ({ id, available });
const app = { fix: { open: false }, fixing: [], providers: [], providerName: (id) => id };
const view = fixMatch();
view.$store = { app };
let opened;
view.$watch = (_, fn) => { opened = fn; };
view.init();
const settle = () => new Promise((done) => setImmediate(done));
const last = () => asked.at(-1);
const found = (id, creators = []) => [{ provider_id: id, title: id, creators }];
const titles = () => view.results?.map((c) => c.title);
const down = () => Object.assign(new Error("down"), { status: 503 });
const series = (id, name = `Series ${id}`) => ({ id, folder_name: name, metadata_sources: ["a", "b", "c"] });
const every = [source("a"), source("b"), source("c")];
const open = (id, onDone) => { app.fix = { open: true, seriesId: id, onDone }; opened(true); return asked.slice(-2); };
const close = () => { app.fix.open = false; opened(false); };
const load = async ([s, providers], id, name) => { s.ok(series(id, name)); providers.ok(every); await settle(); };

(async () => {
  // pressed twice: the first request is dropped, and an answer that comes anyway isn't shown
  await load(open(1), 1);
  assert.deepEqual([last().body, view.searching], [{ query: "Series 1", provider: "a" }, true]);
  const first = last();
  view.q = "y";
  view.search();
  assert.equal(first.signal.aborted, true);
  await settle();
  assert.deepEqual([view.searching, view.error, last().body.query, last().signal.aborted], [true, "", "y", false]);
  last().ok(found("new"));
  await settle();
  assert.deepEqual([titles(), view.searching], [["new"], false]);
  deaf = true;
  for (const answer of [(r) => r.ok(found("old")), (r) => r.no(down())]) {
    view.search();
    const late = last();
    view.search();
    answer(late);
    await settle();
    assert.deepEqual([titles(), view.searching, view.error], [["new"], true, ""]);
  }
  deaf = false;

  // searched again in the same source: what's there stays until the answer; another source's goes at once
  assert.deepEqual(titles(), ["new"]);
  view.setProvider("b");
  assert.equal(view.results, null);

  // the authors: one still being looked up isn't asked for again by a newer search
  const two = () => [...found("1", null), ...found("2", null), ...found("3", null)];
  const authors = () => asked.filter((r) => r.url.startsWith("/api/metadata/creators"));
  const lines = () => view.results.map((c) => view.creatorsLine(c));
  last().ok(two());
  await settle();
  assert.equal(authors().length, 1);
  view.search();
  last().ok(two());
  await settle();
  assert.deepEqual([authors().length, lines()], [1, Array(3).fill("Looking up the author…")]);
  authors()[0].ok([{ name: "Someone" }]);
  await settle();
  assert.deepEqual([authors().length, lines()[0]], [2, "Author: Someone"]);
  // one that can't be had isn't "unknown", and with the source down the rest aren't asked for
  authors()[1].no(down());
  await settle();
  assert.deepEqual([authors().length, lines()], [2, ["Author: Someone", "", ""]]);
  view.search();
  last().ok(two());
  await settle();
  authors()[2].ok([]);
  await settle();
  assert.deepEqual([authors().length, lines().slice(0, 2)], [4, ["Author: Someone", "Author unknown"]]);
  authors()[3].ok([]);

  // offline: another source that can be reached is tried, unless something else was searched meanwhile
  view.setProvider("a");
  last().no(down());
  await settle();
  assert.deepEqual([last().url, view.searching], ["/api/providers", true]);
  last().ok([source("a", false), source("b", false), source("c")]);
  await settle();
  assert.deepEqual([view.provider, last().body.provider, view.searching], ["c", "c", true]);
  last().no(down());  // only once
  await settle();
  assert.deepEqual([view.provider, view.searching, view.error], ["c", false, "down"]);
  view.setProvider("b");
  last().no(down());
  await settle();
  assert.equal(last().url, "/api/providers");
  view.setProvider("b");
  const count = asked.length;
  await settle();
  assert.deepEqual([asked.length, view.provider, last().body.provider], [count, "b", "b"]);

  // closed while it searches
  const search = last();
  close();
  await settle();
  assert.deepEqual([search.signal.aborted, view.searching, view.error], [true, false, ""]);

  // closed and opened again before the series came: only the last opening counts, and an error of the first is nothing
  for (const late of [(r) => load(r, 1, "Late"), (r) => { r[0].no(new Error("gone")); r[1].ok(every); }]) {
    const before = open(1);
    close();
    const now = open(1);
    await load(now, 1, "Now");
    view.q = "typed";
    const n = asked.length;
    await late(before);
    await settle();
    assert.deepEqual([view.s.folder_name, view.q, asked.length, app.fix.open], ["Now", "typed", n, true]);
    close();
  }

  // Use answers after its dialog was closed and another one opened: that one stays, and the first one's page is told
  const told = [];
  await load(open(1, () => told.push(1)), 1);
  last().ok(found("x"));
  await settle();
  view.use(view.results[0]);
  const use = last();
  assert.deepEqual([use.url, use.body, view.busy], ["/api/series/1/match", { provider: "a", provider_id: "x" }, "x"]);
  close();
  await load(open(2, () => told.push(2)), 2);
  assert.deepEqual([view.busy, app.fixing], [false, [1]]);  // still being matched, for its row in the list
  last().ok(found("z"));
  await settle();
  view.add(view.results[0]);
  use.ok({});
  await settle();
  assert.deepEqual([told, app.fix.open, view.busy, said.at(-1)], [[1], true, "add:z", "Matched: x"]);
  assert.deepEqual([last().method, last().url, app.fixing], ["PUT", "/api/series/2/sources/a", []]);
  last().no(new Error("no"));
  await settle();
  assert.deepEqual([told, app.fix.open, view.busy, said.at(-1)], [[1], true, false, "no"]);
  view.use(view.results[0]);
  assert.deepEqual(app.fixing, [2]);
  last().no(new Error("no"));
  await settle();
  assert.deepEqual(app.fixing, []);

  // two matches of one series, and something else in between: it's matching until the last one is done
  view.use(view.results[0]);
  const one = last();
  view.post("sources/x", "Something else");
  last().no(new Error("no"));
  await settle();
  assert.deepEqual(app.fixing, [2]);
  view.use(view.results[0]);
  last().no(new Error("no"));
  await settle();
  assert.deepEqual(app.fixing, [2]);
  let listed;
  refreshing = new Promise((done) => { listed = done; });
  one.ok({});
  await settle();
  assert.deepEqual([app.fixing, app.fix.open], [[2], false]);  // until the lists are here
  listed();
  await settle();
  assert.deepEqual(app.fixing, []);
  dropped.length = told.length = 0;
  dropped.push(1);
  told.push(1);
  await load(open(2, () => told.push(2)), 2);
  view.post("unmatch", "Metadata removed");
  last().ok({});
  await settle();
  assert.deepEqual([told, app.fix.open], [[1, 2], false]);
  assert.deepEqual(dropped, [1, 2]);  // their rows in Needs attention, whichever dialog was open by then
})().catch((e) => { console.error(e); process.exit(1); });
