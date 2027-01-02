/* The built-in series page (view:series, Plugin API 18): seriesPage() is the component its markup
   (templates/views/series.html) uses. It keeps only what's open on the screen (the ⋯ menu, the dialogs,
   "show more", the number form); the series, its books and every action are MangaVibe.series. It uses
   nothing else from the app but window.MangaVibe, so a page of your own can do the same. */
MangaVibe.onStart(() => {
  const c = () => MangaVibe.series;
  const MV = MangaVibe;  // MV.t() / MV.tn(): the texts, translated (the extractor knows MV.t)
  const store = {
    get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch {} },
  };

  // ---- spine colours, from the volume's cover ----
  const FALLBACK = { main: [110, 70, 60], second: [60, 38, 32] };
  const sampling = new Set();
  const lum = ([r, g, b]) => (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255;
  const shade = (rgb, f) => rgb.map((v) => v * f);
  const css = (rgb) => `rgb(${rgb.map((v) => Math.round(Math.max(0, Math.min(255, v)))).join(" ")})`;
  const ink = (rgb) => (lum(rgb) > 0.5 ? "#1b1410" : "#fbf6ef");
  // keep spines in a printed-ink range: not neon, not paper white, not pure black
  function fit(rgb, lo = 0.16, hi = 0.62) {
    const L = lum(rgb);
    if (L < lo) return rgb.map((v) => v + (lo - L) * 255 * 0.9);
    if (L > hi) return rgb.map((v) => v * (hi / L));
    return rgb;
  }
  // the cover's main colour (the most common saturated hue, weighted by how saturated) and a second one
  function sample(img) {
    const w = 36, h = 54, cv = document.createElement("canvas");
    cv.width = w; cv.height = h;
    const ctx = cv.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(img, 0, 0, w, h);
    const d = ctx.getImageData(0, 0, w, h).data;
    const buckets = Array.from({ length: 12 }, () => ({ wt: 0, r: 0, g: 0, b: 0 }));
    let ar = 0, ag = 0, ab = 0, n = 0;
    for (let i = 0; i < d.length; i += 4) {
      const r = d[i], g = d[i + 1], b = d[i + 2];
      const mx = Math.max(r, g, b), mn = Math.min(r, g, b), l = (mx + mn) / 510, ch = (mx - mn) / 255;
      ar += r; ag += g; ab += b; n++;
      if (ch < 0.12 || l < 0.08 || l > 0.94) continue;
      let hue = mx === r ? ((g - b) / (mx - mn)) % 6 : mx === g ? (b - r) / (mx - mn) + 2 : (r - g) / (mx - mn) + 4;
      hue = (hue * 60 + 360) % 360;
      const k = Math.floor(hue / 30) % 12, wt = ch * ch;
      Object.assign(buckets[k], { wt: buckets[k].wt + wt, r: buckets[k].r + r * wt, g: buckets[k].g + g * wt, b: buckets[k].b + b * wt });
    }
    const sorted = buckets.map((b, i) => ({ ...b, i })).sort((a, b) => b.wt - a.wt);
    const total = buckets.reduce((a, b) => a + b.wt, 0);
    const pick = (b) => [b.r / b.wt, b.g / b.wt, b.b / b.wt];
    const main = fit(total > n * 0.02 ? pick(sorted[0]) : [ar / n, ag / n, ab / n]);
    const two = sorted[1].wt > total * 0.12 && Math.abs(sorted[1].i - sorted[0].i) > 1;
    return { main, second: two ? fit(pick(sorted[1]), 0.18, 0.5) : shade(main, 0.55) };
  }

  // the bookcase: its sizes, the painted wood, the custom properties (js/bookcase.js, Plugin API 50)
  const BC = MV.bookcase;



  Alpine.data("seriesPage", () => {
    const page = {
      // what's open on screen
      menuOpen: false, readerOpen: false,
      showAllTags: false, showSpoilers: false, descLong: false, descOpen: false,
      editing: null, form: {}, copied: false,
      del: { open: false, info: null, busy: false },
      seen: null,  // the series shown last: another one starts with "show more" and the tags closed again
      // your bookmarks in this series (#400): [{book, label, version, bookmarks: [{page, note, moved}]}]
      marks: [],
      get markCount() { return this.marks.reduce((n, g) => n + g.bookmarks.length, 0); },
      async loadMarks(id) {
        let marks = [];
        try { marks = await MV.api(`/api/series/${id}/bookmarks`); } catch {}  // the page works without them
        if (c().s?.id === id) this.marks = marks;
      },
      // the books as a grid of covers (the redesign, #303), the list with every button, the shelf (one
      // spine per volume, #337) or all their pages: MangaVibe.series.bookView, each person's own per series
      setBookView(v) { c().setBookView(v); },

      // ---- all pages: a part for each book with its pages as small pictures, a click reads from there ----
      // At first only the book reading goes on in is open (pagesAt), worked out on each visit; coming back from
      // the reader finds the page as it was. A series with one book is only the pictures
      pagesAt: 0,        // that book's id; null: everything is read, so the first one; 0: no series yet
      pagesOpen: {},     // the parts opened or closed by hand: { book id: open }
      pagesVisit: 0,     // the visit (MangaVibe.series.visits) these two are for
      startPages() {
        const s = c().s;
        if (!s || this.pagesVisit === c().visits) return;
        Object.assign(this, { pagesVisit: c().visits, pagesAt: s.continue?.book_id ?? null, pagesOpen: {} });
      },
      pagesShown(b) {
        const books = c().books;
        return books.length === 1 || (this.pagesOpen[b.id] ?? b.id === (this.pagesAt ?? books[0]?.id));
      },
      togglePages(b) { this.pagesOpen[b.id] = !this.pagesShown(b); },
      // a light novel (a plugin's reader shows it) and a file that can't be read have none
      hasPages(b) { return !b.error && b.format !== "epub-text" && b.page_count > 0; },
      // the reader's own small pictures (THUMB_W in js/reader.js): the same ones in the server's cache
      pagePic(b, i) { return `/api/books/${b.id}/pages/${i}?v=${b.version}&w=200`; },
      isAt(b, i) { return !b.completed && b.page > 0 && b.page === i; },  // where you are in it

      // ---- the shelf (#337): MangaVibe.series.shelf drawn as a wooden bookcase ----
      shelfMenu: false,
      shelfMissing: store.get("series-shelf-missing", "1") === "1",
      toggleMissing() { this.shelfMissing = !this.shelfMissing; store.set("series-shelf-missing", this.shelfMissing ? "1" : "0"); },
      volKey: null,      // which shelf item the volume dialog shows (it follows the item through reloads)
      colours: {},       // picture url -> its spine colours, worked out from the picture
      narrow: matchMedia("(max-width: 560px)").matches,
      shelfWatched: false,  // the markup says how wide the Shelf view is (watchShelf(), Plugin API 95)
      shelfWidth: 0,        // …and how wide, once it shows
      shelfEnds: [],        // each shelf item's right margin, where a row must end early (MV.bookcase.rowEnds())
      watchShelf(el) {
        this.shelfWatched = true;
        BC.watchWidth(el, (w) => { this.shelfWidth = w; });
      },
      woodTex: {},       // the painted wood's pictures, by MV.bookcase.woodKey(), once they're ready

      get shelfItems() {
        const sh = c().shelf;
        return sh ? sh.items.filter((it) => this.shelfMissing || it.kind !== "missing") : [];
      },
      // the person's look (MangaVibe.series.bookshelf: Settings → Display → Bookshelf, #351) and the
      // bookcase's sizes for its book height, on this screen
      get shelfSize() { return BC.sizes(c().bookshelf.height, this.narrow, this.shelfWidth); },
      // the sizes, the wood, the turn, overlap and view from above, as custom properties for
      // bookcase.css; another height or wood is painted (and cached) for its own row height (on a phone
      // once the view's width is known, as the height depends on it; markup without watchShelf(), a
      // plugin's from before it, never tells it and gets the wood for the height as picked)
      get caseStyle() {
        const look = c().bookshelf, z = this.shelfSize, key = BC.woodKey(look.wood, z);
        const tex = this.woodTex[key];
        if (!tex && (!this.narrow || this.shelfWidth || !this.shelfWatched)) BC.woodTextures(look.wood, z).then((pics) => { this.woodTex[key] = pics; });
        return BC.caseStyle(look, z, tex);
      },
      // read, reading (some of it) or unread, over the item's files on the shelf
      volState(it) {
        const bs = it.books || [];
        if (!bs.length) return "unread";
        if (bs.every((b) => b.completed)) return "read";
        return bs.some((b) => b.completed || b.page > 0) ? "reading" : "unread";
      },
      volPct(it) {
        let all = 0, done = 0;
        for (const b of it.books || []) {
          const n = b.page_count || 1;
          all += n;
          done += b.completed ? n : Math.min(n, b.page || 0);
        }
        return all ? Math.round((done / all) * 100) : 0;
      },
      volPages(it) { return (it.books || []).reduce((a, b) => a + (b.page_count || 0), 0); },
      spineTitle(it) {
        return it.kind === "volume" || it.kind === "extra" ? c().s?.title || "" : it.books[0]?.label || "";
      },
      spineNum(it) {
        if (it.kind === "extra") return "+";
        return it.kind === "volume" ? (it.source === "estimate" ? "≈" : "") + MV.ui.number(it.number) : "";
      },
      spineLabel(it) {
        const name = it.kind === "volume" ? MV.t("Volume {n}", { n: MV.ui.number(it.number) }) : it.books[0]?.label || "";
        const st = this.volState(it);
        return st === "read" ? MV.t("{book}, read", { book: name })
          : st === "reading" ? MV.t("{book}, {pct}% read", { book: name, pct: this.volPct(it) }) : name;
      },
      // A book (#351): a box with the volume's cover on the front, the spine on the right, the paper on
      // top and the fore-edge on the left (bookcase.css). The spine is its own picture (#337 step 3), as
      // wide as the picture's shape says and nothing drawn over it; else the cover it's cut from (the
      // volume's, or the series' poster). The book's thickness (the spine's width) follows the pages, or
      // the shape of the spine's own picture (MV.bookcase.thickness()). A volume only partly here is
      // striped, one whose chapters were grouped by a guess has a dotted line
      spineClass(it) {
        return { "bc-extra": it.kind === "extra", "bc-pic": !!it.spine?.picture,
                 "bc-partial": !!it.partial, "bc-estimate": it.source === "estimate",
                 "bc-out": this.shelfOut === this.itemKey(it) };
      },
      frontOf(it) { return it.front?.picture || it.front?.cover || it.books[0]?.thumbnail || it.spine?.cover || ""; },
      thicknessOf(it, z) { return BC.thickness(this.volPages(it), z, it.spine?.picture ? it.spine.ratio : 0); },
      // the room an item takes in its row (bookcase.css): a missing volume's slot, the pile with the gap before
      // it (its label may be wider; it's the last item, so nothing depends on that), or a book
      itemSlot(it, z) {
        if (it.kind === "missing") return { w: 60 * z.s, tail: 0 };
        if (it.kind === "loose") return { w: 278 * z.s, tail: 0 };
        return BC.slot(this.thicknessOf(it, z), z, c().bookshelf);
      },
      spineStyle(it) {
        const pic = it.spine?.picture, z = this.shelfSize;
        const d = this.thicknessOf(it, z), fs = BC.titleSize(d, z.s);
        // the front (#351 step 3): its own cover picture, else the cover the book or the series chose
        const cover = this.frontOf(it);
        const url = pic || it.spine?.cover || cover;
        const col = this.colourOf(it.spine?.cover || url), front = this.colourOf(cover);
        return `--d:${d};--fs:${fs}px;--img:url("${url}");--cover:url("${cover}");--sheets:${BC.sheets(it.books[0]?.id || 0)};` +
          `--c:${css(col.main)};--c2:${css(col.second)};--ink2:${ink(col.second)};--cc:${css(front.main)}`;
      },
      colourOf(url) {
        if (this.colours[url]) return this.colours[url];
        if (url && !sampling.has(url)) {
          sampling.add(url);
          const img = new Image();
          img.onload = () => { try { this.colours[url] = sample(img); } catch {} };
          img.src = url;
        }
        return FALLBACK;
      },
      pileLabel(it) {
        const [a, b] = it.chapters || [];
        return a === undefined ? "" : a === b ? MV.t("Ch {n}", { n: MV.ui.number(a) })
          : MV.t("Ch {first}–{last}", { first: MV.ui.number(a), last: MV.ui.number(b) });
      },

      // the volume dialog: it finds its item in the shelf again after every reload, so it shows the
      // books' new state (marked read, progress) without being opened again
      // there's one of each volume and one pile, whichever files are in it; the others are known by their file
      itemKey(it) {
        const single = it.kind === "extra" || it.kind === "book";
        return `${it.kind}|${it.number ?? ""}|${single ? it.books[0]?.id : ""}`;
      },
      openVol(it) { this.volKey = this.itemKey(it); },
      // a book on the shelf: on touch (a finger or a pen) the first tap pulls it out of the row (as
      // hovering does with a mouse), the second opens it. A click from the keyboard (detail 0) opens it
      // at once, whatever pointer was used last. A tap anywhere else puts it back
      shelfOut: null,    // the item key of the book pulled out by a tap
      shelfPointer: "mouse",
      bookClick(it, e) {
        const key = this.itemKey(it), tap = this.shelfPointer !== "mouse" && e?.detail !== 0;
        if (tap && this.shelfOut !== key) { this.shelfOut = key; return; }
        this.shelfOut = null;
        this.openVol(it);
      },
      get vol() {
        return this.volKey ? this.shelfItems.find((it) => this.itemKey(it) === this.volKey) || null : null;
      },
      get volTitle() {
        const it = this.vol;
        if (!it) return "";
        if (it.kind === "volume") return MV.t("Volume {n}", { n: MV.ui.number(it.number) });
        if (it.kind === "loose") return this.pileLabel(it);
        return it.books[0]?.label || "";
      },
      get volFacts() {
        const it = this.vol;
        if (!it) return "";
        const out = [];
        if (it.kind === "volume" && it.chapters) out.push(this.pileLabel(it));
        out.push(MV.tn("{n} file", "{n} files", it.books.length));
        const pages = this.volPages(it);
        if (pages) out.push(MV.tn("{n} page", "{n} pages", pages));
        return out.join(" · ");
      },
      // where the volume's grouping came from (step 4), and how much of it is here
      get volSource() {
        const src = this.vol?.source;
        return src === "owner" ? MV.t("Chapters grouped by your own split")
          : src === "mangadex" ? MV.t("Chapters grouped with MangaDex’s volume list")
          : src === "estimate" ? MV.t("Chapters grouped by a guess from the series’ volume and chapter counts") : "";
      },
      get volPartial() {
        const p = this.vol?.partial;
        return p ? MV.t("{have} of {of} chapters here", { have: p.have, of: p.of }) : "";
      },

      // ---- the owner's own split of chapters into volumes (admins), from Shelf options ----
      split: { open: false, text: "", error: "", busy: false },
      get volumesNote() {
        const v = c().shelf?.volumes;
        if (!v?.source) return MV.t("Chapter files without a volume number aren’t in any volume yet.");
        return v.source === "owner" ? MV.t("The shelf uses your own split.")
          : v.source === "mangadex" ? MV.t("The shelf uses MangaDex’s volume list.")
          : MV.t("The shelf guesses from the series’ volume and chapter counts.");
      },
      // it starts from the owner's own split; else from the list in use only when that reads as one
      // (volumes 1, 2, 3… in order without gaps, ranges that don't overlap), so saving it unchanged
      // neither fails nor numbers volumes differently; else empty
      openSplit() {
        const v = c().shelf?.volumes;
        const list = v?.list || [];
        const clean = list.every(([n, a], i) => n === i + 1 && (i === 0 || a > list[i - 1][2]));
        const ranges = v?.split || (clean ? list.map(([, a, b]) => [a, b]) : []);
        const fmt = (n) => String(n);
        this.split = { open: true, error: "", busy: false,
                       text: ranges.map(([a, b]) => (a === b ? fmt(a) : `${fmt(a)}-${fmt(b)}`)).join(", ") };
        this.shelfMenu = false;
      },
      // "1-6, 7-12, 13-17": volume 1 is chapters 1 to 6... (commas, semicolons or new lines between)
      parseSplit(text) {
        const out = [];
        for (const part of text.split(/[,;\n]+/).map((p) => p.trim()).filter(Boolean)) {
          const m = part.match(/^(\d+(?:\.\d+)?)\s*(?:[-–—]\s*(\d+(?:\.\d+)?))?/);
          if (!m || m[0] !== part) throw new Error(MV.t("“{part}” isn’t a chapter range like 1-6", { part }));
          out.push([+m[1], m[2] === undefined ? +m[1] : +m[2]]);
        }
        return out;
      },
      async saveSplit() {
        let ranges;
        try { ranges = this.parseSplit(this.split.text); } catch (e) { this.split.error = e.message; return; }
        this.split.busy = true;
        const ok = await c().setVolumeSplit(ranges.length ? ranges : null);
        this.split.busy = false;
        if (ok) this.split.open = false;
      },
      async clearSplit() {
        this.split.busy = true;
        const ok = await c().setVolumeSplit(null);
        this.split.busy = false;
        if (ok) this.split.open = false;
      },

      // where reading goes on: the first file not finished, where it was left (the reader asks the server, this
      // page may be out of date, #644); all read, the first again from its start
      get volNext() {
        const bs = this.vol?.books || [];
        const b = bs.find((x) => !x.completed) || bs[0];
        return b ? { href: `#/read/${b.id}?page=${b.completed ? 0 : `${b.page || 0}&continue=book`}`, b } : null;
      },
      get volReadLabel() {
        const st = this.vol ? this.volState(this.vol) : "unread";
        return st === "read" ? MV.t("Read again") : st === "reading" ? MV.t("Continue") : MV.t("Read");
      },
      // the spine's picture, from the volume dialog (admins): its own, or which cover it's cut from.
      // Picking the cover the series uses means "as the series says" (null), so it follows later changes
      get seriesSpine() { return c().shelf?.spine_from || "volume"; },
      async setSeriesSpine(v) { this.shelfMenu = false; await c().setSpineFrom(v); },
      spineBusy: false,
      async spineJob(job) {
        if (this.spineBusy) return;
        this.spineBusy = true;
        try { await job(); } finally { this.spineBusy = false; }
      },
      setVolSpine(v) {
        const it = this.vol, b = it?.books[0];
        if (!b) return;
        // the choice first: the picture goes (for good, the original isn't kept) only once it's saved
        this.spineJob(async () => {
          if (await c().setBookSpine(b, v === this.seriesSpine ? null : v) && it.spine?.picture) await c().removeSpine(b);
        });
      },
      pickSpine() { if (!this.vol?.spine?.picture) this.$refs.spineFile?.click(); },
      spineFileChosen(e) {
        const file = e.target.files[0], b = this.vol?.books[0];
        e.target.value = "";
        if (file && b) this.spineJob(() => c().uploadSpine(b, file));
      },
      removeVolSpine() {
        const b = this.vol?.books[0];
        if (b) this.spineJob(() => c().removeSpine(b));
      },
      // the front's picture (#351 step 3), the same way, apart from the spine's
      get seriesCover() { return c().shelf?.cover_from || "volume"; },
      async setSeriesCover(v) { this.shelfMenu = false; await c().setCoverFrom(v); },
      setVolCover(v) {
        const it = this.vol, b = it?.books[0];
        if (!b) return;
        this.spineJob(async () => {
          if (await c().setBookCover(b, v === this.seriesCover ? null : v) && it.front?.picture) await c().removeCover(b);
        });
      },
      pickCover() { if (!this.vol?.front?.picture) this.$refs.coverFile?.click(); },
      coverFileChosen(e) {
        const file = e.target.files[0], b = this.vol?.books[0];
        e.target.value = "";
        if (file && b) this.spineJob(() => c().uploadCover(b, file));
      },
      removeVolCover() {
        const b = this.vol?.books[0];
        if (b) this.spineJob(() => c().removeCover(b));
      },
      marking: false,
      // the volume read or unread: its files, and the chapter files its volume file already holds
      // (`also`), so the series' unread count and Continue agree with the shelf
      async markVol(read) {
        const it = this.vol;
        if (!it || this.marking) return;
        this.marking = true;
        try { await c().markBooks([...it.books, ...it.also], read); } finally { this.marking = false; }
      },

      init() {
        const mq = matchMedia("(max-width: 560px)");
        mq.addEventListener("change", (e) => { this.narrow = e.matches; });
        // worked out once per change, not once per book
        Alpine.effect(() => {
          const z = this.shelfSize, width = this.shelfWidth;
          this.shelfEnds = width ? BC.rowEnds(this.shelfItems.map((it) => this.itemSlot(it, z)), width, z) : [];
        });
        // the same series opened again isn't always loaded again; when it is, after the load (below)
        this.$watch("$store.series.visits", async () => {
          await this.$nextTick();
          if (!c().loading && String(c().s?.id) === String(this.$store.app.id)) this.startPages();
        });
        this.$watch("$store.series.loads", async () => {
          const s = c().s;
          if (!s) return;
          if (this.seen !== s.id) {
            this.seen = s.id;
            Object.assign(this, { showAllTags: false, showSpoilers: false, descOpen: false, menuOpen: false, volKey: null, shelfOut: null, marks: [] });
            this.clearPicked();
          }
          this.startPages();
          this.loadMarks(s.id);  // again on every load: back from the reader, new ones show
          await this.$nextTick();
          const d = this.$refs.desc;  // scrollHeight is the full text height, even while it's shortened
          this.descLong = !!d && d.scrollHeight > parseFloat(getComputedStyle(d).lineHeight) * 6.5;
        });
      },

      get visibleTags() {
        return c().tagList.filter((tag, i) => (this.showAllTags || i < 12) && (!tag.spoiler || this.showSpoilers));
      },
      get spoilerCount() { return c().tagList.filter((tag) => tag.spoiler).length; },
      tagUrl(name) { return MangaVibe.ui.libraryUrl({ genre: name }); },
      // the Author row: the writers and artists (the API's `creators`, without translators and other
      // staff), each name once with its roles ("OTO Hisamu" as Author and Artist: one link)
      get authors() {
        return (c().s?.creators || []).map((a) => ({ name: a.name, roles: a.roles.join(", ") }));
      },
      authorUrl(name) { return MangaVibe.ui.libraryUrl({ author: name }); },

      // the actions, as the markup calls them
      back() { c().back(); },
      setStatus(v) { c().setStatus(v); },
      setChoice(choice, v) { c().setChoice(choice, v.slice(1)); },  // options carry a "=", so one may be ""
      runAction(a) { c().runAction(a); },
      fixMatch() { c().fixMatch(); },
      editInfo(tab) { c().edit(tab); },
      toggleFav() { c().toggleFavorite(); },
      refreshMeta() { c().refreshMetadata(); },
      async setReader(v) { await c().setReadingMode(v); this.readerOpen = false; },
      setTab(tab) { c().setTab(tab); },
      rescan() { c().rescan(); },
      reload() { c().reload(); },
      markAll(read) { c().markAll(read); },
      toggleBook(b) { c().toggleBook(b); },
      readUpTo(b) { c().readUpTo(b); },
      unreadBefore(i) { return c().unreadBefore(i); },
      bookState(b, withPages) { return c().bookState(b, withPages); },
      progressPct(b) { return c().bookProgress(b); },

      // the Files tab: a file's own numbers
      startEdit(b) { this.form = c().numbersForm(b); this.editing = b.id; },
      async saveEdit(b) { if (await c().saveNumbers(b, this.form)) this.editing = null; },
      resetEdit(b) { this.editing = null; c().resetNumbers(b); },

      // the Files tab: several files at once (#340). Tick files; Shift+click (or "Range" on a phone, no
      // Shift there) ticks every file between the one ticked last (the anchor) and this one, like a file
      // manager: another Shift+click from the same anchor grows or shrinks that range again.
      picked: {},       // book id -> true
      anchor: null,     // the file clicked last without Shift
      base: null,       // what was ticked before the range from the anchor (null: no range yet)
      rangeMode: false, // the phone's Shift: the next tick is a range
      manyVolume: "", manyMenu: false, manyBusy: false,
      get pickedIds() { return c().books.filter((b) => this.picked[b.id]).map((b) => b.id); },
      get pickedCount() { return this.pickedIds.length; },
      pick(b, e) {
        const ids = c().books.map((x) => x.id);
        const from = ids.indexOf(this.anchor), to = ids.indexOf(b.id);
        // a range needs an anchor, and another file than it (the anchor itself: a plain toggle)
        const range = (e.shiftKey || this.rangeMode) && from >= 0 && to >= 0 && from !== to;
        this.rangeMode = false;  // Range is for the next tick only, a range or not
        if (range) {
          if (this.base === null) this.base = { ...this.picked };
          const on = !!this.base[this.anchor];  // the range takes the anchor's state
          const sel = { ...this.base };
          for (const id of ids.slice(Math.min(from, to), Math.max(from, to) + 1)) {
            if (on) sel[id] = true; else delete sel[id];
          }
          this.picked = sel;
        } else {
          const sel = { ...this.picked };
          if (sel[b.id]) delete sel[b.id]; else sel[b.id] = true;
          this.picked = sel;
          Object.assign(this, { anchor: b.id, base: null });
        }
        e.target.checked = !!this.picked[b.id];  // the browser ticked or unticked it already
      },
      pickAll() { this.picked = Object.fromEntries(c().books.map((b) => [b.id, true])); this.base = null; },
      clearPicked() {
        Object.assign(this, { picked: {}, anchor: null, base: null, rangeMode: false, manyMenu: false, manyVolume: "" });
      },
      async saveMany(change) {  // { volume }, { extra }, { hidden } or { reset: true }
        this.manyMenu = false;
        this.manyBusy = true;
        const ok = await c().saveMany(this.pickedIds, change);
        this.manyBusy = false;
        // a row's number form left open holds the old numbers: saving it would undo this
        if (ok) { this.clearPicked(); this.editing = null; }
      },
      setManyVolume() {
        const v = this.manyVolume === "" || this.manyVolume === null ? NaN : +this.manyVolume;
        if (!Number.isFinite(v) || v < 0) {  // Infinity would go out as null: "the file names' volume"
          MV.toast(MV.t("Enter a volume number"));
          return;
        }
        this.saveMany({ volume: v });
      },

      // the Files tab: the order by hand (#530). A row is dragged by its handle (mouse, touch or pen), or
      // moved with the arrow keys while the handle has the focus. The row follows the pointer, a line
      // shows where it would go, and the list itself changes once, on the drop
      dragId: null,     // the book being dragged
      dropAt: null,     // { id, after }: the row with the line, and the line's side; null: its own place
      get movable() { return c().books.filter((b) => c().canMove(b)); },
      get placedCount() { return c().books.filter((b) => b.placed).length; },
      canMove(b) { return c().canMove(b); },
      resetPlace(b) { c().resetPlace(b); },
      resetOrder() { c().resetOrder(); },
      moveKey(b, by) {
        const at = this.movable.findIndex((x) => x.id === b.id), to = at + by;
        if (this.dragId !== null || to < 0 || to >= this.movable.length) return;
        c().moveBook(b, to, 600);
        this.$nextTick(() => {  // the row was taken out and put back: the focus with it
          const row = this.$root.querySelector(`tr[data-book="${b.id}"]`);
          row?.scrollIntoView({ block: "nearest" });
          row?.querySelector(".move-handle").focus({ preventScroll: true });
        });
      },
      dragStart(b, e) {
        if (e.button !== 0 || this.dragId !== null) return;  // one pointer at a time
        const handle = e.currentTarget, row = handle.closest("tr"), body = row.parentElement;
        const page = document.scrollingElement, pointer = e.pointerId;
        const startY = e.clientY, startScroll = page.scrollTop;
        let y = startY, shift = 0, to = null, frame = 0, last = 0;
        handle.setPointerCapture(pointer);
        this.dragId = b.id;
        document.documentElement.classList.add("dragging-file");

        const place = () => {
          // never past the list's ends: that would make the page longer, and scrolling would never stop
          const list = body.getBoundingClientRect(), r = row.getBoundingClientRect(), top = r.top - shift;
          shift = Math.max(list.top - top, Math.min(list.bottom - r.height - top, y - startY + page.scrollTop - startScroll));
          row.style.translate = `0 ${shift}px`;
          const rows = this.movable.map((x) => body.querySelector(`tr[data-book="${x.id}"]`));
          const from = rows.indexOf(row);
          const others = rows.filter((r) => r && r !== row);
          to = others.filter((r) => { const q = r.getBoundingClientRect(); return q.top + q.height / 2 < y; }).length;
          const mark = from < 0 || to === from ? null
            : { id: +(to < from ? others[to] : others[to - 1]).dataset.book, after: to > from };
          if (mark?.id !== this.dropAt?.id || mark?.after !== this.dropAt?.after) this.dropAt = mark;
        };
        // near the top or bottom of the screen the page scrolls, faster closer to the edge
        const scroll = (now) => {
          const zone = Math.min(110, innerHeight / 4), ms = Math.min(50, now - (last || now));
          last = now;
          const into = y < zone ? y - zone : y > innerHeight - zone ? y - innerHeight + zone : 0;
          if (into && y !== startY) {
            page.scrollTop += Math.max(-1, Math.min(1, into / zone)) * ms * 1.2;
            place();
          }
          frame = requestAnimationFrame(scroll);
        };
        const move = (ev) => { if (ev.pointerId === pointer) { y = ev.clientY; place(); } };
        const end = (drop) => {
          cancelAnimationFrame(frame);
          document.removeEventListener("pointermove", move);
          document.removeEventListener("pointerup", up);
          document.removeEventListener("pointercancel", cancel);
          handle.removeEventListener("lostpointercapture", cancel);
          document.removeEventListener("keydown", key, true);
          document.documentElement.classList.remove("dragging-file");
          row.style.translate = "";
          const go = drop && this.dropAt;
          Object.assign(this, { dragId: null, dropAt: null });
          if (go) c().moveBook(b, to);
        };
        const up = (ev) => { if (ev.pointerId === pointer) end(true); };
        const cancel = (ev) => { if (ev.pointerId === pointer) end(false); };
        const key = (ev) => {  // Escape puts it back; it's not for the ticked files then
          if (ev.key !== "Escape") return;
          ev.preventDefault();
          ev.stopPropagation();
          end(false);
        };
        document.addEventListener("pointermove", move);
        document.addEventListener("pointerup", up);
        document.addEventListener("pointercancel", cancel);
        handle.addEventListener("lostpointercapture", cancel);
        document.addEventListener("keydown", key, true);
        frame = requestAnimationFrame(scroll);
      },

      async copyPath() {
        if (!(await c().copyPath())) return;
        this.copied = true;
        clearTimeout(this.copiedTimer);
        this.copiedTimer = setTimeout(() => { this.copied = false; }, 1600);
      },

      // delete some of the files (#694): one book's own button, or the ticked ones
      async deleteBooks(books) {
        const done = await c().deleteBooks(books);
        if (done === "series") {
          this.volKey = null;  // the volume dialog would lie over the other one
          this.openDelete();
        }
        if (books.some((b) => b.id === this.editing) && done === true) this.editing = null;
        return done === true;
      },
      async deletePicked() {
        this.manyMenu = false;
        this.manyBusy = true;
        try {
          if (await this.deleteBooks(c().books.filter((b) => this.picked[b.id]))) this.clearPicked();
        } finally { this.manyBusy = false; }
      },
      deleteLabel(b) { return c().deleteLabel(b); },
      isDeleting(b) { return c().isDeleting(b); },

      // delete the series and its folder: what it would delete first, then yes or no
      async openDelete() {
        this.del = { open: true, info: null, busy: false };
        const info = await c().deleteInfo();
        if (info) this.del.info = info; else this.del.open = false;
      },
      closeDelete() { if (!this.del.busy) this.del.open = false; },
      async confirmDelete() {
        this.del.busy = true;
        await c().delete();
        this.del = { open: false, info: null, busy: false };
      },

      sizeText: MangaVibe.ui.fileSize,
      mb(n) { return MangaVibe.fmtNum(n / 1048576, { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + " MB"; },
      n: MangaVibe.ui.number,
    };
    // what the markup reads from MangaVibe.series under the same names
    for (const name of ["s", "books", "bookView", "shelf", "bookcaseError", "tab", "error", "loading", "alt", "facts", "details", "genres",
                        "tagList", "matchLabel", "statusLabels", "readerModes", "readerModeLabel", "autoHint",
                        "deletingBooks", "actionBusy", "choiceBusy","rescanning", "refreshing"]) {
      Object.defineProperty(page, name, { get: () => c()[name], enumerable: true });
    }
    return page;
  });
});
