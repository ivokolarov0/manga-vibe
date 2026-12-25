/* The reader's keyboard shortcuts (#610): the one list of what a key can do, for the reader host (reader.js),
   the image reader (through the host) and Settings → Reader → Keyboard. Each person's own keys are the setting
   reader_keys, { action: [keys] } with only the actions they changed; the rest have the keys below.
   Loaded after common.js: uses its t(), settings and LANG. */
"use strict";

const ReaderKeys = (() => {

/* Every action: its name (READER_ACTIONS in app/api/setting_rules.py has the same), its label, when it's there
   and its default keys. when: "paged" and "vertical" are the reading modes, "auto" is vertical mode while it
   scrolls by itself: its actions go first then, and vertical mode's others still work. One key can do two
   things that are never there together (the arrows: a little up or down, and auto-scroll's speed). */
const BOTH = ["paged", "vertical"], ALWAYS = ["paged", "vertical", "auto"];
const ACTIONS = [
  { key: "next", label: t("Next page"), when: ["paged"], keys: ["ArrowRight"] },
  { key: "previous", label: t("Previous page"), when: ["paged"], keys: ["ArrowLeft"] },
  { key: "down", label: t("Scroll down a little"), when: BOTH, keys: ["ArrowDown"] },
  { key: "up", label: t("Scroll up a little"), when: BOTH, keys: ["ArrowUp"] },
  { key: "screen_down", label: t("Scroll down a screen"), when: BOTH, keys: ["PageDown", "Space"] },
  { key: "screen_up", label: t("Scroll up a screen"), when: BOTH, keys: ["PageUp", "Shift+Space"] },
  { key: "first", label: t("First page"), when: BOTH, keys: ["Home"] },
  { key: "last", label: t("Last page"), when: BOTH, keys: ["End"] },
  { key: "fullscreen", label: t("Fullscreen"), when: ALWAYS, keys: ["F"] },
  { key: "bookmark", label: t("Bookmark this page"), when: ALWAYS, keys: ["B"] },
  { key: "pages", label: t("All pages"), when: ALWAYS, keys: ["G"] },
  { key: "next_book", label: t("Next book"), when: ALWAYS, keys: [] },
  { key: "previous_book", label: t("Previous book"), when: ALWAYS, keys: [] },
  { key: "controls", label: t("Show or hide the controls"), when: ALWAYS, keys: [] },
  { key: "auto_scroll", label: t("Start or stop auto-scroll"), when: ["vertical", "auto"], keys: ["S"] },
  { key: "faster", label: t("Auto-scroll faster"), when: ["auto"], keys: ["ArrowUp", "+", "="] },
  { key: "slower", label: t("Auto-scroll slower"), when: ["auto"], keys: ["ArrowDown", "-", "−"] },
];

const NAMES = {
  ArrowRight: "→", ArrowLeft: "←", ArrowDown: "↓", ArrowUp: "↑", Space: t("Space"), PageDown: t("Page Down"),
  PageUp: t("Page Up"),  // the others are shown as they're called (Home, End, Enter...)
};

// not keys of their own: held with another one, or part of writing a letter
const NOT_KEYS = new Set(["Shift", "Control", "Alt", "Meta", "OS", "AltGraph", "CapsLock", "NumLock", "ScrollLock",
  "Fn", "FnLock", "Hyper", "Super", "Symbol", "SymbolLock", "Dead", "Compose", "Process", "Unidentified"]);
// closing and leaving, moving the focus, and the browser's reload, fullscreen and developer tools
const RESERVED = new Set(["Escape", "Tab", "F5", "F11", "F12"]);
// the signs on a US keyboard where other alphabets have more letters
const SIGNS = { Backquote: "`", BracketLeft: "[", BracketRight: "]", Backslash: "\\", Semicolon: ";", Quote: "'",
  Comma: ",", Period: ".", Slash: "/", Minus: "-", Equal: "=" };

/* The name of the key pressed, as it's saved, or null. A letter is its capital, with Shift or without. On a
   keyboard that writes another alphabet (Bulgarian, Greek...) it's the Latin letter of the same key, so F is the
   F key there too; a Latin layout (AZERTY, Dvorak) keeps its own letters. "Shift+" only goes before the keys
   that write nothing, and Space: elsewhere Shift is part of the sign ("+"). */
function name(e) {
  let k = e.key;
  if (!k || e.isComposing || NOT_KEYS.has(k)) return null;
  if (k === " ") k = "Space";
  if (/^[A-Za-z][A-Za-z0-9]+$/.test(k)) return (e.shiftKey ? "Shift+" : "") + k;  // a key with a name: ArrowUp, F2
  // also a vowel sign (Hindi, Thai) and two letters from one key (Arabic)
  if (/[\p{L}\p{M}]/u.test(k) && !/\p{Script=Latin}/u.test(k)) {
    k = /^Key[A-Z]$/.test(e.code) ? e.code[3] : SIGNS[e.code] || k;
  }
  if ([...k].length > 1) return null;
  const capital = k.toUpperCase();
  return capital.length === k.length ? capital : k;  // not ß
}

const plain = (k) => (k.length > 6 && k.startsWith("Shift+") ? k.slice(6) : k);
const meet = (a, b) => a.when.some((w) => b.when.includes(w));

/* the keys of every action, { action: [keys] }. A default key someone picked for something else is only there. */
function all(saved = settings.reader_keys) {
  const own = saved || {};
  return Object.fromEntries(ACTIONS.map((a) => [a.key, own[a.key] ? [...own[a.key]]
    : a.keys.filter((k) => !ACTIONS.some((b) => b !== a && meet(a, b) && own[b.key]?.includes(k)))]));
}

/* what the key pressed does (an action's name), or null. mode: "paged" or "vertical"; auto: it scrolls by itself
   now. A key with Shift that nobody picked does what it does without, but not one that comes with a job of its
   own (Shift+Space): taken away from it, it does nothing, rather than what Space does. */
function action(e, mode, auto = false) {
  if (e.ctrlKey || e.metaKey || e.altKey) return null;  // the browser's own shortcuts
  const k = name(e);
  if (!k) return null;
  const keys = all();
  for (const n of ACTIONS.some((a) => a.keys.includes(k)) ? [k] : [k, plain(k)]) {
    for (const w of auto ? ["auto", mode] : [mode]) {
      const a = ACTIONS.find((x) => x.when.includes(w) && keys[x.key].includes(n));
      if (a) return a.key;
    }
  }
  return null;
}

/* a key pressed to be picked in Settings: { key }, { why } when it can't be, null while there's only a Shift */
function pick(e) {
  const k = name(e);
  if (!k) return null;
  if (e.ctrlKey || e.metaKey || e.altKey) return { why: t("Keys pressed together with Ctrl, Alt or Cmd are the browser's") };
  if (RESERVED.has(plain(k))) return { why: t("{key} can't be picked", { key: text(k) }) };
  return { key: k };
}

/* the other actions the key would clash with if `action` had it */
function usedBy(key, action, saved) {
  const keys = all(saved), me = ACTIONS.find((a) => a.key === action);
  return ACTIONS.filter((a) => a !== me && meet(a, me) && keys[a.key].includes(key));
}

const same = (a, b) => a.length === b.length && a.every((k) => b.includes(k));
/* are these the action's default keys? */
function isDefault(action, keys) { return same(keys, ACTIONS.find((a) => a.key === action).keys); }
/* as it's saved: only what isn't the default */
function tidy(own) { return Object.fromEntries(Object.entries(own).filter(([a, keys]) => !isDefault(a, keys))); }

/* a key as people read it: "→", "Shift + Space", "F" */
function text(key) {
  const k = plain(key), shown = NAMES[k] || k;
  return k === key ? shown : t("Shift + {key}", { key: shown });
}

/* an action's first key as people read it, "" when it has none */
function first(action, saved) {
  const [k] = all(saved)[action] || [];
  return k ? text(k) : "";
}
/* for the end of a button's tooltip: " (F)", or "" */
function hint(action) {
  const k = first(action);
  return k ? ` (${k})` : "";
}

return { ACTIONS, all, action, pick, usedBy, isDefault, tidy, text, first, hint };
})();
