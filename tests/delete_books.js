// Deleting some of a series' files (#694): the dialog's words and the series page after it, run by
// tests/test_delete_books.py: node delete_books.js <dialogs.js> <series_page.js>
const assert = require("node:assert");
const fs = require("node:fs");

const [dialogs, seriesPage] = process.argv.slice(2).map((f) => fs.readFileSync(f, "utf8"));
const fill = (s, v) => s.replace(/\{(\w+)\}/g, (_, k) => v?.[k]);
const asked = [];
const kit = { confirm: async (o) => { asked.push(o); return true; }, ask: async (o) => { asked.push(o); return "series"; } };
const ui = { fileSize: (n) => `${n} B` };
const { askDeleteFiles } = new Function("kit", "MangaVibe", "t", "tn", `${dialogs}; return { askDeleteFiles };`)(
  kit, { ui }, fill, (one, many, n, v) => fill(n === 1 ? one : many, { n, ...v }));

const file = (id, more = {}) => ({ book_id: id, file: `${id}.zip`, size: 1, pages: null, loose: false, has_copy: false, progress_to: null, ...more });
const info = (...files) => ({ files, size: files.length, can_delete: true, reason: null, all_books: false });
const progress = async (...files) => {
  assert.equal(await askDeleteFiles(info(...files), {}), "files");
  return asked.at(-1).list.at(-1);
};

async function words() {
  const copy = file(1, { has_copy: true, progress_to: "b.zip" });
  assert.equal(await progress(file(2)), "its reading progress and bookmarks");
  assert.match(await progress(copy), /^its bookmarks; .* b\.zip$/);
  assert.equal(await progress(file(2), file(3)), "their reading progress and bookmarks");
  // each has a copy that stays (one was read no further): no progress is lost
  assert.match(await progress(copy, file(2, { has_copy: true })), /^their bookmarks; /);
  // some have none: their progress goes, and it says so
  assert.match(await progress(copy, file(2)), /^their bookmarks and reading progress; only /);
}

async function page() {
  let make, answer;
  const store = { books: [1, 2, 3].map((id) => ({ id })), deleteBooks: async () => answer, deleteInfo: async () => null, shelf: null };
  const MangaVibe = { series: store, onStart: (fn) => fn(), ui: { ...ui, number: String }, t: fill, tn: fill, bookcase: {} };
  const window = { MangaVibe };
  new Function("MangaVibe", "window", "Alpine", "matchMedia", "localStorage", seriesPage)(
    MangaVibe, window, { data: (_, fn) => { make = fn; } }, () => ({ matches: false }), {});
  const view = make(), [one, two] = store.books;
  const start = (said) => { answer = said; Object.assign(view, { picked: { 1: true, 2: true }, editing: 2, volKey: "volume|1|" }); };

  // its own button: the ticks and another file's form stay, its own form closes
  start(true);
  await view.deleteBooks([one]);
  assert.deepEqual([view.picked, view.editing, view.volKey], [{ 1: true, 2: true }, 2, "volume|1|"]);
  await view.deleteBooks([two]);
  assert.equal(view.editing, null);
  // the ticked ones: no longer ticked, unless it was cancelled
  start(false);
  await view.deletePicked();
  assert.deepEqual([view.pickedCount, view.editing, view.manyBusy], [2, 2, false]);
  start(true);
  await view.deletePicked();
  assert.deepEqual([view.pickedCount, view.editing, view.manyBusy], [0, null, false]);
  // Delete series instead: the volume dialog makes room for that one
  start("series");
  let opened = "never";
  view.openDelete = () => { opened = view.volKey; };
  await view.deleteBooks([one]);
  assert.equal(opened, null);  // it was opened, with the volume dialog closed

  // the volume dialog follows its volume when the first file is gone; an extra is its file
  const volume = (...ids) => ({ kind: "volume", number: 3, books: ids.map((id) => ({ id })) });
  assert.equal(view.itemKey(volume(1, 2)), view.itemKey(volume(2)));
  const extra = (id) => ({ kind: "extra", books: [{ id }] });
  assert.notEqual(view.itemKey(extra(1)), view.itemKey(extra(2)));
}

words().then(page).catch((e) => { console.error(e); process.exit(1); });
