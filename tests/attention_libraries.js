// Needs attention of one library (#634): attentionView's part, run by tests/test_attention_libraries.py:
// node attention_libraries.js <app.js>
const assert = require("node:assert");
const fs = require("node:fs");

const src = fs.readFileSync(process.argv[2], "utf8");
const from = src.indexOf("function attentionAddress("), to = src.indexOf("/* ---------------- settings ---------------- */", from);
assert.ok(from > 0 && to > from);

const app = { admin: true, showIgnored: false, att: null, attPage: null };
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
  `${src.slice(from, to)}; return { attentionView, attentionAsk };`)(LISTS, location, () => {}, null, null);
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
})().catch((e) => { console.error(e); process.exit(1); });
