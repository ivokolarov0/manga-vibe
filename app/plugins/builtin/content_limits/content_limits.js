/* Content rating limits (built-in plugin, see __init__.py): $store.contentLimits for Settings → Accounts
   (each account's highest rating) and the series Edit dialog's Content rating field. Uses
   window.MangaVibe (plugins.js); the words: MV.t() (#263). */
MangaVibe.onStart(() => {
  const MV = MangaVibe, ID = "content-limits", API = "/api/plugins/content-limits/api";
  const NAMES = { safe: MV.t("Safe"), suggestive: MV.t("Suggestive"), mature: MV.t("Mature") };

  const store = {
    rules: {},
    names: NAMES,
    edit: { value: "", orig: "" },  // the Edit dialog: "" the metadata's, else the owner's own
    async load() {
      if (!Alpine.store("app").admin) return;
      this.rules = await MV.api(`${API}/limits`).catch(() => this.rules);
    },
    limitOf(a) { return this.rules[String(a.id)]?.max || ""; },
    hidesUnrated(a) { return (this.rules[String(a.id)]?.unrated || "hide") === "hide"; },
    async set(a, max, unrated) {
      try {
        const r = await MV.api(`${API}/limits/${a.id}`, { method: "PUT", body: { max: max || null, unrated } });
        const rules = { ...this.rules };
        if (r.limit) rules[String(a.id)] = r.limit; else delete rules[String(a.id)];
        this.rules = rules;
        MV.toast(max ? MV.t("{name} sees series up to {rating} now", { name: a.name, rating: NAMES[max] })
          : MV.t("{name} sees every series now", { name: a.name }));
      } catch (e) {
        MV.toast(e.message, 5000, "error");
      }
    },
    // the series page: the rating that counts, and where it comes from
    label(s) {
      if (!s?.content_rating) return MV.t("Unrated");
      return NAMES[s.content_rating] + (s.content_rating_manual ? ` (${MV.t("set by hand")})` : "");
    },
  };
  Alpine.store("contentLimits", store);

  MV.on(ID, "start", () => store.load());
  MV.on(ID, "edit-open", (s) => {
    const v = s.content_rating_manual || "";
    store.edit = { value: v, orig: v, auto: s.content_rating_auto };
  });
  MV.on(ID, "edit-changed", () => store.edit.value !== store.edit.orig);
  MV.on(ID, "edit-save", async (s) => {
    if (store.edit.value === store.edit.orig) return null;
    await MV.api(`${API}/series/${s.id}`, { method: "PUT", body: { rating: store.edit.value || null } });
    return null;
  });
});
