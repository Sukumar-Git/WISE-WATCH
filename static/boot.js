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
  var contrast = get("ww-contrast");
  if (contrast !== "high" && contrast !== "normal") {
    contrast = window.matchMedia && matchMedia("(prefers-contrast: more)").matches ? "high" : "normal";
  }
  root.dataset.contrast = contrast;
  root.dataset.motion = get("ww-motion") === "reduce" ? "reduce" : "auto";
})();
