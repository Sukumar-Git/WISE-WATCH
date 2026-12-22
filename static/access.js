/* WiseWatch comfort settings for the people who sit in front of the cameras: language, theme, colours, text size,
   high contrast, less movement and an alert sound. Each person's choices stay in this browser only.

   Other scripts use window.WWA:
     WWA.notify(text, { sev: "red"|"amber", urgent: true, quiet: true })
        tells a screen reader (live region), and beeps for warnings and alerts if the person switched that on.
     WWA.prefs   the current choices. */
(function () {
  "use strict";
  var I = window.I18N || { t: function (s) { return s; }, lang: "en", langs: { en: { native: "English", speech: "en-IN" } }, setLang: function () {} };
  var t = I.t;
  var root = document.documentElement;

  function get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } }
  var prefs = {
    size: root.dataset.size || "md",
    contrast: root.dataset.contrast || "normal",
    theme: root.dataset.themePref || "system",
    motion: root.dataset.motion || "auto",
    sound: get("ww-sound") === "1",     // quiet until a person switches it on
  };

  var el = function (tag, attrs) {
    var n = document.createElement(tag);
    attrs = attrs || {};
    for (var k in attrs) {
      if (attrs[k] === null || attrs[k] === undefined || attrs[k] === false) continue;
      if (k === "class") n.className = attrs[k];
      else if (k === "text") n.textContent = attrs[k];
      else n.setAttribute(k, attrs[k] === true ? "" : attrs[k]);
    }
    for (var i = 2; i < arguments.length; i++) if (arguments[i]) n.append(arguments[i]);
    return n;
  };

  // ------------------------------------------------------------ announcements
  var live, alertBox;
  function regions() {
    if (live) return;
    live = el("div", { class: "sr-only", id: "wwLive", role: "status", "aria-live": "polite", "aria-atomic": "true" });
    alertBox = el("div", { class: "sr-only", id: "wwAlert", role: "alert", "aria-live": "assertive", "aria-atomic": "true" });
    document.body.append(live, alertBox);
  }
  function announce(text, urgent) {
    regions();
    var box = urgent ? alertBox : live;
    box.textContent = "";
    setTimeout(function () { box.textContent = text; }, 40);   // a change is what a screen reader reads out
  }

  // ------------------------------------------------------------ sound
  var ctx = null;
  function beep(sev) {
    try {
      ctx = ctx || new (window.AudioContext || window.webkitAudioContext)();
      if (ctx.state === "suspended") ctx.resume();
      var red = sev === "red";
      var tones = red ? [880, 660, 880] : [660];   // red: three tones, amber: one
      tones.forEach(function (f, i) {
        var o = ctx.createOscillator(), g = ctx.createGain(), at = ctx.currentTime + i * 0.2;
        o.type = "sine"; o.frequency.value = f;
        g.gain.setValueAtTime(0.0001, at);
        g.gain.exponentialRampToValueAtTime(0.25, at + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, at + 0.17);
        o.connect(g); g.connect(ctx.destination);
        o.start(at); o.stop(at + 0.18);
      });
    } catch (e) { /* no audio on this computer */ }
  }

  // Only one WiseWatch page makes sound, however many are open, and a page that closes falls silent at once.
  var mayPlay = !navigator.locks, gone = false;
  if (navigator.locks) navigator.locks.request("ww-sound", function () { mayPlay = true; return new Promise(function () { /* kept until this page closes */ }); }).catch(function () { mayPlay = true; });
  function hush() {
    gone = true;
    if (ctx) { ctx.close().catch(function () { /* already closed */ }); ctx = null; }
  }
  addEventListener("pagehide", hush);
  addEventListener("pageshow", function () { gone = false; });

  function notify(text, o) {
    o = o || {};
    if (!o.quiet) announce(text, !!o.urgent);
    if (gone || !mayPlay) return;
    if (prefs.sound && o.sev) beep(o.sev);
  }

  // ------------------------------------------------------------ the menu
  function apply() {
    root.dataset.size = prefs.size;
    root.dataset.contrast = prefs.contrast;
    root.dataset.motion = prefs.motion;
  }

  function radioGroup(name, label, options, current, onPick) {
    var box = el("fieldset", { class: "pf-group" }, el("legend", { text: label }));
    var row = el("div", { class: "pf-seg" });
    options.forEach(function (o) {
      var id = "pf-" + name + "-" + o.value;
      var input = el("input", { type: "radio", name: "pf-" + name, id: id, value: o.value });
      input.checked = o.value === current;
      input.addEventListener("change", function () { if (input.checked) onPick(o.value); });
      var text = el("span", { class: o.cls || "", text: o.text });
      if (o.lang) text.setAttribute("lang", o.lang);
      row.append(input, el("label", { for: id }, text));
    });
    box.append(row);
    return box;
  }
  function toggle(id, label, on, onChange, hint) {
    var input = el("input", { type: "checkbox", id: id });
    input.checked = on;
    input.addEventListener("change", function () { onChange(input.checked); });
    return el("div", { class: "pf-row" },
      el("label", { class: "pf-switch", for: id }, input, el("span", { class: "pf-track", "aria-hidden": "true" }), el("span", { class: "pf-label", text: label })),
      hint || null);
  }

  // New colours spread out from the button that asked for them. With less movement they just change.
  function recolour(change, from) {
    var calm = prefs.motion === "reduce" || matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (!document.startViewTransition || calm || document.hidden) { change(); return; }
    var b = from ? from.getBoundingClientRect() : { left: innerWidth, right: innerWidth, top: 0, bottom: 0 };
    var x = ((b.left + b.right) / 2 / innerWidth * 100).toFixed(1), y = ((b.top + b.bottom) / 2 / innerHeight * 100).toFixed(1);
    root.classList.add("recolour");
    var vt = document.startViewTransition(change);
    vt.ready.then(function () {
      root.animate({ clipPath: ["circle(0% at " + x + "% " + y + "%)", "circle(150% at " + x + "% " + y + "%)"] },
        { duration: 620, easing: "cubic-bezier(.65, 0, .2, 1)", pseudoElement: "::view-transition-new(root)" });
    }).catch(function () { /* skipped: the colours still changed */ });
    vt.finished.finally(function () { root.classList.remove("recolour"); });
  }
  function setPalette(name) {
    recolour(function () { window.WWPalette.apply(name); }, document.getElementById("userBtn") || document.getElementById("prefsBtn"));
    var radio = document.getElementById("pf-palette-" + name);
    if (radio) radio.checked = true;
  }

  function build(host) {
    var body = document.getElementById("settingsBody");         // the dashboard has a Settings panel
    var btn = body ? document.getElementById("userBtn") : el("button", { class: "set-btn", type: "button", id: "prefsBtn", "aria-haspopup": "dialog", "aria-expanded": "false", "aria-controls": "prefsPop" }, el("span", { text: t("Settings") }));
    var pop = el("div", { class: "menu-pop prefs-pop", id: "prefsPop", role: "dialog", "aria-label": t("Language and comfort settings"), hidden: true });

    pop.append(radioGroup("lang", t("Language"),
      [{ value: "en", text: "English", lang: "en" }, { value: "te", text: "తెలుగు", lang: "te" }, { value: "hi", text: "हिन्दी", lang: "hi" }],
      I.lang, function (v) { I.setLang(v); }));

    var THEME_ICONS = {
      light: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>',
      dark: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>',
      system: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/></svg>',
    };
    var themeGroup = radioGroup("theme", t("Theme"),
      [{ value: "light", text: t("Light") }, { value: "dark", text: t("Dark") }, { value: "system", text: t("System") }],
      prefs.theme, function (v) { recolour(function () { prefs.theme = v; if (window.WWTheme) window.WWTheme.apply(v); else set("ww-theme", v); }, btn); });
    themeGroup.querySelectorAll("label").forEach(function (lab, i) {
      var key = ["light", "dark", "system"][i], inner = lab.firstChild;
      var wrap = el("span", { class: "th-ic" });
      wrap.innerHTML = THEME_ICONS[key];
      wrap.append(inner);
      lab.append(wrap);
    });
    pop.append(themeGroup);
    var paletteGroup = radioGroup("palette", t("Colours"),
      [{ value: "forest", text: t("Forest") }, { value: "velvet", text: t("Velvet") }, { value: "navy", text: t("Navy") }, { value: "cobalt", text: t("Cobalt") }],
      root.dataset.palette, function (v) { setPalette(v); });
    paletteGroup.classList.add("pf-palettes");
    paletteGroup.querySelectorAll("label").forEach(function (lab) { lab.prepend(el("i", { class: "sw sw-" + lab.htmlFor.slice(11), "aria-hidden": "true" })); });
    pop.append(paletteGroup);

    pop.append(radioGroup("size", t("Text size"),
      [{ value: "md", text: t("Normal"), cls: "sz-md" }, { value: "lg", text: t("Large"), cls: "sz-lg" }, { value: "xl", text: t("Extra large"), cls: "sz-xl" }],
      prefs.size, function (v) { prefs.size = v; set("ww-size", v); apply(); }));

    pop.append(toggle("pf-contrast", t("High contrast"), prefs.contrast === "high", function (on) {
      prefs.contrast = on ? "high" : "normal"; set("ww-contrast", prefs.contrast); apply();
    }));
    pop.append(toggle("pf-motion", t("Less movement"), prefs.motion === "reduce", function (on) {
      prefs.motion = on ? "reduce" : "auto"; set("ww-motion", prefs.motion); apply();
    }));

    pop.append(toggle("pf-sound", t("Play a sound for alerts"), prefs.sound, function (on) {
      prefs.sound = on; set("ww-sound", on ? "1" : "0");
      if (on) beep("amber");
    }));
    pop.append(el("p", { class: "pf-note", text: t("Saved on this computer only.") }));

    if (body) { body.append.apply(body, Array.from(pop.childNodes)); return; }
    function open(on) {
      pop.hidden = !on;
      btn.setAttribute("aria-expanded", String(on));
      if (on) { var first = pop.querySelector("input:checked") || pop.querySelector("input"); if (first) first.focus(); }
    }
    btn.addEventListener("click", function (e) { e.stopPropagation(); open(pop.hidden); });
    pop.addEventListener("click", function (e) { e.stopPropagation(); });
    document.addEventListener("click", function () { if (!pop.hidden) open(false); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !pop.hidden) { open(false); btn.focus(); } });
    host.append(btn, pop);
  }

  function init() {
    apply();
    regions();
    var host = document.getElementById("prefsHost");
    if (host || document.getElementById("settingsBody")) build(host);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();

  window.WWA = { notify: notify, announce: announce, beep: beep, prefs: prefs, setPalette: setPalette };
})();
