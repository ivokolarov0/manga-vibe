/* What Settings is made of: its pages, the plain rows (SETTING_ROWS) and the small components with a part of a page
   each. Settings itself is settings.js. Loaded after app.js, whose header says what is in which script. */
"use strict";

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
    // a series' own pick on its page (MangaVibe.series.setBookView) wins over this, and so does its library's
    { key: "series_book_view", label: t("Series books view"),
      hint: t("A series shows its books this way unless its library has a view of its own, or you pick another one on its page"),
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
    { key: "card_pages", label: t("Number of pages"), personal: true, check: true,
      hint: t("All the books of the series together") },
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
      sample(4, { title: "Kitsune Cafe", reading_status: "reading", book_count: 12, page_count: 2316, unread_count: 7, progress: 0.417,
        favorite: true, author: "hana mori", start_year: 2019, average_score: 84 }),
      sample(2, { title: "Kitsune Cafe: After Hours", reading_status: "completed", book_count: 5, page_count: 948, unread_count: 0,
        progress: 1, incomplete: true, author: "hana mori", start_year: 2023, average_score: 78 }),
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
