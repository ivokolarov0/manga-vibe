/* Import reading (built-in plugin, see __init__.py): Settings → Import reading (importPage). Uses
   window.MangaVibe (app.js); the words: MV.t() / MV.tn() (#263). */
MangaVibe.onStart(() => {
  const MV = MangaVibe, ID = "import-progress", API = "/api/plugins/import-progress/api";

  Alpine.data("importPage", () => ({
    NAMES: { komga: "Komga", kavita: "Kavita", mihon: "Mihon / Tachiyomi" },  // the apps' own names
    source: "komga", url: "", key: "", user: "", password: "", file: null, busy: false, applying: false, plan: null,
    pick(s) {
      this.source = s;
      this.plan = null;
    },
    async preview() {
      this.busy = true;
      this.plan = null;
      try {
        if (this.source === "mihon") {
          if (!this.file) return;
          const form = new FormData();
          form.append("file", this.file);
          // a form body: MV.api sends JSON, so this one is fetched as is
          const r = await fetch(`${API}/preview/mihon`, { method: "POST", body: form });
          const data = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(data.detail?.message || data.detail || MV.t("The backup couldn't be read"));
          this.plan = data;
        } else {
          this.plan = await MV.api(`${API}/preview/${this.source}`, { method: "POST",
            body: { url: this.url.trim(), key: this.key || null, user: this.user || null, password: this.password || null } });
        }
      } catch (e) {
        MV.toast(e.message, 7000, "error");
      } finally {
        this.busy = false;
      }
    },
    async apply() {
      this.applying = true;
      try {
        const r = await MV.api(`${API}/apply`, { method: "POST", body: { token: this.plan.token } });
        MV.toast(MV.t("Imported: {read} books read, {pages} in progress, {wanted} on Plan to read", r), 7000);
        this.plan = null;
        this.key = this.password = "";
        MV.listsChanged();
      } catch (e) {
        MV.toast(e.message, 7000, "error");
      } finally {
        this.applying = false;
      }
    },
  }));

  MV.on(ID, "start", () => {
    const nav = Alpine.store("app").settingsNav, backup = nav.findIndex(([k]) => k === "backup");
    MV.settingsPage(ID, "import", MV.t("Import reading"), "upload", backup < 0 ? Infinity : backup + 1,
      { personal: true, category: "reading" });
  });
});
