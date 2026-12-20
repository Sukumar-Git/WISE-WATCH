// R1 logic: YOLO decoding, tracking, and event search (class, time range, zone, dwell).
import test from "node:test";
import assert from "node:assert/strict";
import { letterbox, rgbaToTensor, decode, iou } from "../../static/r1/yolo.js";
import { Tracker } from "../../static/r1/tracker.js";
import { prepare, search, inPolygon, parseClock, rowsAt, toColumns } from "../../static/r1/search.js";

const box = (x, y, extra = {}) => ({ cls: 0, conf: 0.9, x, y, w: 0.1, h: 0.2, ...extra });
const LEFT = [[0, 0], [0.5, 0], [0.5, 1], [0, 1]];
const NINE = new Date(2026, 11, 19, 9, 0, 0).getTime();

// one object seen every half second from t0 to t1
function walk(track, cls, t0, t1, x) {
  const rows = [];
  for (let t = t0; t <= t1; t += 0.5) rows.push({ t, track, cls, conf: 0.8, x, y: 0.4, w: 0.1, h: 0.2 });
  return rows;
}
function rec(id, rows, extra = {}) {
  const index = toColumns(rows);
  return { id, name: id, startMs: NINE, index, prep: prepare(index), zone: LEFT, ...extra };
}

test("letterbox keeps the shape of the picture and centres it", () => {
  const lb = letterbox(1280, 720, 640);
  assert.deepEqual([lb.nw, lb.nh, lb.px, lb.py], [640, 360, 0, 140]);
});

test("rgbaToTensor splits the colours into planes of 0..1", () => {
  const t = rgbaToTensor(new Uint8ClampedArray([255, 0, 51, 255, 0, 255, 0, 255, 0, 0, 0, 255, 255, 255, 255, 255]), 2);
  assert.equal(t.length, 12);
  assert.deepEqual([t[0], t[4], t[3]], [1, 0, 1]);
  assert.ok(Math.abs(t[8] - 0.2) < 1e-6);
});

test("decode maps boxes back to the frame, drops weak ones and removes doubles", () => {
  const anchors = 3, out = new Float32Array(84 * anchors);
  const put = (a, cx, cy, w, h, cls, score) => {
    [cx, cy, w, h].forEach((v, i) => { out[i * anchors + a] = v; });
    out[(4 + cls) * anchors + a] = score;
  };
  put(0, 320, 320, 100, 100, 0, 0.9);
  put(1, 322, 321, 100, 100, 0, 0.6);   // the same person again
  put(2, 100, 320, 50, 50, 2, 0.1);     // too weak
  const got = decode(out, anchors, letterbox(1280, 720), 1280, 720);
  assert.equal(got.length, 1);
  assert.equal(got[0].cls, 0);
  assert.ok(Math.abs(got[0].x + got[0].w / 2 - 0.5) < 0.01 && Math.abs(got[0].y + got[0].h / 2 - 0.5) < 0.01);
});

test("iou is 1 for the same box and 0 for boxes apart", () => {
  assert.ok(iou(box(0, 0), box(0, 0)) > 0.99);
  assert.equal(iou(box(0, 0), box(0.5, 0.5)), 0);
});

test("the tracker keeps one ID for a moving person and gives a car its own", () => {
  const tr = new Tracker(), ids = new Set();
  for (let k = 0; k < 10; k++) {
    const [p, c] = tr.update(k * 0.25, [box(0.1 + k * 0.02, 0.4), box(0.1 + k * 0.02, 0.4, { cls: 2 })]);
    ids.add(p.track);
    assert.notEqual(p.track, c.track);
  }
  assert.equal(ids.size, 1);
});

test("the tracker forgets someone who was gone too long", () => {
  const tr = new Tracker({ maxGap: 2 });
  const a = tr.update(0, [box(0.1, 0.4)])[0].track;
  assert.notEqual(tr.update(10, [box(0.1, 0.4)])[0].track, a);
});

test("'person in zone for more than 10 s' across two videos", () => {
  const a = rec("a", [...walk(1, 0, 0, 15, 0.1), ...walk(2, 0, 0, 4, 0.1), ...walk(3, 0, 0, 20, 0.8)]);
  const b = rec("b", [...walk(1, 0, 5, 17, 0.2), ...walk(2, 2, 0, 20, 0.1)]);
  const hits = search([a, b], { classes: new Set([0]), useZone: true, minDwell: 10 });
  assert.deepEqual(hits.map(h => [h.recId, h.track]), [["a", 1], ["b", 1]]);
  assert.equal(hits[0].dwell, 15);
});

test("a zone search skips a video without a zone", () => {
  assert.equal(search([rec("a", walk(1, 0, 0, 5, 0.1), { zone: null })], { useZone: true }).length, 0);
});

test("the time range cuts results to the clock window", () => {
  const hits = search([rec("a", walk(1, 0, 0, 60, 0.1))], { fromSec: parseClock("09:00:10"), toSec: parseClock("09:00:20") });
  assert.deepEqual([hits[0].t0, hits[0].t1], [10, 20]);
  assert.equal(search([rec("a", walk(1, 0, 0, 60, 0.1))], { fromSec: parseClock("10:00"), toSec: parseClock("11:00") }).length, 0);
});

test("a long gap makes two separate visits", () => {
  assert.equal(search([rec("a", [...walk(1, 0, 0, 3, 0.1), ...walk(1, 0, 20, 23, 0.1)])], {}).length, 2);
});

test("search over an hour of detections takes well under 2 seconds", () => {
  const rows = [];
  for (let i = 0; i < 300; i++) rows.push(...walk(i, i % 3, i * 10, i * 10 + 60, (i % 9) / 10));
  const r = [rec("a", rows), rec("b", rows), rec("c", rows)];
  const t = performance.now();
  assert.ok(search(r, { classes: new Set([0]), useZone: true, minDwell: 10 }).length > 0);
  assert.ok(performance.now() - t < 2000);
});

test("helpers: polygon, clock and the detections at one moment", () => {
  assert.ok(inPolygon(0.2, 0.5, LEFT) && !inPolygon(0.7, 0.5, LEFT));
  assert.equal(parseClock("01:02:03"), 3723);
  assert.equal(parseClock(""), null);
  assert.equal(parseClock("x:y"), null);
  const ix = toColumns([...walk(1, 0, 0, 5, 0.1), ...walk(2, 0, 2, 5, 0.3)]);
  assert.equal(rowsAt(ix, 3.1, 0.3).length, 2);
  assert.equal(rowsAt(ix, 99, 0.3).length, 0);
});
