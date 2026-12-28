/* The notifications' part of the Alpine UI. Loaded after app.js, whose header says what is in which script. */
"use strict";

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
