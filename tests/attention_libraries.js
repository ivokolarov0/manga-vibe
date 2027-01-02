// Needs attention of one library (#634): attentionView's part, run by tests/test_attention_libraries.py:
// node attention_libraries.js <attention.js>
const assert = require("node:assert");
const fs = require("node:fs");

const src = fs.readFileSync(process.argv[2], "utf8");

const app = { admin: true, showIgnored: false, att: null, attPage: null, picks: [], picksLeft: [], fixing: [] };
const location = {
  set hash(h) { go(h); },
  replace(h) { go(h); },
};
let address;
function go(h) {
  address = h;
  const [path, query] = h.slice(1).split("?"), [view, sub, sub2] = path.split("/").filter(Boolean);
  Object.assign(app, { view, sub, sub2: sub2 || null, params: Object.fromEntries(new URLSearchParams(query)) });
}
const LISTS = [["errors", "Errors", "", true], ["matches", "Missing", "", true], ["gaps", "Gaps", "", false]];
const { attentionView, attentionAsk } = new Function("ATT_TABS", "location", "scrollTo", "scoreCls", "attCount",
  `${src}; return { attentionView, attentionAsk };`)(LISTS, location, () => {}, null, null);
const view = attentionView();
view.$store = { app };

const parts = { 3: { count: 2, counts: { matches: 2, gaps: 4 }, ignored_counts: { matches: 1 } } };
const all = { count: 7, counts: { errors: 5, matches: 2, gaps: 4 }, ignored_counts: { errors: 3, matches: 1 }, parts };

// opened: all of them, whatever is picked elsewhere
go("#/settings/attention");
assert.deepEqual([view.part, view.kind], ["", null]);
app.att = all;
view.pinList();
assert.equal(address, "#/settings/attention/errors");
assert.deepEqual([view.count("errors"), view.ignoredCount], [5, 3]);

// a library: the open list stays, from its first page, and the lists count its rows only
go("#/settings/attention/matches?page=3");
view.pickPart(3);
assert.equal(address, "#/settings/attention/matches?part=3");
assert.deepEqual(attentionAsk(app), { list: "matches", part: "3", page: 1 });
assert.deepEqual([view.count("errors"), view.count("matches"), view.ignoredCount], [0, 2, 1]);
// each library's number and All's are there while another tab is open; one without rows has 0
assert.deepEqual([view.partCount(""), view.partCount(3), view.partCount(4)], [7, 2, 0]);

// All's rows aren't taken for the library's
app.attPage = { list: "matches", part: "", page: 1, pages: 9, rows: [{}], ignored: false };
assert.deepEqual([view.ready, view.rows, view.pages()], [false, [], 1]);
app.attPage.part = "3";
assert.deepEqual([view.ready, view.pages()], [true, 9]);

// another list and another page are the library's too; All again
view.goPage(2);
assert.equal(address, "#/settings/attention/matches?part=3&page=2");
view.pick("gaps");
assert.equal(address, "#/settings/attention/gaps?part=3");
view.pickPart("");
assert.equal(address, "#/settings/attention/gaps");

// an address with a library but no list: the first one with rows there
go("#/settings/attention?part=3");
view.pinList();
assert.equal(address, "#/settings/attention/matches?part=3");

// no libraries (any more): everything's
app.att = { ...all, parts: undefined };
assert.equal(view.count("errors"), 5);

// whose parts they are: anyone's until the counts are here
app.att = null;
assert.equal(view.splitBy("libraries"), true);
app.att = { ...all, parts_by: "other" };
assert.deepEqual([view.splitBy("libraries"), view.splitBy("other")], [false, true]);

// the password came after the page was left
go("#/library");
view.pickPart(3);
assert.equal(address, "#/library");

// Delete series doesn't ask once another library (or list) was picked while its folder was counted
(async () => {
  for (const [leave, asks] of [[() => {}, 1], [() => view.pickPart(4), 0], [() => view.pick("gaps"), 0]]) {
    let asked = 0;
    go("#/settings/attention/matches?part=3");
    globalThis.api = async () => { leave(); return { can_delete: true, files: 1, size: 1 }; };
    globalThis.kit = { confirm: async () => { asked++; return false; } };
    globalThis.t = globalThis.tn = (s) => s;
    globalThis.MangaVibe = { ui: { fileSize: String } };
    await view.deleteSeries({ series_id: 7, series: "Seven" });
    assert.equal(asked, asks);
  }

  // Put in one folder: a name that's taken is asked for again, with what was typed and why
  go("#/settings/attention/matches");
  const g = { members: [{ series_id: 7, folder: "/m/a" }, { series_id: 8, folder: "/m/b" }] };
  const sent = [], prompts = [], states = [], typed = ["Taken", "Free"];
  globalThis.api = async (path, opts) => {
    states.push(view.mergeState(g));
    if (!opts) return { can_merge: true, name: "[x] Y", root: "/m" };
    sent.push(opts.body);
    if (opts.body.name === "Taken") throw Object.assign(new Error("It's taken"), { status: 400 });
    return { id: 7, folder: "/m/Free", moved: 2 };
  };
  globalThis.kit = { prompt: async (o) => { prompts.push([o.value, o.text]); return typed.shift(); } };
  globalThis.toast = globalThis.dataChanged = () => {};
  globalThis.Alpine = { store: () => app };
  globalThis.refreshAttentionCount = async () => {};
  await view.mergeSeries(g);
  assert.deepEqual(sent, [{ ids: [7, 8], name: "Taken" }, { ids: [7, 8], name: "Free" }]);
  assert.equal(prompts[0][0], "[x] Y");
  assert.deepEqual(prompts[1], ["Taken", "It's taken"]);
  assert.deepEqual(states, ["checking", "moving", "moving"]);
  assert.deepEqual(view.merging, {});
  // cancelled: nothing is sent
  typed.push(null);
  await view.mergeSeries(g);
  assert.equal(sent.length, 2);
  assert.deepEqual(view.merging, {});
  // refused once the page was left: said, not asked again over the page that's open now
  const told = [];
  globalThis.toast = (s) => told.push(s);
  typed.push("Taken", "Never");
  prompts.length = 0;
  const answer = globalThis.api;
  globalThis.api = async (path, opts) => { if (opts) go("#/read/5"); return answer(path, opts); };
  await view.mergeSeries(g);
  assert.deepEqual([prompts.length, told], [1, ["It's taken"]]);
  assert.deepEqual(view.merging, {});

  // Duplicates: Delete file… (#694). The file leaves its card, and with one left the card goes and the counts go down
  const card = (key, sid, ...ids) => ({ key, series_id: sid, series: "S", label: "Ch 1", files: ids.map((id) => ({ book_id: id, file: `${id}.zip` })) });
  const calls = [], keys = () => app.attPage.rows.map((r) => [r.key, r.files.map((f) => f.book_id)]);
  LISTS.push(["duplicates", "Duplicates", "", true]);
  go("#/settings/attention/duplicates");
  app.att = { count: 2, counts: { duplicates: 2 } };
  app.attentionCount = 2;
  app.attPage = { list: "duplicates", part: "", page: 1, pages: 1, ignored: false, rows: [card("a", 7, 1, 2, 3), card("b", 7, 4, 5)] };
  globalThis.document = { hidden: false };
  let answerNow = "files";
  globalThis.askDeleteFiles = async () => { calls.push(view.fileState({ book_id: 1 })); return answerNow; };
  globalThis.api = async (path, opts) => { calls.push([path, opts.body.ids]); return {}; };
  const press = (i, j) => { const d = app.attPage.rows[i]; return view.deleteFile(d, d.files[j]); };
  await press(0, 0);
  assert.deepEqual(calls, [["/api/series/7/books/delete-info", [1]], "asking", ["/api/series/7/books/delete", [1]]]);
  assert.deepEqual([keys(), app.att.counts.duplicates], [[["a", [2, 3]], ["b", [4, 5]]], 2]);
  await press(0, 0);
  assert.deepEqual([keys(), app.att.counts.duplicates, app.att.count, app.attentionCount], [[["b", [4, 5]]], 1, 1, 1]);
  // not confirmed, or it couldn't be deleted: the card stays as it was, and its buttons work again
  calls.length = 0;
  answerNow = null;
  await press(0, 0);
  assert.equal(calls.length, 2);
  answerNow = "files";
  globalThis.api = async (path) => { if (path.endsWith("/delete")) throw Object.assign(new Error("In use"), { status: 500 }); return {}; };
  await press(0, 0);
  assert.equal(told.at(-1), "In use");
  assert.deepEqual([keys(), view.fileDeleting], [[["b", [4, 5]]], {}]);
})().catch((e) => { console.error(e); process.exit(1); });
