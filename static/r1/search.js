// Event search over saved detection indexes. Pure functions: no DOM, so it runs in tests too.
//
// An index stores detections column by column (all arrays have one entry per detection, sorted by time):
//   t (seconds into the video), cls, track, conf, x, y, w, h (box, 0..1 of the frame)
// prepare() groups them by track once, so each search is a quick pass over tracks.

export function prepare(index) {
  const tracks = new Map();
  const n = index.t.length;
  for (let i = 0; i < n; i++) {
    const id = index.track[i];
    let tr = tracks.get(id);
    if (!tr) { tr = { id, cls: index.cls[i], rows: [] }; tracks.set(id, tr); }
    tr.rows.push(i);
  }
  const list = [...tracks.values()];
  for (const tr of list) {
    tr.t0 = index.t[tr.rows[0]];
    tr.t1 = index.t[tr.rows[tr.rows.length - 1]];
  }
  return { tracks: list, byClass: groupBy(list, tr => tr.cls) };
}

function groupBy(arr, fn) {
  const m = new Map();
  for (const a of arr) { const k = fn(a); if (!m.has(k)) m.set(k, []); m.get(k).push(a); }
  return m;
}

// Ray casting. poly: [[x,y],...] in 0..1.
export function inPolygon(px, py, poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if ((yi > py) !== (yj > py) && px < ((xj - xi) * (py - yi)) / (yj - yi + 1e-12) + xi) inside = !inside;
  }
  return inside;
}

// Seconds since local midnight ("HH:MM" or "HH:MM:SS") -> number, or null.
export function parseClock(s) {
  if (!s) return null;
  const [h, m, sec] = s.split(":").map(Number);
  if ([h, m].some(Number.isNaN)) return null;
  return h * 3600 + m * 60 + (sec || 0);
}

function dayStart(ms) { const d = new Date(ms); d.setHours(0, 0, 0, 0); return d.getTime(); }

// Clip a [t0,t1] interval (video seconds) to the clock window for this recording.
function clipToWindow(rec, t0, t1, q) {
  if (q.fromSec == null && q.toSec == null) return [t0, t1];
  const base = dayStart(rec.startMs);
  let from = q.fromSec == null ? -Infinity : base + q.fromSec * 1000;
  let to = q.toSec == null ? Infinity : base + q.toSec * 1000;
  if (q.fromSec != null && q.toSec != null && q.toSec <= q.fromSec) to += 86400000; // window crosses midnight
  const a = Math.max(rec.startMs + t0 * 1000, from), b = Math.min(rec.startMs + t1 * 1000, to);
  if (b < a) return null;
  return [(a - rec.startMs) / 1000, (b - rec.startMs) / 1000];
}

/**
 * recs: [{ id, name, startMs, index, prep, zone }]  (zone: [[x,y],...] or null)
 * q: { classes: Set<number>|null, fromSec, toSec, useZone, minDwell, gap }
 * Returns hits sorted by clock time: { recId, track, cls, t0, t1, dwell, conf, row }
 */
export function search(recs, q) {
  const gap = q.gap ?? 1.5;
  const minDwell = q.minDwell || 0;
  const hits = [];
  for (const rec of recs) {
    if (!rec.index || !rec.prep) continue;
    const zone = q.useZone ? rec.zone : null;
    if (q.useZone && !(zone && zone.length >= 3)) continue; // zone search needs a zone on this video
    const ix = rec.index;
    const pool = q.classes ? [...q.classes].flatMap(c => rec.prep.byClass.get(c) || []) : rec.prep.tracks;
    for (const tr of pool) {
      if (!zone && tr.t1 - tr.t0 < minDwell) continue; // quick reject
      let runStart = -1, last = -1, best = 0, bestRow = -1;
      const flush = () => {
        if (runStart < 0) return;
        const span = clipToWindow(rec, ix.t[runStart], ix.t[last], q);
        if (span && span[1] - span[0] >= minDwell) {
          hits.push({ recId: rec.id, track: tr.id, cls: tr.cls, t0: span[0], t1: span[1],
            dwell: span[1] - span[0], conf: best, row: bestRow });
        }
        runStart = -1; best = 0;
      };
      for (const i of tr.rows) {
        let ok = true;
        if (zone) {
          const fx = ix.x[i] + ix.w[i] / 2, fy = ix.y[i] + ix.h[i]; // feet point (bottom centre)
          ok = inPolygon(fx, fy, zone);
        }
        if (!ok) { flush(); continue; }
        if (runStart >= 0 && ix.t[i] - ix.t[last] > gap) flush();
        if (runStart < 0) runStart = i;
        last = i;
        if (ix.conf[i] > best) { best = ix.conf[i]; bestRow = i; }
      }
      flush();
    }
  }
  const byId = new Map(recs.map(r => [r.id, r]));
  hits.sort((a, b) => (byId.get(a.recId).startMs + a.t0 * 1000) - (byId.get(b.recId).startMs + b.t0 * 1000));
  return hits;
}

// Detections near time t (for drawing boxes on the player). Binary search on the sorted t column.
export function rowsAt(index, t, win) {
  const arr = index.t; let lo = 0, hi = arr.length;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (arr[mid] < t - win) lo = mid + 1; else hi = mid; }
  const out = [];
  let bestT = null;
  for (let i = lo; i < arr.length && arr[i] <= t + win; i++) {
    if (bestT == null || Math.abs(arr[i] - t) < Math.abs(bestT - t)) bestT = arr[i];
  }
  if (bestT == null) return out;
  for (let i = lo; i < arr.length && arr[i] <= t + win; i++) if (arr[i] === bestT) out.push(i);
  return out;
}

// Turn a list of per-frame detections into the column layout used everywhere.
export function toColumns(rows) {
  rows.sort((a, b) => a.t - b.t);
  const n = rows.length;
  const col = {
    t: new Float32Array(n), cls: new Uint8Array(n), track: new Uint32Array(n), conf: new Float32Array(n),
    x: new Float32Array(n), y: new Float32Array(n), w: new Float32Array(n), h: new Float32Array(n),
  };
  rows.forEach((r, i) => {
    col.t[i] = r.t; col.cls[i] = r.cls; col.track[i] = r.track; col.conf[i] = r.conf;
    col.x[i] = r.x; col.y[i] = r.y; col.w[i] = r.w; col.h[i] = r.h;
  });
  return col;
}
