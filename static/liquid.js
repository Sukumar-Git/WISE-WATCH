/* WiseWatch liquid sign-in: a wall of colour with a wavy edge that pours across the card, and camera lenses that roll
   along with it, follow the pointer, and shut while a password is typed.
   The edge is a row of points, each on its own spring and tied to its neighbours: that is what makes it move like liquid.

     var lq = WWLiquid.mount(card);
     lq.side("in" | "help" | "flood")    where the wall stands: over the left, over the right, over everything
     lq.splash(y)                        a small wave in the edge, 0 = top, 1 = bottom
     lq.shut(true)                       the lenses close */
(() => {
  "use strict";
  const root = document.documentElement, N = 13, OUT = 0.2;
  const calm = () => root.dataset.motion === "reduce" || matchMedia("(prefers-reduced-motion: reduce)").matches;
  // the resting edge: a full belly that curls away at the foot (on a phone the wall lies on top, with a gentle belly)
  const belly = (u, narrow) => (narrow ? 0.245 + 0.045 * Math.sin(Math.PI * u) : 0.47 + 0.035 * Math.sin(u * 3.6) - 0.36 * Math.max(0, (u - 0.55) / 0.45) ** 2);

  function mount(card) {
    const svg = card.querySelector(".lq-wall"), path = svg.querySelector("path"), lenses = [...card.querySelectorAll(".lens")];
    let W = 1, H = 1, narrow = false, side = "", timer = 0, raf = 0, last = 0, t = 0, seen = true, mouse = null, look = null, soft = 0;
    const row = (x) => Array.from({ length: N }, () => ({ x, v: 0, to: x }));
    const L = row(-OUT), R = row(-OUT);
    const balls = lenses.map((n) => ({ n, eye: n.querySelector("b"), x: 0, y: 0, vx: 0, vy: 0, turn: 0, ex: 0, ey: 0, set: false }));

    const aim = (edge, f) => edge.forEach((p, i) => { p.to = f(i / (N - 1)); });
    const settle = () => { for (const p of [...L, ...R]) { p.x = p.to; p.v = 0; } for (const b of balls) { const g = goal(b); b.x = g.x; b.y = g.y; b.vx = b.vy = 0; } };
    function goal(b) {
      const d = b.n.dataset, s = side === "help" ? -1 : 1, x = +(narrow ? d.px : d.x) - (!narrow && W < 1060 && b.n.matches(".lens-big") ? 0.03 : 0), y = +(narrow ? d.py : d.y);
      if (narrow) return { x: x * W, y: (s < 0 ? 1 - y : y) * H };
      return { x: (s < 0 ? 1 - x : x) * W, y: y * H };
    }
    function go(to) {
      if (to === side) return;
      const first = !side;
      clearTimeout(timer); side = to; card.dataset.side = to;
      const away = () => OUT + 1;
      if (to === "flood") { aim(L, () => -OUT); aim(R, away); }
      else if (to === "help") { aim(R, away); timer = setTimeout(() => aim(L, (u) => 1 - belly(u, narrow)), first ? 0 : 300); }
      else { aim(L, () => -OUT); timer = setTimeout(() => aim(R, (u) => belly(u, narrow)), first ? 0 : 300); }
      if (calm()) { clearTimeout(timer); if (to === "help") aim(L, (u) => 1 - belly(u, narrow)); if (to === "in") aim(R, (u) => belly(u, narrow)); settle(); draw(); }
      wake();
    }
    function resize() {
      W = card.clientWidth; H = card.clientHeight; narrow = W < 760; card.classList.toggle("narrow", narrow); card.classList.toggle("mid", !narrow && W < 1060);
      svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
      if (side === "in") aim(R, (u) => belly(u, narrow)); if (side === "help") aim(L, (u) => 1 - belly(u, narrow));
      for (const b of balls) if (!b.set) { const g = goal(b); b.x = g.x; b.y = g.y + 160; b.set = true; }
      if (calm()) settle();
      draw(); wake();
    }

    function step(dt) {
      t += dt;
      for (const edge of [L, R]) edge.forEach((p, i) => {
        // the middle runs ahead and the ends drag behind
        const u = i / (N - 1), w = side === "flood" ? 13 : 8.6 + 3.2 * Math.sin(Math.PI * (u * 0.9 + 0.12)), a = edge[Math.max(0, i - 1)].x, b = edge[Math.min(N - 1, i + 1)].x;
        p.f = w * w * (p.to - p.x) - 2 * 0.62 * w * p.v + 210 * (a + b - 2 * p.x);
      });
      for (const p of [...L, ...R]) { p.v += p.f * dt; p.x += p.v * dt; }
      for (const b of balls) {
        const g = goal(b), w = 7.6, ox = b.x;
        b.vx += (w * w * (g.x - b.x) - 2 * 0.72 * w * b.vx) * dt; b.vy += (w * w * (g.y - b.y) - 2 * 0.72 * w * b.vy) * dt;
        b.x += b.vx * dt; b.y += b.vy * dt; b.turn += (b.x - ox) / (b.n.offsetWidth / 2 || 1);
      }
    }
    function draw() {
      const still = calm();
      const at = (edge, i, dir) => {
        const u = i / (N - 1), p = edge[i]; let x = p.x;
        if (!still && side !== "flood" && x > 0 && x < 1) {
          x += 0.0055 * Math.sin(t * 1.15 + u * 5.2) + 0.003 * Math.sin(t * 1.9 - u * 8);
          if (mouse) x += dir * 0.022 * soft * Math.exp(-((u - mouse.u) ** 2) / 0.018) * Math.exp(-((x - mouse.v) ** 2) / 0.03);
        }
        const along = -0.04 + u * 1.08;
        return narrow ? [along * W, x * H] : [x * W, along * H];
      };
      const r = R.map((_, i) => at(R, i, 1)), l = L.map((_, i) => at(L, i, -1)).reverse();
      path.setAttribute("d", `M${r[0][0].toFixed(1)} ${r[0][1].toFixed(1)}${curve(r)}L${l[0][0].toFixed(1)} ${l[0][1].toFixed(1)}${curve(l)}Z`);
      for (const b of balls) {
        const s = b.n.offsetWidth, bob = still ? 0 : Math.sin(t * 0.8 + s) * 5;
        b.n.style.transform = `translate3d(${(b.x - s / 2).toFixed(1)}px, ${(b.y - s / 2 + bob).toFixed(1)}px, 0)`;
        let ex = 0, ey = 0;
        if (look) { const dx = look.x - b.x, dy = look.y - b.y, far = Math.hypot(dx, dy) || 1, k = Math.min(1, far / 240); ex = dx / far * k; ey = dy / far * k; }
        const ease = still ? 1 : 0.16; b.ex += (ex - b.ex) * ease; b.ey += (ey - b.ey) * ease;
        b.eye.style.transform = `translate(${(b.ex * 38).toFixed(1)}%, ${(b.ey * 38).toFixed(1)}%) rotate(${b.turn.toFixed(2)}rad)`;
      }
    }
    function curve(p) {
      let d = "";
      for (let i = 0; i < p.length - 1; i++) {
        const a = p[Math.max(0, i - 1)], b = p[i], c = p[i + 1], e = p[Math.min(p.length - 1, i + 2)];
        d += `C${(b[0] + (c[0] - a[0]) / 6).toFixed(1)} ${(b[1] + (c[1] - a[1]) / 6).toFixed(1)} ${(c[0] - (e[0] - b[0]) / 6).toFixed(1)} ${(c[1] - (e[1] - b[1]) / 6).toFixed(1)} ${c[0].toFixed(1)} ${c[1].toFixed(1)}`;
      }
      return d;
    }
    function tick(now) {
      raf = 0;
      if (!seen || document.hidden) return;
      let left = Math.min(0.05, (now - last) / 1000); last = now;
      soft += ((mouse ? 1 : 0) - soft) * 0.08;
      while (left > 0) { const h = Math.min(0.006, left); step(h); left -= h; }
      draw();
      if (!calm()) raf = requestAnimationFrame(tick);
    }
    const wake = () => { if (!raf && !calm()) { last = performance.now(); raf = requestAnimationFrame(tick); } };
    const spot = (e) => { const b = card.getBoundingClientRect(); return { x: (e.clientX - b.left) / b.width * W, y: (e.clientY - b.top) / b.height * H }; };
    addEventListener("pointermove", (e) => {
      if (e.pointerType === "touch") return;
      look = spot(e); mouse = { u: narrow ? look.x / W : look.y / H, v: narrow ? look.y / H : look.x / W };
      if (calm()) draw();
    }, { passive: true });
    root.addEventListener("pointerleave", () => { mouse = null; });
    new ResizeObserver(resize).observe(card);
    new IntersectionObserver(([e]) => { seen = e.isIntersecting; wake(); }).observe(card);
    document.addEventListener("visibilitychange", wake);
    resize();
    return {
      side: go,
      splash(y, power = 0.55) { const edge = side === "help" ? L : R; edge.forEach((p, i) => { p.v += (side === "help" ? -1 : 1) * power * Math.exp(-((i / (N - 1) - y) ** 2) / 0.012); }); wake(); },
      look(el) { const a = card.getBoundingClientRect(), b = el.getBoundingClientRect(); look = { x: (b.left + b.width * 0.4 - a.left) / a.width * W, y: (b.top + b.height / 2 - a.top) / a.height * H }; if (calm()) draw(); },
      shut(on) { card.classList.toggle("shut", on); },
    };
  }
  window.WWLiquid = { mount };
})();
