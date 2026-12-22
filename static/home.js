/* WiseWatch start page and Settings: one sentence that says whether anything needs you, the walked paths behind it,
   the latest sightings as photos, and the Settings panel. */
(() => {
  "use strict";
  const { api, openEvent, actLabel, fmtWhen, t, N } = window.WW;
  const $ = (s) => document.querySelector(s), root = document.documentElement;

  // ------------------------------------------------------------ background: the last walks the cameras followed
  const hero = $("#heroBg"), flow = window.WWFlow.mount(hero);
  const walks = () => api("/api/paths").then((r) => { if (r.length > 5) flow.paths(r); }).catch(() => { /* the made-up ones stay */ });
  walks(); setInterval(() => { if (!document.hidden && document.body.dataset.view === "overview") walks(); }, 300000);
  new IntersectionObserver(([e]) => document.body.classList.toggle("scrolled", !e.isIntersecting), { rootMargin: "-90px 0px 0px" }).observe(hero);

  // the four corners of the clock around the camera
  for (const h of [0, 6, 12, 18]) {
    const s = document.createElement("span"); s.className = "dial-label"; s.setAttribute("aria-hidden", "true"); s.style.setProperty("--a", `${h * 15}deg`);
    s.textContent = window.I18N.time(new Date(2026, 0, 1, h), { hour: "numeric" }); $(".tl-body").append(s);
  }

  // ------------------------------------------------------------ is everything fine?
  let last = [], down = [];
  function say() {
    const fresh = last.filter((e) => Date.now() / 1000 - e.ts < 3600), top = fresh[0] || last[0];
    const text = down.length ? t("{name} has no picture", { name: t(down[0].name) }) : fresh.length ? N("{n} thing to look at", "{n} things to look at", fresh.length) : t("All quiet");
    const line = $("#homeState");
    if (line.textContent !== text) line.textContent = text;
    line.dataset.sev = down.length ? "red" : fresh.length ? "amber" : "";
    $("#homeLast").textContent = down.length ? t(/cuda|gpu/i.test(down[0].error || "") ? "The graphics card stopped. Close WiseWatch and start it again." : "Check the camera, then start WiseWatch again.")
      : top ? t("Last unusual moment: {what}, {when}", { what: actLabel(top), when: fmtWhen(top.ts) }) : t("Nothing unusual in the last 24 hours.");
    const btn = $("#homeShow"); btn.hidden = !top || !!down.length; btn.onclick = () => openEvent(top);
  }
  document.addEventListener("ww-unusual", (e) => { last = e.detail; say(); });
  document.addEventListener("ww-health", (e) => { down = e.detail; say(); });
  say();

  // ------------------------------------------------------------ menu: the pages used less often
  const more = $("#moreBtn"), pop = $("#morePop");
  let since = 0, wait = 0;
  const open = (on) => {
    clearTimeout(wait);
    if (on === pop.classList.contains("open")) return;
    since = performance.now(); pop.classList.toggle("open", on); more.setAttribute("aria-expanded", String(on)); document.body.classList.toggle("menu-open", on);
    for (const tab of pop.querySelectorAll(".tab")) tab.tabIndex = on || tab.getAttribute("aria-selected") === "true" ? 0 : -1;
  };
  more.addEventListener("click", (e) => { e.stopPropagation(); if (pop.classList.contains("open") && performance.now() - since < 600) return; open(!pop.classList.contains("open"));
    if (!e.detail && pop.classList.contains("open")) [...pop.querySelectorAll(".tab")].find((n) => n.offsetWidth).focus();      // opened with the keyboard: go in
  });
  // pointing at it is enough, as on apple.com; it closes a moment after the pointer has left
  if (matchMedia("(hover: hover) and (pointer: fine)").matches) {
    for (const n of [more, pop]) {
      n.addEventListener("pointerenter", () => { clearTimeout(wait); if (n === more) wait = setTimeout(() => open(true), 110); });
      n.addEventListener("pointerleave", () => { clearTimeout(wait); wait = setTimeout(() => { if (!pop.matches(":hover") && !more.matches(":hover")) open(false); }, 260); });
    }
  }
  document.addEventListener("click", () => open(false));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && pop.classList.contains("open")) { open(false); more.focus(); } });
  pop.addEventListener("focusout", (e) => { if (!pop.contains(e.relatedTarget) && e.relatedTarget !== more) open(false); });

  // ------------------------------------------------------------ settings
  const set = $("#settings");
  $("#userBtn").addEventListener("click", () => set.showModal());
  $("#setClose").addEventListener("click", () => set.close());
  set.addEventListener("click", (e) => { if (e.target === set || e.target.closest("#tourBtn")) set.close(); });
  root.classList.add("ready");
})();
