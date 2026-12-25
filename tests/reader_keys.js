// What a key does in the reader (#610), run by tests/test_reader_keys.py: node reader_keys.js <keys.js>
const assert = require("node:assert");
const fs = require("node:fs");

const settings = {};
const fill = (s, v) => s.replace(/\{(\w+)\}/g, (m, k) => (v && k in v ? v[k] : m));
const K = new Function("t", "settings", `${fs.readFileSync(process.argv[2], "utf8")}; return ReaderKeys;`)(fill, settings);
const key = (k, more = {}) => ({ key: k, code: "", ...more });
const does = (k, more, mode = "paged", auto = false) => K.action(key(k, more), mode, auto);
const mine = (own) => { settings.reader_keys = own; };

// as it always was
assert.equal(does("ArrowRight"), "next");
assert.equal(does("ArrowRight", {}, "vertical"), null);
assert.equal(does(" "), "screen_down");
assert.equal(does(" ", { shiftKey: true }), "screen_up");
assert.equal(does("PageDown", { shiftKey: true }), "screen_down");  // Shift alone changes nothing
for (const f of ["f", "F"]) assert.equal(does(f, { shiftKey: f === "F" }), "fullscreen");
assert.equal(does("s"), null);
assert.equal(does("s", {}, "vertical"), "auto_scroll");
// ↑ ↓ scroll, and change the speed only while it scrolls by itself; the rest still works then
assert.equal(does("ArrowUp", {}, "vertical"), "up");
assert.equal(does("ArrowUp", {}, "vertical", true), "faster");
assert.equal(does("+", { shiftKey: true }, "vertical"), null);
assert.equal(does("+", { shiftKey: true }, "vertical", true), "faster");
assert.equal(does("PageDown", {}, "vertical", true), "screen_down");
assert.equal(does("s", {}, "vertical", true), "auto_scroll");
// the browser's
for (const m of ["ctrlKey", "metaKey", "altKey"]) assert.equal(does("f", { [m]: true }), null);

// other alphabets: the Latin letter of the same key; Latin layouts: the letter it writes
assert.equal(does("ф", { code: "KeyF" }), "fullscreen");  // Bulgarian phonetic
assert.equal(does("о", { code: "KeyF" }), "fullscreen");  // Bulgarian BDS
assert.equal(does("φ", { code: "KeyF" }), "fullscreen");
assert.equal(does("は", { code: "KeyF" }), "fullscreen");
assert.equal(does("\u093f", { code: "KeyF" }), "fullscreen");  // a Hindi vowel sign
assert.equal(does("\u0e34", { code: "KeyB" }), "bookmark");  // a Thai one
assert.deepEqual(K.pick(key("\u0644\u0627", { code: "KeyB" })), { key: "B" });  // Arabic: two letters from one key
assert.equal(K.pick(key("\u0644\u0627")), null);  // and no telling which key
assert.equal(does("u", { code: "KeyF" }), null);  // Dvorak
assert.equal(does("f", { code: "KeyY" }), "fullscreen");
assert.equal(K.pick(key("é", { code: "Digit2" })).key, "É");
assert.equal(K.pick(key("ß", { code: "Minus" })).key, "ß");
assert.equal(K.pick(key("ш", { code: "BracketLeft" })).key, "[");

// picking
assert.equal(K.pick(key("Shift", { shiftKey: true })), null);
assert.equal(K.pick(key("Dead")), null);
assert.deepEqual(K.pick(key("ArrowUp", { shiftKey: true })), { key: "Shift+ArrowUp" });
assert.deepEqual(K.pick(key("Enter")), { key: "Enter" });
for (const e of [key("f", { ctrlKey: true }), key("Tab", { shiftKey: true }), key("F5"), key("Escape")]) assert.ok(K.pick(e).why);

// one's own keys: several, none, and a default key given to something else is only there
mine({ bookmark: ["F", "Enter"], pages: [] });
assert.equal(does("f"), "bookmark");
assert.equal(does("Enter"), "bookmark");
assert.equal(does("b"), null);
assert.equal(does("g"), null);
assert.deepEqual(K.all().fullscreen, []);
assert.equal(K.hint("fullscreen"), "");
assert.equal(K.hint("bookmark"), " (F)");
// the same key in both modes
mine({ next: ["S"] });
assert.equal(does("s"), "next");
assert.equal(does("s", {}, "vertical"), "auto_scroll");
mine({ next_book: ["Shift+ArrowRight"] });
assert.equal(does("ArrowRight", { shiftKey: true }), "next_book");
assert.equal(does("ArrowRight"), "next");
// Shift+Space taken away does nothing, not what Space does
mine({ screen_up: ["PageUp"] });
assert.equal(does(" ", { shiftKey: true }), null);
assert.equal(does(" "), "screen_down");

// clashes: only with what can happen at the same time
const used = (k, a) => K.usedBy(k, a, {}).map((x) => x.key);
assert.deepEqual(used("F", "bookmark"), ["fullscreen"]);
assert.deepEqual(used("S", "next"), []);
assert.deepEqual(used("S", "down"), ["auto_scroll"]);
assert.deepEqual(used("ArrowUp", "slower"), ["faster"]);
assert.deepEqual(used("ArrowUp", "controls"), ["up", "faster"]);
// the keys as they come clash with nothing
for (const a of K.ACTIONS) for (const k of a.keys) assert.deepEqual(used(k, a.key), [], `${a.key}: ${k}`);

assert.deepEqual(K.tidy({ fullscreen: ["F"], faster: ["=", "+", "ArrowUp"], pages: [], bookmark: ["B", "X"] }),
  { pages: [], bookmark: ["B", "X"] });
assert.equal(K.text("Shift+Space"), "Shift + Space");
assert.equal(K.text("ArrowRight"), "→");
assert.equal(K.text("+"), "+");
