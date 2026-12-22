// WiseWatch R1 (Timeline view): multi-video timeline and event search.
// Detection runs in this browser (YOLO11n, ONNX Runtime Web). Indexes are saved in IndexedDB and also on
// this computer's WiseWatch server, so re-opening a video needs no re-indexing.
import { COCO } from "./yolo.js";
import { loadDetector, detectorBackend, MODEL_ID } from "./detector.js";
import { buildIndex } from "./indexer.js";
import { prepare, search, parseClock, rowsAt } from "./search.js";
import * as store from "./store.js";
import { Timeline } from "./timeline.js";
import { exportClip, download } from "./exporter.js";

const $ = s => document.querySelector(s);
const el = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k != null) e.append(k.nodeType ? k : document.createTextNode(k));
  return e;
};

const tr = (s, v) => window.I18N.t(s, v);
const objName = name => { const cap = name.charAt(0).toUpperCase() + name.slice(1), x = window.I18N.tc("object", cap); return x === cap ? name : x; };
const CLASS_CHOICES = ["person", "car", "motorcycle", "bicycle", "truck", "bus", "backpack", "handbag", "suitcase", "dog"];
const SAMPLES = ["courtyard.mp4", "courtyard_3x_speed_running_test.mp4", "main_gate.mp4"];
// The two courtyard samples come from the same camera, so they share the "walkway" zone
// (the same shape the Python server uses in server/config.yaml).
const SAMPLE_ZONES = {
  "courtyard.mp4": [[0, 0.30], [0.62, 0.22], [1, 0.16], [1, 0.86], [0.55, 0.52], [0, 0.44]],
  "courtyard_3x_speed_running_test.mp4": [[0, 0.30], [0.62, 0.22], [1, 0.16], [1, 0.86], [0.55, 0.52], [0, 0.44]],
};
const recs = [];           // { id, key, name, file, url, startMs, duration, index, prep, zone, status, progress }
let selected = null, hits = [], drawing = null, focusHit = null;
const player = $("#r1Player"), overlay = $("#r1Overlay"), octx = overlay.getContext("2d");

const timeline = new Timeline($("#r1Timeline"), {
  onSeek: (rec, t) => { select(rec); if (t != null) seekTo(rec, t); },
});

// ---------- small UI helpers ----------
function toast(msg, ms = 3200) {
  if (window.WW) window.WW.toast(tr("Timeline"), msg, { ms, error: ms > 5000 });
}
const pad = n => String(n).padStart(2, "0");
const clock = ms => { const d = new Date(ms); return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; };
const secs = s => s >= 60 ? tr("{m} min {s} s", { m: Math.floor(s / 60), s: Math.round(s % 60) }) : tr("{n} s", { n: s.toFixed(1) });
function localInput(ms) { const d = new Date(ms); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; }
function defaultStart() { const d = new Date(); d.setHours(9, 0, 0, 0); return d.getTime(); }
const settingsKey = () => `${MODEL_ID}|${$("#r1Fps").value}`;

async function refreshStoreChip() {
  let local = 0, server = 0;
  try { local = await store.countIndexes(); } catch { /* private mode */ }
  try { server = (await (await fetch("/api/r1/index")).json()).indexes.length; } catch { /* offline */ }
  $("#r1Store .pill-text").textContent = tr("Saved indexes: {local} here, {server} on server", { local, server });
}
function setModelChip(text, cls) { const c = $("#r1Model"); c.querySelector(".pill-text").textContent = text; c.className = `pill ${cls === "ok" ? "ok" : cls === "busy" ? "warn" : ""}`; }

// ---------- server copy of each index (SQLite on this computer) ----------
const COLS = { t: Float32Array, cls: Uint8Array, track: Uint32Array, conf: Float32Array, x: Float32Array, y: Float32Array, w: Float32Array, h: Float32Array };
async function serverGet(key) {
  try {
    const r = await fetch(`/api/r1/index/${key}`);
    if (!r.ok) return null;
    const j = await r.json();
    for (const [k, T] of Object.entries(COLS)) j[k] = T.from(j[k]);
    return j;
  } catch { return null; }
}
async function serverPut(idx) {
  const plain = { ...idx };
  for (const k of Object.keys(COLS)) plain[k] = Array.from(idx[k], v => Math.round(v * 1e4) / 1e4);
  try { await fetch(`/api/r1/index/${idx.key}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(plain) }); } catch { /* offline */ }
}

// ---------- class chips ----------
for (const name of CLASS_CHOICES) {
  const id = COCO.indexOf(name);
  $("#r1Classes").append(el("label", {}, el("input", { type: "checkbox", value: id, checked: name === "person" }), el("span", {}, objName(name))));
}

// ---------- recordings list ----------
function statusText(r) {
  switch (r.status) {
    case "queued": return tr("Waiting to index");
    case "indexing": return tr("Indexing {pct}%", { pct: Math.round((r.progress || 0) * 100) });
    case "reused": return tr("Loaded saved index");
    case "indexed": return tr("Indexed");
    case "error": return tr("Could not read");
    default: return "";
  }
}
function renderRecs() {
  const ul = $("#r1Recs"); ul.textContent = "";
  for (const r of recs) {
    r.statusText = statusText(r);
    const tagCls = r.status === "reused" ? "reuse" : r.status === "indexed" ? "ok" : r.status === "indexing" ? "busy" : "";
    const meta = [];
    if (r.duration) meta.push(secs(r.duration));
    if (r.index) meta.push(tr("{n} detections, {tracks} tracks", { n: window.I18N.num(r.index.t.length), tracks: r.prep.tracks.length }));
    if (r.index?.indexMs && r.status === "indexed") meta.push(tr("indexed in {n} s", { n: (r.index.indexMs / 1000).toFixed(1) }));
    if (!r.url) meta.push(tr("add the file again to play it"));
    if (r.zone) meta.push(tr("zone set"));
    const start = el("input", { type: "datetime-local", step: 1, value: localInput(r.startMs),
      onchange: e => { const v = new Date(e.target.value).getTime(); if (!Number.isNaN(v)) { r.startMs = v; changed(); } },
      onclick: e => e.stopPropagation() });
    ul.append(el("li", { class: `r1-rec ${r === selected ? "sel" : ""}`, onclick: () => select(r) },
      el("div", { class: "r1-rec-top" }, el("span", { class: "r1-rec-name", title: r.name }, r.name), el("span", { class: `r1-tag ${tagCls}` }, r.statusText)),
      el("div", { class: "r1-rec-meta" }, meta.join(" · ")),
      el("label", { class: "r1-rec-start" }, tr("Starts at"), start),
      r.status === "indexing" || r.status === "queued" ? el("div", { class: "r1-bar" }, el("i", { style: `width:${(r.progress || 0) * 100}%` })) : null));
  }
}
function changed() { renderRecs(); timeline.setRecs(recs); $("#r1Range").textContent = timeline.rangeText(); saveState(); }

async function saveState() {
  try {
    await store.putState({ recs: recs.filter(r => r.key).map(r => ({ key: r.key, name: r.name, startMs: r.startMs, zone: r.zone, hasCopy: !!r.hasCopy })) });
  } catch { /* storage may be blocked */ }
}

// ---------- adding videos ----------
async function addFiles(files) {
  const list = [...files].filter(f => f.type.startsWith("video/") || /\.(mp4|webm|mov|mkv|m4v)$/i.test(f.name));
  if (!list.length) { toast(tr("Those files are not videos.")); return; }
  for (const file of list) {
    const key = await store.fingerprint(file, settingsKey());
    let r = recs.find(x => x.key === key);
    if (r) { // same file again: attach it so it can play
      if (!r.url) { r.file = file; r.url = URL.createObjectURL(file); toast(`${file.name}: attached to its saved index.`); }
      continue;
    }
    r = { id: key, key, name: file.name, file, url: URL.createObjectURL(file), startMs: defaultStart(), status: "queued", zone: null };
    recs.push(r);
    let saved = await store.getIndex(key).catch(() => null);
    if (!saved) { saved = await serverGet(key); if (saved) store.putIndex(saved).catch(() => {}); }
    if (saved) { attachIndex(r, saved); r.status = "reused"; }
    if (!selected) select(r);
  }
  changed();
  runQueue();
}

function attachIndex(r, idx) {
  r.index = idx; r.prep = prepare(idx); r.duration = idx.duration; r.progress = 1;
}

let running = false;
async function runQueue() {
  if (running) return;
  running = true;
  try {
    for (;;) {
      const r = recs.find(x => x.status === "queued");
      if (!r) break;
      try {
        if (!detectorBackend()) {
          setModelChip(tr("Model: loading…"), "busy");
          const { backend } = await loadDetector(s => setModelChip(s, "busy"));
          setModelChip(tr("YOLO11n in browser · {name}", { name: backend === "webgpu" ? "WebGPU" : "WebAssembly" }), "ok");
        }
        r.status = "indexing"; r.progress = 0;
        const probe = document.createElement("video");
        probe.src = r.url; await new Promise(res => { probe.onloadedmetadata = res; probe.onerror = res; });
        r.duration = probe.duration || 0; changed();
        let last = 0;
        const idx = await buildIndex(r.url, {
          sampleFps: Number($("#r1Fps").value),
          onProgress: f => { r.progress = f; const now = performance.now(); if (now - last > 250) { last = now; renderRecs(); timeline.draw(); } },
        });
        const saved = { key: r.key, name: r.name, model: MODEL_ID, createdAt: Date.now(), ...idx };
        attachIndex(r, saved);
        r.status = "indexed";
        await store.putIndex(saved);
        await serverPut(saved);
        if ($("#r1Keep").checked && r.file && r.file.size < 500 * 1024 * 1024) {
          await store.putVideo({ key: r.key, name: r.name, blob: r.file, type: r.file.type }).then(() => { r.hasCopy = true; }).catch(() => {});
        }
        refreshStoreChip();
        toast(tr("{name}: indexed {frames} frames in {n} s and saved.", { name: r.name, frames: idx.frames, n: (idx.indexMs / 1000).toFixed(1) }));
      } catch (e) {
        console.error(e);
        r.status = "error";
        toast(`${r.name}: ${e.message || e}`, 6000);
        if (!detectorBackend()) setModelChip(tr("Model failed to load"), "");
      }
      changed();
      if (r === selected) drawOverlay();
    }
  } finally { running = false; }
}

// ---------- player + overlay ----------
function select(r) {
  if (!r) return;
  if (selected !== r) {
    selected = r;
    $("#r1Title").textContent = r.name;
    $("#r1Empty").hidden = !!r.url;
    if (r.url) { player.src = r.url; $("#r1Empty").textContent = ""; } else { player.removeAttribute("src"); player.load(); $("#r1Empty").textContent = "Add this video file again to play it. Its saved index is already loaded."; $("#r1Empty").hidden = false; }
  }
  timeline.setSelected(r.id);
  renderRecs();
  drawOverlay();
}

function seekTo(r, t) {
  if (!r.url) { toast(tr("Add this video file again to play it.")); return; }
  const go = () => { player.currentTime = t; player.pause(); };
  if (player.readyState >= 1) go(); else player.addEventListener("loadedmetadata", go, { once: true });
}

function contentRect() {
  const cw = overlay.clientWidth, ch = overlay.clientHeight;
  const vw = player.videoWidth || selected?.index?.width || 16, vh = player.videoHeight || selected?.index?.height || 9;
  const s = Math.min(cw / vw, ch / vh);
  return { x: (cw - vw * s) / 2, y: (ch - vh * s) / 2, w: vw * s, h: vh * s };
}

function drawOverlay() {
  const dpr = (window.devicePixelRatio || 1) * window.WWZoom();
  const cw = overlay.clientWidth, ch = overlay.clientHeight;
  if (overlay.width !== Math.round(cw * dpr)) { overlay.width = Math.round(cw * dpr); overlay.height = Math.round(ch * dpr); }
  octx.setTransform(dpr, 0, 0, dpr, 0, 0); octx.clearRect(0, 0, cw, ch);
  if (!selected) return;
  const R = contentRect();
  const t = player.currentTime || 0;
  if (selected.startMs != null) timeline.setPlayhead(selected.startMs + t * 1000);
  // zone
  const zone = drawing ? drawing : selected.zone;
  if (zone && zone.length) {
    octx.beginPath();
    zone.forEach(([x, y], i) => (i ? octx.lineTo : octx.moveTo).call(octx, R.x + x * R.w, R.y + y * R.h));
    if (!drawing) octx.closePath();
    octx.fillStyle = "rgba(21,86,232,.16)"; octx.strokeStyle = "#1556E8"; octx.lineWidth = 2;
    if (!drawing) octx.fill();
    octx.stroke();
    for (const [x, y] of zone) { octx.fillStyle = "#1556E8"; octx.fillRect(R.x + x * R.w - 3, R.y + y * R.h - 3, 6, 6); }
  }
  // boxes from the index at the current time
  if ($("#r1Boxes").checked && selected.index) {
    const ix = selected.index, win = 0.6 / (ix.sampleFps || 4);
    octx.font = "12px Inter, system-ui, sans-serif"; octx.textBaseline = "bottom";
    for (const i of rowsAt(ix, t, win)) {
      const isHit = focusHit && focusHit.recId === selected.id && focusHit.track === ix.track[i];
      const c = isHit ? "#DC2626" : "#1556E8";   // detection blue, search hit red (UI kit)
      const x = R.x + ix.x[i] * R.w, y = R.y + ix.y[i] * R.h, w = ix.w[i] * R.w, h = ix.h[i] * R.h;
      octx.strokeStyle = c; octx.lineWidth = isHit ? 3 : 1.5; octx.strokeRect(x, y, w, h);
      const label = `${COCO[ix.cls[i]]} #${ix.track[i]}`;
      const tw = octx.measureText(label).width + 8;
      octx.fillStyle = c; octx.fillRect(x, y - 16, tw, 16);
      octx.fillStyle = "#FFFFFF"; octx.fillText(label, x + 4, y - 2);
    }
  }
}
player.addEventListener("timeupdate", drawOverlay);
player.addEventListener("seeked", drawOverlay);
player.addEventListener("loadeddata", drawOverlay);
new ResizeObserver(drawOverlay).observe(overlay);
$("#r1Boxes").addEventListener("change", drawOverlay);
(function loop() { if (!player.paused) drawOverlay(); requestAnimationFrame(loop); })();

// ---------- zone drawing ----------
const stage = $("#r1Stage");
function startDrawing() {
  if (!selected) { toast(tr("Pick a recording first.")); return; }
  drawing = []; stage.classList.add("drawing"); $("#r1ZoneHint").hidden = false; $("#r1ZoneDraw").classList.add("active");
  player.pause(); drawOverlay();
}
function finishDrawing(keep) {
  if (!drawing) return;
  if (keep && drawing.length >= 3) { selected.zone = drawing; toast(tr("Zone saved for this recording.")); }
  else if (keep) toast("A zone needs at least 3 points.");
  drawing = null; stage.classList.remove("drawing"); $("#r1ZoneHint").hidden = true; $("#r1ZoneDraw").classList.remove("active");
  changed(); drawOverlay();
}
$("#r1ZoneDraw").addEventListener("click", () => (drawing ? finishDrawing(true) : startDrawing()));
overlay.addEventListener("click", e => {
  if (!drawing) return;
  const R = contentRect(), rect = overlay.getBoundingClientRect();
  const k = overlay.offsetWidth / rect.width;      // the page may be zoomed (boot.js)
  const x = ((e.clientX - rect.left) * k - R.x) / R.w, y = ((e.clientY - rect.top) * k - R.y) / R.h;
  if (x < 0 || y < 0 || x > 1 || y > 1) return;
  drawing.push([+x.toFixed(4), +y.toFixed(4)]); drawOverlay();
});
overlay.addEventListener("dblclick", e => { e.preventDefault(); if (drawing) { drawing.pop(); finishDrawing(true); } });
document.addEventListener("keydown", e => {
  if (!drawing) return;
  e.stopPropagation();
  if (e.key === "Enter") finishDrawing(true);
  if (e.key === "Escape") finishDrawing(false);
});
$("#r1ZoneClear").addEventListener("click", () => { if (selected) { selected.zone = null; changed(); drawOverlay(); } });
$("#r1ZoneAll").addEventListener("click", () => {
  if (!selected?.zone) { toast(tr("Draw a zone on this recording first.")); return; }
  for (const r of recs) r.zone = selected.zone.map(p => [...p]);
  changed(); toast(tr("Zone copied to all {n} recordings.", { n: recs.length }));
});

// ---------- search ----------
function readQuery() {
  const classes = new Set([...document.querySelectorAll("#r1Classes input:checked")].map(i => Number(i.value)));
  return {
    classes: classes.size ? classes : null,
    fromSec: parseClock($("#r1From").value), toSec: parseClock($("#r1To").value),
    minDwell: Number($("#r1Dwell").value) || 0, useZone: $("#r1UseZone").checked,
  };
}

function runSearch() {
  const ready = recs.filter(r => r.index);
  if (!ready.length) { toast(tr("Index at least one recording first.")); return; }
  const q = readQuery();
  if (q.useZone && !ready.some(r => r.zone)) { toast(tr("Draw a zone first, or untick “Only inside the drawn zone”.")); return; }
  const t0 = performance.now();
  hits = search(ready, q);
  const ms = performance.now() - t0;
  const videos = new Set(hits.map(h => h.recId)).size;
  $("#r1ResCount").textContent = hits.length ? tr("{events} in {videos}", { events: window.I18N.n("{n} event", "{n} events", hits.length), videos: window.I18N.n("{n} recording", "{n} recordings", videos) }) : tr("No matching events");
  $("#r1ResTime").textContent = tr("searched {n} recordings in {ms} ms", { n: ready.length, ms: ms < 1 ? ms.toFixed(2) : ms.toFixed(0) });
  focusHit = null;
  timeline.setHits(hits);
  renderResults();
}

function renderResults() {
  const ol = $("#r1Results"); ol.textContent = "";
  const byId = new Map(recs.map(r => [r.id, r]));
  hits.slice(0, 300).forEach((h, i) => {
    const r = byId.get(h.recId);
    const thumb = el("canvas", { width: 128, height: 80 });
    const li = el("li", { class: "r1-res", onclick: () => openHit(h, li) },
      thumb,
      el("div", { class: "r1-res-main" },
        el("div", { class: "r1-res-title" }, `${objName(COCO[h.cls])} #${h.track} · ${secs(h.dwell)}`),
        el("div", { class: "r1-res-sub" }, `${r.name} · ${clock(r.startMs + h.t0 * 1000)}–${clock(r.startMs + h.t1 * 1000)}`)),
      el("div", { class: "r1-res-act" },
        el("button", { class: "btn btn-sm", type: "button", title: tr("Download 20 s around this moment"),
          onclick: e => { e.stopPropagation(); exportHit(h, e.currentTarget); } }, tr("Export ±10 s"))));
    ol.append(li);
    if (i < 40) queueThumb(r, h, thumb);
  });
}

function openHit(h, li) {
  const r = recs.find(x => x.id === h.recId);
  document.querySelectorAll(".r1-res.sel").forEach(x => x.classList.remove("sel"));
  li?.classList.add("sel");
  focusHit = h; timeline.focus(h);
  select(r); seekTo(r, h.t0);
}

// thumbnails: one hidden video per recording, filled one at a time
const thumbVideos = new Map(); let thumbChain = Promise.resolve();
function queueThumb(r, h, canvas) {
  if (!r.url) return;
  thumbChain = thumbChain.then(async () => {
    let v = thumbVideos.get(r.id);
    if (!v) {
      v = document.createElement("video"); v.muted = true; v.preload = "auto"; v.src = r.url;
      await new Promise(res => { v.onloadeddata = res; v.onerror = res; });
      thumbVideos.set(r.id, v);
    }
    const t = r.index.t[h.row] ?? h.t0;
    await new Promise(res => { const done = () => res(); v.addEventListener("seeked", done, { once: true }); v.currentTime = t; setTimeout(done, 1500); });
    const g = canvas.getContext("2d"), ix = r.index, i = h.row;
    g.drawImage(v, 0, 0, canvas.width, canvas.height);
    if (i >= 0) { g.strokeStyle = "#DC2626"; g.lineWidth = 3; g.strokeRect(ix.x[i] * canvas.width, ix.y[i] * canvas.height, ix.w[i] * canvas.width, ix.h[i] * canvas.height); }
  }).catch(() => {});
}

async function exportHit(h, btn) {
  const r = recs.find(x => x.id === h.recId);
  if (!r.file && !r.url) { toast(tr("Add this video file again to export from it.")); return; }
  const start = Math.max(0, h.t0 - 10), end = Math.min(r.duration, h.t0 + 10);
  btn.disabled = true; const label = btn.textContent;
  try {
    const { blob, method } = await exportClip({ file: r.file, url: r.url, key: r.key, start, end, onStatus: s => { btn.textContent = tr("Working…"); toast(s); } });
    const ext = blob.type.includes("webm") ? "webm" : "mp4";
    const stamp = clock(r.startMs + h.t0 * 1000).replaceAll(":", "");
    download(blob, `wisewatch_${r.name.replace(/\.[^.]+$/, "")}_${stamp}_${COCO[h.cls]}-${h.track}.${ext}`);
    toast(tr("Clip saved ({s} s, {mb} MB, {method}).", { s: (end - start).toFixed(0), mb: (blob.size / 1e6).toFixed(1), method }));
  } catch (e) {
    console.error(e); toast(`Export failed: ${e.message || e}`, 6000);
  } finally { btn.disabled = false; btn.textContent = label; }
}

$("#r1Form").addEventListener("submit", e => { e.preventDefault(); runSearch(); });
$("#r1Preset").addEventListener("click", () => {
  document.querySelectorAll("#r1Classes input").forEach(i => { i.checked = Number(i.value) === 0; });
  $("#r1Dwell").value = 10; $("#r1UseZone").checked = true; $("#r1From").value = ""; $("#r1To").value = "";
  if (!recs.some(r => r.zone)) { toast(tr("Draw a zone on a recording first, then press this again.")); return; }
  runSearch();
});

// ---------- inputs ----------
$("#r1Files").addEventListener("change", e => { addFiles(e.target.files); e.target.value = ""; });
const panel = $("#panel-timeline");
["dragenter", "dragover"].forEach(t => panel.addEventListener(t, e => { e.preventDefault(); panel.classList.add("over"); }));
["dragleave", "drop"].forEach(t => panel.addEventListener(t, e => { e.preventDefault(); if (t === "drop" || e.target === panel) panel.classList.remove("over"); }));
panel.addEventListener("drop", e => { if (e.dataTransfer?.files?.length) addFiles(e.dataTransfer.files); });
$("#r1Samples").addEventListener("click", async e => {
  const btn = e.currentTarget; btn.disabled = true;
  try {
    const files = await Promise.all(SAMPLES.map(async p => {
      const res = await fetch(`/api/r1/samples/${p}`);
      if (!res.ok) throw new Error(`${p}: ${res.status}`);
      return new File([await res.blob()], p, { type: "video/mp4", lastModified: 0 });
    }));
    await addFiles(files);
    let zoned = 0;
    for (const r of recs) if (!r.zone && SAMPLE_ZONES[r.name]) { r.zone = SAMPLE_ZONES[r.name].map(p => [...p]); zoned++; }
    if (zoned) { changed(); drawOverlay(); toast(tr("Walkway zone set on {n} courtyard recordings. Try “Person in zone > 10 s”.", { n: zoned })); }
  } catch (err) { toast(tr("Could not load the samples: {why}", { why: err.message })); }
  finally { btn.disabled = false; }
});

// ---------- restore the last session (no re-indexing) ----------
(async function restore() {
  refreshStoreChip();
  let state;
  try { state = await store.getState(); } catch { return; }
  if (!state?.recs?.length) return;
  for (const s of state.recs) {
    const idx = await store.getIndex(s.key).catch(() => null);
    if (!idx) continue;
    const r = { id: s.key, key: s.key, name: s.name, startMs: s.startMs, zone: s.zone, status: "reused", hasCopy: s.hasCopy };
    attachIndex(r, idx);
    const copy = s.hasCopy ? await store.getVideo(s.key).catch(() => null) : null;
    if (copy?.blob) { r.file = new File([copy.blob], s.name, { type: copy.type || "video/mp4", lastModified: 0 }); r.url = URL.createObjectURL(r.file); }
    recs.push(r);
  }
  if (recs.length) { changed(); select(recs[0]); toast(tr("Restored {n} recordings from saved indexes. No re-indexing needed.", { n: recs.length })); }
})();

// called by the dashboard each time the Timeline view opens
export function show() { timeline.draw(); drawOverlay(); refreshStoreChip(); }
