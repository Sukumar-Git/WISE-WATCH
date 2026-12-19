// Small IoU + motion tracker. Gives each object a steady ID across sampled frames,
// which is what dwell time ("in the zone for more than 10 s") needs.
import { iou } from "./yolo.js";

export class Tracker {
  constructor({ maxGap = 2.5, minScore = 0.2 } = {}) {
    this.maxGap = maxGap; this.minScore = minScore;
    this.tracks = []; this.nextId = 1;
  }

  // dets: [{cls, conf, x, y, w, h}] (normalised). Adds d.track to each detection.
  update(t, dets) {
    this.tracks = this.tracks.filter(tr => t - tr.t <= this.maxGap);
    const pairs = [];
    for (let i = 0; i < dets.length; i++) {
      const d = dets[i];
      for (let j = 0; j < this.tracks.length; j++) {
        const tr = this.tracks[j];
        if (tr.cls !== d.cls) continue;
        const dt = t - tr.t;
        const pred = { x: tr.box.x + tr.vx * dt, y: tr.box.y + tr.vy * dt, w: tr.box.w, h: tr.box.h };
        const o = iou(pred, d);
        const pcx = pred.x + pred.w / 2, pcy = pred.y + pred.h / 2;
        const dcx = d.x + d.w / 2, dcy = d.y + d.h / 2;
        const dist = Math.hypot(pcx - dcx, pcy - dcy);
        const scale = Math.max(0.02, Math.hypot(pred.w, pred.h));
        const near = Math.max(0, 1 - dist / (1.2 * scale));
        const sizeRatio = Math.min(d.w * d.h, pred.w * pred.h) / Math.max(d.w * d.h, pred.w * pred.h, 1e-9);
        const score = o + 0.5 * near * Math.sqrt(sizeRatio);
        if (score >= this.minScore) pairs.push([score, i, j]);
      }
    }
    pairs.sort((a, b) => b[0] - a[0]);
    const usedD = new Set(), usedT = new Set();
    for (const [, i, j] of pairs) {
      if (usedD.has(i) || usedT.has(j)) continue;
      usedD.add(i); usedT.add(j);
      const tr = this.tracks[j], d = dets[i], dt = Math.max(1e-3, t - tr.t);
      const vx = ((d.x + d.w / 2) - (tr.box.x + tr.box.w / 2)) / dt;
      const vy = ((d.y + d.h / 2) - (tr.box.y + tr.box.h / 2)) / dt;
      tr.vx = 0.6 * vx + 0.4 * tr.vx; tr.vy = 0.6 * vy + 0.4 * tr.vy;
      tr.box = { x: d.x, y: d.y, w: d.w, h: d.h }; tr.t = t;
      d.track = tr.id;
    }
    for (let i = 0; i < dets.length; i++) {
      if (usedD.has(i)) continue;
      const d = dets[i];
      const tr = { id: this.nextId++, cls: d.cls, t, box: { x: d.x, y: d.y, w: d.w, h: d.h }, vx: 0, vy: 0 };
      this.tracks.push(tr); d.track = tr.id;
    }
    return dets;
  }
}
