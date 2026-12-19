/* WiseWatch languages: English, Telugu (తెలుగు) and Hindi (हिन्दी).

   How it works, in one minute:
   - The pages are written in English. The English sentence IS the lookup key (like gettext), so
     static/i18n/te.js and static/i18n/hi.js are plain lists:  "Sign in": "సైన్ ఇన్",
   - Anything already in the HTML is translated when the page loads, and anything the page adds later
     (a card, a toast, a button label) is translated as it appears, if its exact English text is in the list.
   - Sentences with numbers or names in them are written in the code as t("Seen on {n} cameras", {n: 3})
     and listed with the same {n} in the dictionary. n("{n} match", "{n} matches", count) picks one or many.
   - Text with links or bold words inside is marked data-i18n-html="some.key" in the HTML.
   - Words the dictionary does not have show in English, so a missing line never breaks a page.

   The language is stored in this browser (localStorage "ww-lang"). Changing it reloads the page. */
(function () {
  "use strict";
  var root = document.documentElement;

  var LANGS = {
    en: { native: "English", locale: undefined, speech: "en-IN" },
    te: { native: "తెలుగు", locale: "te-IN", speech: "te-IN" },
    hi: { native: "हिन्दी", locale: "hi-IN", speech: "hi-IN" },
  };
  var lang = LANGS[root.lang] ? root.lang : "en";
  var locale = LANGS[lang].locale;
  var dict = (window.WW_I18N && window.WW_I18N[lang]) || null;   // null = English, nothing to translate
  var has = Object.prototype.hasOwnProperty;

  function fill(s, v) {
    if (!v) return s;
    return s.replace(/\{(\w+)\}/g, function (m, k) { return has.call(v, k) ? String(v[k]) : m; });
  }
  function lookup(s) { return dict && has.call(dict, s) ? dict[s] : undefined; }

  /** Translate an English sentence. t("Seen on {n} cameras", {n: 3}). Unknown text comes back as it was. */
  function t(s, v) {
    var x = lookup(s);
    return fill(x === undefined ? s : x, v);
  }
  /** Same English word, different meaning: tc("action", "Running") looks up "action|Running" first, then plain "Running". */
  function tc(ctx, s, v) {
    var x = lookup(ctx + "|" + s);
    return x !== undefined ? fill(x, v) : t(s, v);
  }
  var num = function (x) { return Number(x || 0).toLocaleString(locale); };
  /** One or many: n("{n} match", "{n} matches", count). {n} is filled with the formatted count. */
  function n(one, many, count, v) {
    var vars = { n: num(count) };
    if (v) for (var k in v) if (has.call(v, k)) vars[k] = v[k];
    return t(count === 1 ? one : many, vars);
  }

  // ------------------------------------------------------------ colours (Hindi colours change with the noun)
  var HI_FEM = { bicycle: 1, car: 1, motorcycle: 1, bus: 1, cat: 1 };
  /** The colour word. mode: "noun" (Colour: Red), "adj" (a red car), "clothes" (a person in red). */
  function colour(c, obj, mode) {
    if (!c) return "";
    var en = String(c).charAt(0).toUpperCase() + String(c).slice(1);
    var v = lookup(en);
    if (v === undefined) return en;
    if (v.indexOf("|") < 0) return v;
    var p = v.split("|");
    if (lang === "hi") return mode === "clothes" ? (p[2] || p[0]) : mode === "adj" && HI_FEM[obj] ? (p[1] || p[0]) : p[0];
    return mode === "adj" ? (p[1] || p[0]) : p[0];
  }

  // ------------------------------------------------------------ dates and times
  function time(d, o) { return d.toLocaleTimeString(locale, o || { hour: "numeric", minute: "2-digit" }); }
  function date(d, o) { return d.toLocaleDateString(locale, o); }

  // ------------------------------------------------------------ text the server wrote in English
  // The server's reports and hints are English sentences with places and times in them. These patterns
  // recognise the known ones and say them in the chosen language. Anything unknown stays English.
  var TIME = "(\\d{1,2}(?::\\d{2})? ?[AaPp][Mm])";
  function zones(w) {   // "at the main gate and the parking" -> the places, translated
    return w.replace(/^at the /, "").split(" and the ").map(function (z) { return t(z); }).join(", ");
  }
  function where(w) {
    if (w === "on camera") return t("on camera");
    if (w === "in one spot") return t("in one spot");
    if (/^at the /.test(w)) return t("at the {zone}", { zone: zones(w) });
    return w;
  }
  function range(s) {
    var m = /^(\d{1,2} [AP]M) to (\d{1,2} [AP]M)$/.exec(s);
    return m ? t("{from} to {to}", { from: m[1], to: m[2] }) : s;
  }
  var RULES = [
    [/^(\d{1,2} [AP]M) to (\d{1,2} [AP]M)$/, function (m) { return range(m[0]); }],
    [/^Unusually busy: (.+)$/, function (m) { return t("Unusually busy: {range}", { range: range(m[1]) }); }],
    [/^(\d+) sightings, about (\d+) is normal for this hour\.$/, function (m) { return t("{n} sightings, about {normal} is normal for this hour.", { n: num(m[1]), normal: num(m[2]) }); }],
    [new RegExp("^(\\d+) (person|people) (on camera|at the .+) at " + TIME + "$"), function (m) {
      return t(m[1] === "1" ? "{n} person {where} at {when}" : "{n} people {where} at {when}", { n: num(m[1]), where: where(m[3]), when: m[4] });
    }],
    [/^(.+), during quiet hours\.$/, function (m) { return t("{camera}, during quiet hours.", { camera: t(m[1]) }); }],
    [/^Someone stood (in one spot|at the .+) for (\d+) minutes$/, function (m) { return t("Someone stood {where} for {n} minutes", { where: where(m[1]), n: num(m[2]) }); }],
    [new RegExp("^(.+), from " + TIME + "\\.$"), function (m) { return t("{camera}, from {when}.", { camera: t(m[1]), when: m[2] }); }],
    [new RegExp("^Crowd of (\\d+) people at " + TIME + "$"), function (m) { return t("Crowd of {n} people at {when}", { n: num(m[1]), when: m[2] }); }],
    [new RegExp("^Possible fall( at the .+)? at " + TIME + "$"), function (m) {
      return t("Possible fall{where} at {when}", { where: m[1] ? " " + where(m[1].trim()) : "", when: m[2] });
    }],
    [new RegExp("^(?:(\\w+) )?(\\w+) left alone( at the .+)? at " + TIME + "$", "i"), function (m) {
      var o = (m[2] || "").toLowerCase();
      var what = t(o.charAt(0).toUpperCase() + o.slice(1));
      return t("{what} left alone{where} at {when}", { what: m[1] ? colour(m[1].toLowerCase(), o, "adj") + " " + what.toLowerCase() : what, where: m[3] ? " " + where(m[3].trim()) : "", when: m[4].toUpperCase() });
    }],
    [new RegExp("^(\\d+) (person|people) running at " + TIME + "$"), function (m) {
      return t(m[1] === "1" ? "{n} person running at {when}" : "{n} people running at {when}", { n: num(m[1]), when: m[3] });
    }],
    [/^(.+)\. Check the picture\.$/, function (m) { return t("{camera}. Check the picture.", { camera: t(m[1]) }); }],
    [/^Mostly (.+)$/, function (m) { return t("Mostly {camera}", { camera: t(m[1]) }); }],
    [/^That username or password is not right\.(?: (\d+) tries left before a short pause\.)?$/, function (m) {
      return t("That username or password is not right.") + (m[1] ? " " + t("{n} tries left before a short pause.", { n: num(m[1]) }) : "");
    }],
    [/^Too many tries\. Wait (\d+) seconds, then try again\.$/, function (m) { return t("Too many tries. Wait {n} seconds, then try again.", { n: num(m[1]) }); }],
    [/^I did not understand: (.+)\. Try words like person, bike, car, bag, red, main gate, after 6 PM\.$/, function (m) { return t("I did not understand: {words}. Try words like person, bike, car, bag, red, main gate, after 6 PM.", { words: m[1] }); }],
    [/^No plate like (.+) has been read\. Plates are only read when they are big and sharp enough in the picture\.$/, function (m) { return t("No plate like {plate} has been read. Plates are only read when they are big and sharp enough in the picture.", { plate: m[1] }); }],
  ];
  /** Say a sentence the server wrote in English (a report line, a hint, a place name) in the chosen language. */
  function server(text) {
    if (!dict || !text) return text;
    var direct = lookup(text);
    if (direct !== undefined) return direct;
    for (var i = 0; i < RULES.length; i++) {
      var m = RULES[i][0].exec(text);
      if (m) return RULES[i][1](m);
    }
    return text;
  }

  // ------------------------------------------------------------ the page
  var SKIP = { SCRIPT: 1, STYLE: 1, NOSCRIPT: 1, TEXTAREA: 1, CODE: 1, KBD: 1 };
  var ATTRS = ["placeholder", "aria-label", "title", "alt"];

  function textNode(node) {
    var raw = node.nodeValue;
    if (!raw || !/\S/.test(raw)) return;
    var key = raw.replace(/\s+/g, " ").trim();
    var tr = lookup(key);
    if (tr === undefined || tr === key) return;
    var parent = node.parentNode;
    if (parent && SKIP[parent.nodeName]) return;
    var lead = /^\s*/.exec(raw)[0], tail = /\s*$/.exec(raw)[0];
    node.nodeValue = lead + tr + tail;
  }
  function attr(elm, name) {
    var v = elm.getAttribute(name);
    if (!v) return;
    var tr = lookup(v.replace(/\s+/g, " ").trim());
    if (tr !== undefined && tr !== v) elm.setAttribute(name, tr);
  }
  function htmlBlock(elm) {
    var tr = lookup("html:" + elm.getAttribute("data-i18n-html"));
    if (tr !== undefined && elm.getAttribute("data-i18n-done") !== lang) {
      elm.innerHTML = tr;            // the dictionary is our own file, never user input
      elm.setAttribute("data-i18n-done", lang);
    }
  }
  function tree(node) {
    if (!node) return;
    if (node.nodeType === 3) { textNode(node); return; }
    if (node.nodeType !== 1 || SKIP[node.nodeName]) return;
    if (node.hasAttribute("data-i18n-html")) { htmlBlock(node); }
    for (var i = 0; i < ATTRS.length; i++) if (node.hasAttribute(ATTRS[i])) attr(node, ATTRS[i]);
    var kids = node.querySelectorAll("[data-i18n-html]");
    for (var k = 0; k < kids.length; k++) htmlBlock(kids[k]);
    var withAttrs = node.querySelectorAll("[placeholder],[aria-label],[title],[alt]");
    for (var a = 0; a < withAttrs.length; a++) for (var j = 0; j < ATTRS.length; j++) if (withAttrs[a].hasAttribute(ATTRS[j])) attr(withAttrs[a], ATTRS[j]);
    var walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT, null);
    var cur;
    while ((cur = walker.nextNode())) textNode(cur);
  }

  function start() {
    if (!dict) return;
    tree(document.documentElement);
    new MutationObserver(function (muts) {
      for (var i = 0; i < muts.length; i++) {
        var m = muts[i];
        if (m.type === "characterData") textNode(m.target);
        else if (m.type === "attributes") attr(m.target, m.attributeName);
        else for (var j = 0; j < m.addedNodes.length; j++) tree(m.addedNodes[j]);
      }
    }).observe(document.documentElement, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ATTRS });
  }

  function setLang(l) {
    if (!LANGS[l] || l === lang) return;
    try { localStorage.setItem("ww-lang", l); } catch (e) { /* private mode */ }
    var u = new URL(location.href);
    var had = u.searchParams.has("lang");
    u.searchParams.delete("lang");          // an address that says ?lang= would win over the choice
    if (had) location.replace(u.toString());   // keeps the #tab
    else location.reload();                    // loads the page again in the new language
  }

  // Example searches shown as buttons. The Telugu and Hindi ones are phrases the server's word list (app/lang.py) understands.
  var EXAMPLES = {
    search: {
      en: ["person in red near the walkway", "man with a dog", "person with a backpack", "white car in the parking", "bike at the main gate", "people at the main gate last night", "person in black on the lawn between 1 pm and 3 pm"],
      te: ["గేటు దగ్గర ఎర్ర సైకిల్", "పార్కింగ్‌లో తెల్ల కారు", "కుక్కతో మనిషి", "పచ్చికలో నల్ల చొక్కా మనిషి", "person with a backpack", "people at the main gate last night"],
      hi: ["गेट के पास लाल साइकिल", "पार्किंग में सफ़ेद कार", "बैकपैक वाला आदमी", "कुत्ते के साथ आदमी", "person in black on the lawn", "people at the main gate last night"],
    },
    watch: {
      en: ["red bike at the main gate", "person at the main gate after 11 pm", "bag left behind", "person running", "car in the parking"],
      te: ["గేటు దగ్గర ఎర్ర సైకిల్", "పార్కింగ్‌లో తెల్ల కారు", "కుక్కతో మనిషి", "bag left behind", "person running"],
      hi: ["गेट के पास लाल साइकिल", "पार्किंग में सफ़ेद कार", "कुत्ते के साथ आदमी", "bag left behind", "person running"],
    },
  };
  function examples(kind) { return (EXAMPLES[kind] && (EXAMPLES[kind][lang] || EXAMPLES[kind].en)) || []; }

  window.I18N = {
    examples: examples,
    lang: lang, locale: locale, langs: LANGS, speechLang: LANGS[lang].speech,
    t: t, tc: tc, n: n, num: num, colour: colour, time: time, date: date, server: server, apply: tree, setLang: setLang,
    /** a voice-friendly language tag for the browser's speech engine */
    has: function (s) { return lookup(s) !== undefined; },
  };
  start();
})();
