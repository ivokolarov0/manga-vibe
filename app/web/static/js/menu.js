/* The menu's entries, their order and names. Loaded after app.js, whose header says what is in which script. */
"use strict";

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
