/* WiseWatch comfort settings for the people who sit in front of the cameras.
   One small menu (the "Aa" button at the top) with: language, theme (light, dark or follow the computer), text size, high contrast, less movement,
   spoken alerts and an alert sound. Each person's choices stay in this browser only.

   Other scripts use window.WWA:
     WWA.notify(text, { sev: "red"|"amber", urgent: true, quiet: true })
        tells a screen reader (live region), speaks it aloud if the person asked for that, and beeps for
        warnings and alerts if the person asked for that.
     WWA.prefs   the current choices.
   Speech uses only voices that run on this computer. A voice that sends the words to the internet is never
   used, because WiseWatch promises nothing leaves this computer. */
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
    speak: get("ww-speak") !== "0",     // on until a person switches it off: a guard must hear an alert
    sound: get("ww-sound") !== "0",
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

  // ------------------------------------------------------------ voice (local voices only)
  var synth = window.speechSynthesis || null;
  function voiceFor(langTag) {
    if (!synth) return null;
    var want = String(langTag).toLowerCase(), base = want.slice(0, 2);
    var list = synth.getVoices().filter(function (v) { return v.localService && String(v.lang).toLowerCase().slice(0, 2) === base; });
    for (var i = 0; i < list.length; i++) if (String(list[i].lang).toLowerCase().replace("_", "-") === want) return list[i];
    return list[0] || null;
  }
  function say(text, urgent) {
    if (!synth) return;
    var voice = voiceFor(I.speechLang || "en-IN");
    if (!voice) return;
    if (synth.speaking || synth.pending) {
      if (!urgent) return;          // never pile up: a busy camera must not read a queue of old sightings
      synth.cancel();
    }
    var u = new SpeechSynthesisUtterance(text);
    u.voice = voice; u.lang = voice.lang; u.rate = 0.95;
    synth.speak(u);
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

  function notify(text, o) {
    o = o || {};
    if (!o.quiet) announce(text, !!o.urgent);
    if (prefs.sound && o.sev) beep(o.sev);
    if (prefs.speak) say(text, !!o.urgent);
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

  function voiceNote() {
    var native = (I.langs[I.lang] || {}).native || I.lang;
    if (!synth) return t("Voice is not available in this browser.");
    return voiceFor(I.speechLang) ? t("This computer has a {language} voice.", { language: native })
      : t("This computer has no {language} voice. Alerts still show as text.", { language: native });
  }

  function build(host) {
    var langNative = (I.langs[I.lang] || {}).native || "English";
    var btn = el("button", { class: "prefs-btn", type: "button", id: "prefsBtn", "aria-haspopup": "dialog", "aria-expanded": "false", "aria-controls": "prefsPop", "aria-label": t("Language and comfort settings") },
      el("span", { class: "prefs-aa", "aria-hidden": "true", text: "Aa" }),
      el("span", { class: "prefs-lang", lang: I.lang, text: langNative }));
    var pop = el("div", { class: "menu-pop prefs-pop", id: "prefsPop", role: "dialog", "aria-label": t("Language and comfort settings"), hidden: true });
    pop.append(el("p", { class: "menu-title", text: t("Language and comfort settings") }));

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
      prefs.theme, function (v) { prefs.theme = v; if (window.WWTheme) window.WWTheme.apply(v); else set("ww-theme", v); });
    themeGroup.querySelectorAll("label").forEach(function (lab, i) {
      var key = ["light", "dark", "system"][i], inner = lab.firstChild;
      var wrap = el("span", { class: "th-ic" });
      wrap.innerHTML = THEME_ICONS[key];
      wrap.append(inner);
      lab.append(wrap);
    });
    pop.append(themeGroup);

    pop.append(radioGroup("size", t("Text size"),
      [{ value: "md", text: t("Normal"), cls: "sz-md" }, { value: "lg", text: t("Large"), cls: "sz-lg" }, { value: "xl", text: t("Extra large"), cls: "sz-xl" }],
      prefs.size, function (v) { prefs.size = v; set("ww-size", v); apply(); }));

    pop.append(toggle("pf-contrast", t("High contrast"), prefs.contrast === "high", function (on) {
      prefs.contrast = on ? "high" : "normal"; set("ww-contrast", prefs.contrast); apply();
    }));
    pop.append(toggle("pf-motion", t("Less movement"), prefs.motion === "reduce", function (on) {
      prefs.motion = on ? "reduce" : "auto"; set("ww-motion", prefs.motion); apply();
    }));

    var note = el("p", { class: "pf-note", id: "pfVoiceNote", text: voiceNote() });
    var test = el("button", { class: "btn btn-sm", type: "button", text: t("Test the voice") });
    test.addEventListener("click", function () { say(t("Voice test. WiseWatch will say new alerts like this."), true); });
    pop.append(toggle("pf-speak", t("Speak new alerts aloud"), prefs.speak, function (on) {
      prefs.speak = on; set("ww-speak", on ? "1" : "0");
      if (on) say(t("Voice test. WiseWatch will say new alerts like this."), true);
    }, el("div", { class: "pf-sub" }, note, test)));
    pop.append(toggle("pf-sound", t("Play a sound for alerts"), prefs.sound, function (on) {
      prefs.sound = on; set("ww-sound", on ? "1" : "0");
      if (on) beep("amber");
    }));
    pop.append(el("p", { class: "pf-note", text: t("Saved on this computer only.") }));

    // voices load a moment after the page does
    if (synth && synth.addEventListener) synth.addEventListener("voiceschanged", function () { note.textContent = voiceNote(); });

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
    if (host) build(host);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();

  window.WWA = { notify: notify, announce: announce, say: say, beep: beep, prefs: prefs };
})();
