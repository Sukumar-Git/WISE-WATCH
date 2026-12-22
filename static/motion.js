/* WiseWatch motion: alerts that slide open in the corner, the search that grows out of its
   button, windows that open from what you pressed, and the small live camera you can throw into any corner.
   Only transform, opacity and clip-path move, so the live video never waits. Every spring starts from where things are
   now, so it can be interrupted. "Less movement" turns all of it into plain, instant changes. */
(() => {
  "use strict";
  const { api, el, openEvent, evTitle, snapUrl, t } = window.WW, root = document.documentElement;
  const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const still = () => root.dataset.motion === "reduce" || matchMedia("(prefers-reduced-motion: reduce)").matches;
  const wide = matchMedia("(min-width: 901px)"), mouse = matchMedia("(hover: hover) and (pointer: fine)");
  const zoom = () => window.WWZoom();
  const SPRING = getComputedStyle(root).getPropertyValue("--spring-ui").trim() || "ease-out";

  /** A value on a spring. damping 1 = no bounce, response = seconds to get there (Apple's two numbers). */
  class Spring {
    constructor(x, damping = 1, response = 0.32) { this.x = this.to = x; this.v = 0; this.set(damping, response); }
    set(damping, response) { const w = 2 * Math.PI / response; this.k = w * w; this.c = 2 * damping * w; }
    step(dt) {
      for (let left = Math.min(dt, 0.05); left > 0; left -= 0.004) { const h = Math.min(0.004, left); this.v += (this.k * (this.to - this.x) - this.c * this.v) * h; this.x += this.v * h; }
      if (Math.abs(this.to - this.x) < 0.002 * (1 + Math.abs(this.to)) && Math.abs(this.v) < 0.02) { this.x = this.to; this.v = 0; return false; }
      return true;
    }
  }
  function runner(frame) {      // calls frame(dt) until it returns false
    let id = 0, last = 0;
    const go = (now) => { const dt = Math.min(0.05, (now - last) / 1000); last = now; id = frame(dt) ? requestAnimationFrame(go) : 0; };
    return () => { if (!id) { last = performance.now(); id = requestAnimationFrame(go); } };
  }

  // ------------------------------------------------------------ the island
  const isl = $("#island"), queue = [];
  let now = null, timer = 0;
  function next() {
    clearTimeout(timer);
    now = queue.shift() || null;
    isl.classList.toggle("open", !!now);
    isl.tabIndex = now && now.open ? 0 : -1;
    isl.setAttribute("aria-hidden", String(!(now && now.open)));
    if (!now) return;
    isl.dataset.sev = now.sev || "";
    $("#islandTitle").textContent = now.title; $("#islandSub").textContent = now.sub || "";
    const pic = $("#islandPic"); pic.hidden = !now.pic; if (now.pic) pic.src = now.pic;
    timer = setTimeout(next, now.ms);
  }
  function push(item) {
    queue.push(item);
    if (queue.length > 5) queue.shift();
    if (!now) next();
  }
  isl.addEventListener("click", () => { if (now && now.open) { const go = now.open; next(); go(); } });
  isl.addEventListener("pointerenter", () => clearTimeout(timer));               // it waits while you read
  isl.addEventListener("pointerleave", () => { if (now) { clearTimeout(timer); timer = setTimeout(next, 1400); } });
  window.WWIsland = { show(title, sub, o = {}) {
    title = t(title); sub = t(sub || "");
    if (window.WWA && !o.sev) window.WWA.announce(sub ? `${title}. ${sub}` : title);       // warnings are announced by whoever raised them
    push({ title, sub, pic: o.pic, sev: o.sev, open: o.onclick, ms: Math.min(6500, Math.max(3200, o.ms || 4500)) });
  } };

  // ------------------------------------------------------------ the search window: photos while you type
  const pal = $("#palette"), box = $("#palInput"), shots = $("#palShots");
  let asked = 0, wait = 0;
  box.addEventListener("input", () => {
    clearTimeout(wait);
    const q = box.value.trim(), id = ++asked;
    if (q.length < 3) { shots.hidden = true; return; }
    wait = setTimeout(async () => {
      try {
        const r = await api(`/api/search?q=${encodeURIComponent(q)}&limit=5`);
        if (id !== asked || !pal.open) return;
        shots.replaceChildren(...r.results.filter((e) => e.snapshot).map((ev) => el("button", { class: "pal-shot", type: "button", "aria-label": evTitle(ev), onclick: () => { pal.close(); openEvent(ev); } }, el("img", { src: snapUrl(ev.snapshot), alt: "" }), el("span", { text: evTitle(ev) }))));
        shots.hidden = !shots.children.length;
      } catch (e) { shots.hidden = true; }
    }, 260);
  });
  // it grows out of the button that opened it
  const showPal = pal.showModal.bind(pal);
  pal.showModal = () => {
    const by = [$("#homeSearch"), $("#cmdBtn")].find((b) => b.contains(document.activeElement)) || $("#cmdBtn"), b = by.getBoundingClientRect(), z = zoom();
    pal.style.setProperty("--fx", `${((b.left + b.width / 2 - innerWidth / 2) / z).toFixed(0)}px`);
    pal.style.setProperty("--fy", `${((b.top - innerHeight * 0.14) / z).toFixed(0)}px`);
    pal.style.setProperty("--fs", Math.min(1, b.width / z / 720).toFixed(3));
    showPal();
  };
  pal.addEventListener("close", () => { asked++; shots.hidden = true; });

  // ------------------------------------------------------------ a window opens out of what was pressed, and goes back into it
  let from = null;
  addEventListener("pointerdown", (e) => { from = e.target.closest(".card, .feed-item, .row-item, .person, .tl-mark, .pal-shot, .island, .saved-pic"); }, true);
  addEventListener("keydown", (e) => { if (e.key !== "Escape") from = null; }, true);
  const modal = $("#eventModal"), show = modal.showModal.bind(modal), shut = modal.close.bind(modal);
  let origin = null, flight = null;
  function frames() {
    const a = origin.getBoundingClientRect(), b = modal.getBoundingClientRect(), z = zoom();
    const k = Math.max(0.12, a.width / b.width);
    return [{ transform: `translate(${((a.left + a.width / 2 - b.left - b.width / 2) / z).toFixed(1)}px, ${((a.top + a.height / 2 - b.top - b.height / 2) / z).toFixed(1)}px) scale(${k.toFixed(3)})`, opacity: 0.2 }, { transform: "none", opacity: 1 }];
  }
  modal.showModal = () => {
    if (flight) { flight.cancel(); flight = null; }
    if (modal.open) return;
    show();
    origin = from && from.isConnected && from.offsetWidth ? from : null;
    if (still()) return;
    flight = modal.animate(origin ? frames() : [{ transform: "scale(.94)", opacity: 0 }, { transform: "none", opacity: 1 }], { duration: 520, easing: SPRING });
    flight.onfinish = () => { flight = null; };
  };
  modal.close = () => {
    if (!modal.open || modal.dataset.closing) return;
    if (still()) { shut(); return; }
    const back = origin && origin.isConnected && origin.offsetWidth ? frames().reverse() : [{ transform: "none", opacity: 1 }, { transform: "scale(.96)", opacity: 0 }];
    modal.dataset.closing = "1";
    const a = modal.animate(back, { duration: 240, easing: "cubic-bezier(.4, 0, .2, 1)" });
    flight = a;
    a.onfinish = a.oncancel = () => { delete modal.dataset.closing; if (flight === a) flight = null; if (a.playState === "finished") shut(); };
  };
  modal.addEventListener("cancel", (e) => { e.preventDefault(); modal.close(); });

  // ------------------------------------------------------------ photos lean toward the pointer, like a print held at an angle
  let leaning = null;
  const level = () => { if (leaning) { leaning.style.rotate = ""; leaning.classList.remove("lean"); leaning = null; } };
  addEventListener("pointermove", (e) => {
    const card = e.target.closest ? e.target.closest(".grid .card, .hop .card") : null;
    if (card !== leaning) level();
    if (!card || !mouse.matches || still()) return;
    const b = card.getBoundingClientRect(), x = (e.clientX - b.left) / b.width - 0.5, y = (e.clientY - b.top) / b.height - 0.5, much = Math.hypot(x, y);
    leaning = card; card.classList.add("lean");
    card.style.rotate = much < 0.02 ? "" : `${(-y / much).toFixed(3)} ${(x / much).toFixed(3)} 0 ${(much * 15).toFixed(2)}deg`;
  }, { passive: true });
  document.documentElement.addEventListener("pointerleave", level);

  // ------------------------------------------------------------ the small live camera: drag it, throw it, it lands in a corner
  const pip = $("#stageWall"), X = new Spring(0, 0.82, 0.4), Y = new Spring(0, 0.82, 0.4);
  let grab = null, trail = [], moved = false;
  const small = () => wide.matches && document.body.dataset.view !== "overview" && !document.body.classList.contains("wallmode");
  const place = () => { pip.style.transform = X.x || Y.x ? `translate3d(${X.x.toFixed(1)}px, ${Y.x.toFixed(1)}px, 0)` : ""; };
  const wakePip = runner((dt) => { if (grab) return false; const a = X.step(dt), b = Y.step(dt); place(); return a || b; });
  function room() {      // how far it may travel from its home, bottom left
    const z = zoom();
    return { x: innerWidth / z - pip.offsetWidth - 56, y: -(innerHeight / z - pip.offsetHeight - 24 - 84) };
  }
  pip.addEventListener("pointerdown", (e) => {
    if (!small() || e.button) return;
    const z = zoom();
    grab = { id: e.pointerId, x: e.clientX / z - X.x, y: e.clientY / z - Y.x, x0: e.clientX, y0: e.clientY }; trail = [[e.timeStamp, X.x, Y.x]]; moved = false;
  });
  const soft = (v, a, b) => { const over = v < a ? v - a : v > b ? v - b : 0; return v - over + over * 0.55 / (1 + Math.abs(over) / 160); };     // past the edge it follows less and less
  addEventListener("pointermove", (e) => {
    if (!grab || e.pointerId !== grab.id) return;
    if (!moved) { if (Math.hypot(e.clientX - grab.x0, e.clientY - grab.y0) < 8) return; moved = true; pip.setPointerCapture(e.pointerId); pip.classList.add("held"); }
    const z = zoom(), r = room();
    X.x = soft(e.clientX / z - grab.x, 0, r.x); Y.x = soft(e.clientY / z - grab.y, r.y, 0);
    trail.push([e.timeStamp, X.x, Y.x]); if (trail.length > 6) trail.shift();
    place();
  });
  function drop(e) {
    if (!grab || e.pointerId !== grab.id) return;
    grab = null; pip.classList.remove("held");
    if (!moved) return;
    const a = trail[0], b = trail[trail.length - 1], dt = Math.max(1, b[0] - a[0]) / 1000, quiet = e.timeStamp - b[0] > 90;
    X.v = quiet ? 0 : (b[1] - a[1]) / dt; Y.v = quiet ? 0 : (b[2] - a[2]) / dt;
    X.v = Math.max(-5000, Math.min(5000, X.v)); Y.v = Math.max(-5000, Math.min(5000, Y.v));
    const far = (v) => v / 1000 * 0.998 / (1 - 0.998), r = room();           // where a scroll thrown this hard would come to rest
    X.to = X.x + far(X.v) > r.x / 2 ? r.x : 0; Y.to = Y.x + far(Y.v) < r.y / 2 ? r.y : 0;
    if (still()) { X.x = X.to; Y.x = Y.to; X.v = Y.v = 0; place(); } else wakePip();
  }
  addEventListener("pointerup", drop); addEventListener("pointercancel", drop);
  addEventListener("click", (e) => { if (moved && pip.contains(e.target)) { e.stopPropagation(); e.preventDefault(); } moved = false; }, true);
  pip.addEventListener("dragstart", (e) => e.preventDefault());
  // it goes home when the page changes size, and never keeps its offset on the big stage
  const home = () => { X.to = Y.to = X.x = Y.x = X.v = Y.v = 0; place(); };
  new MutationObserver(() => { if (!small()) home(); }).observe(document.body, { attributes: true, attributeFilter: ["data-view", "class"] });
  addEventListener("resize", home);
})();
