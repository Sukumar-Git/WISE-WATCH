/* WiseWatch background: footsteps. Thin lines are the ways people walked past the cameras; a light runs along each one,
   and now and then WiseWatch "spots" a walker and puts its box around them. On the start page the lines are real
   (the last walks the cameras followed); on the sign-in page they are made up, because nobody has signed in yet.
   Cheap on purpose: the lines are drawn once, only the lights move, at 30 frames a second, and it rests when unseen. */
(() => {
  "use strict";
  const root = document.documentElement;
  const calm = () => root.dataset.motion === "reduce" || matchMedia("(prefers-reduced-motion: reduce)").matches;
  const STEPS = 200;

  function invented(n) {
    const out = [];
    for (let i = 0; i < n; i++) {
      let x = Math.random() < 0.5 ? -0.05 : 1.05, y = Math.random(), a = x < 0 ? 0 : Math.PI, turn = 0;
      a += (Math.random() - 0.5) * 0.9;
      const p = [];
      for (let k = 0; k < 44; k++) { p.push([x, y]); turn = turn * 0.9 + (Math.random() - 0.5) * 0.09; a += turn; x += Math.cos(a) * 0.028; y += Math.sin(a) * 0.045; }
      out.push(p);
    }
    return out;
  }
  // even steps along a smooth line through the points
  function smooth(points, w, h) {
    const p = points.map(([x, y]) => [x * w, y * h]), fine = [];
    for (let i = 0; i < p.length - 1; i++) {
      const a = p[Math.max(0, i - 1)], b = p[i], c = p[i + 1], d = p[Math.min(p.length - 1, i + 2)];
      for (let t = 0; t < 1; t += 0.125) {
        const q = (k) => 0.5 * (2 * b[k] + (c[k] - a[k]) * t + (2 * a[k] - 5 * b[k] + 4 * c[k] - d[k]) * t * t + (3 * b[k] - a[k] - 3 * c[k] + d[k]) * t * t * t);
        fine.push([q(0), q(1)]);
      }
    }
    fine.push(p[p.length - 1]);
    const len = [0];
    for (let i = 1; i < fine.length; i++) len.push(len[i - 1] + Math.hypot(fine[i][0] - fine[i - 1][0], fine[i][1] - fine[i - 1][1]));
    const all = len[len.length - 1], out = new Float32Array(STEPS * 2);
    for (let s = 0, i = 0; s < STEPS; s++) {
      const at = all * s / (STEPS - 1);
      while (i < len.length - 2 && len[i + 1] < at) i++;
      const f = (at - len[i]) / Math.max(0.001, len[i + 1] - len[i]);
      out[s * 2] = fine[i][0] + (fine[i + 1][0] - fine[i][0]) * f; out[s * 2 + 1] = fine[i][1] + (fine[i + 1][1] - fine[i][1]) * f;
    }
    return { p: out, len: all };
  }

  function mount(host) {
    const still = document.createElement("canvas"), live = document.createElement("canvas");
    still.className = live.className = "flow-layer"; host.append(still, live);
    const a = still.getContext("2d"), g = live.getContext("2d");
    let raw = invented(34), lines = [], W = 0, H = 0, seen = false, timer = 0, last = 0, boost = 1, spot = null, wait = 0.8, ink = "#fff", glow = "#fff";

    function rebuild() {
      W = host.clientWidth; H = host.clientHeight;
      if (!W || !H) return;
      for (const c of [still, live]) { c.width = W; c.height = H; }
      const css = getComputedStyle(host); ink = css.color; glow = css.getPropertyValue("--p-glow").trim() || ink;
      lines = raw.map((p) => ({ ...smooth(p, W, H), at: Math.random() * 1.2 - 0.1, v: 0 })).filter((l) => l.len > 160);
      for (const l of lines) l.v = (46 + Math.random() * 50) / l.len;
      a.clearRect(0, 0, W, H); a.strokeStyle = ink; a.lineWidth = 1.2; a.globalAlpha = 0.13;
      for (const l of lines) { a.beginPath(); a.moveTo(l.p[0], l.p[1]); for (let i = 2; i < l.p.length; i += 2) a.lineTo(l.p[i], l.p[i + 1]); a.stroke(); }
      frame(0);
    }
    function frame(dt) {
      g.clearRect(0, 0, W, H); g.lineCap = "round"; g.strokeStyle = glow; g.fillStyle = glow;
      for (const l of lines) {
        l.at += l.v * dt * boost; if (l.at > 1.15) l.at = -0.05;
        const head = Math.min(STEPS - 1, Math.floor(l.at * (STEPS - 1)));
        if (head < 1) continue;
        for (let part = 0; part < 3; part++) {
          const from = Math.max(0, head - 30 + part * 10), to = Math.min(head, from + 10);
          if (to <= from) continue;
          g.globalAlpha = 0.16 + part * 0.24; g.lineWidth = 1.4 + part * 0.6; g.beginPath(); g.moveTo(l.p[from * 2], l.p[from * 2 + 1]);
          for (let i = from + 1; i <= to; i++) g.lineTo(l.p[i * 2], l.p[i * 2 + 1]);
          g.stroke();
        }
        if (l.at < 1) { g.globalAlpha = 1; g.beginPath(); g.arc(l.p[head * 2], l.p[head * 2 + 1], 2.8, 0, 6.2832); g.fill(); }
      }
      // spotted: four corners close in on one walker and stay with them for a moment
      wait -= dt;
      if (!spot && wait < 0) { const c = lines.filter((l) => l.at > 0.15 && l.at < 0.75); if (c.length) spot = { l: c[Math.floor(Math.random() * c.length)], t: 0 }; wait = 1.1; }
      if (spot) {
        spot.t += dt;
        const t = spot.t, i = Math.min(STEPS - 1, Math.max(0, Math.floor(spot.l.at * (STEPS - 1)))), x = spot.l.p[i * 2], y = spot.l.p[i * 2 + 1];
        const k = Math.min(1, t / 0.45), r = 17 + 26 * (1 - k) ** 3, c = r * 0.55;
        g.globalAlpha = Math.min(k, Math.max(0, (2.6 - t) / 0.4)); g.lineWidth = 2; g.beginPath();
        for (const [sx, sy] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) { g.moveTo(x + sx * r, y + sy * (r - c)); g.lineTo(x + sx * r, y + sy * r); g.lineTo(x + sx * (r - c), y + sy * r); }
        g.stroke();
        if (t > 2.6) spot = null;
      }
      g.globalAlpha = 1;
    }
    function tick(now) {
      timer = 0;
      if (!seen || document.hidden || calm()) return;
      if (now - last >= 31) { frame(Math.min(0.08, (now - last) / 1000)); last = now; }
      timer = requestAnimationFrame(tick);
    }
    const wake = () => { if (!timer) { last = performance.now(); timer = requestAnimationFrame(tick); } };
    new IntersectionObserver((e) => { seen = e[e.length - 1].isIntersecting; wake(); }).observe(host);
    let later = 0;
    new ResizeObserver(() => { clearTimeout(later); later = setTimeout(rebuild, W ? 160 : 0); }).observe(host);
    document.addEventListener("visibilitychange", wake);
    document.addEventListener("ww-theme", rebuild);
    return {
      rush() { boost = 9; },
      paths(real) { raw = real.concat(invented(Math.max(6, 34 - real.length))); rebuild(); },
    };
  }
  window.WWFlow = { mount };
})();
