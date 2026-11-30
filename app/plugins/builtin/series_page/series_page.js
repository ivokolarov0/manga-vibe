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

  /* ---- the bookcase's wood ----
     Painted once per wood, row height and screen density, then repeated by CSS: a strip of three rows
     (back planks and the board under them; three so neighbouring rows differ) and the frame's strips.
     Every piece repeats sideways without a seam: the noise, the knots and the joints wrap around at the
     tile's width. Painted in short slices, so the page never freezes; cached for the whole visit. */
  const TILE_W = 1040;  // CSS px; the wood's sideways period
  // the bookcase's sizes in CSS px, per Settings → Display → Shelf spine size (shelf_spine_size, #346):
  // a spine's height, the room above it, the board, the frame's sides and its painted strips (top,
  // bottom, and turned upright the sides); smaller on a phone. Large is 2.5 times the first size (big
  // enough to read spine pictures), Small that first size, Medium (the default) in between. The boards
  // and the frame change less than the spines, so they stay boards, not beams. Everything else on the
  // shelf (widths, titles, the ribbon, the marks, the slots, the pile) follows --bc-s: h / 490
  const SHELF_SIZES = {
    small:  { wide: { h: 196, clear: 34, board: 24, side: 18 }, narrow: { h: 156, clear: 28, board: 20, side: 12 }, frame: 24 },
    medium: { wide: { h: 368, clear: 50, board: 32, side: 24 }, narrow: { h: 293, clear: 42, board: 26, side: 16 }, frame: 28 },
    large:  { wide: { h: 490, clear: 60, board: 36, side: 28 }, narrow: { h: 390, clear: 50, board: 30, side: 18 }, frame: 32 },
  };
  const LARGE_H = SHELF_SIZES.large.wide.h;
  const WOODS = {
    oak:    { wood: [154, 106, 60],  wall: [104, 70, 40],   grain: 1,   seed: 11, mark: "rgb(255 240 220)" },
    walnut: { wood: [92, 59, 37],    wall: [62, 40, 25],    grain: 1,   seed: 23, mark: "rgb(255 240 220)" },
    birch:  { wood: [214, 186, 145], wall: [160, 132, 98],  grain: 0.8, seed: 37, mark: "rgb(40 26 14)" },
    white:  { wood: [234, 229, 220], wall: [176, 169, 158], grain: 0.3, seed: 41, mark: "rgb(40 30 22)" },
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
  // the uneven lines between the sheets on a book's top, the same for a book every time (#351)
  function sheets(seed) {
    const r = rng(seed * 131 + 1), p = [];
    for (let i = 0; i < 7; i++) {
      const q = (6 + r() * 88).toFixed(1), a = (0.18 + r() * 0.3).toFixed(2);
      p.push(`linear-gradient(to bottom,transparent ${q}%,rgb(110 88 55/${a}) ${q}%,rgb(110 88 55/${a}) calc(${q}% + 1px),transparent calc(${q}% + 1px))`);
    }
    return p.join(",");
  }
  // smooth value noise that repeats every `period` lattice cells along x; f() adds octaves
  function makeNoise(seed) {
    const R = rng(seed), p = new Uint8Array(512), a = Array.from({ length: 256 }, (_, i) => i);
    for (let i = 255; i > 0; i--) { const j = Math.floor(R() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; }
    for (let i = 0; i < 512; i++) p[i] = a[i & 255];
    const mod = (i, m) => ((i % m) + m) % m;
    const v = (i, j, period) => p[(p[mod(i, period) & 255] + j) & 255] / 255;
    function n(x, y, period) {
      const xi = Math.floor(x), yi = Math.floor(y), xf = x - xi, yf = y - yi;
      const u = xf * xf * (3 - 2 * xf), w = yf * yf * (3 - 2 * yf);
      const A = v(xi, yi, period), B = v(xi + 1, yi, period), C = v(xi, yi + 1, period), D = v(xi + 1, yi + 1, period);
      return A + (B - A) * u + (C - A) * w + (A - B - C + D) * u * w;
    }
    function f(x, y, period, oct) {
      let s = 0, amp = 0.5, fr = 1, norm = 0;
      for (let k = 0; k < oct; k++) { s += amp * n(x * fr, y * fr, period * fr); norm += amp; amp *= 0.5; fr *= 2; }
      return s / norm;
    }
    return { n, f };
  }
  const pause = () => new Promise((done) => setTimeout(done));

  /* One band of wood with its grain along x, into ctx at y0 (CSS px; the canvas is `dpr` times bigger):
     growth rings bent by noise, grain flowing around knots, pores, fibres, spots and stains, and with
     `planks` separate boards with their own tone, seams and joints. u = x / TILE_W, so a noise scale
     "k" means k cells per tile and everything wraps around at the tile's width. */
  async function paintBand(ctx, dpr, y0, H, base, o) {
    const W = TILE_W, R = rng(o.seed), N = makeNoise(o.seed * 31 + 7), st = o.strength;
    const planks = [];
    if (o.planks) {
      for (let y = 0; y < H;) {
        const ph = Math.round(o.plankMin + R() * (o.plankMax - o.plankMin));
        planks.push({ y0: y, y1: Math.min(H, y + ph), oy: R() * 9000, tone: (R() - 0.5) * 0.16, ring: 4 + R() * 8,
          joint: R() < 0.45 ? 0.15 + R() * 0.7 : -1 });
        y += ph;
      }
    } else {
      planks.push({ y0: 0, y1: H, oy: R() * 9000, tone: 0, ring: o.ring || 7, joint: -1 });
    }
    const knots = [];
    const nk = Math.round((W * H) / (o.knotEvery || 90000) * (0.4 + R() * 0.9));
    for (let k = 0; k < nk; k++) knots.push({ x: R() * W, y: R() * H, r: 2.5 + R() * (o.knotMax || 7) });
    const light = base.map((x) => Math.min(255, x * 1.17 + 8)), dark = base.map((x) => x * 0.5);
    const PW = Math.round(W * dpr), PH = Math.round(H * dpr);
    const img = ctx.createImageData(PW, PH), d = img.data;
    let started = performance.now();
    for (let py = 0; py < PH; py++) {
      const y = py / dpr, p = planks.find((q) => y < q.y1) || planks[planks.length - 1];
      const near = knots.filter((k) => Math.abs(y - k.y) < k.r * 4);
      for (let px = 0; px < PW; px++) {
        const x = px / dpr, u = x / W;
        const second = p.joint >= 0 && u > p.joint;  // the other length of board, after its joint
        const gy = y + p.oy + (second ? 413 : 0), us = u + (second ? 0.37 : 0);
        let yy = gy + (N.f(us * 4, gy / 42, 4, 3) - 0.5) * 16;
        let kv = 0, kr = 0;
        for (const k of near) {
          let dx = x - k.x;
          if (dx > W / 2) dx -= W; else if (dx < -W / 2) dx += W;  // knots wrap around too
          const ex = dx / (k.r * 2.6), ey = (y - k.y) / k.r, dd = ex * ex + ey * ey;
          if (dd < 12) {
            yy += (y >= k.y ? 1 : -1) * k.r * 1.7 * Math.exp(-dd * 0.55);
            if (dd < 1.4) { kv = Math.max(kv, 1 - dd / 1.4); kr = dd; }
          }
        }
        const rings = yy / p.ring + N.n(us * 12, gy / 7, 12) * 0.7;
        const late = Math.pow(0.5 + 0.5 * Math.cos(rings * 6.2832), 7);
        const tone = N.f(us * 7, gy / 60, 7, 2) - 0.5;
        const fiber = N.n(us * 37, gy / 1.2, 37) - 0.5;
        let pore = N.n(us * 495, gy / 0.85, 495); pore = pore > 0.8 ? (pore - 0.8) * 5 : 0;
        let spot = N.n(us * 149 + 3, gy / 5.5 + 97, 149); spot = spot > 0.83 ? (spot - 0.83) * 5 : 0;
        let stain = N.f(us * 17 + 5, gy / 35 + 19, 17, 2); stain = stain > 0.62 ? (stain - 0.62) * 2.2 : 0;
        let val = 0.62 + p.tone + tone * 0.32 * st - late * 0.3 * st - fiber * 0.12 * st
          - pore * 0.32 * st - spot * 0.38 * st - stain * 0.4 * st;
        if (kv > 0) val -= (0.32 + 0.18 * Math.cos(kr * 22)) * kv * st + kv * kv * 0.25 * st;
        val = val < 0 ? 0 : val > 1 ? 1 : val;
        const i = (py * PW + px) * 4;
        d[i] = dark[0] + (light[0] - dark[0]) * val;
        d[i + 1] = dark[1] + (light[1] - dark[1]) * val;
        d[i + 2] = dark[2] + (light[2] - dark[2]) * val;
        d[i + 3] = 255;
      }
      if (performance.now() - started > 12) { await pause(); started = performance.now(); }
    }
    ctx.putImageData(img, 0, Math.round(y0 * dpr));
    // seams between planks; a joint shows at its place and where the tile starts again
    ctx.save();
    ctx.scale(dpr, dpr);
    for (const p of planks) {
      if (p.y0 > 0) {
        ctx.fillStyle = "rgba(0,0,0,0.6)"; ctx.fillRect(0, y0 + p.y0 - 1, W, 2);
        ctx.fillStyle = "rgba(255,240,220,0.09)"; ctx.fillRect(0, y0 + p.y0 + 1, W, 1);
        ctx.fillStyle = gradient(ctx, 0, y0 + p.y0 + 1, 0, y0 + p.y0 + 6, [[0, "rgba(0,0,0,0.25)"], [1, "rgba(0,0,0,0)"]]);
        ctx.fillRect(0, y0 + p.y0 + 1, W, 5);
      }
      if (p.joint >= 0) {
        for (const jx of [p.joint * W, 0]) {
          ctx.fillStyle = "rgba(0,0,0,0.5)"; ctx.fillRect(jx, y0 + p.y0, 1.5, p.y1 - p.y0);
          ctx.fillStyle = "rgba(255,240,220,0.07)"; ctx.fillRect(jx + 1.5, y0 + p.y0, 1, p.y1 - p.y0);
        }
      }
    }
    ctx.restore();
  }
  const rgba = (rgb, a) => `rgba(${rgb.map((v) => Math.round(Math.max(0, Math.min(255, v)))).join(",")},${a})`;
  function gradient(ctx, x0, y0, x1, y1, stops) {
    const g = ctx.createLinearGradient(x0, y0, x1, y1);
    for (const [at, colour] of stops) g.addColorStop(at, colour);
    return g;
  }
  const toUrl = (cv) => new Promise((done) => cv.toBlob((blob) => done(URL.createObjectURL(blob))));

  // the three-row strip behind the books: per row the back planks, the shadow the board above throws,
  // and the board itself (its top seen from a little above, then its front edge)
  async function rowStrip(wd, row, board, dpr) {
    const cv = document.createElement("canvas");
    cv.width = Math.round(TILE_W * dpr); cv.height = Math.round(row * 3 * dpr);
    const ctx = cv.getContext("2d");
    const light = wd.wood.map((v) => v * 1.18 + 10), dark = shade(wd.wood, 0.7), topH = Math.round(board * 0.26);
    for (let r = 0; r < 3; r++) {
      const top = r * row, by = top + row - board;
      await paintBand(ctx, dpr, top, row - board, wd.wall, { seed: wd.seed * 101 + 9 + r, strength: wd.grain,
        planks: true, plankMin: 54, plankMax: 104, knotEvery: 38000, knotMax: 8 });
      await paintBand(ctx, dpr, by + topH, board - topH, wd.wood, { seed: wd.seed * 101 + 20 + r, strength: wd.grain,
        ring: 6, knotEvery: 140000, knotMax: 5 });
      ctx.save();
      ctx.scale(dpr, dpr);
      // the board above's shadow, as deep as the row is tall (90 px on the Large size)
      const fall = Math.round((row - board) * 0.165);
      ctx.fillStyle = gradient(ctx, 0, top, 0, top + fall, [[0, "rgba(0,0,0,0.6)"], [1, "rgba(0,0,0,0)"]]);
      ctx.fillRect(0, top, TILE_W, fall);
      ctx.fillStyle = gradient(ctx, 0, by, 0, by + topH, [[0, rgba(shade(wd.wood, 0.85), 1)], [1, rgba(light, 1)]]);
      ctx.fillRect(0, by, TILE_W, topH);
      ctx.fillStyle = rgba(light, 0.75); ctx.fillRect(0, by + topH, TILE_W, 1);
      ctx.fillStyle = gradient(ctx, 0, by + topH, 0, by + board, [[0, "rgba(0,0,0,0)"], [1, "rgba(0,0,0,0.28)"]]);
      ctx.fillRect(0, by + topH, TILE_W, board - topH);
      ctx.fillStyle = rgba(dark, 0.9); ctx.fillRect(0, by + board - 1, TILE_W, 1);
      ctx.restore();
    }
    return toUrl(cv);
  }
  // the frame: a strip with the grain across (top and bottom) and the same turned upright (the sides)
  async function frameStrips(wd, H, dpr) {
    const cv = document.createElement("canvas");
    cv.width = Math.round(TILE_W * dpr); cv.height = Math.round(H * dpr);
    await paintBand(cv.getContext("2d"), dpr, 0, H, wd.wood, { seed: wd.seed * 101 + 1, strength: wd.grain,
      ring: 6, knotEvery: 140000, knotMax: 5 });
    const side = document.createElement("canvas");
    side.width = cv.height; side.height = cv.width;
    const sctx = side.getContext("2d");
    sctx.translate(side.width, 0); sctx.rotate(Math.PI / 2); sctx.drawImage(cv, 0, 0);
    return { frame: await toUrl(cv), side: await toUrl(side) };
  }
  const woodJobs = new Map();  // key -> promise of { back, frame, side } (object URLs), kept for the visit
  function woodTextures(kind, row, board, frame, dpr) {
    const key = `${kind}|${row}|${board}|${frame}|${dpr}`;
    if (!woodJobs.has(key)) {
      const wd = WOODS[kind] || WOODS.oak;
      woodJobs.set(key, (async () => ({ back: await rowStrip(wd, row, board, dpr), ...await frameStrips(wd, frame, dpr) }))());
    }
    return woodJobs.get(key);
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
      // (one spine per volume, #337): MangaVibe.series.bookView, each person's own per series
      setBookView(v) { c().setBookView(v); },

      // ---- the shelf (#337): MangaVibe.series.shelf drawn as a wooden bookcase ----
      shelfMenu: false,
      shelfWood: store.get("series-shelf-wood", "oak"),
      shelfMissing: store.get("series-shelf-missing", "1") === "1",
      woods: [["oak", MV.t("Oak")], ["walnut", MV.t("Walnut")], ["birch", MV.t("Birch")], ["white", MV.t("Painted white")]],
      setWood(k) { this.shelfWood = k; store.set("series-shelf-wood", k); this.shelfMenu = false; },
      toggleMissing() { this.shelfMissing = !this.shelfMissing; store.set("series-shelf-missing", this.shelfMissing ? "1" : "0"); },
      volKey: null,      // which shelf item the volume dialog shows (it follows the item through reloads)
      colours: {},       // picture url -> its spine colours, worked out from the picture
      narrow: matchMedia("(max-width: 560px)").matches,
      woodTex: {},       // the painted wood's pictures, by woodTextures() key, once they're ready

      get shelfItems() {
        const sh = c().shelf;
        return sh ? sh.items.filter((it) => this.shelfMissing || it.kind !== "missing") : [];
      },
      // the chosen size (MangaVibe.series.shelfSize): its wide and phone sizes, and the scale of the rest
      get shelfSize() {
        const z = SHELF_SIZES[c().shelfSize] || SHELF_SIZES.medium;
        return { ...(this.narrow ? z.narrow : z.wide), frame: z.frame, s: z.wide.h / LARGE_H };
      },
      // the bookcase's sizes and wood, as custom properties for bookcase.css; another size or wood is
      // painted (and cached) for its own row height
      get caseStyle() {
        const d = this.shelfSize;
        const wd = WOODS[this.shelfWood] || WOODS.oak, row = d.h + d.clear + d.board;
        const dpr = Math.min(2, window.devicePixelRatio || 1);
        const key = `${this.shelfWood}|${row}|${d.board}|${d.frame}|${dpr}`;
        const tex = this.woodTex[key];
        if (!tex) woodTextures(this.shelfWood, row, d.board, d.frame, dpr).then((pics) => { this.woodTex[key] = pics; });
        return `--bc-h:${d.h}px;--bc-clear:${d.clear}px;--bc-board:${d.board}px;--bc-side:${d.side}px;--bc-frame:${d.frame}px;--bc-s:${d.s};` +
          `--bc-tile:${TILE_W}px;--bc-wood:${css(wd.wood)};--bc-wall:${css(wd.wall)};--bc-mark:${wd.mark};` +
          (tex ? `--bc-back-img:url("${tex.back}");--bc-frame-img:url("${tex.frame}");--bc-side-img:url("${tex.side}");` : "");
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
      // volume's, or the series' poster). The book's thickness (the spine's width) follows the pages: a
      // 200-page volume is about 67 px, kept between 38 and 115 (a picture of its own: 25-175) at the
      // Large size, and as much smaller as the chosen size is (the titles too, not below 9 px). A volume
      // only partly here is striped, one whose chapters were grouped by a guess has a dotted line
      spineClass(it) {
        return { "bc-extra": it.kind === "extra", "bc-pic": !!it.spine?.picture,
                 "bc-partial": !!it.partial, "bc-estimate": it.source === "estimate",
                 "bc-out": this.shelfOut === this.itemKey(it) };
      },
      spineStyle(it) {
        const pic = it.spine?.picture, { h, s } = this.shelfSize;
        const clamp = (v, lo, hi) => Math.max(Math.round(lo * s), Math.min(Math.round(hi * s), Math.round(v)));
        const d = pic ? clamp(h * it.spine.ratio, 25, 175) : clamp(this.volPages(it) / 3 * s, 38, 115);
        const fs = Math.max(9, Math.max(Math.round(15 * s), Math.min(Math.round(32 * s), Math.round(d * 0.42))));
        const cover = it.books[0]?.thumbnail || it.spine?.cover || "";
        const url = pic || it.spine?.cover || cover;
        const col = this.colourOf(it.spine?.cover || url), front = this.colourOf(cover);
        return `--d:${d};--fs:${fs}px;--img:url("${url}");--cover:url("${cover}");--sheets:${sheets(it.books[0]?.id || 0)};` +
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
      itemKey(it) { return `${it.kind}|${it.number ?? ""}|${it.books[0]?.id ?? ""}`; },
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
        this.$watch("$store.series.loads", async () => {
          const s = c().s;
          if (!s) return;
          if (this.seen !== s.id) {
            this.seen = s.id;
            Object.assign(this, { showAllTags: false, showSpoilers: false, descOpen: false, menuOpen: false, volKey: null, shelfOut: null });
            this.clearPicked();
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
      reload() { c().reload(); },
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
    for (const name of ["s", "books", "bookView", "shelf", "bookcaseError", "tab", "error", "alt", "facts", "details", "genres",
                        "tagList", "matchLabel", "statusLabels", "readerModes", "readerModeLabel", "autoHint",
                        "actionBusy", "choiceBusy", "rescanning", "refreshing"]) {
      Object.defineProperty(page, name, { get: () => c()[name], enumerable: true });
    }
    return page;
  });
});
