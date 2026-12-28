/* Accounts (built-in plugin, see __init__.py): the login (and, the first time, making the admin), the
   account menu in the top bar, and Settings → Accounts for admins. Uses window.MangaVibe (plugins.js).
   Logging in or out reloads the page: everything on it is that person's. */
MangaVibe.onStart(() => {
  const MV = MangaVibe, ID = "accounts", API = "/api/plugins/accounts/api";

  Alpine.store("accounts", {
    me: null,          // the logged-in account { id, name, admin }, or null
    setup: false,      // no account yet: the login makes the first admin
    gate: false,       // the login covers the page
    list: [],          // Settings → Accounts (admins)
    listLoaded: false, // the list came once (until then the page says "Loading…")
    listFailed: "",    // why the first load failed (the page says so, with Try again)
    menuOpen: false,
    pwOpen: false,     // the change-my-password dialog
    // the login page's style with the owner's background (#609), on the page itself and in its preview
    backdrop: (picture, dim) => (picture ? { "--login-picture": `url("${picture}")`, "--login-dim": `${dim}%` } : {}),
    async loadMe() {
      const r = await MV.api(`${API}/me`);
      Object.assign(this, { me: r.user, setup: r.setup });
    },
    async load() {
      if (!this.me?.admin) return;
      try {
        this.list = await MV.api(`${API}/accounts`);
        this.listLoaded = true;
        this.listFailed = "";
      } catch (e) {
        if (!this.listLoaded) this.listFailed = e.message || String(e);  // later: the list on screen stays
      }
    },
    async logout() {
      await MV.api(`${API}/logout`, { method: "POST" }).catch(() => {});
      location.reload();
    },
  });
  const store = Alpine.store("accounts");

  /* the login, or the first admin */
  Alpine.data("accountsLogin", () => ({
    name: "", password: "", again: "", error: "", busy: false,
    // the owner's background and message (#609); making the first admin stays as it is
    get picture() { return store.setup ? null : this.$store.app.brand.login_picture; },
    get message() { return store.setup ? "" : this.$store.app.brand.login_message; },
    init() { this.$watch("$store.accounts.gate", (on) => on && this.$nextTick(() => this.$refs.name?.focus())); },
    async submit() {
      if (this.busy) return;
      if (store.setup && this.password !== this.again) return (this.error = MV.t("The two passwords are different"));
      this.busy = true;
      this.error = "";
      try {
        await MV.api(`${API}/${store.setup ? "setup" : "login"}`, { method: "POST",
          body: { name: this.name, password: this.password } });
        location.reload();
      } catch (e) {
        this.error = e.message;
        this.password = this.again = "";
        this.busy = false;
      }
    },
  }));

  /* the account menu's Change password */
  Alpine.data("accountsPassword", () => ({
    current: "", password: "", again: "",
    init() { this.$watch("$store.accounts.pwOpen", (on) => on && Object.assign(this, { current: "", password: "", again: "" })); },
    async save() {
      if (this.password !== this.again) return MV.toast(MV.t("The two new passwords are different"));
      try {
        await MV.api(`${API}/me/password`, { method: "PUT", body: { current: this.current, password: this.password } });
        store.pwOpen = false;
        MV.toast(MV.t("Password changed. Your other devices need it now."), 5000);
      } catch (e) { MV.toast(e.message, 6000, "error"); }
    },
  }));

  /* Settings → Accounts (admins) */
  Alpine.data("accountsSettings", () => ({
    get store() { return store; },
    add: { name: "", password: "", admin: false },
    async create() {
      try {
        const a = await MV.api(`${API}/accounts`, { method: "POST", body: this.add });
        this.add = { name: "", password: "", admin: false };
        await store.load();
        MV.toast(MV.t("{name} can log in now.", { name: a.name }));
      } catch (e) { MV.toast(e.message, 6000, "error"); }
    },
    async patch(a, body, msg) {
      try {
        await MV.api(`${API}/accounts/${a.id}`, { method: "PATCH", body });
        MV.toast(msg);
      } catch (e) { MV.toast(e.message, 6000, "error"); }
      await store.load();
    },
    rename(a, v) {
      v = v.trim();
      if (v && v !== a.name) this.patch(a, { name: v }, MV.t("Renamed to {name}", { name: v }));
    },
    async newPassword(a) {
      const pw = await MV.prompt({
        title: MV.t("New password for {name}", { name: a.name }), label: MV.t("New password"), type: "password",
        text: MV.t("They're logged out everywhere and log in with the new one."), confirm: MV.t("Change password"),
        check: (v) => (v.length < 8 ? MV.t("At least 8 characters") : ""),
      });
      if (pw) this.patch(a, { password: pw }, MV.t("{name}'s password is changed; they're logged out everywhere.", { name: a.name }));
    },
    async remove(a) {
      if (!await MV.confirm({ title: MV.t("Delete the account “{name}”?", { name: a.name }), danger: true,
          confirm: MV.t("Delete account"),
          text: MV.t("Its reading progress, favorites and saved searches are deleted too. The series and files stay.") })) return;
      try {
        await MV.api(`${API}/accounts/${a.id}`, { method: "DELETE" });
        MV.toast(MV.t("{name} is deleted", { name: a.name }));
      } catch (e) { MV.toast(e.message, 6000, "error"); }
      await store.load();
    },
  }));

  /* Settings → Accounts → Login page (#609). What's saved is $store.app.brand; the message being typed and the
     slider being moved are here, so the preview follows them. */
  Alpine.data("accountsLoginPage", () => {
    let saving = Promise.resolve();  // one change after the other, so the last answer is the newest
    return {
      message: "", dim: 0, busy: false,
      dropping: false,  // a file is held over the background's place
      device: matchMedia("(max-width: 599.98px)").matches ? "phone" : "computer",  // which one the preview shows
      init() { this.message = this.brand.login_message; this.dim = this.brand.login_dim; },
      get brand() { return this.$store.app.brand; },
      get dimText() { return `${MV.fmtNum(this.dim)}%`; },
      // whether it was saved
      send(path, options) {
        saving = saving.then(async () => {
          try {
            this.$store.app.brand = await MV.api(`/api/branding${path}`, options);
            MV.toast(MV.t("Saved"));
            return true;
          } catch (e) {
            MV.toast(e.message, 7000, "error");
            return false;
          }
        });
        return saving;
      },
      put(body) { return this.send("", { method: "PUT", body }); },
      // not saved: the slider goes back to what is, unless it was moved again meanwhile
      async saveDim() {
        const picked = this.dim;
        if (!await this.put({ login_dim: picked }) && this.dim === picked) this.dim = this.brand.login_dim;
      },
      // the field shows what was saved, unless it wasn't, or something else was typed meanwhile
      async saveMessage() {
        const typed = this.message;
        if (await this.put({ login_message: typed }) && this.message === typed) this.message = this.brand.login_message;
      },
      async upload(file) {
        if (!file || this.busy) return;
        if (file.size > 10 * 1024 * 1024) return MV.toast(MV.t("The image is larger than 10 MB"), 7000, "error");
        const body = new FormData();
        body.append("file", file);
        this.busy = true;
        await this.send("/login", { method: "POST", body });
        this.busy = false;
      },
      removePicture() { this.send("/login", { method: "DELETE" }); },
    };
  });

  /* ---- what the app asks (MangaVibe.on): only while the plugin is on ---- */
  MV.on(ID, "start", async () => {
    await store.loadMe().catch(() => {});
    if (!store.me) {
      // nothing else loads until someone logs in, which reloads the page
      store.gate = true;
      return new Promise(() => {});
    }
    if (store.me.admin) MV.settingsPage(ID, "accounts", MV.t("Accounts"), "users", 1, { category: "server" });
  });
  // switched off: everyone is the owner again, with the first admin's reading
  MV.on(ID, "stop", () => location.reload());
  MV.on(ID, "settings-open", () => store.load());
  // logged out meanwhile (another device changed the password, or it ran out): log in again
  window.addEventListener("mv-login-needed", () => { if (store.me) location.reload(); });
});
