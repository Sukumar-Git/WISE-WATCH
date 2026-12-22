// Unified timeline: one lane per recording on a shared clock, with detection markers and search hits.
import { VEHICLES } from "./yolo.js";

const LABEL_W = 150, AXIS_H = 24, LANE_H = 40, PAD = 8;
const LIGHT = { person: "#15803D", vehicle: "#B45309", other: "#1D4ED8", hit: "#B91C1C", grid: "rgba(17,24,39,.10)",
  text: "#374151", muted: "#4B5563", lane: "#FFFFFF", laneSel: "#E7EFFF", play: "#111827", sel: "#0846D9", band: "rgba(17,24,39,.06)", busy: "rgba(180,83,9,.30)" };
const DARK = { person: "#4ADE80", vehicle: "#FBBF24", other: "#7FA6FF", hit: "#F87171", grid: "rgba(232,236,242,.12)",
  text: "#CDD4DE", muted: "#A3AEBF", lane: "#131820", laneSel: "#1C2740", play: "#E8ECF2", sel: "#7FA6FF", band: "rgba(232,236,242,.08)", busy: "rgba(251,191,36,.35)" };
let COL = LIGHT;
const pickPalette = () => { COL = document.documentElement.dataset.theme === "dark" || document.documentElement.dataset.contrast === "high" ? DARK : LIGHT; };

function kind(c) { return c === 0 ? "person" : VEHICLES.has(c) ? "vehicle" : "other"; }

export class Timeline {
  constructor(canvas, { onSeek }) {
    this.c = canvas; this.ctx = canvas.getContext("2d");
    this.onSeek = onSeek; this.recs = []; this.hits = []; this.sel = null; this.play = null;
    this.view = null; this.full = null; this.focusHit = null;
    this._bind();
    new ResizeObserver(() => this.draw()).observe(canvas);
    document.addEventListener("ww-theme", () => this.draw());
  }

  setRecs(recs) {
    this.recs = recs;
    const ready = recs.filter(r => r.duration);
    if (!ready.length) { this.full = this.view = null; this.draw(); return; }
    const t0 = Math.min(...ready.map(r => r.startMs));
    const t1 = Math.max(...ready.map(r => r.startMs + r.duration * 1000));
    const changed = !this.full || this.full[0] !== t0 || this.full[1] !== t1;
    this.full = [t0, t1 + Math.max(1000, (t1 - t0) * 0.02)];
    if (changed || !this.view) this.view = [...this.full];
    this.draw();
  }
  setHits(hits) { this.hits = hits; this.draw(); }
  setSelected(id) { this.sel = id; this.draw(); }
  setPlayhead(ms) { this.play = ms; this.draw(); }
  focus(hit) { this.focusHit = hit; this.draw(); }

  x(ms) { const w = this.c.clientWidth - LABEL_W - PAD; return LABEL_W + ((ms - this.view[0]) / (this.view[1] - this.view[0])) * w; }
  ms(x) { const w = this.c.clientWidth - LABEL_W - PAD; return this.view[0] + ((x - LABEL_W) / w) * (this.view[1] - this.view[0]); }

  draw() {
    pickPalette();
    const dpr = (window.devicePixelRatio || 1) * (globalThis.WWZoom?.() ?? 1);
    const W = this.c.clientWidth, H = AXIS_H + Math.max(3, this.recs.length) * LANE_H + 6;
    this.c.style.height = H + "px";
    if (this.c.width !== Math.round(W * dpr) || this.c.height !== Math.round(H * dpr)) {
      this.c.width = Math.round(W * dpr); this.c.height = Math.round(H * dpr);
    }
    const g = this.ctx; g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
    g.font = "12px Inter, system-ui, sans-serif"; g.textBaseline = "middle";
    if (!this.view) {
      g.fillStyle = COL.muted; g.fillText((window.I18N ? window.I18N.t("Recordings appear here once they are indexed.") : "Recordings appear here once they are indexed."), 12, H / 2); return;
    }
    // axis + grid
    const span = this.view[1] - this.view[0];
    const steps = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 21600].map(s => s * 1000);
    const step = steps.find(s => (s / span) * (W - LABEL_W) > 80) || steps.at(-1);
    g.fillStyle = COL.muted; g.strokeStyle = COL.grid; g.lineWidth = 1;
    for (let t = Math.ceil(this.view[0] / step) * step; t <= this.view[1]; t += step) {
      const x = Math.round(this.x(t)) + 0.5;
      g.beginPath(); g.moveTo(x, AXIS_H - 4); g.lineTo(x, H); g.stroke();
      g.fillText(new Date(t).toLocaleTimeString([], { hour12: false }), x + 4, AXIS_H / 2);
    }
    this.recs.forEach((r, i) => this._lane(g, r, AXIS_H + i * LANE_H, W));
    if (this.play != null && this.play >= this.view[0] && this.play <= this.view[1]) {
      const x = Math.round(this.x(this.play)) + 0.5;
      g.strokeStyle = COL.play; g.lineWidth = 1.5; g.beginPath(); g.moveTo(x, AXIS_H - 6); g.lineTo(x, H); g.stroke();
    }
  }

  _lane(g, r, y, W) {
    const sel = r.id === this.sel;
    g.fillStyle = sel ? COL.laneSel : COL.lane;
    g.fillRect(0, y + 2, W, LANE_H - 4);
    g.fillStyle = sel ? COL.sel : COL.text;
    const name = r.name.length > 18 ? r.name.slice(0, 17) + "…" : r.name;
    g.fillText(name, 10, y + LANE_H / 2 - 6);
    g.fillStyle = COL.muted; g.font = "11px Inter, system-ui, sans-serif";
    g.fillText(r.statusText || "", 10, y + LANE_H / 2 + 8);
    g.font = "12px Inter, system-ui, sans-serif";
    if (!r.duration) return;
    const xa = Math.max(LABEL_W, this.x(r.startMs)), xb = Math.min(W - PAD, this.x(r.startMs + r.duration * 1000));
    if (xb <= xa) return;
    g.fillStyle = COL.band;
    g.fillRect(xa, y + 6, xb - xa, LANE_H - 12);
    if (r.index) {
      // bucket detections per pixel column, three rows: person / vehicle / other
      const cols = Math.ceil(xb - xa) + 1;
      const buckets = { person: new Uint16Array(cols), vehicle: new Uint16Array(cols), other: new Uint16Array(cols) };
      const ix = r.index, n = ix.t.length;
      for (let i = 0; i < n; i++) {
        const px = Math.floor(this.x(r.startMs + ix.t[i] * 1000) - xa);
        if (px < 0 || px >= cols) continue;
        buckets[kind(ix.cls[i])][px]++;
      }
      const rows = [["person", y + 9], ["vehicle", y + 17], ["other", y + 25]];
      for (const [k, yy] of rows) {
        const b = buckets[k];
        g.fillStyle = COL[k];
        for (let px = 0; px < cols; px++) if (b[px]) { g.globalAlpha = Math.min(1, 0.25 + b[px] * 0.12); g.fillRect(xa + px, yy, 1, 6); }
      }
      g.globalAlpha = 1;
    } else if (r.progress != null) {
      g.fillStyle = COL.busy;
      g.fillRect(xa, y + 6, (xb - xa) * r.progress, LANE_H - 12);
    }
    // search hits
    for (const h of this.hits) {
      if (h.recId !== r.id) continue;
      const a = this.x(r.startMs + h.t0 * 1000), b = this.x(r.startMs + h.t1 * 1000);
      if (b < LABEL_W || a > W) continue;
      const focus = this.focusHit === h;
      g.fillStyle = COL.hit; g.globalAlpha = focus ? 1 : 0.75;
      g.fillRect(Math.max(LABEL_W, a), y + LANE_H - 11, Math.max(2, b - a), focus ? 6 : 4);
      g.globalAlpha = 1;
    }
  }

  _hit(ev) {
    const rect = this.c.getBoundingClientRect();
    const k = rect.width ? this.c.offsetWidth / rect.width : 1;       // the page may be zoomed (boot.js)
    const x = (ev.clientX - rect.left) * k, y = (ev.clientY - rect.top) * k;
    const lane = Math.floor((y - AXIS_H) / LANE_H);
    return { x, lane: lane >= 0 && lane < this.recs.length ? this.recs[lane] : null };
  }

  _bind() {
    let drag = null, moved = false;
    this.c.addEventListener("pointerdown", e => { drag = { x: e.clientX, view: this.view && [...this.view] }; moved = false; this.c.setPointerCapture(e.pointerId); });
    this.c.addEventListener("pointermove", e => {
      if (!drag || !drag.view) return;
      const dx = e.clientX - drag.x;
      if (Math.abs(dx) > 3) moved = true;
      if (!moved) return;
      const w = this.c.clientWidth - LABEL_W - PAD, span = drag.view[1] - drag.view[0];
      const shift = (-dx / (globalThis.WWZoom?.() ?? 1) / w) * span;
      this.view = [drag.view[0] + shift, drag.view[1] + shift];
      this.draw();
    });
    this.c.addEventListener("pointerup", e => {
      if (drag && !moved && this.view) {
        const { x, lane } = this._hit(e);
        if (lane && x >= LABEL_W && lane.duration) {
          const t = (this.ms(x) - lane.startMs) / 1000;
          this.onSeek(lane, Math.max(0, Math.min(lane.duration, t)));
        } else if (lane) this.onSeek(lane, null);
      }
      drag = null;
    });
    this.c.addEventListener("wheel", e => {
      if (!this.view) return;
      e.preventDefault();
      const rect = this.c.getBoundingClientRect();
      const at = this.ms((e.clientX - rect.left) * (rect.width ? this.c.offsetWidth / rect.width : 1));
      const k = Math.exp(e.deltaY * 0.0015);
      const span = Math.max(2000, (this.view[1] - this.view[0]) * k);
      const f = (at - this.view[0]) / (this.view[1] - this.view[0]);
      this.view = [at - f * span, at + (1 - f) * span];
      this.draw();
    }, { passive: false });
    this.c.addEventListener("dblclick", () => { if (this.full) { this.view = [...this.full]; this.draw(); } });
  }

  rangeText() {
    if (!this.full) return "-";
    const f = ms => new Date(ms).toLocaleTimeString([], { hour12: false });
    return `${f(this.view[0])} – ${f(this.view[1])}`;
  }
}
