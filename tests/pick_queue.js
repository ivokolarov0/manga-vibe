// Several series matched one after another in Needs attention (#666): the rows' states in attentionView, run by
// tests/test_picks.py: node pick_queue.js <attention.js>
const assert = require("node:assert");
const fs = require("node:fs");

const src = fs.readFileSync(process.argv[2], "utf8");
const app = { picks: [], picksLeft: [], fixing: [], view: "settings" }, asked = [], timers = [], document = { hidden: false };
let changed = 0, refreshed = null, said = [];

// a request answered by hand
function request(extra = {}) {
  const r = { ...extra };
  r.promise = new Promise((ok, no) => Object.assign(r, { ok, no }));
  return r;
}
const api = (url, opts = {}) => {
  const r = request({ call: `${opts.method || "GET"} ${url}`, body: opts.body, timeout: opts.timeout });
  asked.push(r);
  return r.promise;
};
const fill = (s, values) => s.replace(/\{(\w+)\}/g, (_, k) => values?.[k]);
const { attentionView, dropAttentionRows } = new Function("Alpine", "document", "api", "t", "tn", "toast", "dataChanged", "refreshAttentionCount",
  "setTimeout", "clearTimeout", "scoreCls", "LOAD_TIMEOUT", "ATT_TABS", `${src}; return { attentionView, dropAttentionRows };`)(
  { store: () => app }, document, api, fill, (one, many, n) => fill(n === 1 ? one : many, { n }), (m) => said.push(m),
  () => changed++, () => (refreshed = request()).promise, (fn) => timers.push(fn), () => { timers.length = 0; }, null, 30000,
  [["matches", "", "", true], ["gaps", "", "", false]]);
const view = attentionView();
view.$store = { app };
view.$nextTick = (fn) => fn();

const settle = () => new Promise((done) => setImmediate(done));
const row = (id) => ({ series_id: id });
const cand = (n) => ({ provider: "anilist", provider_id: String(n) });
// a pick has the candidate's number as its id too
const pick = (id, n, state, error = "") => ({ id: n, series_id: id, ...cand(n), state, error });
const label = (id, n) => view.pickLabel(row(id), cand(n));
const answer = (revision, picks, matched = [], since = 1) => ({ revision, picks, since,
  matched: matched.map((id) => ({ id, title: `Title ${id}` })) });
const last = () => asked.at(-1);
const poll = () => { const fn = timers[0]; timers.length = 0; fn(); return last(); };
// what's said since the last time
const heard = () => { const s = said; said = []; return s; };

(async () => {
  // two pressed right after each other: both rows say so at once, and they're sent in that order
  view.use(row(1), cand(10));
  view.use(row(2), cand(20));
  view.use(row(1), cand(11));  // the first row's buttons are off
  await settle();
  assert.deepEqual([label(1, 10), label(1, 11), label(2, 20), label(3, 30)], ["Waiting…", "Use", "Waiting…", "Use"]);
  assert.deepEqual([1, 2, 3].map((id) => view.rowBusy(row(id))), [true, true, false]);
  assert.equal(view.canCancel(row(1), cand(10)), false);  // the server doesn't have it yet
  assert.deepEqual(asked.map((r) => [r.call, r.body.provider_id, r.timeout]), [["POST /api/series/1/pick", "10", 30000]]);
  last().ok(answer(1, [pick(1, 10, "matching")]));
  await settle();
  assert.equal(last().call, "POST /api/series/2/pick");
  last().ok(answer(2, [pick(1, 10, "matching"), pick(2, 20, "waiting")]));
  await settle();
  assert.deepEqual([label(1, 10), label(2, 20)], ["Matching…", "Waiting…"]);
  assert.deepEqual([view.canCancel(row(1), cand(10)), view.canCancel(row(2), cand(20))], [false, true]);

  // the first is done: its row stays off until the list is here without it; the second keeps its state
  assert.equal(timers.length, 1);
  let r = poll();
  assert.deepEqual([r.call, r.timeout], ["GET /api/metadata/picks", 30000]);
  r.ok(answer(3, [pick(2, 20, "matching")], [10]));
  await settle();
  assert.deepEqual([label(1, 10), view.rowBusy(row(1)), label(2, 20), changed], ["Matching…", true, "Matching…", 1]);
  assert.deepEqual(heard(), ["Matched: Title 10"]);
  refreshed.ok();
  await settle();
  assert.deepEqual([label(1, 10), view.rowBusy(row(1))], ["Use", false]);

  // the second fails: its row says why and can be tried again; nothing is asked any more
  poll().ok(answer(4, [pick(2, 20, "failed", "No answer")], [10]));
  await settle();
  assert.deepEqual([label(2, 20), view.pickOf(row(2), cand(20)).error, view.rowBusy(row(2))], ["Try again", "No answer", false]);
  assert.deepEqual([timers.length, changed], [0, 1]);

  // tried again, then cancelled: that isn't a series done, also when a poll is the first to say it's gone
  view.use(row(2), cand(20));
  await settle();
  assert.equal(label(2, 20), "Waiting…");
  last().ok(answer(5, [pick(2, 20, "waiting")]));
  await settle();
  let focused = 0;
  const polled = poll();
  view.cancelPick(row(2), { nextElementSibling: { focus: () => focused++ } });
  const cancel = last();
  assert.equal(cancel.call, "DELETE /api/series/2/pick");
  polled.ok(answer(6, []));
  await settle();
  assert.deepEqual([label(2, 20), changed], ["Use", 1]);
  cancel.ok(answer(6, []));
  await settle();
  assert.deepEqual([label(2, 20), changed, focused, heard()], ["Use", 1, 1, []]);

  // a poll sent after a pick, that the server answered before it had the pick, and that comes last: old news
  view.use(row(3), cand(30));
  await settle();
  const sent = last();
  view.init.call({ open: true, $watch() {} });
  const old = last();
  assert.equal(old.call, "GET /api/metadata/picks");
  sent.ok(answer(7, [pick(3, 30, "waiting")]));
  await settle();
  old.ok(answer(6, []));
  await settle();
  assert.deepEqual([label(3, 30), timers.length, changed], ["Waiting…", 1, 1]);

  // a tab in the background asks nothing, but goes on later; a poll that fails too
  const before = asked.length;
  document.hidden = true;
  timers.shift()();
  assert.deepEqual([asked.length, timers.length], [before, 1]);
  document.hidden = false;
  poll().no(new Error("No connection"));
  await settle();
  assert.deepEqual([timers.length, label(3, 30), heard()], [1, "Waiting…", []]);

  // skipped (e.g. ignored in another tab), so not matched: nothing is said
  poll().ok(answer(8, []));
  await settle();
  refreshed.ok();
  await settle();
  assert.deepEqual([label(3, 30), changed, heard()], ["Use", 2, []]);

  // several done at once: one message; none over a page that's being read; forgotten in a restart: that's said
  let revision = 9;
  for (const [ids, since, page, says] of [[[40, 41], 1, "library", ["2 series matched"]], [[42], 1, "read", []],
    [[], 100, "read", ["2 series weren't matched, because MangaVibe was restarted. Press Use again."]]]) {
    app.view = "settings";
    view.init.call({ open: true, $watch() {} });
    last().ok(answer(revision++, (ids.length ? ids : [43, 44]).map((n) => pick(n, n, "waiting"))));
    await settle();
    app.view = page;
    poll().ok(answer(revision++, [], ids, since));
    await settle();
    refreshed.ok();
    await settle();
    assert.deepEqual(heard(), says);
  }
  app.view = "settings";

  // no answer: said, the row can be used, and the queue is asked for as the server may have it all the same.
  // The next one is still sent
  view.use(row(4), cand(50));
  view.use(row(5), cand(51));
  await settle();
  last().no(new Error("Too long"));
  await settle();
  assert.deepEqual([heard(), label(4, 50), label(5, 51)], [["Too long"], "Use", "Waiting…"]);
  assert.deepEqual(asked.slice(-2).map((x) => x.call).sort(), ["GET /api/metadata/picks", "POST /api/series/5/pick"]);

  // Fix match is matching a row's series: it says so, and its buttons are off
  app.fixing = [80];
  assert.deepEqual([80, 81].map((id) => [view.matchText(row(id)), view.rowBusy(row(id)), label(id, 1)]),
    [["Matching…", true, "Use"], ["", false, "Use"]]);
  assert.deepEqual([view.matchText(row(5)), view.matchText(row(4))], ["Waiting…", ""]);  // a pick, and one that failed
  let fixed = 0;
  app.openFix = () => fixed++;
  view.fix(row(80));  // can still have the focus, so it can be pressed
  assert.equal(fixed, 0);
  view.fix(row(81));
  assert.equal(fixed, 1);
  app.fixing = [];

  // a matched series' row goes with the message, before the lists' answer; one that was only skipped waits for it
  const open = (list, ids, extra = {}) => Object.assign(app, { attentionCount: 9,
    att: { count: 9, counts: { matches: 7, gaps: 3 }, parts: { 2: { count: 4, counts: { matches: 4 } } } },
    attPage: { list, part: "", page: 1, pages: 2, rows: ids.map((id) => ({ ...row(id), ignored: id === 99 })), ...extra } });
  const shown = () => [app.attPage?.rows.map((r) => r.series_id), app.attentionCount, app.att.count, app.att.counts.matches];
  app.picks = [];
  open("matches", [60, 61, 62]);
  view.init.call({ open: true, $watch() {} });
  last().ok(answer(100, [pick(60, 60, "waiting"), pick(61, 61, "waiting")]));
  await settle();
  poll().ok(answer(101, [], [60]));
  await settle();
  assert.deepEqual(shown(), [[61, 62], 8, 8, 6]);
  // a part's own numbers; another list is left alone, but for a series that's gone; no rows left, but more pages
  open("matches", [70, 71], { part: "2" });
  dropAttentionRows([70]);
  assert.deepEqual([shown(), app.att.parts[2]], [[[71], 8, 8, 6], { count: 3, counts: { matches: 3 } }]);
  open("gaps", [70, 70, 71, 99]);
  dropAttentionRows([70]);
  assert.equal(app.attPage.rows.length, 4);
  dropAttentionRows([70, 99], null);
  assert.deepEqual([shown(), app.att.counts.gaps], [[[71], 9, 9, 7], 1]);  // not an alert, and 99 wasn't counted
  dropAttentionRows([71], null);
  assert.equal(app.attPage, null);
  // in the background the next page isn't loaded: the last row stays
  open("matches", [70]);
  document.hidden = true;
  dropAttentionRows([70]);
  document.hidden = false;
  assert.deepEqual(shown(), [[70], 9, 9, 7]);
  // a Same match group without a deleted series; gone with only one left
  const group = (...ids) => ({ key: `same:${ids}`, members: ids.map(row) });
  open("gaps", [], { rows: [group(1, 2, 3), group(4, 5), group(6, 7)] });
  dropAttentionRows([2, 4], null);
  assert.deepEqual([app.attPage.rows.map((g) => g.members.map((m) => m.series_id)), app.att.counts.gaps], [[[1, 3], [6, 7]], 2]);
  open("matches", [70], { pages: 1 });
  dropAttentionRows([70]);
  assert.deepEqual(app.attPage.rows, []);
})().catch((e) => { console.error(e); process.exit(1); });
