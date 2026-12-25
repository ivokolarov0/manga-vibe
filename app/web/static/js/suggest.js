/* Suggestions in the search box while a filter is typed (#622): tag:isekai year:>2015. What can be typed is the
   library-query plugin's (`typed` in GET /api/library/schema, docs/PLUGINS.md "The library-query job"):
     { word: "tag", label: "Genre or tag", aliases: [...], and one of
       source: a URL with names ([{ name, count, kind }]), only: the kind of them it wants
       options: [[value, label], ...]
       examples: [">2015", ...], shown as a hint: there is nothing to pick }
   spot() says what is being typed at the cursor, choices() what fits there, and put() writes one of them;
   attach() is the list under the box. topbar() in app.js attaches it, so every plugin's own bar has it too.
   The rules are the server's: library_query/typed.py.
   Loaded after common.js: uses its t() and tn(). */
"use strict";

const SearchSuggest = (() => {

const MAX = 30;  // names in the list
const Q = '"“”„';  // phones type the curly ones
const VALUE = `(?:[${Q}][^${Q}]*[${Q}]|[^\\s,${Q}][^\\s,]*)?`;

const plain = (s) => String(s).toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
const wordsOf = (f) => [f.word, ...(f.aliases || [])];
const escaped = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/* What is being typed at the cursor, or null for plain words:
   { field, part, quoted, from, to }: a value of this filter; `part` is what's there of it
   { field: null, part, from, to }: a filter's name, or nothing yet. from and to: what a choice replaces */
function spot(text, caret, fields) {
  if (!fields.length) return null;
  const before = text.slice(0, caret), after = text.slice(caret);
  const names = fields.flatMap(wordsOf).map(escaped).join("|");
  const value = new RegExp(`(?:^|\\s)-?(${names}):(?:${VALUE},)*([${Q}][^${Q}]*|[^\\s,${Q}][^\\s,]*|)$`, "iu").exec(before);
  if (value) {
    const quoted = !!value[2] && Q.includes(value[2][0]);
    // the rest of the value, when the cursor is inside it: up to its closing quote, which ends a word (another
    // value's opening quote doesn't) and has no other filter before it
    let rest = (quoted ? new RegExp(`^(?:[^${Q}]*[^${Q}\\s])?[${Q}](?=[\\s,]|$)`, "u") : /^[^\s,]*/).exec(after);
    if (quoted && rest && new RegExp(`\\s-?(?:${names}):`, "iu").test(rest[0])) rest = null;
    return { field: fields.find((f) => wordsOf(f).includes(value[1].toLowerCase())), quoted,
      part: quoted ? value[2].slice(1) : value[2], from: caret - value[2].length, to: caret + (rest ? rest[0].length : 0) };
  }
  if (/^\S/.test(after)) return null;  // in the middle of a word
  const part = /(?:^|\s)-?([\p{L}]*)$/u.exec(before)?.[1];
  if (part === undefined) return null;
  // every filter while the box is empty and right after another filter; not after each word of a title
  const start = before.slice(0, before.length - part.length).replace(/-$/, "");
  const fresh = !start.trim() || new RegExp(`(?:^|\\s)-?(?:${names}):(?:${VALUE},)*${VALUE}\\s+$`, "iu").test(start);
  if (part ? part.length < 2 : !fresh) return null;
  return { field: null, part, from: caret - part.length, to: caret };
}

/* What fits: [{ text, note, insert, more }]. insert: what is written in its place; more: a value comes after it.
   names: what the field's source gave, for a field with one. */
function choices(at, fields, names = []) {
  if (!at.field) {
    const part = at.part.toLowerCase();
    return fields.filter((f) => wordsOf(f).some((w) => w.startsWith(part)))
      .map((f) => ({ text: `${f.word}:`, note: t(f.label || ""), insert: `${f.word}:`, more: true }));
  }
  if (at.field.options) {
    const part = plain(at.part);
    return at.field.options.map(([v, label]) => [v, t(label)])
      .filter(([v, label]) => plain(v).startsWith(part) || plain(label).startsWith(part))
      .map(([v, label]) => ({ text: label, note: plain(label) === plain(v) ? "" : v, insert: v }));
  }
  const part = at.part.toLowerCase(), starts = (n) => n.name.toLowerCase().startsWith(part);
  return names.filter((n) => (!at.field.only || n.kind === at.field.only) && n.name.toLowerCase().includes(part)
      && ![...Q].some((q) => n.name.includes(q)))  // a name with a quote in it can't be written in quotes
    .sort((a, b) => starts(b) - starts(a) || b.count - a.count || a.name.localeCompare(b.name))
    .slice(0, MAX)
    // in quotes: exactly this one, so it finds as many as it says
    .map((n) => ({ text: n.name, note: tn("{n} series", "{n} series", n.count), insert: `"${n.name}"` }));
}

/* The search with a choice written in it, and where the cursor goes: right after `tag:`, else past the space
   after the value, ready for the next one */
function put(text, at, choice) {
  const rest = text.slice(at.to), head = text.slice(0, at.from) + choice.insert;
  if (choice.more) return { text: head + rest, caret: head.length };
  if (rest.startsWith(",")) return { text: head + rest, caret: head.length };
  return { text: `${head} ${rest.replace(/^\s/, "")}`, caret: head.length + 1 };
}

/* the hint of a filter with nothing to pick: "For example year:2015 or year:>2015", "" without examples */
function example(field) {
  const all = (field.examples || []).map((e) => `${field.word}:${e}`);
  return all.length ? t("For example {examples}", { examples: all.join("   ") }) : "";
}

/* The list under a search box. bar: the element it's placed in (positioned, #topbar), box: the field's frame,
   whose width it takes, fields(): what can be typed now, load(url): the names a source gives */
function attach({ bar, box, input, fields, load }) {
  const make = (tag, props) => Object.assign(document.createElement(tag), props);
  const pop = make("div", { className: "search-suggest", hidden: true });
  const list = make("div", { id: "search-suggest-list", role: "listbox", ariaLabel: t("Search filters") });
  const hint = make("p", { className: "fhint", role: "status" });
  pop.append(list, hint);
  bar.append(pop);
  for (const [k, v] of Object.entries({ role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false",
    "aria-controls": list.id })) input.setAttribute(k, v);

  let at = null, shown = [], active = -1, asked = 0;
  const open = () => !pop.hidden;

  function mark(i) {
    active = i;
    [...list.children].forEach((el, n) => el.setAttribute("aria-selected", n === i));
    const el = list.children[i];
    if (el) {
      input.setAttribute("aria-activedescendant", el.id);
      el.scrollIntoView({ block: "nearest" });
    } else input.removeAttribute("aria-activedescendant");
  }
  function hide() {
    pop.hidden = true;
    input.setAttribute("aria-expanded", "false");
    mark(-1);
  }
  function close() {
    asked++;  // names still on their way don't open it again
    hide();
  }
  // as wide as the field, and no taller than what's left of the screen (a phone's keyboard takes its part)
  function place() {
    const b = bar.getBoundingClientRect(), f = box.getBoundingClientRect(), seen = window.visualViewport;
    pop.style.setProperty("--left", `${f.left - b.left}px`);
    pop.style.setProperty("--width", `${f.width}px`);
    pop.style.setProperty("--room", `${(seen ? seen.height + seen.offsetTop : innerHeight) - b.bottom - 16}px`);
  }
  function show(items, text) {
    shown = items;
    if (!items.length && !text) return close();
    list.replaceChildren(...items.map((c, i) => {
      const row = make("div", { id: `search-suggest-${i}`, role: "option", className: c.more ? "word" : "" });
      row.append(make("span", { textContent: c.text }), make("small", { textContent: c.note }));
      return row;
    }));
    list.hidden = !items.length;
    hint.textContent = text;
    hint.hidden = !text;
    pop.hidden = false;
    place();
    list.scrollTop = 0;
    input.setAttribute("aria-expanded", String(!!items.length));
    mark(-1);
  }
  async function refresh() {
    const mine = ++asked, all = fields();
    at = document.activeElement === input ? spot(input.value, input.selectionStart ?? input.value.length, all) : null;
    if (!at) return close();
    if (!at.field?.source) return show(at.field && !at.field.options ? [] : choices(at, all), at.field ? example(at.field) : "");
    hide();  // the choices there were for what was typed before. Names already here come before the next paint
    const names = await load(at.field.source);
    if (mine === asked) show(choices(at, all, names), "");
  }
  function pick(i) {
    const next = put(input.value, at, shown[i]), more = shown[i].more;
    input.value = next.text;
    input.setSelectionRange(next.caret, next.caret);
    input.dispatchEvent(new Event("input", { bubbles: true }));  // the box's own search, as if typed
    if (!more) close();  // what it found is under the list; typing on, a click or ↓ opens it again
  }

  input.addEventListener("input", refresh);
  // a moment later: the clear button empties the search and gives the field the focus, and Alpine writes the
  // empty text in it only after that
  input.addEventListener("focus", () => setTimeout(refresh));
  input.addEventListener("click", refresh);
  input.addEventListener("blur", close);
  input.addEventListener("keyup", (e) => {
    if (open() && ["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) refresh();
  });
  // before the field's own keys: Esc closes the list first, and clears the search the next time
  bar.addEventListener("keydown", (e) => {
    if (e.target !== input || e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
    const n = shown.length;
    if (!open()) {
      if (e.key !== "ArrowDown") return;
      refresh();
    } else if (e.key === "Escape") {
      e.stopPropagation();
      close();
    } else if ((e.key === "ArrowDown" || e.key === "ArrowUp") && n) {
      mark(e.key === "ArrowDown" ? (active + 1) % n : (active <= 0 ? n : active) - 1);
    } else if ((e.key === "Enter" || (e.key === "Tab" && !e.shiftKey)) && active >= 0) {
      pick(active);
    } else {
      if (e.key === "Enter") close();
      return;
    }
    e.preventDefault();
  }, true);
  pop.addEventListener("mousedown", (e) => e.preventDefault());  // the field keeps the focus
  list.addEventListener("click", (e) => {
    const i = [...list.children].indexOf(e.target.closest("[role=option]"));
    if (i >= 0) pick(i);
  });
  for (const w of [window, window.visualViewport]) w?.addEventListener("resize", () => open() && place());
}

return { spot, choices, put, example, attach };
})();
