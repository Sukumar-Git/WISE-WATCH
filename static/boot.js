/* WiseWatch: runs first, in <head>, before anything is drawn.
   It sets the language and the comfort settings (text size, contrast, motion) on <html>,
   so the page never flashes in the wrong language, size or colours.
   The settings live in this browser only (localStorage), so each person on each computer keeps their own. */
(function () {
  "use strict";
  var root = document.documentElement;
  var LANGS = { en: 1, te: 1, hi: 1 };
  function get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } }

  // language: ?lang=te in the address wins and is remembered; then what was saved; then the browser's own language
  var asked = null;
  try { asked = new URLSearchParams(location.search).get("lang"); } catch (e) { /* old browser */ }
  var lang = null;
  if (asked && LANGS[asked]) { lang = asked; set("ww-lang", asked); }
  if (!lang) lang = get("ww-lang");
  if (!LANGS[lang]) {
    var guess = String(navigator.language || "en").slice(0, 2).toLowerCase();
    lang = LANGS[guess] ? guess : "en";
  }
  root.lang = lang;


  var size = get("ww-size");
  root.dataset.size = size === "lg" || size === "xl" ? size : "md";

  // Fit the window: on a very big screen, or in a browser that is zoomed out, everything would be tiny.
  // Above 1700 x 800 the whole page grows with the window. access.css multiplies this with the text size.
  function fit() {
    var z = Math.min(window.innerWidth / 1700, window.innerHeight / 800);
    root.style.setProperty("--fit", Math.max(1, Math.min(3, Math.floor(z * 20) / 20)));
  }
  fit();
  window.addEventListener("resize", fit);
  /* how much bigger one of our pixels is than one of the browser's: canvases need it to stay sharp */
  window.WWZoom = function () { return parseFloat(getComputedStyle(root).zoom) || 1; };

  var contrast = get("ww-contrast");
  if (contrast !== "high" && contrast !== "normal") {
    contrast = window.matchMedia && matchMedia("(prefers-contrast: more)").matches ? "high" : "normal";
  }
  root.dataset.contrast = contrast;
  root.dataset.motion = get("ww-motion") === "reduce" ? "reduce" : "auto";

  // colours: one accent each (style.css has the values), with a light and a dark side
  var PALETTES = { forest: 1, velvet: 1, navy: 1, cobalt: 1 };
  root.dataset.palette = PALETTES[get("ww-palette")] ? get("ww-palette") : "forest";
  function repaint() {
    var meta = document.querySelector('meta[name="theme-color"]');
    var paper = getComputedStyle(root).getPropertyValue("--p-paper").trim();
    if (meta && paper) meta.setAttribute("content", paper);
    try { document.dispatchEvent(new CustomEvent("ww-theme", { detail: { theme: root.dataset.theme, palette: root.dataset.palette } })); } catch (e) { /* old browser */ }
  }
  window.WWPalette = {
    names: Object.keys(PALETTES),
    get: function () { return root.dataset.palette; },
    apply: function (p) { if (!PALETTES[p]) return; set("ww-palette", p); root.dataset.palette = p; repaint(); },
  };

  // theme: "light", "dark" or "system" (follow the computer). data-theme always holds the resolved
  // "light" or "dark", so the CSS only ever has two cases; data-theme-pref holds what the person chose.
  var mq = window.matchMedia ? matchMedia("(prefers-color-scheme: dark)") : null;
  function resolve(pref) { return pref === "dark" || (pref === "system" && mq && mq.matches) ? "dark" : "light"; }
  function applyTheme(pref) {
    root.dataset.themePref = pref;
    root.dataset.theme = resolve(pref);
    repaint();
  }
  var pref = get("ww-theme");
  if (pref !== "light" && pref !== "dark" && pref !== "system") pref = "system";
  applyTheme(pref);
  if (mq) {
    var onChange = function () { if (root.dataset.themePref === "system") applyTheme("system"); };
    if (mq.addEventListener) mq.addEventListener("change", onChange); else if (mq.addListener) mq.addListener(onChange);
  }
  window.WWTheme = { apply: function (p) { set("ww-theme", p); applyTheme(p); }, pref: function () { return root.dataset.themePref; } };
})();
