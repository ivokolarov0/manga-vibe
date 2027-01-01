/* MangaVibe UI with Alpine.js (https://alpinejs.dev). The markup lives in the Jinja templates in
   app/web/templates (page.html first); the data and actions are in these scripts. The reader is plain JS in
   reader.js.

   This file has what the pages share: small helpers, the store ($store.app), the router, updates and the top bar.
   The rest was in here too until issue #646, and is one script per page now, loaded after this one in this order:
     notifications.js   the bell, its panel and the page      attention.js       Needs attention
     library.js         the library, its filter and sort      settings-parts.js  Settings' rows, lists and small parts
     home.js            Continue reading and Home             settings.js        Settings itself (settingsView)
     series.js          the series page                       dialogs.js         Fix match, Edit, the folder picker
     menu.js            the menu's entries and order          plugins.js         window.MangaVibe, plugins on and off
   They're plain scripts, so a function or constant at the top of one is there in the others. While they load, a
   script can only use what came before it; inside functions, everything.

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
   - choice: a group of options in the filter sheet (comma-separated values: read=unread,reading); `titled`: its chips
     say the group's name too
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
    // [param, title, { value: label }, titled] for each choice group of the filter sheet
    groups: choices.map((f) => [f.params[0], f.label, Object.fromEntries(f.options || []), !!f.titled]),
    sorts: sorts.map((x) => [x.key, x.label]),
    sortInfo: Object.fromEntries(sorts.map((x) => [x.key, x])),
    defaultSort: s.default_sort || sorts[0]?.key || "",
    repeated: [...(tags ? tags.params : []), ...names.map((f) => f.params[0])],  // one URL parameter per value
    lowerCase: filters.filter((f) => f.lower_case).flatMap((f) => f.params || []),  // the values are in lower case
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
let schemaAsked = 0;  // only the newest answer counts: an older one may come after it
async function loadLibrarySchema() {
  const mine = ++schemaAsked;
  try {
    const schema = await api("/api/library/schema");
    if (mine === schemaAsked) Alpine.store("app").lib = deriveLib(schema);
  } catch {}
}
// what a chip says for a value of one of lib().groups: "Manga", or with its group's name "Missing metadata from: MangaBaka"
const choiceLabel = ([, title, labels, titled], v) => (titled ? `${title}: ${labels[v] || v}` : labels[v] || v);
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
// Names kept in lower case (genres, tags, authors) are read so: an older link or saved search may have capitals
function getList(p, k) {
  const values = (lib().repeated.includes(k) ? p.getAll(k) : (p.get(k) || "").split(",")).filter(Boolean);
  return lib().lowerCase.includes(k) ? [...new Set(values.map((v) => v.toLowerCase()))] : values;
}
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

// How long a copy or a search result is, to compare them when matching: "12 volumes · 2400 pages". Volumes and
// chapters only when there's more than one. The books too when some aren't in those (unnumbered), or instead of them
function countText({ volumes, chapters, books, unnumbered, pages }) {
  const out = [volumes > 1 && tn("{n} volume", "{n} volumes", volumes), chapters > 1 && tn("{n} chapter", "{n} chapters", chapters)];
  if (books > 1 && (unnumbered || !out.some(Boolean))) out.push(tn("{n} book", "{n} books", books));
  if (pages > 0) out.push(tn("{n} page", "{n} pages", pages));
  return out.filter(Boolean).join(" · ") || (books ? tn("{n} book", "{n} books", books) : "");  // one text book
}

// Who made a series or a search result, to compare them when matching: "Kentaro Miura, Studio Gaga (Artist)". The
// role only of who did one of the two, the story or the art. `creators`: the API's, only the writers and artists
function creatorsText(creators) {
  const both = (roles) => roles.length > 1 || /^story (&|and) art$/i.test(roles[0]);
  return (creators || []).map((a) => a.name + (a.roles.length && !both(a.roles) ? ` (${a.roles[0]})` : "")).join(", ");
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

/* What a series card shows (Settings → Display → Series cards, #607), from the card_* settings: { title, pages,
   unread, progress, marks, favorite, incomplete } true or false, and line: status | author | year | score | none.
   $store.app.card, for views MangaVibe.ui.card. All of it until the settings are loaded. */
const CARD_PARTS = ["title", "pages", "unread", "progress", "marks", "favorite", "incomplete"];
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

// "1,234 pages"; "" for none (a light novel, a file that can't be read)
const pagesText = (n) => (n ? tn("{n} page", "{n} pages", n, { n: fmtNum(n) }) : "");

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
    picks: [],           // the series being matched one after another ("Use"): GET /api/metadata/picks (loadPicks())
    fixing: [],          // the ids of the series Fix match is matching now: it goes on when its dialog is closed
    picksLeft: [],       // the ones just done, until their rows are gone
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
  let seriesPlace = { id: null, y: 0 };  // the series the reader was opened from, and where on its page
  history.scrollRestoration = "manual";  // we restore the pages' positions ourselves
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
      // opened from elsewhere (Home, Continue, a link): no series page to go back to where it was
      if (view === "read" && lastView !== "read") seriesPlace = lastView === "series" ? { id: app.id, y: scrollY } : { id: null, y: 0 };
      const fromReader = view === "series" && lastView === "read" && seriesPlace.id === newId;  // the same book or page
      if (view === "series" && !fromReader) Alpine.store("series").visits++;
      scrollTarget = view === "library" ? libraryScroll : view === "home" ? homeScroll : fromReader ? seriesPlace.y : 0;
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
