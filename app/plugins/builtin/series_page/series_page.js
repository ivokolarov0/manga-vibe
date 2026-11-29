/* The built-in series page (view:series, Plugin API 18): seriesPage() is the component its markup
   (templates/views/series.html) uses. It keeps only what's open on the screen (the ⋯ menu, the dialogs,
   "show more", the number form); the series, its books and every action are MangaVibe.series. It uses
   nothing else from the app but window.MangaVibe, so a page of your own can do the same. */
MangaVibe.onStart(() => {
  const c = () => MangaVibe.series;
  const store = {
    get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch {} },
  };
  const MV = MangaVibe;  // MV.t() / MV.tn(): the texts, translated (the extractor knows MV.t)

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

  // ---- the bookcase's wood, painted pixel by pixel to its size: nothing repeats, so no seams ----
  const WOODS = {
    oak:    { wood: [154, 106, 60],  wall: [104, 70, 40],   grain: 1,   seed: 11 },
    walnut: { wood: [92, 59, 37],    wall: [62, 40, 25],    grain: 1,   seed: 23 },
    birch:  { wood: [214, 186, 145], wall: [160, 132, 98],  grain: 0.8, seed: 37 },
    white:  { wood: [234, 229, 220], wall: [176, 169, 158], grain: 0.3, seed: 41 },
  };
  function rng(seed) {
    let a = seed >>> 0;
    return () => {
      a = (a + 0x6D2B79F5) >>> 0;
      let x = a;
      x = Math.imul(x ^ (x >>> 15), x | 1);
      x ^= x + Math.imul(x ^ (x >>> 7), x | 61);
      return ((x ^ (x >>> 14)) >>> 0) / 4294967296;
    };
  }
  // smooth value noise and fractal noise, seeded
  function makeNoise(seed) {
    const R = rng(seed), p = new Uint8Array(512), a = Array.from({ length: 256 }, (_, i) => i);
    for (let i = 255; i > 0; i--) { const j = Math.floor(R() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; }
    for (let i = 0; i < 512; i++) p[i] = a[i & 255];
    const v = (i, j) => p[(p[i & 255] + j) & 255] / 255;
    function n(x, y) {
      const xi = Math.floor(x), yi = Math.floor(y), xf = x - xi, yf = y - yi;
      const u = xf * xf * (3 - 2 * xf), w = yf * yf * (3 - 2 * yf);
      const A = v(xi, yi), B = v(xi + 1, yi), C = v(xi, yi + 1), D = v(xi + 1, yi + 1);
      return A + (B - A) * u + (C - A) * w + (A - B - C + D) * u * w;
    }
    function f(x, y, oct) {
      let s = 0, amp = 0.5, fr = 1, norm = 0;
      for (let k = 0; k < oct; k++) { s += amp * n(x * fr, y * fr); norm += amp; amp *= 0.5; fr *= 2.03; }
      return s / norm;
    }
    return { n, f };
  }
  // A piece of wood with its grain along x: growth rings bent by noise, grain flowing around knots,
  // pores, fibres, spots and stains, and (for the back) planks with their own tone, joints and seams.
  const woodCache = new Map();
  function woodCanvas(W, H, base, o) {
    W = Math.max(1, Math.round(W)); H = Math.max(1, Math.round(H));
    const key = `${W}x${H}|${base}|${JSON.stringify(o)}`;
    if (woodCache.has(key)) return woodCache.get(key);
    const cv = document.createElement("canvas");
    cv.width = W; cv.height = H;
    const ctx = cv.getContext("2d");
    const img = ctx.createImageData(W, H), d = img.data;
    const R = rng(o.seed), N = makeNoise(o.seed * 31 + 7), st = o.strength;
    const planks = [];
    if (o.planks) {
      for (let y = 0; y < H;) {
        const ph = Math.round(o.plankMin + R() * (o.plankMax - o.plankMin));
        planks.push({ y0: y, y1: Math.min(H, y + ph), ox: R() * 9000, oy: R() * 9000, tone: (R() - 0.5) * 0.16,
          ring: 4 + R() * 8, slope: (R() - 0.5) * 0.025, joint: R() < 0.4 ? Math.round(W * (0.15 + R() * 0.7)) : -1 });
        y += ph;
      }
    } else {
      planks.push({ y0: 0, y1: H, ox: R() * 9000, oy: R() * 9000, tone: 0, ring: o.ring || 7, slope: (R() - 0.5) * 0.015, joint: -1 });
    }
    const knots = [];
    const nk = Math.round((W * H) / (o.knotEvery || 90000) * (0.4 + R() * 0.9));
    for (let k = 0; k < nk; k++) knots.push({ x: R() * W, y: R() * H, r: 2.5 + R() * (o.knotMax || 7) });
    const light = base.map((x) => Math.min(255, x * 1.17 + 8)), dark = base.map((x) => x * 0.5);
    for (const p of planks) {
      for (let y = p.y0; y < p.y1; y++) {
        const near = knots.filter((k) => Math.abs(y - k.y) < k.r * 4);
        for (let x = 0; x < W; x++) {
          const second = p.joint >= 0 && x > p.joint;
          const gx = x + p.ox + (second ? 1777 : 0), gy = y + p.oy + (second ? 413 : 0);
          let yy = gy + (N.f(gx / 260, gy / 42, 3) - 0.5) * 16 + x * p.slope;
          let kv = 0, kr = 0;
          for (const k of near) {
            const dx = (x - k.x) / (k.r * 2.6), dy = (y - k.y) / k.r, dd = dx * dx + dy * dy;
            if (dd < 12) {
              yy += (y >= k.y ? 1 : -1) * k.r * 1.7 * Math.exp(-dd * 0.55);
              if (dd < 1.4) { kv = Math.max(kv, 1 - dd / 1.4); kr = dd; }
            }
          }
          const rings = yy / p.ring + N.n(gx / 90, gy / 7) * 0.7;
          const late = Math.pow(0.5 + 0.5 * Math.cos(rings * 6.2832), 7);
          const tone = N.f(gx / 150, gy / 60, 2) - 0.5;
          const fiber = N.n(gx / 28, gy / 1.2) - 0.5;
          let pore = N.n(gx / 2.1, gy / 0.85); pore = pore > 0.8 ? (pore - 0.8) * 5 : 0;
          let spot = N.n(gx / 7 + 311, gy / 5.5 + 97); spot = spot > 0.83 ? (spot - 0.83) * 5 : 0;
          let stain = N.f(gx / 60 + 51, gy / 35 + 19, 2); stain = stain > 0.62 ? (stain - 0.62) * 2.2 : 0;
          let val = 0.62 + p.tone + tone * 0.32 * st - late * 0.3 * st - fiber * 0.12 * st
            - pore * 0.32 * st - spot * 0.38 * st - stain * 0.4 * st;
          if (kv > 0) val -= (0.32 + 0.18 * Math.cos(kr * 22)) * kv * st + kv * kv * 0.25 * st;
          val = val < 0 ? 0 : val > 1 ? 1 : val;
          const i = (y * W + x) * 4;
          d[i] = dark[0] + (light[0] - dark[0]) * val;
          d[i + 1] = dark[1] + (light[1] - dark[1]) * val;
          d[i + 2] = dark[2] + (light[2] - dark[2]) * val;
          d[i + 3] = 255;
        }
      }
    }
    ctx.putImageData(img, 0, 0);
    for (const p of planks) {
      if (p.y0 > 0) {
        ctx.fillStyle = "rgba(0,0,0,0.6)"; ctx.fillRect(0, p.y0 - 1, W, 2);
        ctx.fillStyle = "rgba(255,240,220,0.09)"; ctx.fillRect(0, p.y0 + 1, W, 1);
        const g = ctx.createLinearGradient(0, p.y0 + 1, 0, p.y0 + 6);
        g.addColorStop(0, "rgba(0,0,0,0.25)"); g.addColorStop(1, "rgba(0,0,0,0)");
        ctx.fillStyle = g; ctx.fillRect(0, p.y0 + 1, W, 5);
      }
      if (p.joint >= 0) {
        ctx.fillStyle = "rgba(0,0,0,0.5)"; ctx.fillRect(p.joint, p.y0, 1.5, p.y1 - p.y0);
        ctx.fillStyle = "rgba(255,240,220,0.07)"; ctx.fillRect(p.joint + 1.5, p.y0, 1, p.y1 - p.y0);
      }
    }
    if (woodCache.size > 40) woodCache.clear();
    woodCache.set(key, cv);
    return cv;
  }
  // a piece of wood into a rectangle; vertical: the grain runs up and down
  function grain(ctx, x, y, w, h, base, o, vertical) {
    if (w < 1 || h < 1) return;
    if (vertical) {
      const piece = woodCanvas(h, w, base, o);
      ctx.save(); ctx.translate(x + w, y); ctx.rotate(Math.PI / 2); ctx.drawImage(piece, 0, 0, h, w); ctx.restore();
    } else {
      ctx.drawImage(woodCanvas(w, h, base, o), x, y, w, h);
    }
  }
  const rgba = (rgb, a) => `rgba(${rgb.map((v) => Math.round(Math.max(0, Math.min(255, v)))).join(",")},${a})`;
  function gradient(ctx, x0, y0, x1, y1, stops) {
    const g = ctx.createLinearGradient(x0, y0, x1, y1);
    for (const [at, colour] of stops) g.addColorStop(at, colour);
    return g;
  }
  // the whole bookcase: frame, the back of planks, and a board under every row of books
  function paintCase(el, wd) {
    const cv = el.querySelector(":scope > canvas"), shelf = el.querySelector(".bc-shelf");
    const W = el.clientWidth, H = el.clientHeight;
    if (!cv || !shelf || !W || !H) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const sx = shelf.offsetLeft, sy = shelf.offsetTop, sw = shelf.offsetWidth, sh = shelf.offsetHeight;
    const row = shelf.querySelector(".bc-cell")?.offsetHeight || sh;  // every cell is one row tall
    const board = parseFloat(getComputedStyle(el).getPropertyValue("--bc-board")) || 24;
    const st = wd.grain, light = wd.wood.map((v) => v * 1.18 + 10), dark = shade(wd.wood, 0.7);
    const solid = (n) => ({ seed: wd.seed * 101 + n, strength: st, ring: 6, knotEvery: 140000, knotMax: 5 });

    grain(ctx, 0, 0, W, sy, wd.wood, solid(1), false);
    grain(ctx, 0, sy + sh, W, H - sy - sh, wd.wood, solid(2), false);
    grain(ctx, 0, sy, sx, sh, wd.wood, solid(3), true);
    grain(ctx, sx + sw, sy, W - sx - sw, sh, wd.wood, solid(4), true);
    grain(ctx, sx, sy, sw, sh, wd.wall, { seed: wd.seed * 101 + 9, strength: st, planks: true,
      plankMin: 54, plankMax: 104, knotEvery: 38000, knotMax: 8 }, false);

    ctx.fillStyle = rgba(light, 0.55); ctx.fillRect(0, 0, W, 1.5);
    ctx.fillStyle = "rgba(0,0,0,0.35)"; ctx.fillRect(sx - 1, sy, 1, sh); ctx.fillRect(sx + sw, sy, 1, sh);
    ctx.fillStyle = rgba(light, 0.25); ctx.fillRect(sx - 3, sy, 1, sh); ctx.fillRect(sx + sw + 2, sy, 1, sh);
    ctx.fillStyle = gradient(ctx, sx, 0, sx + sw, 0, [[0, "rgba(0,0,0,0.42)"], [0.07, "rgba(0,0,0,0)"],
      [0.93, "rgba(0,0,0,0)"], [1, "rgba(0,0,0,0.42)"]]);
    ctx.fillRect(sx, sy, sw, sh);

    const rows = Math.max(1, Math.round(sh / row));
    for (let r = 0; r < rows; r++) {
      const top = sy + r * row, by = top + row - board, topH = Math.round(board * 0.26);
      ctx.fillStyle = gradient(ctx, 0, top, 0, top + 46, [[0, "rgba(0,0,0,0.6)"], [1, "rgba(0,0,0,0)"]]);
      ctx.fillRect(sx, top, sw, 46);
      ctx.fillStyle = gradient(ctx, 0, by, 0, by + topH, [[0, rgba(shade(wd.wood, 0.85), 1)], [1, rgba(light, 1)]]);
      ctx.fillRect(sx, by, sw, topH);
      grain(ctx, sx, by + topH, sw, board - topH, wd.wood, solid(20 + r), false);
      ctx.fillStyle = rgba(light, 0.75); ctx.fillRect(sx, by + topH, sw, 1);
      ctx.fillStyle = gradient(ctx, 0, by + topH, 0, by + board, [[0, "rgba(0,0,0,0)"], [1, "rgba(0,0,0,0.28)"]]);
      ctx.fillRect(sx, by + topH, sw, board - topH);
      ctx.fillStyle = rgba(dark, 0.9); ctx.fillRect(sx, by + board - 1, sw, 1);
      ctx.fillStyle = gradient(ctx, sx, 0, sx + 26, 0, [[0, "rgba(0,0,0,0.3)"], [1, "rgba(0,0,0,0)"]]);
      ctx.fillRect(sx, by, 26, board);
      ctx.fillStyle = gradient(ctx, sx + sw, 0, sx + sw - 26, 0, [[0, "rgba(0,0,0,0.3)"], [1, "rgba(0,0,0,0)"]]);
      ctx.fillRect(sx + sw - 26, by, 26, board);
    }
  }

  Alpine.data("seriesPage", () => {
    const page = {
      // what's open on screen
      menuOpen: false, readerOpen: false,
      showAllTags: false, showSpoilers: false, descLong: false, descOpen: false,
      editing: null, form: {}, copied: false,
      del: { open: false, info: null, busy: false },
      seen: null,  // the series shown last: another one starts with "show more" and the tags closed again
      // the books as a grid of covers (the redesign, #303), the list with every button, or the shelf
      // (one spine per volume, #337); kept per browser
      bookView: store.get("series-book-view", "grid"),
      setBookView(v) {
        this.bookView = v;
        store.set("series-book-view", v);
      },

      // ---- the shelf (#337): MangaVibe.series.shelf drawn as a wooden bookcase ----
      shelfMenu: false,
      shelfWood: store.get("series-shelf-wood", "oak"),
      shelfMissing: store.get("series-shelf-missing", "1") === "1",
      woods: [["oak", MV.t("Oak")], ["walnut", MV.t("Walnut")], ["birch", MV.t("Birch")], ["white", MV.t("Painted white")]],
      setWood(k) { this.shelfWood = k; store.set("series-shelf-wood", k); this.shelfMenu = false; },
      toggleMissing() { this.shelfMissing = !this.shelfMissing; store.set("series-shelf-missing", this.shelfMissing ? "1" : "0"); },
      vol: null,         // the shelf item open in the volume dialog
      colours: {},       // picture url -> its spine colours, worked out from the picture

      get shelfItems() {
        const sh = c().shelf;
        return sh ? sh.items.filter((it) => this.shelfMissing || it.kind !== "missing") : [];
      },
      // read, reading (some of it) or unread, over all of the item's files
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
      spineNum(it) { return it.kind === "volume" ? MangaVibe.ui.number(it.number) : it.kind === "extra" ? "+" : ""; },
      spineLabel(it) {
        const name = it.kind === "volume" ? MV.t("Volume {n}", { n: MV.ui.number(it.number) }) : it.books[0]?.label || "";
        const st = this.volState(it);
        return st === "read" ? MV.t("{book}, read", { book: name })
          : st === "reading" ? MV.t("{book}, {pct}% read", { book: name, pct: this.volPct(it) }) : name;
      },
      // thickness follows the pages: a 200-page volume is about 26 px, kept between 15 and 46
      spineStyle(it) {
        const w = Math.max(15, Math.min(46, Math.round(this.volPages(it) / 7.6)));
        const url = it.books[0]?.thumbnail || "";
        const col = this.colourOf(url);
        return `--w:${w};--fs:${Math.max(9, Math.min(14, Math.round(w * 0.46)))}px;--img:url("${url}");` +
          `--c:${css(col.main)};--c2:${css(col.second)};--ink2:${ink(col.second)}`;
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

      // the volume dialog
      openVol(it) { this.vol = it; },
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
      // where reading goes on: the first file not finished, at its page; all read, the first again
      get volNext() {
        const bs = this.vol?.books || [];
        const b = bs.find((x) => !x.completed) || bs[0];
        return b ? { href: `#/read/${b.id}?page=${b.completed ? 0 : b.page || 0}`, b } : null;
      },
      get volReadLabel() {
        const st = this.vol ? this.volState(this.vol) : "unread";
        return st === "read" ? MV.t("Read again") : st === "reading" ? MV.t("Continue") : MV.t("Read");
      },
      async markVol(read) {
        for (const b of this.vol?.books || []) if (!!b.completed !== read) await c().toggleBook(b);
      },

      // paint the bookcase's wood to its size, again when it changes size or wood
      watchCase(el) {
        let timer = 0, painted = "";
        const paint = () => {
          clearTimeout(timer);
          timer = setTimeout(() => {
            const sig = `${el.clientWidth}x${el.clientHeight}|${this.shelfWood}`;
            if (!el.clientWidth || sig === painted) return;
            painted = sig;
            paintCase(el, WOODS[this.shelfWood] || WOODS.oak);
          }, painted ? 140 : 0);
        };
        new ResizeObserver(paint).observe(el);
        this.$watch("shelfWood", paint);
      },

      init() {
        this.$watch("$store.series.loads", async () => {
          const s = c().s;
          if (!s) return;
          if (this.seen !== s.id) {
            this.seen = s.id;
            Object.assign(this, { showAllTags: false, showSpoilers: false, descOpen: false, menuOpen: false });
          }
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
      markAll(read) { c().markAll(read); },
      toggleBook(b) { c().toggleBook(b); },
      readUpTo(b) { c().readUpTo(b); },
      unreadBefore(i) { return c().unreadBefore(i); },
      bookState(b) { return c().bookState(b); },
      progressPct(b) { return c().bookProgress(b); },

      // the Files tab: a file's own numbers
      startEdit(b) { this.form = c().numbersForm(b); this.editing = b.id; },
      async saveEdit(b) { if (await c().saveNumbers(b, this.form)) this.editing = null; },
      resetEdit(b) { this.editing = null; c().resetNumbers(b); },

      async copyPath() {
        if (!(await c().copyPath())) return;
        this.copied = true;
        clearTimeout(this.copiedTimer);
        this.copiedTimer = setTimeout(() => { this.copied = false; }, 1600);
      },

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
    for (const name of ["s", "books", "shelf", "tab", "error", "alt", "facts", "details", "genres", "tagList", "matchLabel",
                        "statusLabels", "readerModes", "readerModeLabel", "autoHint", "actionBusy", "choiceBusy",
                        "rescanning", "refreshing"]) {
      Object.defineProperty(page, name, { get: () => c()[name], enumerable: true });
    }
    return page;
  });
});
