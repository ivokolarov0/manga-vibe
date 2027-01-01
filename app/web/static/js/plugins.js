/* What plugins use of the page (window.MangaVibe), their events and pages, and switching one on or off. The last of
   the app's own scripts: MangaVibe names functions of the others (app.js's header says what is in which). */
"use strict";

/* ---------------- the library page's filters, as plugins see them ----------------
   e.g. the Saved searches plugin (manga-vibe-ext-saved-searches) keeps them under a name. */

// the filters and sort of a query (no page), always in the same order, so two can be compared. Its
// parameters are the library-query plugin's (lib().params). Names kept in lower case are written so, each once
// (as getList reads them): a search saved with capitals is still the same one
function searchQuery(p) {
  const parts = [...p].filter(([k, v]) => lib().params.includes(k) && v)
    .map(([k, v]) => [k, lib().lowerCase.includes(k) ? v.toLowerCase() : v])
    .sort(([a, x], [b, y]) => a.localeCompare(b) || x.localeCompare(y))
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`);
  return [...new Set(parts)].join("&");
}

// what a query's filters do, one short label each: ["isekai", "not horror","Reading", "↓ Recently added"]
function searchParts(qs) {
  const p = new URLSearchParams(qs || ""), out = [];
  if (p.get("q")) out.push(`“${p.get("q")}”`);
  for (const v of getList(p, "genre")) out.push(v);
  for (const v of getList(p, "exclude")) out.push(t("not {tag}", { tag: v }));
  for (const [k] of lib().names) for (const v of getList(p, k)) out.push(v);
  for (const group of lib().groups) for (const v of getList(p, group[0])) out.push(choiceLabel(group, v));
  for (const [u] of lib().lengthUnits) if (lengthLabel(p, u)) out.push(lengthLabel(p, u));
  for (const f of lib().dates) if (datesLabel(p, f)) out.push(datesLabel(p, f));
  if (p.get("fav")) out.push(t("Favorites"));
  if (letterOf(p)) out.push(t("Starts with {letter}", { letter: letterOf(p) }));
  const sort = lib().sortInfo[p.get("sort")];
  if (sort?.label) out.push(sort.shuffle ? sort.label : "↓ " + sort.label);
  return out;
}

/* What plugin scripts may use (Plugin API 7, docs/PLUGINS.md). Plugin scripts run after this file:
   before Alpine starts when the page loads, or later when the plugin is switched on. Either way they
   register their stores and components in MangaVibe.onStart(). Keep to these names: everything else
   in the app's scripts can change in any version. */
let alpineStarted = false;
const pluginHandlers = [];         // [plugin id, event, fn] (MangaVibe.on)
const stoppedPlugins = new Set();  // switched off since the page loaded: their handlers don't run
const screenCommands = new Map();  // "<plugin id>\n<name>" -> { plugin, name, spec, fn } (MangaVibe.screenCommand)
const bookReaders = new Map();     // "<plugin id>\n<format>" -> reader (MangaVibe.registerReader)
// the reader.js side: the reader a switched-on plugin registered for this format ("images": the
// reader:images job), or undefined. evenOff: the built-in fallback, switched off or not
window.pluginReader = (pluginId, format, evenOff = false) =>
  stoppedPlugins.has(pluginId) && !evenOff ? undefined : bookReaders.get(`${pluginId}\n${format}`);

window.MangaVibe = {
  // run fn when Alpine starts (Alpine.store, Alpine.data), or now if it already has
  onStart(fn) { alpineStarted ? fn() : document.addEventListener("alpine:init", fn); },
  api,             // api(path, { method, body }) -> the JSON answer; throws Error(detail) on 4xx/5xx
  toast,           // toast(text, ms = 3000, kind = "" | "error", action = { label, run }), read out (Plugin API 36)
  // the UI kit's pieces (Plugin API 31, docs/UI-KIT.md): get(name), define(pluginId, name, piece),
  // extend(pluginId, name, fn), names() (js/kit.js)
  kit,
  // the bookcase the Shelf view draws (Plugin API 50, #351, js/bookcase.js): look(settings), sizes(height,
  // narrow, width), woodTextures(wood, sizes), caseStyle(look, sizes, textures), thickness(), WOODS, DEFAULTS...
  bookcase: Bookcase,
  // our own confirm and prompt dialogs (Plugin API 39, docs/UI-KIT.md "Confirm and prompt"), Promises:
  // await confirm({ title, text, list, note, confirm, cancel, danger }) -> true / false;
  // await prompt({ title, text, label, value, placeholder, type, confirm, required, check }) -> the text / null;
  // await ask({ title, text, list, note, buttons: [{ label, value, danger }] }) -> a button's value / null
  confirm: kit.confirm, prompt: kit.prompt, ask: kit.ask,
  // the page's language (Plugin API 27, #263): t(text, values) and tn(singular, plural, n, values) as in
  // common.js, and dates and numbers written its way. In markup, t() and tn() work as they are
  t, tn, th, lang: LANG, fmtDate, fmtDateTime, fmtTime, fmtNum,
  // what views and plugin markup can use to show things as the app does (Plugin API 17), e.g. a card of
  // your own: x-text="MangaVibe.ui.cardSub(s)"
  ui: {
    // what the person wants on the cards (Settings → Display → Series cards, Plugin API 101): { title, pages
    // (125), unread, progress, marks, favorite, incomplete } true or false, line: "status" | "author" | "year" |
    // "score" | "none"
    get card() { return Alpine.store("app").card; },
    cardSub,       // a card's line under the title, the one picked: "Reading · 3/10", "Completed", the author...; "" for none
    pages: pagesText,  // pages(1234) -> "1,234 pages", "" for none (Plugin API 125)
    updated: (s) => (s.updated_at ? t("Updated {when}", { when: ago(s.updated_at * 1000) }) : ""),  // a library card's last change
    ago,           // ago(ms): "today", "3 days ago", "2 months ago"
    status: (st) => STATUS_LABELS[st] || st,   // reading_status -> "Plan to read"
    publication: (p) => PUB_LABELS[p] || p,     // publication_status -> "Releasing"
    kind: kindOf,  // a series' kind: "Manga", "Manhwa", "Novel", "One-shot"
    scoreCls,      // a score's class: "hi" (90+), "mid" (70+), "lo"
    haveText,      // a collection: "8 / 8 volumes · complete"
    editionText,   // an edition: "Kanzenban · 18 volumes (regular: 27)"
    icon,          // icon("star") -> the icon's <svg> as HTML (for x-html)
    libraryUrl,    // libraryUrl({ genre: "Isekai" }) -> "#/library?genre=Isekai" (#/ is Home, Plugin API 30)
    fileSize: (n) => {  // bytes -> "1.2 GB", "340.5 MB" (in the page's language: "1,2 GB")
      const one = (x) => fmtNum(x, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
      return n >= 1073741824 ? one(n / 1073741824) + " GB" : n >= 1048576 ? one(n / 1048576) + " MB" : fmtNum(Math.ceil(n / 1024)) + " KB";
    },
    number: (v) => (v === null || v === undefined ? "–" : v),  // a volume or chapter number, "–" when none
    text: formatText,  // a description as HTML (for x-html): paragraphs, line breaks, links; escaped
  },
  // the series page's data and actions (Plugin API 18): a view:series plugin draws the page from it
  get series() { return Alpine.store("series"); },
  // the library page's and Continue reading's (Plugin API 19): view:library and view:continue draw from them
  get library() { return Alpine.store("library"); },
  get continue() { return Alpine.store("continue"); },
  // the Home page's rows (Plugin API 30): view:home draws from it
  get home() { return Alpine.store("home"); },
  // a component whose names are a store's (read, write, call), e.g. Alpine.data("myLibrary", () =>
  // MangaVibe.bind(MangaVibe.library, { extra: 1 })): markup can say `items`, `bulk(...)`
  bind(store, own = {}) {
    const out = { ...own };
    const names = new Set();
    for (let o = Alpine.raw ? Alpine.raw(store) : store; o && o !== Object.prototype; o = Object.getPrototypeOf(o)) {
      Object.getOwnPropertyNames(o).forEach((n) => names.add(n));
    }
    for (const name of names) {
      if (name in out || name === "init" || name === "constructor") continue;
      Object.defineProperty(out, name, {
        get: () => (typeof store[name] === "function" ? store[name].bind(store) : store[name]),
        set: (v) => { store[name] = v; },
        enumerable: true, configurable: true,
      });
    }
    return out;
  },
  // the library page's query (filters, sort, page) as URLSearchParams; reactive inside Alpine
  libraryFilters: () => new URLSearchParams(Alpine.store("app").query),
  filterQuery: searchQuery,   // its filters and sort only, in a fixed order: "" when none are on
  filterLabels: searchParts,  // "genre=Isekai&read=reading" -> ["isekai", "Reading"]
  showLibrary: navigateLibrary,  // show the library page with these URLSearchParams (back to page 1)
  // listen to the app (docs/PLUGINS.md, "Events"): only while the plugin is on
  on(pluginId, event, fn) { pluginHandlers.push([pluginId, event, fn]); },
  // whether the plugin is on for this series' library (Plugin API 113, #649), for what its own script draws or does:
  // a series (its page's or a card's), a book (GET /api/books/<id>) or reader.where()
  worksOn: (pluginId, item) => !item?.plugins_off?.includes(pluginId),
  // what this plugin adds to every list's API call (grid, tags, Continue; not Needs attention, Plugin API 114),
  // e.g. { shelf: 3 }; {} for nothing. The lists reload.
  setListScope(pluginId, params) {
    const app = Alpine.store("app");
    app.listScope = { ...app.listScope, [pluginId]: { ...params } };
  },
  // what every plugin adds to the lists' API calls, as URLSearchParams (e.g. shelf=3), for a call of
  // your own that should see the same series (Plugin API 28)
  listScope: () => new URLSearchParams(scopeEntries()),
  // what the lists show changed on the server (e.g. a library was unlocked): they reload
  listsChanged() {
    dataChanged("lists");
    window.refreshAttentionCount?.();
  },
  // something else changed on the server (Plugin API 117): "series", "progress", "lists" or "settings"
  // (js/changes.js). The pages that show it load it again
  changed(kind) { kind === "lists" ? MangaVibe.listsChanged() : dataChanged(kind); },
  // the plugin page that's open (#/p/<key>, Plugin API 66): its key, or null (another page, or one no running
  // plugin has). Reactive in markup, e.g. a Sidebar entry's :aria-current="MangaVibe.page() === 'new-books' ? 'page' : null"
  page: openPluginPage,
  // a page of the plugin's own in Settings (#/settings/<key>), at this place in the list of pages; its
  // markup goes into the "settings" slot with x-show="section === '<key>'". Add it in the "start" event.
  // personal: everyone's (e.g. their own preferences); otherwise only admins see it. category: the card on
  // Settings' overview it's in (Plugin API 64: preferences, reading, library, server; plugins otherwise)
  settingsPage(pluginId, key, label, icon, at = Infinity, { personal = false, category = "plugins" } = {}) {
    // Settings' own addresses (the overview, a category on it, a plugin's page, Needs attention and the old
    // addresses of its lists): a page with one of them could never open
    if (!key || key === "overview" || key === "attention" || /^(category|plugin|att)-/.test(key)) {
      return console.warn(`${pluginId}: Settings page "${key}" left out: that key is one of Settings' own addresses`);
    }
    const app = Alpine.store("app"), nav = app.settingsNav.filter(([k]) => k !== key);
    nav.splice(Math.min(at, nav.length), 0, [key, label, icon, pluginId, personal, settingsCategory(category)]);
    app.settingsNav = nav;
  },
  // the reader, for a plugin that works on the page being read (Plugin API 12): where() gives
  // { book, series, page, pages } (ids; page from 0), or null while no book is open; redraw() draws
  // the pages' overlays again after the plugin changed what its page_overlay() gives
  // Plugin API 13, for remote and voice control: the rest does what the reader's own buttons do and gives
  // false while no book is open. state() is where() and more (labels, mode, the plugins' buttons and
  // overlays); step(forward) turns a page; goTo(page); openBook("next" | "previous" | id, page);
  // setMode("paged" | "vertical"); options(open): the reading options; overlay(plugin, on);
  // press(plugin, key): a book_actions button; leave(): back out of the reader; refresh(): open it again
  reader: { where: () => Reader.where(), redraw: () => Reader.redraw(), state: () => Reader.state(),
    step: (forward = true) => Reader.step(forward), goTo: (page) => Reader.goTo(page),
    openBook: (which, page = null) => Reader.openBook(which, page), setMode: (mode) => Reader.setMode(mode),
    options: (open = true) => Reader.options(open), overlay: (plugin, on = null) => Reader.overlay(plugin, on),
    press: (plugin, key) => Reader.press(plugin, key), leave: () => Reader.leave(),
    refresh: () => Reader.refresh(),
    // Plugin API 41, e.g. eye control: zoom(scale, x, y) around a screen point (paged; 1: fitted again),
    // pan(dx, dy) moves the page by pixels (vertical: scrolls) and gives how far it really moved
    zoom: (scale, x, y, animate = true) => Reader.zoom(scale, x, y, animate),
    pan: (dx, dy, animate = false) => Reader.pan(dx, dy, animate),
    // Plugin API 55, e.g. voice control: autoScroll(on, speed) starts or stops vertical mode's
    // auto-scroll, speed a step 1 (slow) to 10 (fast), kept as the person's setting; state().auto_scroll
    autoScroll: (on = true, speed = null) => Reader.autoScroll(on, speed),
    // Plugin API 102, the person's own keyboard shortcuts (#610, js/keys.js): keyAction(event, mode) is what a key
    // pressed does ("next", "bookmark"...) or null, keyHint(action) its key for a tooltip: " (F)", or ""
    keyAction: (e, mode = "paged") => ReaderKeys.action(e, mode), keyHint: (action) => ReaderKeys.hint(action) },
  // something the page can do for an assistant or voice control (the MCP plugin offers it as a tool
  // named <plugin id>__<name>), Plugin API 13. spec: { description, params: { name: { type,
  // description } }, required: [names] }; fn(args) gives the answer (text, or anything JSON can hold)
  // and may be async; throw to report an error. Only while the plugin is on.
  screenCommand(pluginId, name, spec, fn) {
    screenCommands.set(`${pluginId}\n${name}`, { plugin: pluginId, name, spec: spec || {}, fn });
  },
  screenCommands: () => [...screenCommands.values()].filter((c) => !stoppedPlugins.has(c.plugin)),
  // the reader for books of a format the page reader can't show, e.g. "epub-text" (light novels), for a
  // plugin that lists the format in its `reads` (Plugin API 14). impl: { open(el, book, ctl), close(),
  // and optional step(forward), goTo(page), options(open), back() }. open() fills `el` (the whole screen);
  // `book` is GET /api/books/<id>; ctl: { page, save(page, completed), leave(), openBook(which, page),
  // fullscreen() }. See docs/PLUGINS.md, "A reader of its own".
  registerReader(pluginId, format, impl) { bookReaders.set(`${pluginId}\n${format}`, impl); },
  // the settings changed elsewhere (another device, an assistant): load them again and show them
  async reloadSettings() {
    const s = await loadSettings();
    if (s.me) Alpine.store("app").me = s.me;
    dataChanged("series");
    await Reader.refresh();
    return s;
  },
  // the server refused something (an api() error): a plugin may know what to do, e.g. ask for a
  // library's password and then call retry(). Whether one did.
  async denied(err, retry) {
    if (err?.status !== 403) return false;
    return (await emitPlugins("denied", [err.detail, retry])).length > 0;
  },
};

/* ---------------- plugins' own pages (#/p/<key>, Plugin API 66, issue #434) ----------------
   Each running plugin's Plugin.pages, its markup in the "pages" slot (app/plugins/web.py pages_markup), shown
   while `page` is its key. An address no running plugin has says the page isn't available. */
function openPluginPage() {
  const app = Alpine.store("app");
  return app.view === "p" && app.pages.some((p) => p.key === app.sub) ? app.sub : null;
}

function pluginPages() {
  return {
    // the open page's key (null: none of the running plugins has it); the pages' markup shows by it, and
    // their components can watch it: this.$watch("page", (v) => { if (v === "my-page") this.load(); })
    get page() { return openPluginPage(); },
    // the tab's title: the open page's name, or that it isn't there. An x-effect, so it follows the plugin
    // being switched on or off while its page is open (a page may set a better one once it has loaded)
    title() {
      const app = this.$store.app;
      if (app.view !== "p") return;
      document.title = app.pages.find((p) => p.key === app.sub)?.label || t("This page isn't available");
    },
  };
}

// an event about a series (its first argument, e.g. series-info) skips the plugins that are off for it (#649)
function liveHandlers(event, only = null, about = null) {
  return pluginHandlers.filter(([id, e]) => e === event && !stoppedPlugins.has(id) && (!only || id === only)
      && MangaVibe.worksOn(id, about))
    .map(([, , fn]) => fn);
}

// run the plugins' handlers for an event in turn and give their answers (null/undefined/false left
// out). A failing handler is logged and skipped, unless strict (the caller shows the error).
async function emitPlugins(event, args = [], { only = null, strict = false } = {}) {
  const out = [];
  for (const fn of liveHandlers(event, only, args[0])) {
    try {
      const r = await fn(...args);
      if (r !== undefined && r !== null && r !== false) out.push(r);
    } catch (e) {
      if (strict) throw e;
      console.error(`A plugin failed in "${event}"`, e);
    }
  }
  return out;
}

// the same for events whose answer is needed at once (getters): handlers mustn't be async
function collectPlugins(event, ...args) {
  const out = [];
  for (const fn of liveHandlers(event, null, args[0])) {
    try {
      const r = fn(...args);
      if (r !== undefined && r !== null && r !== false) out.push(r);
    } catch (e) { console.error(`A plugin failed in "${event}"`, e); }
  }
  return out;
}

/* A plugin switched on or off in Settings: add or take out its markup, script and style in place
   (the page loads with the switched-on ones already in, app/plugins/web.py), and tell it ("start",
   "stop"). Its script stays loaded once it ran; switched off, its handlers don't run. A slot can be in a
   repeated part of the page (e.g. each folder's row in Settings): it's filled in the shown copies and in
   the <template> they're made from. */
function eachRoot(fn, root = document) {
  fn(root);
  for (const t of root.querySelectorAll("template")) eachRoot(fn, t.content);
}

function filledSlots() {
  const out = new Set();
  // (.plugin-ui: the menu's slot has the app's own entries in it too)
  eachRoot((root) => root.querySelectorAll(".plugin-slot").forEach((s) => s.querySelector(".plugin-ui") && out.add(s.dataset.slot)));
  return [...out];
}

// Alpine's own watch for new elements is paused while plugin markup goes in or out: each box is set up
// (or taken down) here, one at a time, so a mistake in one doesn't stop the others
function removeMarkup(id) {
  eachRoot((root) => root.querySelectorAll(".plugin-ui").forEach((box) => {
    if (box.dataset.plugin !== id) return;
    if (root === document) Alpine.destroyTree(box);
    Alpine.mutateDom(() => box.remove());
  }));
}

function addMarkup(id, slot, markup, order = 50) {
  eachRoot((root) => root.querySelectorAll(`.plugin-slot[data-slot="${slot}"]`).forEach((host) => {
    const box = Object.assign(document.createElement("div"), { className: "plugin-ui", innerHTML: markup });
    box.dataset.plugin = id;
    box.dataset.order = order;
    // in its place by order (app/plugins/web.py fill_slots): before the first box that goes after it
    const next = [...host.children].find((b) => b.classList.contains("plugin-ui") && +(b.dataset.order ?? 50) > order);
    Alpine.mutateDom(() => host.insertBefore(box, next || null));
    // in the page: set it up now, with what's around it (e.g. a folder row's l); in a <template>:
    // Alpine sets it up when it makes a copy
    if (root === document) {
      try { Alpine.initTree(box); } catch (e) { console.error(`Plugin ${id}: its ${slot} markup failed`, e); }
    }
  }));
}

async function addPluginUi(id) {
  // safe mode: the page has only the built-in plugins, so their pages' owners are worked out among them
  const ui = await api(`/api/plugins/${encodeURIComponent(id)}/ui${Alpine.store("app").safe ? "?safe=1" : ""}`);
  if (ui.css && !document.querySelector(`link[href="${ui.css}"]`)) {
    // before the app's stylesheet: still outside its layers, and the owner's custom.css comes after it
    const link = Object.assign(document.createElement("link"), { rel: "stylesheet", href: ui.css,
      onload: applyTheme });  // whose accent shows now, and the browser's bars in the page's colour
    document.querySelector('link[rel="stylesheet"]').before(link);
  }
  if (ui.js && !document.querySelector(`script[src="${ui.js}"]`)) {
    await new Promise((ok, fail) => document.body.append(
      Object.assign(document.createElement("script"), { src: ui.js, onload: ok, onerror: fail })));
  }
  removeMarkup(id);  // never twice
  // its own pages first, so their markup starts knowing whether it's open (an open #/p/<key> of it shows)
  const app = Alpine.store("app");
  app.pages = [...app.pages.filter((p) => p.plugin !== id), ...(ui.pages || [])];
  for (const [slot, markup] of Object.entries(ui.html)) addMarkup(id, slot, markup, ui.order?.[slot] ?? 50);
  app.pluginSlots = filledSlots();
  stoppedPlugins.delete(id);
  await emitPlugins("start", [], { only: id });
}

async function removePluginUi(id) {
  await emitPlugins("stop", [], { only: id });
  stoppedPlugins.add(id);
  removeMarkup(id);
  const app = Alpine.store("app");
  if (id in app.listScope) {
    const { [id]: _, ...rest } = app.listScope;
    app.listScope = rest;
  }
  app.settingsNav = app.settingsNav.filter((x) => x[3] !== id);
  app.pages = app.pages.filter((p) => p.plugin !== id);  // an open one says it isn't available
  app.pluginSlots = filledSlots();
  window.refreshAttentionCount?.();
}
