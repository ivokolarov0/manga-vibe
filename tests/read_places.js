// New progress on the pages before the server has it (#643), run by tests/test_read_places.py:
// node read_places.js <places.js>
const assert = require("node:assert");
const fs = require("node:fs");

const P = new Function(`${fs.readFileSync(process.argv[2], "utf8")}; return ReadPlaces;`)();

const after = { book_id: 2, page: 0, label: "Ch 2", page_count: 20 };
const place = (more = {}) => ({ series_id: 7, book_id: 1, label: "Ch 1", page: 4, page_count: 10, completed: false,
  done: 0, hidden: false, after, ...more });
const finished = (more = {}) => place({ page: 9, completed: true, done: 1, ...more });
const card = (id, more = {}) => ({ id, book_count: 4, unread_count: 4, progress: 0, reading_status: "reading",
  continue: { book_id: 1, page: 0, label: "Ch 1", page_count: 10 }, ...more });
const book = (id, more = {}) => ({ id, page: 0, completed: false, hidden: false, extra: false, override: { extra: null }, ...more });

// Continue reading: on at the new page, the last read first; the server's answer itself isn't changed
const got = [card(5), card(7)], before = JSON.stringify(got);
let out = P.cards(got, [place()]);
assert.deepEqual(out.map((s) => s.id), [7, 5]);
assert.deepEqual(out[0].continue, { book_id: 1, page: 4, label: "Ch 1", page_count: 10 });
assert.equal(out[0].unread_count, 4);
assert.equal(JSON.stringify(got), before);
// finished: the next book, one fewer unread
out = P.cards(got, [finished()]);
assert.deepEqual([out[0].continue, out[0].unread_count, out[0].progress], [after, 3, 0.25]);
// finished with nothing after it: gone, unless reading went on in the series after that
assert.deepEqual(P.cards(got, [finished({ after: null })]).map((s) => s.id), [5]);
out = P.cards(got, [finished({ after: null }), place({ book_id: 3, label: "Ch 3" })]);
assert.deepEqual([out[0].id, out[0].continue.book_id, out[0].unread_count], [7, 3, 3]);
// a book kept from before the app was updated doesn't know what's after it: the card waits for the server
assert.deepEqual(P.cards(got, [finished({ after: undefined })])[1].continue, got[1].continue);
// a hidden book counts nowhere, nor does a series that isn't there
assert.deepEqual(P.cards(got, [finished({ hidden: true }), place({ series_id: 99 })]), got);

// two series in turns: the one read last is first
out = P.cards(got, [place(), place({ series_id: 5 }), place({ page: 6 })]);
assert.deepEqual([out.map((s) => s.id), out[0].continue.page], [[7, 5], 6]);

// what's shown on top of the server's answer (layer)
const layer = () => P.layer(P.cards, (items) => items);
const at = (items, id) => { const s = items.find((x) => x.id === id); return [s.unread_count, s.continue.page]; };
let l = layer();
assert.equal(l.add([place()]), null);  // nothing loaded yet
l.loaded(got, []);
// read offline, twice: the first series keeps its place, until an answer comes
l.add([place({ key: 1 })]);
out = l.add([place({ series_id: 5, page: 2, key: 2 })]);
assert.deepEqual([at(out, 7), at(out, 5)], [[4, 4], [4, 2]]);
assert.deepEqual(at(l.drop([{ key: 2 }]), 5), [4, 0]);  // only the one the server doesn't have goes
assert.deepEqual(at(l.loaded(got, []), 7), [4, 0]);
// an answer loaded during the save: from before it, from after it, or from between two books' saves
const two = [finished({ key: 3 }), finished({ book_id: 2, after: null, key: 4 }), place({ book_id: 3, key: 5 })];
for (const n of [4, 3, 2]) {
  l = layer();
  l.loaded(got, []);
  assert.equal(at(l.add(two), 7)[0], 2);
  assert.equal(at(l.loaded([card(5), card(7, { unread_count: n })], two), 7)[0], 2);
  assert.equal(l.drop(two).find((s) => s.id === 7).unread_count, n);  // copies are found by their key
}
// marked unread; and a series that wasn't in the answer before: its count is left as the server has it
l = layer();
l.loaded([card(7, { unread_count: 3 })], []);
assert.equal(at(l.loaded([card(7)], [place({ done: -1 })]), 7)[0], 4);
assert.equal(at(layer().loaded([card(7)], [finished()]), 7)[0], 4);

// Home: the same in its Continue reading row, the counts in the other rows, tiles left alone
const rows = [{ kind: "series", layout: "continue", items: [card(7)] },
  { kind: "series", layout: "library", items: [card(7, { reading_status: "unread" }), card(8)] },
  { kind: "tiles", items: [{ id: "7" }] }];
assert.equal(P.sections(rows, []), rows);
out = P.sections(rows, [finished()]);
assert.deepEqual(out[0].items[0].continue, after);
assert.deepEqual([out[1].items[0].unread_count, out[1].items[0].reading_status], [3, "reading"]);
assert.equal(out[1].items[1], rows[1].items[1]);
assert.equal(out[2], rows[2]);
assert.equal(P.sections(rows, [finished({ after: null })]).length, 2);  // an empty Continue reading row goes

// the series page: its Continue button, book rows, unread count and automatic status
const page = (more = {}) => ({ id: 7, unread_count: 2, reading_status: "unread", manual_reading_status: null,
  continue: { book_id: 1, page: 0, label: "Ch 1", page_count: 10, started: false }, ...more });
let s = page(), books = [book(1), book(2)];
P.series(s, books, [place()]);
assert.deepEqual(s.continue, { book_id: 1, page: 4, label: "Ch 1", page_count: 10, started: true });
assert.deepEqual([books[0].page, books[0].completed, s.unread_count, s.reading_status], [4, false, 2, "reading"]);
// two books read in one go
s = page(), books = [book(1), book(2), book(3, { extra: true })];
P.series(s, books, [finished(), finished({ book_id: 2, after: null })]);
assert.deepEqual([s.continue, s.unread_count, s.reading_status], [null, 0, "completed"]);
assert.ok(books[0].completed && books[1].completed);
// an answer that counts the book already isn't counted twice; a status picked by hand stays
s = page({ unread_count: 1, manual_reading_status: "on_hold", reading_status: "on_hold" }), books = [book(1, { completed: true }), book(2)];
P.series(s, books, [finished()]);
assert.deepEqual([s.unread_count, s.reading_status], [1, "on_hold"]);
// marked unread by a text book's reader
s = page({ unread_count: 1 }), books = [book(1, { completed: true }), book(2)];
P.series(s, books, [place({ page: 0, done: -1 })]);
assert.deepEqual([s.unread_count, books[0].completed], [2, false]);
// finished from a copy saved for offline reading (no `after`): the next unread book in the list
s = page(), books = [book(1), book(2, { completed: true }), book(3, { error: "broken" }), book(4, { page: 6, label: "Ch 4", page_count: 9 })];
P.series(s, books, [finished({ after: undefined })]);
assert.deepEqual(s.continue, { book_id: 4, page: 6, label: "Ch 4", page_count: 9, started: true });
// a Continue link from a page that's out of date (#644): the server's newest place in the series
const opened = (more = {}) => ({ id: 1, page: 4, completed: false, after, continue: { book_id: 3, page: 6 }, ...more });
assert.deepEqual(P.goesOn(opened(), "1"), { book_id: 3, page: 6 });
assert.equal(P.goesOn(opened({ continue: null }), "1"), null);  // all read meanwhile
// a volume's: in that book, or the one after it once it's finished
assert.deepEqual(P.goesOn(opened(), "book"), { book_id: 1, page: 4 });
assert.deepEqual(P.goesOn(opened({ completed: true }), "book"), after);
// a copy saved for offline reading doesn't know: the link's own page
for (const how of ["1", "book"]) assert.equal(P.goesOn(opened({ continue: undefined }), how), undefined);
// another series' page (a reading list) isn't touched
s = page(), books = [book(1)];
P.series(s, books, [finished({ series_id: 8 })]);
assert.deepEqual([s, books], [page(), [book(1)]]);
