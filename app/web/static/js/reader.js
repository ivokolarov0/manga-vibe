/* The reader host: plain JavaScript (touch, preloading and scroll tracking are direct browser work, so
   it stays outside Alpine). The router calls Reader.open/close.

   It keeps what every reader shares: opening and leaving a book, the bars and the reading options,
   saving progress, the next and previous book, the end card, plugin overlays, plugin buttons, read
   aloud, fullscreen, the wake lock and the Android keys. The pages are drawn by the plugin doing the
   reader:images job (built in: app/plugins/builtin/image_reader/, Plugin API 24), and books the page
   reader can't show (light novels) by a plugin's reader of their own (Plugin API 14). */
"use strict";

const Reader = (() => {

// page: the page being read (two side by side: the second, read up to there); from: the first on screen
const R = { book: null, page: 0, from: 0, mode: "paged", saveTimer: null, wake: null, firstTap: true,
  cameFromApp: false, hideTimer: null, sliding: false, hovering: false, drawer: false,
  ov: null,    // plugin overlays (see "plugin overlays" below)
  img: null,   // the reader:images plugin showing the book (its registered reader)
  own: null,   // a plugin's reader of its own (a light novel)
  opening: 0,  // counts openReader() calls, so a slow answer for an earlier one is dropped
  // reading on several devices (#430): the newest place saved in the series this reader knows of (sent with
  // its saves), staying on an older page another device read past (saves then only move forward), the book
  // to open that way next, and the check for another device's reading while it runs
  since: null, stay: false, stayNext: null, checking: null, checkedAt: 0,
  // for the pages behind the reader when it closes (#643): the open book's place as it was opened, whether a
  // save has changed it since, the places reached in the books read before it, and each book's newest saves
  // (keepSave)
  was: null, changed: false, places: [], saves: new Map(),
  // once it's closed, by series id: the saves the server may not have yet (keepUnsent, #644)
  unsent: new Map() };
const UNSENT_WAIT = 5000;  // how long Continue waits for them, in ms
// this tab's (or app's) id, saved with its progress: another device's place isn't overwritten by an old page
// (#430). One per tab, so two tabs of one browser keep each other's place too; kept for the tab's life
// (sessionStorage), so a reload is still the same one.
function readerDevice() {
  const make = () => crypto.randomUUID?.() || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  try {
    let id = sessionStorage.getItem("reader-device");
    if (!id) sessionStorage.setItem("reader-device", (id = make()));
    return id;
  } catch {
    return make();  // no storage (a private window): one per page load
  }
}
const DEVICE = readerDevice();
// the words in the page's language (t(), common.js, issue #263)
const MODES = { paged: t("Pages"), vertical: t("Vertical") };
// plugin overlay boxes: background opacity in % and the outline around the text (reader settings)
const OV_OPACITY = { 100: t("Solid"), 75: pct(75), 50: pct(50), 25: pct(25), 0: t("See-through") };
const OV_OUTLINE = { off: t("Off"), thin: t("Thin"), thick: t("Thick") };
const OV_STROKE = { off: "0px", thin: "0.12em", thick: "0.22em" };

/* the value after `cur` in a {value: label} list, wrapping around */
function cycle(list, cur) {
  const keys = Object.keys(list);
  return keys[(keys.indexOf(cur) + 1) % keys.length];
}

const svg = (body) => `<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor"
  stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
const ICONS = {
  // three lines that fold into an × (reader.css animates them when the drawer is open)
  burger: svg(`<path class="bl bl-1" d="M4 6h16"/><path class="bl bl-2" d="M4 12h16"/><path class="bl bl-3" d="M4 18h16"/>`),
  back: svg(`<path d="M19 12H5M11 6l-6 6 6 6"/>`),
  chPrev: svg(`<path d="M18 6l-7 6 7 6V6zM6 6v12"/>`),
  chNext: svg(`<path d="M6 6l7 6-7 6V6zM18 6v12"/>`),
  close: svg(`<path d="M6 6l12 12M18 6L6 18"/>`),
  fullscreen: svg(`<path d="M8 3H3v5M16 3h5v5M8 21H3v-5M16 21h5v-5"/>`),
  fullscreenExit: svg(`<path d="M3 8h5V3M21 8h-5V3M3 16h5v5M21 16h-5v5"/>`),
  settings: svg(`<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1L7 17M17 7l2.1-2.1"/>`),
  overlay: svg(`<path d="M4 5h16v10H9l-5 4V5z"/><path d="M8 9h8M8 12h5"/>`),
  plugin: svg(`<path d="M9 3v4M15 3v4M7 7h10v5a5 5 0 0 1-10 0V7zM12 17v4"/>`),
  speak: svg(`<path d="M4 9v6h4l5 4V5L8 9H4z"/><path d="M16.5 8.5a5 5 0 0 1 0 7M19 6a8.5 8.5 0 0 1 0 12"/>`),
  speed: svg(`<path d="M5 18a8 8 0 1 1 14 0"/><path d="M12 14l4-5"/>`),
  autoTurn: svg(`<path d="M5 6l6 6-6 6M13 6l6 6-6 6"/>`),
  topBar: svg(`<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18"/>`),
  grid: svg(`<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>`),
  bookmark: svg(`<path d="M6 3h12v18l-6-4.5L6 21V3z"/>`),
  bookmarkOn: svg(`<path d="M6 3h12v18l-6-4.5L6 21V3z" fill="currentColor"/>`),
};

/* change reader settings: applied at once (the caller redraws what they change), saved for all devices
   (a promise: true when saved) */
async function saveSettings(change) {
  Object.assign(settings, change);
  try {
    await api("/api/settings", { method: "PUT", body: change });
    return true;
  } catch (e) {
    toast(e.message, 6000, "error");
    return false;
  }
}

/* ---------------- the top bar while reading (Settings → Reader → Top bar) ----------------
   hide: it goes with the other controls. always: it stays up. room: it stays up while no page picture
   reaches under the title, e.g. a fitted page on a tall phone screen; in vertical mode that is the page at
   the top of the screen. While the controls are away it lets every tap through to the page (reader.css). */
// the choices and their words: TOP_BAR in common.js, shared with Settings → Reader
function topBarMode() { return settings.reader_top_bar in TOP_BAR ? settings.reader_top_bar : "hide"; }

let topBarFrame = 0;
function topBarUpdate() {
  cancelAnimationFrame(topBarFrame);
  topBarFrame = requestAnimationFrame(() => {
    const bar = $("#reader .chrome.top");
    if (!bar || !R.book) return;
    const mode = topBarMode();
    $("#reader").classList.toggle("top-stay", mode === "always" || (mode === "room" && pageLeavesRoom(bar)));
  });
}

/* no page on screen reaches under the bar, its fade included (opacity doesn't move it, so this works
   while it's hidden). A page still loading counts as reaching it, so the bar doesn't blink up first. */
function pageLeavesRoom(bar) {
  const limit = bar.getBoundingClientRect().bottom;
  const covers = (r) => r.height > 0 && r.top < limit && r.bottom > 0 && r.right > 0 && r.left < innerWidth;
  const cur = imgCall("pageBox", R.page);
  if (cur instanceof HTMLImageElement && !(cur.complete && cur.naturalHeight)) return false;
  if (cur && covers(cur.getBoundingClientRect())) return false;
  // vertical: the pages above the middle one, back to the first that ends above the screen (short
  // pages: many can be on screen). Paged mode has no box for them.
  for (let i = R.page - 1; i >= 0; i--) {
    const box = imgCall("pageBox", i);
    if (!box) break;
    const r = box.getBoundingClientRect();
    if (covers(r)) return false;
    if (r.height > 0 && r.bottom <= 0) break;
  }
  return true;
}

function topBarButton() {
  const b = $("#r-topbar");
  if (b) b.querySelector("b").textContent = TOP_BAR[topBarMode()];
}

function setTopBar(mode) {
  saveSettings({ reader_top_bar: mode });
  topBarButton();
  topBarUpdate();
  restartHideTimer();
}

// what moves or resizes the page: scrolling (vertical), a page loading, zoom and pan (their
// transitions end, or the finger lets go), the wheel, keys and the window
for (const type of ["scroll", "load", "transitionend", "pointerup", "pointermove", "wheel", "keydown"]) {
  document.addEventListener(type, (e) => {
    if (topBarMode() !== "room" || !R.book || R.own) return;
    if (type === "pointermove" && !e.buttons) return;
    // scrolls, loads and transitions elsewhere (the drawer, the bars) don't move the page
    if (["scroll", "load", "transitionend"].includes(type) && !e.target?.closest?.("#r-pages")) return;
    topBarUpdate();
  }, { passive: true, capture: true });
}
addEventListener("resize", () => {
  if (!R.book || R.own) return;
  topBarUpdate();
  scrollbarSpace();  // the page zoom changes the scrollbar's width
});

/* the hand the reader is held in (Settings → Reader): the options button sits at that end of the bottom
   card, with bookmark (and on touch screens back) next to it. The options drawer slides in from that side
   with a mouse; on touch screens it's a sheet from the bottom, with its × there */
function drawerSide() { return settings.reader_drawer_side === "left" ? "left" : "right"; }

/* where the thin progress line goes (Settings → Reader → Progress line, #363): rp-<place> on #reader */
const PROGRESS_PLACES = ["bottom", "top", "left", "right", "hidden"];
function progressPlace() { return PROGRESS_PLACES.includes(settings.reader_progress) ? settings.reader_progress : "bottom"; }

/* the vertical mode's scrollbar on the right (a desktop's classic one; overlay scrollbars take no room):
   --r-scrollbar on #reader, so the progress line and the bottom edge strip stop short of it and don't
   cover it. reader.css keeps its gutter (scrollbar-gutter), so it's there before the pages load. */
function scrollbarSpace() {
  const box = $("#r-pages .vertical"), el = $("#reader");
  el?.style.setProperty("--r-scrollbar", `${box ? box.offsetWidth - box.clientWidth : 0}px`);
}

/* the ☰ button by the slider opens the drawer and folds into × to close it again */
function menuButton() {
  const b = $("#r-menu");
  if (!b) return;
  const label = R.drawer ? t("Close options") : t("Reading options");
  b.classList.toggle("open", R.drawer);
  b.title = label;
  b.setAttribute("aria-label", label);
  b.setAttribute("aria-expanded", R.drawer);
}

function setDrawer(open) {
  R.drawer = open;
  $("#reader").classList.toggle("drawer-open", open);
  menuButton();
  const d = $("#r-drawer");
  if (!d) return;  // the book is still loading (the Android back button): it opens with or without them
  d.inert = !open;
  if (open) {
    R.hovering = false;
    clearTimeout(R.hideTimer);
    autohidePicker();  // the settings may have been loaded again since (another account)
  } else {
    if (R.panel) openPanel(null);
    if (d.contains(document.activeElement)) document.activeElement.blur();
    restartHideTimer();
  }
}

/* ---------------- drawer panels ----------------
   The drawer keeps one row per thing (the reader's Page look, each plugin); a row opens a panel of its
   own that slides over the drawer (from the top with a mouse, from the bottom on touch screens), with that
   thing's switches and buttons. Its × (or Escape, the Android back button, a tap on the drawer behind it,
   pulling it down on touch screens) returns to the drawer. */

/* the plugins with something in the reader: [{id, name, overlay: {label} | null, actions: [index in book.actions]}] */
function drawerPlugins(book) {
  const out = new Map();
  const get = (id, name) => out.get(id) || out.set(id, { id, name: name || id, overlay: null, actions: [] }).get(id);
  for (const o of book.overlays) get(o.plugin, o.name).overlay = o;
  book.actions.forEach((a, i) => get(a.plugin, a.name).actions.push(i));
  return [...out.values()];
}

function drawerPanel(key, title, body) {
  return `<aside class="d-panel" data-panel-of="${esc(key)}" aria-label="${esc(title)}" inert>
    <div class="d-row d-panel-head" data-sheet-grip>
      <div class="d-title">${esc(title)}</div>
      <button class="icon" data-panel-close aria-label="${esc(t("Back to the reading options"))}" title="${esc(t("Close"))}">${ICONS.close}</button>
    </div>${body}</aside>`;
}

/* open the panel `key` (null: back to the drawer) */
function openPanel(key) {
  const was = R.panel;
  R.panel = key;
  for (const p of $("#reader").querySelectorAll(".d-panel")) {
    const on = p.dataset.panelOf === key;
    p.classList.toggle("open", on);
    p.inert = !on;
  }
  $("#r-drawer")?.classList.toggle("under-panel", !!key);
  if (key) {
    sayButtons();  // the voice list may have come since
    $(`#reader .d-panel.open [data-panel-close]`)?.focus({ preventScroll: true });
  } else if (was) {
    $(`#reader [data-panel="${CSS.escape(was)}"]`)?.focus({ preventScroll: true });  // back where you were
  }
  restartHideTimer();
}

/* Touch screens: the options and their panels are sheets from the bottom (reader.css); pulling one down by
   its head puts it away: the options close, a panel goes back to them. Not far enough: it springs back. */
const SHEET = matchMedia("not ((hover: hover) and (pointer: fine))");
const SHEET_PULL_PX = 60;
function sheetGrips() {
  for (const grip of $("#reader").querySelectorAll("[data-sheet-grip]")) {
    const sheet = grip.parentElement;
    let from = null, by = 0;
    grip.addEventListener("pointerdown", (e) => {
      if (!SHEET.matches || !e.isPrimary || e.target.closest("button")) return;
      from = e.clientY;
      by = 0;
      try { grip.setPointerCapture(e.pointerId); } catch {}
      sheet.style.transition = "none";
    });
    grip.addEventListener("pointermove", (e) => {
      if (from === null || !e.isPrimary) return;
      by = Math.max(0, e.clientY - from);
      sheet.style.transform = `translateY(${by}px)`;
    });
    const end = (e) => {
      if (from === null || !e.isPrimary) return;
      from = null;
      sheet.style.transition = sheet.style.transform = "";  // the CSS takes over: back up, or away
      if (e.type === "pointerup" && by > SHEET_PULL_PX) {
        if (sheet.classList.contains("d-panel")) openPanel(null); else setDrawer(false);
      }
    };
    grip.addEventListener("pointerup", end);
    grip.addEventListener("pointercancel", end);
  }
}

/* ---------------- a plugin's reader (Plugin API 14) ----------------
   Books the page reader can't show (light novels: format "epub-text") open in the reader a plugin
   registered with MangaVibe.registerReader(). It gets the reader's element to fill and `ctl`; this file
   still owns opening, leaving, saving progress, the Android back and volume keys and the wake lock. */
const PLUGIN_FORMATS = ["epub-text"];  // formats only a plugin's reader shows

function openPluginReader(el, book, startPage) {
  const own = book.reader && window.pluginReader?.(book.reader, book.format);
  if (!own) {
    el.innerHTML = `<div class="endcard"><p>${esc(book.reader
      ? t("The reader for this book didn't load. Reload the page, or check its plugin in Settings → Plugins.")
      : t("This is a text book (a light novel). Add a reader for text books in Settings → Plugins to read it."))}</p>
      <a class="btn" href="#/series/${book.series_id}">${esc(t("Back"))}</a></div>`;
    return;
  }
  const page = startPage !== null ? +startPage : (book.completed ? 0 : book.page);
  Object.assign(R, { book, own, mode: "plugin", page: Math.max(0, Math.min(page, book.page_count - 1)) });
  ovReset(null);  // pictures' overlays don't apply to text
  history.replaceState(history.state, "", bookUrl(book.id, null, book));
  document.title = `${book.label} · ${book.series_title}`;
  el.className = "plugin-reader";
  el.innerHTML = "";
  const ctl = {
    page: R.page,  // where to start: the section (page) from 0
    // the place being read: section `page`; completed true or false marks the book read or unread
    // (reaching the last section doesn't, as the page reader does). Saved a moment later, or now.
    save(page, completed = null) {
      if (R.book !== book) return Promise.resolve();
      R.page = Math.max(0, Math.min(+page || 0, book.page_count - 1));
      if (completed === null) return saveProgress();
      cancelSave();
      book.completed = completed;  // already now: the reader may close before the answer (placeRead)
      const sent = api(`/api/books/${book.id}/progress`, { method: "PUT",
        body: { page: R.page, completed, reader: true, device: DEVICE, since: R.since } });
      keepSave(book, sent.catch(() => null), true);
      return sent.then((p) => {
        book.completed = p.completed;
        // marked unread, the place is gone (no updated_at): the newest one left in the series instead. Never
        // nothing: with no `since`, every other device's place would count as new (#430)
        const since = p.updated_at || p.read_at;
        if (p.saved && R.book === book) savedAt(since);
        return p;
      });
    },
    leave: () => leaveReader(),
    openBook: (which, page = null) => openBook(which, page),
    fullscreen: () => toggleFullscreen(),
  };
  try {
    own.open(el, book, ctl);
  } catch (e) {
    console.error("The plugin's reader failed to open", e);
    el.innerHTML = `<div class="endcard"><p>${esc(t("The reader for this book failed: {error}", { error: e.message }))}</p>
      <a class="btn" href="#/series/${book.series_id}">${esc(t("Back"))}</a></div>`;
  }
  requestWakeLock();
  androidApp?.readerState(true, settings.reader_volume_keys !== false);
}

/* the plugin reader's own handler for something (step, goTo, volumeKey, back...), or undefined */
function ownCall(name, ...args) {
  const fn = R.own?.[name];
  if (typeof fn !== "function") return undefined;
  try { return fn.apply(R.own, args); } catch (e) { console.error(`The plugin's reader failed in ${name}`, e); }
  return undefined;
}

/* ---------------- the image reader (reader:images, Plugin API 24) ----------------
   The plugin doing the job draws the pages into #r-pages; the server says who that is (book.image_readers:
   the plugin doing it, then the built-in one as the fallback, whose script is always in the page). */

/* the image reader's handler for something (step, goTo, key...), or undefined */
function imgCall(name, ...args) {
  const fn = R.img?.[name];
  if (typeof fn !== "function") return undefined;
  try { return fn.apply(R.img, args); } catch (e) { console.error(`The image reader failed in ${name}`, e); }
  return undefined;
}

/* the modes the image reader draws (the mode button only switches between these) */
function imgModes() {
  const m = (R.img?.modes || ["paged", "vertical"]).filter((x) => x in MODES);
  return m.length ? m : ["paged"];
}

/* what the image reader gets from the host */
function imageCtl(book) {
  const mine = () => R.book === book;
  return {
    page: R.page,          // where to start, from 0
    mode: R.mode,          // "paged" or "vertical"
    settings,              // the reader settings (Settings → Reader): reader_fit, preload, reader_tap_layout...
    // the reader shows page i now: the numbers, progress (saved a moment later) and the overlays follow.
    // Two pages side by side: i is the last of them (read up to there), from the first.
    // part: which part of the page this is, shown after its number (Plugin API 54: a double page split
    // in two, "a" and "b"); the page counts as one for progress
    shown(i, from = i, part = "") { if (mine()) pageShown(i, from, part); },
    end() { if (mine()) showEndCard(); },  // forward from the last page: the end card (again: the next book)
    // back from the first page: a toast naming the previous book; back again while it shows opens that
    // book on its last page (the page number is clamped to the book's last)
    start() {
      if (!mine() || !book.prev) return;
      if (R.startToast && R.startToast === toast.timer && $("#toast").classList.contains("show")) {
        $("#toast").classList.remove("show");
        openBook("previous", 1e9);
        return;
      }
      toast(t("Start of book. Previous: {book}", { book: book.prev.label }));
      R.startToast = toast.timer;  // another toast (or the toast going away) ends it
    },
    // a tap on the page: true when the host took it (it closed the reading options); call it first
    tap(e) {
      if (!mine()) return true;
      if (R.drawer) { setDrawer(false); return true; }
      maybeAutoFullscreen(e);
      return false;
    },
    menu() { if (mine()) toggleMenu(); },                          // the bars, or away with them
    reading() { if (mine() && uiShown() && !controlsBusy()) hideUi(); },  // reading on: the bars go away
    // the bars and the reading options away now, even in use (Plugin API 55: auto-scroll's play button)
    hideControls() {
      if (!mine()) return;
      if (R.panel) openPanel(null);
      if (R.drawer) setDrawer(false);
      R.hovering = false;
      hideUi();
    },
    keepControls() { if (mine()) restartHideTimer(); },             // its option was used: the bars stay
    // change reader settings: applied at once, saved for all devices (a promise)
    saveSettings,
    reopen() { if (mine()) openReader(book.id, R.page); },  // draw the book again (e.g. another fit)
    openBook: (which, page = null) => openBook(which, page),
  };
}

/* open the book in the first image reader that opens; false if none did */
function openImageReader(book) {
  const ids = book.image_readers || ["image-reader"];
  for (const [i, id] of ids.entries()) {
    // the fallback (after the first) is the built-in reader, even switched off
    const impl = window.pluginReader?.(id, "images", i > 0);
    if (!impl) continue;
    R.img = impl;
    if (!imgModes().includes(R.mode)) R.mode = imgModes()[0];  // a mode it doesn't draw: its first
    $("#reader").classList.remove("paged", "vertical");
    $("#reader").classList.add(R.mode);
    try {
      impl.open($("#r-pages"), book, imageCtl(book));
      return true;
    } catch (e) {
      console.error(`The image reader ${id} failed to open`, e);
      try { impl.close?.(); } catch {}
    }
  }
  R.img = null;
  return false;
}

/* goOn: a Continue link's continue= (#644): the place to open is the server's newest (ReadPlaces.goesOn), and
   startPage, the link's, only when that isn't known */
async function openReader(bookId, startPage, cameFromApp = R.cameFromApp, goOn = null) {
  R.cameFromApp = cameFromApp;
  // "Stay on…" a book another device read past (#430): this opening, and the same book opened again (another
  // mode, a refresh, a plugin's reopen) while staying
  const stay = R.stayNext === bookId || (R.stay && String(R.book?.id) === String(bookId));
  R.stayNext = null;
  // the same book drawn again by one of the options (e.g. Wide pages): its panel stays open and the option
  // keeps the focus, unless the options are closed while the book loads
  const again = R.drawer && String(R.book?.id) === String(bookId);
  const panel = again ? R.panel : null;
  const focused = again && inChrome(document.activeElement) ? document.activeElement.id : "";
  R.panel = null;
  if (R.own) { ownCall("close"); R.own = null; }  // another book after one a plugin's reader showed
  // a page turned a moment ago (a chapter button right after) is still saved for the book before
  if (R.saveTimer) saveProgress(true);
  if (R.img) { imgCall("close"); R.img = null; }
  const place = placeRead();
  if (place) R.places.push(place);
  // no book shown while it loads (or if it can't be shown): what's still on its way for the one before (a
  // save, the check for another device's reading) is dropped, and doesn't take the reader back there (#430)
  R.book = null;
  const el = $("#reader");
  el.hidden = false;
  // a spinner, and a way out while it waits (the reader's own Back button comes with the book)
  el.innerHTML = `<div class="loading">${esc(t("Loading…"))}</div>
    <button class="btn loading-back" id="r-back">${ICONS.back} ${esc(t("Back"))}</button>`;
  $("#r-back").onclick = () => leaveReader();
  document.body.style.overflow = "hidden";
  const open = ++R.opening;  // a newer open (or leaving) makes this one stale
  let book;
  // the address's query but the page (e.g. list=5, a reading list): a plugin may give the book other
  // neighbours for it (Plugin API 59, book_neighbours)
  const via = readerQuery();
  try { book = await api(`/api/books/${bookId}${via ? "?" + via : ""}`, { timeout: LOAD_TIMEOUT }); } catch (e) {
    if (open !== R.opening || el.hidden) return;  // left (or another book) meanwhile
    el.innerHTML = `<div class="endcard"><p>${esc(e.message)}</p>
      <div class="btn-row"><button class="btn primary" id="r-retry">${esc(t("Try again"))}</button><a class="btn" href="#/">${esc(t("Back"))}</a></div></div>`;
    $("#r-retry").addEventListener("click", () => openReader(bookId, startPage, cameFromApp, goOn));
    // e.g. a locked library: its plugin asks for the password, then the book opens
    MangaVibe.denied(e, () => openReader(bookId, startPage, cameFromApp, goOn));
    return;
  }
  if (open !== R.opening || el.hidden) return;
  // Continue with saves of this series still on their way: once they're there, the book again, as this answer is
  // from before them. One that failed, takes long or waits on this device: the link's page, which has it. Its
  // saves then say what was known back then (since), so a newer place on another device still isn't overwritten
  const unsent = goOn ? R.unsent.get(book.series_id) : null;
  if (unsent) {
    const saved = await Promise.race([unsent.answers.then(allSaved),
      new Promise((done) => setTimeout(done, UNSENT_WAIT, false))]);
    if (open !== R.opening || el.hidden) return;
    if (saved) {
      if (R.unsent.get(book.series_id) === unsent) R.unsent.delete(book.series_id);
      return openReader(bookId, startPage, cameFromApp, goOn);
    }
  }
  const to = goOn && !unsent ? ReadPlaces.goesOn(book, goOn) : undefined;
  // before the error: the link's old book may be broken by now, and reading go on in another one
  if (to && to.book_id !== book.id) return location.replace(bookUrl(to.book_id, to.page, book));
  if (to !== undefined) startPage = to ? to.page : null;  // null: all read meanwhile, so as the book opens by itself
  if (book.error) { el.innerHTML = `<div class="endcard"><p>${esc(t(book.error))}</p>
    <a class="btn" href="#/series/${book.series_id}">${esc(t("Back"))}</a></div>`; return; }
  // the newest place in the series as of now; staying on an older page than another device's (#430)
  Object.assign(R, { since: unsent ? unsent.since : book.read_at, stay, checkedAt: performance.now(),
    was: { page: book.page, completed: book.completed }, changed: false });
  if (book.reader || PLUGIN_FORMATS.includes(book.format)) return openPluginReader(el, book, startPage);
  Object.assign(R, { book, mode: book.reader_mode === "vertical" ? "vertical" : "paged",
    page: startPage !== null ? +startPage : (book.completed ? 0 : book.page) });
  R.page = R.from = Math.max(0, Math.min(R.page, book.page_count - 1));
  // drop ?page= so a reload resumes from saved progress (replaceState fires no hashchange); a plugin's
  // order (a reading list) stays
  history.replaceState(history.state, "", bookUrl(book.id, null, book));
  document.title = `${book.label} · ${book.series_title}`;
  clearTimeout(R.hideTimer);
  el.className = `ui-hidden drawer-${drawerSide()} rp-${progressPlace()}` + (R.drawer ? " drawer-open" : "") +
    (topBarMode() === "always" ? " top-stay" : "");  // "room" is measured once the page is there
  ovReset(book);
  const plugins = drawerPlugins(book), canSay = book.overlays.length > 0 && canSpeak();
  // words used more than once below, escaped for the markup
  const L = { back: esc(t("Back")), fullscreen: esc(t("Fullscreen")), page: esc(t("Page")),
              prevChapter: esc(t("Previous chapter")), nextChapter: esc(t("Next chapter")) };
  el.innerHTML = `
    <div id="r-pages"></div>
    <div class="ov-status" id="r-ov-status" hidden></div>
    <!-- for screen readers (TalkBack, NVDA, VoiceOver): the plugin's text of the page being read -->
    <div class="sr-only" id="r-live" aria-live="polite"></div>
    <!-- a page at a time for screen readers and switches, which can't use the tap zones or swipes; seen only
         with the keyboard's focus. Outside the bars: those lose the focus when a page turns -->
    <button class="sr-only page-step" id="r-pprev">${esc(t("Previous page"))}</button>
    <button class="sr-only page-step" id="r-pnext">${esc(t("Next page"))}</button>
    <!-- the thin progress line along one edge (or none), and apart from it the desktop's invisible strip
         on the bottom edge that brings up the controls, wherever the line is -->
    <div class="read-progress" id="r-progress" aria-hidden="true">
      <div class="rp-track">${"<i></i>".repeat(book.page_count)}</div>
    </div>
    <div class="edge-strip" id="r-edge"></div>
    <div class="chrome top">
      <div class="title"><b>${esc(book.series_title)}</b><span>${esc(book.label)}</span>
        <span class="ov-note" id="r-ov-note" hidden></span></div>
    </div>
    <!-- with a mouse: back and fullscreen in the top corners. On touch screens back is in the bottom card
         and fullscreen in the reading options (reader.css) -->
    <div class="chrome rail">
      <button id="r-back" class="icon" aria-label="${L.back}" title="${L.back}">${ICONS.back}</button>
      <button id="r-fs2" class="icon" aria-label="${L.fullscreen}" title="${L.fullscreen}">${ICONS.fullscreen}</button>
    </div>
    <!-- a floating card: one row with a mouse; on touch screens the slider, and under it a row of big
         buttons, the options button at the thumb end (reader.css orders them). The
         chapter buttons are always there, so the others never move -->
    <div class="chrome bottom">
      <button id="r-prev" class="icon b-prev" aria-label="${L.prevChapter}"
        ${book.prev ? `title="${esc(book.prev.label + ReaderKeys.hint("previous_book"))}"` : "disabled"}>${ICONS.chPrev}</button>
      <div class="b-pages">
        <!-- the page number opens the page grid (#401) -->
        <button id="r-num" class="b-num" aria-haspopup="dialog" title="${esc(t("All pages") + ReaderKeys.hint("pages"))}"></button>
        <div class="b-slide">
          <input type="range" id="r-slider" min="1" max="${book.page_count}" value="${R.page + 1}" aria-label="${L.page}">
          <div class="slider-tip" id="r-tip" hidden aria-hidden="true"><img alt="" hidden><b></b></div>
        </div>
        <span>${book.page_count}</span>
      </div>
      <button id="r-next" class="icon b-next" aria-label="${L.nextChapter}"
        ${book.next ? `title="${esc(book.next.label + ReaderKeys.hint("next_book"))}"` : "disabled"}>${ICONS.chNext}</button>
      <button id="r-back2" class="icon b-back" aria-label="${L.back}">${ICONS.back}</button>
      <button id="r-bm" class="icon b-bm" hidden>${ICONS.bookmark}</button>
      <button id="r-menu" class="icon b-menu" aria-controls="r-drawer">${ICONS.burger}</button>
    </div>
    <!-- the options only: pages, chapters and back are in the bars. A side drawer with a mouse, on touch
         screens a sheet from the bottom, within thumb reach, with the page still in view above it -->
    <aside class="drawer" id="r-drawer" aria-label="${esc(t("Reading options"))}" ${R.drawer ? "" : "inert"}>
      <div class="d-row d-head-row" data-sheet-grip>
        <div class="d-book"><div class="d-title">${esc(book.series_title)}</div>
          <div class="d-sub">${esc(book.label)}</div></div>
        <button id="r-close" class="icon" aria-label="${esc(t("Close options"))}" title="${esc(t("Close"))}">${ICONS.close}</button>
      </div>
      <!-- the mode only when the image reader draws more than one -->
      <div class="d-seg" id="r-mode" role="group" aria-label="${esc(t("Reading mode"))}" hidden></div>
      <!-- a list with a mouse, two columns of tiles on touch screens -->
      <div class="d-tiles">
        <!-- the image reader's own options (built in: the fit, the zoom lock, Page look...), once it's open -->
        <div id="r-own" style="display: contents"></div>
        <button class="d-opt" id="r-grid-row" hidden>${ICONS.grid}<span>${esc(t("All pages"))}</span></button>
        <button class="d-opt d-toggle d-more" id="r-bm-row" data-panel="bookmarks" hidden>${ICONS.bookmark}<span>${esc(t("Bookmarks"))}</span><b id="r-bm-count"></b></button>
        <button class="d-opt" id="r-fs">${ICONS.fullscreen}<span>${L.fullscreen}</span></button>
        <button class="d-opt d-toggle d-more" id="r-more" data-panel="more">${ICONS.settings}<span>${esc(t("More options"))}</span></button>
      </div>
      <!-- last, after a line: everything a plugin adds, one row per plugin -->
      ${plugins.length ? `<div class="d-head d-plugins">${esc(t("Plugins"))}</div>` : ""}
      ${plugins.length ? `<div class="d-tiles">${plugins.map((p) => `<button class="d-opt d-toggle d-more" data-panel="plugin:${esc(p.id)}" data-plugin="${esc(p.id)}">${ICONS.plugin}
        <span>${esc(p.name)}</span><b data-ov-state="${p.overlay ? esc(p.id) : ""}"></b></button>`).join("")}</div>` : ""}
    </aside>
    ${drawerPanel("bookmarks", t("Bookmarks"), `<div class="bm-list" id="r-bm-list"></div>`)}
    <!-- set once and left alone: how the controls behave, and the way to all the settings -->
    ${drawerPanel("more", t("More options"), `
      <button class="d-opt d-toggle" id="r-topbar">${ICONS.topBar}<span>${esc(t("Top bar"))}</span><b></b></button>
      <div class="d-row"><label class="d-field pick"><small>${esc(t("Hide controls after"))}</small><span id="r-autohide-label"></span>
        <select id="r-autohide" aria-label="${esc(t("Hide controls after"))}"></select></label></div>
      <a class="d-opt" id="r-settings" href="#/settings/reader">${ICONS.settings}<span>${esc(t("Reader settings"))}</span></a>`)}
    ${plugins.map((p) => drawerPanel(`plugin:${p.id}`, p.name, `
      ${p.overlay ? `<button class="d-opt d-toggle" data-ov="${esc(p.id)}" data-plugin="${esc(p.id)}">${ICONS.overlay}<span>${esc(p.overlay.label)}</span><b></b></button>` : ""}
      ${p.actions.map((i) => `<button class="d-opt" data-act="${i}" data-plugin="${esc(p.id)}">${ICONS.plugin}<span>${esc(book.actions[i].label)}</span></button>`).join("")}
      ${p.overlay && canSay ? `<div class="d-head">${esc(t("Read aloud"))}</div>
        <button class="d-opt d-toggle" data-say="on">${ICONS.speak}<span>${esc(t("Read aloud"))}</span><b></b></button>
        <p class="d-hint" data-say="hint" hidden>${esc(t("Switch {overlay} on above to hear its text.", { overlay: p.overlay.label }))}</p>
        <button class="d-opt d-toggle" data-say="rate">${ICONS.speed}<span>${esc(t("Reading speed"))}</span><b></b></button>
        <button class="d-opt d-toggle" data-say="turn">${ICONS.autoTurn}<span>${esc(t("Turn pages by itself"))}</span><b></b></button>
        <div class="d-row" data-say="voice"><label class="d-field pick"><small>${esc(t("Voice"))}</small><span></span>
          <select aria-label="${esc(t("Voice"))}"></select></label></div>` : ""}
      ${p.overlay ? `<div class="d-head" data-ov-look-head hidden>${esc(t("Boxes on the page"))}</div>
        <button class="d-opt d-toggle" data-ov-look="opacity" hidden>${ICONS.overlay}<span>${esc(t("Box background"))}</span><b></b></button>
        <button class="d-opt d-toggle" data-ov-look="outline" hidden>${ICONS.overlay}<span>${esc(t("Text outline"))}</span><b></b></button>
        <button class="d-opt" data-ov-unhide hidden>${ICONS.overlay}<span></span></button>` : ""}`)).join("")}`;
  $("#r-back").onclick = $("#r-back2").onclick = () => leaveReader();
  $("#r-menu").onclick = () => setDrawer(!R.drawer);
  $("#r-close").onclick = () => setDrawer(false);
  $("#r-fs").onclick = $("#r-fs2").onclick = toggleFullscreen;
  updateFullscreenButtons();
  $("#r-topbar").onclick = () => setTopBar(cycle(TOP_BAR, topBarMode()));
  topBarButton();
  // Dragging the slider shows the number at once but opens the page only when it rests (or is let
  // go): opening every page passed on the way asked the server for all of them (and their preloads),
  // so a jump from page 1 to 134 waited behind 130 pages nobody looks at.
  const slider = $("#r-slider");
  let slideTimer = null;
  const slideTo = () => {
    clearTimeout(slideTimer);
    if (+slider.value - 1 !== R.page) imgCall("goTo", +slider.value - 1);
  };
  const tip = sliderTip(slider, book);
  slider.oninput = () => {
    const p = +slider.value - 1;
    $("#r-num").textContent = String(p + 1);
    slider.style.setProperty("--fill", `${book.page_count > 1 ? (p / (book.page_count - 1)) * 100 : 100}%`);
    tip.show(p);
    clearTimeout(slideTimer);
    slideTimer = setTimeout(slideTo, 250);
  };
  slider.onchange = () => {
    tip.hideSoon();
    slideTo();
  };
  // a mouse over the slider: the page it would open, without dragging (#401)
  slider.addEventListener("pointermove", (e) => {
    if (e.pointerType !== "mouse" || e.buttons) return;
    tip.show(sliderPageAt(slider, e.clientX, book.page_count));
  });
  slider.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse" && !e.buttons) tip.hide(); });
  for (const type of ["pointerup", "pointercancel", "blur"]) slider.addEventListener(type, tip.hideSoon);
  $("#r-num").onclick = openGrid;
  // desktop: the mouse on the bottom edge brings up the full controls
  $("#r-edge").onpointerenter = (e) => { if (e.pointerType === "mouse" && !uiShown()) showUi(); };
  // the wheel over the bottom strip still scrolls the pages (and turns them, in paged mode)
  $("#r-edge").addEventListener("wheel", (e) => {
    e.preventDefault();
    imgCall("wheel", e);
  }, { passive: false });
  $("#r-pprev").onclick = () => imgCall("step", false);
  $("#r-pnext").onclick = () => imgCall("step", true);
  autohidePicker();
  $("#r-autohide").onchange = (e) => pickAutohide(+e.target.value);
  if (book.prev) $("#r-prev").onclick = () => location.replace(bookUrl(book.prev.id, null, book));
  if (book.next) $("#r-next").onclick = () => location.replace(bookUrl(book.next.id, 0, book));
  // the pages, then the image reader's options in the drawer (they may show its settings)
  R.bm = new Map();  // this book's bookmarks, filled by loadBookmarks()
  const opened = openImageReader(book);
  if (opened) {
    $("#r-bm").hidden = $("#r-bm-row").hidden = $("#r-grid-row").hidden = false;
    $("#r-grid-row").onclick = openGrid;
    $("#r-bm").onclick = toggleBookmark;
    loadBookmarks(book);
    const own = imgCall("drawer") || {};
    $("#r-own").innerHTML = own.rows || "";
    $("#r-drawer").insertAdjacentHTML("afterend",
      (own.panels || []).map((p) => drawerPanel(p.key, p.title, p.body)).join(""));
  } else {
    $("#r-pages").innerHTML = `<div class="endcard"><p>${esc(t("No reader for pictures loaded. Reload the page, or check Settings → Plugins."))}</p>
      <a class="btn" href="#/series/${book.series_id}">${L.back}</a></div>`;
  }
  $("#r-mode").hidden = !opened || imgModes().length < 2;
  $("#r-mode").innerHTML = imgModes().map((m) =>
    `<button id="r-mode-${m}" data-mode="${m}" aria-pressed="${m === R.mode}">${esc(MODES[m])}</button>`).join("");
  el.querySelectorAll("[data-mode]").forEach((b) => (b.onclick = () =>
    setMode(b.dataset.mode).catch((e) => toast(e.message, 5000, "error"))));
  sheetGrips();
  menuButton();
  el.querySelectorAll("[data-panel]").forEach((b) => (b.onclick = () => openPanel(b.dataset.panel)));
  el.querySelectorAll("[data-panel-close]").forEach((b) => (b.onclick = () => openPanel(null)));
  // a tap on the drawer under an open panel closes the panel (reader.css lets the taps through to it)
  $("#r-drawer").addEventListener("click", (e) => { if (R.panel) { e.preventDefault(); openPanel(null); } }, true);
  el.querySelectorAll("[data-ov]").forEach((b) => (b.onclick = () => ovToggle(b.dataset.ov)));
  el.querySelectorAll("[data-act]").forEach((b) => (b.onclick = () => ovAction(book.actions[+b.dataset.act])));
  el.querySelectorAll("[data-ov-unhide]").forEach((b) => (b.onclick = ovShowHidden));
  // number keys of an object come in number order, so the steps are spelled out
  const step = (steps, cur) => steps[(steps.indexOf(cur) + 1) % steps.length];
  el.querySelectorAll("[data-ov-look]").forEach((b) => (b.onclick = () => (b.dataset.ovLook === "opacity"
    ? ovSetStyle({ overlay_opacity: step([100, 75, 50, 25, 0], ovOpacity()) })  // from solid to see-through
    : ovSetStyle({ overlay_outline: cycle(OV_OUTLINE, ovOutline()) }))));
  ovApplyStyle();
  ovUpdateButtons();
  saySetup();
  if (opened) imgCall("bindDrawer", el);
  if (R.drawer) {
    if (panel && el.querySelector(`[data-panel-of="${CSS.escape(panel)}"]`)) openPanel(panel);
    if (focused) document.getElementById(focused)?.focus({ preventScroll: true });
  }
  topBarUpdate();
  scrollbarSpace();
  watchPointer();
  requestWakeLock();
  androidApp?.readerState(true, settings.reader_volume_keys !== false);  // keeps the screen on, takes the volume keys
}

/* the image reader shows page i (two side by side: pages from..i): the numbers, progress and overlays follow */
function pageShown(i, from = i, part = "") {
  R.page = Math.max(0, Math.min(+i, R.book.page_count - 1));
  R.from = Math.max(0, Math.min(+from, R.page));
  R.part = String(part || "").slice(0, 3);
  $("#reader .endcard")?.remove();
  updatePageUi();
  saveProgress();
  ovShow();
  topBarUpdate();
}

/* Moving the mouse over the pages brings the controls up (without the drawer) and keeps them up while
   it moves (each movement starts the "Hide controls after" countdown again), and a mouse that
   rests there hides its pointer while they're away. Only a real movement counts: the pointer has to
   get MOUSE_MOVE_PX away from where it last rested or the controls last hid, so a mouse that jitters
   by itself on its surface doesn't keep bringing them (or the pointer) back while you read. It's the
   distance from that point, so jitter that wanders back and forth never adds up. Dragging doesn't
   count, and neither does the moment just after the bars hid (a click that turned the page). */
const MOUSE_MOVE_PX = 8;
const MOUSE_AFTER_HIDE_MS = 600;
const mouse = { x: null, y: null, ax: null, ay: null, idle: null };

function mouseAnchor() { mouse.ax = mouse.x; mouse.ay = mouse.y; }

function watchPointer() {
  mouse.ax = mouse.ay = null;
  $("#r-pages").addEventListener("pointermove", (e) => {
    if (e.pointerType !== "mouse") return;
    mouse.x = e.clientX;
    mouse.y = e.clientY;
    if (mouse.ax === null || e.buttons) return mouseAnchor();  // first sight, or dragging
    if (Math.hypot(mouse.x - mouse.ax, mouse.y - mouse.ay) < MOUSE_MOVE_PX) return;
    mouseAnchor();
    // up: the countdown starts again, so a mouse that keeps moving keeps them up (#257)
    if (uiShown()) restartHideTimer();
    else if (performance.now() - (R.hiddenAt || 0) > MOUSE_AFTER_HIDE_MS) showUi();
    $("#reader").classList.remove("cursor-idle");
    clearTimeout(mouse.idle);
    mouse.idle = setTimeout(() => {
      $("#reader")?.classList.add("cursor-idle");
      mouseAnchor();  // it rests here now
    }, 2000);
  });
}

/* the pages on screen, in book order (two side by side, or one) */
function screenPages() {
  return Array.from({ length: R.page - R.from + 1 }, (_, k) => R.from + k);
}

function updatePageUi() {
  // two pages: "4–5"
  // a split double page: "12a", "12b"
  const num = R.from < R.page ? `${R.from + 1}–${R.page + 1}` : `${R.page + 1}${R.part || ""}`;
  $("#r-num").textContent = num;
  // filled part of the slider track (the browser only colours it natively in some engines)
  $("#r-slider").style.setProperty("--fill", `${R.book.page_count > 1 ? (R.page / (R.book.page_count - 1)) * 100 : 100}%`);
  $("#r-slider").value = R.page + 1;
  // the thin line along an edge: how far into this book you are
  Array.from($("#r-progress .rp-track").children).forEach((seg, i) => {
    seg.className = (i < R.from ? "read" : i <= R.page ? "read cur" : "") + (R.bm?.has(i) ? " bm" : "");
  });
  bookmarkButton();
}

/* ---------------- page thumbnails (#401) ----------------
   Small pictures of the pages, resized and cached by the server like every page (w=THUMB_W): above the
   slider while it's dragged (or a mouse is over it), and in the page grid (the page number, G, or Reading
   options → All pages), where a tap opens the page at once. */
const THUMB_W = 200;

/* a page's small picture; cropped like the reader shows the pages (Crop borders, #397) */
function thumbUrl(book, i) {
  const crop = R.img && imgCall("state")?.crop ? `&crop=${R.mode === "vertical" ? "sides" : "all"}` : "";
  return `/api/books/${book.id}/pages/${i}?v=${book.version}&w=${THUMB_W}${crop}`;
}

const SLIDER_THUMB = 18;  // the slider's thumb (reader.css): its middle travels the track less its own width

/* the page under a mouse at clientX on the slider, as a click there would open it */
function sliderPageAt(slider, clientX, pages) {
  const r = slider.getBoundingClientRect(), room = Math.max(1, r.width - SLIDER_THUMB);
  const frac = Math.max(0, Math.min(1, (clientX - r.left - SLIDER_THUMB / 2) / room));
  return Math.round(frac * (pages - 1));
}

/* the bubble above the slider: the number at once, the picture once the slider rests a moment (a fast
   drag doesn't ask for every page on the way) */
function sliderTip(slider, book) {
  const tip = $("#r-tip"), img = tip.querySelector("img"), num = tip.querySelector("b");
  let timer = null, hideTimer = null, at = -1;
  const hide = () => {
    clearTimeout(timer);
    clearTimeout(hideTimer);
    tip.hidden = true;
    at = -1;
  };
  return {
    show(p) {
      clearTimeout(hideTimer);
      const n = book.page_count, frac = n > 1 ? p / (n - 1) : 0;
      tip.style.left = `${SLIDER_THUMB / 2 + frac * (slider.clientWidth - SLIDER_THUMB)}px`;
      tip.hidden = false;
      num.textContent = fmtNum(p + 1);
      if (p === at) return;
      at = p;
      img.hidden = true;
      clearTimeout(timer);
      timer = setTimeout(() => {
        const url = thumbUrl(book, p);
        img.onload = () => { if (at === p) img.hidden = false; };
        if (img.src.endsWith(url) && img.complete && img.naturalWidth) img.hidden = false;  // no new load event
        else img.src = url;
      }, 120);
    },
    hide,
    // after the slider was let go or a key moved it: a moment to see where it went
    hideSoon() {
      clearTimeout(hideTimer);
      hideTimer = setTimeout(hide, 700);
    },
  };
}

/* the grid of every page, in a kit dialog (focus kept in it, Escape and the Android back close it).
   Two pages side by side: the pairs as the reader shows them. Right to left books read right to left.
   Arrows move, Enter opens. */
function openGrid() {
  const book = R.book;
  if (!book || R.own || !R.img || $("#r-grid") || !window.Alpine) return;
  setDrawer(false);
  const st = imgCall("state") || {};
  const groups = imgCall("groups") || Array.from({ length: book.page_count }, (_, i) => [i]);
  const rtl = R.mode === "paged" && (st.right_to_left ?? book.right_to_left !== false);
  const label = (g) => g.length > 1 ? `${fmtNum(g[0] + 1)}–${fmtNum(g[g.length - 1] + 1)}` : fmtNum(g[0] + 1);
  $("#reader").insertAdjacentHTML("beforeend", `
    <div class="modal page-grid" id="r-grid" x-data="{ open: false }" x-show="open" x-dialog="open = false">
      <div>
        <div class="sheet-head"><b>${esc(t("All pages"))}</b><div class="btn-row">
          <button class="btn small" data-close>${esc(t("Close"))}</button></div></div>
        <div class="pg-cells" dir="${rtl ? "rtl" : "ltr"}">${groups.map((g) => `
          <button class="pg-cell${g.length > 1 ? " pair" : ""}" data-p="${g[0]}"
            aria-label="${esc(t("Page {n}", { n: label(g) }))}${g.some((i) => R.bm?.has(i)) ? `, ${esc(t("Bookmarks"))}` : ""}"
            ${g.includes(R.from) ? 'aria-current="page"' : ""}>
            <span class="pg-pics" dir="${rtl ? "rtl" : "ltr"}">${g.map((i) => `<img loading="lazy" alt="" src="${thumbUrl(book, i)}">`).join("")}</span>
            <span class="pg-num">${label(g)}${g.some((i) => R.bm?.has(i)) ? ICONS.bookmarkOn : ""}</span>
          </button>`).join("")}
        </div>
      </div>
    </div>`);
  const el = $("#r-grid"), cells = [...el.querySelectorAll(".pg-cell")];
  let picked = false;
  const close = () => { Alpine.$data(el).open = false; };
  el.querySelector("[data-close]").onclick = close;
  cells.forEach((c) => (c.onclick = () => {
    picked = true;
    close();
    if (R.book === book) imgCall("goTo", +c.dataset.p);
  }));
  /* the cell in the row above or below (dir -1 / 1) nearest across: rows of pairs hold fewer cells */
  const vertical = (from, dir) => {
    const top = from.offsetTop, mid = from.offsetLeft + from.offsetWidth / 2;
    const rows = [...new Set(cells.map((c) => c.offsetTop))].sort((a, b) => a - b);
    const row = rows[rows.indexOf(top) + dir];
    if (row === undefined) return from;
    return cells.filter((c) => c.offsetTop === row)
      .reduce((a, c) => (Math.abs(c.offsetLeft + c.offsetWidth / 2 - mid) < Math.abs(a.offsetLeft + a.offsetWidth / 2 - mid) ? c : a));
  };
  el.querySelector(".pg-cells").addEventListener("keydown", (e) => {
    const i = cells.indexOf(document.activeElement);
    if (i < 0) return;
    const fwd = rtl ? -1 : 1, at = (k) => cells[Math.max(0, Math.min(cells.length - 1, k))];
    const to = { ArrowRight: () => at(i + fwd), ArrowLeft: () => at(i - fwd), ArrowDown: () => vertical(cells[i], 1),
      ArrowUp: () => vertical(cells[i], -1), Home: () => cells[0], End: () => cells[cells.length - 1] }[e.key];
    if (!to) return;
    e.preventDefault();
    to().focus();
  });
  el.addEventListener("kit-open", () => {
    const cur = el.querySelector('[aria-current="page"]') || cells[0];
    cur?.scrollIntoView({ block: "center" });
    cur?.focus({ preventScroll: true });
  }, { once: true });
  el.addEventListener("kit-closed", () => {
    // a page was picked: reading goes on, so Space turns the page, not the page number pressed again
    if (picked) document.activeElement?.blur();
    el.remove();
  }, { once: true });
  Alpine.initTree(el);
  Alpine.$data(el).open = true;
}

/* ---------------- bookmarks (#400) ----------------
   The bookmark button (in the bottom card, or B) marks the first page on screen, again: takes it away.
   Reading options → Bookmarks lists the book's, with a picture, the page and a note to write; a tap
   opens the page. Marked pages show on the progress line. Saved on the server, per person. */

async function loadBookmarks(book) {
  R.bm = new Map();
  try {
    for (const m of await api(`/api/books/${book.id}/bookmarks`)) R.bm.set(m.page, m);
  } catch {}  // no bookmarks shown is better than a reader that doesn't open
  if (R.book === book) bookmarksChanged();
}

function bookmarkButton() {
  const b = $("#r-bm");
  if (!b || b.hidden) return;
  const on = !!R.bm?.has(R.from);
  b.innerHTML = on ? ICONS.bookmarkOn : ICONS.bookmark;
  b.classList.toggle("on", on);
  b.setAttribute("aria-pressed", on);
  const label = on ? t("Remove the bookmark") : t("Bookmark this page");
  b.setAttribute("aria-label", label);
  b.title = label + ReaderKeys.hint("bookmark");
}

async function toggleBookmark() {
  const book = R.book, page = R.from;
  if (!book || !R.bm || $("#r-bm")?.hidden) return;
  restartHideTimer();
  const url = `/api/books/${book.id}/bookmarks/${page}`;
  try {
    if (R.bm.has(page)) {
      await api(url, { method: "DELETE" });
      R.bm.delete(page);
      toast(t("Bookmark on page {n} removed", { n: fmtNum(page + 1) }));
    } else {
      R.bm.set(page, await api(url, { method: "PUT", body: {} }));
      toast(t("Page {n} bookmarked. Add a note in Reading options → Bookmarks", { n: fmtNum(page + 1) }));
    }
  } catch (e) {
    toast(e.message, 5000, "error");
  }
  if (R.book === book) bookmarksChanged();
}

/* the button, the count, the progress line and the list say what's marked now */
function bookmarksChanged() {
  updatePageUi();
  const count = $("#r-bm-count");
  if (count) count.textContent = R.bm.size ? fmtNum(R.bm.size) : "";
  const list = $("#r-bm-list"), book = R.book;
  if (!list || !book) return;
  if (!R.bm.size) {
    list.innerHTML = `<p class="d-hint">${esc(t("No bookmarks in this book yet. The bookmark button next to the options button marks the page you're on."))}</p>`;
    return;
  }
  list.innerHTML = [...R.bm.values()].sort((a, b) => a.page - b.page).map((m) => `
    <div class="bm-item" data-page="${m.page}">
      <button class="bm-go" aria-label="${esc(t("Go to page {n}", { n: fmtNum(m.page + 1) }))}">
        <img loading="lazy" alt="" src="/api/books/${book.id}/pages/${m.page}?v=${book.version}&w=200">
        <span>${esc(t("Page {n}", { n: fmtNum(m.page + 1) }))}${m.moved
          ? `<small>${esc(t("The file changed since: the page may have moved"))}</small>` : ""}</span>
      </button>
      <input class="bm-note" maxlength="500" value="${esc(m.note)}" placeholder="${esc(t("Add a note"))}"
        aria-label="${esc(t("Note for page {n}", { n: fmtNum(m.page + 1) }))}">
      <button class="icon bm-del" aria-label="${esc(t("Remove the bookmark on page {n}", { n: fmtNum(m.page + 1) }))}"
        title="${esc(t("Remove"))}">${ICONS.close}</button>
    </div>`).join("");
  list.querySelectorAll(".bm-item").forEach((row) => {
    const page = +row.dataset.page, url = `/api/books/${book.id}/bookmarks/${page}`;
    row.querySelector(".bm-go").onclick = () => {
      setDrawer(false);
      imgCall("goTo", page);
    };
    row.querySelector(".bm-note").onchange = async (e) => {
      try {
        R.bm.set(page, await api(url, { method: "PUT", body: { note: e.target.value } }));
        toast(t("Note saved"));
      } catch (err) {
        toast(err.message, 5000, "error");
      }
    };
    row.querySelector(".bm-del").onclick = async () => {
      try {
        await api(url, { method: "DELETE" });
        R.bm.delete(page);
        if (R.book === book) bookmarksChanged();
      } catch (err) {
        toast(err.message, 5000, "error");
      }
    };
  });
}

function showEndCard() {
  saveProgress(true);
  const el = $("#reader");
  if ($("#reader .endcard")) {  // second tap at the end: continue to next book
    if (R.book.next) location.replace(bookUrl(R.book.next.id, 0));
    return;
  }
  // a plugin's order (a reading list): its end, and what it is
  const last = R.book.follows ? t("This was the last book in {list}.", { list: R.book.follows })
    : t("This was the last book in the series.");
  el.insertAdjacentHTML("beforeend", `<div class="endcard">
    <p>${esc(t("End of {book}", { book: R.book.label }))}</p>
    ${R.book.follows && R.book.next ? `<p class="muted">${esc(t("Reading through {list}", { list: R.book.follows }))}</p>` : ""}
    ${R.book.next ? `<button class="btn primary" id="end-next">${esc(t("Next: {book}", { book: R.book.next.label }))}</button>`
      : `<p class="muted">${esc(last)}</p>`}
    <a class="btn" href="#/series/${R.book.series_id}">${esc(t("Back to series"))}</a></div>`);
  $("#end-next")?.addEventListener("click", (e) => {
    e.stopPropagation();
    location.replace(bookUrl(R.book.next.id, 0));
  });
  $("#reader .endcard").addEventListener("click", (e) => {
    if (e.target.classList.contains("endcard")) e.currentTarget.remove();
  });
}

/* ---------------- plugin overlays ----------------
   A plugin with an overlay (e.g. a translator) draws boxes over pages. Each one is a toggle in the
   drawer, remembered per series on this device. The server answers per page with layers of boxes
   whose positions are fractions of the page; a layer still `pending` is asked for again a little
   later, while that page is still being read. The image reader says which element shows a page
   (pageBox); a layer next to it copies its box and transform (zoom, pan, swipe, slide), so it moves
   with the page without the reader knowing about overlays. */

const OV_RETRY_MS = 2500;

function ovReset(book) {
  if (R.ov) {
    R.ov.observers.forEach((o) => o.disconnect());
    R.ov.timers.forEach((t) => clearTimeout(t));
  }
  R.ov = !book ? null : {
    on: book.overlays.map((o) => o.plugin).filter((p) => ovSaved(book, p)),
    pages: new Map(),     // page -> {layers, done}
    loading: new Set(), timers: new Map(), observers: [],
    layers: new WeakMap(),  // the reader's page element -> the layer that follows it
  };
}

function ovKey(book, plugin) { return `overlay:${plugin}:${book.series_id}`; }
function ovSaved(book, plugin) {
  try { return localStorage.getItem(ovKey(book, plugin)) === "1"; } catch { return false; }
}

function ovToggle(plugin) {
  const on = !R.ov.on.includes(plugin);
  try { localStorage.setItem(ovKey(R.book, plugin), on ? "1" : "0"); } catch {}
  R.ov.on = on ? [...R.ov.on, plugin] : R.ov.on.filter((p) => p !== plugin);
  ovForget();
  ovUpdateButtons();
}

/* drop what was loaded (the toggles changed, or a plugin button may have changed the pages) */
function ovForget() {
  R.ov.timers.forEach((t) => clearTimeout(t));
  R.ov.timers.clear();
  R.ov.pages.clear();
  $("#reader").querySelectorAll(".ov-layer").forEach((l) => (l.innerHTML = ""));
  ovShow();
}

function ovUpdateButtons() {
  const el = $("#reader");
  el.querySelectorAll("[data-ov]").forEach((b) => {
    const on = R.ov.on.includes(b.dataset.ov);
    b.classList.toggle("on", on);
    b.setAttribute("aria-pressed", on);
    b.querySelector("b").textContent = on ? t("On") : t("Off");
  });
  // the plugin's row in the drawer says whether its overlay is on
  el.querySelectorAll("[data-ov-state]").forEach((b) => {
    if (!b.dataset.ovState) return;
    const on = R.ov.on.includes(b.dataset.ovState);
    b.textContent = on ? t("On") : t("Off");
    b.parentElement.classList.toggle("on", on);
  });
  // how the boxes look, and hidden boxes: only while an overlay is on (the settings are for all of them)
  const any = R.ov.on.length > 0, n = R.book.hidden_boxes || 0;
  el.querySelectorAll("[data-ov-look-head]").forEach((h) => (h.hidden = !any));
  el.querySelectorAll("[data-ov-look]").forEach((b) => {
    b.hidden = !any;
    b.querySelector("b").textContent = b.dataset.ovLook === "opacity" ? OV_OPACITY[ovOpacity()] : OV_OUTLINE[ovOutline()];
  });
  el.querySelectorAll("[data-ov-unhide]").forEach((b) => {
    b.hidden = !n || !any;
    b.querySelector("span").textContent = tn("Show {n} hidden box", "Show {n} hidden boxes", n);
  });
  sayButtons();
}

/* the box look from the reader settings, kept to the values the reader knows */
function ovOpacity() {
  const v = +settings.overlay_opacity;
  return v in OV_OPACITY ? v : 100;
}
function ovOutline() { return settings.overlay_outline in OV_OUTLINE ? settings.overlay_outline : "off"; }

/* CSS variables on the reader, which reader.css uses for every overlay box */
function ovApplyStyle() {
  const el = $("#reader");
  el.style.setProperty("--ov-bg-opacity", ovOpacity() / 100);
  el.style.setProperty("--ov-text-stroke", OV_STROKE[ovOutline()]);
}

/* the drawer changed the look: saved as a reader setting, applied at once (the outline changes
   how much text fits, so the boxes are fitted again) */
function ovSetStyle(change) {
  saveSettings(change);
  ovApplyStyle();
  ovUpdateButtons();
  $("#reader").querySelectorAll(".ov-layer").forEach(ovFit);
  restartHideTimer();
}

/* what is being read, for plugin scripts (MangaVibe.reader.where()); null while the reader is closed */
function where() {
  return R.book ? { book: R.book.id, series: R.book.series_id, page: R.page, pages: R.book.page_count,
    plugins_off: R.book.plugins_off || [] } : null;  // for MangaVibe.worksOn()
}

/* draw the pages' overlays again (MangaVibe.reader.redraw()): a plugin's script changed what its
   page_overlay() gives, e.g. in an editor of its own */
function redraw() {
  if (R.ov) ovForget();
}

/* ---------------- the reader from a script (MangaVibe.reader, Plugin API 13) ----------------
   What a person does with taps and keys, for remote control (the MCP plugin) and voice control: each
   does what the matching button does. */

/* all there is to know about the open book, or null */
function state() {
  if (!R.book) return null;
  const b = R.book, on = R.ov?.on || [];
  return { ...where(), label: b.label, series_title: b.series_title, mode: R.mode,
    fit: (R.img && imgCall("state")?.fit) || settings.reader_fit || "screen",
    zoom: (R.img && imgCall("state")?.zoom) || 1,
    auto_scroll: !!(R.img && imgCall("state")?.auto_scroll),
    modes: R.own ? [] : imgModes(), options_open: R.drawer, panel: R.panel,
    at_end: !!$("#reader .endcard"), fullscreen: !!document.fullscreenElement,
    previous: b.prev ? { book: b.prev.id, label: b.prev.label } : null,
    next: b.next ? { book: b.next.id, label: b.next.label } : null,
    // what plugins put in the reading options: an overlay to switch on and off, buttons
    plugins: drawerPlugins(b).map((p) => ({ plugin: p.id, name: p.name,
      overlay: p.overlay ? { label: p.overlay.label, on: on.includes(p.id) } : null,
      buttons: p.actions.map((i) => ({ key: b.actions[i].key, label: b.actions[i].label })) })) };
}

/* the next or previous page, like → and ← (vertical mode: the next page's top). At the last page,
   forward shows the end card; forward again there goes on to the next book */
function step(forward) {
  if (!R.book) return false;
  if (R.own) return ownCall("step", forward) !== false;
  return imgCall("step", forward) !== false;
}

/* another book of the series: "next", "previous" or a book id; page from 0 (default: the start, or the
   saved place for an id) */
function openBook(which, page = null) {
  if (!R.book) return false;
  const id = which === "next" ? R.book.next?.id : which === "previous" ? R.book.prev?.id : +which;
  if (!id) return false;
  saveProgress(true);
  location.replace(bookUrl(id, page !== null ? page : which === "next" ? 0 : null));
  return true;
}

/* the reader's address for book `id` (page: where to open, null: where it was left), keeping the order
   the book being read follows (`keep`, e.g. list=5: a reading list, Plugin API 59) */
function bookUrl(id, page = null, book = R.book) {
  const q = new URLSearchParams(book?.keep || "");
  if (page !== null) q.set("page", page);
  const qs = q.toString();
  return `#/read/${id}${qs ? "?" + qs : ""}`;
}

/* the reader's address's query without the place (page, continue): what the book is read through (e.g. list=5) */
function readerQuery() {
  const q = new URLSearchParams(location.hash.split("?")[1] || "");
  q.delete("page");
  q.delete("continue");
  return q.toString();
}

/* paged or vertical: the series' own mode, as the drawer's mode button sets it (admins). The image
   reader's setMode() switches without opening the book again, if it has one. */
async function setMode(mode) {
  if (!R.book || R.own || !imgModes().includes(mode)) return false;
  if (mode !== R.mode) {
    await api(`/api/series/${R.book.series_id}`, { method: "PATCH", body: { reader_mode: mode } });
    saveProgress(true);
    await openReader(R.book.id, R.page);
  }
  return true;
}

/* zoom the page to scale s around the screen point (x, y), the middle if left out (Plugin API 41, e.g.
   eye control); s 1 is the fitted page. false in vertical mode, with the zoom locked, or when the image
   reader has no zoomTo() */
function zoom(s, x, y, animate = true) {
  if (!R.book || R.own) return false;
  return imgCall("zoomTo", +s, x ?? innerWidth / 2, y ?? innerHeight / 2, animate) === true;
}

/* move the page by (dx, dy) pixels (vertical mode: scroll by dy); { x, y } is how far it really moved,
   0 at an edge. false when it can't move (no book, the zoom locked, no panBy() in the image reader) */
function pan(dx, dy, animate = false) {
  if (!R.book || R.own) return false;
  return imgCall("panBy", +dx || 0, +dy || 0, animate) || false;
}

/* vertical mode's auto-scroll (#399, Plugin API 55): on or off, and the speed step 1–10 when given.
   false when it can't (no book, paged mode, a plugin's own reader, an image reader without it) */
function autoScroll(on = true, speed = null) {
  if (!R.book || R.own) return false;
  return imgCall("autoScroll", !!on, speed) === true;
}

/* open or close the reading options (the drawer), with the bars */
function options(open) {
  if (!R.book) return false;
  if (R.own) return ownCall("options", open) !== false;
  if (open) openMenu(); else setDrawer(false);
  return true;
}

/* a plugin's overlay on or off (on: true/false, or null to switch it) */
function overlay(plugin, on = null) {
  if (!R.book || R.own || !R.book.overlays.some((o) => o.plugin === plugin)) return false;
  if (on === null || on !== R.ov.on.includes(plugin)) ovToggle(plugin);
  return true;
}

/* press one of a plugin's buttons (book_actions); its script may handle it in the page */
async function press(plugin, key) {
  const a = R.book?.actions.find((x) => x.plugin === plugin && x.key === key);
  if (!a) return false;
  await ovAction(a);
  return true;
}

/* open the reader again, e.g. after its settings changed elsewhere */
async function refresh() {
  if (!R.book) return false;
  saveProgress(true);
  await openReader(R.book.id, R.page);
  return true;
}

async function ovAction(a) {
  if (a.confirm && !await confirmAction(a)) return;
  try {
    // the plugin's own script may do the button's work in the page (its "book-action" handler says
    // so by returning true), e.g. open an editor: then the server isn't asked
    if ((await emitPlugins("book-action", [a.key, where()], { only: a.plugin })).length) return;
    await showActionResult(await api(`/api/books/${R.book.id}/actions/${a.plugin}/${a.key}`, { method: "POST" }));
  } catch (e) { toast(e.message, 6000, "error"); }
  if (R.ov) ovForget();
}

/* pages whose overlay is wanted now: the pages being read and the next one (vertical: also the previous) */
function ovWanted(i) {
  return R.mode === "vertical" ? Math.abs(i - R.page) <= 1 : i >= R.from && i <= R.page + 1;
}

function ovShow() {
  if (!R.ov) return;
  ovStatus();
  if (!R.ov.on.length) return;
  for (let i = R.from - 1; i <= R.page + 1; i++) {
    if (i >= 0 && i < R.book.page_count && ovWanted(i)) ovLoad(i);
  }
  // the layer may still show the previous page (one picture that changes its page)
  for (const i of screenPages()) ovDraw(i);
}

async function ovLoad(i) {
  const ov = R.ov, book = R.book;
  if (ov.pages.get(i)?.done) return ovDraw(i);
  if (ov.loading.has(i)) return;
  ov.loading.add(i);
  let data = null;
  try { data = await api(`/api/books/${book.id}/overlays/${i}?plugins=${encodeURIComponent(ov.on.join(","))}`); }
  catch {}
  ov.loading.delete(i);
  if (R.ov !== ov) return;  // another book, or the toggles changed meanwhile
  const layers = data ? data.layers : [{ pending: true, message: t("Can't reach MangaVibe"), boxes: [] }];
  const done = layers.every((l) => !l.pending);
  ov.pages.set(i, { layers, done });
  ovDraw(i);
  if (i >= R.from && i <= R.page) ovStatus();
  if (!done) {
    clearTimeout(ov.timers.get(i));
    ov.timers.set(i, setTimeout(() => {
      ov.timers.delete(i);
      if (R.ov === ov && ovWanted(i)) ovLoad(i);
    }, OV_RETRY_MS));
  }
}

/* the layer over the element that shows page i (made the first time), or null: not on screen */
function ovLayer(i) {
  const el = imgCall("pageBox", i);
  if (!el || !el.isConnected) return null;
  let layer = R.ov.layers.get(el);
  if (!layer || !layer.isConnected) {
    layer = document.createElement("div");
    layer.className = "ov-layer";
    el.after(layer);
    R.ov.layers.set(el, layer);
    ovFollow(el, layer);
  }
  return layer;
}

function ovDraw(i) {
  if (!R.ov) return;
  const layer = ovLayer(i);
  if (!layer) return;
  const layers = R.ov.pages.get(i)?.layers || [];
  const pct = (v) => `${(v * 100).toFixed(3)}%`;  // CSS, not text: not the page's language
  const hideLabel = esc(t("Hide this box"));
  // only plain class names from plugins: letters, digits, - and _
  const cls = (s) => s.split(/\s+/).filter((c) => /^[\w-]+$/.test(c)).join(" ");
  layer.innerHTML = layers.flatMap((l) => l.boxes.filter((b) => !b.hidden).map((b) =>
    `<div class="ov-box ov-${esc(l.plugin)} ${cls(b.cls)}" data-plugin="${esc(l.plugin)}" style="left:${pct(b.x)};top:${pct(b.y)};`
    + `width:${pct(b.w)};height:${pct(b.h)}"${b.title ? ` title="${esc(b.title)}"` : ""}>`
    + `<span>${esc(b.text)}</span>`
    // the × goes to the corner away from the nearer screen edge: the title bar is at the top, the
    // controls card at the bottom, and either would cover it
    + `<button class="ov-hide${b.y + b.h / 2 < 0.5 ? " low" : ""}" data-plugin="${esc(l.plugin)}" data-box="${esc(b.id)}" `
    + `aria-label="${hideLabel}" title="${hideLabel}">×</button></div>`)).join("");
  // the × must not count as a tap on the page (turning it or toggling the controls)
  layer.querySelectorAll(".ov-hide").forEach((btn) => {
    for (const type of ["pointerdown", "pointerup", "click"]) btn.addEventListener(type, (e) => e.stopPropagation());
    btn.onclick = (e) => { e.stopPropagation(); ovHide(i, btn.dataset.plugin, btn.dataset.box); };
  });
  ovFit(layer);
}

/* the owner hid one box: gone at once, remembered on the server (all devices) */
async function ovHide(i, plugin, box) {
  const entry = R.ov.pages.get(i);
  const b = entry?.layers.find((l) => l.plugin === plugin)?.boxes.find((x) => x.id === box);
  if (b) b.hidden = true;
  ovDraw(i);
  restartHideTimer();
  try {
    const r = await api(`/api/books/${R.book.id}/overlays/${i}/hidden`, { method: "PUT", body: { plugin, box, hidden: true } });
    R.book.hidden_boxes = r.hidden_boxes;
    ovUpdateButtons();
    toast(t("Box hidden. Reader options → Show hidden boxes brings it back."));
  } catch (e) {
    if (b) b.hidden = false;
    ovDraw(i);
    toast(e.message, 6000, "error");
  }
}

async function ovShowHidden() {
  try {
    await api(`/api/books/${R.book.id}/overlays/hidden`, { method: "DELETE" });
    R.book.hidden_boxes = 0;
    ovUpdateButtons();
    ovForget();
  } catch (e) { toast(e.message, 6000, "error"); }
}

/* the largest font size at which each box's text fits inside it */
function ovFit(layer) {
  for (const box of layer.children) {
    const span = box.firstChild;
    const h = box.clientHeight, w = box.clientWidth;
    if (!h || !w) continue;  // not laid out yet (image still loading): the resize watcher calls again
    let lo = 5, hi = Math.max(6, Math.min(h * 0.6, 64));
    for (let n = 0; n < 7; n++) {
      const mid = (lo + hi) / 2;
      box.style.fontSize = `${mid}px`;
      if (span.offsetHeight <= h && span.scrollWidth <= w) lo = mid; else hi = mid;
    }
    box.style.fontSize = `${lo}px`;
  }
}

/* keep the layer exactly over the page's element: same box, same transform, same fade */
function ovFollow(el, layer) {
  const follow = () => {
    Object.assign(layer.style, { left: `${el.offsetLeft}px`, top: `${el.offsetTop}px`,
      width: `${el.offsetWidth}px`, height: `${el.offsetHeight}px`,
      transform: el.style.transform, transition: el.style.transition, opacity: el.style.opacity });
  };
  const mo = new MutationObserver(follow);
  mo.observe(el, { attributes: true, attributeFilter: ["style", "src"] });
  const ro = new ResizeObserver(() => { follow(); ovFit(layer); });
  ro.observe(el);
  R.ov.observers.push(mo, ro);
  follow();
}

/* the overlays of the pages on screen, in order (undefined: not loaded yet) */
function screenEntries() {
  return R.ov?.on.length ? screenPages().map((i) => R.ov.pages.get(i)) : [];
}

/* the text of the pages on screen, or "" until all of them are there */
function screenText(entries) {
  return entries.length && entries.every((e) => e?.done) ? entries.map(pageText).filter(Boolean).join("\n\n") : "";
}

/* the small line at the top: what the overlay of the current page (or pages) is doing */
function ovStatus() {
  const el = $("#r-ov-status");
  if (!el) return;
  const entries = screenEntries(), loaded = entries.filter(Boolean);
  const msg = loaded.flatMap((e) => e.layers.map((l) => l.message || (l.pending ? t("Working…") : ""))).filter(Boolean)[0];
  el.hidden = !msg;
  el.textContent = msg || "";
  el.classList.toggle("busy", loaded.some((e) => !e.done));
  // the plugins' quiet line about the page: in the top bar, so it only shows with the controls
  const note = $("#r-ov-note");
  if (note) {
    const text = [...new Set(loaded.flatMap((e) => e.layers.map((l) => l.note)).filter(Boolean))].join(" · ");
    note.hidden = !text;
    note.textContent = text;
  }
  // screen readers announce the page's text once it's there (not while read aloud speaks it already)
  const live = $("#r-live"), said = !S.on ? screenText(entries) : "";
  if (live && live.textContent !== said) live.textContent = said;
  sayUpdate();
}

addEventListener("resize", () => {
  if (R.ov) $("#reader").querySelectorAll(".ov-layer").forEach(ovFit);
});

/* ---------------- read aloud ----------------
   Reads the text a plugin gives for the page (its `speech`, or else the text of its boxes) with the
   device's voice: the browser's speech synthesis, or Android's own text-to-speech in the app (its web
   view has none). Remembered on this device, and needs an overlay switched on. With "Turn pages by
   itself", the next page comes once a page is read, and after the last page the next chapter: a book
   to listen to. Screen reader users can leave it off: #r-live hands them the same text. */

const RATE_STEPS = [0.75, 1, 1.25, 1.5, 2];
const S = (() => {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem("reader-speech") || "{}") || {}; } catch {}
  return { on: !!saved.on, turn: !!saved.turn, voice: String(saved.voice || ""),
    rate: RATE_STEPS.includes(saved.rate) ? saved.rate : 1,
    key: null,        // "book:page" being read (or read): each page is read once
    run: 0,           // goes up with every stop, so callbacks of an older reading are ignored
    blocked: false,   // the browser wanted a tap first
    speech: null,     // what is being read: {parts, done, part} (part: the one being read now)
    turnTimer: null, androidDone: null, androidFrom: 0 };
})();

function saySave() {
  try { localStorage.setItem("reader-speech", JSON.stringify({ on: S.on, turn: S.turn, voice: S.voice, rate: S.rate })); } catch {}
}

/* the app (from the version with a speak() bridge) or a browser with speech synthesis */
function canSpeak() { return androidApp ? !!androidApp.speak : "speechSynthesis" in window; }

/* the read aloud controls: in the panel of every plugin with an overlay (they're one setting for all) */
function sayAll(kind) { return [...$("#reader").querySelectorAll(`[data-say="${kind}"]`)]; }

function saySetup() {
  sayAll("on").forEach((b) => (b.onclick = () => {
    S.on = !S.on;
    saySave();
    sayStop();
    S.key = null;
    sayButtons();
    ovStatus();  // starts reading the page (this tap lets the browser speak)
    restartHideTimer();
  }));
  sayAll("rate").forEach((b) => (b.onclick = () => {
    S.rate = RATE_STEPS[(RATE_STEPS.indexOf(S.rate) + 1) % RATE_STEPS.length];
    saySave();
    sayButtons();
    restartHideTimer();
    sayAgain();  // at once, from the line being read
  }));
  sayAll("turn").forEach((b) => (b.onclick = () => {
    S.turn = !S.turn;
    saySave();
    sayButtons();
    restartHideTimer();
    if (S.turn && S.finished === S.key) sayDone(S.key);  // the page was already read: go on now
  }));
  sayAll("voice").forEach((row) => (row.querySelector("select").onchange = (e) => {
    S.voice = e.target.value;
    saySave();
    sayButtons();
    sayAgain();  // at once, from the line being read
  }));
  sayButtons();
}

function sayButtons() {
  const toggle = (el, on) => {
    el.classList.toggle("on", on);
    el.setAttribute("aria-pressed", on);
    el.querySelector("b").textContent = on ? t("On") : t("Off");
  };
  sayAll("on").forEach((b) => toggle(b, S.on));
  // nothing to read while no overlay is on: say how to get some
  sayAll("hint").forEach((h) => (h.hidden = !S.on || !!R.ov?.on.length));
  sayAll("rate").forEach((b) => {
    b.hidden = !S.on;
    b.querySelector("b").textContent = `${S.rate}×`;
  });
  sayAll("turn").forEach((b) => {
    b.hidden = !S.on;
    toggle(b, S.turn);
  });
  // the app uses the phone's text-to-speech voice (Android settings → Text-to-speech)
  sayAll("voice").forEach((row) => {
    row.hidden = !S.on || !!androidApp;
    if (!row.hidden) sayVoices(row);
  });
}

function sayVoices(row) {
  const sel = row.querySelector("select");
  const voices = speechSynthesis.getVoices();
  sel.innerHTML = `<option value="">${esc(t("Device default"))}</option>` + voices.map((v) =>
    `<option value="${esc(v.voiceURI)}">${esc(v.name)} (${esc(v.lang)})</option>`).join("");
  sel.value = voices.some((v) => v.voiceURI === S.voice) ? S.voice : "";
  row.querySelector("span").textContent = sel.selectedOptions[0]?.textContent || t("Device default");
}
if (!androidApp && "speechSynthesis" in window) {
  speechSynthesis.addEventListener?.("voiceschanged", () => { if (R.book) sayButtons(); });  // the list comes late
}

/* the page as text: each overlay's `speech`, or the text of its boxes in their order */
function pageText(entry) {
  return (entry?.layers || []).map((l) => l.speech
    || l.boxes.filter((b) => !b.hidden).map((b) => b.text).filter(Boolean).join("\n")).filter(Boolean).join("\n\n");
}

/* read the current page if it's there and wasn't read yet (called whenever the page or its overlay changes) */
function sayUpdate() {
  if (!S.on || !R.book || !R.ov?.on.length) {
    if (S.key !== null) { sayStop(); S.key = null; }
    return;
  }
  if (S.blocked) return;
  const key = `${R.book.id}:${screenPages().join("-")}`;  // two pages side by side: both, in order
  if (S.key === key) return;
  sayStop();                 // another page: the old one stops at once
  const entries = screenEntries();
  if (!entries.every((e) => e?.done)) return;  // still being worked on: called again when it's there
  S.key = key;
  const text = screenText(entries);
  const problem = [...new Set(entries.flatMap((e) => e.layers.map((l) => l.message)).filter(Boolean))].join(". ");
  if (text) speak(text, () => sayDone(key));
  else if (problem) speak(problem, () => {});  // e.g. "set the server": said, and the page stays
  else sayDone(key);         // nothing to read on this page
}

/* read `text`, then call `done`. It's read in parts (lines), and the part being read is remembered,
   so a change of speed or voice can carry on from there (sayAgain) */
function speak(text, done) {
  S.speech = { parts: sayParts(text), done, part: 0 };
  speakFrom(0);
}

function speakFrom(start) {
  const sp = S.speech, run = S.run;
  const finish = () => {
    if (S.run !== run) return;
    S.speech = null;
    sp.done();
  };
  const parts = sp.parts.slice(start);
  if (androidApp) {
    // one line per part: the app reads them in turn, says which one starts (speaking) and when all are done (spoke)
    S.androidDone = finish;
    S.androidFrom = start;
    androidApp.speak(run, parts.join("\n"), S.rate);
    return;
  }
  const voice = speechSynthesis.getVoices().find((v) => v.voiceURI === S.voice);
  // in short parts: some browsers (Chrome) stop a long utterance after about 15 seconds
  parts.forEach((part, j) => {
    const u = new SpeechSynthesisUtterance(part);
    u.rate = S.rate;
    if (voice) { u.voice = voice; u.lang = voice.lang; }
    u.onstart = () => { if (S.run === run) sp.part = start + j; };
    if (j === parts.length - 1) u.onend = finish;
    u.onerror = (e) => {
      if (S.run !== run) return;
      if (e.error === "not-allowed") {  // no tap on this page yet: wait for one
        S.blocked = true;
        S.key = null;
        toast(t("Tap the page to start reading aloud"));
      } else if (e.error !== "interrupted" && e.error !== "canceled") {
        speechSynthesis.cancel();  // the rest of this page too
        finish();                  // and go on as if it was read (the next page, with Turn pages by itself)
      }
    };
    speechSynthesis.speak(u);
  });
}

/* the speed or voice changed: what is being read goes on from the part it was at, the new way */
function sayAgain() {
  const sp = S.speech;
  if (!sp) return;  // nothing being read
  sayStop();
  S.speech = sp;
  speakFrom(sp.part);
}

/* lines, and long lines cut after a sentence (or a comma) */
function sayParts(text) {
  const out = [];
  for (const line of text.split(/\n+/)) {
    let rest = line.trim();
    while (rest.length > 200) {
      const cut = Math.max(...[". ", "! ", "? ", "; ", ", "].map((s) => rest.lastIndexOf(s, 200)));
      const at = cut > 40 ? cut + 1 : 200;
      out.push(rest.slice(0, at));
      rest = rest.slice(at).trim();
    }
    if (rest) out.push(rest);
  }
  return out;
}

/* a page was read to the end: with "Turn pages by itself", on to the next page (or chapter) */
function sayDone(key) {
  S.finished = key;
  if (!S.turn || S.key !== key) return;
  clearTimeout(S.turnTimer);
  S.turnTimer = setTimeout(() => {
    if (!S.on || !S.turn || S.key !== key || !R.book) return;
    if (R.page < R.book.page_count - 1) imgCall("step", true);
    else if (R.book.next) location.replace(bookUrl(R.book.next.id, 0));
  }, 900);
}

function sayStop() {
  S.run++;
  S.speech = null;
  clearTimeout(S.turnTimer);
  if (androidApp) androidApp.stopSpeaking?.();
  else if ("speechSynthesis" in window) speechSynthesis.cancel();
}

/* the Android app finished reading (its text-to-speech calls MangaVibeApp.spoke) */
function spoke(run) {
  if (run === S.run) S.androidDone?.();
}

/* the Android app started part `i` of what it was given (MangaVibeApp.speaking) */
function speaking(run, i) {
  if (run === S.run && S.speech) S.speech.part = S.androidFrom + i;
}

// the browser refused to speak before a tap: the next tap or key starts it
for (const type of ["pointerup", "keydown"]) {
  document.addEventListener(type, () => {
    if (S.blocked && R.book) { S.blocked = false; sayUpdate(); }
  }, true);
}

/* ---------------- controls: show/hide, auto-hide after a few seconds ----------------
   A tap/click in the middle shows the bars (the options open from their button); the next one hides them
   again, and so does turning the page. Otherwise they hide on their own after `reader_autohide`
   seconds (0 = never). Any use of the bars restarts the countdown, and they wait while
   the slider is held, the mouse is over them, or a dropdown has focus. */

function uiShown() { return !$("#reader").classList.contains("ui-hidden"); }

/* the bars and the reading options together (MangaVibe.reader.options()) */
function openMenu() {
  showUi();
  setDrawer(true);
}

/* a tap on the page that doesn't turn it: the bars, or away with them if they're up. A tap beside the
   open options closed those already (ctl.tap). ui-tapped: brought up on purpose, not by a mouse moving
   past, so the image reader's auto-scroll holds until they're away. */
function toggleMenu() {
  if (uiShown()) return hideUi();
  showUi();
  $("#reader").classList.add("ui-tapped");
}

function showUi() {
  $("#reader").classList.remove("ui-hidden");
  restartHideTimer();
}

function hideUi() {
  clearTimeout(R.hideTimer);
  $("#reader").classList.add("ui-hidden");
  $("#reader").classList.remove("ui-tapped");
  R.hiddenAt = performance.now();
  mouseAnchor();  // the mouse has to move away from here to bring them back (watchPointer)
  // hidden bars must not keep focus, or arrow keys would still change a dropdown/slider
  if (inChrome(document.activeElement)) document.activeElement.blur();
}

function inChrome(el) { return !!el?.closest?.("#reader .chrome, #reader .drawer, #reader .d-panel"); }

/* the reading options' "Hide controls after": the same choices as Settings → Reader. The options are
   only written again when they change (a saved time not in the list comes or goes), so a select being
   stepped through with the keyboard keeps its place. */
function autohidePicker() {
  const sel = $("#r-autohide");
  if (!sel) return;
  const secs = +settings.reader_autohide, cur = secs > 0 ? String(secs) : "0", options = autohideOptions(cur);
  const values = options.map(([v]) => v).join(" ");
  if (sel.dataset.values !== values) {
    sel.innerHTML = options.map(([v, text]) => `<option value="${v}">${esc(text)}</option>`).join("");
    sel.dataset.values = values;
  }
  sel.value = cur;
  $("#r-autohide-label").textContent = options.find(([v]) => v === cur)[1];
}

/* a time picked there: used at once, saved a moment later (only the last one, when it's stepped through
   with the arrow keys). A save that fails puts back the time saved before. */
const autohideSave = { timer: null, saved: null };
function pickAutohide(secs) {
  if (autohideSave.timer === null) autohideSave.saved = settings.reader_autohide;
  settings.reader_autohide = secs;
  autohidePicker();
  clearTimeout(autohideSave.timer);
  autohideSave.timer = setTimeout(async () => {
    autohideSave.timer = null;
    const before = autohideSave.saved;
    if (await saveSettings({ reader_autohide: secs })) return;
    if (settings.reader_autohide === secs && autohideSave.timer === null) {  // nothing picked since
      settings.reader_autohide = before;
      autohidePicker();
      restartHideTimer();
    }
  }, 400);
}

function restartHideTimer() {
  clearTimeout(R.hideTimer);
  const secs = +settings.reader_autohide;
  if (!R.book || !uiShown() || !(secs > 0)) return;
  R.hideTimer = setTimeout(() => {
    if (!R.book || !uiShown()) return;
    if (controlsBusy()) return restartHideTimer();  // check again later
    hideUi();
  }, secs * 1000);
}

/* someone is using the bars right now: don't pull them away */
function controlsBusy() {
  const a = document.activeElement;
  return R.drawer || R.sliding || R.hovering || (inChrome(a) && a.tagName === "SELECT");
}

// any interaction with the bars restarts the countdown (listeners on document: #reader is re-rendered)
for (const type of ["pointerdown", "pointermove", "wheel", "keydown", "input", "change", "focusin"]) {
  document.addEventListener(type, (e) => { if (inChrome(e.target)) restartHideTimer(); },
    { passive: true, capture: true });
}
document.addEventListener("pointerdown", (e) => {
  if (e.target.id === "r-slider") R.sliding = true;
  // pressing anywhere else lets go of a focused dropdown, so it no longer holds the bars open
  else if (!inChrome(e.target) && inChrome(document.activeElement)) document.activeElement.blur();
}, true);
const stopSliding = () => { if (R.sliding) { R.sliding = false; restartHideTimer(); } };
document.addEventListener("pointerup", stopSliding, true);
document.addEventListener("pointercancel", stopSliding, true);
// mouse over the bars keeps them up (touch has no hover, and a tap must not count as one)
document.addEventListener("pointerover", (e) => {
  if (e.pointerType === "mouse") R.hovering = inChrome(e.target);
}, true);
document.addEventListener("pointerout", (e) => {
  if (e.pointerType !== "mouse" || inChrome(e.relatedTarget)) return;
  R.hovering = false;
  restartHideTimer();
}, true);

/* a save was kept: its time is the newest place's now. One that changed nothing has the time it had before */
function savedAt(at) {
  if (!at) return;
  if (!R.since || at > R.since) R.changed = true;
  R.since = at;
}

/* the place reached in the open book, for the pages behind the reader to show before the server has it
   (ReadPlaces, js/places.js, #643). Null when they have nothing new to show: nothing was read, or it isn't
   where reading goes on (staying on an older page than another device's, or that device's place is elsewhere) */
function placeRead() {
  const { book, was, page } = R;
  if (!book || !was || R.stay) return null;
  // as the server has it: the last page finishes a book, but a text book's reader says when it's read
  const completed = book.completed
    || (!PLUGIN_FORMATS.includes(book.format) && book.page_count > 0 && page >= book.page_count - 1);
  if (page === was.page && completed === was.completed && !R.changed) return null;
  return { series_id: book.series_id, book_id: book.id, label: book.label, page, page_count: book.page_count,
           completed, done: completed - was.completed,  // 1: finished just now, -1: unread again
           hidden: book.hidden, after: book.after };
}

/* a save on its way (a promise: the server's answer, null when it failed), for lostPlaces() when the reader
   closes: the newest of each book, and the newest that marked it read or unread (`mark`), as a save of a page
   after that doesn't make up for it. since: what the newest was sent with */
function keepSave(book, sent, mark = false) {
  const s = R.saves.get(book.id) || { series: book.series_id, last: null, mark: null };
  R.saves.set(book.id, { ...s, last: sent, mark: mark ? sent : s.mark, since: R.since });
  return sent;
}

/* once all the books' saves are answered: which of these places the server doesn't have. Those of a book whose
   save failed, and a whole series' when it kept another device's place there: reading goes on elsewhere */
async function lostPlaces(places, saves) {
  const failed = new Set(), kept = new Set();
  await Promise.all([...saves].map(async ([id, s]) => {
    const [last, mark] = await Promise.all([s.last, s.mark]);
    if (!last || (s.mark && !mark)) failed.add(id);
    if (last?.kept) kept.add(s.series);
  }));
  return places.filter((p) => failed.has(p.book_id) || kept.has(p.series_id));
}

/* whether the server has all of these saves (their answers), or a newer place. Not when one failed (null), or
   waits on this device for the connection (Offline reading's `offline`) */
const allSaved = (answers) => answers.every((p) => p && !p.offline);

/* the reader closes: its saves by series, for a Continue pressed before the server has them (#644), with those
   of an earlier closing still on their way. A series goes once its saves are answered (the pages show a failed
   one's old place again), but one that waits on this device stays until it's sent */
function keepUnsent(saves) {
  const all = [...saves.values()];
  for (const id of new Set(all.map((s) => s.series))) {
    const list = all.filter((s) => s.series === id);
    const sent = list.flatMap((s) => (s.mark ? [s.last, s.mark] : [s.last]));
    const answers = Promise.all([R.unsent.get(id)?.answers || [], ...sent]).then(([before, ...got]) => [...before, ...got]);
    const since = list.reduce((at, s) => ((s.since || "") > (at || "") ? s.since : at), null);
    const unsent = { answers, since };
    R.unsent.set(id, unsent);
    answers.then((got) => dropSent(id, unsent, got));
  }
}

function dropSent(id, unsent, answers) {
  if (R.unsent.get(id) === unsent && !answers.some((p) => p?.offline)) R.unsent.delete(id);
}

// Offline reading's service worker sent what waited on this device (left: some still does)
navigator.serviceWorker?.addEventListener("message", (e) => {
  if (e.data?.flushed === undefined || e.data.left) return;
  for (const [id, unsent] of R.unsent) {
    unsent.answers.then((got) => {
      for (const p of got) if (p) delete p.offline;
      dropSent(id, unsent, got);
    });
  }
});

/* with `now`, returns a promise that settles once the server has the page: its answer, or null when the save
   failed (never rejects) */
function saveProgress(now = false) {
  cancelSave();
  const book = R.book, page = R.page;
  if (!book) return Promise.resolve({});
  // keepalive: the save survives the page closing. Only then, with a service worker: Firefox doesn't pass
  // keepalive requests to it, and it keeps reading done with no connection (or the server out of reach)
  // until it's back (Offline reading, #406)
  // device and since: a page older than one another device saved meanwhile isn't kept (#430); staying on
  // such a page (R.stay), only further pages are
  const body = JSON.stringify({ page, reader: true, device: DEVICE, since: R.since, only_forward: R.stay });
  const send = () => keepSave(book, fetch(`/api/books/${book.id}/progress`, { method: "PUT",
    keepalive: document.visibilityState === "hidden" || !navigator.serviceWorker?.controller,
    headers: { "Content-Type": "application/json" }, body })
    .then((r) => (r.ok ? r.json() : null))
    .then((p) => {
      if (!p || R.book !== book) return p;
      // its own save: the newest place now (and read past the other device's: pages back are saved again)
      if (p.saved && p.updated_at) {
        savedAt(p.updated_at);
        R.stay = false;
        book.completed ||= p.completed;  // a page never makes a book unread; only a text book's reader does
      } else if (p.kept) goElsewhere(book, p);  // another device read further: go there
      return p;
    })
    .catch(() => null));
  if (now) return send();
  R.saveTimer = setTimeout(() => { R.saveTimer = null; send(); }, 700);
}

/* the page waiting to be saved isn't (R.saveTimer is null while nothing waits) */
function cancelSave() {
  clearTimeout(R.saveTimer);
  R.saveTimer = null;
}

/* Back on screen (#430): did another device read further in this series meanwhile (the reader was left open
   here on an older page)? Then go there, with a toast to stay on the page shown here instead. Its own
   saves never moved it back: the server refuses an older page from a device that didn't see the newer one. */
function checkElsewhere(retry = true) {
  const book = R.book;
  if (!book || $("#reader").hidden || R.checking) return;
  if (retry && performance.now() - R.checkedAt < 3000) return;  // the app and the page both say so at once
  R.checkedAt = performance.now();
  const q = new URLSearchParams({ page: R.page, device: DEVICE });
  if (R.since) q.set("since", R.since);
  R.checking = api(`/api/books/${book.id}/progress?${q}`, { timeout: LOAD_TIMEOUT })
    .then((r) => goElsewhere(book, r))
    // just woken up, the network often isn't back yet: once more a moment later
    .catch(() => { if (retry) setTimeout(() => { if (R.book === book) checkElsewhere(false); }, 4000); })
    .finally(() => { R.checking = null; });
}

/* the server's answer (the check, or a save it refused): read_at, the newest place in the series, and moved,
   where another device read on to, or null. The server goes by the same rule for both, so once nothing is
   further elsewhere, pages read here (back too: a re-read) are saved again. */
function goElsewhere(book, r) {
  if (R.book !== book || !r.read_at) return;
  R.since = r.read_at;
  const m = r.moved;
  if (!m) return;
  cancelSave();  // the old page here isn't saved
  // nor do the books read before it say where reading goes on in the series (placeRead)
  R.places = R.places.filter((p) => p.series_id !== book.series_id);
  R.saves.delete(book.id);  // the refused save is dealt with: what's read after this counts (lostPlaces)
  const from = R.page;
  const here = m.book_id === book.id;
  const stay = { label: here ? t("Stay on page {page}", { page: from + 1 })
                             : t("Stay on {book}, page {page}", { book: book.label, page: from + 1 }),
                 run: () => (R.book?.id === book.id ? jumpTo(book, from, true) : reopenAt(book, from, true)) };
  if (here) jumpTo(book, m.page, false);
  else {
    R.was = null;  // the old page here isn't a place to show either (placeRead)
    reopenAt({ id: m.book_id, keep: book.keep }, m.page, false);
  }
  toast(here ? t("Moved to page {page}: read on another device", { page: m.page + 1 })
             : t("Moved to {book}, page {page}: read on another device", { book: m.label, page: m.page + 1 }),
        10000, "", stay);
}

/* show page i of the book being read; stay: an older page than the newest, saved only once read past it */
function jumpTo(book, i, stay) {
  R.stay = stay;  // moved on to the newest place: pages back there are a re-read again, saved
  const call = R.own ? ownCall : imgCall, who = R.own || R.img;
  if (R.book === book && typeof who?.goTo === "function" && call("goTo", i) !== false) return;
  reopenAt(book, i, stay);  // a reader that can't go to a page: open the book there again
}

/* open a book at page i in place of the one being read (stay: as jumpTo's) */
function reopenAt(book, i, stay) {
  cancelSave();
  R.stayNext = stay ? book.id : null;
  location.replace(bookUrl(book.id, i, book));
}

/* phones and tablets only: a mouse click never goes fullscreen by itself (the buttons still do).
   On the first tap with Auto fullscreen, and again on the next tap after the phone took fullscreen
   away (locked, or another app): browsers only go fullscreen on a tap, never by themselves. */
function maybeAutoFullscreen(e) {
  if (e?.pointerType === "mouse") return;
  const want = (R.firstTap && settings.auto_fullscreen) || R.wantFs;
  if (want && !document.fullscreenElement && !androidApp) {
    document.documentElement.requestFullscreen?.().catch(() => {});
  }
  R.firstTap = false;
}

/* R.wantFs: the reader was fullscreen and nobody chose to leave it. Fullscreen that goes away while
   the page is hidden, or just as it comes back (browsers send the event late), was taken by the phone;
   leaving it on screen (Esc, the back gesture, the button) is the reader's choice and stays. */
R.wantFs = false;
R.shownAt = 0;
document.addEventListener("fullscreenchange", () => {
  if (document.fullscreenElement) R.wantFs = true;
  else if (document.visibilityState === "visible" && performance.now() - R.shownAt > 1500) R.wantFs = false;
});

/* both fullscreen buttons show what a tap will do; hidden where the browser has no fullscreen (iPhone)
   and in the Android app, which already fills the screen between the phone's bars */
function updateFullscreenButtons() {
  const on = !!document.fullscreenElement, label = on ? t("Exit fullscreen") : t("Fullscreen");
  const rail = $("#r-fs2"), opt = $("#r-fs");
  if (!rail || !opt) return;
  rail.hidden = opt.hidden = document.fullscreenEnabled === false || !!androidApp;
  rail.innerHTML = on ? ICONS.fullscreenExit : ICONS.fullscreen;
  rail.title = label + ReaderKeys.hint("fullscreen");
  rail.setAttribute("aria-label", label);
  opt.innerHTML = `${on ? ICONS.fullscreenExit : ICONS.fullscreen}<span>${esc(label)}</span>`;
}
document.addEventListener("fullscreenchange", updateFullscreenButtons);

function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen();
  else document.documentElement.requestFullscreen?.().catch(() => toast(t("Fullscreen not available")));
}

async function requestWakeLock() {
  if (androidApp) return;  // the app keeps the screen on itself (readerState)
  try { R.wake = await navigator.wakeLock?.request("screen"); } catch {}  // needs HTTPS; ignore if unavailable
}

function leaveReader() {
  // back to where we came from inside the app; if opened directly, go to the series page
  if (R.cameFromApp) history.back();
  else location.replace(R.book ? `#/series/${R.book.series_id}` : "#/");
}

/* nothing if the reader wasn't open, else { places, lost } (#643): the places reached in the books read since the
   reader opened, in that order, and a promise that settles once every save is answered (never rejects): the
   ones of them the server doesn't have (lostPlaces) */
function closeReader() {
  if ($("#reader").hidden) return;
  if (R.own) { ownCall("close"); R.own = null; }  // first: it may save where it was, or that the book is read
  saveProgress(true);
  const last = placeRead();
  const places = last ? [...R.places, last] : R.places;
  const lost = lostPlaces(places, R.saves);
  keepUnsent(R.saves);
  Object.assign(R, { places: [], was: null, saves: new Map() });
  R.wake?.release?.().catch(() => {});
  androidApp?.readerState(false, false);
  sayStop();
  S.key = null;
  if (R.img) { imgCall("close"); R.img = null; }
  ovReset(null);
  R.book = null;
  R.firstTap = true;
  R.wantFs = false;
  clearTimeout(R.hideTimer);
  Object.assign(R, { sliding: false, hovering: false, drawer: false });
  $("#reader").hidden = true;
  $("#reader").innerHTML = "";
  document.body.style.overflow = "";
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  return { places, lost };
}

document.addEventListener("keydown", (e) => {
  if ($("#reader").hidden || !R.book || R.own) return;  // a plugin's reader takes its own keys
  if ($("#r-grid")) return;  // the page grid (#401) has its own keys; the kit closes it on Escape
  if (e.key === "Escape") return R.panel ? openPanel(null) : R.drawer ? setDrawer(false) : leaveReader();
  // the slider, dropdowns and text fields take their own keys; Space and Enter press a focused button
  const el = e.target;
  if (/^(SELECT|INPUT|TEXTAREA)$/.test(el.tagName) || el.isContentEditable) return;
  if ((e.key === " " || e.key === "Enter") && el.closest?.("button, a")) return;
  // what the key does: the person's own shortcuts (Settings → Reader → Keyboard, js/keys.js, #610)
  const action = ReaderKeys.action(e, R.mode, R.mode === "vertical" && !!imgCall("state")?.auto_scroll);
  const mine = KEY_ACTIONS[action];
  if (mine) {
    e.preventDefault();
    if (!e.repeat) mine();
    return;
  }
  // the rest (turning, scrolling, auto-scroll) is the image reader's. Keys that do nothing go to it too: one
  // from before Plugin API 102 only looks at the key itself. Never with Ctrl, Cmd or Alt: the browser's
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (imgCall("key", e, action) === true) e.preventDefault();  // else a focused scroll box would scroll a second time
});

/* the shortcuts the host does itself, by the action's name in js/keys.js */
const KEY_ACTIONS = {
  fullscreen: () => { if (!$("#r-fs").hidden) toggleFullscreen(); },
  bookmark: () => toggleBookmark(),  // #400
  pages: () => openGrid(),  // #401
  next_book: () => openBook("next"),
  previous_book: () => openBook("previous"),
  controls() {
    if (R.drawer) setDrawer(false);
    toggleMenu();
  },
};
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") saveProgress(true);
  else {
    R.shownAt = performance.now();
    if (!$("#reader").hidden) { requestWakeLock(); checkElsewhere(); }
  }
});

/* the Android app's volume keys (Settings → Android app): down = next page, up = previous.
   Vertical mode scrolls most of a screen instead. */
function volumeKey(dir) {
  if ($("#reader").hidden || !R.book || $("#r-grid")) return;  // not behind the page grid (#401)
  const forward = dir === "next";
  if (R.own) return void ownCall("step", forward);
  imgCall("step", forward, "volume");
}

/* the Android back button: closes a drawer panel, then the options drawer, then leaves the reader */
function back() {
  if ($("#reader").hidden) return false;
  if (R.own && ownCall("back") === true) return true;  // e.g. it closed a menu of its own
  if (R.panel) openPanel(null);
  else if (R.drawer) setDrawer(false);
  else leaveReader();
  return true;
}

return {
  open: openReader,
  close: closeReader,
  volumeKey,
  back,
  spoke,
  speaking,
  where,
  redraw,
  state, step, openBook, setMode, options, overlay, press, zoom, pan, autoScroll,
  goTo: (i) => (!R.book ? false : R.own ? ownCall("goTo", +i) !== false : imgCall("goTo", +i) !== false),
  refresh, leave: () => (R.book ? (leaveReader(), true) : false),
  resumed: () => checkElsewhere(),  // back on screen (the Android app says so too): another device's reading
  get isOpen() { return !$("#reader").hidden; },
};
})();
