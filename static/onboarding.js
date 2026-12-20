/* WiseWatch first-run tour: 5 short steps that explain the main flow. Shown once on a person's first visit
   (kept in this browser as "ww-tour"), and replayed any time from the account menu ("Replay the tour").
   Keyboard: Enter / Right = next, Left = back, Esc = skip. Every sentence goes through t(), so it follows the language. */
(function () {
  "use strict";
  var I = window.I18N || { t: function (s, v) { return v ? s.replace(/\{(\w+)\}/g, function (m, k) { return v[k]; }) : s; } };
  var t = I.t;
  var DONE_KEY = "ww-tour";
  function get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } }

  var STEPS = [
    { icon: "👋", title: "Welcome to WiseWatch", body: "Your cameras, searchable in plain words. This tour has 5 short steps.", tab: null },
    { icon: "📹", title: "See every camera", body: "Overview shows today's numbers and a live wall of all your cameras. Click a camera to open it bigger.", tab: "overview" },
    { icon: "🔎", title: "Search in plain words", body: "Type things like “red bike at the main gate”. Press Ctrl K from anywhere to search or jump to a view.", tab: "search" },
    { icon: "🔔", title: "Know when it matters", body: "Unusual shows running, falls, bags left behind and loitering. Live Watch alerts you, on the dashboard or by WhatsApp, for anything you ask it to watch for.", tab: "unusual" },
    { icon: "Aa", title: "Make it comfortable", body: "The Aa button changes the language, theme, text size and spoken alerts. You can replay this tour from your profile menu.", tab: null },
  ];

  function el(tag, cls, text) { var n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }

  var card = null, step = 0, opener = null;

  function close(finished) {
    if (!card) return;
    document.removeEventListener("keydown", onKey, true);
    card.remove(); card = null;
    set(DONE_KEY, "done");
    if (opener && opener.focus) opener.focus();
    if (finished && window.WWA) window.WWA.announce(t("Done"));
  }
  function onKey(e) {
    if (!card) return;
    if (e.key === "Escape") { e.preventDefault(); close(false); }
    else if (e.key === "ArrowRight") { e.preventDefault(); go(1); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); go(-1); }
    else if (e.key === "Tab") {                                    // keep the focus inside the tour
      var f = card.querySelectorAll("button:not([disabled])");
      if (!f.length) return;
      var first = f[0], last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  }
  function go(d) {
    var n = step + d;
    if (n < 0) return;
    if (n >= STEPS.length) return close(true);
    step = n; render();
  }
  function render() {
    var s = STEPS[step];
    if (s.tab) { var tab = document.querySelector('[data-tab="' + s.tab + '"]'); if (tab) tab.click(); }
    card.textContent = "";
    var head = el("div", "tour-head");
    head.append(el("span", "tour-icon", s.icon), el("p", "tour-count", t("Step {n} of {total}", { n: step + 1, total: STEPS.length })));
    var dots = el("div", "tour-dots"); dots.setAttribute("aria-hidden", "true");
    STEPS.forEach(function (_, i) { dots.append(el("i", i === step ? "on" : i < step ? "past" : "")); });
    var title = el("h2", "tour-title", t(s.title)); title.id = "tourTitle";
    var body = el("p", "tour-body", t(s.body)); body.id = "tourBody";
    var row = el("div", "tour-actions");
    var skip = el("button", "btn btn-sm btn-ghost", t("Skip")); skip.type = "button"; skip.addEventListener("click", function () { close(false); });
    var back = el("button", "btn btn-sm", t("Back")); back.type = "button"; back.disabled = step === 0; back.addEventListener("click", function () { go(-1); });
    var next = el("button", "btn btn-sm btn-primary", t(step === STEPS.length - 1 ? "Done" : "Next")); next.type = "button"; next.addEventListener("click", function () { go(1); });
    row.append(skip, el("span", "tour-gap"), back, next);
    card.append(head, dots, title, body, row);
    card.setAttribute("aria-labelledby", "tourTitle"); card.setAttribute("aria-describedby", "tourBody");
    next.focus();
  }
  function start(from) {
    if (card) return;
    opener = from || document.activeElement;
    step = 0;
    card = el("section", "tour"); card.setAttribute("role", "dialog"); card.setAttribute("aria-modal", "true");
    document.body.append(card);
    document.addEventListener("keydown", onKey, true);
    render();
  }

  function init() {
    var btn = document.getElementById("tourBtn");
    if (btn) btn.addEventListener("click", function () { var m = document.getElementById("userMenu"); if (m) m.hidden = true; start(btn); });
    // first visit only; wait a moment so the dashboard has drawn behind it
    if (!get(DONE_KEY)) setTimeout(function () { if (!get(DONE_KEY)) start(null); }, 1200);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
  window.WWTour = { start: start };
})();
