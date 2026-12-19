// R3 rule engine. Pure functions, no DOM, so it runs in the browser and in Node tests.
// A rule says: "tell me when a <class> enters this zone" (trigger "enter"), or
// "when it has stayed in the zone for N seconds" (trigger "dwell").
import { inPolygon } from "../r1/search.js";

// The point that counts as "where the object stands": middle of the bottom edge (its feet / wheels).
// If the box touches the bottom of the picture (someone close to a webcam) the feet are out of view: use the middle.
export const footPoint = d => [d.x + d.w / 2, d.y + d.h > 0.95 ? d.y + d.h / 2 : d.y + d.h];

export class ZoneWatcher {
  /**
   * rule: { id, name, classes:Set<number>|null, trigger:"enter"|"dwell", dwell:seconds, cooldown:seconds, minConf:0..1 }
   * zone: [[x,y],...] normalised 0..1, at least 3 points.
   */
  constructor(rule, zone) {
    this.rule = rule; this.zone = zone;
    this.state = new Map();   // track id -> { inside, since, fired, lastSeen, lastFire }
    this.lastFireByTrack = new Map();
    this.recent = [];         // recent alerts: { t, cx, cy }, so a person whose ID changed does not alert twice
  }

  // t: seconds on the stream clock. dets: detections with .track. Returns the list of alerts raised now.
  update(t, dets) {
    const { rule, zone } = this, out = [], seen = new Set();
    for (const d of dets) {
      if (rule.classes && !rule.classes.has(d.cls)) continue;
      if (d.conf < (rule.minConf ?? 0)) continue;
      if (d.track == null) continue;
      seen.add(d.track);
      const [fx, fy] = footPoint(d);
      const inside = inPolygon(fx, fy, zone);
      let s = this.state.get(d.track);
      if (!s) { s = { inside: false, since: null, fired: false, lastSeen: t, entered: null }; this.state.set(d.track, s); }
      s.lastSeen = t;
      if (inside && !s.inside) { s.inside = true; s.since = t; s.fired = false; s.entered = t; }
      else if (!inside && s.inside) { s.inside = false; s.since = null; s.fired = false; }
      if (!s.inside || s.fired) continue;
      const stayed = t - s.since;
      const due = rule.trigger === "dwell" ? stayed >= (rule.dwell || 0) : true;
      if (!due) continue;
      const last = this.lastFireByTrack.get(d.track);
      if (last != null && t - last < (rule.cooldown ?? 0)) { s.fired = true; continue; }
      const cx = d.x + d.w / 2, cy = d.y + d.h / 2;
      this.recent = this.recent.filter(r => t - r.t < (rule.cooldown ?? 0));
      if (this.recent.some(r => Math.hypot(r.cx - cx, r.cy - cy) < 0.12)) { s.fired = true; continue; }
      this.recent.push({ t, cx, cy });
      s.fired = true;
      this.lastFireByTrack.set(d.track, t);
      out.push({ t, cls: d.cls, track: d.track, conf: d.conf, box: { x: d.x, y: d.y, w: d.w, h: d.h }, stayed, trigger: rule.trigger, ruleId: rule.id, ruleName: rule.name });
    }
    // forget tracks that vanished for a while, so the map stays small on a 24/7 stream
    for (const [id, s] of this.state) if (!seen.has(id) && t - s.lastSeen > 30) { this.state.delete(id); this.lastFireByTrack.delete(id); }
    return out;
  }

  insideCount() { let n = 0; for (const s of this.state.values()) if (s.inside) n++; return n; }
}
