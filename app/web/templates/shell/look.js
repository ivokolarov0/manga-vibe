/* The look: Settings → Display → Look, Accent colour, Corners and Font (#604), and the theme. In the page's
   <head> itself (page.html), so it's there on the first paint; common.js applies it again when a setting
   changes. It only sets attributes on <html>, and the accent as --look-… properties: what they mean is in
   css/tokens.css, inside the tokens layer, so a theme plugin's CSS and custom.css still win.
   Not a template: nothing in it is filled in by the server. */
window.MVLook = (() => {
  "use strict";

  // what the accent must be readable on as text, per look and theme: --surface2 of css/tokens.css, the ground
  // of the three (--bg, --surface, --surface2) that's nearest to the text (tests/test_look.py compares them)
  const GROUND = {
    default: { dark: "#231f1c", light: "#f3eee9" },
    black: { dark: "#19191b", light: "#eeeef0" },
    paper: { dark: "#312920", light: "#ebdfc8" },
    contrast: { dark: "#1a1a1a", light: "#f0f0f0" },
  };
  // the theme a look is made for (it has colours for the other one too); picking it switches to that theme
  const HOME = { black: "dark", paper: "light" };
  const CONTRAST = { contrast: 7 };  // WCAG's AAA; the others AA
  const lightDevice = window.matchMedia("(prefers-color-scheme: light)");

  const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const luminance = (hex) => {
    const [r, g, b] = rgb(hex).map((v) => (v / 255 <= 0.04045 ? v / 255 / 12.92 : ((v / 255 + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  /* WCAG's contrast of two colours: 1 (the same) to 21 (black on white) */
  const contrast = (a, b) => {
    const [x, y] = [luminance(a), luminance(b)];
    return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
  };
  /* black or white, whichever is easier to read on this colour */
  const textOn = (hex) => (contrast(hex, "#000000") >= contrast(hex, "#ffffff") ? "#000000" : "#ffffff");
  const mix = (hex, other, part) => "#" + rgb(hex)
    .map((v, i) => Math.round(v + (rgb(other)[i] - v) * part).toString(16).padStart(2, "0")).join("");

  /* An accent somebody picked, for this look and theme: { accent, text }. One too weak to read on the ground is
     mixed with white (dark theme) or black (light theme) until it's readable; text is what's readable on it. */
  function accent(hex, look = "default", theme = "dark") {
    const ground = (GROUND[look] || GROUND.default)[theme], enough = CONTRAST[look] || 4.5;
    let fixed = hex.toLowerCase();
    for (let part = 0.02; contrast(fixed, ground) < enough && part <= 1; part += 0.02) {
      fixed = mix(hex, theme === "light" ? "#000000" : "#ffffff", part);
    }
    return { accent: fixed, text: textOn(fixed) };
  }

  /* a theme setting as "dark" or "light" */
  const themeOf = (choice) => (choice === "auto" ? (lightDevice.matches ? "light" : "dark") : choice === "light" ? "light" : "dark");

  const own = (root, name, value, usual) => {
    if (value && value !== usual) root.dataset[name] = value;
    else delete root.dataset[name];
  };

  return {
    GROUND, HOME, contrast, textOn, accent, themeOf,
    safe: false,  // /?safe=1: only the theme is applied, so a look nobody can read can be undone
    /* s: the settings theme, look, accent_color, corners and ui_font (GET /api/settings) */
    apply(s) {
      const root = document.documentElement, theme = themeOf(s.theme);
      if (root.dataset.theme !== theme) root.dataset.theme = theme;
      const { look, accent_color: color, corners, ui_font: font } = this.safe ? {} : s;
      own(root, "look", look, "default");
      own(root, "corners", corners, "soft");
      own(root, "font", font, "default");
      const picked = /^#[0-9a-f]{6}$/i.test(color || "");
      root.toggleAttribute("data-accent", picked);
      for (const t of ["dark", "light"]) {
        const a = picked && accent(color, look, t);
        for (const [name, value] of [[`--look-accent-${t}`, a.accent], [`--look-accent-${t}-text`, a.text]]) {
          if (picked) root.style.setProperty(name, value);
          else root.style.removeProperty(name);
        }
      }
      return theme;
    },
  };
})();
