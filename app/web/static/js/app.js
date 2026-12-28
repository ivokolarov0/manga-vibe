/* MangaVibe UI with Alpine.js (https://alpinejs.dev). The markup lives in the Jinja templates in
   app/web/templates (page.html first);
   this file holds the data and actions. The reader is plain JS in reader.js.

   Routes use the URL hash:
     #/                   Home (rows of what's new)
     #/library?genre=..   library (filters in the URL)   #/series/12?tab=files  series page
     #/continue           continue reading               #/read/34?page=5       reader
     #/read/34?page=5&continue=1  Continue: the newest place in the series; page only when the server can't say (#644)
     #/settings           settings                       #/settings/attention/gaps  needs attention, a list
     #/settings/plugin-mal_profile_sync  one plugin's settings page
     #/p/new-books        a plugin's own page (Plugin.pages, Plugin API 66)                            */
"use strict";

const STATUS_LABELS = { unread: t("Unread"), reading: t("Reading"), completed: t("Completed"),
  plan_to_read: t("Plan to read"), on_hold: t("On hold"), dropped: t("Dropped") };
const PUB_LABELS = { RELEASING: t("Releasing"), FINISHED: t("Finished"), HIATUS: t("Hiatus"), CANCELLED: t("Cancelled"),
  NOT_YET_RELEASED: t("Not yet released"), UNKNOWN: t("Unknown status") };
const COUNTRY = { JP: t("Manga"), KR: t("Manhwa"), CN: t("Manhua"), TW: t("Manhua") };
/* The library's filters and sorts are the library-query plugin's (Plugin API 16, issue #204): what
   GET /api/library/schema says, worked out once into what the sheets, chips and saved searches use, and
   kept in $store.app.lib (so they redraw when another plugin takes over the job). By kind:
   - choice: a group of options in the filter sheet (comma-separated values: read=unread,reading)
   - tags: the Genres and Tags groups (include/exclude; one parameter per value: genre=A&genre=B)
   - names: free-text names, one parameter per value (author=A&author=B), each a chip "Author: A";
     a group in the filter sheet lists the names `source` gives ([{name, count}], e.g. /api/authors)
   - length: published totals within a range per unit (<unit>_min, <unit>_max, length_unknown)
   - dates: from one day to another (its two params, 2026-10-01; either may be left out), with the kit's
     date picker; the API also gets the browser's time zone (tz)
   - toggle "fav" and the "read" choice also make the quick buttons; letter: the Starts with group
   - text: the search box, with the filters that can be typed in it (typed); anything "hidden" only comes through links and assistants
   The schema's labels are English (assistants read it too): they're shown with t() (issue #263). */
function deriveLib(s = {}) {
  const filters = (s.filters || []).map((f) => ({ ...f, label: t(f.label || ""),
    options: f.options?.map(([v, label]) => [v, t(label)]), units: f.units?.map(([u, label]) => [u, t(label)]) }));
  const sorts = (s.sorts || []).map((x) => ({ ...x, label: t(x.label || ""), order_labels: x.order_labels?.map((l) => t(l)) }));
  const choices = filters.filter((f) => f.kind === "choice" && !f.hidden && f.params?.length);
  const tags = filters.find((f) => f.kind === "tags");
  const length = filters.find((f) => f.kind === "length");
  const names = filters.filter((f) => f.kind === "names" && f.params?.length);
  const dates = filters.filter((f) => f.kind === "dates" && !f.hidden && f.params?.length === 2);
  const read = choices.find((f) => f.params[0] === "read");
  return {
    plugin: s.plugin || null,
    // the kinds and the names' params the Filter sheet leaves out (hidden: true); links with them still work
    // and show as chips
    hidden: [tags, length].filter((f) => f?.hidden).map((f) => f.kind)
      .concat(names.filter((f) => f.hidden).map((f) => f.params[0])),
    // [param, title, { value: label }] for each choice group of the filter sheet
    groups: choices.map((f) => [f.params[0], f.label, Object.fromEntries(f.options || [])]),
    sorts: sorts.map((x) => [x.key, x.label]),
    sortInfo: Object.fromEntries(sorts.map((x) => [x.key, x])),
    defaultSort: s.default_sort || sorts[0]?.key || "",
    repeated: [...(tags ? tags.params : []), ...names.map((f) => f.params[0])],  // one URL parameter per value
    tags: !!tags,
    names: names.map((f) => [f.params[0], f.label, f.source || ""]),  // [param, label, source] of each names filter
    listKeys: [...choices.map((f) => f.params[0]), ...(tags ? tags.params : []), ...names.map((f) => f.params[0])],
    lengthUnits: length ? length.units || [] : [],
    lengthKeys: length ? length.params || [] : [],
    dates: dates.map((f) => [f.key, f.label, ...f.params]),  // [key, label, from param, to param]
    letter: filters.some((f) => f.kind === "letter" && !f.hidden),
    fav: filters.some((f) => f.kind === "toggle" && f.params?.[0] === "fav"),
    typed: filters.find((f) => f.kind === "text")?.typed || [],  // what can be typed in the search box (js/suggest.js)
    readValues: read ? read.options.map(([v]) => v) : [],
    params: [...(s.params || []), "sort", "order"],  // what a search is (saved searches keep these)
  };
}
// the library-query plugin's filters, as worked out above (before the schema is loaded: none)
const lib = () => window.Alpine?.store("app")?.lib || NO_LIB;
const NO_LIB = deriveLib();
async function loadLibrarySchema() {
  try { Alpine.store("app").lib = deriveLib(await api("/api/library/schema")); } catch {}
}
// "10–50 chapters", "100+ chapters", "up to 10 volumes"; "" when that unit has no range. The words of the
// built-in units; another plugin's unit is shown by its key
const LENGTH_WORDS = {
  chapters: { one: (n) => tn("{n} chapter", "{n} chapters", n), range: (from, to) => t("{from}–{to} chapters", { from, to }),
              min: (n) => t("{n}+ chapters", { n }), max: (n) => t("Up to {n} chapters", { n }) },
  volumes: { one: (n) => tn("{n} volume", "{n} volumes", n), range: (from, to) => t("{from}–{to} volumes", { from, to }),
             min: (n) => t("{n}+ volumes", { n }), max: (n) => t("Up to {n} volumes", { n }) },
};
function lengthLabel(p, unit) {
  const lo = p.get(`${unit}_min`), hi = p.get(`${unit}_max`);
  const w = LENGTH_WORDS[unit] || { one: (n) => `${n} ${unit}`, range: (a, b) => `${a}–${b} ${unit}`,
                                    min: (n) => `${n}+ ${unit}`, max: (n) => `≤ ${n} ${unit}` };
  if (lo && hi) return lo === hi ? w.one(+lo) : w.range(lo, hi);
  if (lo) return w.min(lo);
  return hi ? w.max(hi) : "";
}
// "Added: 1 Oct – 15 Nov", "Added: since 1 Oct", "Added: until 15 Nov"; "" when neither day is given. f is
// one of lib().dates: [key, label, from param, to param]
function datesLabel(p, [, label, from, to]) {
  const date = kit.get("date"), a = p.get(from), b = p.get(to);
  if (a && b) return t("{label}: {from} – {to}", { label, from: date.short(a), to: date.short(b) });
  if (a) return t("{label}: since {from}", { label, from: date.short(a) });
  return b ? t("{label}: until {to}", { label, to: date.short(b) }) : "";
}
// the browser's time zone, sent with the library's requests (not kept in the URL), so a filter's days are
// the person's own (the Added filter, #322)
const TIME_ZONE = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch { return ""; } })();
// first-letter filter (letter=B); "#" is everything else: numbers, symbols, other scripts
const LETTERS = ["#", ..."ABCDEFGHIJKLMNOPQRSTUVWXYZ"];
// the quick buttons above the grid, each shown while the library-query plugin has its filter (lib())
const QUICK = [["", t("All")], ["unread", t("Unread")], ["reading", t("Reading")], ["completed", t("Completed")],
  ["plan_to_read", t("Plan to read")], ["fav", t("Favorites")]];  // Favorites gets a star icon (templates/views/library.html)
const quickButtons = () => QUICK.filter(([v]) => v === "" || (v === "fav" ? lib().fav : lib().readValues.includes(v)));
// the Needs attention lists: [key, label, help, alert], the plugins' (attention:list, Plugin API 21: the page
// gets them as MV_ATTENTION_LISTS). alert: its rows count towards the red numbers
const ATT_TABS = (window.MV_ATTENTION_LISTS || []).map((l) => [l.key, l.label, l.help, !!l.alert]);
// pages of plugins (built in then, in repos of their own now) that were Settings pages before they had their own (#434): #/settings/<key>
// goes to #/p/<key> whether or not their plugin is on
const MOVED_PAGES = ["new-books", "collections", "stats", "releases", "want"];
// how many rows a list has (not the ignored ones), from the counts loaded inside Settings ($store.app.att):
// for the overview's row; the page's tabs count the same, or one library's (attentionView's count())
const attCount = (k) => Alpine.store("app").att?.counts?.[k] || 0;

// a provider's extra value (series_meta) as text for the series page: yes/no, a list joined, objects as JSON
const extraText = (v) => typeof v === "boolean" ? (v ? t("Yes") : t("No"))
  : Array.isArray(v) ? v.map(extraText).join(", ")
  : v !== null && typeof v === "object" ? JSON.stringify(v) : String(v ?? "");
const ID_NAMES = { anilist: "AniList", mal: "MyAnimeList", mangaupdates: "MangaUpdates", mangadex: "MangaDex", mangabaka: "MangaBaka" };

/* ---------------- small helpers ---------------- */

// genre/exclude (the tags filter's parameters) hold free-text tag names (may contain commas): one URL
// param per value. The other filters use fixed values, joined with commas.
const getList = (p, k) => lib().repeated.includes(k) ? p.getAll(k).filter(Boolean)
  : (p.get(k) || "").split(",").filter(Boolean);
function setList(p, k, values) {
  p.delete(k);
  if (lib().repeated.includes(k)) values.forEach((v) => p.append(k, v));
  else if (values.length) p.set(k, values.join(","));
}
/* The library's address, with its filters: #/library?genre=Isekai (#/ is Home) */
function libraryAt(params) {
  const qs = new URLSearchParams(params).toString();
  return "#/library" + (qs ? "?" + qs : "");
}
// the library's query, while the address is the library's
function libParams() {
  const [path, query] = location.hash.slice(1).split("?");
  return path === "/library" ? new URLSearchParams(query || "") : new URLSearchParams();
}
// filter, sort and search changes go back to page 1
function navigateLibrary(p) {
  p.delete("page");
  location.replace(libraryAt(p));
}
const libraryUrl = (params) => "#/library?" + new URLSearchParams(params).toString();
const scoreCls = (s) => (s >= 90 ? "hi" : s >= 70 ? "mid" : "lo");
const kindOf = (s) => s.format === "NOVEL" ? t("Novel") : s.format === "ONE_SHOT" ? t("One-shot") : COUNTRY[s.country_of_origin];

// "8 / 8 volumes · complete", "120 / 150 chapters · some missing"; empty when there's no total to compare with.
// Marked complete by hand (omnibus editions): "12 / 37 volumes · complete (set by you)".
function ownedText(c) {
  return c.unit === "chapter" ? tn("{owned} / {n} chapter", "{owned} / {n} chapters", c.total, { owned: c.owned })
    : tn("{owned} / {n} volume", "{owned} / {n} volumes", c.total, { owned: c.owned });
}
function haveText(c) {
  if (c?.manual) return (c.total ? ownedText(c) + " · " : "") + t("complete (set by you)");
  if (!c?.total) return "";
  return ownedText(c) + ({ complete: " · " + t("complete"), incomplete: " · " + t("some missing") }[c.state] || "");
}

// The edition the volumes count against, when it isn't the regular one: "Kanzenban · 18 volumes (regular: 27)"
function editionText(c) {
  const e = c?.edition;
  if (!e) return "";
  return [e.names.join(", "), tn("{n} volume", "{n} volumes", e.volumes)
            + (e.regular && e.regular !== e.volumes ? " " + t("(regular: {n})", { n: e.regular }) : ""),
          e.manual ? t("set by you") : t("from the pages per volume")].filter(Boolean).join(" · ");
}

// The Edit form's Edition choices: [value, label]; "0" is automatic
function editionOptions(s) {
  const out = [["0", t("Automatic")]], seen = new Set();
  const add = (n, names) => {
    if (!n || seen.has(n)) return;
    seen.add(n);
    out.push([String(n), tn("{n} volume", "{n} volumes", n)
      + (names?.length ? ` · ${names.join(", ")}` : n === s.volumes_total ? " · " + t("regular") : "")]);
  };
  add(s.volumes_total, []);
  for (const e of s.editions || []) add(e.volumes, e.names);
  add(s.edition_volumes, []);
  return out;
}

/* What a series card shows (Settings → Display → Series cards, #607), from the card_* settings: { title, unread,
   progress, marks, favorite, incomplete } true or false, and line: status | author | year | score | none.
   $store.app.card, for views MangaVibe.ui.card. All of it until the settings are loaded. */
const CARD_PARTS = ["title", "unread", "progress", "marks", "favorite", "incomplete"];
const cardShows = () => ({ line: settings.card_line || "status",
  ...Object.fromEntries(CARD_PARTS.map((k) => [k, settings[`card_${k}`] !== false])) });

// a card's line under the title, the one picked in Settings; "" when there's none, or the series has no such thing
function cardSub(s) {
  const line = Alpine.store("app").card.line;
  if (line === "none") return "";
  if (line === "author") return s.author || "";
  if (line === "year") return s.start_year ? String(s.start_year) : "";
  if (line === "score") return s.average_score ? `★ ${pct(s.average_score)}` : "";
  const st = s.reading_status, read = s.book_count - s.unread_count;
  if (st === "completed") return STATUS_LABELS.completed;  // the poster has the ✓ or ✕ badge
  if (st === "dropped") return STATUS_LABELS.dropped;
  if (st === "reading") return `${STATUS_LABELS.reading} · ${read}/${s.book_count}`;
  if (st === "unread") return `${STATUS_LABELS.unread} · ` + tn("{n} book", "{n} books", s.book_count);
  return STATUS_LABELS[st] || st;
}

/* "today", "yesterday", "3 days ago", "2 months ago" for a time in ms */
const RELATIVE = new Intl.RelativeTimeFormat(LANG, { numeric: "auto" });
function ago(ms) {
  const days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(ms).setHours(0, 0, 0, 0)) / 864e5);
  if (days < 7) return RELATIVE.format(-Math.max(days, 0), "day");
  if (days < 30) return RELATIVE.format(-Math.floor(days / 7), "week");
  if (days < 365) return RELATIVE.format(-Math.floor(days / 30), "month");
  return RELATIVE.format(-Math.floor(days / 365), "year");
}

/* ---------------- global store + router ---------------- */

/* x-dialog and the UI kit's other pieces are in js/kit.js (MangaVibe.kit, docs/UI-KIT.md) */

document.addEventListener("alpine:init", () => {
  alpineStarted = true;  // plugin scripts loaded from now on run MangaVibe.onStart() at once
  Alpine.store("app", {
    pluginSlots: filledSlots(),  // the page's slots plugins put something in (see window.MangaVibe)
    // the server's name ("" for none), title (never empty), logo and favicon (app/branding.py, #603); showBrand()
    brand: window.MV_BRAND,
    // the person's menu (#606, app/api/menu.py state()): { order, hidden, names, links, start, icons }. Change it
    // with setMenu(), which arranges the nav's entries too
    menu: window.MV_MENU,
    menuItems: null,     // its entries as they are in the nav (arrangeMenu); null: the nav doesn't use nav_items()
    menuMore: false,     // the bar has no room for all of them: the More button shows
    menuBurger: false,   // the bar is the tabs under the top bar on a phone: that button is a burger (#635)
    menuSettings: false,  // Settings is behind it
    // the number on that button: Settings' Needs attention count, which nobody would see in the sheet
    get menuCount() { return this.menuSettings ? this.attentionCount : 0; },
    menuLink: null,      // the link being added ({}) or changed (one of menu.links), in its dialog (menuLink())
    // what screen readers and the tooltip say for Settings when it has another name in the menu
    get settingsName() {
      const name = this.menu.names.settings || t("Settings");
      return this.attentionCount ? t("{name} ({n} need attention)", { name, n: this.attentionCount }) : name;
    },
    view: null,         // home | library | series | continue | settings | read | p (a plugin's page)
    id: null,            // series id for the series page
    params: {},          // query params of the current route
    query: "",           // raw query string (library filters)
    sheet: null,         // which bottom sheet is open: "filter" | "sort" | "letter" | "menu" (the bar's More) | null
    folderPicker: false,
    fix: { open: false, seriesId: null, onDone: null },
    edit: { open: false, seriesId: null, onDone: null, tab: "info" },
    seriesBack: false,   // the series page was opened from inside the app, so its Back button can go back
    attentionCount: 0,
    unread: 0,           // the person's unread notifications: the bell's count (refreshUnread, notifBell)
    notifDirty: 0,       // bumped when the notifications changed: an open panel or page loads them again
    notifVersion: null,  // GET /api/notifications' version as last seen (refreshUnread compares it)
    att: null,           // the Needs attention lists' counts (loaded by refreshAttentionCount inside Settings)
    attPage: null,       // the open list's page: { list, page, pages, rows, ignored: with the ignored ones }
    attLoading: false,   // they're on their way
    attError: "",        // why they couldn't be loaded (Needs attention says so while its page isn't here)
    showIgnored: false,
    sub: null,           // second part of the route, e.g. "display" in #/settings/display
    sub2: null,          // and the third, e.g. "gaps" in #/settings/attention/gaps
    providers: [],
    providerName(id) { return this.providers.find((p) => p.id === id)?.name || id; },
    meta: null,          // GET /api/metadata/status, polled while Settings is open
    // automatic matching in progress: { done, total, pct, current, left } for the progress bar, else null
    get metaProgress() {
      const m = this.meta;
      if (!m || !(m.current || m.queued)) return null;
      const done = m.batch_done || 0, total = done + m.queued + (m.current ? 1 : 0);
      let left = "";
      if (m.batch_started && done >= 5) {  // a few series in, the pace is known
        const min = Math.round((Date.now() / 1000 - m.batch_started) / done * (total - done) / 60);
        left = min < 1 ? t("less than a minute left")
          : min < 60 ? t("about {min} min left", { min })
            : t("about {h} h {min} min left", { h: Math.floor(min / 60), min: min % 60 });
      }
      return { done, total, pct: Math.floor((done / total) * 100), current: m.current, left };
    },
    changes: Object.fromEntries(DATA_KINDS.map((k) => [k, 0])),  // how often each kind changed: dataChanged() (js/changes.js)
    // the two flags from before that, which plugins bump (Remote control: app.libraryDirty++)
    get libraryDirty() { return this.changes.series; },
    set libraryDirty(_) { dataChanged("series"); },
    get progressDirty() { return this.changes.progress; },
    set progressDirty(_) { dataChanged("progress"); },
    update: null,        // GET /api/update: running version, newest version on GitHub
    updateError: "",     // why GET /api/update failed while `update` is still null (Settings → Updates says so)
    updating: null,      // an install in progress: { state, message, error }
    updatingBack: false, // ...that goes back to an earlier version
    theme: document.documentElement.dataset.theme,  // "dark" | "light", as shown now (applyTheme)
    card: cardShows(),   // what the series cards show, each person's own
    // the classes of a card's link: a completed or dropped series' paler cover (library.css), part of its mark
    cardMarks(s) {
      return { done: this.card.marks && s.reading_status === "completed", dropped: this.card.marks && s.reading_status === "dropped" };
    },
    inApp: !!androidApp, // running inside the Android app (android/)
    // /?safe=1: the page has no markup, scripts or styles of the owner's own plugins (app/main.py), only
    // the built-in ones, so a plugin that breaks the page can be switched off (Plugin API 15)
    safe: !["", "0", "false"].includes(new URLSearchParams(location.search).get("safe") ?? ""),
    appBanner: ANDROID && !androidApp && !appBannerDismissed(),  // "Read in the app" on the library
    openFix(seriesId, onDone) { this.fix = { open: true, seriesId, onDone }; },
    openEdit(seriesId, onDone, tab = "info") { this.edit = { open: true, seriesId, onDone, tab }; },
    // the library's filters and sorts: the library-query plugin's (deriveLib, GET /api/library/schema)
    lib: deriveLib(),
    // what plugins add to every list's API call, per plugin: { libraries: { shelf: 3 } } (MangaVibe.setListScope)
    listScope: {},
    // what the lists depend on besides their own filters: they reload when it changes
    get listKey() { return `${JSON.stringify(this.listScope)}:${this.changes.lists}`; },
    // Settings' pages: [key, label, icon, plugin id (a plugin's own page), personal, category]
    // (MangaVibe.settingsPage)
    settingsNav: SETTINGS_NAV.map((x) => [...x]),
    // the running plugins' own pages, #/p/<key> (Plugin API 66): { key, label, icon, category, plugin }
    pages: (window.MV_PLUGIN_PAGES || []).map((p) => ({ ...p })),
    // who is using the app (GET /api/settings "me"): without accounts, the owner, who may do everything
    me: { id: 1, name: "", can_manage: true },
    get admin() { return this.me.can_manage; },  // settings, folders, metadata, deleting...
    get accounts() { return !!this.me.name; },  // accounts are on: only then does who's using it have a name
  });

  // the series page's data and actions (MangaVibe.series): loads the series the route shows by itself
  Alpine.store("series", seriesController());
  // the library page's and Continue reading's (MangaVibe.library, MangaVibe.continue)
  Alpine.store("library", libraryController());
  Alpine.store("continue", continueController());
  Alpine.store("home", homeController());  // the Home page's rows (MangaVibe.home)

  window.addEventListener("mv-theme", (e) => (Alpine.store("app").theme = e.detail));
  window.addEventListener("mv-settings", () => {
    Object.assign(Alpine.store("app").card, cardShows());
    dataChanged("settings");
  });

  let lastView = null, libraryScroll = 0, homeScroll = 0;
  history.scrollRestoration = "manual";  // we restore the library's and Home's positions ourselves
  function route() {
    const app = Alpine.store("app");
    const [path, query] = location.hash.slice(1).split("?");
    const parts = (path || "/").split("/").filter(Boolean);
    const params = new URLSearchParams(query || "");
    // old addresses of the Needs attention lists: #/attention?tab=<list> (before Settings had it) and
    // #/settings/att-<list> (one Settings page per list, before issue #435): now tabs of one page
    if (parts[0] === "attention" || (parts[0] === "settings" && parts[1]?.startsWith("att-"))) {
      const list = parts[0] === "attention" ? params.get("tab") : parts[1].slice(4);
      return location.replace(`#/settings/attention${list ? "/" + list : ""}`);
    }
    // a plugin's page that was in Settings before it had one of its own (#434, e.g. #/settings/new-books):
    // its own address now, with the rest of the old one. The built-in pages that moved go there even while
    // their plugin is off, where the page says it isn't available (not an empty Settings page)
    if (parts[0] === "settings" && parts[1] && !app.settingsNav.some(([k]) => k === parts[1])
        && (MOVED_PAGES.includes(parts[1]) || app.pages.some((p) => p.key === parts[1]))) {
      return location.replace(`#/p/${parts.slice(1).join("/")}${query ? "?" + query : ""}`);
    }
    // #/ is Home and the library is #/library: an old library address with filters (#/?genre=…, a bookmark or
    // a plugin's link) opens the library with them
    if (!parts[0] && query) return location.replace(libraryAt(params));
    const view = parts[0] || "home";
    if (view === "read") Reader.open(+parts[1], params.get("page"),
      lastView === "read" ? undefined : lastView !== null,  // next book: keep where the reader was opened from
      params.get("continue"));
    else readerClosed(Reader.close());
    if (view !== lastView) {  // filter changes stay on the library: keep the sheet open
      app.sheet = null;
      app.folderPicker = false;
      app.fix.open = false;
      app.edit.open = false;
    }
    // all pages share one document: start new pages at the top, give the library its old position back
    const newId = parts[1] && /^\d+$/.test(parts[1]) ? +parts[1] : null;
    const newSub = parts[1] || null;
    let scrollTarget = null;
    if (view !== lastView || newId !== app.id || ((view === "settings" || view === "p") && newSub !== app.sub)) {
      if (lastView === "library") libraryScroll = scrollY;
      if (lastView === "home") homeScroll = scrollY;  // back from a series opened on Home: the same row
      scrollTarget = view === "library" ? libraryScroll : view === "home" ? homeScroll : 0;
    }
    // a series opened from another page can go back to it; one opened directly (link, fresh tab) has
    // nowhere to go back to. Coming back from the reader or switching tabs keeps what it was.
    if (view === "series" && lastView !== "read" && (lastView !== "series" || newId !== app.id)) {
      app.seriesBack = lastView !== null;
    }
    const attBefore = JSON.stringify(attentionAsk(app));
    app.view = view;
    app.id = newId;
    app.sub = newSub;
    app.sub2 = parts[2] || null;
    app.params = Object.fromEntries(params);
    // Settings loads the lists' counts; outside it they're dropped, so coming back never works from old ones
    // (Needs attention would pick its tab from counts that are no longer true). Needs attention also loads
    // the page the address asks for
    const attNow = attentionAsk(app);
    if (!attNow) app.attPage = null;
    if (view !== "settings") Object.assign(app, { att: null, attError: "", attLoading: false });
    else if (lastView !== "settings" || JSON.stringify(attNow) !== attBefore) refreshAttentionCount();
    app.query = view === "library" ? params.toString() : app.query;
    lastView = view;
    if (scrollTarget !== null) {
      // Alpine updates the page in a microtask queued by the changes above; this one runs right after
      // it, before the page is painted (Alpine.nextTick waits for a timer, so the new page showed at
      // the old position for a frame). Once more on the next frame in case the layout grew.
      const y = scrollTarget;
      queueMicrotask(() => { scrollTo(0, y); requestAnimationFrame(() => scrollTo(0, y)); });
    }
    requestAnimationFrame(navTabInView);
  }
  window.addEventListener("hashchange", route);

  /* the bar under the top bar on a phone scrolls sideways when its entries don't fit (layout.css), in a nav that
     draws its own entries; one with nav_items() always fits (#635) and nothing happens here. The current one is brought into view, only sideways (scrollIntoView could move the page too). On a page
     change, and when the bar changes size: Navigation bar set to Top, the phone turned, the window resized.
     The current entry may sit deep in a plugin's slot; one in a group the bar hides (the Sidebar's
     .nav-section) has no width and is skipped */
  function navTabInView() {
    const nav = document.getElementById("bottomnav");
    const a = [...(nav?.querySelectorAll(":is(a, button.nav-entry).active") || [])].find((e) => e.offsetWidth);
    if (!nav || !a || nav.scrollWidth <= nav.clientWidth) return;
    const n = nav.getBoundingClientRect(), r = a.getBoundingClientRect();
    if (r.left < n.left) nav.scrollLeft -= n.left - r.left + 16;
    else if (r.right > n.right) nav.scrollLeft += r.right - n.right + 16;
  }
  const bottomNav = document.getElementById("bottomnav");
  // the menu's entries go where the person put them (arrangeMenu) before this: a bar that became smaller has
  // room for fewer
  if (bottomNav) new ResizeObserver(() => requestAnimationFrame(() => { arrangeMenu(); navTabInView(); })).observe(bottomNav);
  watchMenu();

  /* the badge polls a cheap count; every list's count only loads inside Settings, and rows only on Needs
     attention: the open list's page (issue #647). Of every library, whichever one the lists show (scopeParam):
     Needs attention has tabs of its own for them (issue #634) */
  const attLoader = pageLoader({ loading: "attLoading", failed: "attError" });  // js/loader.js
  let attNewest = null, attFor = "";  // the newest load, and what it asked for
  // done once the newest answer is in, also when that's a later call's: a row's buttons stay off until it's gone
  async function refreshAttentionCount() {
    let mine = attNewest = loadAttention();
    await mine;
    while (mine !== attNewest) await (mine = attNewest);
  }
  async function loadAttention() {
    const app = Alpine.store("app");
    if (!app.admin) return (app.attentionCount = 0);  // accounts: only admins fix what needs attention
    // a tab in the background asks nothing (the next minute's check in view brings it up to date)
    if (document.hidden) return;
    if (app.view !== "settings") {  // only the number on Settings: nothing says it's loading, or why it isn't here
      await attLoader.load({}, (opts) => api("/api/attention/count", opts), ({ count }) => { app.attentionCount = count; });
      return;
    }
    const ask = attentionAsk(app), ignored = app.showIgnored, wanted = JSON.stringify([ask, ignored]);
    if (wanted !== attFor) app.attError = "";  // that was about another list or page
    attFor = wanted;
    let listError = "";
    const shown = await attLoader.load(app, (opts) => api("/api/attention?counts=true"
      + (ask ? `&list=${ask.list}&page=${ask.page}${ask.part ? `&part=${encodeURIComponent(ask.part)}` : ""}${ignored ? "&ignored=true" : ""}`
        : ""), opts), ({ rows, page, pages, error, ...counts }) => {
      if (app.view !== "settings") return false;  // Settings was left while it loaded
      app.att = counts;
      app.attentionCount = counts.count;
      if (!ask) return;
      if (error) {  // only this list's plugin failed: the counts are fine
        app.attPage = null;
        listError = error;
        return;
      }
      if (page !== ask.page) {  // past the end (e.g. its last row was fixed): the last page, in the address too
        history.replaceState(history.state, "", attentionAddress(ask.list, page, ask.part));
        app.params = { ...(ask.part && { part: ask.part }), ...(page > 1 && { page: String(page) }) };
        app.sub2 = ask.list;  // the address may have had it as ?tab=
      }
      app.attPage = { list: ask.list, part: ask.part, page, pages, rows, ignored };
    });
    if (shown && listError) app.attError = listError;
  }
  queueMicrotask(async () => {
    await loadSettings().then((s) => s.me && (Alpine.store("app").me = s.me)).catch(() => {});
    await loadLibrarySchema();  // before plugins start: e.g. saved searches label their filters with it
    // plugins get ready before anything is shown, e.g. accounts: the login; libraries: lock them on a
    // new tab, pick one
    await emitPlugins("start");
    if (!Alpine.store("app").lib.plugin) await loadLibrarySchema();  // e.g. only now logged in (accounts)
    api("/api/providers").then((p) => (Alpine.store("app").providers = p)).catch(() => {});
    // opened without an address: the page the person picked (#606). #/ is Home, for them too
    if (location.hash.length < 2) history.replaceState(history.state, "", startAddress());
    route();
    refreshAttentionCount();
    setInterval(refreshAttentionCount, 60000);
    refreshUnread();
    setInterval(refreshUnread, 60000);
    refreshUpdate();
    setInterval(refreshUpdate, 3600000);  // the server asks GitHub once a day; this only reads its answer
  });
  window.refreshAttentionCount = refreshAttentionCount;
});

/* ---------------- Android app (android/) ----------------
   In the browser: a banner and Settings → Android app offer the app. In the app: the app sends the
   volume and back keys here (window.MangaVibeApp), and Settings → Android app changes the server. */

const ANDROID_PACKAGE = "io.github.ivokolarov0.mangavibe";

/* the APK attached to the newest release (built by .github/workflows/android.yml) */
function apkUrl() {
  const repo = Alpine.store("app").update?.repo || "ivokolarov0/manga-vibe";
  return `https://github.com/${repo}/releases/latest/download/MangaVibe.apk`;
}

/* Chrome opens the app at this page if it's installed (which also connects it to this server);
   if not, it downloads the APK instead */
function androidAppLink(url) {
  const enc = encodeURIComponent;
  return `intent://open#Intent;scheme=mangavibe;package=${ANDROID_PACKAGE};`
    + `S.url=${enc(url)};S.browser_fallback_url=${enc(apkUrl())};end`;
}

function openAndroidApp(url = location.href) { location.href = androidAppLink(url); }

function appBannerDismissed() {
  try { return localStorage.getItem("app-banner") === "dismissed"; } catch { return false; }
}

function dismissAppBanner() {
  try { localStorage.setItem("app-banner", "dismissed"); } catch {}
  Alpine.store("app").appBanner = false;
}

window.MangaVibeApp = {
  volumeKey: (dir) => Reader.volumeKey(dir),
  /* the app's text-to-speech finished reading what the reader gave it (read aloud) */
  spoke: (run) => Reader.spoke(run),
  /* …and started part i of it (so a change of speed can carry on from there) */
  speaking: (run, i) => Reader.speaking(run, i),
  /* the back button: true if the page handled it, false lets the app go back in history (or close) */
  back() {
    // a confirm or prompt (MangaVibe.confirm) is cancelled first, even over the reader
    if (kit.asking()) return dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })) || true;
    if (Reader.isOpen) return Reader.back();
    // every sheet and dialog closes on Escape
    const open = [...document.querySelectorAll(".modal, .sheet")].some((el) => el.getClientRects().length);
    if (open) dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    return open;
  },
  /* the app is back on screen after `away` ms (it doesn't always say so to the page itself) */
  resumed: (away) => cameBack(away),
};

/* The reader closed (#643): the pages show the places it got to at once (ReadPlaces, js/places.js), and load
   again once every save is answered. What the server says then stays, e.g. a newer place from another device.
   The places it didn't take (a save failed, or it kept another device's) are taken back first: that load may
   fail too.
   unsaved: the places while their saves are on their way. The page the reader closes onto may load meanwhile,
   and get an answer from before a save: it shows them on top of that. A new array each time it changes, so a
   load that was under way then can tell its answer is old (another one follows). */
let unsaved = [], placeKey = 0;
function readerClosed(left) {
  if (!left) return;  // it wasn't open
  const mine = unsaved = left.places;
  for (const p of mine) p.key = ++placeKey;
  const pages = ["series", "home", "continue"].map((k) => Alpine.store(k));
  if (mine.length) pages.forEach((p) => p.showPlaces(mine));
  left.lost.then((lost) => {
    if (unsaved === mine) unsaved = [];
    if (lost.length) pages.forEach((p) => p.dropPlaces(lost));
    dataChanged("progress");
  });
}

/* Back on screen (#430): another device may have read on meanwhile. The open reader checks where (and goes
   there); other pages load their progress again after a while away, so Continue opens the right book. */
let hiddenAt = 0, reloadedAt = 0;
function cameBack(away) {
  if (Reader.isOpen) return Reader.resumed();
  if (away < 20000 || Date.now() - reloadedAt < 3000) return;  // a quick look elsewhere; or said twice
  reloadedAt = Date.now();
  dataChanged("progress");
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") hiddenAt = Date.now();
  else if (hiddenAt) cameBack(Date.now() - hiddenAt);
});

/* ---------------- updates (toast + Settings → Updates) ---------------- */

async function refreshUpdate() {
  const app = Alpine.store("app");
  try {
    app.update = await api("/api/update");
    app.updateError = "";
  } catch (e) { app.updateError = e.message || String(e); }
}

/* The version is older than the database (updater.NeedsDbChoice): put back the copy made before
   newer versions changed it, keep the newer database, or cancel. Returns "restore", "keep" or null. */
function askDatabase(d, label) {
  const older = t("{version} is older than your database: newer versions have changed it since.", { version: label });
  const keep = t("Keep the newer database? {version} may not understand what newer versions added, and parts of it can break. Updating again fixes that.", { version: label });
  const buttons = [{ label: t("Keep the newer database"), value: "keep", danger: true }];
  let text = older + "\n\n" + keep;
  if (d.backup) {
    const when = d.backup.date ? fmtDateTime(d.backup.date) : t("an earlier update");
    text = older + "\n\n" + t("Put back the copy of the database made on {when}? Reading progress, settings and other changes made since then are lost.", { when })
      + "\n\n" + t("Or keep the newer database: {version} may not understand what newer versions added, and parts of it can break. Updating again fixes that.", { version: label });
    buttons.push({ label: t("Put back the copy"), value: "restore", danger: true });
  }
  return kit.ask({ title: t("Which database?"), text, buttons });
}

/* A plugin asks for permissions before it's installed: heading, then the permissions as a list. true: allowed. */
function askPermissions(heading, perms) {
  return kit.confirm({ title: t("Allow these permissions?"), text: heading, list: perms,
                       note: t("Allow them and install it?"), confirm: t("Allow and install") });
}

/* send(accepted permissions) installs a plugin; the server may ask twice: a plugin that works out its
   permissions by code first asks to run, then for those. Its answer, or null when the owner said no. */
async function sendApproved(send, heading) {
  const accepted = [];
  for (;;) {
    try { return await send(accepted); } catch (e) {
      const asked = (e.status === 409 && e.detail?.permissions || []).filter((x) => !accepted.includes(x));
      if (!asked.length) throw e;
      if (!await askPermissions(heading, asked)) { toast(t("Nothing was installed")); return null; }
      accepted.push(...asked);
    }
  }
}

/* Install a version (how.rollback: an earlier one), follow its progress, then reload the page when
   the new version answers. */
async function installUpdate(sha, how = {}) {
  const app = Alpine.store("app");
  const ask = async (d) => {
    const db = await askDatabase(d, how.label || t("This version"));
    if (db) return installUpdate(sha, { ...how, db });
    app.updating = null;
    toast(t("Nothing was changed"));
    refreshUpdate();
  };
  app.updating = { state: "installing", message: t("Starting…"), error: null };
  app.updatingBack = !!how.rollback;
  try {
    await api(how.rollback ? "/api/update/rollback" : "/api/update/install",
              { method: "POST", body: { sha, db: how.db || null } });
  } catch (e) {
    if (e.status === 409 && e.detail?.needs_db) return ask(e.detail.needs_db);
    app.updating = { state: "error", message: "", error: e.message };
    return;
  }
  let restarted = false;
  for (let i = 0; i < 900; i++) {  // pip can take a few minutes on a NAS
    await new Promise((r) => setTimeout(r, 1500));
    let u = null;
    try { u = await api("/api/update"); } catch { restarted = true; continue; }  // down while restarting
    if (u.current.sha === sha) { location.reload(); return; }
    if (u.status.state === "error") {
      if (u.status.needs_db && !how.db) return ask(u.status.needs_db);  // known once it was downloaded
      app.updating = { state: "error", message: "", error: u.status.error };
      app.update = u;
      return;
    }
    if (restarted && u.status.state === "idle") break;  // came back on the old version
    app.updating = { state: u.status.state, message: u.status.message, error: null };
  }
  app.updating = { state: "error", message: "",
    error: t("The new version did not start. MangaVibe went back to the previous one; see the container log.") };
  refreshUpdate();
}

// GET /api/update's "install": "docker", or the desktop app's platform ("windows", "mac", "linux").
// A version that needs more than files needs a new image, or the app's new download from its release.
const isDesktop = (kind) => !!kind && kind !== "docker";
function downloadFor(kind) {
  return kind === "mac" ? t("Download for Mac") : kind === "linux" ? t("Download for Linux") : t("Download for Windows");
}

/* The box while an update (or going back) runs: its progress, then the page reloads; or why it failed. A new
   version itself is a notification now (#513: update_notices.py, the bell's Update now, Skip, Later). */
function updateProgress() {
  return {
    get busy() { return this.$store.app.updating; },
    close() { this.$store.app.updating = null; },
  };
}

/* ---------------- what plugins add to every list ----------------
   e.g. the libraries plugin: shelf=3 for the library picked with its tabs (MangaVibe.setListScope). */

// "shelf=3&" for the list API calls; "" when no plugin adds anything
function scopeParam() {
  const p = new URLSearchParams(scopeEntries());
  return p.toString() ? `${p}&` : "";
}

function scopeEntries() {
  return Object.values(Alpine.store("app").listScope).flatMap((o) => Object.entries(o))
    .filter(([, v]) => v !== null && v !== undefined && v !== "").map(([k, v]) => [k, String(v)]);
}

/* ---------------- top bar ---------------- */

function topbar() {
  return {
    q: libParams().get("q") || "",
    timer: null,
    init() {
      this.$watch("$store.app.query", () => {
        if (document.activeElement !== this.$refs.search) this.q = libParams().get("q") || "";
      });
      // the filters that can be typed, suggested under the box (js/suggest.js, #622)
      const bar = this.$el;
      this.$nextTick(() => {
        const input = this.$refs.search;
        if (input) SearchSuggest.attach({ bar, box: input.closest(".search-box") || input, input,
          fields: () => lib().typed, load: (url) => this.names(url) });
      });
    },
    // the tags or people a filter offers, of the library picked; kept for a minute, not asked at each key
    kept: {},
    names(source) {
      const url = `${source}${source.includes("?") ? "&" : "?"}${scopeParam()}`, had = this.kept[url];
      if (had && Date.now() - had.at < 60000) return had.list;
      const list = api(url).catch(() => { delete this.kept[url]; return []; });
      this.kept[url] = { at: Date.now(), list };
      return list;
    },
    search() {
      clearTimeout(this.timer);
      this.timer = setTimeout(() => {
        const q = this.q.trim();
        if (this.$store.app.view !== "library") return (location.hash = libraryAt(q ? { q } : {}));
        const p = libParams();
        q ? p.set("q", q) : p.delete("q");
        navigateLibrary(p);
      }, 300);
    },
  };
}

/* ---------------- notifications: the bell, its panel and the page (#513) ---------------- */

/* The bell's count: how many of the person's notifications are unread (GET /api/notifications?limit=0, only
   the counts). Every minute while the tab is in view, like the Needs attention count. Its `version` changes
   whenever the inbox does (one added, replaced, read or deleted, here or on another device): then an open panel
   or page loads them again ($store.app.notifDirty). */
async function refreshUnread() {
  if (document.hidden) return;
  try {
    const app = Alpine.store("app"), r = await api("/api/notifications?limit=0");
    if (app.notifVersion !== null && r.version !== app.notifVersion) app.notifDirty++;  // not on the first check
    app.notifVersion = r.version;
    app.unread = r.unread_total;
  } catch {}
}

// the app's update notification (id.created_at) GET /api/update was last asked for: the panel and the page share it
let notifOfferSeen = null;

/* "5 minutes ago", "2 hours ago", then ago()'s days and weeks, for an ISO time */
function agoTime(iso) {
  const ms = Date.parse(iso), s = (Date.now() - ms) / 1000;
  if (s < 3600) return RELATIVE.format(-Math.max(1, Math.floor(s / 60)), "minute");
  if (s < 86400) return RELATIVE.format(-Math.floor(s / 3600), "hour");
  return ago(ms);
}

/* The person's notifications, newest first, with a tab per category that has any (ui/macros.html notif_inbox):
   what the bell's panel (notifBell) and the page (notifPage) share. `limit`: how many to load. `onScreen()`:
   whether it's on the screen now, so a change made elsewhere ($store.app.notifDirty) loads them again. Opening one
   marks it read and follows its link. */
function notifList(limit, onScreen) {
  const loader = pageLoader();  // js/loader.js
  return {
    loaded: false,   // came once: until then "Loading…" (or why it failed)
    loading: false,
    failed: "",      // said, with Try again, only the first time
    items: [],
    categories: [],  // every category, [{ key, label, icon }], in the person's language
    muted: [],       // the categories this person doesn't get (the page's switches)
    unread: {},      // category -> unread count
    tab: "all",
    // a tab per category that has notifications: loaded ones, or unread ones older than the `limit` loaded (the
    // server's counts are for all of them), so their count can always be cleared
    get tabs() {
      const have = new Set(this.items.map((n) => n.category));
      const unread = Object.values(this.unread).reduce((a, b) => a + b, 0);
      return [{ key: "all", label: t("All"), unread },
        ...this.categories.filter((c) => have.has(c.key) || this.unread[c.key])
          .map((c) => ({ ...c, unread: this.unread[c.key] || 0 }))];
    },
    get shown() { return this.tab === "all" ? this.items : this.items.filter((n) => n.category === this.tab); },
    // the server's count, not the loaded rows': an unread one past the limit counts too
    get unreadHere() { return (this.tabs.find((c) => c.key === this.tab)?.unread || 0) > 0; },
    // ?category= for what the open tab shows: all of them, or one category's
    get scope() { return this.tab === "all" ? "" : `?category=${encodeURIComponent(this.tab)}`; },
    mine: null,  // the notifDirty this one set itself (its own change: nothing to load again)
    init() {
      // changed elsewhere (the other of panel and page, or the poll saw a change): again, if it's on the screen
      watchValue(() => this.$store.app.notifDirty, (v) => v !== this.mine && onScreen.call(this) && this.load());
    },
    async load() {
      await loader.load(this, (opts) => api(`/api/notifications?limit=${limit}`, opts), (r) => {
        this.items = r.items;
        this.categories = r.categories;
        this.muted = r.muted || [];
        this.unread = r.unread;
        this.$store.app.unread = r.unread_total;
        this.$store.app.notifVersion = r.version;  // the poll compares with what's shown
        if (!this.tabs.some((c) => c.key === this.tab)) this.tab = "all";
        // a new version is offered: its buttons need GET /api/update's answer as it is now (checked hourly). Only
        // an admin may ask (one who no longer is keeps the row, without buttons), and only when it's new or changed
        const app = this.items.find((n) => !n.plugin && n.key === "app");
        const seen = app ? `${app.id}.${app.created_at}` : null;
        if (seen && seen !== notifOfferSeen && this.$store.app.admin) {
          notifOfferSeen = seen;
          refreshUpdate();
        }
        this.loaded = true;
      });
    },
    // tell the other one (panel or page). The version this one saw is old now: the poll's next answer is taken
    // as it is, not as a change
    changed() {
      this.$store.app.notifVersion = null;
      this.mine = ++this.$store.app.notifDirty;
    },
    pick(key) { this.tab = key; },
    iconOf(category) { return navIcon(this.categories.find((c) => c.key === category)?.icon || "info"); },
    labelOf(category) { return this.categories.find((c) => c.key === category)?.label || category; },
    when: agoTime,
    fullDate: (iso) => fmtDateTime(iso, { dateStyle: "full", timeStyle: "short" }),
    markedRead(n) {
      if (n.read) return;
      n.read = true;
      this.unread[n.category] = Math.max(0, (this.unread[n.category] || 1) - 1);
      this.$store.app.unread = Math.max(0, this.$store.app.unread - 1);
    },
    async openOne(n) {
      if (!n.read) {
        this.markedRead(n);
        // it failed (e.g. deleted on another device): what the server has, not what was guessed here
        api(`/api/notifications/${n.id}/read`, { method: "POST" }).then(() => this.changed(), () => this.load());
      }
      if (!n.link) return;
      this.leave();
      if (/^https?:\/\//i.test(n.link)) window.open(n.link, "_blank", "noopener");
      else if (n.link.startsWith("#")) location.hash = n.link;
      else location.href = n.link;
    },
    leave() {},  // following a link: the panel closes
    // ---- the app's "MangaVibe X is out" (update_notices.py, key "app"): Update now, Skip this version, Later.
    // The version is GET /api/update's offer (admins only, who are the ones it's sent to); none while an update
    // runs or after a failed one (Settings → Updates says why)
    offerOf(n) {
      if (n.plugin || n.key !== "app") return null;
      const app = this.$store.app, a = app.update?.available;
      return a && !a.skipped && !a.failed && !app.updating ? a : null;
    },
    updateNow(n) {
      const a = this.offerOf(n);
      if (!a) return;
      this.leave();
      installUpdate(a.sha);  // its progress shows in the update box, which reloads the page when it's done
    },
    async skipVersion(n) {
      const a = this.offerOf(n);
      if (!a) return;
      try {
        this.$store.app.update = await api("/api/update/skip", { method: "POST", body: { sha: a.sha } });
      } catch { return; }
      toast(t("This version is skipped. You'll be told about the next one."), 5000);
      this.changed();  // its notification is gone on the server
      await this.load();
    },
    later(n) {  // read: it stays in the list, the bell stops counting it
      this.markedRead(n);
      api(`/api/notifications/${n.id}/read`, { method: "POST" }).then(() => this.changed(), () => this.load());
    },
    async remove(n) {
      try {
        await api(`/api/notifications/${n.id}`, { method: "DELETE" });
      } catch { return this.load(); }  // e.g. already gone (another device): the list as the server has it
      this.markedRead(n);
      this.items = this.items.filter((x) => x.id !== n.id);
      if (!this.tabs.some((c) => c.key === this.tab)) this.tab = "all";
      this.changed();
    },
    async readAll() {
      try { await api(`/api/notifications/read${this.scope}`, { method: "POST" }); } catch { return this.load(); }
      this.changed();
      await this.load();
    },
    ask: (opts) => kit.confirm(opts),  // the panel keeps itself open around it (notifBell)
    async clearAll() {
      const one = this.tabs.find((c) => c.key === this.tab && c.key !== "all");
      const ok = await this.ask({
        title: one ? t("Clear the {name} notifications?", { name: one.label }) : t("Clear all notifications?"),
        text: t("They're deleted for you only. This can't be undone."),
        confirm: t("Clear"), danger: true,
      });
      if (!ok) return;
      try { await api(`/api/notifications${this.scope}`, { method: "DELETE" }); } catch { return this.load(); }
      this.changed();
      await this.load();
    },
  };
}

/* The bell's panel (ui/macros.html notifications_bell_markup): the newest 30, loaded each time it opens; "View all"
   goes to the page. */
function notifBell() {
  return withParts(notifList(30, function () { return this.open; }), {
    open: false,
    leave() { this.open = false; },
    // the confirm dialog is outside the panel, so the menu would close it (focus and clicks went out) and the
    // focus would be lost: close it first, then open it again with the focus on the bell
    asking: false,  // opened again after the confirm: not a new opening, nothing to load (@kit-open)
    async ask(opts) {
      this.asking = true;
      this.open = false;
      const ok = await kit.confirm(opts);
      this.open = true;
      await this.$nextTick();
      this.$root.querySelector(".notif-btn")?.focus();
      this.asking = false;
      return ok;
    },
  });
}

/* The Notifications page, #/notifications (views/notifications.html): up to 500, loaded each time it opens. */
function notifPage() {
  const here = () => Alpine.store("app").view === "notifications";
  const list = notifList(500, here), listInit = list.init, listLoad = list.load;
  return withParts(list, {
    init() {
      listInit.call(this);
      watchValue(() => this.$store.app.view, (v) => v === "notifications" && this.load());
      if (here()) this.load();  // opened at this address
    },
    async load() {
      if (here()) document.title = t("Notifications");
      await listLoad.call(this);
    },
    // a category's switch: off mutes it (nothing new in it reaches this person). The list changes at once, so a
    // second switch flipped before the first is saved builds on it; the saves go one after another, in order
    saving: Promise.resolve(),
    setMuted(key, off) {
      this.muted = off ? [...new Set([...this.muted, key])] : this.muted.filter((k) => k !== key);
      const want = [...this.muted];
      this.saving = this.saving.then(async () => {
        try {
          await api("/api/notifications/muted", { method: "PUT", body: { categories: want } });
          toast(off ? t("You won't get these any more") : t("You'll get these again"));
        } catch {
          await this.load();  // not saved: the switches show what is
        }
      });
    },
  });
}

/* `base` with `extra`'s properties put over it, getters kept as getters ({ ...base } would read them once). */
function withParts(base, extra) {
  return Object.defineProperties(base, Object.getOwnPropertyDescriptors(extra));
}

/* ---------------- library grid ---------------- */

// Visible page numbers with gaps collapsed, e.g. 1 … 4 5 6 … 20 ("…" entries are gaps).
function pageList(page, pages) {
  const out = [];
  for (let n = 1; n <= pages; n++) {
    if (n === 1 || n === pages || Math.abs(n - page) <= 1 || (page <= 3 && n <= 4) || (page >= pages - 2 && n >= pages - 3)) out.push(n);
    else if (out[out.length - 1] !== "…") out.push("…");
  }
  return out;
}

// a search without its filters: the search box and the sort stay
function withoutFilters(p) {
  for (const k of lib().params) if (k !== "q" && k !== "sort" && k !== "order") p.delete(k);
  return p;
}
// what a shuffled sort is shuffled by (sorts with `shuffle`, e.g. Random): another number, another order
const newSeed = () => String(Math.floor(Math.random() * 2 ** 31));
const VISIT_SEED = newSeed();
// the first letter a search filters by, as LETTERS has it (a link may say letter=a); "" for none
const letterOf= (p) => (p.get("letter") || "").trim().toUpperCase();

/* MangaVibe.library (Plugin API 19, issue #207): the library page's cards, filters, paging and
   multi-select, for the view that draws it (the view:library plugin's; built in:
   app/plugins/builtin/library_page). An Alpine store ($store.library). It loads what the address and the
   plugins' list scope say by itself; a view draws `items` and calls these. */
function libraryController() {
  // js/loader.js: one for the page, the next cards and the ones shown loaded again, so only the newest of them counts
  const loader = pageLoader();
  const cards = (filters, cursor, limit, opts) => api(`/api/series?cursor=${cursor}&limit=${limit}&${filters}`, opts);
  return {
    items: [], cursor: 0, done: false, loading: false, total: null, key: null, stale: false,
    paged: false, page: 1, size: 60, base: null,
    failed: "",  // why the last load didn't come (shown with "Try again"); "" when it did
    layout: "grid",  // grid (poster cards) | list (one series per row): the library_view setting
    end: null,       // the view's element at the end of the cards: near it, more are loaded (watchEnd)
    get quick() { return quickButtons(); },
    get lib() { return Alpine.store("app").lib; },
    init() {
      const app = () => Alpine.store("app");
      // reload when the filters (URL) change; keep cards + scroll position otherwise
      watchValue(() => app().query, () => { this.endSelect(); this.sync(); });
      watchValue(() => app().view, (v) => {
        if (v !== "library") this.endSelect();
        // a look at a series on the way is fine; back on Home or Settings, nobody is picking filters any more
        if (v === "home" || v === "settings") this.homeRow = null;
        this.sync();
        this.refresh();
      });
      // the list's key says whether the series or the settings change it. After reading only: update the cards in
      // place (now, or when the library is next shown)
      let progress = app().changes.progress;
      onDataChanged(["series", "settings", "progress"], () => {
        if (progress !== app().changes.progress) this.stale = true;
        progress = app().changes.progress;
        this.sync();
        this.refresh();
      });
      // a plugin changed what the lists show (e.g. another library, or one was unlocked)
      watchValue(() => app().listKey, () => { this.endSelect(); this.sync(); });
      queueMicrotask(() => this.sync());
    },
    // the view's element after the last card: more are loaded when it comes near the screen
    watchEnd(el) {
      this.end = el;
      new IntersectionObserver((entries) => {
        if (entries[0].isIntersecting && Alpine.store("app").view === "library" && !this.paged) this.loadMore();
      }, { rootMargin: "800px" }).observe(el);
    },
    // the filters without the page number, and what plugins add (e.g. the library picked): what the API
    // gets besides cursor/limit
    get filters() {
      const p = new URLSearchParams(Alpine.store("app").query);
      p.delete("page");
      // a shuffled list needs a seed, or its pages wouldn't fit together: the address's (setSort, a Home row's
      // "See all"), else this visit's
      if (lib().sortInfo[p.get("sort")]?.shuffle && !p.get("seed")) p.set("seed", VISIT_SEED);
      // an address can say it itself (a Home row's "See all": shelf=3, or shelf= for every library) before the
      // plugin has taken it over
      for (const [k, v] of scopeEntries()) if (!p.has(k)) p.set(k, v);
      for (const k of [...p.keys()]) if (!p.get(k)) p.delete(k);
      if (TIME_ZONE && lib().dates.some(([, , from, to]) => p.get(from) || p.get(to))) p.set("tz", TIME_ZONE);
      return p.toString();
    },
    sync() {
      if (Alpine.store("app").view !== "library") return;
      document.title = Alpine.store("app").brand.title;
      const paged = settings.library_listing === "paged";
      const page = paged ? Math.max(1, parseInt(new URLSearchParams(Alpine.store("app").query).get("page")) || 1) : 1;
      this.layout = settings.library_view === "list" ? "list" : "grid";
      // with a fixed column count, a page is whole rows (80 in 6 columns: 84), so the grid's last row is full
      // (the same in the list view, which switches without reloading)
      const pageSize = +settings.library_page_size || 80, cols = +settings.grid_columns || 0;
      const size = cols ? Math.ceil(pageSize / cols) * cols : pageSize;
      // the same filters show something else once the series or the lists changed (dataChanged), or the titles'
      // language: another key, so an answer from before it is dropped
      const { lists, series } = Alpine.store("app").changes;
      const base = `${paged ? "paged" : "lazy"}:${size}:${this.filters}:${lists}:${series}:${settings.title_language}`;
      const key = `${base}:${page}`;
      if (key === this.key) return;
      const pageChange = paged && base === this.base && this.key !== null;  // same list, other page
      // stale: what's loaded now has the new progress too, so refresh() mustn't load it a second time
      Object.assign(this, { cursor: 0, done: false, loading: false, stale: false, failed: "", key, base, paged, page, size, pageSize });
      if (!pageChange) Object.assign(this, { items: [], total: null });  // a new page keeps the old cards until it arrives
      paged ? this.loadPage(pageChange) : this.loadMore();
    },
    async loadPage(scroll, fail = (e) => this.refused(e)) {
      const shown = await loader.load(this, (opts) => cards(this.filters, (this.page - 1) * this.size, this.size, opts), (data) => {
        if (!data.items.length && data.total && this.page > 1) {  // past the end: the last page, which loads then
          this.goPage(this.pages(data.total), true);
          return false;
        }
        Object.assign(this, { items: data.items, total: data.total, done: true });
      }, fail);
      const view = document.getElementById("library-view");  // the page's section around the view
      if (shown && scroll && view) {
        await Alpine.nextTick();
        const top = view.getBoundingClientRect().top + scrollY - 70;  // clear the top bar
        if (scrollY > top) scrollTo({ top: Math.max(0, top) });
      }
    },
    /* reload the cards already shown without clearing them, so the scroll position stays */
    async refresh() {
      if (!this.stale || Alpine.store("app").view !== "library" || this.key === null) return;
      this.stale = false;
      // keep the old cards without a word, and load them again the next time. Not the ones it may not see any more
      const fail = (e) => {
        if (e.status === 403 || !this.items.length) return this.refused(e);
        Object.assign(this, { failed: "", stale: true });
      };
      if (this.paged) return this.loadPage(false, fail);
      const want = Math.max(this.items.length, 60), filters = this.filters;
      const shown = await loader.load(this, async (opts, isNewest) => {
        const items = [];
        let cursor = 0, data;
        do {
          data = await cards(filters, cursor, Math.min(200, want - items.length), opts);
          items.push(...data.items);
          cursor = data.next_cursor;
        } while (isNewest() && cursor !== null && items.length < want);
        return { items, cursor: cursor ?? items.length, done: cursor === null, total: data.total };
      }, (list) => { Object.assign(this, list); }, fail);
      if (shown) await this.fillScreen();  // the next cards may have been on their way: these took their place
    },
    pages(total = this.total) { return Math.max(1, Math.ceil((total || 0) / this.size)); },
    get pageNums() { return pageList(this.page, this.pages()); },
    get pageInfo() {
      return t("Page {page} of {pages}", { page: this.page, pages: this.pages() }) + " · " + tn("{n} series", "{n} series", this.total);
    },
    pageSizes: PAGE_SIZES,
    pageSize: 80,  // the size picked; size is what a page holds (rounded to whole rows)
    async setPageSize(v) {  // the same setting as Settings → Display → Series per page
      await api("/api/settings", { method: "PUT", body: { library_page_size: +v } });
      await loadSettings();  // the size is in the list's key: it reloads
      const p = libParams();
      if (p.has("page")) navigateLibrary(p);  // back to page 1
    },
    async setLayout(v) {  // the same cards, so nothing reloads
      if (v === this.layout) return;
      this.layout = v;
      try {
        await api("/api/settings", { method: "PUT", body: { library_view: v } });
        await loadSettings();
      } catch (e) {
        toast(t("Could not save the view: {error}", { error: e.message }), 3000, "error");
      }
    },
    goPage(n, replace = false) {
      n = Math.min(Math.max(1, n), this.pages());
      const p = libParams();
      n > 1 ? p.set("page", n) : p.delete("page");
      const url = libraryAt(p);
      replace ? location.replace(url) : (location.hash = url);  // a new history entry, so Back returns to the last page
    },
    // refused (e.g. a library's time unlocked ran out): its cards go, and its plugin asks for the password
    refused(e) {
      if (e.status !== 403) return;
      Object.assign(this, { items: [], cursor: 0, done: false, total: null });
      MangaVibe.denied(e, () => this.retry());
    },
    /* "Try again" after a load failed or timed out */
    retry() { return this.paged ? this.loadPage(false) : this.loadNext(); },
    async loadMore() {
      // after a failure only "Try again" loads more (else scrolling would retry it over and over)
      if (this.paged || this.loading || this.done || this.failed || this.key === null) return;
      await this.loadNext();
    },
    async loadNext() {
      const shown = await loader.load(this, (opts) => cards(this.filters, this.cursor, 60, opts), (data) => {
        this.items.push(...data.items);
        this.cursor = data.next_cursor ?? this.cursor;
        this.done = data.next_cursor === null;
        this.total = data.total;
      }, (e) => this.refused(e));
      if (shown) await this.fillScreen();
    },
    async fillScreen() {  // more cards while the end of the list is still near the screen
      await Alpine.nextTick();
      if (Alpine.store("app").view !== "library") return;  // hidden, everything is at the top: watchEnd goes on later
      if (this.end?.getBoundingClientRect().top < innerHeight + 600) this.loadMore();
    },
    get params() { return new URLSearchParams(Alpine.store("app").query); },
    quickOn(v) {
      const p = this.params, read = getList(p, "read");
      if (v === "fav") return p.get("fav") === "1";
      if (v === "") return !read.length && p.get("fav") !== "1";
      return read.length === 1 && read[0] === v;
    },
    setQuick(v) {
      const p = libParams();
      if (v === "fav") p.get("fav") === "1" ? p.delete("fav") : p.set("fav", "1");
      else if (v === "") { p.delete("read"); p.delete("fav"); }
      else p.set("read", v);
      navigateLibrary(p);
    },
    // toolbar: Filter (with count), Sort, Letter
    get filterCount() {
      const p = this.params;
      return lib().listKeys.reduce((a, k) => a + getList(p, k).length, 0) + (lib().fav && p.get("fav") ? 1 : 0)
        + lib().lengthUnits.filter(([u]) => lengthLabel(p, u)).length + lib().dates.filter((f) => datesLabel(p, f)).length;
    },
    get customSort() { return !!this.params.get("sort"); },
    get letter() { return letterOf(this.params); },
    openSheet(kind) { Alpine.store("app").sheet = kind; },  // the library-query plugin's sheets: filter, sort, letter
    // the filters on, without the sort (the sort button says that one), and clearing only them
    get filterChips() { return this.chips.filter((c) => c.k !== "sort"); },
    clearFilters() { navigateLibrary(withoutFilters(libParams())); },
    // what the quick filters say in one line, for a button that opens them (phones)
    get quickLabel() {
      const read = getList(this.params, "read");
      if (read.length > 1) return tn("{n} statuses", "{n} statuses", read.length);
      if (read.length) return lib().groups.find(([k]) => k === "read")?.[2][read[0]] || read[0];
      // fav=1 in an old link, and filters without Favorites: All
      return (this.quick.find(([v]) => v === "fav" && this.quickOn(v)) || this.quick[0])[1];
    },
    // how many filters are on, for the Filter button: all the ones its sheet or the quick filters show
    get filterTotal() { return this.filterCount + (this.letter ? 1 : 0); },
    // the bar (.lib-bar) is .roomy when its quick filters fit beside the rest in one row, measured: a long sort
    // or another language needs more room. Else they're one button with a menu (css/library.css)
    watchBar(bar) {
      const quick = bar.querySelector(".quick");
      const rest = [...bar.children].filter((el) => el !== quick && !el.matches(".lib-status"));
      const fit = () => {
        const width = bar.clientWidth;
        if (!width) return;  // not showing
        const gap = parseFloat(getComputedStyle(bar).columnGap) || 0;
        // the buttons' own width, from the first to the last: the row around them stretches when there's room
        const buttons = quick.querySelectorAll("button"), box = (el) => el.getBoundingClientRect();
        const own = buttons.length ? box(buttons[buttons.length - 1]).right - box(buttons[0]).left : 0;
        // a button's whole width, with what its shortened texts leave out (the sort's, while not .roomy)
        const cut = (el) => [...el.querySelectorAll(":scope > .tool > span")]
          .reduce((sum, s) => sum + s.scrollWidth - s.clientWidth, 0);
        const need = rest.reduce((sum, el) => sum + box(el).width + cut(el) + gap, own);
        bar.classList.toggle("roomy", width >= 520 && Math.ceil(need) <= width);  // 520: phones' layout, as in the CSS
      };
      const sizes = new ResizeObserver(fit);
      [bar, ...rest].forEach((el) => sizes.observe(el));
      new MutationObserver(fit).observe(quick, { childList: true, subtree: true, characterData: true });
      document.fonts?.ready.then(fit);
    },
    get chips() {
      const p = this.params, out = [], read = getList(p, "read"), quick = this.quick.map(([v]) => v);
      for (const [k, , labels] of lib().groups) {
        // a single reading status shows as a quick button, when it has one
        if (k === "read" && read.length === 1 && quick.includes(read[0])) continue;
        for (const v of getList(p, k)) out.push({ k, v, label: labels[v] || v });
      }
      // Favorites has a quick button too; with a reading status on, a phone's button only names that one
      if (read.length && lib().fav && p.get("fav") === "1") out.push({ k: "fav", v: "1", label: t("Favorites") });
      if (lib().tags) {
        for (const v of getList(p, "genre")) out.push({ k: "genre", v, label: v });
        for (const v of getList(p, "exclude")) out.push({ k: "exclude", v, label: t("not {tag}", { tag: v }), ex: true });
      }
      for (const [k, title] of lib().names) {
        for (const v of getList(p, k)) out.push({ k, v, label: `${title}: ${v}` });
      }
      for (const [u] of lib().lengthUnits) {
        const label = lengthLabel(p, u);
        if (label) out.push({ k: "length", v: u, label: p.get("length_unknown") ? t("{length} or unknown", { length: label }) : label });
      }
      for (const f of lib().dates) {
        const label = datesLabel(p, f);
        if (label) out.push({ k: "dates", v: f[0], label });
      }
      if (letterOf(p)) out.push({ k: "letter", v: letterOf(p), label: t("Starts with {letter}", { letter: letterOf(p) }) });
      const sort = p.get("sort");
      if (sort && sort !== lib().defaultSort) out.push({ k: "sort", v: sort,
        label: t("Sort: {sort}", { sort: lib().sortInfo[sort]?.label || sort }) + (p.get("order") === "asc" ? " ↑" : "") });
      return out;
    },
    removeChip(c) {
      const p = libParams();
      if (c.k === "sort") { p.delete("sort"); p.delete("order"); p.delete("seed"); }
      else if (c.k === "letter") p.delete("letter");
      else if (c.k === "length") {
        p.delete(`${c.v}_min`); p.delete(`${c.v}_max`);
        if (!lib().lengthUnits.some(([u]) => lengthLabel(p, u))) p.delete("length_unknown");
      } else if (c.k === "dates") {
        for (const k of lib().dates.find((f) => f[0] === c.v)?.slice(2) || []) p.delete(k);
      } else setList(p, c.k, getList(p, c.k).filter((x) => x !== c.v));
      navigateLibrary(p);
    },
    clearAll() {
      const q = this.params.get("q");
      navigateLibrary(new URLSearchParams(q ? { q } : {}));
    },

    /* ---- a row of one's own on Home from these filters (#605): ⋯ → Add to Home, or Settings → Display, which
       opens the library to pick them. Then the page has a bar above the cards (page.html) to save or cancel ---- */
    homeRow: null,  // picking filters for a row: { id, name } of the one being changed, { id: null } for a new one
    get homeRowText() {
      if (!this.homeRow) return "";
      return this.homeRow.id ? t("Change the filters and sort of “{row}”, then save", { row: this.homeRow.name })
        : t("Pick the filters and sort for your new row on Home");
    },
    // what a row keeps: the filters and sort, and what plugins add (the library picked)
    get rowQuery() {
      return [searchQuery(this.params), new URLSearchParams(scopeEntries()).toString()].filter(Boolean).join("&");
    },
    // the filters in words, for a name and the dialog. With one library picked of several: that one too
    get rowParts() {
      const libs = Alpine.store("libraries"), one = libs?.showAll && libs.picked ? libs.name(libs.picked) : "";
      return [one, ...searchParts(searchQuery(this.params))].filter(Boolean);
    },
    // open the library to pick the filters: of a row ({ id, name, address: its filters }), or of a new one
    pickForHome(row = null) {
      location.hash = row?.address || "#/library";
      this.homeRow = { id: row?.id || null, name: row?.name || "" };
    },
    cancelHomeRow() {
      this.homeRow = null;
      location.hash = "#/settings/display";
    },
    async addToHome() {
      const parts = this.rowParts;
      if (!parts.length) return toast(t("Pick some filters or a sort first"));
      const query = this.rowQuery, picking = !!this.homeRow;
      const name = await kit.prompt({ title: t("Add to Home"), label: t("Name"), confirm: t("Add"),
        text: t("A row on Home with: {filters}", { filters: parts.join(" · ") }), placeholder: t("e.g. Unread horror"),
        check: (v) => (v.trim().length > 60 ? t("At most {n} characters", { n: 60 }) : "") });
      if (!name?.trim()) return;
      if (await Alpine.store("home").addRow(query, name) && picking) this.cancelHomeRow();
    },
    async saveHomeRow() {
      if (!this.homeRow?.id) return this.addToHome();
      if (!this.rowParts.length) return toast(t("Pick some filters or a sort first"));
      try {
        await api(`/api/home/rows/${this.homeRow.id}`, { method: "PATCH", body: { query: this.rowQuery } });
        toast(t("Saved"));
        this.cancelHomeRow();
      } catch (e) { toast(e.message, 6000, "error"); }
    },

    // any filter or sort on (a plugin can add to their row, e.g. Save search)
    get filtersOn() { return !!searchQuery(this.params); },
    get emptyText() {
      if (this.params.toString()) return t("No series match these filters.");
      // a plugin may know why (e.g. libraries: this one is locked, or nothing was moved here yet)
      return collectPlugins("empty-library")[0] || t("No series yet. The first scan may still be running; see Settings.");
    },

    /* ---- multi-select: hold a card to start, then tap or shift-click to pick more ---- */
    selecting: false,
    sel: {},          // series id -> true
    anchor: null,     // the last card tapped: shift-click picks everything between it and the next
    pressTimer: null, pressAt: null, pressed: false,
    selMenu: false, delOpen: false, working: "",
    get selCount() { return Object.keys(this.sel).length; },
    isSel(s) { return !!this.sel[s.id]; },
    press(e, s) {
      if (e.button > 0 || this.selecting) return;
      this.pressAt = [e.clientX, e.clientY];
      clearTimeout(this.pressTimer);
      this.pressTimer = setTimeout(() => this.startSelect(s), 600);  // held without moving
    },
    startSelect(s) {
      this.pressCancel();
      this.pressed = true;  // the click that ends this hold must not open the series
      this.selecting = true;
      this.sel = { [s.id]: true };
      this.anchor = s.id;
      navigator.vibrate?.(30);
    },
    // a long touch on a phone opens the browser's link menu instead (and cancels the hold): use it
    pressMenu(e, s) {
      if (this.selecting) return e.preventDefault();
      if (!this.pressAt) return;  // a right-click: the normal menu
      e.preventDefault();
      if (e.pointerType !== "mouse") this.startSelect(s);
    },
    pressMove(e) {
      if (this.pressAt && Math.hypot(e.clientX - this.pressAt[0], e.clientY - this.pressAt[1]) > 10) this.pressCancel();
    },
    pressCancel() { clearTimeout(this.pressTimer); this.pressAt = null; },
    // after the hold: its click (if the browser sends one) comes right after pointerup
    pressEnd() {
      this.pressCancel();
      if (this.pressed) setTimeout(() => { this.pressed = false; }, 300);
    },
    cardClick(e, s) {
      this.pressCancel();
      if (this.pressed) { this.pressed = false; e.preventDefault(); return; }  // the hold that started it
      if (!this.selecting) return;  // a normal click opens the series
      e.preventDefault();
      if (e.shiftKey && this.anchor !== null) {
        const ids = this.items.map((x) => x.id);
        const [a, b] = [ids.indexOf(this.anchor), ids.indexOf(s.id)].sort((x, y) => x - y);
        if (a >= 0) {
          const sel = { ...this.sel };
          for (const id of ids.slice(a, b + 1)) sel[id] = true;
          this.sel = sel;
          this.anchor = s.id;
          return;
        }
      }
      const sel = { ...this.sel };
      if (sel[s.id]) delete sel[s.id]; else sel[s.id] = true;
      this.sel = sel;
      this.anchor = s.id;
      if (!this.selCount) this.endSelect();
    },
    endSelect() {
      if (this.working) return;
      Object.assign(this, { selecting: false, sel: {}, anchor: null, selMenu: false, delOpen: false });
    },
    async selectAll() {  // every series matching the filters, also the ones not loaded yet
      this.selMenu = false;
      try {
        const { ids } = await api(`/api/series?ids_only=true&${this.filters}`);
        this.sel = Object.fromEntries(ids.map((id) => [id, true]));
      } catch (e) { toast(e.message, 6000, "error"); }
    },
    // one action for the selected series. Plugin markup in the select-menu slot can use it with its own
    // address: it gets { ids, action, ...extra } and answers { done, skipped } (e.g. libraries' Move)
    async bulk(action, msg, extra = {}, url = "/api/series/bulk") {
      this.selMenu = false;
      this.working = t("Working…");
      try {
        const r = await api(url, { method: "POST", body: { ids: Object.keys(this.sel).map(Number), action, ...extra } });
        toast(msg(r.done) + (r.skipped && action === "refresh" ? " " + t("({n} without metadata skipped)", { n: r.skipped }) : ""));
        this.working = "";
        this.endSelect();
        dataChanged("series");
      } catch (e) { toast(e.message, 6000, "error"); this.working = ""; }
    },
    // the titles the delete dialog names (only loaded cards are known here)
    get selTitles() { return this.items.filter((s) => this.sel[s.id]).map((s) => s.title); },
    async deleteSelected() {
      const ids = Object.keys(this.sel).map(Number);
      let done = 0;
      const failed = [];
      this.delOpen = false;
      for (const [i, id] of ids.entries()) {
        this.working = t("Deleting {done} of {total}…", { done: i + 1, total: ids.length });
        try {
          await api(`/api/series/${id}`, { method: "DELETE" });
          done++;
          const sel = { ...this.sel };
          delete sel[id];
          this.sel = sel;
        } catch (e) {
          failed.push(e.message);
          // a read-only folder or no permission: the rest would fail the same way
          if (/read-only|can't delete files/i.test(e.message)) break;
        }
      }
      this.working = "";
      if (failed.length) toast(t("Deleted {done} of {total}. {error}", { done, total: ids.length, error: failed[0] }), 10000, "error");
      else toast(tn("Deleted {n} series", "Deleted {n} series", done));
      if (!failed.length) this.endSelect();
      dataChanged("series");
      refreshAttentionCount();
    },
  };
}

/* ---------------- filter sheet ---------------- */

function filterSheet() {
  const loader = pageLoader();  // js/loader.js
  return {
    tags: [], tagQuery: "",
    get lib() { return this.$store.app.lib; },
    get groups() { return this.lib.groups; },
    open: { read: true },  // which groups are unfolded
    loading: false, failed: "",  // the lists below; the ones from the last time stay until the new ones are here
    init() {
      this.$watch("$store.app.sheet", (sheet) => {
        if (sheet !== "filter") return;
        // unfold the groups that have something selected, so nothing chosen is hidden
        for (const [k] of this.groups) if (this.selected(k)) this.open[k] = true;
        for (const k of ["length", "letter"]) if (this.selected(k)) this.open[k] = true;
        for (const [k] of this.lib.dates) if (this.selected(k)) this.open[k] = true;
        for (const [k] of this.lib.names) if (this.selected(k)) this.open[k] = true;
        this.load();
      });
    },
    // the genres and tags, and the names filters' lists: each shows as soon as it's here
    load() {
      return loader.load(this, (opts, isNewest) => {
        const list = (url, show) => api(url, opts).then((x) => { if (isNewest()) show(x); });
        return Promise.all([
          list(`/api/tags?${scopeParam()}`, (tags) => {
            this.tags = tags;
            this.tagsLoaded = true;
            for (const k of ["genres", "tags"]) if (this.selected(k)) this.open[k] = true;
          }),
          ...this.lib.names.map(([k, , source]) => {
            if (!source) { this.nameLists[k] ??= []; return null; }  // nothing to ask: only the names chosen
            return list(`${source}${source.includes("?") ? "&" : "?"}${scopeParam()}`, (names) => { this.nameLists[k] = names; });
          }),
        ]);
      }, () => {});
    },
    // the first letter: in here since the library's bar has no button for it (#582)
    letters: LETTERS,
    get letter() { return letterOf(this.p); },
    pickLetter(l) { this.apply((p) => (letterOf(p) === l ? p.delete("letter") : p.set("letter", l))); },
    tagsLoaded: false,  // the genres came once: until then "Loading…", not "Genres appear once…"
    // the names filters' groups (Author): the names their source lists, the chosen ones first. Not there yet
    // (undefined): "Loading…"
    nameLists: {}, nameQuery: {},
    shownNames(k) {
      const q = (this.nameQuery[k] || "").toLowerCase(), on = getList(this.p, k);
      const all = this.nameLists[k] || [], known = new Set(all.map((n) => n.name));
      const chosen = [...on.filter((v) => !known.has(v)).map((name) => ({ name, count: 0 })),
                      ...all.filter((n) => on.includes(n.name))];
      const rest = all.filter((n) => !on.includes(n.name) && n.name.toLowerCase().includes(q))
        .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name)).slice(0, 60);
      return [...chosen, ...rest];
    },
    toggleGroup(k) { this.open[k] = !this.open[k]; },
    // how many options of a group are on (include and exclude both count)
    selected(k) {
      if (k === "length") return this.lib.lengthUnits.filter(([u]) => lengthLabel(this.p, u)).length;
      if (k === "letter") return this.letter ? 1 : 0;
      const dates = this.lib.dates.find((f) => f[0] === k);
      if (dates) return datesLabel(this.p, dates) ? 1 : 0;
      if (k !== "genres" && k !== "tags") return getList(this.p, k).length;
      const names = new Set(this.tags.filter((t) => (t.kind === "genre") === (k === "genres")).map((t) => t.name));
      return [...getList(this.p, "genre"), ...getList(this.p, "exclude")].filter((n) => names.has(n)).length;
    },
    get p() { return new URLSearchParams(this.$store.app.query); },
    get genres() { return this.tags.filter((t) => t.kind === "genre"); },
    get otherTags() {
      const q = this.tagQuery.toLowerCase();
      return this.tags.filter((t) => t.kind !== "genre" && t.name.toLowerCase().includes(q))
        .sort((a, b) => b.count - a.count).slice(0, 60);
    },
    isOn(k, v) { return getList(this.p, k).includes(v); },
    tagState(name) { return this.isOn("genre", name) ? "on" : this.isOn("exclude", name) ? "ex" : ""; },
    apply(fn) { const p = libParams(); fn(p); navigateLibrary(p); },
    toggle(k, v) {
      this.apply((p) => { const cur = getList(p, k); setList(p, k, cur.includes(v) ? cur.filter((x) => x !== v) : [...cur, v]); });
    },
    clearAll() {
      this.apply(withoutFilters);  // every filter but the search box, and not the sort
    },
    // length range inputs: a whole number of at least 0, or empty for no bound
    get lengthUnits() { return this.lib.lengthUnits; },
    bound(k) { return this.p.get(k) || ""; },
    setBound(k, value) {
      const n = String(value).trim() === "" ? NaN : Math.floor(Number(value));
      this.apply((p) => {
        Number.isFinite(n) && n >= 0 ? p.set(k, n) : p.delete(k);
        if (!this.lib.lengthUnits.some(([u]) => lengthLabel(p, u))) p.delete("length_unknown");
      });
    },
    get lengthUnknown() { return this.p.get("length_unknown") === "true"; },
    setLengthUnknown(on) { this.apply((p) => (on ? p.set("length_unknown", "true") : p.delete("length_unknown"))); },
    // the dates filters' days, for x-date="day[param]": read from the URL, a pick goes into it
    get day() {
      return new Proxy({}, {
        get: (_, k) => (typeof k === "string" ? this.p.get(k) || "" : undefined),  // not Symbol.toPrimitive…
        set: (_, k, v) => {
          if (typeof k === "string") this.apply((p) => (v ? p.set(k, v) : p.delete(k)));
          return true;
        },
      });
    },
    cycleTag(t) {  // include -> exclude -> off
      this.apply((p) => {
        const inc = getList(p, "genre"), exc = getList(p, "exclude");
        if (inc.includes(t)) { setList(p, "genre", inc.filter((x) => x !== t)); setList(p, "exclude", [...exc, t]); }
        else if (exc.includes(t)) setList(p, "exclude", exc.filter((x) => x !== t));
        else setList(p, "genre", [...inc, t]);
      });
    },
  };
}

/* ---------------- first-letter sheet ---------------- */

function letterSheet() {
  return {
    letters: LETTERS,
    get letter() { return letterOf(new URLSearchParams(this.$store.app.query)); },
    pick(l) {  // tap the selected letter again to clear it; like a menu: pick and close
      const p = libParams();
      !l || letterOf(p) === l ? p.delete("letter") : p.set("letter", l);
      navigateLibrary(p);
      this.$store.app.sheet = null;
    },
  };
}

/* ---------------- sort sheet ---------------- */

function sortSheet() {  // the sort sheet, and the library page's sort button with its menu
  return {
    open: false,  // the menu
    get label() { return this.info.label || t("Sort"); },
    get orderLabel() { return this.orderLabels[this.asc ? 0 : 1]; },
    // the library-query plugin's sorts: each says the order it starts in and its order buttons' labels
    get sorts() { return this.$store.app.lib.sorts; },
    get info() { return this.$store.app.lib.sortInfo[this.sort] || {}; },
    get shuffle() { return !!this.info.shuffle; },  // Random: "Shuffle again" in place of the two orders
    get p() { return new URLSearchParams(this.$store.app.query); },
    get sort() { return this.p.get("sort") || this.$store.app.lib.defaultSort; },
    get asc() { return this.p.get("order") === "asc" || (!this.p.get("order") && this.info.order === "asc"); },
    get orderLabels() { return this.info.order_labels || [t("Ascending"), t("Descending")]; },
    setSort(v) {
      const p = libParams();
      v === this.$store.app.lib.defaultSort ? p.delete("sort") : p.set("sort", v);
      p.delete("order");
      // picked again, it's shuffled again. In the address, so Back and the next page keep the order
      this.$store.app.lib.sortInfo[v]?.shuffle ? p.set("seed", newSeed()) : p.delete("seed");
      navigateLibrary(p);
      this.$store.app.sheet = null;  // like a menu: pick and close
      this.open = false;
    },
    setOrder(asc) {
      const p = libParams();
      p.set("order", asc ? "asc" : "desc");
      navigateLibrary(p);
    },
  };
}

/* ---------------- the library page's filters, as plugins see them ----------------
   e.g. the Saved searches plugin (manga-vibe-ext-saved-searches) keeps them under a name. */

// the filters and sort of a query (no page), always in the same order, so two can be compared. Its
// parameters are the library-query plugin's (lib().params)
function searchQuery(p) {
  return [...p].filter(([k, v]) => lib().params.includes(k) && v)
    .sort(([a, x], [b, y]) => a.localeCompare(b) || x.localeCompare(y))
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join("&");
}

// what a query's filters do, one short label each: ["Isekai", "not Horror", "Reading", "↓ Recently added"]
function searchParts(qs) {
  const p = new URLSearchParams(qs || ""), out = [];
  if (p.get("q")) out.push(`“${p.get("q")}”`);
  for (const v of getList(p, "genre")) out.push(v);
  for (const v of getList(p, "exclude")) out.push(t("not {tag}", { tag: v }));
  for (const [k] of lib().names) for (const v of getList(p, k)) out.push(v);
  for (const [k, , labels] of lib().groups) for (const v of getList(p, k)) out.push(labels[v] || v);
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
   in app.js can change in any version. */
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
    // what the person wants on the cards (Settings → Display → Series cards, Plugin API 101): { title, unread,
    // progress, marks, favorite, incomplete } true or false, line: "status" | "author" | "year" | "score" | "none"
    get card() { return Alpine.store("app").card; },
    cardSub,       // a card's line under the title, the one picked: "Reading · 3/10", "Completed", the author...; "" for none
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
  filterLabels: searchParts,  // "genre=Isekai&read=reading" -> ["Isekai", "Reading"]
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

/* ---------------- the menu (issue #606, app/api/menu.py) ----------------
   The nav (view:nav) draws the entries with nav_items(), in the person's order, each in a box of its own: the
   app's and the person's links in a .nav-item, a plugin's in its .plugin-ui. arrangeMenu() keeps them as
   $store.app.menu says when that changes, a plugin is switched on or off, or an entry shows or hides itself; and
   it moves what a bar (phones) has no room for into the More sheet. The boxes themselves move, so a plugin's
   entry works the same wherever it is. */
const BAR_ROOM = 5;  // entries in the bar at the bottom, the More button included
const TABS_ROOM = 3;  // entries in the tabs under the top bar on phones, the burger not included (#635)
const PHONE = matchMedia("(width < 700px)");  // as in layout.css, where those tabs are laid out
const MENU_ALWAYS = ["home", "settings"];  // never hidden (ALWAYS in app/api/menu.py)
const menuNames = new WeakMap();  // a plugin's entry's name element -> { own, shown }: what the plugin wrote, what's there

const menuId = (box) => box.dataset.navId || `plugin:${box.dataset.plugin}`;
// a plugin's entry that isn't there now (its x-show is off), e.g. the libraries while there are none
const menuBlank = (box) => ![...box.children].some((el) =>
  !el.matches("template, script, style, [x-cloak]") && el.style.display !== "none");

// the entries there are (ids, in the default order) as the person ordered them: arranged() in app/api/menu.py
function menuOrder(ids, order) {
  const known = order.filter((id) => ids.includes(id)), fresh = ids.filter((id) => !known.includes(id));
  return known.at(-1) === "settings" ? [...known.slice(0, -1), ...fresh, "settings"] : [...known, ...fresh];
}

// which of the entries a bar shows (ids, in their order) go behind its last button. A burger: all but the first
// three. More: what's over `room` (that button included), but never Settings
function menuRest(ids, burger, room) {
  if (burger) return ids.slice(TABS_ROOM);
  if (ids.length <= room) return [];
  return ids.filter((id) => id !== "settings").slice(room - (ids.includes("settings") ? 2 : 1));
}

// Alpine mustn't see these:it would take the entry down and set it up again. moveBefore() keeps the focus in it
function putMenuBox(parent, box, before = null) {
  Alpine.mutateDom(() => (parent.moveBefore && box.isConnected ? parent.moveBefore(box, before) : parent.insertBefore(box, before)));
}

function newMenuLink(id) {
  const box = Object.assign(document.createElement("div"), { className: "nav-item",
    innerHTML: `<a target="_blank" rel="noopener noreferrer"><span class="nav-ic">${icon("external")}</span><span class="nav-label"></span></a>` });
  box.dataset.navId = id;
  box.dataset.link = "";
  return box;
}

// write the entry's name (the person's, else its own) and give back its own
function nameMenuBox(box, name) {
  const el = box.querySelector(".nav-section-head span, .nav-label");
  if (!el) return box.dataset.name || box.dataset.plugin || "";
  let own = box.dataset.name;
  if (own === undefined) {  // a plugin's: what's in it, unless that's the name written here before
    const before = menuNames.get(el);
    own = before && el.textContent === before.shown ? before.own : el.textContent;
  }
  const shown = name || own;
  if (el.textContent !== shown) el.textContent = shown;
  menuNames.set(el, { own, shown });
  return own;
}

function arrangeMenu() {
  const app = Alpine.store("app"), { order, hidden, names, links } = app.menu;
  const host = document.querySelector("[data-menu]"), more = document.getElementById("nav-more-list");
  const nav = host?.closest("nav");
  if (!nav || !more) return;  // a nav from before nav_items() (Plugin API 103): Settings says so
  const boxes = new Map([...host.children, ...more.children].map((box) => [menuId(box), box]));
  for (const [id, box] of boxes) {
    if (!("link" in box.dataset) || links.some((l) => l.id === id)) continue;
    box.remove();
    boxes.delete(id);
  }
  links.forEach((l, i) => {
    if (!boxes.has(l.id)) {
      boxes.set(l.id, newMenuLink(l.id));
      putMenuBox(host, boxes.get(l.id));
    }
    const box = boxes.get(l.id), a = box.querySelector("a"), use = box.querySelector("use");
    if (a.getAttribute("href") !== l.url) a.setAttribute("href", l.url);
    if (use.getAttribute("href") !== `#i-${l.icon}`) use.setAttribute("href", `#i-${l.icon}`);
    box.dataset.name = l.name;
    box.dataset.rank = i;
  });
  // the default order: the app's, the plugins' (by the order they ask for), the links, Settings
  const place = (box) => {
    const at = ["home", "library", "continue"].indexOf(box.dataset.navId);
    const rank = +(box.dataset.rank ?? 999);
    return at >= 0 ? [at, 0, 0] : box.dataset.plugin ? [3, +(box.dataset.order ?? 50), rank]
      : "link" in box.dataset ? [4, 0, rank] : [5, 0, 0];
  };
  const byPlace = [...boxes].map(([id, box]) => [id, place(box)])
    .sort(([, a], [, b]) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]).map(([id]) => id);
  const ids = menuOrder(byPlace, order);
  const items = ids.map((id) => {
    const box = boxes.get(id), own = nameMenuBox(box, names[id]), group = !!box.querySelector(":scope > .nav-section");
    const use = group ? null : box.querySelector(".nav-ic use");  // a group has none of its own, only its entries
    return { id, own, name: names[id] || own, blank: menuBlank(box), group, plugin: box.dataset.plugin || "",
      hidden: hidden.includes(id) && !MENU_ALWAYS.includes(id),
      icon: use?.getAttribute("href")?.replace("#i-", "") || "list" };
  });
  // a bar has room for a few: the rest goes behind More, though Settings only from the tabs under the top bar on
  // phones, which keep the first three. Groups show in a column only. Not worked out while the nav is hidden (the
  // reader): it's done when it shows again and so gets a size
  let rest = [...more.children].map(menuId);
  if (nav.clientWidth) {
    const bar = getComputedStyle(nav).flexDirection !== "column";
    const tabs = document.documentElement.dataset.nav === "top", burger = bar && tabs && PHONE.matches;
    const inBar = items.filter((x) => !x.hidden && !x.blank && !x.group);
    const room = Math.max(BAR_ROOM, tabs ? Math.floor(nav.clientWidth / 130) : 0);
    rest = bar ? menuRest(inBar.map((x) => x.id), burger, room) : [];
    app.menuBurger = burger;
  }
  const line = (parent, wanted) => wanted.forEach((id, i) => {
    const box = boxes.get(id);
    if (parent.children[i] !== box) putMenuBox(parent, box, parent.children[i] || null);
    box.classList.toggle("in-bar", parent === host);  // layout.css: shown there, whatever the plugin's own CSS says
  });
  line(more, ids.filter((id) => rest.includes(id)));
  line(host, ids.filter((id) => !rest.includes(id)));
  for (const x of items) if (boxes.get(x.id).hidden !== x.hidden) boxes.get(x.id).hidden = x.hidden;
  app.menuMore = rest.length > 0;
  app.menuSettings = rest.includes("settings");
  if (!rest.length && app.sheet === "menu") app.sheet = null;  // e.g. the window got wider
  const shown = items.filter((x) => !x.blank);
  if (JSON.stringify(shown) !== JSON.stringify(app.menuItems)) app.menuItems = shown;
}

// arrange them now, and again when an entry comes, goes, shows, hides or writes another name (a plugin's). What
// arrangeMenu() itself changes brings it back here once, where it finds everything in place
function watchMenu() {
  arrangeMenu();
  const watch = new MutationObserver(arrangeMenu);
  for (const el of [document.querySelector("[data-menu]"), document.getElementById("nav-more-list")]) {
    if (el) watch.observe(el, { subtree: true, childList: true, characterData: true, attributeFilter: ["style", "x-cloak"] });
  }
}

function setMenu(menu) {
  Alpine.store("app").menu = menu;
  arrangeMenu();
}

// Every change to the menu goes to the server through here, one after the other. Each answer is the whole menu, so
// only the newest change's is shown: an older one would undo what was changed since. A failed one shows what the
// server has and throws. holdMenu(): no answer to what was asked before now is shown (a drag has begun)
let menuSaves = Promise.resolve(), menuAsked = 0;
const holdMenu = () => ++menuAsked;
function saveMenu(ask) {
  const mine = ++menuAsked;
  const save = menuSaves.then(async () => {
    try {
      const menu = await ask();
      if (mine === menuAsked) setMenu(menu);
    } catch (e) {
      const menu = await api("/api/menu").catch(() => null);
      if (menu && mine === menuAsked) setMenu(menu);
      throw e;
    }
  });
  menuSaves = save.catch(() => {});  // the next one goes on after a failed one
  return save;
}

// the page MangaVibe opens on: Home when the one picked is gone (its plugin is off)
function startAddress() {
  const app = Alpine.store("app"), start = app.menu.start;
  if (start === "library" || start === "continue") return `#/${start}`;
  return start.startsWith("p/") && app.pages.some((p) => p.key === start.slice(2)) ? `#/${start}` : "#/";
}

/* The dialog for a link in the menu (sheets/menu.html): $store.app.menuLink is the one being changed, or {} for a
   new one. The server checks the address (clean_url in app/api/menu.py). */
function menuLink() {
  return {
    name: "", url: "", icon: "external", everyone: false, error: "", busy: false,
    get link() { return this.$store.app.menuLink; },
    init() {
      this.$watch("$store.app.menuLink", (l) => l && Object.assign(this, { name: l.name || "", url: l.url || "",
        icon: l.icon || "external", everyone: false, error: "", busy: false }));
    },
    close() { this.$store.app.menuLink = null; },
    async save() {
      if (this.busy) return;
      this.busy = true;
      this.error = "";
      const { id } = this.link, body = { name: this.name, url: this.url, icon: this.icon };
      try {
        const everyone = this.everyone;
        await saveMenu(() => api(`/api/menu/links${id ? `/${id}` : ""}`, id ? { method: "PATCH", body }
          : { method: "POST", body: { ...body, everyone } }));
        this.close();
        toast(id ? t("Saved") : t("“{name}” is in the menu now", { name: body.name.trim() }));
      } catch (e) { this.error = e.message; }
      this.busy = false;
    },
  };
}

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

/* ---------------- continue reading ---------------- */

/* MangaVibe.continue (Plugin API 19): what's in progress, for the Continue reading view (the view:continue
   plugin's; built in: app/plugins/builtin/continue_page). Loads by itself while that page is shown. */
function continueController() {
  const newLayer = () => ReadPlaces.layer(ReadPlaces.cards, (items) => items);
  let layer = newLayer();  // with the reader's places on top (readerClosed)
  let listKey = null;      // what the cards are of ($store.app.listKey): the library picked
  const loader = pageLoader();  // js/loader.js
  return {
    items: null,  // GET /api/continue-reading: the series in progress, the last read first; null until loaded
    loading: false,  // a load is on its way
    failed: "",      // why the last load didn't come, else ""; the same library's cards from before it stay
    init() {
      const app = () => Alpine.store("app");
      watchValue(() => app().view, (v) => v === "continue" && this.load());
      onDataChanged(["series", "progress", "settings"], () => this.load());
      watchValue(() => app().listKey, () => this.load());  // e.g. another library, or one was unlocked
      queueMicrotask(() => this.load());
    },
    async load() {
      const app = Alpine.store("app");
      if (app.view !== "continue") return;
      document.title = t("Continue reading");
      if (listKey !== app.listKey) {  // another library, or one was locked: its cards go now, not with the answer
        listKey = app.listKey;
        layer = newLayer();
        Object.assign(this, { items: null, failed: "" });
      }
      const saving = unsaved;
      await loader.load(this, (opts) => api(`/api/continue-reading?${scopeParam()}`, opts), (items) => {
        if (saving !== unsaved) return false;  // from before a save: another load follows (readerClosed)
        this.items = layer.loaded(items, unsaved);
      }, (e) => {
        // e.g. its library's time unlocked ran out: its cards go, and its plugin asks for the password
        if (e.status !== 403) return;
        layer = newLayer();
        this.items = null;
        MangaVibe.denied(e, () => this.load());
      });
    },
    // a plugin may know why there's nothing (e.g. libraries: this one stays out of Continue), Plugin API 116
    get emptyText() {
      return collectPlugins("empty-continue")[0] || t("Nothing in progress. Start a series and it shows up here.");
    },
    showPlaces(places) { this.items = layer.add(places); },
    dropPlaces(lost) { this.items = layer.drop(lost); },
  };
}

/* ---------------- home ---------------- */

/* MangaVibe.home (Plugin API 30, issue #291): the Home page's rows, for the view:home plugin's page (built in:
   app/plugins/builtin/home_page). GET /api/home gives every row the person shows, in their order, with the
   newest 10 each; the empty ones are left out. Loads by itself while Home is shown, and again when what it
   shows may have changed (the reader closed, another library, a series matched). */
function homeController() {
  const layer = ReadPlaces.layer(ReadPlaces.sections,  // with the reader's places on top (readerClosed)
    (rows) => rows.filter((r) => r.kind === "series").flatMap((r) => r.items));
  const loader = pageLoader();  // js/loader.js
  return {
    sections: null,  // [{ id, plugin, title, kind ("series" | "tiles"), layout, see_all, items }]; null until loaded
    loading: false,  // a load is on its way
    failed: "",      // why there are no rows: the first load failed. Else "", also when a later one did (the rows stay)
    allHidden: false,  // the person hid every row (Settings → Display → Home page)
    init() {
      const app = () => Alpine.store("app");
      watchValue(() => app().view, (v) => v === "home" && this.load());
      onDataChanged(["series", "progress", "settings"], () => this.load());
      watchValue(() => app().listKey, () => this.load());
      queueMicrotask(() => this.load());
    },
    async load() {
      if (Alpine.store("app").view !== "home") return;
      document.title = t("Home");
      const saving = unsaved;
      // everything the person may see, not the library picked on the Library page (no list scope): Home
      // is across the libraries, its Libraries row opens one (a locked one stays out all the same)
      // (tz: a row of the person's own may filter by day, as the library does)
      await loader.load(this, (opts) => api("/api/home" + (TIME_ZONE ? `?tz=${encodeURIComponent(TIME_ZONE)}` : ""), opts), (r) => {
        if (saving !== unsaved) return false;  // from before a save: another load follows (readerClosed)
        this.allHidden = !!r.all_hidden;
        this.show(layer.loaded(r.sections, unsaved));
      }, () => { if (this.sections !== null) this.failed = ""; });
    },
    show(sections) {
      // the same rows again (e.g. back from a series): left as they are, so nothing is drawn again
      if (JSON.stringify(sections) !== JSON.stringify(this.sections)) this.sections = sections;
    },
    showPlaces(places) { this.show(layer.add(places)); },
    dropPlaces(lost) { this.show(layer.drop(lost)); },
    get emptyText() {
      if (this.allHidden) return t("Every row of Home is hidden. Show them again in Settings → Display → Home page.");
      // a plugin may know why (e.g. libraries: this one is locked), as on the library page
      return collectPlugins("empty-library")[0] || t("No series yet. The first scan may still be running; see Settings.");
    },
    // a row of the person's own from a library query ("genre=Horror&read=unread"), Plugin API 99. Says so, or
    // why not; whether it was added
    async addRow(query, name) {
      try {
        const row = await api("/api/home/rows", { method: "POST", body: { query, name } });
        toast(t("“{row}” is on Home now", { row: row.title }), 5000, "", { label: t("Show"), run: () => { location.hash = "#/"; } });
        return true;
      } catch (e) {
        toast(e.message, 6000, "error");
        return false;
      }
    },
    // a tile of a plugin's row (e.g. a library): the plugin's "home-tile" handler opens it, else its link
    async openTile(e, sec, item) {
      if (!sec.plugin) return;
      e.preventDefault();
      const done = await emitPlugins("home-tile", [item, sec], { only: sec.plugin });
      if (!done.length && item.href) location.hash = item.href;
    },
  };
}

/* ---------------- series page ---------------- */

/* MangaVibe.series (Plugin API 18, issue #206): the series page's data and everything it does, for the view
   that draws it (the view:series plugin's; built in: app/plugins/builtin/series_page). An Alpine store, so a
   view reads it reactively: $store.series.s, or MangaVibe.series in a script. It loads the series the route
   shows (#/series/<id>?tab=files) by itself; a view only draws it and calls these. */
function seriesController() {
  const shelfMemo = {};  // outside the store: the join behind `shelf`, not something to react to
  const loader = pageLoader();  // js/loader.js
  let asked = null;      // the series and tab the last load() was for
  // moveBook()'s saves: the order waiting for its timer, the ones in line behind the one being sent (queue;
  // saving: the Promise, count: with that one), and whether a load was left out because a move waited
  const order = { next: null, timer: 0, queue: [], saving: Promise.resolve(), count: 0, held: false };
  window.addEventListener("pagehide", () => Alpine.store("series").flushOrder());
  return {
    s: null,        // GET /api/series/<id>: the series (docs/PLUGINS.md, "The view:series job")
    books: [],      // GET /api/series/<id>/books (with ?all=1 on the Files tab): its books, in reading order
    bookcase: null, // GET /api/series/<id>/bookcase: the books as a shelf holds them, one spine per volume (#337)
    bookcaseError: false,  // the bookcase couldn't be loaded (the page says so instead of "Loading…")
    tab: "",        // "" (books) or "files"
    loading: false, // a load is on its way
    failed: "",     // why the last load didn't come, else ""; the same series from before it may still show
    get error() { return this.s ? "" : this.failed; },  // shown instead of the page, e.g. when its library is locked
    loads: 0,      // +1 after each load: a view can watch it (e.g. to measure the description)
    // how the Shelf view stands its books (Settings → Display → Bookshelf, #351): { turn, height, overlap,
    // eye, wood }, MangaVibe.bookcase.look() of the person's settings
    bookshelf: { ...Bookcase.DEFAULTS },
    loadedFor: null, badgeTimer: null, badgeSame: 0,
    init() {
      // load what the route shows: a series, its tab
      Alpine.effect(() => {
        const app = Alpine.store("app"), view = app.view, id = app.id, tab = app.params.tab || "";
        if (view === "series") queueMicrotask(() => this.show(id, tab));  // outside the effect: not tracked
      });
      // the one shown last is loaded again when it's opened again; at once if it's open and the reader closed, or
      // the settings changed. The rest is mostly this page's own doing, which loads it again where that's needed
      const open = () => Alpine.store("app").view === "series";
      onDataChanged(["progress", "settings"], () => { open() ? this.reload() : this.loadedFor = null; });
      onDataChanged(["series", "lists"], () => { if (!open()) this.loadedFor = null; });
    },
    show(id, tab) {
      // the default books view may have changed in Settings since (the same series isn't loaded again)
      if (this.s && settings.series_book_view) this.s.book_view_default = settings.series_book_view;
      // …and the bookshelf's look: the shelf redraws (and paints its wood) for a new height or wood
      const look = Bookcase.look(settings);
      if (JSON.stringify(look) !== JSON.stringify(this.bookshelf)) this.bookshelf = look;
      if (`${id}|${tab}` !== this.loadedFor) this.load(id, tab);
      else if (!this.badgeTimer) this.watchBadges(true);  // back on the same series: labels may have moved on
    },
    async load(id = Alpine.store("app").id, tab = Alpine.store("app").params.tab || "") {
      const mine = this.loadedFor = `${id}|${tab}`;
      if (mine !== asked) this.failed = "";  // that was about another one
      asked = mine;
      const drop = () => Object.assign(this, { s: null, books: [], bookcase: null });
      // another series: drop the old one now, so the page shows "Loading…" instead of it until the new one is here
      if (this.s && String(this.s.id) !== String(id)) drop();
      let bookcaseError = false;
      // the bookcase only for the books tab, and a page without it still shows
      await loader.load(this, (opts) => Promise.all([api(`/api/series/${id}`, opts),
        api(`/api/series/${id}/books${tab === "files" ? "?all=1" : ""}`, opts),
        tab === "files" ? null : api(`/api/series/${id}/bookcase`, opts).catch(() => { bookcaseError = true; return null; })]),
      ([s, books, bookcase], isNewest) => {
        // null on the Files tab and when it couldn't be loaded: never an older one, maybe another series'
        Object.assign(this, { s, books, tab, bookcase, bookcaseError });
        this.showPlaces(unsaved);
        this.watchVolumes(isNewest);
        this.watchBadges(true);
        document.title = s.title;
        this.loads++;
      }, (e) => {
        this.loadedFor = null;  // opened again: another try
        // the same page is still there: it stays, unless it's gone or refused now
        if (this.s && this.tab === tab && ![403, 404].includes(e.status)) return toast(e.message, 6000, "error");
        drop();
        MangaVibe.denied(e, () => this.reload());  // e.g. a locked library: its plugin asks for the password
      });
    },
    // where the reader got to, before the server has it (readerClosed)
    showPlaces(places) { if (this.s) ReadPlaces.series(this.s, this.books, places); },
    // the server doesn't have these. On the page, the load that follows shows the truth, or why it can't; elsewhere
    // nothing loads until it's opened again, which then starts from "Loading…", not from the wrong progress
    dropPlaces(lost) {
      if (Alpine.store("app").view !== "series" && lost.some((p) => p.series_id === this.s?.id)) Object.assign(this, { s: null, books: [], bookcase: null });
    },
    reload() { this.loadedFor = null; return this.load(); },
    // the bookcase's items with their books in place of the ids (the books as `books` has them, so
    // reading progress is live), or null before it's loaded. Joined once per bookcase and book list,
    // so the page's bindings get the same objects every time they read it
    get shelf() {
      if (!this.bookcase) return null;
      if (shelfMemo.bookcase === this.bookcase && shelfMemo.books === this.books) return shelfMemo.shelf;
      const byId = new Map(this.books.map((b) => [b.id, b]));
      const pick = (ids) => (ids || []).map((id) => byId.get(id)).filter(Boolean);
      const shelf = { total: this.bookcase.total, spine_from: this.bookcase.spine_from || "volume",
                      cover_from: this.bookcase.cover_from || "volume",
                      volumes: this.bookcase.volumes || null,
                      items: this.bookcase.items.map((it) => ({ ...it, books: pick(it.books), also: pick(it.also) })) };
      Object.assign(shelfMemo, { bookcase: this.bookcase, books: this.books, shelf });
      return shelf;
    },
    // MangaDex's volume list is being asked for in the background: ask for the bookcase again until it's
    // there, so the chapters move into their volumes without a reload (only for the newest load). The ask
    // gives way to the owner's own requests and the rate limits, so it may take a while: waits growing
    // from 3 s to 30 s, about three minutes in all, and not while the tab is hidden
    watchVolumes(isNewest, tries = 0) {
      if (!this.bookcase?.volumes?.pending || tries >= 10) return;
      const wait = [3, 5, 8, 12, 20, 30][Math.min(tries, 5)] * 1000;
      setTimeout(async () => {
        if (!isNewest() || !this.s) return;
        if (document.hidden) { this.watchVolumes(isNewest, tries); return; }
        const fresh = await api(`/api/series/${this.s.id}/bookcase`).catch(() => null);
        if (!isNewest() || !fresh) return;
        this.bookcase = fresh;
        this.watchVolumes(isNewest, tries + 1);
      }, wait);
    },
    // admins: the owner's own split of chapters into volumes, [[first, last], ...] in volume order, or
    // null to go back to MangaDex's list or the guess. true when saved; a reason is shown as a toast
    async setVolumeSplit(ranges) {
      try {
        await api(`/api/series/${this.s.id}/bookcase`, { method: "PATCH", body: { volume_split: ranges } });
      } catch (e) { toast(e.message, 7000, "error"); return false; }
      await this.reload();
      return true;
    },
    /* back to where the series was opened from (the library keeps its place, search and filters);
       opened directly, there's no such page, so go to the library */
    back() {
      const app = Alpine.store("app");
      if (app.seriesBack) history.back();
      else location.replace(libraryAt(app.query));
    },
    get backLabel() { return Alpine.store("app").seriesBack ? t("Back") : t("Library"); },
    // the plugins' labels on the books (e.g. "Translated 12/40") and what their buttons say while they work
    // (a.progress, e.g. "Optimizing… 3 of 12") stay live while the page is open: asked every 3 s, every 30 s
    // after a minute without a change and no button working; a load (e.g. after a plugin button) makes it
    // quick again. Nothing is asked while the tab is hidden or no plugin has either.
    watchBadges(quick) {
      clearTimeout(this.badgeTimer);
      if (quick) this.badgeSame = 0;
      this.badgeTimer = setTimeout(() => this.pollBadges(), this.badgeSame >= 20 ? 30000 : 3000);
    },
    async pollBadges() {
      const app = Alpine.store("app"), key = this.loadedFor;
      this.badgeTimer = null;
      if (app.view !== "series" || !this.s) return;  // left the page: coming back starts it again
      if (document.hidden) return this.watchBadges();
      const r = await api(`/api/series/${this.s.id}/badges${this.tab === "files" ? "?all=1" : ""}`).catch(() => null);
      if (this.loadedFor !== key || app.view !== "series" || this.badgeTimer) return;  // another load took over
      if (r && !r.live) return;
      let changed = false;
      for (const b of r ? this.books : []) {
        const fresh = r.badges[b.id] || [];
        if (JSON.stringify(fresh) !== JSON.stringify(b.badges || [])) { b.badges = fresh; changed = true; }
      }
      for (const a of r ? this.s.actions : []) {
        a.progress = r.actions.find((x) => x.plugin === a.plugin && x.key === a.key)?.progress || "";
        if (a.progress) changed = true;  // until it's done: its button must come back soon after
      }
      this.badgeSame = changed ? 0 : this.badgeSame + 1;
      this.watchBadges();
    },

    get alt() {
      const t = this.s.titles;
      return [t.english, t.romaji, t.native].filter((x, i, all) => x && x !== this.s.title && all.indexOf(x) === i);
    },
    get facts() {
      const s = this.s;
      return [s.start_year, s.average_score && `★ ${pct(s.average_score)}`, PUB_LABELS[s.publication_status], kindOf(s)].filter(Boolean);
    },
    get details() {
      const s = this.s;
      return [
        [t("Author"), (s.creators || []).map((a) => a.name + (a.roles.length ? ` (${a.roles.join(", ")})` : "")).join("\n")],
        [t("Year"), s.start_year], [t("Type"), kindOf(s)], [t("Status"), PUB_LABELS[s.publication_status]],
        [t("Length"), [s.volumes_total && tn("{n} volume", "{n} volumes", s.volumes_total),
                       s.chapters_total && tn("{n} chapter", "{n} chapters", s.chapters_total)].filter(Boolean).join(" · ")],
        [t("You have"), haveText(s.collection)],
        [t("Edition"), editionText(s.collection)],
        [t("Score"), s.average_score && pct(s.average_score)],
        [t("In library"), tn("{n} book", "{n} books", s.book_count) + " · " + t("{n} unread", { n: s.unread_count })],
        // what plugins add, e.g. libraries: which library it shows in
        ...collectPlugins("series-info", s).flat(),
        ...s.plugin_fields.map((f) => [t(f.label), typeof f.value === "object" ? JSON.stringify(f.value) : f.value]),
        // what only its metadata site has, e.g. MangaBaka's content rating (labels translated by the server)
        // (as text, so 0 and false show too)
        ...(s.extra || []).map((f) => [f.label, f.text ?? extraText(f.value)]),
        [s.is_file ? t("File") : t("Folder"), s.folder_path],
      ].filter(([, v]) => v);
    },
    get genres() { return this.s.tags.filter((tag) => tag.kind === "genre"); },
    get tagList() { return this.s.tags.filter((tag) => tag.kind !== "genre"); },  // the other tags (spoiler: tag.spoiler)
    get matchLabel() {
      const s = this.s;
      return { auto: t("Matched automatically · {score}", { score: s.match_confidence != null ? pct(s.match_confidence) : "?" }),
        manual: t("Matched by you"), failed: t("No confident match"), ignored: t("Not matched (your choice)"),
        // its library may use no metadata source: then nobody is looking
        unmatched: s.metadata_sources?.length === 0 ? t("Not looked up: no metadata source is used for it") : t("Looking for metadata…"),
      }[s.match_status] || "";
    },
    tagUrl(name) { return libraryUrl({ genre: name }); },

    async patch(body, reloadAfter = false) {
      await api(`/api/series/${this.s.id}`, { method: "PATCH", body });
      dataChanged("series");
      reloadAfter ? this.reload() : toast(t("Saved"));
    },
    // the reading status picked by hand (reading, completed, plan_to_read, on_hold, dropped); "" = automatic
    setStatus(v) { this.patch(v ? { reading_status: v } : { clear_reading_status: true }); },
    statusLabels: STATUS_LABELS,
    /* ---- the reading mode ---- */
    readerModes: [["", t("Automatic"), ""], ["paged", t("Pages"), t("One page at a time, the next one on the right")],
      ["vertical", t("Vertical"), t("Webtoons, long strips")]],
    get readerModeLabel() {
      const names = { paged: t("Pages"), vertical: t("Vertical") };
      return this.s?.reader_mode ? names[this.s.reader_mode]
        : t("Automatic: {mode}", { mode: names[this.s?.direction?.mode] || names.paged });
    },
    /* what "Automatic" comes to for this series, and why */
    get autoHint() {
      const d = this.s?.direction;
      if (!d) return "";
      const names = { paged: t("Pages"), vertical: t("Vertical") };
      // with a mode set by hand, "Automatic" would be what the library etc. say: not known here
      return d.source === "series" ? t("Its default (e.g. its library's), else Settings → Reader")
        : `${names[d.mode]} · ${t(d.why)}`;
    },
    async setReadingMode(v) {  // "paged", "vertical", or "" for automatic
      await api(`/api/series/${this.s.id}`, { method: "PATCH", body: { reader_mode: v || "default" } });
      this.s.reader_mode = v || null;
      // what it comes to now (Automatic is worked out on the server)
      const fresh = await api(`/api/series/${this.s.id}`).catch(() => null);
      if (fresh) this.s.direction = fresh.direction;
      toast(t("Reading mode: {mode}", { mode: this.readerModeLabel }));
    },
    /* ---- how the books show: "grid", "list" or "shelf" (#337), each person's own per series ---- */
    get bookView() { return this.s?.book_view || this.s?.book_view_default || "grid"; },
    // the default view (Settings → Display) clears the series' own, so it follows the setting again
    async setBookView(v) {  // at once, saved in the background
      const s = this.s;
      if (!s || v === this.bookView) return;
      const was = s.book_view, own = v === s.book_view_default ? null : v;
      s.book_view = own;
      try {
        await api(`/api/series/${s.id}`, { method: "PATCH", body: { book_view: own || "default" } });
      } catch (e) {
        s.book_view = was;
        toast(t("Could not save the view: {error}", { error: e.message }), 3000, "error");
      }
    },
    async toggleFavorite() {  // flip at once, save in the background; nothing else on the page changes
      const on = !this.s.favorite;
      this.s.favorite = on;
      try {
        await api(`/api/series/${this.s.id}`, { method: "PATCH", body: { favorite: on } });
        dataChanged("series");
      } catch (e) {
        this.s.favorite = !on;
        toast(e.message, 6000, "error");
      }
    },
    refreshing: false,
    async refreshMetadata() {
      this.refreshing = true;
      try { await api(`/api/series/${this.s.id}/refresh`, { method: "POST" }); toast(t("Metadata refreshed")); this.reload(); }
      catch (e) { toast(e.message, 6000, "error"); }
      finally { this.refreshing = false; }
    },
    fixMatch() { Alpine.store("app").openFix(this.s.id, () => this.reload()); },
    edit(tab = "info") { Alpine.store("app").openEdit(this.s.id, () => this.reload(), tab); },  // "info" or "poster"
    actionBusy: "",  // plugin + key of the plugin button that is running (it can take a while)
    async runAction(a) {  // one of s.actions: a plugin's button
      if (a.confirm && !await confirmAction(a)) return;
      this.actionBusy = a.plugin + a.key;
      try { await showActionResult(await api(`/api/series/${this.s.id}/actions/${a.plugin}/${a.key}`, { method: "POST" })); }
      catch (e) { toast(e.message, 6000, "error"); }
      finally { this.actionBusy = ""; }
      this.reload();  // the plugin may have changed the status or its fields
    },
    choiceBusy: false,
    async setChoice(c, value) {  // one of s.choices (a plugin's dropdown) and one of its option values
      this.choiceBusy = true;
      try {
        await showActionResult(await api(`/api/series/${this.s.id}/choices/${c.plugin}/${c.key}`,
          { method: "PUT", body: { value } }));
        dataChanged("series");
      } catch (e) { toast(e.message, 6000, "error"); }
      this.choiceBusy = false;
      this.reload();  // shows what was saved (or puts the old value back), and any status change
    },
    setTab(tab) { location.replace(`#/series/${this.s.id}${tab ? "?tab=" + tab : ""}`); },  // "" or "files"

    bookState(b) {
      if (b.error) return "";
      return (b.completed ? t("Read") : b.page ? t("Page {page} of {pages}", { page: b.page + 1, pages: b.page_count })
        : tn("{n} page", "{n} pages", b.page_count)) + (b.duplicate ? " · " + t("duplicate") : "");
    },
    async markAll(read) {  // every book read (true) or unread (false, asks first)
      if (!read && !await kit.confirm({ title: t("Clear the progress?"), danger: true, confirm: t("Clear progress"),
          text: t("Clear progress for every book in this series? It will also be removed from Continue reading.") })) return;
      await api(`/api/series/${this.s.id}/${read ? "mark-read" : "mark-unread"}`, { method: "POST" });
      dataChanged("series");
      this.reload();
    },
    async markBooks(books, read) {  // several books read (true) or unread (false), then one reload
      const todo = books.filter((b) => !!b.completed !== read);
      if (!todo.length) return;
      await Promise.all(todo.map((b) => api(`/api/books/${b.id}/progress`, { method: "PUT",
        body: { page: read ? Math.max(0, b.page_count - 1) : 0, completed: read } })));
      dataChanged("series");
      await this.reload();
    },
    /* ---- the shelf's spines (#337): which cover, or a book's own picture; admins ---- */
    // each says why when it fails and gives false (true when done)
    async spineCall(url, opts) {
      try { await api(url, opts); } catch (e) { toast(e.message, 6000, "error"); return false; }
      await this.reload();
      return true;
    },
    setSpineFrom(v) {  // "volume" or "series": the series' spines show each volume's cover or the poster
      return this.spineCall(`/api/series/${this.s.id}/bookcase`, { method: "PATCH", body: { spine_from: v } });
    },
    setBookSpine(b, v) {  // "volume", "series", or null: as the series says
      return this.spineCall(`/api/books/${b.id}/spine`, { method: "PATCH", body: { spine_from: v } });
    },
    uploadSpine(b, file) {  // a picture of the book's spine; true when it was taken
      return this.uploadPicture(`/api/books/${b.id}/spine`, file);
    },
    async uploadPicture(url, file) {
      const form = new FormData();
      form.append("file", file);
      try {
        const res = await fetch(url, { method: "POST", body: form });
        if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
      } catch (e) { toast(e.message, 7000, "error"); return false; }
      await this.reload();
      return true;
    },
    removeSpine(b) {
      return this.spineCall(`/api/books/${b.id}/spine`, { method: "DELETE" });
    },
    /* ---- the books' fronts on the shelf (#351, step 3): the same, chosen apart from the spines ---- */
    setCoverFrom(v) {  // "volume" or "series": the series' books show each volume's cover or the poster
      return this.spineCall(`/api/series/${this.s.id}/bookcase`, { method: "PATCH", body: { cover_from: v } });
    },
    setBookCover(b, v) {  // "volume", "series", or null: as the series says
      return this.spineCall(`/api/books/${b.id}/cover`, { method: "PATCH", body: { cover_from: v } });
    },
    uploadCover(b, file) {  // a picture of the book's front (upright); true when it was taken
      return this.uploadPicture(`/api/books/${b.id}/cover`, file);
    },
    removeCover(b) {
      return this.spineCall(`/api/books/${b.id}/cover`, { method: "DELETE" });
    },
    async toggleBook(b) {  // one book read, or unread again
      await api(`/api/books/${b.id}/progress`, { method: "PUT",
        body: { page: b.completed ? 0 : b.page_count - 1, completed: !b.completed } });
      dataChanged("series");
      this.reload();
    },
    // "Read up to here" only helps when some book before this one (its place in books) is still unread
    unreadBefore(i) {
      return this.books.slice(0, i).some((x) => !x.completed);
    },
    async readUpTo(b) {  // this book and every one before it read
      await api(`/api/series/${this.s.id}/mark-read?before_book=${b.id}`, { method: "POST" });
      await api(`/api/books/${b.id}/progress`, { method: "PUT", body: { page: 0, completed: true } });
      dataChanged("series");
      this.reload();
    },
    bookProgress(b) { return b.page_count ? Math.round((b.page + 1) / b.page_count * 100) : 0; },  // % read
    /* ---- manual chapter numbers for one file (Files tab) ---- */
    numbersForm(b) {  // the form's starting values: the owner's numbers, else the file name's
      const o = b.override, pick = (manual, auto) => (manual ?? auto ?? "");
      return {
        volume: pick(o.volume, b.volume),
        chapter: pick(o.chapter, b.chapter),
        chapter_end: o.chapter !== null ? (o.chapter_end ?? "") : (b.chapter_end ?? ""),
        extra: o.extra ?? b.extra,
        hidden: b.hidden_by_owner,
      };
    },
    async saveNumbers(b, f) {  // true once saved (the list is re-ordered)
      const num = (v) => (v === "" || v === null ? null : +v);
      // only values that differ from what the file name says become manual overrides
      const chapterChanged = num(f.chapter) !== b.chapter || num(f.chapter_end) !== b.chapter_end;
      const body = {
        volume: num(f.volume) !== b.volume ? num(f.volume) : null,
        chapter: chapterChanged ? num(f.chapter) : null,
        chapter_end: chapterChanged ? num(f.chapter_end) : null,
        extra: f.extra !== b.extra ? f.extra : null,
        hidden: f.hidden,
      };
      if (body.chapter === null && chapterChanged && num(f.chapter_end) !== null) {
        toast(t("Enter the first chapter of the range"));
        return false;
      }
      try {
        await api(`/api/books/${b.id}`, { method: "PATCH", body });
        toast(t("Saved. The list is re-ordered."));
        dataChanged("series");
        this.reload();
        return true;
      } catch (e) { toast(e.message, 6000, "error"); return false; }
    },
    async resetNumbers(b) {  // back to the numbers from the file name
      await api(`/api/books/${b.id}`, { method: "PATCH", body: { reset: true } });
      toast(t("Back to the numbers from the file name"));
      this.reload();
    },
    // the same change to several files (the Files tab's selection, #340): { volume } (null: the file
    // names' again), { extra }, { hidden } or { reset: true }. One request; true once saved
    async saveMany(ids, change) {
      try {
        const { done } = await api(`/api/series/${this.s.id}/books`, { method: "PATCH", body: { ids, ...change } });
        toast(tn("Saved {n} file. The list is re-ordered.", "Saved {n} files. The list is re-ordered.", done));
        dataChanged("series");
        this.reload();
        return true;
      } catch (e) { toast(e.message, 6000, "error"); return false; }
    },
    /* ---- the books' order by hand (#530; Files tab, where `books` is every file) ---- */
    // older revisions have no place of their own: they're listed last and can't be moved
    canMove(b) { return !b.older_revision; },
    // the book to place `to` (0: the first). It shows at once and is saved at once, or after `wait` ms
    // without another move (arrow keys: a run of presses is one save)
    moveBook(b, to, wait = 0) {
      const list = this.books.filter((x) => this.canMove(x)), from = list.findIndex((x) => x.id === b.id);
      to = Math.max(0, Math.min(to, list.length - 1));
      if (this.tab !== "files" || from < 0 || from === to) return;
      const id = this.s.id;
      if (order.next && order.next.id !== id) this.saveOrder();  // another series' move still waiting
      // what the waiting move started from: the order, and which of the moved books were placed already
      const before = order.next?.before || list.map((x) => x.id).join(), was = { ...order.next?.was };
      const [moved] = list.splice(from, 1);
      list.splice(to, 0, moved);
      list.forEach((x, i) => { x.sort_index = i + 1; });
      was[moved.id] ??= !!moved.placed;
      moved.placed = true;
      this.books = [...list, ...this.books.filter((x) => !this.canMove(x))];
      clearTimeout(order.timer);
      const ids = list.map((x) => x.id);
      if (ids.join() === before) {  // moved and straight back: nothing to save
        order.next = null;
        for (const x of list) if (x.id in was) x.placed = was[x.id];
        if (order.held && !order.count) this.reloadIfOpen(id);
        return;
      }
      order.next = { id, ids, moved: Object.keys(was).map(Number), before, was,
                     text: t("Moved: {row} is number {n} now", { row: moved.label, n: fmtNum(to + 1) }) };
      if (wait) order.timer = setTimeout(() => this.saveOrder(), wait); else this.saveOrder();
    },
    // keepalive: a save on its way gets there when the page is closed (a browser takes up to 64 KB so)
    sendOrder(move) {
      return api(`/api/series/${move.id}/reorder`, { method: "POST", keepalive: move.ids.length < 4000,
        body: { ids: move.ids, moved: move.moved } });
    },
    // the page closes: what still waits goes out now, for each series the last order with every moved book
    flushOrder() {
      clearTimeout(order.timer);
      const last = new Map();
      for (const m of [...order.queue, order.next].filter(Boolean)) {
        last.set(m.id, { ...m, moved: [...new Set([...(last.get(m.id)?.moved || []), ...m.moved])] });
      }
      Object.assign(order, { queue: [], next: null });
      for (const m of last.values()) this.sendOrder(m).catch(() => {});
    },
    // load the series again if its page is still the one open; else it's loaded when it's opened again
    async reloadIfOpen(id) {
      const app = Alpine.store("app");
      if (app.view === "series" && String(app.id) === String(id)) await this.reload();
      else if (String(this.loadedFor).startsWith(`${id}|`)) this.loadedFor = null;
    },
    // the saves go one after the other, so an older order can't answer last and win; the list is loaded
    // again only once nothing waits any more
    saveOrder() {
      clearTimeout(order.timer);
      const move = order.next;
      order.next = null;
      if (!move) return order.saving;
      order.count++;
      order.queue.push(move);
      order.saving = order.saving.then(async () => {
        if (order.queue.includes(move)) {  // else flushOrder() has sent it
          order.queue = order.queue.filter((m) => m !== move);
          try {
            await this.sendOrder(move);
            dataChanged("series");
            toast(move.text);
          } catch (e) { toast(e.message, 6000, "error"); }
        }
        order.count--;
        order.held = !!order.next;  // the list is loaded again after the move that waits now
        if (!order.count && !order.next) await this.reloadIfOpen(move.id);
      });
      return order.saving;
    },
    async resetPlace(b) {  // a book placed by hand goes back to where its numbers put it
      const id = this.s.id;
      await this.saveOrder();
      try {
        await api(`/api/series/${id}/reorder?book_id=${b.id}`, { method: "DELETE" });
        toast(t("{book} is back in its own place", { book: b.label }));
        dataChanged("series");
      } catch (e) { toast(e.message, 6000, "error"); }
      await this.reloadIfOpen(id);
    },
    async resetOrder() {  // all of them; asks first
      const n = this.books.filter((b) => b.placed).length, id = this.s.id;
      if (!await kit.confirm({ title: t("Reset the manual order?"), danger: true, confirm: t("Reset manual order"),
          text: tn("{n} file you placed by hand goes back to where its numbers put it.",
                   "{n} files you placed by hand go back to where their numbers put them.", n) })) return;
      await this.saveOrder();
      try {
        await api(`/api/series/${id}/reorder`, { method: "DELETE" });
        toast(t("The files are back in their own order"));
        dataChanged("series");
      } catch (e) { toast(e.message, 6000, "error"); }
      await this.reloadIfOpen(id);
    },

    /* ---- the folder path: copy it (to paste into a file manager) ---- */
    get path() { return this.s.host_path || this.s.folder_path; },  // on the NAS when known, else in Docker
    async copyPath() {  // true when copied
      if (await copyText(this.path)) return true;
      toast(t("Couldn't copy. Select the path and copy it by hand."), 5000, "error");
      return false;
    },

    /* ---- re-read this series' folder ---- */
    rescanning: false,
    async rescan() {
      this.rescanning = true;
      try {
        const r = await api(`/api/series/${this.s.id}/rescan`, { method: "POST" });
        if (r.removed) {
          toast(r.option_off ? t("Files in the main folder aren't series any more (Settings → Library folders), so the series was hidden. The file is still there.")
            : this.s.is_file ? t("The series' file is gone, so the series was removed from the library")
              : t("The series folder is gone, so the series was removed from the library"), r.option_off ? 8000 : undefined);
          dataChanged("series");
          refreshAttentionCount();
          location.hash = "#/library";
          return;
        }
        const files = tn("{n} file", "{n} files", r.books);
        toast(r.errors ? t("Rescanned: {files}, {errors} with errors", { files, errors: r.errors }) : t("Rescanned: {files}", { files }));
        dataChanged("series");
        refreshAttentionCount();
        this.reload();
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.rescanning = false; }
    },
    /* ---- delete the series and its folder: ask deleteInfo() first and show it, then delete() ---- */
    // { folder, is_file (folder is its one file, #628), files, size, can_delete, reason }, or null (an error was shown)
    async deleteInfo() {
      try { return await api(`/api/series/${this.s.id}/delete-info`); }
      catch (e) { toast(e.message, 6000, "error"); return null; }
    },
    async delete() {  // true once deleted (the app goes back to the library)
      const title = this.s.title;
      try {
        await api(`/api/series/${this.s.id}`, { method: "DELETE" });
        toast(t("Deleted: {title}", { title }));
        dataChanged("series");
        refreshAttentionCount();
        location.hash = "#/library";
        return true;
      } catch (e) {
        toast(e.message, 8000, "error");
        this.reload();  // a partial delete: show what is left
        return false;
      }
    },
  };
}

/* ---------------- fix match dialog ---------------- */

function fixMatch() {
  return {
    s: null, provider: null, q: "", results: null, error: "", searching: false, url: "", busy: false,
    // the sources of its library (all of them unless the owner picked some); a pasted link can be any source's
    // in the order they're tried for it: metadata_sources' (its library can have its own, #650)
    get sources() {
      return (this.s?.metadata_sources || []).map((id) => this.$store.app.providers.find((p) => p.id === id)).filter(Boolean);
    },
    noCover: false,  // there's no picture of its own to show
    // the cover to compare the results with: the poster if the owner chose it, else the files' first page. One
    // from the match or a plugin may be the wrong series'
    get ownCover() {
      return ["upload", "page"].includes(this.s.poster_source) ? this.s.poster
        : `/api/series/${this.s.id}/poster/preview?source=first_page`;
    },
    init() {
      this.$watch("$store.app.fix.open", (open) => open && this.start());
    },
    async start() {
      Object.assign(this, { s: null, results: null, error: "", url: "", noCover: false });
      const id = this.$store.app.fix.seriesId, still = () => this.$store.app.fix.open && this.$store.app.fix.seriesId === id;
      let s, providers;
      try {
        [s, providers] = await Promise.all([api(`/api/series/${id}`), api("/api/providers")]);
      } catch (e) {
        if (!still()) return;
        toast(e.message, 6000, "error");
        this.close();  // not "Loading…" for ever
        return;
      }
      if (!still()) return;  // closed, or opened for another series meanwhile
      this.$store.app.providers = providers;
      this.s = s;
      this.q = s.folder_name;
      this.provider = (this.sources.find((p) => p.available) || this.sources[0])?.id;
      if (this.provider) this.search();
    },
    close() { this.$store.app.fix.open = false; },
    done(msg) {
      toast(msg);
      const cb = this.$store.app.fix.onDone;
      this.close();
      dataChanged("series");
      refreshAttentionCount();
      cb?.();
    },
    setProvider(id) { this.provider = id; this.search(); },
    async search(fallback = true) {
      this.searching = true;
      this.error = "";
      try {
        this.results = await api(`/api/series/${this.s.id}/match/search`, { method: "POST", body: { query: this.q, provider: this.provider } });
      } catch (e) {
        this.results = null;
        this.error = e.message;
        // provider offline (e.g. AniList down): try the next one once
        const other = this.sources.find((p) => p.id !== this.provider);
        if (fallback && e.status === 503 && other) {  // the message is in the page's language: not by its words
          this.$store.app.providers = await api("/api/providers");
          this.provider = other.id;
          this.searching = false;
          return this.search(false);
        }
      } finally { this.searching = false; }
    },
    async use(c) {
      this.busy = c.provider_id;  // which "Use" shows the spinner
      try {
        await api(`/api/series/${this.s.id}/match`, { method: "POST", body: { provider: this.provider, provider_id: c.provider_id } });
        this.done(t("Matched: {title}", { title: c.title }));
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.busy = false; }
    },
    async applyUrl() {
      if (this.busy) return;
      this.busy = "url";
      try {
        await api(`/api/series/${this.s.id}/match`, { method: "POST", body: { url: this.url.trim() } });
        this.done(t("Matched"));
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.busy = false; }
    },
    async post(path, msg) {
      try { await api(`/api/series/${this.s.id}/${path}`, { method: "POST" }); this.done(msg); }
      catch (e) { toast(e.message, 6000, "error"); }
    },
    scoreCls,
  };
}

/* ---------------- needs attention (a part of Settings) ---------------- */

// One Settings page (#/settings/attention, issue #435) with a tab for each list: #/settings/attention/<list>
// (or ?tab=<list>) opens one. Without one (or with a list that isn't there, e.g. its plugin is off), the
// first list with rows, alerts first, once the counts are in; all empty: the first list.
// ?page=2 is a page of the list (issue #647): only that page's rows are loaded ($store.app.attPage), with the
// counts of all the lists ($store.app.att), by refreshAttentionCount().
// ?part=3 shows one part of every list, e.g. a library's (issue #634); without it, everything. Which parts there are
// is a plugin's (attention_part(), Plugin API 114), with their tabs in the attention-tabs slot.
function attentionAddress(list, page = 1, part = "") {
  const query = new URLSearchParams({ ...(part && { part }), ...(page > 1 && { page }) }).toString();
  return `#/settings/attention/${list}${query ? `?${query}` : ""}`;
}
// the list, part and page the address asks for, { list, part, page }; null outside this page, or with no list there is
function attentionAsk(app) {
  if (app.view !== "settings" || app.sub !== "attention" || !app.admin) return null;
  const list = [app.sub2, app.params.tab].find((k) => k && ATT_TABS.some(([key]) => key === k));
  return list ? { list, part: app.params.part || "", page: Math.min(Math.max(1, parseInt(app.params.page) || 1), 1e6) } : null;
}
function attentionView() {
  return {
    get a() { return this.$store.app.att; },
    get lists() { return this.$store.app.admin ? ATT_TABS : []; },
    get here() { return this.$store.app.view === "settings" && this.$store.app.sub === "attention"; },
    get open() { return this.here && this.lists.length > 0; },
    // the list the address asks for, if there is one (the path's, else ?tab=; one that isn't there is skipped)
    get asked() { return attentionAsk(this.$store.app)?.list || null; },
    // the page of it: the address's (?page=)
    get page() { return attentionAsk(this.$store.app)?.page || 1; },
    // the part shown (?part=, e.g. a library's id); "": everything
    get part() { return this.here ? this.$store.app.params.part || "" : ""; },
    // the part's own counts, like GET /api/attention's; everything's too when no plugin splits the page
    get counted() { return this.part && this.a?.parts ? this.a.parts[this.part] : this.a; },
    // for the tabs in the attention-tabs slot: a part's problems, "" for everything's (Settings' red number)
    partCount(k) { return (k ? this.a?.parts?.[k]?.count : this.a?.count) || 0; },
    // whether the parts are this plugin's: only one can split the page. True too until the counts are here
    splitBy(id) { return !this.a || this.a.parts_by === id; },
    // the open list stays; its first page
    pickPart(k) { if (this.open) location.replace(attentionAddress(this.kind || "", 1, String(k))); },
    pages() {
      const p = this.$store.app.attPage;
      return p?.list === this.kind && p.part === this.part ? p.pages : 1;
    },
    get pageNums() { return pageList(this.page, this.pages()); },
    goPage(n) {  // a new history entry, so Back returns to the last page
      location.hash = attentionAddress(this.kind, Math.min(Math.max(1, n), this.pages()), this.part);
      scrollTo(0, 0);
    },
    // the page asked for is here (else it's on its way, or couldn't be loaded: attError)
    get ready() {
      const p = this.$store.app.attPage;
      return !!p && p.list === this.kind && p.part === this.part && p.page === this.page
        && p.ignored === this.$store.app.showIgnored;
    },
    // the open list: the one asked for, else (while the counts load: none) the one to start with
    get kind() {
      if (!this.open) return null;
      return this.asked || (this.a ? this.firstList() : null);
    },
    firstList() {
      const has = ([k]) => this.count(k) > 0;
      return (this.lists.find((l) => l[3] && has(l)) || this.lists.find(has) || this.lists[0])[0];
    },
    // the list picked without asking goes into the address: it stays open while its last rows are fixed
    // (instead of jumping to the next list with rows), and the address can be shared
    // Nothing to show (not an admin, or no plugin has lists; e.g. an old bookmark of a list): Settings
    pinList() {
      if (this.here && !this.open) return location.replace("#/settings");
      if (this.open && !this.asked && this.kind) this.pick(this.kind);
    },
    pick(k) { location.replace(attentionAddress(k, 1, this.part)); },  // its first page; a tab isn't a step back
    count(k) { return this.counted?.counts?.[k] || 0; },
    // the open tab in sight in each row of them that scrolls sideways (.scroll; a narrow screen)
    // (scrollLeft, not scrollIntoView: that would scroll the page too)
    showTab() {
      this.$nextTick(() => {
        for (const row of this.$root.querySelectorAll(".scroll")) {
          const b = row.querySelector(":scope > :is(.active, .on)");
          if (!b) continue;
          const r = row.getBoundingClientRect(), tab = b.getBoundingClientRect();
          if (tab.left < r.left || tab.right > r.right) row.scrollLeft += tab.left - r.left - (r.width - tab.width) / 2;
        }
      });
    },
    get help() { return ATT_TABS.find(([k]) => k === this.kind)?.[2] || ""; },
    get rows() { return this.ready ? this.$store.app.attPage.rows : []; },  // the open page's
    get ignoredCount() { return this.counted?.ignored_counts?.[this.kind] || 0; },
    // files of one series together (a series is never split over two pages), with one shared message if all
    // are the same. kind: the open list; another one has no rows here
    groups(kind = this.kind) {
      const map = new Map();
      for (const x of kind === this.kind ? this.rows : []) {
        if (!map.has(x.series_id)) map.set(x.series_id, { series_id: x.series_id, series: x.series, files: [] });
        map.get(x.series_id).files.push(x);
      }
      return [...map.values()].map((g) => ({
        ...g,
        sameError: new Set(g.files.map((f) => f.error)).size === 1,
        folder: g.files[0].path.slice(0, g.files[0].path.length - g.files[0].file.length),
      }));
    },
    async ignore(key, on = true) {
      await api("/api/attention/ignore", { method: "POST", body: { key, ignore: on, list: this.kind } });
      toast(on ? t("Hidden from this list. “Show ignored” brings it back.") : t("Restored"));
      refreshAttentionCount();
    },
    async ignoreAll(g) {
      const keys = g.files.filter((f) => !f.ignored).map((f) => f.key);
      await api("/api/attention/ignore", { method: "POST", body: { keys, ignore: true, list: this.kind } });
      toast(tn("{n} file hidden from this list", "{n} files hidden from this list", g.files.length));
      refreshAttentionCount();
    },
    toggleIgnored() {
      this.$store.app.showIgnored = !this.$store.app.showIgnored;
      if (this.page > 1) this.pick(this.kind);  // from page 1 again; the new address loads it
      else refreshAttentionCount();
    },
    async hideFile(f) {
      await api(`/api/books/${f.book_id}`, { method: "PATCH", body: { hidden: !f.hidden } });
      toast(f.hidden ? t("File shown again") : t("File hidden from reading (it stays on disk)"));
      this.afterChange();
    },
    matching: null,  // {series_id, provider_id} while a "Use" runs: a spinner on it, the row's buttons off
    async use(x, c) {
      if (this.matching) return;
      this.matching = { series_id: x.series_id, provider_id: c.provider_id };
      try {
        await api(`/api/series/${x.series_id}/match`, { method: "POST", body: { provider: c.provider, provider_id: c.provider_id } });
        toast(t("Matched: {title}", { title: c.title }));
        dataChanged("series");
        await refreshAttentionCount();  // keep the spinner until the row is gone
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.matching = null; }
    },
    isMatching(x, c) { return this.matching?.series_id === x.series_id && (!c || this.matching.provider_id === c.provider_id); },
    fix(x) { this.$store.app.openFix(x.series_id, () => refreshAttentionCount()); },
    sharedLabel(g) { return t("Same {ids}", { ids: g.shared.map((x) => `${ID_NAMES[x.site] || x.site} #${x.id}`).join(", ") }); },
    async dontMatch(x) {
      await api(`/api/series/${x.series_id}/ignore-match`, { method: "POST" });
      this.afterChange();
    },
    rescanning: {},  // series id -> true while its rescan runs
    async rescan(seriesId) {
      if (this.rescanning[seriesId]) return;
      this.rescanning = { ...this.rescanning, [seriesId]: true };
      try {
        const r = await api(`/api/series/${seriesId}/rescan`, { method: "POST" });
        toast(r.removed ? t("The series folder is gone, so the series was removed from the library")
          : r.errors ? t("Rescanned: {files}, {errors} with errors", { files: tn("{n} file", "{n} files", r.books), errors: r.errors })
            : t("Rescanned: {files}", { files: tn("{n} file", "{n} files", r.books) }));
        this.afterChange();
      } catch (e) { toast(e.message, 6000, "error"); } finally {
        const { [seriesId]: _, ...rest } = this.rescanning;
        this.rescanning = rest;
      }
    },
    /* ---- delete a row's series and its folder, after asking (the delete_series() macro's button) ---- */
    deleting: {},  // series id -> "asking" from the click, "deleting" once confirmed
    // the row's series is being matched, rescanned or deleted: its buttons are off. "asking" too, but not for
    // Delete series itself (deleteBusy): the dialog gives the focus back to it
    deleteBusy(x) { return this.isMatching(x) || !!this.rescanning[x.series_id] || this.deleting[x.series_id] === "deleting"; },
    rowBusy(x) { return this.deleteBusy(x) || !!this.deleting[x.series_id]; },
    async deleteSeries(x) {
      const { series_id: id, series: title } = x, list = this.kind, part = this.part;
      if (this.rowBusy(x)) return;
      this.deleting = { ...this.deleting, [id]: "asking" };
      try {
        const info = await api(`/api/series/${id}/delete-info`);
        if (!this.open || this.kind !== list || this.part !== part) return;  // left while a big folder was being counted
        if (!info.can_delete) return toast(info.reason, 10000, "error");
        if (!await kit.confirm({ title: t("Delete the series “{name}”?", { name: title }), danger: true,
            confirm: info.is_file ? t("Delete series and file") : t("Delete series and files"),
            text: t("This is deleted from the drive and from MangaVibe:"),
            list: [info.is_file ? t("the file {file}, and nothing else in its folder", { file: info.folder })
                : t("the folder {folder}", { folder: info.folder }),
              `${tn("{n} file", "{n} files", info.files)}, ${MangaVibe.ui.fileSize(info.size)}`,
              t("its reading progress, metadata and poster")],
            note: t("{warning} The files don't go to a recycle bin.", { warning: t("This can't be undone.") }) })) return;
        this.deleting = { ...this.deleting, [id]: "deleting" };
        try {
          await api(`/api/series/${id}`, { method: "DELETE" });
          toast(t("Deleted: {title}", { title }));
        } catch (e) { toast(e.message, 8000, "error"); }
        // after an error too: some of its files may be gone. Awaited: the buttons stay off until the row is gone
        dataChanged("series");
        await refreshAttentionCount();
      } catch (e) {
        toast(e.message, 8000, "error");
        if (e.status === 404) this.afterChange();  // deleted somewhere else: its row goes too
      } finally {
        const { [id]: _, ...rest } = this.deleting;
        this.deleting = rest;
      }
    },
    afterChange() { refreshAttentionCount(); dataChanged("series"); },
    scoreCls,
  };
}

/* ---------------- settings ---------------- */

// Settings' pages: [key, label, icon, plugin id, personal, category]. The pages are the running plugins'
// (their settings_pages, put in the page as MV_SETTINGS_PAGES, Plugin API 20) and the core's (Plugins);
// plugins can add more from their scripts with MangaVibe.settingsPage (e.g. libraries: Libraries, first). The
// icon is the name of one in the sprite (templates/shell/icons.html); a plugin may also give any character.
// #/settings shows them by category (issue #436): MV_SETTINGS_CATEGORIES, { key, label, icon, description }
const ANDROID = /Android/i.test(navigator.userAgent);
const SETTINGS_CATEGORIES = window.MV_SETTINGS_CATEGORIES?.length ? window.MV_SETTINGS_CATEGORIES
  : [{ key: "plugins", label: t("Plugins"), icon: "blocks", description: "" }];
// a category that isn't one of them: the page goes under Plugins
function settingsCategory(c) { return SETTINGS_CATEGORIES.some((x) => x.key === c) ? c : "plugins"; }
const SETTINGS_NAV = (window.MV_SETTINGS_PAGES || [{ key: "plugins", label: t("Plugins"), icon: "blocks" }])
  .filter((p) => !p.android || ANDROID)  // e.g. the Android app's page: only on Android phones
  .map((p) => [p.key, p.label, p.icon, p.plugin || "", !!p.personal, settingsCategory(p.category)]);
/* The plain settings of a page: a label, a hint and a dropdown, saved when changed. Each is
   { key, label, hint, options: [[value, text], ...], show(st) }; show (when there) decides whether
   it's there at all. choices(value) (when there) gives the options for the saved value instead.
   check: an on/off switch ("true" / "false"); inline: two or three short choices side by side in the row
   (a .segmented), the rest a dropdown. group: the title of the card it starts (the redesign, #303; the rows
   after it are in that card until the next group). personal: each account's own (with accounts, everyone sees
   the row, with a small person icon after its name: account_mark() in ui/macros.html, issue #580).
   hint may be a function of st too, for one that names a key (keyedHint).
   part: a control of its own, in templates/settings/look.html.
   Values are strings, like st's; save() turns them into numbers or booleans. The words in the page's
   language (t(), issue #263). */
/* a hint with the key the person has for the action after it, when there's one (#610). Reads st.reader_keys, so
   it's written again when the keys change (keyboardSettings()) */
function keyedHint(st, text, action) {
  const key = st.reader_keys === undefined ? "" : ReaderKeys.first(action);
  return key ? `${text} ${t("On a keyboard: {key}", { key })}` : text;
}
const SETTING_ROWS = {
  display: [
    // the app's language: the browser's, or one picked (the page is drawn again in it)
    // only English: say where the others are (the Languages plugin, Plugin API 94)
    { key: "language", label: t("Language"), personal: true,
      hint: (I18N.languages || []).length > 1 ? t("Missing words are shown in English")
        : t("More languages come with the Languages plugin (Settings → Plugins → Get more)"),
      group: t("Appearance"),
      options: [["auto", t("Browser's language")], ...(I18N.languages || ["en"]).map((c) => [c, languageName(c)])] },
    { key: "theme", label: t("Theme"), personal: true, inline: true,
      options: [["dark", t("Dark")], ["light", t("Light")], ["auto", t("Match device")]] },
    // the look (#604): these four are what Export saves; colours in css/tokens.css. A look's options have a
    // little picture: its page, a tile on it, the text and the accent
    { key: "look", label: t("Look"), personal: true, part: "look",
      hint: t("Each has dark and light colours. Pure black is made for the dark theme and Warm paper for the light one, so picking them switches to it"),
      options: [["default", "MangaVibe", "#0f0d0c", "#2d2825", "#f6f0ea", "#ff7a45"],
        ["black", t("Pure black"), "#000000", "#28282b", "#f4f4f5", "#ff7a45"],
        ["paper", t("Warm paper"), "#f3e9d6", "#ddcdb0", "#35291b", "#a8430f"],
        ["contrast", t("High contrast"), "#000000", "#ffffff", "#ffffff", "#ffa35c"]] },
    { key: "accent_color", label: t("Accent colour"), personal: true, part: "accent",
      hint: t("Buttons, links and what's picked. A colour that would be hard to read is made a little lighter or darker"),
      options: [["default", t("The look's own")], ["#e5484d", t("Red")], ["#ec5fa3", t("Pink")], ["#a673f1", t("Purple")],
        ["#4f8cff", t("Blue")], ["#14b8b0", t("Teal")], ["#3fb868", t("Green")], ["#f2c037", t("Yellow")]] },
    { key: "corners", label: t("Corners"), personal: true, inline: true,
      options: [["square", t("Square")], ["soft", t("Soft")], ["round", t("Round")]] },
    { key: "ui_font", label: t("Font"), personal: true,
      hint: t("Easier to read: Atkinson Hyperlegible, whose letters are hard to mix up"),
      options: [["default", t("MangaVibe's own")], ["system", t("The device's")], ["readable", t("Easier to read")]] },
    { key: "look_file", label: t("Share this look"), personal: true, part: "look-file",
      hint: t("The look, accent colour, corners and font as a small file, for someone else or another server") },
    { key: "card_size", label: t("Card size"), group: t("Cards and pages"), inline: true,
      options: [["small", t("Small")], ["medium", t("Medium")], ["large", t("Large")]] },
    { key: "grid_columns", label: t("Grid columns"), personal: true,
      hint: t("Auto fits as many cards as the screen has room for; narrow screens show fewer than picked"),
      options: [["auto", t("Auto")], ...GRID_COLUMNS.map((n) => [String(n), fmtNum(n)])] },
    // with Auto columns: the cards are at least this wide and stretch to fill the row (CSS minmax)
    { key: "card_width", label: t("Card width"), personal: true, sub: true,
      hint: t("On wide screens. Cards are at least this wide and grow a little to fill the row"),
      options: [["auto", t("From card size")], ...CARD_WIDTHS.map((n) => [String(n), t("{n} px", { n: fmtNum(n) })])],
      show: (st) => st.grid_columns === "auto" },
    { key: "page_width", label: t("Page width"), personal: true,
      hint: t("Full width lets the Library and Continue grids use the whole screen, however wide"),
      inline: true, options: [["contained", t("Contained")], ["full", t("Full width")]] },
    { key: "page_width_series", label: t("Series page full width as well"), personal: true, sub: true, check: true,
      hint: t("The page of a series also uses the whole screen"), show: (st) => st.page_width === "full" },
    { key: "nav_position", label: t("Navigation bar"), hint: t("Where Library and Continue sit (with the Sidebar plugin: on phones only)"),
      inline: true, options: [["bottom", t("Bottom")], ["top", t("Top")]] },
    { key: "library_listing", label: t("Library listing"), hint: t("Load more while scrolling, or show numbered pages"),
      group: t("Library"), inline: true, options: [["lazy", t("Lazy load")], ["paged", t("Paginated")]] },
    { key: "library_page_size", label: t("Series per page"), personal: true, options: PAGE_SIZES.map((n) => [String(n), fmtNum(n)]),
      show: (st) => st.library_listing === "paged" },
    // also the grid/list switch above the library (the library picks it up when shown again)
    { key: "library_view", label: t("Library view"), personal: true,
      inline: true, options: [["grid", t("Grid")], ["list", t("List")]] },
    // a series' own pick on its page (MangaVibe.series.setBookView) wins over this
    { key: "series_book_view", label: t("Series books view"),
      hint: t("A series shows its books this way unless you pick another view on its page"),
      personal: true, inline: true, options: [["grid", t("Grid")], ["list", t("List")], ["shelf", t("Shelf")]] },
    // how the Shelf view stands its books (#351): a row that opens into a preview and its controls,
    // bookshelfSetting() below (shelf_turn, shelf_height, shelf_overlap, shelf_eye, shelf_wood, shelf_ribbon)
    { key: "bookshelf", label: t("Bookshelf"), personal: true, bookshelf: true,
      hint: t("How the Shelf view stands its books: spines out, covers out or anything between. With a preview") },
    { key: "title_language", label: t("Title language"), hint: t("Falls back to the next one if missing"),
      inline: true, options: [["english", t("English")], ["romaji", t("Romaji")], ["native", t("Native")]] },
  ],
  // Display → Series cards (#607), beside the sample cards (cardSamples() below)
  cards: [
    { key: "card_title", label: t("Title"), personal: true, check: true,
      hint: t("Without it, the title shows when the mouse is over the cover. The list view always has it") },
    { key: "card_line", label: t("Line under the title"), personal: true,
      hint: t("Continue reading always shows the book and page you're on"),
      options: [["status", t("Reading status")], ["author", t("Author")], ["year", t("Year")], ["score", t("Score")], ["none", t("Nothing")]] },
    { key: "card_unread", label: t("Unread number"), personal: true, check: true },
    { key: "card_progress", label: t("Progress bar"), personal: true, check: true },
    { key: "card_marks", label: t("Completed and Dropped marks"), personal: true, check: true,
      hint: t("The mark in the corner and the paler cover") },
    { key: "card_favorite", label: t("Favorite star"), personal: true, check: true },
    { key: "card_incomplete", label: t("“Incomplete” badge"), personal: true, check: true,
      hint: t("On finished series with volumes or chapters missing") },
  ],
  // all of them are each account's own: one icon by the page's title says so (settings-reader.html), not one a row
  reader: [
    { key: "reader_mode", label: t("Default reading mode"), group: t("Reading"), inline: true,
      hint: t("Pages: one at a time, the next one on the right (a tap on the right, a swipe to the left). For series whose library has no mode of its own (Settings → Libraries); each series can be set by hand"),
      options: [["paged", t("Pages")], ["vertical", t("Vertical")]] },
    { key: "reader_fit", label: t("Fit"),
      options: [["screen", t("Fit screen")], ["width", t("Fit width")], ["height", t("Fit height")], ["original", t("Original")]] },
    // also in the reading options (the image reader's "Two pages" panel)
    { key: "reader_spread", label: t("Two pages"),
      hint: t("Pages side by side, like an open book (in Pages mode). The cover and double-page pictures show alone. On wide screens: one page at a time while the screen is upright or narrow"),
      options: [["off", t("Off")], ["auto", t("On wide screens")], ["on", t("Always")]] },
    // also in the reading options (#397)
    { key: "reader_crop", label: t("Crop borders"),
      hint: t("Cuts plain white or black borders off the pages, so the art fills more of the screen. Vertical mode crops only the sides; the Original fit shows the whole page"),
      inline: true, options: [["off", t("Off")], ["on", t("On")]] },
    // also in the reading options (#398)
    { key: "reader_wide", label: t("Wide pages"),
      hint: t("A double page scanned as one picture, in Pages mode with one page at a time. Split: its two halves as two pages. Turn: turned a quarter, to fill an upright screen"),
      options: [["whole", t("Show whole")], ["split", t("Split in two")], ["turn", t("Turn to fit")]] },
    // also in the reading options (#418): manga is read right to left, so its right half comes first
    { key: "reader_split_order", label: t("Split order"), show: (st) => st.reader_wide === "split",
      hint: t("Which half of a split double page shows first. Manga: the right one. Follow page order: as each series' page order says (manhwa and comics: the left one)"),
      options: [["right", t("Right half first")], ["left", t("Left half first")], ["auto", t("Follow page order")]] },
    // vertical mode's auto-scroll (#399): started with its button with the controls, or a key (S)
    { key: "reader_scroll_speed", label: t("Auto-scroll speed"),
      hint: (st) => keyedHint(st, t("Vertical mode: the play button with the controls scrolls by itself."), "auto_scroll"),
      options: Array.from({ length: 10 }, (_, k) => [String(k + 1), k === 0 ? t("{n} (slow)", { n: fmtNum(1) })
        : k === 9 ? t("{n} (fast)", { n: fmtNum(10) }) : fmtNum(k + 1)]) },
    { key: "reader_scroll_touch", label: t("Auto-scroll after a touch"),
      hint: t("Touching or scrolling the page by hand holds it. Then it goes on, or stays paused until you press play"),
      inline: true, options: [["resume", t("Goes on")], ["pause", t("Stays paused")]] },
    // no fullscreen in the Android app: it already fills the screen between the phone's bars
    { key: "auto_fullscreen", label: t("Fullscreen on first tap"), check: true, show: () => !Alpine.store("app").inApp,
      hint: (st) => keyedHint(st, t("Phones and tablets; after the phone was locked, the next tap goes back to fullscreen. With a mouse, use the fullscreen button."), "fullscreen") },
    { key: "preload", label: t("Pages to preload"), hint: t("More = smoother, uses more data"),
      options: ["2", "3", "4", "5", "8"].map((n) => [n, fmtNum(+n)]) },
    { key: "reader_autohide", label: t("Hide controls after"), group: t("Controls"),
      hint: t("When nothing is touched. Turning the page or a tap in the middle hides them at once"),
      // also in the reading options; choices(v): the options, with a saved time that isn't one of them
      options: autohideOptions(), choices: autohideOptions },
    // the same choice (and words) in the reading options: TOP_BAR in common.js
    { key: "reader_top_bar", label: t("Top bar"),
      hint: t("The series and chapter at the top. When there's room: it stays while the page leaves space above it, so it covers none of the picture"),
      options: Object.entries(TOP_BAR) },
    { key: "reader_drawer_side", label: t("Reading hand"),
      hint: t("The options button sits on this side, with bookmark and back next to it on a phone, within thumb reach"),
      inline: true, options: [["right", t("Right")], ["left", t("Left")]] },
    { key: "reader_tap_layout", label: t("Tap zones"),
      hint: t("One-handed: most of the page turns forward, a narrow edge goes back, the middle shows the controls"),
      options: [["default", t("Left back, right forward")], ["one-handed", t("One-handed")], ["off", t("Off (swipe only)")]] },
    // reader.js: rp-<place> on #reader
    { key: "reader_progress", label: t("Progress line"),
      hint: t("The thin line that fills as you read, one piece per page. Hidden: the page number still shows with the controls"),
      options: [["bottom", t("Bottom")], ["top", t("Top")], ["left", t("Left")], ["right", t("Right")], ["hidden", t("Hidden")]] },
    { key: "overlay_opacity", label: t("Overlay box background"), group: t("Page look"),
      hint: t("Plugin boxes over the page, e.g. translations. Lower shows the art underneath"),
      options: [["100", t("Solid")], ["75", pct(75)], ["50", pct(50)], ["25", pct(25)], ["0", t("See-through")]] },
    { key: "overlay_outline", label: t("Overlay text outline"),
      hint: t("A white outline around the letters, so they stay readable over the art"),
      inline: true, options: [["off", t("Off")], ["thin", t("Thin")], ["thick", t("Thick")]] },
    { key: "reader_brightness", label: t("Page brightness"), hint: t("Darker pages are easier on the eyes, e.g. at night"),
      options: [["100", t("Normal")], ["85", pct(85)], ["70", pct(70)], ["55", pct(55)], ["40", pct(40)]] },
    { key: "reader_contrast", label: t("Page contrast"), hint: t("More makes faint lines and small text stand out"),
      options: [["75", t("Less")], ["100", t("Normal")], ["125", t("More")], ["150", t("Most")]] },
    { key: "reader_colors", label: t("Page colours"),
      hint: t("Inverted turns white pages black with white lines. Warm takes out the blue light"),
      options: [["normal", t("Normal")], ["dark", t("Inverted")], ["warm", t("Warm")], ["dark-warm", t("Inverted, warm")]] },
  ],
  app: [
    { key: "reader_volume_keys", label: t("Volume buttons turn pages"), personal: true, check: true,
      hint: t("In the reader: volume down goes to the next page, volume up goes back") },
  ],
};
// Settings pages that are each person's own (with accounts, everyone sees them; the rest is for admins) are
// the ones registered `personal`. Display is the app's, but its personal rows (the theme) are everyone's.
const PERSONAL_PAGES = new Set();

// Settings → Plugins: what each viewer picked (the tab, and All / Added / Built in)
const PLUGIN_VIEW_KEY = "plugins-view";
// names of icons in the sprite (templates/shell/icons.html), shown with navIcon()
const PLUGIN_CAT_ICONS = { metadata: "tag", reader: "book-open", library: "books", system: "settings",
  appearance: "palette", other: "blocks" };
function loadPluginView() {
  try {
    const v = JSON.parse(localStorage.getItem(PLUGIN_VIEW_KEY) || "{}");
    const ok = (x, allowed) => (typeof x === "string" && allowed.includes(x) ? x : undefined);
    // (older versions kept a category, a source, a status and a third tab: those are gone)
    return Object.fromEntries(Object.entries({
      tab: ok(v.tab, ["installed", "get"]), scope: ok(v.scope, ["all", "added", "builtin"]),
    }).filter(([, x]) => x !== undefined));
  } catch { return {}; }
}

/* Settings → Display → Home page (#291): each person's own. The rows (the app's and the plugins'), in
   their order: dragged, or moved with the arrow buttons (keyboard too), and shown or hidden one by one.
   Saved as home_layout ({ order, hidden }) through PUT /api/settings. Inside Settings' component (st, save). */
function homeSettings() {
  let saving = Promise.resolve();  // the saves, one after the other (not in Alpine's data: a Promise can't be proxied)
  return {
    sections: [],  // GET /api/home/sections: [{ id, title, hidden }] in the person's order
    dragging: null,  // the id of the row being dragged
    init() {
      // only while Settings → Display is open (the section is in the page all the time, hidden): not at
      // every start, and again each time it opens (e.g. a plugin with a row was switched on since)
      const open = () => this.$store.app.view === "settings" && this.$store.app.sub === "display";
      this.$watch("$store.app.sub", () => open() && this.load());
      this.$watch("$store.app.view", () => open() && this.load());
      if (open()) this.load();
    },
    async load() {
      if (this.dragging !== null) return;  // never under a drag: it would lose the row being dragged
      this.sections = await api("/api/home/sections").catch(() => this.sections);
    },
    // Each save sends the order as it is when its turn comes, after the one before has answered: quick
    // clicks can't have an older order answer last and win
    saveLayout(message = t("Saved")) {
      saving = saving.then(async () => {
        const home_layout = { order: this.sections.map((s) => s.id), hidden: this.sections.filter((s) => s.hidden).map((s) => s.id) };
        try {
          await api("/api/settings", { method: "PUT", body: { home_layout } });
          await loadSettings();
          toast(message);
        } catch (e) { toast(e.message, 6000, "error"); await this.load(); }
      });
      return saving;
    },
    move(i, by) {
      const j = i + by;
      if (j < 0 || j >= this.sections.length) return;
      const [s] = this.sections.splice(i, 1);
      this.sections.splice(j, 0, s);
      this.saveLayout(t("Moved: {row} is number {n} now", { row: s.title, n: fmtNum(j + 1) }));
    },
    // the line under a row's name: why it isn't on Home, or what one's own row shows
    hint(s) {
      if (s.own?.problem) return t("Not on Home: {why}", { why: s.own.problem });
      const what = s.own ? [...s.own.labels, ...searchParts(s.own.query)] : s.plugin && !s.hidden ? [t("From a plugin")] : [];
      return [...(s.hidden ? [t("Hidden")] : []), ...what].join(" · ");
    },
    /* a row of one's own (#605) */
    addRow() { this.$store.library.pickForHome(); },
    editRow(s) { this.$store.library.pickForHome({ id: s.id, name: s.title, address: s.own.edit }); },
    async renameRow(s) {
      const name = await kit.prompt({ title: t("Rename the row"), label: t("Name"), value: s.title, confirm: t("Rename"),
        check: (v) => (v.trim().length > 60 ? t("At most {n} characters", { n: 60 }) : "") });
      if (!name?.trim() || name.trim() === s.title) return;
      await this.changeRow(s, { method: "PATCH", body: { name } }, t("Saved"));
    },
    async removeRow(s) {
      if (!await kit.confirm({ title: t("Remove the row “{row}”?", { row: s.title }), confirm: t("Remove"), danger: true,
        text: t("Only the row goes: its series stay in the library.") })) return;
      await this.changeRow(s, { method: "DELETE" }, t("Removed"));
    },
    async changeRow(s, options, message) {
      try {
        await api(`/api/home/rows/${s.id}`, options);
        toast(message);
      } catch (e) { toast(e.message, 6000, "error"); }
      await saving;  // an order still being saved: loaded before it, the rows would jump back
      await this.load();
    },
    toggle(s) {
      s.hidden = !s.hidden;
      this.saveLayout(s.hidden ? t("{row} is hidden on Home", { row: s.title }) : t("{row} shows on Home", { row: s.title }));
    },
    // dragging a row over another puts it there; dropping it saves the order
    dragStart(e, s) {
      this.dragging = s.id;
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", s.title);  // Firefox starts no drag without data
    },
    dragOver(s) {
      if (this.dragging === null || this.dragging === s.id) return;
      const from = this.sections.findIndex((x) => x.id === this.dragging), to = this.sections.indexOf(s);
      if (from < 0 || to < 0) return;  // not in the list (any more): move nothing, never the last row
      const [moved] = this.sections.splice(from, 1);
      this.sections.splice(to, 0, moved);
    },
    dragEnd() {
      if (this.dragging === null) return;
      const s = this.sections.find((x) => x.id === this.dragging);
      this.dragging = null;
      if (!s) return;
      this.saveLayout(t("Moved: {row} is number {n} now", { row: s.title, n: fmtNum(this.sections.indexOf(s) + 1) }));
    },
  };
}

/* Settings → Display → Menu (#606): each person's own. The rows are the nav's entries ($store.app.menuItems), so
   the menu itself follows every change at once, also while a row is dragged; then it's saved (PUT /api/menu). */
function menuSettings() {
  return {
    dragging: null,  // the id of the row being dragged
    get menu() { return this.$store.app.menu; },
    get items() { return this.$store.app.menuItems || []; },
    get usual() { return !this.menu.order.length && !this.menu.hidden.length && !Object.keys(this.menu.names).length; },
    link(s) { return this.menu.links.find((l) => l.id === s.id); },
    mayEdit(s) { const l = this.link(s); return !!l && (!l.everyone || this.$store.app.admin); },
    hint(s) {
      const l = this.link(s);
      return [s.hidden && t("Hidden"), s.name !== s.own && s.own, l && l.url, l?.everyone && this.$store.app.accounts && t("For everyone"),
        s.plugin && t("From a plugin"), s.group && t("In the sidebar only, not in the bar on phones")].filter(Boolean).join(" · ");
    },
    async send(ask, message, action = null) {
      try {
        await saveMenu(ask);
        toast(message, 3000, "", action);
      } catch (e) { toast(e.message, 6000, "error"); }
    },
    change(patch, message = t("Saved"), action = null) {
      setMenu({ ...this.menu, ...patch });
      return this.send(() => api("/api/menu", { method: "PUT", body: patch }), message, action);
    },
    // the whole order with the rows in this one: an entry that isn't there now (its plugin is off) keeps its place
    orderWith(ids) {
      const next = [...ids], out = this.menu.order.map((id) => (ids.includes(id) ? next.shift() : id));
      return [...out, ...next];
    },
    moved(id) {
      const i = this.items.findIndex((x) => x.id === id);
      return t("Moved: {row} is number {n} now", { row: this.items[i]?.name || "", n: fmtNum(i + 1) });
    },
    move(i, by) {
      const ids = this.items.map((x) => x.id), j = i + by;
      if (j < 0 || j >= ids.length) return;
      const [id] = ids.splice(i, 1);
      ids.splice(j, 0, id);
      setMenu({ ...this.menu, order: this.orderWith(ids) });
      this.change({ order: this.menu.order }, this.moved(id));
    },
    toggle(s) {
      const hidden = this.menu.hidden.filter((id) => id !== s.id);
      this.change({ hidden: s.hidden ? hidden : [...hidden, s.id] },
        s.hidden ? t("{row} shows in the menu", { row: s.name }) : t("{row} is hidden in the menu", { row: s.name }));
    },
    async rename(s) {
      const name = await kit.prompt({ title: t("Rename “{row}”", { row: s.own }), label: t("Name"), value: s.name, required: false,
        text: t("Leave it empty for the original name."), confirm: t("Rename"),
        check: (v) => (v.trim().length > 40 ? t("At most {n} characters", { n: 40 }) : "") });
      if (name === null) return;
      const { [s.id]: _, ...names } = this.menu.names, typed = name.trim();
      await this.change({ names: typed && typed !== s.own ? { ...names, [s.id]: typed } : names });
    },
    addLink() { this.$store.app.menuLink = {}; },
    editLink(s) { this.$store.app.menuLink = { ...this.link(s) }; },
    async removeLink(s) {
      if (!await kit.confirm({ title: t("Remove the link “{row}”?", { row: s.name }), confirm: t("Remove"), danger: true,
        text: this.link(s)?.everyone ? t("It goes from everyone's menu.") : "" })) return;
      await this.send(() => api(`/api/menu/links/${s.id}`, { method: "DELETE" }), t("Removed"));
    },
    // the links stay: they're at the end again. With Undo rather than a question
    useDefault() {
      const { order, hidden, names } = this.menu;
      this.change({ order: [], hidden: [], names: {} }, t("The menu is as it was at first"),
        { label: t("Undo"), run: () => this.change({ order, hidden, names }) });
    },
    // the first page: the app's three and the plugins' pages; one that's gone is still named, Home opens then
    get starts() {
      const pages = this.$store.app.pages.map((p) => [`p/${p.key}`, p.label]);
      const all = [["home", t("Home")], ["library", t("Library")], ["continue", t("Continue")], ...pages];
      const { start } = this.menu;
      return all.some(([v]) => v === start) ? all : [...all, [start, t("A plugin's page that isn't there now: Home opens")]];
    },
    dragStart(e, s) {
      this.dragging = s.id;
      holdMenu();  // an answer on its way would put the old order back under the drag; dropping saves and shows it all
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", s.name);  // Firefox starts no drag without data
    },
    dragOver(s) {
      const ids = this.items.map((x) => x.id), from = ids.indexOf(this.dragging), to = ids.indexOf(s.id);
      if (from < 0 || from === to) return;
      ids.splice(to, 0, ...ids.splice(from, 1));
      setMenu({ ...this.menu, order: this.orderWith(ids) });
    },
    dragEnd() {
      const id = this.dragging;
      this.dragging = null;
      if (id !== null) this.change({ order: this.menu.order }, this.moved(id));
    },
  };
}

/* Settings → Reader → Keyboard (#610): every action of the reader with its keys (js/keys.js). A key is added by
   pressing it, and taken from another action it would clash with only after asking. Saved at once as
   reader_keys, only the actions that aren't as they come. Inside Settings' component (st). */
function keyboardSettings() {
  let saving = Promise.resolve(), pending = 0;  // the saves, one after the other
  let onKey = null;
  const names = (actions) => new Intl.ListFormat(LANG).format(actions.map((a) => `“${a.label}”`));
  const where = (a) => (a.when.includes("paged") ? (a.when.includes("vertical") ? "" : t("Pages mode"))
    : a.when.includes("vertical") ? t("Vertical mode") : t("Vertical mode, while it scrolls by itself"));
  return {
    own: {},      // reader_keys, with the changes still being saved
    picking: "",  // the action the next key pressed is for
    init() {
      const load = () => { if (!pending) this.own = settings.reader_keys || {}; };
      this.$watch("st", load);
      load();
      // another page: hiding a focused button doesn't always blur it (Firefox)
      for (const page of ["view", "sub"]) this.$watch(`$store.app.${page}`, () => this.stop());
    },
    destroy() { this.stop(); },
    get actions() {
      const all = ReaderKeys.all(this.own);
      return ReaderKeys.ACTIONS.map((a) => ({ ...a, keys: all[a.key], where: where(a),
        // one that comes with no key: the × on its keys does the same
        changed: a.keys.length > 0 && !ReaderKeys.isDefault(a.key, all[a.key]) }));
    },
    get changed() { return Object.keys(this.own).length > 0; },
    keyText: (k) => ReaderKeys.text(k),
    addButton(action) { return this.$root.querySelector(`[data-add-key="${action}"]`); },

    // waits for a key; again, Esc, Tab or the focus going elsewhere: not any more
    start(action) {
      if (this.picking === action) return this.stop();
      this.stop();
      this.addButton(action).focus();  // Safari doesn't focus a clicked button
      this.picking = action;
      onKey = (e) => this.pressed(e);
      window.addEventListener("keydown", onKey, true);
    },
    stop() {
      this.picking = "";
      window.removeEventListener("keydown", onKey, true);
    },
    pressed(e) {
      if (!this.addButton(this.picking)?.getClientRects().length) return this.stop();  // hidden: not for here
      if (e.key === "Tab" && !e.ctrlKey && !e.altKey) return;  // the focus moves on, which ends it
      const picked = e.key === "Escape" ? { cancel: true } : ReaderKeys.pick(e);
      // the browser still does what it does with one that can't be picked
      if (picked?.why) return e.repeat ? undefined : toast(picked.why, 5000, "error");
      e.preventDefault();
      e.stopImmediatePropagation();
      if (!picked || e.repeat) return;  // only Shift so far, or the Enter that started this still held
      // Firefox clicks a focused button when Space is let go, whatever happened to the press. Until this key is
      // let go, as with Shift+Space the Shift may be first
      const letGo = (up) => {
        if (up.code !== e.code) return;
        up.preventDefault();
        window.removeEventListener("keyup", letGo, true);
      };
      window.addEventListener("keyup", letGo, true);
      const action = this.picking;
      this.stop();
      if (picked.key) this.add(action, picked.key);
    },

    async add(action, key) {
      const shown = ReaderKeys.text(key), all = ReaderKeys.all(this.own);
      const label = ReaderKeys.ACTIONS.find((a) => a.key === action).label;
      if (all[action].includes(key)) return toast(t("{key} already does this", { key: shown }));
      const users = ReaderKeys.usedBy(key, action, this.own);
      if (users.length && !await kit.confirm({ title: t("Move {key} here?", { key: shown }), confirm: t("Move"),
        text: t("{key} is the key for {actions}. Use it for “{action}” instead?", { key: shown, actions: names(users), action: label }) })) return;
      this.save({ ...this.without([key], users), [action]: [...all[action], key] });
    },
    // the person's keys with these taken from these actions
    without(keys, actions) {
      const all = ReaderKeys.all(this.own);
      return { ...this.own, ...Object.fromEntries(actions.map((a) => [a.key, all[a.key].filter((k) => !keys.includes(k))])) };
    },
    remove(action, key) {
      this.addButton(action).focus();  // the button pressed goes away with its key
      this.save({ ...this.own, [action]: ReaderKeys.all(this.own)[action].filter((k) => k !== key) });
    },
    async reset(action) {
      const { keys, label } = ReaderKeys.ACTIONS.find((a) => a.key === action);
      const users = ReaderKeys.ACTIONS.filter((a) => keys.some((k) => ReaderKeys.usedBy(k, action, this.own).includes(a)));
      if (users.length && !await kit.confirm({ title: t("Use the default for “{action}”?", { action: label }), confirm: t("Use the default"),
        text: t("Its keys ({keys}) are taken from {actions}.", { keys: keys.map(ReaderKeys.text).join(", "), actions: names(users) }) })) return;
      const next = this.without(keys, users);
      delete next[action];
      this.addButton(action).focus();  // the button pressed goes away
      this.save(next);
    },
    async resetAll() {
      if (await kit.confirm({ title: t("Use the default keys?"), confirm: t("Use the defaults"),
        text: t("Every shortcut goes back to the keys it came with.") })) this.save({});
    },

    save(own) {
      this.own = ReaderKeys.tidy(own);
      const reader_keys = this.own;
      pending++;
      saving = saving.then(async () => {
        let error = null;
        try { await api("/api/settings", { method: "PUT", body: { reader_keys } }); } catch (e) { error = e; }
        await loadSettings().catch(() => {});
        if (!--pending) this.own = settings.reader_keys || {};
        this.st.reader_keys = JSON.stringify(settings.reader_keys);  // the hints that name a key
        if (error) toast(error.message, 6000, "error");
        else toast(t("Saved"));
      });
      return saving;
    },
  };
}

/* The server's name, logo and favicon (GET /api/branding) in the open page. The icon's <link>s are replaced, not
   changed: browsers look for a new icon when a link is added, not all of them when its address changes. */
function showBrand(brand) {
  Alpine.store("app").brand = brand;
  for (const [rel, href, type] of [["icon", brand.icon_url, brand.icon_type], ["apple-touch-icon", brand.touch_icon_url]]) {
    const old = document.querySelector(`link[rel="${rel}"]`);
    if (old?.getAttribute("href") === href) continue;
    const link = Object.assign(document.createElement("link"), { rel, href });
    if (type) link.type = type;
    old?.remove();
    document.head.append(link);
  }
}

/* Settings → Display → Name and logo (#603): the whole server's, for admins only. What's saved is
   $store.app.brand; only the name being typed is here. */
function brandSettings() {
  let saving = Promise.resolve();  // one change after the other, so the last answer is the newest
  return {
    name: "",
    busy: "",  // the picture being uploaded: "logo" | "icon"
    init() { this.name = this.brand.name; },
    get brand() { return this.$store.app.brand; },
    // whether it was saved
    send(path, options) {
      saving = saving.then(async () => {
        try {
          showBrand(await api(`/api/branding${path}`, options));
          toast(t("Saved"));
          return true;
        } catch (e) {
          toast(e.message, 7000, "error");
          return false;
        }
      });
      return saving;
    },
    put(body) { return this.send("", { method: "PUT", body }); },
    // null: MangaVibe again; "" is a name too: none, only the logo. The field shows what was saved, unless it
    // wasn't, or something else was typed meanwhile
    async saveName(name) {
      const typed = this.name;
      if (await this.put({ name }) && this.name === typed) this.name = this.brand.name;
    },
    pickIcon(icon) {
      if (icon === "own" && !this.brand.own) return this.$refs.iconFile.click();  // nothing to show yet: ask for it
      if (icon !== this.brand.icon) this.put({ icon });
    },
    async upload(kind, ev) {
      const file = ev.target.files[0];
      ev.target.value = "";  // picking the same file again is a change too
      if (!file) return;
      if (file.size > 10 * 1024 * 1024) return toast(t("The image is larger than 10 MB"), 7000, "error");
      const body = new FormData();
      body.append("file", file);
      this.busy = kind;
      await this.send(`/${kind}`, { method: "POST", body });
      this.busy = "";
    },
    removeLogo() { this.send("/logo", { method: "DELETE" }); },
  };
}

/* Settings → Display → Series cards (#607): two made-up series for the sample cards, which are the card view itself.
   Between them they have everything there's a switch for. The covers are the Bookshelf preview's. */
function cardSamples() {
  const sample = (n, values) => ({ id: -n, poster: Bookcase.volumeCover(n).url, favorite: false, incomplete: false,
    publication_status: "FINISHED", match_status: "auto", latest: null, updated_at: null, ...values });
  return {
    selecting: false,  // the card view asks
    samples: [
      sample(4, { title: "Kitsune Cafe", reading_status: "reading", book_count: 12, unread_count: 7, progress: 0.417,
        favorite: true, author: "Hana Mori", start_year: 2019, average_score: 84 }),
      sample(2, { title: "Kitsune Cafe: After Hours", reading_status: "completed", book_count: 5, unread_count: 0,
        progress: 1, incomplete: true, author: "Hana Mori", start_year: 2023, average_score: 78 }),
    ],
  };
}

/* Settings → Display → Bookshelf (#351): how the Shelf view stands its books, each person's own
   (shelf_turn, shelf_height, shelf_overlap, shelf_eye, shelf_wood, shelf_ribbon). Closed, the row shows a summary;
   open, a one-row bookcase of sample books (js/bookcase.js, nothing from the library) and the controls.
   Everything shows live, nothing is stored until Save; Undo changes goes back to what's saved, Defaults
   to the app's look. Closing the row keeps the changes. Inside Settings' component (st). */
function bookshelfSetting() {
  let paintTimer = 0;
  const same = (a, b) => Object.keys(Bookcase.DEFAULTS).every((k) => a[k] === b[k]);
  return {
    open: false,
    built: false,      // the sample books are made the first time the row opens
    saved: Bookcase.look(settings),
    draft: Bookcase.look(settings),
    justSaved: false,
    saving: false,
    narrow: matchMedia("(max-width: 560px)").matches,
    width: 0,          // the preview's, once it shows
    woodTex: {},       // the painted wood's pictures, by Bookcase.woodKey(), once they're ready
    out: null,         // the sample book a tap pulled out
    pointer: "mouse",
    limits: Bookcase.LIMITS,
    woods: Bookcase.woodNames(),
    ribbons: Bookcase.ribbonNames(),
    thumbs: [352, 24, 205, 158, 276, 44],  // the summary's tiny books: the sample covers' colours
    sampleTitle: "Kitsune Cafe",  // the made-up series on the sample spines (a name: not translated)
    init() {
      // the settings as Settings loaded them (st), unless the person is in the middle of changing them
      this.$watch("st", () => {
        const now = Bookcase.look(settings);
        if (same(this.draft, this.saved)) this.draft = { ...now };
        this.saved = now;
      });
      const mq = matchMedia("(max-width: 560px)");
      mq.addEventListener("change", (e) => { this.narrow = e.matches; });
    },
    toggle() {
      this.open = !this.open;
      if (this.open) this.built = true;
    },
    get dirty() { return !same(this.draft, this.saved); },
    get isDefault() { return same(this.draft, Bookcase.DEFAULTS); },
    turnName(a) {
      return a === 0 ? t("covers out") : a === 90 ? t("spines out") : a < 45 ? t("covers leaning") : t("spines turned");
    },
    heightName(h) {
      return { [Bookcase.MARKS.small]: t("Small"), [Bookcase.MARKS.medium]: t("Medium"), [Bookcase.MARKS.large]: t("Large") }[h] || "";
    },
    woodName(k) { return (this.woods.find((w) => w[0] === k) || this.woods[0])[1]; },
    get summary() {
      const s = this.saved;
      const text = t("Turn {deg}° ({name}) · {px} px · {wood}", { deg: fmtNum(s.turn), name: this.turnName(s.turn),
        px: fmtNum(s.height), wood: this.woodName(s.wood) });
      return this.dirty ? t("{summary} · edited", { summary: text }) : text;
    },
    get turnText() { return `${fmtNum(this.draft.turn)}° · ${this.turnName(this.draft.turn)}`; },
    get heightText() {
      const name = this.heightName(this.draft.height);
      return t("{n} px", { n: fmtNum(this.draft.height) }) + (name ? ` · ${name}` : "");
    },
    get noCovers() { return this.draft.turn >= 85; },  // overlap only matters while covers show
    get state() {
      return this.dirty ? t("Unsaved changes") : this.justSaved ? t("Saved") : t("Matches what’s saved");
    },
    // a mark under a slider: where it sits along it, 0-1
    at(k, v) { const [lo, hi] = this.limits[k]; return (v - lo) / (hi - lo); },
    set(k, v) { this.draft[k] = v; this.justSaved = false; },

    // the preview bookcase: the same sizes and custom properties as the Shelf view. The wood for a new
    // height is painted once the slider rests (it's cached per wood and size, the Shelf view's too);
    // until then the plain boards show
    get sizes() { return Bookcase.sizes(this.draft.height, this.narrow, this.width); },
    get caseStyle() {
      const z = this.sizes, key = Bookcase.woodKey(this.draft.wood, z), tex = this.woodTex[key];
      if (!tex && this.open) {
        clearTimeout(paintTimer);
        const wood = this.draft.wood;
        paintTimer = setTimeout(() => Bookcase.woodTextures(wood, z).then((pics) => { this.woodTex[key] = pics; }), 250);
      }
      return Bookcase.caseStyle(this.draft, z, tex);
    },
    // only the books that fit, so none is cut off
    get books() { return this.built && this.width ? Bookcase.samplesIn(this.width, this.sizes, this.draft) : []; },
    bookStyle(b) {
      const z = this.sizes, d = Bookcase.thickness(b.pages, z, b.own ? b.ratio : 0);
      return `--d:${d};--fs:${Bookcase.titleSize(d, z.s)}px;--img:url("${b.img}");--cover:url("${b.cover}");` +
        `--sheets:${Bookcase.sheets(b.n)};--c:${b.c};--c2:${b.c2};--ink2:#fbf6ef;--cc:${b.cc}`;
    },
    // on touch the first tap pulls a book out (as hovering does), the next puts it back
    tap(b, e) {
      if (this.pointer === "mouse" || e.detail === 0) return;
      this.out = this.out === b.n ? null : b.n;
    },

    async save() {
      const body = Object.fromEntries(Object.entries(Bookcase.KEYS).map(([k, key]) => [key, this.draft[k]]));
      this.saving = true;
      try {
        await api("/api/settings", { method: "PUT", body });
        await loadSettings();
        this.saved = Bookcase.look(settings);
        this.draft = { ...this.saved };
        this.justSaved = true;
        toast(t("Saved"));
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.saving = false; }
    },
    undo() { this.draft = { ...this.saved }; this.justSaved = false; },
    defaults() { this.draft = { ...Bookcase.DEFAULTS }; this.justSaved = false; },
  };
}

/* The picture of a screenshot slider (settings/shots.html, #573). A picture loads out of sight and is put in
   the page with its outline and caption only once it's there, so they never show over another picture or an
   empty frame. Until then the one before stays, for a moment only: a picture the browser already has comes
   without the loader flashing. The ones next to it are loaded ahead. */
function shotView() {
  const WAIT = 150;        // ms before the loader shows
  const pics = new Map();  // src -> a Promise of its <img>, loaded
  let now = "", failed = false, timer = 0;
  const picture = (src) => {
    if (!pics.has(src)) {
      pics.set(src, new Promise((done, fail) => {
        const img = new Image();
        img.decoding = "sync";  // painted together with its outline, not a frame later
        img.onload = () => done(img);
        img.onerror = () => { pics.delete(src); fail(new Error(src)); };  // asked again the next time
        img.src = src;
      }));
    }
    return pics.get(src);
  };
  return {
    shot: null,     // the screenshot whose picture is in the frame
    // "ready", "loading" (the loader), "failed", or waiting, too short for a loader yet: "" (no picture in
    // the frame) or "hidden" (one that mustn't show)
    shotState: "",
    async showShot(list, i) {
      const s = list[i];
      if (!s) return;
      if (s.src === now) {  // the same picture; its outline or caption may be new
        pics.get(now)?.then((img) => {
          if (s.src !== now || !img.isConnected) return;
          img.alt = s.caption || t("Screenshot");
          this.shot = s;
        }, () => {});
        return;
      }
      now = s.src;
      const holder = this.$root.querySelector(".shot-pic"), old = holder.querySelector("img");
      for (const src of [...pics.keys()]) if (!list.some((x) => x.src === src)) pics.delete(src);
      // another plugin's picture goes at once; this one's keeps the frame's size while the next one loads
      if (old && !list.some((x) => new URL(x.src, location.href).href === old.src)) {
        old.remove();
        this.shot = null;
        this.shotState = "";
      } else if (failed) this.shotState = "hidden";  // the one from before the failed picture doesn't come back
      failed = false;
      clearTimeout(timer);
      timer = setTimeout(() => { this.shotState = "loading"; }, WAIT);
      try {
        const img = await picture(s.src);
        if (s.src !== now) return;  // on another one by now
        img.alt = s.caption || t("Screenshot");
        holder.querySelector("img")?.remove();
        holder.prepend(img);
        this.shot = s;
        this.shotState = "ready";
        clearTimeout(timer);
      } catch {
        if (s.src !== now) return;
        clearTimeout(timer);
        now = "";  // opened again, it's tried again
        failed = true;
        this.shotState = "failed";
        return;
      }
      for (const n of [i + 1, i - 1]) picture(list[(n + list.length) % list.length].src).catch(() => {});
    },
  };
}

/* The theme and the look (#604) are shown at once and saved one after the other (settingsView's changeLook()).
   saved: what the server has. Not in Alpine's data: a Promise can't be proxied. */
const LOOK_KEYS = ["theme", "look", "accent_color", "corners", "ui_font"];
const lookNow = () => Object.fromEntries(LOOK_KEYS.map((k) => [k, settings[k]]));
const lookSaving = { queue: Promise.resolve(), pending: 0, failed: false, saved: {} };

function settingsView() {
  let providerSaving = Promise.resolve();  // the sources' order saves, one after the other (moveProvider)
  let providerPending = 0;  // how many of them haven't answered yet
  let autoSaving = Promise.resolve(), autoPending = 0;  // the automatic backups' saves, likewise (saveAutoBackup)
  let cronTimer = null, cronSeq = 0;  // the automatic backups' cron expression, read as it's typed (readCron)
  const adminLoader = pageLoader({ loading: "adminLoading", failed: "adminError" });  // js/loader.js
  return {
    // everything for an admin; for others (accounts) only their own pages (Reader...), not the app's
    get nav() {
      const app = this.$store.app;
      return app.admin ? app.settingsNav : app.settingsNav.filter((x) => x[4] || PERSONAL_PAGES.has(x[0]));
    },
    get attNav() { return this.$store.app.admin ? ATT_TABS : []; },
    // the pages and, with any lists, Needs attention: one page in Library, its lists as tabs (issue #435)
    get pages() {
      const pages = this.attNav.length ? [...this.nav, ["attention", t("Needs attention"), "alert", "", false, settingsCategory("library")]] : this.nav;
      return [...this.outside, ...pages];  // in a category: the pages you use first, then its settings
    },
    // plugins' own pages (#/p/<key>, Plugin API 66) listed in a category: rows that open them, so they can be
    // found on phones too (#434), by name. Everyone's; a Settings page with the same key wins
    get outside() {
      const own = new Set(this.$store.app.settingsNav.map(([k]) => k));
      return this.$store.app.pages.filter((p) => p.category && !own.has(p.key))
        .sort((a, b) => a.label.localeCompare(b.label, LANG))
        .map((p) => [p.key, p.label, p.icon, p.plugin, true, settingsCategory(p.category), true]);
    },
    // where a row of the overview goes: its Settings page, or a plugin's own page
    pageHref(k) { return this.outside.some(([key]) => key === k) ? `#/p/${k}` : `#/settings/${k}`; },
    rows: SETTING_ROWS,  // the plain dropdown settings of each page
    // Display: all of it for an admin, only the personal rows for others (a card whose first row they don't
    // see keeps its title: it goes to the first one they do)
    get displayRows() {
      if (this.$store.app.admin) return SETTING_ROWS.display;
      let group = "";
      return SETTING_ROWS.display.flatMap((r) => {
        group = r.group || group;
        if (!r.personal) return [];
        const row = group && !r.group ? { ...r, group } : r;
        group = "";
        return [row];
      });
    },
    // the rows in cards: a row with a group starts a card with that title (setting_groups in ui/macros.html)
    groupRows(rows) {
      const groups = [];
      for (const r of rows) {
        if (r.group || !groups.length) groups.push({ title: r.group || "", rows: [] });
        groups.at(-1).rows.push(r);
      }
      return groups;
    },
    // the open section; "overview" for #/settings and #/settings/category-<key> (the cards, issue #436)
    get section() {
      const s = this.$store.app.sub || "";
      return !s || s.startsWith("category-") ? "overview" : s.startsWith("plugin-") ? "plugin" : s;
    },
    // ---- the overview: a card for each category with its sections; breadcrumbs on a section's page ----
    // the categories this person has something in, each { key, label, icon, description, pages }
    get categories() {
      return SETTINGS_CATEGORIES.map((c) => ({ ...c, pages: this.pages.filter((x) => x[5] === c.key) }))
        .filter((c) => c.pages.length);
    },
    // what needs a look on a section (the red count next to it): Plugins' updates and failures, the rows of
    // the Needs attention lists that are problems (alert)
    pageAlerts(k) {
      return k === "plugins" ? this.pluginLook
        : k === "attention" ? this.attNav.filter((a) => a[3]).reduce((n, [key]) => n + this.attCount(key), 0) : 0;
    },
    // the rows of all the Needs attention lists (its count on the overview)
    get attTotal() { return this.attNav.reduce((n, [k]) => n + this.attCount(k), 0); },
    // and on a category's heading: its sections'
    categoryAlerts(c) { return c.pages.reduce((n, [k]) => n + this.pageAlerts(k), 0); },
    // the open section's category and its own entry: [key, label, icon] (a plugin's page: its name). Only
    // what this person may see: an admin's page opened by someone else has none (Settings is the only crumb)
    get here() {
      const s = this.section;
      if (s === "plugin") {
        return this.nav.some(([k]) => k === "plugins")
          ? { cat: "plugins", page: ["plugin", this.plugin?.name || t("Plugin"), "blocks"] } : null;
      }
      const n = this.pages.find(([k]) => k === s);
      return n ? { cat: n[5], page: n } : null;
    },
    // the breadcrumbs: Settings › its category › the page; a plugin's page: Settings › Plugins › its name.
    // Each { label, href } (no href: this page). A category crumb only when its card is on the overview
    get crumbs() {
      const here = this.here;
      if (!here) return [{ label: t("Settings"), href: "#/settings" }];  // a page that isn't there (for them)
      const cat = this.categories.find((c) => c.key === here.cat);
      const out = [{ label: t("Settings"), href: "#/settings" }];
      if (this.section === "plugin") out.push({ label: t("Plugins"), href: "#/settings/plugins" });
      else if (cat) out.push({ label: cat.label, href: `#/settings/category-${cat.key}` });
      out.push({ label: here.page[1] });
      return out;
    },
    // the other sections in the open one's category, for the last crumb's menu: [href, label, icon]
    get neighbours() {
      const here = this.here;
      if (this.section === "plugin") return [];  // a plugin's page: Plugins' other pages aren't its neighbours
      const c = here && this.categories.find((x) => x.key === here.cat);
      if (!c) return [];
      // Settings' own pages: a plugin's page of its own isn't a step inside Settings
      return c.pages.filter((x) => !x[6]).map(([k, label, icon]) => [`#/settings/${k}`, label, icon, k]);
    },
    // #/settings/category-<key>: the overview, scrolled to that category's card
    showCategory() {
      const s = this.$store.app.sub || "";
      if (this.$store.app.view !== "settings" || !s.startsWith("category-")) return;
      // after the route's own scroll to the top (it runs on the next frame too)
      this.$nextTick(() => requestAnimationFrame(() => requestAnimationFrame(() =>
        document.getElementById(`settings-cat-${s.slice(9)}`)?.scrollIntoView({ block: "start" }))));
    },
    // the plugin whose page is open (#/settings/plugin-<id>)
    get plugin() {
      const s = this.$store.app.sub || "";
      return s.startsWith("plugin-") ? this.plugins.find((p) => p.id === s.slice(7)) || null : null;
    },
    // ---- Settings → Plugins: grouped by category, with a search and All / Added / Built in ----
    // tab: Your plugins ("installed") or Get more ("get"); scope: All, Added or Built in. Both are kept per
    // browser, the searches (q: your plugins, qGet: the sources') aren't
    pf: { tab: "installed", scope: "all", q: "", qGet: "", ...loadPluginView() },
    pluginSetupOpen: false,  // the Sources & setup dialog
    pluginCats: {},  // category key -> label, in order (GET /api/plugins)
    // the GitHub token for private plugin repos: where it comes from ("settings", "env", ""), never
    // the token itself; ghToken is only what's being typed
    ghTokenFrom: "", ghToken: "",
    savePluginView() {
      const { tab, scope } = this.pf;
      try { localStorage.setItem(PLUGIN_VIEW_KEY, JSON.stringify({ tab, scope })); } catch {}
    },
    setPluginFilter(key, value) {
      this.pf[key] = value;
      if (key === "scope") this.pf.q = "";
      this.savePluginView();
    },
    // Get more: how many of the sources' plugins aren't installed yet
    get availNew() { return this.avail.plugins.filter((a) => !a.installed).length; },
    catLabel(c) { return t(this.pluginCats[c] || c); },  // the labels are marked N_() on the server
    catIcon(c) { return PLUGIN_CAT_ICONS[c] || "blocks"; },
    hasUpdate(p) { return !!(p.update.available && !p.update.skipped); },
    get pluginUpdates() { return this.plugins.filter((p) => this.hasUpdate(p)).length; },
    get pluginErrorCount() { return Object.keys(this.pluginErrors).length; },
    // what needs a look on the Plugins page (the count on Plugins in the Settings menu)
    get pluginLook() { return this.pluginUpdates + this.pluginErrorCount + this.pluginsMoved.length; },
    // what Your plugins shows, worked out in one pass by an x-effect whenever the plugins or the filters
    // change (not again for every binding that reads it): the groups by category, each { cat, rows },
    // and how many plugins All, Added and Built in have
    pview: { groups: [], counts: { all: 0, added: 0, builtin: 0 } },
    computePluginView() {
      const { scope } = this.pf;
      const q = this.pf.q.trim().toLowerCase();
      const matches = (p) => `${p.name} ${p.description} ${p.id} ${this.catLabel(p.category)}`.toLowerCase().includes(q);
      // a search looks through every plugin, whatever All / Added / Built in says
      const shown = (p) => (q ? matches(p) : scope === "all" || (scope === "builtin") === p.builtin);
      // plugins that do the same exclusive job (Navigation: the top bar or the sidebar) are one row of the
      // list instead, named after the job, that opens to pick one of them. It's listed when one of them
      // is shown, always with all of them (so the others can be picked from any view). A plugin doing two
      // such jobs is in both rows
      const rows = [], grouped = new Set();
      for (const job of this.pluginJobs) {
        if (!job.exclusive || job.plugins.length < 2) continue;
        job.plugins.forEach((id) => grouped.add(id));
        const members = this.plugins.filter((p) => job.plugins.includes(p.id)).sort((a, b) => a.name.localeCompare(b.name));
        if (!members.length || !(members.some(shown) || (q && t(job.label).toLowerCase().includes(q)))) continue;
        const current = members.find((p) => p.enabled && !p.blocked) || null;
        rows.push({ choice: true, id: `job:${job.key}`, name: t(job.label), job, members, current,
                    category: (current || members[0]).category, builtin: members.every((p) => p.builtin),
                    update: members.some((p) => this.hasUpdate(p)) });
      }
      rows.push(...this.plugins.filter((p) => !grouped.has(p.id) && shown(p)));
      // in each category: the pick-one rows, then the plugins you added, then the built-in ones
      const rank = (r) => (r.choice ? 0 : r.builtin ? 2 : 1);
      rows.sort((a, b) => (rank(a) - rank(b)) || a.name.localeCompare(b.name));
      // a plugin is listed under its main category; the server's order, any other category after them
      const cats = [...new Set([...Object.keys(this.pluginCats), ...rows.map((r) => r.category)])];
      const groups = cats.map((cat) => ({ cat, rows: rows.filter((r) => r.category === cat) })).filter((g) => g.rows.length);
      const added = this.plugins.filter((p) => !p.builtin).length;
      return { groups, counts: { all: this.plugins.length, added, builtin: this.plugins.length - added } };
    },
    // the updates of every plugin that has one, one after the other, once the owner said yes
    async installAllPluginUpdates() {
      const list = this.plugins.filter((p) => this.hasUpdate(p));
      if (!list.length || !await kit.confirm({
        title: tn("Install {n} update?", "Install {n} updates?", list.length), confirm: t("Update all"),
        text: list.map((p) => `${p.name} ${p.update.latest}`).join("\n") })) return;
      for (const p of list) await this.putInPluginVersion(p, "install", null, p.update.latest);
    },
    openPlugin(p) { location.hash = `#/settings/plugin-${p.id}`; },
    go(sec) { location.hash = `#/settings/${sec}`; },
    // Settings → Android app
    appServer: androidApp?.server() || "",
    appVersion: androidApp?.version() || "",
    apkUrl,
    openAndroidApp,
    changeServer() { androidApp?.changeServer(); },
    attCount,
    st: {}, libs: [], plugins: [], providers: [], pluginErrors: {}, pluginsMoved: [], pluginJobs: [], pageJobs: [],
    adminLoaded: false,  // the folders, plugins and sources came once (until then their pages say "Loading…")
    adminLoading: false,
    adminError: "",      // why they couldn't be loaded the last time (their pages say so, with Try again)
    get safe() { return Alpine.store("app").safe; },
    scan: {}, scanText: "", scanTimer: null, metaText: "", timers: [],
    metaWorking: false, metaTimer: null, searchingAgain: false, stoppingMeta: false,  // pollMeta(), searchAgain(), stopMeta()
    searchWith: "",  // the source searchAgain() searches ("": all of them, in their order)
    // the ones to pick from: with a library picked, that library's, in its order (#650)
    get searchSources() {
      const all = this.providers.filter((p) => p.enabled);
      const library = this.searchLibraries.find((l) => String(l.id) === this.searchIn);
      if (!library) return all;
      const own = library.metadata_sources;
      return Alpine.store("libraries").sourcesInOrder(library, all.filter((p) => !own || own.includes(p.id)));
    },
    searchIn: "",    // ...and the library's id ("": all of them)
    // the libraries to pick from (the libraries plugin's); [] when there's nothing to pick
    get searchLibraries() {
      const list = Alpine.store("libraries")?.list || [];
      return list.length > 1 ? list.filter((l) => !l.locked) : [];
    },
    init() {
      this.$watch("$store.app.view", (v) => (v === "settings" ? this.load() : this.stop()));
      // #/settings/category-<key>: scrolled to that category's card
      this.$watch("$store.app.sub", () => this.showCategory());
      this.showCategory();
      window.addEventListener("libraries-changed", () => this.load());
      this.load();
    },
    async load() {
      if (this.$store.app.view !== "settings") return;
      document.title = t("Settings");
      // selects compare strings, so keep every value as text here; save() converts back
      const strings = () => Object.fromEntries(Object.entries(settings).map(([k, v]) => [k, String(v)]));
      if (!this.$store.app.admin) {  // accounts: only their own pages (Reader)
        this.st = strings();
        return emitPlugins("settings-open");
      }
      this.st = strings();
      // e.g. no connection (offline reading: the personal pages still work): the admin pages say why, with Try
      // again, instead of "Loading…" for ever (what's on screen from before stays)
      await adminLoader.load(this, (opts) => Promise.all([api("/api/libraries", opts), api("/api/plugins", opts),
        api("/api/metadata/providers", opts), emitPlugins("settings-open")]), ([libs, plug, providers]) => {
        Object.assign(this, { libs, providers, adminLoaded: true });
        this.setPlugins(plug);
        if (!this.avail.loaded) this.loadAvailable();  // asks the sources: not waited for
        this.stop();
        this.pollScan();
        this.pollMeta();
        this.pollPluginStatus();
      });
    },
    stop() { this.timers.forEach(clearTimeout); this.timers = []; clearTimeout(this.statusTimer); },
    // the plugins' status lines (e.g. "Queue: 12 pages") stay live while a plugins page is open: asked
    // every 3 s, every 15 s after a minute without a change. Only the status lines (GET /api/plugins/status,
    // not the whole list: #533), so a setting being typed isn't touched.
    statusTimer: null, statusSame: 0,
    async pollPluginStatus() {
      const app = this.$store.app;
      if (app.view !== "settings") return;
      if (!document.hidden && (this.section === "plugins" || this.section === "plugin")) {
        const r = await api("/api/plugins/status").catch(() => null);
        if (app.view !== "settings") return;
        let changed = false;
        for (const [id, status] of Object.entries(r?.status || {})) {
          const p = this.plugins.find((x) => x.id === id);
          if (p && p.status !== status) { p.status = status; changed = true; }
        }
        this.statusSame = changed ? 0 : this.statusSame + 1;
      }
      clearTimeout(this.statusTimer);
      this.statusTimer = setTimeout(() => this.pollPluginStatus(), this.statusSame >= 20 ? 15000 : 3000);
    },
    async save(key) {
      const picked = this.st[key];
      let v = picked;
      if (v === "true" || v === "false") v = v === "true";
      else if (typeof v === "string" && /^\d+(\.\d+)?$/.test(v)) v = +v;  // e.g. 0.5 seconds
      if (LOOK_KEYS.includes(key)) return this.setLook({ [key]: v });
      try {
        await api("/api/settings", { method: "PUT", body: { [key]: v } });
      } catch (e) {
        // not saved: say why and show what is, unless something else was picked meanwhile
        if (this.st[key] === picked) this.st[key] = String(settings[key]);
        toast(e.message, 6000, "error");
        return;
      }
      // the page is drawn in its language on the server: draw it again, staying where we are
      if (key === "language") { location.reload(); return; }
      await loadSettings();
      toast(t("Saved"));
    },
    /* ---- the look (#604): shown at once, then saved; when that fails it goes back to what's saved ---- */
    get ownAccent() {
      const v = this.st.accent_color;
      return !!v && !SETTING_ROWS.display.find((r) => r.key === "accent_color").options.some(([x]) => x === v);
    },
    // a look made for one theme brings that theme along, unless the theme follows the device
    withTheme(values) {
      const theme = MVLook.HOME[values.look];
      return theme && settings.theme !== "auto" && settings.theme !== theme ? { ...values, theme } : values;
    },
    pickLook(look) { return this.setLook(this.withTheme({ look })); },
    showLook(values) {
      Object.assign(settings, values);
      for (const [k, v] of Object.entries(values)) this.st[k] = String(v);
      setTheme(settings.theme);
    },
    /* The colour of one's own, in the browser's picker. It starts at the accent in use; while it's open a colour
       is shown, not saved. Closing it with the colour it started at, or cancelling, is no pick: what's picked
       shows again. Browsers say a cancel in their own ways, so the field getting or losing the focus does it
       too: after a real pick that changes nothing, since the pick is in the settings by then. */
    accentFrom: "",
    startAccent(field) {
      const v = settings.accent_color, shown = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim();
      field.value = this.accentFrom = [v, shown, "#ff7a45"].find((c) => /^#[0-9a-f]{6}$/i.test(c)).toLowerCase();
    },
    previewAccent(accent_color) {
      if (accent_color === this.accentFrom) this.endAccent();
      else MVLook.apply({ ...settings, accent_color });
    },
    endAccent() { MVLook.apply(settings); },
    pickAccent(accent_color) {
      if (accent_color === this.accentFrom) this.endAccent();
      else this.setLook({ accent_color });
    },
    /* One change of the look: its values show at once and `send` saves it, one after the other. When the last one
       is through, what shows is what the server has: a change that failed is gone, the ones after it aren't.
       Whether it was saved, and nothing before it in this row failed. */
    changeLook(send, values = {}) {
      if (!lookSaving.pending++) Object.assign(lookSaving, { saved: lookNow(), failed: false });
      if (Object.keys(values).length) this.showLook(values);
      const turn = lookSaving.queue.then(async () => {
        try {
          const now = await send();
          for (const k of LOOK_KEYS) if (k in now) lookSaving.saved[k] = now[k];
        } catch (e) {
          lookSaving.failed = true;
          toast(e.message, 6000, "error");
        }
        lookSaving.pending--;
        const { saved, pending, failed } = lookSaving;
        if (!pending && LOOK_KEYS.some((k) => settings[k] !== saved[k])) this.showLook(saved);
        return !failed;
      });
      lookSaving.queue = turn;
      return turn;
    },
    async setLook(values) {
      const saved = await this.changeLook(() => api("/api/settings", { method: "PUT", body: values }).then(() => values), values);
      if (saved && !lookSaving.pending) toast(t("Saved"));
    },
    async importLook(ev) {
      const file = ev.target.files[0];
      ev.target.value = "";  // picking the same file again is a change too
      if (!file) return;
      let look = null;
      try { if (file.size < 10000) look = JSON.parse(await file.text()); } catch { /* not JSON: said below */ }
      if (!look || typeof look !== "object" || Array.isArray(look)) {
        return toast(t("This file isn't a look saved from MangaVibe"), 6000, "error");
      }
      // the server checks every value
      if (!await this.changeLook(() => api("/api/look", { method: "PUT", body: look }))) return;
      const more = this.withTheme({ look: settings.look });
      if (more.theme) await this.setLook(more);
      else toast(t("Saved"));
    },
    async resetLook() {
      if (await this.changeLook(() => api("/api/look", { method: "DELETE" }))) toast(t("The default look is back"));
    },
    async rescan(lib) {
      const r = await api(lib ? `/api/libraries/${lib.id}/scan` : "/api/scan", { method: "POST" })
        .catch((e) => { toast(e.message, 6000); return null; });
      if (!r) return;
      if (!r.started) toast(t("A scan is already running. Try again when it has finished."), 5000);
      this.pollScan();
    },
    // progress for one folder's row while that folder is being scanned, or waits for another scan
    libScanText(l) {
      const st = this.scan;
      if (!st.running || st.scanning_id !== l.id) {
        return st.waiting_ids?.includes(l.id) ? t("Waiting for another scan to finish…") : "";
      }
      return st.library_id != null ? t("Scanning {done}/{total}…", { done: st.done, total: st.total }) : t("Scanning…");
    },
    async setLibraryHostPath(l, v) {
      v = v.trim();
      if (v === (l.host_path || "")) return;
      try {
        await api(`/api/libraries/${l.id}`, { method: "PATCH", body: { host_path: v } });
        l.host_path = v || null;
        toast(v ? t("Saved") : t("Cleared: the series page shows the path inside Docker"));
      } catch (e) { toast(e.message, 6000, "error"); }
    },
    // each file directly in the folder is a series (#628): the server scans the folder, which adds or hides them
    async setLibraryRootFiles(l, on) {
      try {
        const r = await api(`/api/libraries/${l.id}`, { method: "PATCH", body: { root_files: on } });
        l.root_files = on;
        toast(!r.available ? t("Saved. The folder isn't there now: this takes effect at the next scan once it's back.")
          : on ? t("Saved. Scanning…")
            : t("Saved. The series made from files are hidden, and their progress is kept for 30 days."), 6000);
        this.scan = { ...this.scan, waiting: true };  // a quick scan may be over at the first look
        this.pollScan();
        return true;
      } catch (e) { toast(e.message, 6000, "error"); return false; }
    },
    async removeLibrary(l) {
      if (!await kit.confirm({ title: t("Remove this folder?"), danger: true, confirm: t("Remove folder"),
          text: t("Remove “{name}” ({path}) from MangaVibe?", { name: l.name, path: l.root_path }) + "\n\n"
            + tn("Your files are not touched. Its {n} series and their reading progress are removed from the app.",
                 "Your files are not touched. Its {n} series and their reading progress are removed from the app.", l.series) })) return;
      try { await api(`/api/libraries/${l.id}`, { method: "DELETE" }); }
      catch (e) { return toast(e.message, 6000, "error"); }  // e.g. its library is locked
      toast(t("Folder removed"));
      await emitPlugins("folders-changed");  // e.g. its library goes too when nothing else is in it
      this.load();
    },
    checking: false,
    get upd() { return this.$store.app.update; },
    get downloadText() { return downloadFor(this.upd?.install); },
    versionText(v) {
      const win = isDesktop(this.upd?.install);  // a desktop app: its code came with the installer
      if (!v?.sha) return win ? t("Built-in version (from the installer)") : t("Built-in version (from the Docker image)");
      return v.short + (v.date ? ` · ${fmtDate(v.date)}` : "") + (v.message ? ` · ${v.message}` : "")
        + (v.builtin ? " " + (win ? t("(came with the installer)") : t("(built into the image)")) : "");
    },
    get checkedText() {
      const at = this.upd?.status?.checked_at;
      return at ? t("Last checked {when}", { when: fmtDateTime(at * 1000) }) : t("Not checked yet");
    },
    refreshUpdate,  // Try again when GET /api/update failed (Settings → Updates)
    async checkUpdate() {
      this.checking = true;
      try {
        this.$store.app.update = await api("/api/update/check", { method: "POST" });
        const u = this.$store.app.update;
        if (u.status.error) toast(u.status.error, 6000, "error");
        else toast(u.available ? t("A new version is available") : t("You have the newest version"));
      } catch (e) {
        toast(e.message, 6000, "error");
        this.$store.app.update = { ...this.upd };  // not saved: the select shows the saved channel again
      } finally { this.checking = false; }
    },
    async skipUpdate() {
      this.$store.app.update = await api("/api/update/skip", { method: "POST", body: { sha: this.upd.available.sha } });
    },
    async unskipUpdate() { this.$store.app.update = await api("/api/update/skip", { method: "DELETE" }); },
    // the update channel (issue #354): the server saves it and asks GitHub again right away
    async setChannel(channel) {
      if (channel === "main" && !await kit.confirm({ title: t("Follow the development version?"),
          confirm: t("Follow main"), danger: true,
          text: t("You'll be offered the newest code on main, before it is released. It may be broken, and the database changes it makes stay: a later release has to accept them. Go back to an earlier version if something breaks.") })) {
        this.$store.app.update = { ...this.upd };  // the select shows the saved channel again
        return;
      }
      this.checking = true;
      try {
        this.$store.app.update = await api("/api/update/channel", { method: "PUT", body: { channel } });
        this.older = null;  // pre-releases are listed or not with the channel
        const u = this.$store.app.update;
        if (u.status.error) toast(u.status.error, 6000, "error");
        else toast(u.available ? t("A new version is available") : t("You have the newest version"));
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.checking = false; }
    },
    installUpdate() { installUpdate(this.upd.available.sha); },
    // ---- going back to an earlier version (GET /api/update/versions, only when asked: it asks GitHub)
    older: null, olderError: "", loadingOlder: false,
    async loadOlder() {
      this.loadingOlder = true;
      try {
        const r = await api("/api/update/versions");
        this.older = r.versions;
        this.olderError = r.error || "";
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.loadingOlder = false; }
    },
    olderText(v) {
      const kind = this.upd?.install, win = isDesktop(kind);
      const here = kind === "windows" ? t("Still on this PC, no download") : t("Still on this computer, no download");
      const where = v.builtin ? (win ? t("Came with the installer, no download") : t("Built into the Docker image, no download"))
        : v.on_disk ? (win ? here : t("Still on the server, no download")) : t("Downloaded from GitHub");
      return [v.date && fmtDate(v.date), v.message, where].filter(Boolean).join(" · ");
    },
    async goBack(v) {
      const cur = this.upd?.current?.short || t("the running version");
      if (!await kit.confirm({ title: t("Go back to an older version?"), confirm: t("Go back to {version}", { version: v.short }),
          text: t("Go back to {version}? MangaVibe restarts with it. {current} won't be offered again until a newer version is out.",
                  { version: v.short, current: cur }) })) return;
      installUpdate(v.sha, { rollback: true, label: v.short });
    },
    // ---- Settings → Backup (app/backup.py)
    // backupPrivate: { plugin id: "true" | "false" }, a plugin's private tables in the file (Plugin API 74)
    backupTokens: "false", backupPrivate: {}, exporting: false, importing: false,
    // the plugins with private tables (the activity log...), each a row on the Backup page while it runs
    privatePlugins() { return this.plugins.filter((p) => p.private && p.enabled); },
    uploaded: null,  // while an import's file goes up: 0-100; null once the server works on it
    // the server makes the file first (a spinner meanwhile: it can take a while), then the browser
    // downloads the ready file
    async exportBackup() {
      if (this.exporting || this.importing) return;
      this.exporting = true;
      try {
        const private_ = this.privatePlugins().filter((p) => this.backupPrivate[p.id] === "true").map((p) => p.id);
        const q = new URLSearchParams({ tokens: this.backupTokens, private: private_.join(",") });
        const r = await api(`/api/backup/export?${q}`, { method: "POST" });
        const a = document.createElement("a");
        a.href = `/api/backup/download/${encodeURIComponent(r.id)}`;
        a.download = r.file;
        document.body.append(a);
        a.click();
        a.remove();
        toast(t("Downloading {file}", { file: r.file }));
      } catch (err) {
        toast(err.message, 10000, "error");
      } finally {
        this.exporting = false;
      }
    },
    importText() {
      if (!this.importing) return t("Import…");
      return this.uploaded === null ? t("Importing…") : t("Uploading… {percent}%", { percent: this.uploaded });
    },
    // the file itself as the body (not a form), so the server writes it straight to the data volume;
    // XMLHttpRequest, not fetch, to show how much of it went up
    uploadBackup(file) {
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", "/api/backup/import");
        xhr.setRequestHeader("Content-Type", "application/zip");
        xhr.upload.onprogress = (e) => {
          if (e.lengthComputable) this.uploaded = Math.min(99, Math.floor((e.loaded / e.total) * 100));
        };
        xhr.upload.onload = () => { this.uploaded = null; };  // sent: the server imports it now
        xhr.onload = () => {
          let body = {};
          try { body = JSON.parse(xhr.responseText); } catch { /* not JSON: the status text says it */ }
          if (xhr.status >= 200 && xhr.status < 300) resolve(body);
          else reject(new Error(body.detail || xhr.statusText || t("The import failed")));
        };
        xhr.onerror = () => reject(new Error(t("The server couldn't be reached")));
        xhr.send(file);
      });
    },
    async importBackup(e) {
      const file = e.target.files[0];
      e.target.value = "";  // the same file can be picked again
      if (!file || this.importing || this.exporting) return;
      if (!await kit.confirm({ title: t("Import this backup?"), danger: true, confirm: t("Import"),
          text: t("Import {file}? It replaces this server's library data, reading progress, accounts and settings with the file's. The current database is copied to /data/backups first.",
                  { file: file.name }) })) return;
      this.uploaded = 0;
      this.importing = true;
      try {
        const r = await this.uploadBackup(file);
        toast(t("Imported {series} and {books}. Reloading…", { series: tn("{n} series", "{n} series", r.series),
                                                               books: tn("{n} book", "{n} books", r.books) }), 4000);
        // everything changed (and with accounts, the login may have too): start again from the top
        setTimeout(() => { location.hash = "#/"; location.reload(); }, 1500);
      } catch (err) {
        toast(err.message, 10000, "error");
        this.importing = false;
        this.uploaded = null;
      }
    },
    // ---- Settings → Backup → Automatic backups (app/auto_backup.py, #594)
    // auto: GET /api/backup/auto; autoForm: its settings as the fields hold them (text), apart from it so that
    // looking again (every 30 s while the page is open) doesn't change what's being typed
    auto: null, autoForm: {}, autoOwnDays: false, autoError: "", autoCronError: "", autoTimer: null,
    AUTO_DAYS: ["0", "7", "30", "90", "180", "365"],  // "Delete backups older than" has these; others are Custom
    async loadAutoBackup() {
      clearTimeout(this.autoTimer);
      const open = () => this.$store.app.view === "settings" && this.section === "backup" && this.$store.app.admin;
      if (!open()) return;
      if (!document.hidden || !this.auto) {
        try {
          const r = await api("/api/backup/auto");
          if (!this.auto) this.showAutoBackup(r);
          else this.auto = r;
          this.autoError = "";
        } catch (e) { this.autoError = e.message; }
      }
      clearTimeout(this.autoTimer);
      if (open()) this.autoTimer = setTimeout(() => this.loadAutoBackup(), 30000);
    },
    showAutoBackup(r) {
      this.auto = r;
      const s = r.settings;
      this.autoForm = { ...s, weekday: String(s.weekday), monthday: String(s.monthday), keep: s.keep ? String(s.keep) : "",
                        older_days: String(s.older_days) };
      this.autoOwnDays = !this.AUTO_DAYS.includes(this.autoForm.older_days);
      this.autoCronError = "";
    },
    // save some of the settings; a stricter clean-up asks first, saying how many backups it deletes
    // The saves go one after the other; only the last one's answer goes into the fields, so an earlier one doesn't
    // undo what was changed since. changes: the settings, or a function that works them out when its turn comes
    saveAutoBackup(changes) {
      autoPending++;
      autoSaving = autoSaving.then(() => this.sendAutoBackup(changes));
      return autoSaving;
    },
    async sendAutoBackup(changes) {
      let failed = null;
      try {
        const body = typeof changes === "function" ? await changes() : changes;
        const put = (n) => api(`/api/backup/auto?delete=${n}`, { method: "PUT", body });
        try { this.auto = await put(0); } catch (e) {
          const n = e.status === 409 && e.detail?.delete;
          if (!n) throw e;
          if (await kit.confirm({ title: t("Delete old backups?"), danger: true, confirm: t("Delete"),
              text: tn("With this, {n} backup is deleted now.", "With this, {n} backups are deleted now.", n) })) this.auto = await put(n);
          else failed = "";
        }
      } catch (e) { failed = e.message; }
      autoPending--;
      const cronFailed = failed && "cron" in changes;
      if (cronFailed) this.autoCronError = failed;  // what was typed stays, to be corrected
      else if (!autoPending) this.showAutoBackup(this.auto);
      if (failed === null) toast(t("Saved"));
      else if (failed && !cronFailed) toast(failed, 8000, "error");
    },
    saveAutoDays(v) {
      this.autoOwnDays = v === "custom";
      if (this.autoOwnDays) {  // a field for the number shows; nothing changes until it does
        if (this.autoForm.older_days === "0") this.autoForm.older_days = "";
        this.$nextTick(() => this.$refs.autoDays?.focus());
      } else this.saveAutoBackup({ older_days: v });
    },
    saveAutoPrivate(id, on) {
      const changed = (ids) => [...ids.filter((x) => x !== id), ...(on ? [id] : [])];
      this.autoForm.private = changed(this.autoForm.private);
      // the saved list is asked for again: only this one changes in it, whatever was saved since the page opened
      return this.saveAutoBackup(async () => ({ private: changed((await api("/api/backup/auto")).settings.private) }));
    },
    // 1: Monday, in the page's language (1 January 2024 was one)
    weekdayName: (n) => fmtDate(Date.UTC(2024, 0, n), { weekday: "long", timeZone: "UTC" }),
    // ---- the cron expression: its fields and what they mean, as it's typed (the server reads it)
    cronNames: [t("Minute"), t("Hour"), t("Day"), t("Month"), t("Weekday")],
    cronMeans: null,  // GET /api/backup/auto/cron's numbers; null while it isn't a whole expression
    readCron(text) {
      clearTimeout(cronTimer);
      const seq = ++cronSeq;
      cronTimer = setTimeout(async () => {
        const r = await api(`/api/backup/auto/cron?${new URLSearchParams({ text })}`).catch(() => null);
        if (!r || seq !== cronSeq) return;
        this.cronMeans = r.error ? null : r;
        // red only once it was tried to be saved, not while it's still being typed
        if (this.autoCronError) this.autoCronError = r.error || "";
      }, 200);
    },
    // "Weekdays at 9:00 AM", "Every day, every 15 minutes, in January and June"
    cronText({ minutes, hours, days, months, weekdays, either }) {
      const list = (xs, type = "conjunction") => new Intl.ListFormat(LANG, { type }).format(xs.map(String));
      const week = [...weekdays].sort((a, b) => (a || 7) - (b || 7));  // Monday first
      const names = (type) => list(week.map((d) => this.weekdayName(d || 7)), type);
      // with either kind of day enough, all of one kind is every day, whatever the other says
      const all = either && (days.length === 31 || week.length === 7);
      const someDays = !all && days.length < 31, someWeek = !all && week.length < 7;
      const on = someDays && someWeek
        ? (either ? t("Day {days} of the month and every {weekdays}", { days: list(days), weekdays: names() })
          : t("Day {days} of the month, if it's a {weekdays}", { days: list(days), weekdays: names("disjunction") }))
        : someDays ? t("Day {days} of the month", { days: list(days) })
          : !someWeek ? t("Every day")
            : week.join() === "1,2,3,4,5" ? t("Weekdays")
              : week.join() === "6,0" ? t("Weekends") : t("Every {weekdays}", { weekdays: names() });
      const at = (h, m) => fmtTime(Date.UTC(2024, 0, 1, h, m), { timeStyle: "short", timeZone: "UTC" });
      const n = minutes.length, step = 60 / n, count = n * hours.length;
      const even = n > 1 && minutes.every((m, i) => m === i * step);
      let when;
      if (count <= 6) when = t("{days} at {times}", { days: on, times: list(hours.flatMap((h) => minutes.map((m) => at(h, m)))) });
      else if (hours.length === 24 && n === 60) when = t("{days}, every minute", { days: on });
      else if (hours.length === 24 && even) when = t("{days}, every {n} minutes", { days: on, n: step });
      else if (hours.length === 24 && n === 1) {
        when = minutes[0] ? tn("{days}, every hour, {n} minute past", "{days}, every hour, {n} minutes past", minutes[0], { days: on })
          : t("{days}, every hour", { days: on });
      } else when = t("{days}, {n} times between {from} and {to}", { days: on, n: count, from: at(hours[0], minutes[0]), to: at(hours.at(-1), minutes.at(-1)) });
      if (months.length === 12) return when;
      const month = (m) => fmtDate(Date.UTC(2024, m - 1, 1), { month: "long", timeZone: "UTC" });
      return t("{when}, in {months}", { when, months: list(months.map(month)) });
    },
    // the server's clock, not this browser's: its local time is shown as it is
    autoDueText() {
      if (this.auto?.making) return t("A backup is being made now.");
      if (!this.auto?.due) return t("Off: no backups are made by themselves.");
      const when = fmtDateTime(this.auto.due + "Z", { dateStyle: "full", timeStyle: "short", timeZone: "UTC" });
      return t("Next backup: {when} ({zone}, the server's time)", { when, zone: this.auto.time_zone });
    },
    autoFailText() {
      const e = this.auto?.error;
      return e ? t("The backup of {when} failed: {error}", { when: fmtDateTime(e.at, { dateStyle: "medium", timeStyle: "short" }), error: e.text }) : "";
    },
    autoFileDate: (f) => fmtDateTime(f.at, { dateStyle: "medium", timeStyle: "short" }),
    autoFileUrl: (f) => `/api/backup/auto/files/${encodeURIComponent(f.name)}`,
    async deleteAutoFile(f) {
      if (!await kit.confirm({ title: t("Delete this backup?"), danger: true, confirm: t("Delete"),
          text: t("The backup of {when} is deleted from the server.", { when: this.autoFileDate(f) }) })) return;
      try {
        this.auto = await api(this.autoFileUrl(f), { method: "DELETE" });
        toast(t("Backup deleted"));
      } catch (e) {
        toast(e.message, 6000, "error");
        this.loadAutoBackup();
      }
    },
    async loadProviders() { this.providers = await api("/api/metadata/providers").catch(() => this.providers); },
    // Settings → Metadata → Sources (#502): move an enabled source up or down; the first is the main one.
    // The whole order is saved: the enabled ones take the places enabled ones had in it ("order", from
    // the server), so a disabled one keeps its place for when it's switched on again. The saves go one
    // after the other, each sending the list as it is when its turn comes (with every move made so
    // far), and the list is fetched again only after the last one: quick clicks don't undo each other
    moveProvider(i, by) {
      const j = i + by, ps = this.providers;
      if (j < 0 || !ps[j]?.enabled || !ps[i]?.enabled) return;
      const [p] = ps.splice(i, 1);
      ps.splice(j, 0, p);
      ps.filter((x) => x.enabled).forEach((x, k) => (x.role = k === 0 ? "main" : "fallback"));
      providerPending++;
      providerSaving = providerSaving.then(async () => {
        const enabled = this.providers.filter((x) => x.enabled).map((x) => x.id);
        const metadata_order = [...this.providers].sort((a, b) => a.order - b.order)
          .map((x) => (x.enabled ? enabled.shift() : x.id));
        let ok = true;
        try {
          await api("/api/settings", { method: "PUT", body: { metadata_order } });
        } catch (e) { ok = false; toast(e.message, 6000, "error"); }
        if (--providerPending > 0 && ok) return;
        await this.loadProviders();
        // the Fix match dialog's sources and the series page's "tried again" note follow the order (the series'
        // own list of them, so the one loaded before is loaded again)
        dataChanged("settings");
        Alpine.store("app").providers = await api("/api/providers").catch(() => Alpine.store("app").providers);
        if (ok) {
          toast(j === 0 ? t("{source} is the main source now", { source: p.name })
            : t("Moved: {source} is number {n} now", { source: p.name, n: fmtNum(j + 1) }));
        }
      });
    },
    // the plugins doing one of p's exclusive jobs now, which switching p on replaces (Plugin API 15)
    replacedBy(p) {
      const out = [];
      for (const job of this.pluginJobs) {
        if (!job.exclusive || !(job.key in (p.provides || {}))) continue;
        for (const id of job.doing) {
          const q = this.plugins.find((x) => x.id === id);
          if (q && q.id !== p.id) out.push([q, job]);
        }
      }
      return out;
    },
    jobLabel(key) { return t(this.pluginJobs.find((j) => j.key === key)?.label || key); },
    jobsText(p) { return Object.keys(p.provides || {}).map((k) => this.jobLabel(k)).join(", "); },
    // the only plugin doing a job MangaVibe needs: it can't be switched off until another one does it
    requiredText(p) {
      const jobs = (p.required_for || []).map((k) => this.jobLabel(k)).join(", ");
      return jobs && t("MangaVibe needs {jobs}. To switch {plugin} off, switch on another plugin that does it.",
                       { jobs, plugin: p.name });
    },
    // the "pick one" rows (computePluginView) that are open, by job key
    choiceOpen: {},
    toggleChoice(key) { this.choiceOpen = { ...this.choiceOpen, [key]: !this.choiceOpen[key] }; },
    // a "pick one" row's Use button: p switched on, which switches the row's other one off; or, for a job
    // the app can do without, null for none of them
    pickPlugin(job, p) {
      const current = this.plugins.find((x) => x.enabled && job.plugins.includes(x.id));
      const target = p || current;
      if (!target || (p && target === current)) return;
      target.enabled = !!p;
      this.togglePlugin(target, job.key);
    },
    // picked: the job key when p was picked in that job's "pick one" row
    async togglePlugin(p, picked = null) {
      // picked from a row, it's clear what it replaces there: only ask about the other jobs it takes over
      const replaced = p.enabled ? this.replacedBy(p).filter(([, job]) => job.key !== picked) : [];
      if (replaced.length && !await kit.confirm({ title: t("Switch {plugin} on?", { plugin: p.name }), confirm: t("Switch on"),
          list: replaced.map(([q, job]) => t("{plugin} replaces {other} ({job}).", { plugin: p.name, other: q.name, job: t(job.label) })) })) {
        return (p.enabled = false);
      }
      let r;
      try { r = await api(`/api/plugins/${p.id}`, { method: "PUT", body: { enabled: p.enabled } }); }
      catch (e) {  // e.g. Libraries while one has a password, or the only plugin doing a job the app needs
        p.enabled = !p.enabled;
        if (picked) this.refreshPlugins();  // the radio buttons show what's on again
        return toast(e.message, 8000, "error");
      }
      // a view (the cards, a page, a dialog, a Settings section...) is drawn when the page is put together:
      // load the page again to show the other one
      // so is a page of its own that another running plugin has too (r.reload): who has it is worked out then
      const ids = [...(r.started || []), ...(r.stopped || [])];
      if (r.reload || ids.some((id) => Object.keys(this.plugins.find((x) => x.id === id)?.provides || {})
        .some((j) => this.pageJobs.includes(j)))) {
        return location.reload();
      }
      // what it adds to the page (e.g. Saved searches), and the plugins it replaced or that start or stop
      // with it: show that, or take it away. Safe mode leaves out the owner's own plugins
      const shown = (id) => !this.safe || this.plugins.find((x) => x.id === id)?.builtin;
      try {
        for (const id of r.ui_stopped || []) await removePluginUi(id);
        for (const id of r.ui_started || []) if (shown(id)) await addPluginUi(id);
      } catch (e) {
        if (e.status === 401) return location.reload();  // e.g. Accounts: from now on, logging in first
        toast(t("Reload the page to see the change ({error})", { error: e.message }), 6000, "error");
      }
      const changed = [...(r.started || []), ...(r.stopped || [])].map((id) => this.plugins.find((x) => x.id === id));
      // its badges and buttons, and (Libraries) which plugins are off for a series (#649)
      if (changed.length) MangaVibe.listsChanged();
      if (changed.some((x) => x?.provider)) this.loadProviders();
      // another plugin filters and sorts the library now: its sheets, and the grid as it lists it
      if (changed.some((x) => x?.provides?.["library-query"])) {
        await loadLibrarySchema();
        dataChanged("series");
      }
      this.refreshPlugins();  // a switched-on plugin shows its settings and status
    },
    async refreshPlugins() {
      const r = await api("/api/plugins").catch(() => null);
      if (r) this.setPlugins(r);
    },
    // a GET /api/plugins answer (also what reload and update install return)
    setPlugins(r) {
      this.plugins = r.plugins;
      this.pluginErrors = r.errors;
      this.pluginsMoved = r.moved || [];
      if (r.jobs) this.pluginJobs = r.jobs;
      if (r.page_jobs) this.pageJobs = r.page_jobs;
      if ("github_token" in r) this.ghTokenFrom = r.github_token;
      if (r.categories) this.pluginCats = r.categories;
    },
    async savePluginSetting(p, f) {
      try {
        const fresh = await api(`/api/plugins/${p.id}/settings`, { method: "PUT", body: { [f.key]: f.value } });
        Object.assign(p, fresh);
        if (p.provides?.["library-query"]) {  // e.g. what the search box suggests, without a reload
          await loadLibrarySchema();
          dataChanged("series");
        }
        toast(t("Saved"));
      } catch (e) { toast(e.message, 6000, "error"); }
    },
    pluginUpdateText(p) {
      const u = p.update;
      if (u.error) return u.error + (u.retry_at ? " · " + t("next try {when}", { when: fmtDateTime(u.retry_at * 1000) }) : "");
      const when = " · " + (u.checked_at ? t("last checked {when}", { when: fmtDateTime(u.checked_at * 1000) }) : t("not checked yet"));
      if (u.skipped) return t("You skipped version {version}. A newer one will show here", { version: u.latest }) + when;
      if (u.available) return t("Version {version} is available (you have {current})", { version: u.latest, current: p.version }) + when;
      return t("Up to date. New versions come from {url}", { url: `github.com/${u.repo}` }) + when;
    },
    async skipPluginUpdate(p, on) {
      try {
        Object.assign(p, await api(`/api/plugins/${p.id}/updates/skip`, { method: on ? "POST" : "DELETE" }));
      } catch (e) { toast(e.message, 6000, "error"); }
    },
    async checkPluginUpdate(p) {
      this.busyAction = p.id + ":update";
      try {
        Object.assign(p, await api(`/api/plugins/${p.id}/updates/check`, { method: "POST" }));
        if (p.update.error) toast(p.update.error, 6000, "error");
        else toast(p.update.available ? t("Version {version} is available", { version: p.update.latest })
          : t("{plugin} is up to date", { plugin: p.name }));
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.busyAction = ""; }
    },
    async saveGitHubToken(clear) {
      const token = clear ? "" : this.ghToken.trim();
      if (!clear && !token) return;
      try {
        const r = await api("/api/plugins/github-token", { method: "PUT", body: { token } });
        this.ghTokenFrom = r.github_token; this.ghToken = "";
        toast(clear ? t("GitHub token removed") : t("GitHub token saved"));
      } catch (e) { toast(e.message, 6000, "error"); }
    },
    // install a version of p from GitHub, once the owner said yes
    askInstallVersion(p, version) {
      return kit.confirm({ title: t("Install {plugin} {version}?", { plugin: p.name, version }), confirm: t("Install"),
                           text: t("Install {plugin} {version} from {url}?", { plugin: p.name, version, url: `github.com/${p.update.repo}` }) });
    },
    async installPluginUpdate(p) {
      if (!await this.askInstallVersion(p, p.update.latest)) return;
      this.putInPluginVersion(p, "install", null, p.update.latest);
    },
    // going back: a copy in plugins/.backup (no download), or any release picked from the list
    async restorePluginVersion(p, version) {
      if (!await kit.confirm({ title: t("Go back to {plugin} {version}?", { plugin: p.name, version }), confirm: t("Go back"),
                               text: t("Go back to {plugin} {version}? It's the copy kept when you updated it.", { plugin: p.name, version }) })) return;
      this.putInPluginVersion(p, "restore", version, version);
    },
    pluginReleases: {},  // plugin id -> its releases on GitHub, once "Other versions" was pressed
    pluginPick: {},      // plugin id -> the release picked in that list
    releasesBusy: "",    // the plugin whose releases are being asked for: a spinner on its "Other versions…"
    async loadPluginReleases(p) {
      this.busyAction = p.id + ":update";
      this.releasesBusy = p.id;
      try {
        const r = await api(`/api/plugins/${p.id}/updates/releases`);
        this.pluginReleases[p.id] = r.releases.filter((x) => x.version.replace(/^v/, "") !== p.version.replace(/^v/, ""));
        this.pluginPick[p.id] = this.pluginReleases[p.id][0]?.version || "";
        if (!this.pluginReleases[p.id].length) toast(t("No other release found"));
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.busyAction = ""; this.releasesBusy = ""; }
    },
    async installPluginRelease(p) {
      const version = this.pluginPick[p.id];
      if (!version || !await this.askInstallVersion(p, version)) return;
      this.putInPluginVersion(p, "install", version, version);
    },
    async putInPluginVersion(p, what, version, label) {
      this.busyAction = p.id + ":update";
      const send = (accept) => api(`/api/plugins/${p.id}/updates/${what}`,
                                   { method: "POST", body: { accept_permissions: accept, version } });
      try {
        // that version may ask for permissions the installed one doesn't have
        const r = await sendApproved(send, t("{plugin} {version} asks for new permissions:", { plugin: p.name, version: label }));
        if (!r) return;
        this.setPlugins(r);
        delete this.pluginReleases[p.id];
        toast(r.message);
        this.loadProviders();
      } catch (e) { toast(e.message, 8000, "error"); } finally { this.busyAction = ""; }
    },
    // delete a plugin the owner added; back to the list. What it added to the page goes with it
    async uninstallPlugin(p) {
      if (!await kit.confirm({ title: t("Uninstall {plugin}?", { plugin: p.name }), confirm: t("Uninstall"), danger: true,
                               text: t("{plugin} is switched off and deleted from the plugins folder. Its settings and the files it saved are kept, for when you install it again.", { plugin: p.name }) })) return;
      const hadUi = p.enabled && p.ui;
      this.busyAction = p.id + ":uninstall";
      try {
        const r = await api(`/api/plugins/${p.id}/uninstall`, { method: "POST" });
        this.setPlugins(r);
        if (this.avail.loaded) this.loadAvailable();  // Get more shows it as not installed again
        location.hash = "#/settings/plugins";
        toast(r.message);
        // a page of its own another running plugin has too: that one's shows after a reload (Plugin API 66)
        if (r.reload) return location.reload();
        if (hadUi) {
          try { await removePluginUi(p.id); } catch { return location.reload(); }
        }
        this.loadProviders();
      } catch (e) { toast(e.message, 8000, "error"); } finally { this.busyAction = ""; }
    },
    // ---- Settings → Plugins → Get plugins: what the plugin sources list ----
    avail: { loaded: false, sources: [], plugins: [] },
    availBusy: false, availInstalling: "", newSource: "",
    // the sources' plugins that match the search; not installed ones first
    get availList() {
      const q = this.pf.qGet.trim().toLowerCase();
      const names = Object.fromEntries(this.avail.sources.map((s) => [s.url, s]));
      return this.avail.plugins
        .filter((a) => !q || `${a.name} ${a.description} ${a.id} ${a.repo} ${this.catLabel(a.category)}`.toLowerCase().includes(q))
        .map((a) => ({ ...a, official: !!names[a.source]?.official, sourceName: names[a.source]?.name || "" }))
        .sort((a, b) => (a.installed - b.installed) || a.name.localeCompare(b.name));
    },
    // ---- a plugin's screenshots (#510): what it adds, outlined over the picture ----
    // the big view (settings/plugin.html): its title, the screenshots, the one shown, whether it's at its own
    // size, and the source's plugin when it's opened from Get more (its Install button)
    shots: { open: false, title: "", list: [], i: 0, zoom: false, avail: null },
    openShots(title, list, i = 0, avail = null) {
      this.shots = { open: true, title, list, i, zoom: false, avail };
    },
    // a click on the big view's picture: zoom in or out, the spot clicked staying under the pointer (on a
    // phone the zoomed picture is several screens wide, and its left edge is often only a margin)
    zoomShot(e) {
      const frame = e.currentTarget, img = frame.querySelector("img");
      // the loader or the error is showing: nothing to zoom in on (out still works)
      if (!img || (!this.shots.zoom && getComputedStyle(img).visibility === "hidden")) return;
      const r = img.getBoundingClientRect(), fx = (e.clientX - r.left) / r.width, fy = (e.clientY - r.top) / r.height;
      this.shots.zoom = !this.shots.zoom;
      this.$nextTick(() => {
        const f = frame.getBoundingClientRect();
        frame.scrollLeft = fx * img.offsetWidth - (e.clientX - f.left);
        frame.scrollTop = fy * img.offsetHeight - (e.clientY - f.top);
      });
    },
    // a source's plugin: the pictures come from its repo at the newest release, through the server. v: when the
    // source was read, so after Refresh a new release's outlines don't go over the old one's picture
    availShots(a) {
      return (a.screenshots || []).map((s, n) => ({
        ...s, src: `/api/plugins/available/screenshot?${new URLSearchParams({ source: a.source, plugin: a.id, n, v: a.read_at })}` }));
    },
    // the open plugin page's: its own (a folder plugin's), else the ones its source lists
    get pluginShots() {
      const p = this.plugin;
      if (!p) return [];
      if (p.screenshots?.length) {
        return p.screenshots.map((s, n) => ({
          ...s, src: `/api/plugins/${encodeURIComponent(p.id)}/screenshots/${n}?v=${encodeURIComponent(p.version)}` }));
      }
      const a = this.avail.plugins.find((x) => x.id === p.id && x.screenshots?.length);
      return a ? this.availShots(a) : [];
    },
    // the outlines over a screenshot: an SVG as big as the picture (0–100 both ways, like the rectangles'
    // percent), the rest dimmed by a path with a hole per rectangle
    shotOverlay(s) {
      const boxes = (s?.highlight || []).map((b) => [b.x, b.y, b.w, b.h].map(Number))
        .filter((b) => b.every(Number.isFinite));
      if (!boxes.length) return "";
      const holes = boxes.map(([x, y, w, h]) => `M${x} ${y}h${w}v${h}h${-w}z`).join("");
      const rings = boxes.map(([x, y, w, h]) =>
        `<rect class="ring" x="${x}" y="${y}" width="${w}" height="${h}" vector-effect="non-scaling-stroke"/>`).join("");
      return `<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">`
        + `<path class="dim" d="M0 0H100V100H0z${holes}"/>${rings}</svg>`;
    },
    async loadAvailable(refresh = false) {
      this.availBusy = true;
      try {
        this.avail = { loaded: true, ...await api(`/api/plugins/available${refresh ? "?refresh=1" : ""}`) };
        if (refresh) {
          const bad = this.avail.sources.filter((s) => s.error);
          toast(bad.length ? `${bad[0].name}: ${bad[0].error}` : t("Plugin sources refreshed"), bad.length ? 8000 : 3000,
                bad.length ? "error" : "");
        }
      } catch (e) {
        this.avail.loaded = true;
        if (refresh) toast(e.message, 6000, "error");
      } finally { this.availBusy = false; }
    },
    async addSource() {
      const url = this.newSource.trim();
      if (!url) return;
      if (!await kit.confirm({ title: t("Add this plugin source?"), confirm: t("Add source"), text: url + "\n\n"
          + t("Plugins from this source run inside MangaVibe with full access to its data. Only add sources you trust. Add it?") })) return;
      this.availBusy = true;
      try {
        this.avail = { loaded: true, ...await api("/api/plugins/sources", { method: "POST", body: { url } }) };
        this.newSource = "";
        toast(t("Source added"));
      } catch (e) { toast(e.message, 8000, "error"); } finally { this.availBusy = false; }
    },
    async removeSource(s) {
      if (!await kit.confirm({ title: t("Remove this plugin source?"), danger: true, confirm: t("Remove source"),
          text: t("Remove the source {name}? Plugins you installed from it stay.", { name: s.name }) })) return;
      try {
        this.avail = { loaded: true, ...await api("/api/plugins/sources/remove", { method: "POST", body: { url: s.url } }) };
      } catch (e) { toast(e.message, 6000, "error"); }
    },
    async installAvailable(a) {
      if (!await kit.confirm({ title: t("Install {plugin}?", { plugin: a.name }), confirm: t("Install"),
          text: t("Install {plugin} from {url}?", { plugin: a.name, url: `github.com/${a.repo}` })
            + (a.official ? "" : "\n\n" + t("It's listed by {source}, not by MangaVibe.", { source: a.sourceName })) })) return;
      this.availInstalling = a.source + " " + a.id;
      const send = (accept) => api("/api/plugins/available/install",
                                   { method: "POST", body: { source: a.source, id: a.id, accept_permissions: accept } });
      try {
        const r = await sendApproved(send, t("{plugin} asks for these permissions:", { plugin: a.name }));
        if (!r) return;
        const p = r.plugins.find((x) => x.id === a.id);
        // a plugin that adds to the page shows once the page loads again
        if (p?.ui && p.enabled) { toast(r.message); return setTimeout(() => location.reload(), 800); }
        this.setPlugins(r);
        this.avail = { loaded: true, ...r.available };
        toast(r.message);
        this.loadProviders();
      } catch (e) { toast(e.message, 8000, "error"); } finally { this.availInstalling = ""; }
    },
    busyAction: "",
    actionPicks: {},  // plugin id + action key -> what's picked in that button's dropdown
    actionOption(p, a) {  // the picked one (the first at first, or once the picked one is gone), or undefined
      return a.options.find((o) => o.value === this.actionPicks[p.id + a.key]) || a.options[0];
    },
    async runGlobalAction(p, a) {
      const picked = this.actionOption(p, a), confirm = picked?.confirm || a.confirm;
      if (confirm && !await confirmAction({ label: picked?.button || a.label, confirm })) return;
      this.busyAction = p.id + a.key;
      try {
        await showActionResult(await api(`/api/plugins/${p.id}/actions/${a.key}`,
          { method: "POST", body: { option: picked?.value || "" } }));
      }
      catch (e) { toast(e.message, 6000, "error"); }
      finally { this.busyAction = ""; }
      this.refreshPlugins();
      this.statusSame = 0;  // a button was pressed: watch its status closely again
    },
    async reloadPlugins() {
      const before = this.plugins.some((p) => p.ui && p.enabled);
      const r = await api("/api/plugins/reload", { method: "POST" });
      // a plugin that adds to the page: load it again so its new version shows
      if (before || r.plugins.some((p) => p.ui && p.enabled)) return location.reload();
      this.setPlugins(r);
      this.loadProviders();
      this.loadAvailable();  // which of the sources' plugins are installed now
    },
    async pollScan() {
      const st = await api("/api/scan/status").catch(() => null);
      if (!st || this.$store.app.view !== "settings") return;
      // also one that ran between two looks (after a scan that was waiting for its turn)
      const finished = (this.scan.running || this.scan.waiting) && !st.running && !st.waiting;
      this.scan = st;
      if (finished) {  // new series counts, here and in what plugins show (e.g. the libraries in the menu)
        this.libs = await api("/api/libraries").catch(() => this.libs);
        emitPlugins("folders-changed");
      }
      this.scanText = st.running ? t("Scanning {done}/{total}: {current}", { done: st.done, total: st.total, current: st.current || "" })
        : st.finished_at ? [t("Last scan finished {when}", { when: fmtDateTime(st.finished_at) }),
                            st.new_books && tn("{n} new book", "{n} new books", st.new_books),
                            st.errors && tn("{n} error", "{n} errors", st.errors)].filter(Boolean).join(" · ") : "";
      clearTimeout(this.scanTimer);  // one round of asking at a time, also when a button started one
      if (st.running || st.waiting) {
        dataChanged("series");
        this.timers.push(this.scanTimer = setTimeout(() => this.pollScan(), 1000));
      }
    },
    async pollMeta() {
      const st = await api("/api/metadata/status").catch(() => null);
      if (!st || this.$store.app.view !== "settings") return;
      this.$store.app.meta = st;  // the progress bar (Metadata, Missing metadata)
      const parts = [];
      if (st.matched || st.failed) parts.push(t("{matched} matched, {failed} need attention", { matched: st.matched, failed: st.failed }));
      parts.push(...this.metaDown(st));
      this.metaText = parts.join(" · ") || (st.current || st.queued ? ""
        : t("Idle. New series are matched automatically after each scan."));
      const working = !!(st.current || st.queued);
      if (this.metaWorking && !working) refreshAttentionCount();  // done: Missing metadata shows what's left
      this.metaWorking = working;
      clearTimeout(this.metaTimer);  // one round of asking at a time, also when searchAgain() started one
      if (working) {
        dataChanged("series");
        this.timers.push(this.metaTimer = setTimeout(() => this.pollMeta(), 2000));
      }
    },
    // what can't be searched now: any source at all, or the ones picked for a search of their own (searchAgain);
    // or why a source didn't want to search, in its own words
    metaDown(st) {
      const name = (id) => this.providers.find((p) => p.id === id)?.name || id;
      return [st?.providers_down_until && t("Metadata sources not reachable; retrying at {time}", { time: fmtTime(st.providers_down_until) }),
        st?.put_off && t("{source} not reachable; searched again at {time}",
          { source: st.put_off.sources.map(name).join(", "), time: fmtTime(st.put_off.until) }),
        ...(st?.refused || [])].filter(Boolean);
    },
    // stop looking up metadata, e.g. when something was set wrong: what's still waiting isn't searched. A scan starts
    // it again while "Find metadata automatically" is on, so that can be turned off right there
    async stopMeta() {
      if (this.stoppingMeta) return;
      this.stoppingMeta = true;
      try {
        const { stopped } = await api("/api/metadata/stop", { method: "POST" });
        await this.pollMeta();
        const auto = this.st.auto_match === "true";
        toast([tn("Stopped, with {n} series still waiting.", "Stopped, with {n} series still waiting.", stopped),
          auto && t("The next scan searches the unmatched ones again.")].filter(Boolean).join(" "), auto ? 12000 : 5000, "",
        auto ? { label: t("Turn that off"), run: () => { this.st.auto_match = "false"; this.save("auto_match"); } } : null);
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.stoppingMeta = false; }
    },
    // search the sources again for every series without a match (#626; Settings → Metadata, Missing metadata)
    async searchAgain() {
      if (this.searchingAgain) return;
      this.searchingAgain = true;
      try {
        const one = this.searchSources.find((p) => p.id === this.searchWith);
        const library = this.searchLibraries.find((l) => String(l.id) === this.searchIn);
        const r = await api("/api/metadata/search-again",
          { method: "POST", body: { provider: one?.id || null, library: library?.id ?? null } });
        await this.pollMeta();
        toast([library?.name, r.queued && one ? tn("Searching {source} for {n} series", "Searching {source} for {n} series", r.queued, { source: one.name })
          : r.queued ? tn("Searching again for {n} series", "Searching again for {n} series", r.queued)
          : r.waiting ? t("Every series without a match is waiting to be searched already")
            : t("Nothing to search for: no series is without a match"),
        ...(r.queued || r.waiting ? this.metaDown(this.$store.app.meta) : []),
        ].filter(Boolean).join(" · "), 5000);
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.searchingAgain = false; }
    },
  };
}

/* ---------------- folder picker (folders inside the container) ---------------- */

function folderPicker() {
  const loader = pageLoader();  // js/loader.js
  return {
    path: "", parent: null, dirs: [], busy: false,
    loading: false, failed: "",  // a folder's list is on its way, or why it isn't here: the one before it stays
    wanted: "",                  // the folder asked for last, for Try again
    init() {
      this.$watch("$store.app.folderPicker", (open) => open && this.open(""));
    },
    open(path) {
      if (path !== this.wanted) this.failed = "";  // that was about another folder
      this.wanted = path;
      return loader.load(this, (opts) => api(`/api/folders?path=${encodeURIComponent(path)}`, opts),
        ({ path: here, parent, dirs }) => Object.assign(this, { path: here, parent, dirs }));
    },
    get crumbs() {  // "/manga/Shoujo" -> ["/", "/manga", "/manga/Shoujo"]
      if (!this.path) return [];
      const sep = this.path.includes("\\") ? "\\" : "/";
      const parts = this.path.split(sep).filter(Boolean);
      const root = this.path.startsWith("/") ? "/" : parts.shift() + sep;
      const out = [{ name: root, path: root }];
      let cur = root;
      for (const p of parts) {
        cur = cur.endsWith(sep) ? cur + p : cur + sep + p;
        out.push({ name: p, path: cur });
      }
      return out;
    },
    close() { this.$store.app.folderPicker = false; },
    async choose() {
      this.busy = true;
      try {
        await api("/api/libraries", { method: "POST", body: { root_path: this.path } });
        toast(t("Folder added. Scanning…"), 5000);
        this.close();
        await emitPlugins("folders-changed");  // e.g. libraries: the one named like the folder
        window.dispatchEvent(new Event("libraries-changed"));
      } catch (e) { toast(e.message, 6000, "error"); } finally { this.busy = false; }
    },
  };
}

/* ---------------- edit series dialog (info + poster) ---------------- */

const TYPES = { manga: ["MANGA", "JP"], manhwa: ["MANGA", "KR"], manhua: ["MANGA", "CN"],
  one_shot: ["ONE_SHOT", null], novel: ["NOVEL", null] };
const typeOf = (s) => s.format === "NOVEL" ? "novel" : s.format === "ONE_SHOT" ? "one_shot"
  : s.country_of_origin === "KR" ? "manhwa" : ["CN", "TW"].includes(s.country_of_origin) ? "manhua"
  : s.format || s.country_of_origin ? "manga" : "";

function editSeries() {
  return {
    s: null, tab: "info", f: {}, orig: {}, saving: false, books: [],
    file: null, preview: "", uploading: false, pageBook: null, pageNo: 1,
    previews: {},  // {source: "shown" | "none"}: how posterPreview()'s picture went; not there yet: loading
    pubLabels: PUB_LABELS,
    init() {
      this.$watch("$store.app.edit.open", (open) => open && this.start());
    },
    async start() {
      const id = this.$store.app.edit.seriesId;
      if (this.s?.id !== id) this.s = null;  // another series: "Loading…", not the last one's fields, until it's here
      let s, books;
      try {
        [s, books] = await Promise.all([api(`/api/series/${id}`), api(`/api/series/${id}/books`)]);
      } catch (e) {
        // closed, or opened for another series meanwhile: that one's own load says what it needs to
        if (!this.$store.app.edit.open || this.$store.app.edit.seriesId !== id) return;
        toast(e.message, 6000, "error");
        this.close();  // not "Loading…" for ever
        return;
      }
      // an earlier opening's answer that came after a later one's: the later one counts
      if (!this.$store.app.edit.open || this.$store.app.edit.seriesId !== id) return;
      this.s = s;
      this.previews = {};
      this.books = books.filter((b) => !b.error);
      this.pageBook = this.books[0]?.id ?? null;
      this.pageNo = 1;
      this.tab = this.$store.app.edit.tab || "info";
      this.clearFile();
      const lines = (a) => a.join("\n");
      this.f = {
        title_english: s.titles.english || "", title_romaji: s.titles.romaji || "", title_native: s.titles.native || "",
        synonyms: lines(s.synonyms), description: s.description || "",
        publication_status: s.publication_status || "UNKNOWN", start_year: s.start_year ?? "",
        type: typeOf(s), volumes_total: s.volumes_total ?? "", chapters_total: s.chapters_total ?? "",
        authors: lines(s.authors.map((a) => a.name + (a.role ? ` (${a.role})` : ""))),
        genres: s.tags.filter((tag) => tag.kind === "genre").map((tag) => tag.name).join(", "),
        tags: s.tags.filter((tag) => tag.kind !== "genre").map((tag) => tag.name).join(", "),
        links: lines(s.links.map((l) => `${l.site} | ${l.url}`)),
        collection_complete: s.collection?.manual ? "complete" : "auto",
        edition_volumes: String(s.edition_volumes || 0),
      };
      this.orig = { ...this.f };
      collectPlugins("edit-open", s);  // plugin fields in the series-edit slot fill themselves in
    },
    close() { this.clearFile(); this.$store.app.edit.open = false; },
    get editions() { return this.s ? editionOptions(this.s) : []; },

    /* turn the form back into API values; only changed fields are sent (and so locked) */
    body() {
      const f = this.f, o = this.orig, b = {};
      const changed = (k) => String(f[k]) !== String(o[k]);
      const num = (v) => (v === "" || v === null ? null : +v);
      const list = (v, sep) => v.split(sep).map((x) => x.trim()).filter(Boolean);
      for (const k of ["title_english", "title_romaji", "title_native", "description", "publication_status"]) {
        if (changed(k)) b[k] = f[k];
      }
      for (const k of ["start_year", "volumes_total", "chapters_total"]) if (changed(k)) b[k] = num(f[k]);
      if (changed("synonyms")) b.synonyms = list(f.synonyms, "\n");
      if (changed("type")) [b.format, b.country_of_origin] = TYPES[f.type] || [null, null];
      if (changed("authors")) b.authors = list(f.authors, "\n").map((line) => {
        const m = line.match(/^(.*?)\s*\(([^)]*)\)\s*$/);
        return m ? { name: m[1], role: m[2] } : { name: line, role: "" };
      });
      if (changed("collection_complete")) b.collection_complete = f.collection_complete === "complete";
      if (changed("edition_volumes")) b.edition_volumes = +f.edition_volumes;
      if (changed("genres")) b.genres = list(f.genres, ",");
      if (changed("tags")) b.tags = list(f.tags, ",");
      if (changed("links")) b.links = list(f.links, "\n").map((line) => {
        const [site, ...rest] = line.split("|");
        return rest.length ? { site: site.trim(), url: rest.join("|").trim() } : { site: "Link", url: line.trim() };
      });
      return b;
    },
    async save() {
      const body = this.body(), metadata = Object.keys(body).length > 0;
      const pluginChanged = collectPlugins("edit-changed", this.s).some(Boolean);  // e.g. its library
      if (!metadata && !pluginChanged) return this.close();
      this.saving = true;
      try {
        // the metadata first: moved to a locked library, the series can't be changed any more
        if (metadata) await api(`/api/series/${this.s.id}/metadata`, { method: "PUT", body });
        // then the plugins' fields: each answers { message, leave } (leave: the series can't be shown now)
        const done = await emitPlugins("edit-save", [this.s], { strict: true });
        const leave = done.find((r) => r.leave);
        if (leave) {  // e.g. moved to a locked library: back to the library instead of a password prompt
          toast(leave.message, 6000);
          this.close();
          dataChanged("series");
          location.hash = "#/library";
          return;
        }
        toast(metadata ? t("Saved. Your changes are kept when metadata is refreshed.")
          : done.map((r) => r.message).filter(Boolean).join(" ") || t("Saved"));
        this.done();
      } catch (e) { toast(e.message, 7000, "error"); } finally { this.saving = false; }
    },
    done() {
      const cb = this.$store.app.edit.onDone;
      this.close();
      dataChanged("series");
      cb?.();
    },

    /* ---- poster ---- */
    pickFile(ev) {
      const file = ev.target.files[0];
      this.clearFile();
      if (!file) return;
      if (!file.type.startsWith("image/")) return toast(t("Please choose an image file"));
      if (file.size > 10 * 1024 * 1024) return toast(t("The image is larger than 10 MB"));
      this.file = file;
      this.preview = URL.createObjectURL(file);  // local preview only; the server checks the file again
    },
    clearFile() {
      if (this.preview) URL.revokeObjectURL(this.preview);
      this.file = null;
      this.preview = "";
      if (this.$refs.file) this.$refs.file.value = "";
    },
    async upload() {
      if (!this.file) return;
      this.uploading = true;
      const form = new FormData();
      form.append("file", this.file);
      try {
        const res = await fetch(`/api/series/${this.s.id}/poster/upload`, { method: "POST", body: form });
        if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
        toast(t("Poster changed"));
        this.done();
      } catch (e) { toast(e.message, 7000, "error"); } finally { this.uploading = false; }
    },
    get pageBookObj() { return this.books.find((b) => b.id === +this.pageBook); },
    get pagePreview() {
      const b = this.pageBookObj;
      if (!b) return "";
      const n = Math.max(1, Math.min(+this.pageNo || 1, b.page_count)) - 1;
      return `/api/books/${b.id}/pages/${n}?v=${b.version}&w=360`;
    },
    /* What "Cover from …" and "Automatic" would give. Only while the Poster tab is open: the provider's cover is
       asked from its site. null, not "": an empty src counts as a broken picture. */
    posterPreview(source) {
      if (!this.$store.app.edit.open || this.tab !== "poster") return null;
      const from = this.s.metadata_source;  // in the address, so another match isn't shown the last one's cover
      const v = source === "provider" ? `&v=${encodeURIComponent(`${from?.provider}:${from?.id}`)}` : "";
      return `/api/series/${this.s.id}/poster/preview?source=${source}${v}`;
    },
    async choose(source) {
      const b = this.pageBookObj;
      const body = source === "page" ? { source, book_id: b.id, page: Math.max(1, +this.pageNo || 1) - 1 } : { source };
      try {
        await api(`/api/series/${this.s.id}/poster`, { method: "POST", body });
        toast(t("Poster changed"));
        this.done();
      } catch (e) { toast(e.message, 7000, "error"); }
    },
  };
}
