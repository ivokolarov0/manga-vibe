// Whole books in the bookcase (#577), run by tests/test_bookcase.py: node bookcase_fit.js <bookcase.js>
const assert = require("node:assert");
const fs = require("node:fs");

// just enough of a page for the sample books' pictures
const ctx = new Proxy({}, { get: (o, k) => o[k] ?? (() => ({ addColorStop() {} })), set: (o, k, v) => { o[k] = v; return true; } });
const document = { documentElement: {}, createElement: () => ({ getContext: () => ctx, toDataURL: () => "data:," }) };
const getComputedStyle = () => ({ getPropertyValue: () => "" });
const BC = new Function("document", "getComputedStyle", "t", `${fs.readFileSync(process.argv[2], "utf8")}; return Bookcase;`)(
  document, getComputedStyle, (s) => s);

// wide screens: the height as picked, whatever the width
for (const h of [160, 196, 368, 490, 520]) {
  assert.equal(BC.sizes(h, false, 300).h, h);
  assert.equal(BC.sizes(h).s, h / 490);
}
// a phone: everything follows the height the books have there
assert.equal(BC.sizes(368, true).h, 293);
assert.equal(BC.sizes(368, true).s, 293 / 490);
assert.equal(BC.sizes(490, true, 382).h, 390);

for (const width of [262, 302, 382, 500, 726, 946, 1302]) {
  for (const height of [160, 196, 368, 490, 520]) {
    for (const turn of [0, 18, 45, 90]) {
      for (const overlap of [0, 30, 55]) {
        const z = BC.sizes(height, width <= 500, width), books = BC.samplesIn(width, z, { turn, overlap });
        const a = turn * Math.PI / 180, cover = z.h * 0.7 * Math.cos(a), what = JSON.stringify({ width, height, turn, overlap });
        let x = 0, end = 0;
        for (const b of books) {
          const spine = BC.thickness(b.pages, z, b.ratio) * Math.sin(a) + 2;
          end = x + spine + cover;
          x += spine + cover * (1 - overlap / 100);
        }
        assert.ok(end <= width - 2 * z.side - 20, `cut off: ${what}`);
        assert.ok(books.some((b) => b.reading), `the one being read isn't there: ${what}`);
      }
    }
  }
}

// where the series page's rows end: laid out as the browser wraps them, every cover is whole inside the frame,
// and a row ends early only when it has to
const wrap = (items, ends, room) => {
  const rows = [[]];
  let x = 0;
  items.forEach((it, i) => {
    if (rows.at(-1).length && x + it.w + ends[i] > room) { rows.push([]); x = 0; }
    rows.at(-1).push(i);
    x += it.w + ends[i];
  });
  return rows;
};
const z = BC.sizes(368), width = 942, room = width - 2 * z.side - 20;
for (const overlap of [0, 30, 55]) {
  for (const turn of [0, 18, 45, 90]) {
    const book = BC.slot(60, z, { turn, overlap }), gap = { w: 60 * z.s, tail: 0 };
    for (let seed = 1; seed < 60; seed++) {
      const items = Array.from({ length: 25 }, (_, i) => ((i * 7 + seed * 13) % (2 + seed % 5) ? book : gap));
      const ends = BC.rowEnds(items, width, z);
      for (const row of wrap(items, ends, room)) {
        let used = 0;
        for (const i of row) {
          used += items[i].w;
          assert.ok(used + items[i].tail <= room, "a cover reaches over the frame");
        }
        const next = items[row.at(-1) + 1];
        if (next) assert.ok(used + next.w + next.tail > room - 1, "a row ends for nothing");
      }
    }
  }
}
// a missing volume stays next to the book it fits beside
const beside = [{ w: 700, tail: 150 }, { w: 40, tail: 0 }, { w: 40, tail: 0 }];
assert.deepEqual(BC.rowEnds(beside, width, z), [0, 0, 0]);

// the page's scrollbar coming and going isn't a new width each time
const told = [], el = { clientWidth: 0 };
let resized;
globalThis.ResizeObserver = class { constructor(fn) { resized = fn; } observe() {} };
BC.watchWidth(el, (w) => told.push(w));
for (const w of [0, 300, 285, 300, 285, 300, 0, 310, 284]) { el.clientWidth = w; resized(); }
assert.deepEqual(told, [300, 285, 310, 284]);
