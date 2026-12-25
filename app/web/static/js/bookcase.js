/* The bookcase (#337, #351): what the series page's Shelf view and the Bookshelf preview in Settings →
   Display both draw with. The person's look (Settings → Display → Bookshelf: turn, book height, overlap,
   view from above, wood) and from it the bookcase's sizes and custom properties for bookcase.css; the
   painted wood; the sample books of the preview. Plugins get it as MangaVibe.bookcase (Plugin API 50).
   Loaded before app.js; uses t() from common.js. */
const Bookcase = (() => {
  // the look: the server's defaults and limits (app/api/setting_rules.py, SHELF_LIMITS) — the Shelf view as it
  // was before the setting: spines out, a Medium spine's height, walnut
  const DEFAULTS = { turn: 90, height: 368, overlap: 30, eye: 140, wood: "walnut", ribbon: "auto" };
  const LIMITS = { turn: [0, 90], height: [160, 520], overlap: [0, 55], eye: [0, 420] };
  // the setting keys of each part of the look (GET / PUT /api/settings)
  const KEYS = { turn: "shelf_turn", height: "shelf_height", overlap: "shelf_overlap", eye: "shelf_eye", wood: "shelf_wood",
                 ribbon: "shelf_ribbon" };
  // where the ribbon of the volume being read shows (Plugin API 53; app/api/setting_rules.py, SHELF_RIBBONS): on
  // the face that shows more at the turn (the spine from 45°), always the spine, or always the cover
  const RIBBONS = ["auto", "spine", "cover"];
  const ribbonNames = () => [["auto", t("Where it shows more")], ["spine", t("On the spine")], ["cover", t("On the cover")]];
  // the old spine sizes (#346), now marks on the height's slider
  const MARKS = { small: 196, medium: 368, large: 490 };
  const LARGE_H = MARKS.large;

  // the look from the settings (as the server gives them), each part kept within its limits
  function look(settings = {}) {
    const out = {};
    for (const [k, key] of Object.entries(KEYS)) {
      const v = settings[key];
      if (k === "wood") out.wood = typeof v === "string" && Object.hasOwn(WOODS, v) ? v : DEFAULTS.wood;
      else if (k === "ribbon") out.ribbon = RIBBONS.includes(v) ? v : DEFAULTS.ribbon;
      else {
        const n = Math.round(Number(v));
        out[k] = Number.isFinite(n) && v !== "" && v !== null && v !== undefined
          ? Math.min(LIMITS[k][1], Math.max(LIMITS[k][0], n)) : DEFAULTS[k];
      }
    }
    return out;
  }

  /* The bookcase's sizes in CSS px for a book height: the room above it, the board, the frame's sides and
     its painted strips (top, bottom, and turned upright the sides); smaller on a phone. They go through
     the old Small / Medium / Large sizes (#346), in between and beyond on straight lines: the boards and
     the frame change less than the books, so they stay boards, not beams. Everything else on the shelf
     (the spines' widths, titles, the ribbon, the marks, the slots, the pile) follows s = the books' height
     on this screen / 490. On a phone `width`, the room the bookcase has (0: not known yet), keeps the books
     low enough that one fits between the sides whole, covers out or pulled out too: 0.82 of its height is
     the widest a book gets, with the space next to it. In steps of 10 px, so that turning the phone or
     resizing a window doesn't paint the wood for every pixel. */
  const AT = [MARKS.small, MARKS.medium, MARKS.large];
  const SIZES = {
    wide: { clear: [34, 50, 60], board: [24, 32, 36], side: [18, 24, 28] },
    narrow: { h: [156, 293, 390], clear: [28, 42, 50], board: [20, 26, 30], side: [12, 16, 18] },
    frame: [24, 28, 32],
  };
  function along(h, ys) {
    const i = h <= AT[1] ? 0 : 1, f = (h - AT[i]) / (AT[i + 1] - AT[i]);
    return Math.round(ys[i] + (ys[i + 1] - ys[i]) * f);
  }
  function sizes(height, narrow = false, width = 0) {
    const z = narrow ? SIZES.narrow : SIZES.wide, side = along(height, z.side);
    let h = narrow ? along(height, z.h) : Math.round(height);
    if (narrow && width) h = Math.min(h, Math.max(100, Math.floor((width - 2 * side) / 0.82 / 10) * 10));
    return { h, clear: along(height, z.clear), board: along(height, z.board), side,
             frame: along(height, SIZES.frame), s: h / LARGE_H };
  }
  // tell fn an element's width, now and when it changes; not while it's hidden (its width is 0 then). Wider by
  // no more than a scrollbar isn't told: the books' height follows the width, so the page's scrollbar going
  // would bring itself back, over and over. What fn has is never more than the real width
  const SCROLLBAR = 20;
  function watchWidth(el, fn) {
    let told = 0;
    new ResizeObserver(() => {
      const w = el.clientWidth;
      if (w && (!told || w < told || w > told + SCROLLBAR)) fn(told = w);
    }).observe(el);
  }

  /* ---- the wood ----
     Painted once per wood, row height and screen density, then repeated by CSS: a strip of three rows
     (back planks and the board under them; three so neighbouring rows differ) and the frame's strips.
     Every piece repeats sideways without a seam: the noise, the knots and the joints wrap around at the
     tile's width. Painted in short slices, so the page never freezes; cached for the whole visit. */
  const TILE_W = 1040;  // CSS px; the wood's sideways period
  const WOODS = {
    oak:    { wood: [154, 106, 60],  wall: [104, 70, 40],   grain: 1,   seed: 11, mark: "rgb(255 240 220)" },
    walnut: { wood: [92, 59, 37],    wall: [62, 40, 25],    grain: 1,   seed: 23, mark: "rgb(255 240 220)" },
    birch:  { wood: [214, 186, 145], wall: [160, 132, 98],  grain: 0.8, seed: 37, mark: "rgb(40 26 14)" },
    white:  { wood: [234, 229, 220], wall: [176, 169, 158], grain: 0.3, seed: 41, mark: "rgb(40 30 22)" },
  };
  const woodNames = () => [["oak", t("Oak")], ["walnut", t("Walnut")], ["birch", t("Birch")], ["white", t("Painted white")]];
  const shade = (rgb, f) => rgb.map((v) => v * f);
  const css = (rgb) => `rgb(${rgb.map((v) => Math.round(Math.max(0, Math.min(255, v)))).join(" ")})`;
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
  const dpr = () => Math.min(2, window.devicePixelRatio || 1);
  // the wood for a wood and the sizes(): its key (the same for the same pictures) and, once painted, the
  // pictures { back, frame, side }. One painting per key for the whole visit, whoever asks
  function woodKey(wood, z) { return `${wood}|${z.h + z.clear + z.board}|${z.board}|${z.frame}|${dpr()}`; }
  function woodTextures(wood, z) {
    const key = woodKey(wood, z);
    if (!woodJobs.has(key)) {
      const wd = WOODS[wood] || WOODS[DEFAULTS.wood], row = z.h + z.clear + z.board, d = dpr();
      woodJobs.set(key, (async () => ({ back: await rowStrip(wd, row, z.board, d), ...await frameStrips(wd, z.frame, d) }))());
    }
    return woodJobs.get(key);
  }

  // the custom properties bookcase.css draws a bookcase with: the sizes, the wood (its pictures once
  // they're painted, `tex`), the books' turn, overlap and the eye's height, and which face has the ribbon
  // (--bc-rib-spine / --bc-rib-front: block or none)
  function caseStyle(lk, z, tex) {
    const wd = WOODS[lk.wood] || WOODS[DEFAULTS.wood];
    const rib = lk.ribbon === "spine" || lk.ribbon === "cover" ? lk.ribbon : lk.turn >= 45 ? "spine" : "cover";
    return `--bc-h:${z.h}px;--bc-clear:${z.clear}px;--bc-board:${z.board}px;--bc-side:${z.side}px;--bc-frame:${z.frame}px;--bc-s:${z.s};` +
      `--bc-tile:${TILE_W}px;--bc-wood:${css(wd.wood)};--bc-wall:${css(wd.wall)};--bc-mark:${wd.mark};` +
      `--bc-turn:${lk.turn}deg;--bc-ov:${lk.overlap / 100};--bc-eye:${lk.eye}px;` +
      `--bc-rib-spine:${rib === "spine" ? "block" : "none"};--bc-rib-front:${rib === "cover" ? "block" : "none"};` +
      (tex ? `--bc-back-img:url("${tex.back}");--bc-frame-img:url("${tex.frame}");--bc-side-img:url("${tex.side}");` : "");
  }
  // a book's thickness (its spine's width) in the sizes() z: from its pages, a 200-page volume is about
  // 67 px, kept between 38 and 115 at the Large size and as much smaller as the height is; with a spine
  // picture of its own (`ratio`: its width / height) as wide as the picture's shape says, 25-175
  function thickness(pages, z, ratio = 0) {
    const clamp = (v, lo, hi) => Math.max(Math.round(lo * z.s), Math.min(Math.round(hi * z.s), Math.round(v)));
    return ratio ? clamp(z.h * ratio, 25, 175) : clamp(pages / 3 * z.s, 38, 115);
  }
  // the room a book this thick takes in a row, as .bc-book has it (bookcase.css): `w` its slot, with its margins,
  // and `tail` the part of its cover past the slot, which the next book hides and a row's last one shows
  const PAD = 10;  // .bc-shelf's padding, on each side
  function slot(d, z, lk) {
    const a = lk.turn * Math.PI / 180, cover = z.h * 0.7 * Math.cos(a), ov = lk.overlap / 100;
    return { w: d * Math.sin(a) + cover * (1 - ov) + 2, tail: cover * ov };
  }
  // Where a row must end early, so that every cover in it stays inside the frame: for each of the shelf's
  // `items` ({ w, tail }, in order; a missing volume or a pile has tail 0) the right margin that fills up its
  // row and sends the next one to the next board, or 0. The browser wraps the rest by itself (flex-wrap).
  // Not only a row's last book counts: a missing volume's slot after it is narrower than its tail
  function rowEnds(items, width, z) {
    const room = width - 2 * z.side - 2 * PAD - 1, ends = items.map(() => 0);  // 1: for rounding
    let x = 0;
    items.forEach(({ w, tail }, i) => {
      if (i && x + w + tail > room) {
        ends[i - 1] = Math.max(0, Math.floor(room - x));
        x = 0;
      }
      x += w;
    });
    return ends;
  }
  // a spine's title size for its width
  function titleSize(d, s) {
    return Math.max(9, Math.max(Math.round(15 * s), Math.min(Math.round(32 * s), Math.round(d * 0.42))));
  }

  /* ---- the preview's sample books (Settings → Display → Bookshelf): made up, drawn in the page ----
     16 volumes of one series: covers with a fox in its café, each in its own colour; volume 3 has a spine
     picture of its own and volume 5 a cover of its own, as people can upload; 1–3 read, 4 being read */
  const HUES = [352, 24, 205, 158, 276, 44, 0, 218, 118, 318, 190, 30, 260, 140, 8, 230];
  const PAGES = [184, 176, 196, 168, 210, 180, 188, 172, 200, 192, 164, 186, 178, 206, 170, 190];
  const font = () => getComputedStyle(document.documentElement).getPropertyValue("--font-display").trim() || "sans-serif";
  function canvas(w, h) { const c = document.createElement("canvas"); c.width = w; c.height = h; return c; }
  function fox(ctx, cx, cy, s, fur) {
    ctx.save(); ctx.translate(cx, cy); ctx.scale(s, s); ctx.fillStyle = fur;
    ctx.beginPath(); ctx.moveTo(-95, -110); ctx.lineTo(-40, -45); ctx.lineTo(40, -45); ctx.lineTo(95, -110);
    ctx.lineTo(78, 10); ctx.lineTo(0, 95); ctx.lineTo(-78, 10); ctx.closePath(); ctx.fill();
    ctx.fillStyle = "#fff6ea";
    ctx.beginPath(); ctx.moveTo(-78, 10); ctx.lineTo(0, 95); ctx.lineTo(-18, 22); ctx.closePath(); ctx.fill();
    ctx.beginPath(); ctx.moveTo(78, 10); ctx.lineTo(0, 95); ctx.lineTo(18, 22); ctx.closePath(); ctx.fill();
    ctx.fillStyle = "#2a1a12";
    ctx.beginPath(); ctx.ellipse(-34, -5, 7, 11, 0.3, 0, 7); ctx.fill();
    ctx.beginPath(); ctx.ellipse(34, -5, 7, 11, -0.3, 0, 7); ctx.fill();
    ctx.beginPath(); ctx.arc(0, 86, 8, 0, 7); ctx.fill(); ctx.restore();
  }
  const drawn = {};  // each sample cover is drawn once
  const volumeCover = (n) => (drawn[n] ??= drawCover(n));
  function drawCover(n) {
    const W = 420, H = 600, c = canvas(W, H), ctx = c.getContext("2d"), h = HUES[(n - 1) % HUES.length], r = rng(n * 977);
    const g = ctx.createLinearGradient(0, 0, 0, H);
    g.addColorStop(0, `hsl(${h} 62% 64%)`); g.addColorStop(1, `hsl(${h} 52% 26%)`);
    ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = `hsl(${h} 70% 85% / 0.28)`;
    for (let y = 0; y < H; y += 14) for (let x = (y / 14 % 2) * 7; x < W; x += 14) { ctx.beginPath(); ctx.arc(x, y, 2 + (n % 3) * 1.2 * (y / H), 0, 7); ctx.fill(); }
    ctx.fillStyle = `hsl(${h + 35} 95% 82% / 0.6)`; ctx.beginPath(); ctx.arc(280 + r() * 60, 230 + r() * 40, 130, 0, 7); ctx.fill();
    ctx.fillStyle = "#fff6ea"; ctx.fillRect(250, 430, 110, 80);
    ctx.beginPath(); ctx.arc(362, 468, 22, -1.6, 1.6); ctx.lineWidth = 10; ctx.strokeStyle = "#fff6ea"; ctx.stroke();
    fox(ctx, 170 + (n % 2) * 20, 360, 1.25 + (n % 3) * 0.08, `hsl(${22 + (n % 4) * 4} 85% 55%)`);
    ctx.font = `800 64px ${font()}`; ctx.lineJoin = "round"; ctx.lineWidth = 10;
    ctx.strokeStyle = `hsl(${h} 60% 18%)`; ctx.fillStyle = "#fff";
    ["KITSUNE", "CAFE"].forEach((w, i) => { ctx.strokeText(w, 26, 82 + i * 63); ctx.fillText(w, 26, 82 + i * 63); });
    ctx.beginPath(); ctx.arc(62, 540, 38, 0, 7); ctx.fill();
    ctx.fillStyle = `hsl(${h} 55% 28%)`; ctx.font = `800 40px ${font()}`; ctx.textAlign = "center"; ctx.fillText(String(n), 62, 555);
    return { url: c.toDataURL("image/jpeg", 0.85), c: `hsl(${h} 50% 36%)`, c2: `hsl(${h} 45% 22%)` };
  }
  function ownCover(n) {  // an uploaded cover: black and white
    const W = 420, H = 600, c = canvas(W, H), ctx = c.getContext("2d"), r = rng(n * 31);
    ctx.fillStyle = "#f4f0e8"; ctx.fillRect(0, 0, W, H);
    ctx.strokeStyle = "#1b1b1b"; ctx.lineWidth = 3; ctx.globalAlpha = 0.08;
    for (let i = 0; i < 70; i++) { ctx.beginPath(); ctx.moveTo(r() * W, 0); ctx.lineTo(r() * W, H); ctx.stroke(); }
    ctx.globalAlpha = 1; ctx.lineWidth = 14; ctx.beginPath(); ctx.arc(210, 300, 150, 0.3, 5.9); ctx.stroke();
    fox(ctx, 210, 320, 1.1, "#1b1b1b");
    ctx.fillStyle = "#1b1b1b"; ctx.font = `800 40px ${font()}`; ctx.textAlign = "center";
    ctx.fillText("Kitsune Cafe " + n, W / 2, 84);
    return { url: c.toDataURL("image/jpeg", 0.85), c: "#d9d3c7" };
  }
  function ownSpine(n) {  // an uploaded spine picture: a tall strip with its own lettering
    const W = 80, H = 600, c = canvas(W, H), ctx = c.getContext("2d");
    const g = ctx.createLinearGradient(0, 0, 0, H); g.addColorStop(0, "#1d2b4f"); g.addColorStop(1, "#0d1428");
    ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = "#e9c46a"; ctx.fillRect(0, 26, W, 6); ctx.fillRect(0, H - 120, W, 6);
    ctx.save(); ctx.translate(W / 2 + 12, 60); ctx.rotate(Math.PI / 2);
    ctx.font = `800 40px ${font()}`; ctx.fillStyle = "#f6f0ea"; ctx.fillText("KITSUNE CAFE", 0, 0); ctx.restore();
    ctx.fillStyle = "#e9c46a"; ctx.font = `800 44px ${font()}`; ctx.textAlign = "center"; ctx.fillText(String(n), W / 2, H - 50);
    return { url: c.toDataURL("image/jpeg", 0.9), ratio: W / H };
  }
  let sampled = null;
  // the sample books: { n, pages, read, reading, cover, spine (its own picture or null), ratio, c, c2, cc }
  function samples() {
    if (sampled) return sampled;
    sampled = PAGES.map((pages, i) => {
      const n = i + 1, vc = volumeCover(n), front = n === 5 ? ownCover(n) : vc, own = n === 3 ? ownSpine(n) : null;
      return { n, pages, read: n <= 3, reading: n === 4, cover: front.url, img: own ? own.url : vc.url, own: !!own,
               ratio: own?.ratio, c: vc.c, c2: vc.c2, cc: front.c };
    });
    return sampled;
  }
  // the sample books that stand whole in a row of a bookcase this wide (#577), from volume 1, or
  // from a later one when the one being read (its ribbon) wouldn't be among them.
  function samplesIn(width, z, lk) {
    const all = samples(), reading = all.findIndex((b) => b.reading), room = width - 2 * z.side - 2 * PAD;
    const row = (from) => {
      let x = 0, n = from;
      for (; n < all.length; n++) {
        const { w, tail } = slot(thickness(all[n].pages, z, all[n].ratio), z, lk);
        if (x + w + tail > room) break;
        x += w;
      }
      return all.slice(from, n);
    };
    for (let from = 0; from < reading; from++) {
      const books = row(from);
      if (books.some((b) => b.reading)) return books;
    }
    const books = row(reading);
    return books.length ? books : [all[reading]];
  }

  // A book pulled out (hover, focus, a tap) turns and grows past its slot; at either end of a row it would
  // reach past the bookcase, where the view cuts it off (it mustn't scroll the page). keepIn(event), on the
  // shelf's pointerover and focusin, slides the book that's coming out sideways (--bc-nudge) so it stays
  // inside the bookcase. Where it will be drawn is its pointer zone pulled out (.bc-fit, bookcase.css).
  function keepIn(e) {
    const book = e.target.closest?.(".bc-book"), bookcase = book?.closest(".bookcase");
    if (!bookcase) return;
    book.style.removeProperty("--bc-nudge");
    book.classList.add("bc-fit");
    const zone = getComputedStyle(book, "::after"), at = book.getBoundingClientRect();
    const left = at.left + parseFloat(zone.left), right = left + parseFloat(zone.width);
    book.classList.remove("bc-fit");
    // inside the frame's sides, and inside what's shown of it; 2% of the height further in, as a turned
    // book is drawn a little wider than its zone
    const sizeOf = (name) => parseFloat(getComputedStyle(bookcase).getPropertyValue(name)) || 0;
    const side = sizeOf("--bc-side") + sizeOf("--bc-h") * 0.02;
    const box = bookcase.getBoundingClientRect(), view = (bookcase.parentElement || bookcase).getBoundingClientRect();
    const min = Math.max(box.left, view.left) + side, max = Math.min(box.right, view.right) - side;
    if (right - left > max - min) return;   // wider than the bookcase: leave it where it is
    const nudge = left < min ? min - left : right > max ? max - right : 0;
    if (nudge) book.style.setProperty("--bc-nudge", `${Math.round(nudge)}px`);
  }

  return { DEFAULTS, LIMITS, KEYS, MARKS, WOODS, RIBBONS, TILE_W, look, sizes, watchWidth, woodNames, ribbonNames, woodKey, woodTextures,
           caseStyle, thickness, slot, rowEnds, titleSize, sheets, volumeCover, samples, samplesIn, keepIn };
})();
