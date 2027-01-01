// The library's filters on the page, run by tests/test_combine_sources.py: node library_schema.js <app.js> <library.js>
const assert = require("node:assert");
const fs = require("node:fs");

const [app, library] = process.argv.slice(2).map((f) => fs.readFileSync(f, "utf8").replaceAll("\r\n", "\n"));
// from this line to the first "}" at the start of a line
const part = (src, start) => {
  const at = src.indexOf(start);
  assert.ok(at >= 0, `${start} isn't there any more`);
  return src.slice(at, src.indexOf("\n}\n", at) + 3);
};
const code = [part(app, "function deriveLib("), part(app, "let schemaAsked"), part(library, "function filterSheet(")].join("\n");

const store = { lib: null, query: "" };
const answers = [];  // one for each request, given when the test wants
const { load, sheet } = new Function("Alpine", "api", "t", "getList", "pageLoader", "LETTERS",
  `${code}\nreturn { load: loadLibrarySchema, sheet: filterSheet };`)(
  { store: () => store }, () => new Promise((ok, fail) => answers.push({ ok, fail })), (s) => s,
  (p, k) => (p.get(k) || "").split(",").filter(Boolean), () => ({}), []);
const schema = (...ids) => ({ filters: [{ key: "missing", label: "Missing metadata from", kind: "choice", params: ["missing"],
  titled: true, options: ids.map((id) => [id, id.toUpperCase()]) }], params: ["missing"] });

(async () => {
  // two sources switched quickly: the first answer comes last
  const both = [load(), load()];
  answers[1].ok(schema("a"));
  await both[1];
  answers[0].ok(schema("a", "b"));
  await both[0];
  assert.deepEqual(store.lib.groups, [["missing", "Missing metadata from", { a: "A" }, true]]);

  const groups = (query) => {
    store.query = query;
    const s = sheet();
    s.$store = { app: store };
    return s.groups.map(([k, , labels]) => [k, labels]);
  };
  assert.deepEqual(groups(""), [["missing", { a: "A" }]]);
  assert.deepEqual(groups("missing=a,b"), [["missing", { a: "A", b: "b" }]]);  // b is gone, but can be unticked
  const last = load();
  answers[2].ok(schema());
  await last;
  assert.deepEqual(groups(""), []);
  assert.deepEqual(groups("missing=a"), [["missing", { a: "a" }]]);
})().catch((e) => { console.error(e); process.exit(1); });
