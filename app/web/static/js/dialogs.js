/* The dialogs: Fix match, the folder picker and Edit. Loaded after app.js, whose header says what is in which script. */
"use strict";

/* ---------------- delete some of a series' files (#694) ---------------- */

/* Asks before these files are deleted (the series page, and Needs attention → Duplicates), or says why they can't be.
   info: POST /api/series/<id>/books/delete-info's answer. title: the question; confirm: the button's text.
   -> "files", "series" (they're all it has: the person would rather delete the series), or null */
async function askDeleteFiles(info, { title, confirm }) {
  const SHOWN = 8, size = MangaVibe.ui.fileSize, many = info.files.length > 1;
  const what = (f) => f.pages === null ? f.file
    : f.loose ? tn("{n} picture directly in the folder {folder}, and nothing else in it",
        "{n} pictures directly in the folder {folder}, and nothing else in it", f.pages, { folder: f.file })
      : tn("the folder {folder} with {n} picture", "the folder {folder} with {n} pictures", f.pages, { folder: f.file });
  const list = info.files.slice(0, SHOWN).map((f) => `${what(f)}, ${size(f.size)}`);
  if (info.files.length > SHOWN) list.push(tn("and {n} more file", "and {n} more files", info.files.length - SHOWN));
  if (many) list.push(t("{size} in all", { size: size(info.size) }));
  if (!info.can_delete) {
    const series = info.all_books ? [{ label: t("Delete series…"), value: "series", danger: true }] : [];
    return kit.ask({ title: info.all_books ? t("Delete the whole series?") : t("This can't be deleted"), text: info.reason, list,
      cancel: info.all_books ? t("Cancel") : t("Close"), buttons: series });
  }
  const to = info.files.filter((f) => f.progress_to);
  list.push(!to.length ? (many ? t("their reading progress and bookmarks") : t("its reading progress and bookmarks"))
    : !many ? t("its bookmarks; its reading progress goes to {file}", { file: to[0].progress_to })
      : info.files.every((f) => f.has_copy) ? t("their bookmarks; reading progress goes to the copy that stays")
        : t("their bookmarks and reading progress; only a chapter with another copy keeps its progress, in the copy that stays"));
  const yes = await kit.confirm({ title, danger: true, confirm, list,
    text: t("This is deleted from the drive and from MangaVibe:"),
    note: t("{warning} The files don't go to a recycle bin.", { warning: t("This can't be undone.") }) });
  return yes ? "files" : null;
}

/* ---------------- fix match dialog ---------------- */

function fixMatch() {
  const LOOK_UP = 10;  // the most results whose authors are asked for one by one
  let seq = 0;         // of the searches: only the newest one's answer counts
  let running = null;  // the newest search's AbortController
  let opening = 0;     // of the dialog: what was pressed in an earlier one doesn't touch the one open now
  const known = {};    // the authors that were (promises), by "source:id": asked for once, also by a newer search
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
    get ownCount() { return countText(this.s.length); },
    get ownCreators() { return creatorsText(this.s.creators); },  // from the match it has now, which may be the wrong one
    // a line while they're looked up too, so the buttons below move as little as they can
    creatorsLine(c) {
      if (c.asking) return t("Looking up the author…");
      if (!c.creators) return "";
      return c.creators.length ? t("Author: {names}", { names: creatorsText(c.creators) }) : t("Author unknown");
    },
    // the authors of the results that came without them (MangaUpdates): a request for each, one after another. One that
    // failed leaves the line out: "unknown" is only for an entry without any
    async lookUpCreators(provider) {
      const mine = seq, waiting = this.results.filter((c) => !c.creators).slice(0, LOOK_UP);
      waiting.forEach((c) => { c.asking = true; });
      let down = false;
      for (const c of waiting) {
        const key = `${provider}:${c.provider_id}`;
        let creators = null;
        if (known[key] || !down) {
          known[key] ||= api(`/api/metadata/creators?${new URLSearchParams({ provider, provider_id: c.provider_id })}`);
          try { creators = await known[key]; } catch (e) {
            delete known[key];
            down = e.status === 503 || !e.status;  // the rest aren't asked for
          }
        }
        if (mine !== seq) return;
        Object.assign(c, { creators, asking: false });
      }
    },
    init() {
      this.$watch("$store.app.fix.open", (open) => (open ? this.start() : this.stopSearch()));
    },
    // drop the search under way: its answer, or error, doesn't show up later over a newer one's or another series'
    stopSearch() {
      seq++;
      running?.abort();
      running = null;
      this.searching = false;
    },
    async start() {
      this.stopSearch();
      opening++;
      Object.assign(this, { s: null, results: null, error: "", url: "", noCover: false, busy: false });
      const id = this.$store.app.fix.seriesId, mine = seq, still = () => mine === seq;  // closing it counts too
      let s, providers;
      try {
        [s, providers] = await Promise.all([api(`/api/series/${id}`), api("/api/providers")]);
      } catch (e) {
        if (!still()) return;
        toast(e.message, 6000, "error");
        this.close();  // not "Loading…" for ever
        return;
      }
      if (!still()) return;  // closed, or opened again meanwhile
      this.$store.app.providers = providers;
      this.s = s;
      this.q = s.search_name || s.folder_name;  // as automatic matching searches it
      this.provider = (this.sources.find((p) => p.available) || this.sources[0])?.id;
      if (this.provider) this.search();
    },
    close() { this.$store.app.fix.open = false; },
    // a request that changes the series' match; then the dialog closes, unless it was opened again meanwhile. `busy`:
    // which button shows the spinner
    async change(busy, path, opts, msg) {
      const mine = opening, app = this.$store.app, { onDone } = app.fix, { id } = this.s;
      // its row in Needs attention says so, until every match of it is done: the series page can start another one
      const isMatch = path === "match", over = () => {
        const i = app.fixing.indexOf(id);
        if (isMatch && i >= 0) app.fixing = app.fixing.filter((_, k) => k !== i);
      };
      if (busy) this.busy = busy;
      if (isMatch) app.fixing = [...app.fixing, id];
      try {
        await api(`/api/series/${id}/${path}`, opts);
      } catch (e) {
        toast(e.message, 6000, "error");
        return over();
      } finally { if (busy && mine === opening) this.busy = false; }
      toast(msg);
      if (mine === opening) this.close();
      // matched, or not to be: not in Missing metadata any more. Adding or removing another source doesn't change that
      if (!path.startsWith("sources/")) dropAttentionRows([id]);
      dataChanged("series");
      const refreshed = refreshAttentionCount();
      onDone?.();
      try { await refreshed; } finally { over(); }  // a row that's still there keeps its buttons off until then
    },
    setProvider(id) {
      if (id !== this.provider) this.results = null;  // the other source's: Use would take their ids for this one's
      this.provider = id;
      this.search();
    },
    async search(fallback = true) {
      this.stopSearch();  // pressed again: the one before is dropped
      const mine = seq, provider = this.provider, { signal } = (running = new AbortController());
      this.searching = true;
      this.error = "";
      try {
        const results = await api(`/api/series/${this.s.id}/match/search`, { method: "POST", body: { query: this.q, provider }, signal });
        if (mine !== seq) return;
        this.results = results;
        this.lookUpCreators(provider);
      } catch (e) {
        if (mine !== seq) return;
        this.results = null;
        this.error = e.message;
        // provider offline (e.g. AniList down): try the next one once
        if (fallback && e.status === 503 && this.sources.length > 1) {  // the message is in the page's language: not by its words
          const providers = await api("/api/providers", { signal }).catch(() => null);
          if (mine !== seq) return;
          if (providers) this.$store.app.providers = providers;
          const others = this.sources.filter((p) => p.id !== provider);
          this.provider = (others.find((p) => p.available) || others[0]).id;
          return this.search(false);
        }
      } finally { if (mine === seq) this.searching = false; }
    },
    use(c) {
      return this.change(c.provider_id, "match", { method: "POST", body: { provider: this.provider, provider_id: c.provider_id } },
        t("Matched: {title}", { title: c.title }));
    },
    // whether a result can join the metadata the series has: from another source than the main one, and not in it yet
    canAdd(c) {
      const main = this.s.metadata_source;
      return !!main && main.provider !== this.provider
        && !(this.s.other_sources || []).some((o) => o.provider === this.provider && o.id === c.provider_id);
    },
    add(c) {
      return this.change(`add:${c.provider_id}`, `sources/${encodeURIComponent(this.provider)}`,
        { method: "PUT", body: { provider_id: c.provider_id } }, t("Added {name}", { name: this.$store.app.providerName(this.provider) }));
    },
    takeAway(o) {  // one of s.other_sources
      return this.change(`remove:${o.provider}`, `sources/${encodeURIComponent(o.provider)}`, { method: "DELETE" },
        t("Removed {name}", { name: this.$store.app.providerName(o.provider) }));
    },
    async applyUrl() {
      if (this.busy) return;
      await this.change("url", "match", { method: "POST", body: { url: this.url.trim() } }, t("Matched"));
    },
    post(path, msg) { return this.change("", path, { method: "POST" }, msg); },
    scoreCls,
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
  let opening = 0;     // of the dialog: what was saved in an earlier one doesn't touch the one open now
  let running = null;  // Save under way (a promise): the plugins still read their fields, so the next opening waits
  return {
    s: null, tab: "info", f: {}, orig: {}, saving: false, books: [],
    file: null, preview: "", uploading: false, pageBook: null, pageNo: 1,
    previews: {},  // {source: "shown" | "none"}: how posterPreview()'s picture went; not there yet: loading
    pubLabels: PUB_LABELS,
    init() {
      this.$watch("$store.app.edit.open", (open) => open && this.start());
    },
    async start() {
      const id = this.$store.app.edit.seriesId, mine = ++opening;
      const still = () => mine === opening && this.$store.app.edit.open;  // not closed, or opened again, meanwhile
      // another series, or this one's save isn't through: "Loading…", not fields that are filled in anew once it's here
      if (running || this.s?.id !== id) this.s = null;
      this.uploading = false;
      let s, books;
      await running;
      if (!still()) return;
      try {
        [s, books] = await Promise.all([api(`/api/series/${id}`), api(`/api/series/${id}/books`)]);
      } catch (e) {
        if (!still()) return;  // the later opening's own load says what it needs to
        toast(e.message, 6000, "error");
        this.close();  // not "Loading…" for ever
        return;
      }
      if (!still()) return;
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
      const { s } = this, body = this.body(), metadata = Object.keys(body).length > 0;
      const pluginChanged = collectPlugins("edit-changed", s).some(Boolean);  // e.g. its library
      if (!metadata && !pluginChanged) return this.close();
      const done = this.finish(), app = this.$store.app, mine = opening, sent = { ...this.f };
      let over, stored = false;
      running = new Promise((ok) => { over = ok; });
      this.saving = true;
      try {
        // the metadata first: moved to a locked library, the series can't be changed any more
        if (metadata) await api(`/api/series/${s.id}/metadata`, { method: "PUT", body, timeout: LOAD_TIMEOUT });
        stored = metadata;
        if (mine === opening) this.orig = sent;  // Save again, if a plugin fails, only sends what isn't saved yet
        // then the plugins' fields: each answers { message, leave } (leave: the series can't be shown now)
        const said = await this.inTime(emitPlugins("edit-save", [s], { strict: true }));
        const leave = said.find((r) => r.leave);
        if (leave) {  // e.g. moved to a locked library: back to the library instead of a password prompt
          toast(leave.message, 6000);
          const there = app.view === "series" && app.id === s.id;  // not from a page opened meanwhile
          done({ tell: false });
          if (there) location.hash = "#/library";
          return;
        }
        toast(metadata ? t("Saved. Your changes are kept when metadata is refreshed.")
          : said.map((r) => r.message).filter(Boolean).join(" ") || t("Saved"));
        done();
      } catch (e) {
        toast(stored ? t("The metadata is saved, the rest isn't: {error}", { error: e.message }) : e.message, 7000, "error");
        if (stored) done({ close: false });
      } finally {
        this.saving = false;
        running = null;
        over();
      }
    },
    // a save that never ends would keep the next opening waiting
    inTime(work) {
      return new Promise((ok, no) => {
        const timer = setTimeout(() => no(new Error(t("The server is taking too long to answer"))), LOAD_TIMEOUT);
        work.finally(() => clearTimeout(timer)).then(ok, no);
      });
    },
    // called before a request: what to do once it's saved. The dialog closes, unless it was opened again meanwhile, and
    // the page it was opened from is told (tell: false when the series can't be shown there any more)
    // close: false when only a part of it was saved
    finish() {
      const mine = opening, { onDone } = this.$store.app.edit;
      return ({ tell = true, close = true } = {}) => {
        if (close && mine === opening) this.close();
        dataChanged("series");
        if (tell) onDone?.();
      };
    },

    /* ---- poster ---- */
    // called before a request, as finish(): the dialog may have been opened again for this series meanwhile
    posterFinish() {
      const mine = opening, { id } = this.s, done = this.finish();
      return async () => {
        toast(t("Poster changed"));
        done();
        const { edit } = this.$store.app;
        if (mine === opening || !edit.open || edit.seriesId !== id) return;
        if (!this.s) return this.start();  // what's on its way may be from before
        const s = await api(`/api/series/${id}`).catch(() => null);
        if (!s || this.s?.id !== id) return;
        Object.assign(this.s, { poster: s.poster, poster_large: s.poster_large, poster_source: s.poster_source });
        this.previews = {};
      };
    },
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
      const mine = opening, done = this.posterFinish();
      const form = new FormData();
      form.append("file", this.file);
      try {
        const res = await fetch(`/api/series/${this.s.id}/poster/upload`, { method: "POST", body: form });
        if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
        done();
      } catch (e) { toast(e.message, 7000, "error"); } finally { if (mine === opening) this.uploading = false; }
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
      const b = this.pageBookObj, done = this.posterFinish();
      const body = source === "page" ? { source, book_id: b.id, page: Math.max(1, +this.pageNo || 1) - 1 } : { source };
      try {
        await api(`/api/series/${this.s.id}/poster`, { method: "POST", body });
        done();
      } catch (e) { toast(e.message, 7000, "error"); }
    },
  };
}
