// A late Save leaves a newer Edit dialog alone: editSeries, run by tests/test_edit.py: node edit_series.js <dialogs.js>
const assert = require("node:assert");
const fs = require("node:fs");

const src = fs.readFileSync(process.argv[2], "utf8");
const asked = [], said = [], told = [], timers = [], location = { hash: "" };
let changed = 0;
const fill = (s, v) => s.replace(/\{(\w+)\}/g, (_, k) => v?.[k]);
const request = (extra) => new Promise((ok, no) => asked.push({ ...extra, ok, no }));
const api = (url, opts = {}) => request({ url, method: opts.method || "GET", body: opts.body, timeout: opts.timeout });
// a plugin's field in the dialog, as the Library one: it keeps what's typed in one place
const field = { value: "", orig: "" };
let savedField = [], answer = {};
const collectPlugins = (event, s) => {
  if (event === "edit-open") Object.assign(field, { value: `lib${s.id}`, orig: `lib${s.id}` });
  return event === "edit-changed" ? [field.value !== field.orig] : [];
};
const emitPlugins = async (event, [s]) => {
  if (field.value === field.orig) return [];
  savedField.push([s.id, field.value]);
  await request({ url: "plugin" });
  return [answer];
};
const { editSeries } = new Function("api", "fetch", "t", "toast", "dataChanged", "collectPlugins", "emitPlugins", "location", "PUB_LABELS",
  "FormData", "LOAD_TIMEOUT", "setTimeout", "clearTimeout", `${src}; return { editSeries };`)(api, (url) => request({ url, method: "POST" }), fill, (m) => said.push(m), () => { changed++; },
  collectPlugins, emitPlugins, location, {}, class { append() {} }, 30000,
  (fn, after) => { assert.equal(after, 30000); return timers.push(fn); }, (k) => { delete timers[k - 1]; });

const app = { edit: { open: false }, view: "series", id: 1 };
const view = editSeries();
view.$store = { app };
view.$refs = {};
let opened;
view.$watch = (_, fn) => { opened = fn; };
view.init();
const settle = () => new Promise((done) => setImmediate(done));
const last = () => asked.at(-1);
const series = (id, title) => ({ id, titles: { english: title }, synonyms: [], authors: [], tags: [], links: [] });
const open = async (id) => {
  Object.assign(app, { id, edit: { open: true, seriesId: id, onDone: () => told.push(id) } });
  opened(true);
  await settle();
};
const close = () => { view.close(); opened(false); };
const load = async ([s, books], id, title = `Title ${id}`) => { s.ok(series(id, title)); books.ok([]); await settle(); };
const state = () => [app.edit.open, view.s?.id, view.saving];

(async () => {
  // saved, closed and opened for another series before it answered: that one stays open, once the save is through
  await open(1);
  await load(asked.slice(-2), 1);
  view.f.title_english = "New";
  field.value = "moved";
  view.save();
  const save = last();
  assert.deepEqual([save.url, save.body, save.timeout], ["/api/series/1/metadata", { title_english: "New" }, 30000]);
  close();
  await open(2);
  assert.deepEqual([last(), state()], [save, [true, undefined, true]]);  // waits: the plugin's field is still series 1's
  save.ok({});
  await settle();
  assert.deepEqual(savedField, [[1, "moved"]]);
  last().ok();
  await settle();
  assert.deepEqual([told, state(), asked.at(-2).url], [[1], [true, undefined, false], "/api/series/2"]);
  await load(asked.slice(-2), 2);
  assert.deepEqual([state(), view.f.title_english, field.value], [[true, 2, false], "Title 2", "lib2"]);

  // not closed: Save closes it and tells the page; a failed one leaves it open
  view.f.title_english = "Other";
  view.save();
  last().no(new Error("no"));
  await settle();
  assert.deepEqual([state(), said.at(-1), told], [[true, 2, false], "no", [1]]);
  view.save();
  last().ok({});
  await settle();
  assert.deepEqual([app.edit.open, told], [false, [1, 2]]);
  opened(false);

  // the series went to a locked library: back to the library, but not from another series' page
  for (const [then, hash] of [[async () => {}, "#/library"], [async () => { close(); await open(3); }, ""]]) {
    location.hash = "";
    told.length = 0;
    await open(1);
    await load(asked.slice(-2), 1);
    field.value = "locked";
    answer = { leave: true, message: "Locked now" };
    view.save();
    const plugin = last();
    await then();
    plugin.ok();
    await settle();
    assert.deepEqual([location.hash, told, said.at(-1), app.edit.open], [hash, [], "Locked now", hash === ""]);
    opened(app.edit.open = false);
  }

  // a poster that's still being sent
  await open(1);
  await load(asked.slice(-2), 1);
  view.file = {};
  view.upload();
  const poster = last();
  close();
  await open(2);
  const two = asked.slice(-2);
  assert.equal(view.uploading, false);
  poster.ok({ ok: true });
  await settle();
  assert.deepEqual([app.edit.open, told], [true, [1]]);
  await load(two, 2);
  view.choose("first_page");
  const chosen = last();
  close();
  await open(2);  // the same series again
  const again = asked.slice(-2);
  chosen.ok({});
  await settle();
  assert.deepEqual([app.edit.open, told], [true, [1, 2]]);

  // opened twice for the same series: the later answer counts
  close();
  await open(2);
  await load(asked.slice(-2), 2, "Later");
  view.f.title_english = "typed";
  await load(again, 2, "Earlier");
  assert.equal(view.f.title_english, "typed");

  // opened again for the same series while it's saved: "Loading…", not a form whose text would be replaced
  view.save();
  const slow = last();
  close();
  await open(2);
  assert.equal(view.s, null);
  slow.ok({});
  await settle();
  await load(asked.slice(-2), 2, "typed");
  assert.equal(view.f.title_english, "typed");

  // a plugin's field that fails after the metadata: said, the page is told, and the next Save only sends the rest
  answer = { message: "Moved" };
  for (const fails of [() => last().no(new Error("no")), () => timers.filter(Boolean).at(-1)()]) {
    told.length = changed = 0;
    view.f.title_english += "!";
    field.value = "other";
    view.save();
    assert.equal(last().method, "PUT");
    last().ok({});
    await settle();
    fails();
    await settle();
    assert.match(said.at(-1), /^The metadata is saved, the rest isn't: (no|The server is taking too long to answer)$/);
    assert.deepEqual([told, changed, state()], [[2], 1, [true, 2, false]]);
    assert.deepEqual(view.body(), {});
  }
  view.save();
  assert.equal(last().url, "plugin");
  last().ok();
  await settle();
  assert.deepEqual([said.at(-1), app.edit.open, timers.filter(Boolean).length], ["Moved", false, 1]);  // the one that rang
  opened(false);

  // a new poster shows in the dialog opened again for that series; one still loading starts over
  for (const loaded of [true, false]) {
    await open(2);
    if (!view.s) await load(asked.slice(-2), 2);
    else { const r = asked.slice(-2); await load(r, 2); }
    view.choose("first_page");
    const sent = last();
    close();
    if (!loaded) view.s = null;
    await open(2);
    const first = asked.slice(-2), n = asked.length;
    if (loaded) await load(first, 2);
    sent.ok({});
    await settle();
    if (loaded) {
      assert.deepEqual([asked.length - n, last().url], [1, "/api/series/2"]);
      last().ok({ ...series(2), poster_large: "new", poster_source: "first_page" });
      await settle();
      assert.deepEqual([view.s.poster_large, view.s.poster_source, app.edit.open], ["new", "first_page", true]);
    } else {
      assert.equal(asked.length - n, 2);
      await load(first, 2, "Old");
      assert.equal(view.s, null);
      await load(asked.slice(-2), 2, "Fresh");
      assert.equal(view.f.title_english, "Fresh");
    }
    close();
  }
})().catch((e) => { console.error(e); process.exit(1); });
