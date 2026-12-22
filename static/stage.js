/* WiseWatch stage: one camera fills the Overview, the others wait beside it. On every other page the same camera
   floats small in the corner, so it is never out of sight; press it to come back. stage.css does the arranging. */
(() => {
  "use strict";
  const { showTab } = window.WW, root = document.documentElement;
  const $ = (s, r = document) => r.querySelector(s), $$ = (s) => [...document.querySelectorAll(s)];
  const still = () => root.dataset.motion === "reduce" || matchMedia("(prefers-reduced-motion: reduce)").matches;
  const morph = (change) => (document.startViewTransition && !still() && !document.hidden ? document.startViewTransition(change) : change());
  const onStage = () => document.body.dataset.view === "overview";

  function setMain(id) {
    let n = 0;
    for (const c of $$("#cams .cam")) { const on = c.dataset.cam === id; c.classList.toggle("main", on); if (!on) c.style.setProperty("--n", n++); }
  }
  function firstMain() {              // open on the camera where most is going on
    const busy = (c) => parseInt($(".cam-meta", c).textContent.replace(/\D/g, ""), 10) || 0;
    const cams = $$("#cams .cam");
    if (cams.length && !$("#cams .main")) setMain(cams.reduce((a, b) => (busy(b) > busy(a) ? b : a)).dataset.cam);
  }
  document.addEventListener("ww-cams", firstMain);
  firstMain();

  $("#cams").addEventListener("click", (e) => {
    const cam = e.target.closest(".cam");
    if (!cam || document.body.classList.contains("wallmode") || (onStage() && cam.classList.contains("main"))) return;     // the big one opens its details
    e.stopPropagation();
    morph(() => (onStage() ? setMain(cam.dataset.cam) : showTab("overview")));
  }, true);
  // leaving or entering the stage with the mouse: the camera shrinks into its corner, or grows back
  $(".tabs").addEventListener("click", (e) => {
    const tab = e.target.closest(".tab");
    if (!tab || !e.detail || onStage() === (tab.dataset.tab === "overview")) return;
    e.stopPropagation();
    morph(() => showTab(tab.dataset.tab)); document.body.click();
  }, true);
})();
