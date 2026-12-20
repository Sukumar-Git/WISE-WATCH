// R3 logic: zone alerts, clip hashes, the evidence file and the PDF report.
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { ZoneWatcher, footPoint } from "../../static/r3/zonewatch.js";
import { sha256, shortHash, stamp, fileStamp, buildManifest, buildReport } from "../../static/r3/evidence.js";

const RIGHT = [[0.5, 0], [1, 0], [1, 1], [0.5, 1]];
const rule = (o = {}) => ({ id: "r", name: "Gate", classes: new Set([0]), trigger: "enter", dwell: 0, cooldown: 5, minConf: 0.4, ...o });
const person = (x, o = {}) => ({ cls: 0, track: 1, conf: 0.8, x, y: 0.3, w: 0.1, h: 0.3, ...o });

test("one alert when a person walks into the zone, none before and none while they stay", () => {
  const w = new ZoneWatcher(rule(), RIGHT), fired = [];
  [0.1, 0.3, 0.48, 0.6, 0.7, 0.7].forEach((x, i) => fired.push(...w.update(i, [person(x)]).map(a => a.t)));
  assert.deepEqual(fired, [2]);
  assert.equal(w.insideCount(), 1);
});

test("the cooldown stops a second alert for someone stepping in and out", () => {
  const w = new ZoneWatcher(rule(), RIGHT);
  assert.equal(w.update(0, [person(0.7)]).length, 1);
  w.update(1, [person(0.1)]);
  assert.equal(w.update(2, [person(0.7)]).length, 0);
  w.update(8, [person(0.1)]);
  assert.equal(w.update(9, [person(0.7)]).length, 1);
});

test("a person whose ID changed does not alert twice, another person does", () => {
  const w = new ZoneWatcher(rule(), RIGHT);
  w.update(0, [person(0.7)]);
  assert.equal(w.update(1, [person(0.71, { track: 2 })]).length, 0);
  assert.equal(w.update(1.5, [person(0.52, { track: 3 })]).length, 1);
});

test("a 'stays N seconds' rule waits that long", () => {
  const w = new ZoneWatcher(rule({ trigger: "dwell", dwell: 3 }), RIGHT), at = [];
  for (let t = 0; t <= 6; t++) if (w.update(t, [person(0.7)]).length) at.push(t);
  assert.deepEqual(at, [3]);
});

test("other objects, unsure detections and untracked boxes are ignored", () => {
  const w = new ZoneWatcher(rule(), RIGHT);
  assert.equal(w.update(0, [person(0.7, { cls: 2 }), person(0.7, { conf: 0.2 }), person(0.7, { track: null })]).length, 0);
});

test("tracks that left long ago are forgotten", () => {
  const w = new ZoneWatcher(rule(), RIGHT);
  w.update(0, [person(0.7)]);
  w.update(60, []);
  assert.equal(w.state.size, 0);
});

test("the foot point is the bottom of the box, or its middle when the feet are out of view", () => {
  assert.equal(footPoint({ x: 0, y: 0.2, w: 0.2, h: 0.4 })[1].toFixed(2), "0.60");
  assert.equal(footPoint({ x: 0, y: 0.4, w: 0.2, h: 0.6 })[1].toFixed(2), "0.70");
});

test("SHA-256 matches the published value and changes when one byte changes", async () => {
  const abc = new TextEncoder().encode("abc");
  assert.equal(await sha256(abc), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
  assert.equal(await sha256(new Blob([abc])), await sha256(abc));
  assert.notEqual(await sha256(new TextEncoder().encode("abd")), await sha256(abc));
  assert.equal(shortHash(null), "-");
});

const JPEG = Buffer.from("/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AVN//2Q==", "base64");
const incident = {
  id: 1, wallMs: 1766100000123, clsName: "person", track: 4, conf: 0.8768, ruleName: "Gate", trigger: "enter", stayed: 0,
  frames: [{ label: "Alert", wallMs: 1766100000123, bytes: new Uint8Array(JPEG), w: 320, h: 180, sha256: "f".repeat(64) }],
  clip: { name: "clip.webm", blob: new Blob(["video"], { type: "video/webm" }), sha256: "a".repeat(64), seconds: 8 },
};

test("the evidence file lists every alert with its clip and frame hashes", () => {
  const m = buildManifest({ source: "Webcam", zone: RIGHT, rules: [], incidents: [incident, { ...incident, id: 2, clip: null }] });
  assert.equal(m.hashAlgorithm, "SHA-256");
  assert.equal(m.incidents[0].clip.sha256, "a".repeat(64));
  assert.equal(m.incidents[0].confidence, 0.877);
  assert.equal(m.incidents[1].clip, null);
});

test("the incident report is a real PDF with a page for the alert", async () => {
  globalThis.jspdf = createRequire(import.meta.url)("../../static/vendor/jspdf/jspdf.umd.min.js");
  const { blob, name } = await buildReport({ incidents: [incident], source: "Webcam", zoneText: "4 points" });
  const text = Buffer.from(await blob.arrayBuffer()).toString("latin1");
  assert.ok(text.startsWith("%PDF-"));
  assert.ok((text.match(/\/Type \/Page\b(?!s)/g) || []).length >= 2);
  assert.match(name, /\.pdf$/);
});

test("time stamps go down to the millisecond", () => {
  assert.match(stamp(1766100000123), /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.123$/);
  assert.match(fileStamp(1766100000123), /^\d{14}_123$/);
});
