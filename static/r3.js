// WiseWatch R3 (Alerts view): live webcam / RTSP-to-browser stream -> zone-entry alerts -> evidence.
// Detection, recording, hashing and the PDF all run in this browser. The page never uploads video.
import { COCO } from "/static/r1/yolo.js";
import { loadDetector, detectorBackend, detect } from "/static/r1/detector.js";
import { Tracker } from "/static/r1/tracker.js";
import { inPolygon } from "/static/r1/search.js";
import { ZoneWatcher } from "/static/r3/zonewatch.js";
import { openWebcam, openWhep, openUrl, openSample, listCameras, recordableStream } from "/static/r3/source.js";
import { sha256, shortHash, buildReport, buildManifest, stamp, fileStamp } from "/static/r3/evidence.js";
import { download } from "/static/r1/exporter.js";

const $ = s => document.querySelector(s);
// words on the screen come from the dashboard's language lists (static/i18n/te.js, hi.js); the PDF stays English
const I18 = window.I18N || { t: s => s, n: (a, b, c) => (c === 1 ? a : b).replace("{n}", c), tc: (c, s) => s };
const tr = (s, v) => I18.t(s, v);
const objName = name => { const x = I18.tc("object", name.charAt(0).toUpperCase() + name.slice(1)); return x === name.charAt(0).toUpperCase() + name.slice(1) ? name : x; };
const el = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k != null) e.append(k.nodeType ? k : document.createTextNode(k));
  return e;
};
const toast = (msg, ms = 3500) => window.WW?.toast(tr("Alerts"), msg, { ms, error: ms > 5000 });
const CLASS_CHOICES = ["person", "car", "motorcycle", "bicycle", "truck", "bus", "dog"];
const DEMO_SAMPLE = "courtyard.mp4";
const DEMO_ZONE = [[0, 0.30], [0.62, 0.22], [1, 0.16], [1, 0.86], [0.55, 0.52], [0, 0.44]];   // walkway, same as R1
const LS = "ww-r3";

// ---------------------------------------------------------------- state
const player = $("#r3Player"), overlay = $("#r3Overlay"), octx = overlay.getContext("2d"), stage = $("#r3Stage");
let src = null, running = false, loopId = 0;
let zone = null, drawing = null;
let tracker = null, watcher = null, t0 = 0, lastVT = 0;
let lastDets = [], insideNow = new Set();
const ring = [];                 // last few small frames, for the "before" picture
const incidents = [];
let nextId = 1, fpsEma = 0, clipRec = null, lastSourceLabel = "";

// ---------------------------------------------------------------- no-upload guard
// Counts every request this page makes while R3 runs, so the demo can show "video uploaded: 0 bytes".
const net = { since: Date.now(), requests: [], uploads: 0, uploadBytes: 0, videoBytes: 0, external: new Set() };
function bodySize(b) {
  if (b == null) return 0;
  if (typeof b === "string") return new Blob([b]).size;
  if (b instanceof Blob) return b.size;
  if (b instanceof ArrayBuffer || ArrayBuffer.isView(b)) return b.byteLength;
  if (b instanceof FormData) { let n = 0; for (const [, v] of b) n += v instanceof Blob ? v.size : String(v).length; return n; }
  return 0;
}
function isVideoBody(b, headers) {
  const ct = String(headers?.["Content-Type"] || headers?.["content-type"] || "");
  if (/^(video|audio)\//i.test(ct)) return true;
  if (b instanceof Blob && /^video\//i.test(b.type)) return true;
  if (b instanceof FormData) for (const [, v] of b) if (v instanceof Blob && /^video\//i.test(v.type)) return true;
  return false;
}
function logReq(method, url, size, video, note = "") {
  let u; try { u = new URL(url, location.href); } catch { u = { href: String(url), origin: "" }; }
  net.requests.push({ at: Date.now(), method, url: u.pathname || String(url), size, video, note });
  if (size > 0 && method !== "GET") { net.uploads++; net.uploadBytes += size; }
  if (video) net.videoBytes += size;
  if (u.origin && u.origin !== location.origin) net.external.add(u.origin);
  if (net.requests.length > 400) net.requests.shift();
  renderNet();
}
(function patchNetwork() {
  if (window.__wwR3Net) return; window.__wwR3Net = true;
  const f = window.fetch.bind(window);
  window.fetch = async (input, init = {}) => {
    const isReq = typeof input !== "string" && !(input instanceof URL);
    const url = isReq ? input.url : String(input);
    const method = (init.method || (isReq && input.method) || "GET").toUpperCase();
    const hdr = {}; new Headers(init.headers || (isReq ? input.headers : undefined)).forEach((v, k) => { hdr[k] = v; });
    let size = bodySize(init.body), body = init.body;
    if (body == null && isReq && !["GET", "HEAD"].includes(method)) { try { size = (await input.clone().blob()).size; } catch { /* streamed */ } }
    const sdp = /sdp/i.test(hdr["content-type"] || "");
    logReq(method, url, size, isVideoBody(body, hdr), sdp ? "WebRTC handshake (text), no video" : "");
    return f(input, init);
  };
  const open = XMLHttpRequest.prototype.open, send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, u, ...r) { this.__ww = [m, u]; return open.call(this, m, u, ...r); };
  XMLHttpRequest.prototype.send = function (b) { const [m, u] = this.__ww || ["GET", ""]; logReq(String(m).toUpperCase(), u, bodySize(b), isVideoBody(b)); return send.call(this, b); };
  if (navigator.sendBeacon) { const sb = navigator.sendBeacon.bind(navigator); navigator.sendBeacon = (u, d) => { logReq("BEACON", u, bodySize(d), isVideoBody(d)); return sb(u, d); }; }
})();
function resetNet() { net.since = Date.now(); net.requests.length = 0; net.uploads = 0; net.uploadBytes = 0; net.videoBytes = 0; net.external.clear(); renderNet(); }
function renderNet() {
  const box = $("#r3Net"); if (!box) return;
  const bad = net.videoBytes > 0;
  box.innerHTML = "";
  box.append(
    el("div", { class: `r3-net-big ${bad ? "bad" : "ok"}` }, bad ? tr("{mb} MB of video sent", { mb: (net.videoBytes / 1e6).toFixed(2) }) : tr("0 bytes of video uploaded")),
    el("div", { class: "muted" }, tr("Since {time}: {requests} requests, {uploads} with a body ({bytes} bytes, none of it video).", { time: stamp(net.since).slice(11, 19), requests: net.requests.length, uploads: net.uploads, bytes: net.uploadBytes }) + " " + (net.external.size ? tr("Other hosts: {hosts}", { hosts: [...net.external].join(", ") }) : tr("No other hosts contacted."))));
  const ul = el("ul", { class: "r3-net-list" });
  for (const r of net.requests.slice(-6).reverse()) ul.append(el("li", {}, `${r.method} ${r.url} · ${r.size} B${r.note ? " · " + r.note : ""}`));
  box.append(ul);
}

// ---------------------------------------------------------------- chips + persisted settings
for (const name of CLASS_CHOICES) {
  const id = COCO.indexOf(name);
  $("#r3Classes").append(el("label", {}, el("input", { type: "checkbox", value: id, checked: name === "person", onchange: saveSettings }), el("span", {}, objName(name))));
}
function readRule() {
  const classes = new Set([...document.querySelectorAll("#r3Classes input:checked")].map(i => Number(i.value)));
  return {
    id: "r1", name: $("#r3RuleName").value.trim() || tr("Zone entry"),
    classes: classes.size ? classes : null,
    trigger: $("#r3Trigger").value, dwell: Number($("#r3Dwell").value) || 0,
    cooldown: Number($("#r3Cooldown").value) || 0, minConf: Number($("#r3Conf").value) / 100,
  };
}
function saveSettings() {
  try {
    localStorage.setItem(LS, JSON.stringify({ zone, name: $("#r3RuleName").value, trigger: $("#r3Trigger").value, dwell: $("#r3Dwell").value,
      cooldown: $("#r3Cooldown").value, conf: $("#r3Conf").value, clip: $("#r3Clip").value, fps: $("#r3Fps").value,
      classes: [...document.querySelectorAll("#r3Classes input:checked")].map(i => i.value) }));
  } catch { /* private mode */ }
  if (watcher) { watcher.rule = readRule(); watcher.zone = zone || watcher.zone; }
  $("#r3DwellWrap").hidden = $("#r3Trigger").value !== "dwell";
}
(function restoreSettings() {
  let s; try { s = JSON.parse(localStorage.getItem(LS) || "null"); } catch { s = null; }
  if (s) {
    zone = s.zone || null;
    for (const [id, k] of [["#r3RuleName", "name"], ["#r3Trigger", "trigger"], ["#r3Dwell", "dwell"], ["#r3Cooldown", "cooldown"], ["#r3Conf", "conf"], ["#r3Clip", "clip"], ["#r3Fps", "fps"]]) if (s[k] != null) $(id).value = s[k];
    if (s.classes) document.querySelectorAll("#r3Classes input").forEach(i => { i.checked = s.classes.includes(i.value); });
  }
  $("#r3DwellWrap").hidden = $("#r3Trigger").value !== "dwell";
})();
["#r3RuleName", "#r3Trigger", "#r3Dwell", "#r3Cooldown", "#r3Conf", "#r3Clip", "#r3Fps"].forEach(s => $(s).addEventListener("change", saveSettings));
$("#r3Conf").addEventListener("input", () => { $("#r3ConfOut").textContent = `${$("#r3Conf").value}%`; });
$("#r3ConfOut").textContent = `${$("#r3Conf").value}%`;

// ---------------------------------------------------------------- source picker
function syncSourceUI() {
  const k = $("#r3Source").value;
  $("#r3UrlWrap").hidden = !(k === "whep" || k === "url");
  $("#r3CamWrap").hidden = k !== "webcam";
  $("#r3Url").placeholder = k === "whep" ? "http://127.0.0.1:1984/api/webrtc?src=cam1   (go2rtc)  or  http://127.0.0.1:8889/cam1/whep  (MediaMTX)" : "https://… .mp4 or .webm";
}
$("#r3Source").addEventListener("change", syncSourceUI); syncSourceUI();
async function fillCameras() {
  const cams = await listCameras(), sel = $("#r3Cam"), keep = sel.value;
  sel.textContent = ""; sel.append(el("option", { value: "" }, tr("Default camera")));
  cams.forEach((c, i) => sel.append(el("option", { value: c.deviceId }, c.label || tr("Camera {n}", { n: i + 1 }))));
  sel.value = keep;
}
fillCameras();

function setStatus(text, cls = "") { const c = $("#r3Status"); c.querySelector(".pill-text").textContent = text; c.className = `pill ${cls}`; }

async function start(kind = $("#r3Source").value) {
  if (running) await stop();
  const btn = $("#r3Start"); btn.disabled = true;
  try {
    if (!detectorBackend()) {
      setStatus(tr("Loading the model…"), "warn");
      const { backend } = await loadDetector(s => setStatus(s, "warn"));
      setStatus(`YOLO11n · ${backend === "webgpu" ? "WebGPU" : "WebAssembly"}`, "ok");
    }
    setStatus(tr("Opening the camera…"), "warn");
    if (kind === "webcam") { src = await openWebcam(player, $("#r3Cam").value || undefined); fillCameras(); }
    else if (kind === "whep") src = await openWhep(player, $("#r3Url").value.trim());
    else if (kind === "url") src = await openUrl(player, $("#r3Url").value.trim());
    else src = await openSample(player, DEMO_SAMPLE);
    $("#r3Empty").hidden = true; lastSourceLabel = src.label;
    resetNet();
    tracker = new Tracker({ maxGap: 1.5 }); watcher = zone ? new ZoneWatcher(readRule(), zone) : null;
    t0 = performance.now(); lastVT = 0; lastDets = []; ring.length = 0; running = true;
    setStatus(tr("Live · {name}", { name: src.label }), "ok");
    btn.textContent = tr("Stop"); $("#r3Armed").disabled = false;
    if (!zone) toast(tr("Now draw a zone on the picture. Alerts start as soon as it exists."));
    loop(++loopId); ringLoop(loopId);
  } catch (e) {
    console.error(e); src = null; running = false;
    setStatus(tr("Not connected"), ""); toast(e.message || String(e), 6500);
  } finally { btn.disabled = false; }
}
async function stop() {
  running = false; loopId++;
  if (clipRec && clipRec.state !== "inactive") clipRec.stop();
  src?.stop(); src = null; lastDets = []; insideNow = new Set();
  $("#r3Start").textContent = tr("Start"); setStatus(tr("Stopped"), ""); $("#r3Empty").hidden = false; draw();
}
$("#r3Start").addEventListener("click", () => (running ? stop() : start()));

// ---------------------------------------------------------------- detection loop
async function loop(id) {
  const every = () => 1000 / Number($("#r3Fps").value || 4);
  while (running && id === loopId) {
    const began = performance.now();
    try {
      if (player.readyState >= 2 && player.videoWidth) {
        // a looped sample jumping back to the start: forget old tracks
        if (!src.live && player.currentTime + 0.5 < lastVT) { tracker = new Tracker({ maxGap: 1.5 }); watcher = zone ? new ZoneWatcher(readRule(), zone) : null; }
        lastVT = player.currentTime;
        const W = player.videoWidth, H = player.videoHeight, t = (began - t0) / 1000;
        const classes = readRule().classes;
        const dets = await detect(player, W, H, { conf: Math.min(0.35, readRule().minConf || 0.35), classes });
        if (!running || id !== loopId) return;   // stopped while this frame was being checked: no late alert
        tracker.update(t, dets);
        lastDets = dets;
        if (!watcher && zone) watcher = new ZoneWatcher(readRule(), zone);
        if (watcher) {
          watcher.rule = readRule(); watcher.zone = zone;
          const events = watcher.update(t, dets);
          insideNow = new Set(dets.filter(d => zone && inPolygon(d.x + d.w / 2, d.y + d.h, zone)).map(d => d.track));
          if ($("#r3Armed").checked) for (const ev of events) raise(ev);
        }
        const dt = performance.now() - began;
        fpsEma = fpsEma ? 0.8 * fpsEma + 0.2 * (1000 / Math.max(dt, 1)) : 1000 / Math.max(dt, 1);
        $("#r3Fpsout").textContent = tr("{fps} checks/s · {n} in zone", { fps: fpsEma.toFixed(1), n: insideNow.size });
      }
    } catch (e) { console.error(e); toast(tr("Detection stopped: {why}", { why: e.message || e }), 6500); stop(); return; }
    const wait = every() - (performance.now() - began);
    await new Promise(r => setTimeout(r, Math.max(0, wait)));
  }
}

// ---------------------------------------------------------------- frames
function frameCanvas(maxW) {
  const W = player.videoWidth, H = player.videoHeight, s = Math.min(1, maxW / W);
  const c = document.createElement("canvas"); c.width = Math.round(W * s); c.height = Math.round(H * s);
  c.getContext("2d").drawImage(player, 0, 0, c.width, c.height);
  return c;
}
const toJpeg = (c, q) => new Promise(res => c.toBlob(async b => res({ bytes: new Uint8Array(await b.arrayBuffer()), blob: b, w: c.width, h: c.height }), "image/jpeg", q));

function annotate(c, { box, title, wallMs }) {
  const g = c.getContext("2d"), W = c.width, H = c.height;
  if (zone) {
    g.beginPath(); zone.forEach(([x, y], i) => (i ? g.lineTo : g.moveTo).call(g, x * W, y * H)); g.closePath();
    g.fillStyle = "rgba(21,86,232,.18)"; g.fill(); g.strokeStyle = "#1556E8"; g.lineWidth = Math.max(2, W / 400); g.stroke();
  }
  if (box) { g.strokeStyle = "#DC2626"; g.lineWidth = Math.max(3, W / 300); g.strokeRect(box.x * W, box.y * H, box.w * W, box.h * H); }
  const fs = Math.max(13, Math.round(W / 55));
  g.font = `600 ${fs}px Hanken Grotesk, system-ui, sans-serif`;
  const label = `${title}  ${stamp(wallMs).slice(0, 19)}`, tw = g.measureText(label).width + 16;
  g.fillStyle = "rgba(17,24,39,.82)"; g.fillRect(0, 0, tw, fs + 12);
  g.fillStyle = "#fff"; g.textBaseline = "top"; g.fillText(label, 8, 6);
  return c;
}

async function snap(label, { box, title, maxW = 960, q = 0.85 } = {}) {
  const wallMs = Date.now();
  const c = annotate(frameCanvas(maxW), { box, title: title || label, wallMs });
  const j = await toJpeg(c, q);
  return { label, wallMs, ...j, sha256: await sha256(j.bytes) };
}

// a small plain frame once a second, so an alert can show what the scene looked like just before
async function ringLoop(id) {
  while (running && id === loopId) {
    if (player.readyState >= 2 && player.videoWidth) {
      try {
        const wallMs = Date.now();
        const j = await toJpeg(annotate(frameCanvas(640), { title: "Live", wallMs }), 0.7);
        ring.push({ wallMs, ...j }); if (ring.length > 5) ring.shift();
      } catch { /* a frame we could not read: skip it */ }
    }
    await new Promise(r => setTimeout(r, 1000));
  }
}

// ---------------------------------------------------------------- clips
const CLIP_TYPES = ["video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm"];
let activeClip = null;   // { promise, startedMs } shared by alerts that happen while it records
function recordClip(seconds, tag) {
  if (activeClip) return activeClip.promise;
  const stream = recordableStream(src);
  const type = CLIP_TYPES.find(t => MediaRecorder.isTypeSupported(t));
  const rec = new MediaRecorder(stream, type ? { mimeType: type } : undefined); clipRec = rec;
  const chunks = [], startedMs = Date.now();
  rec.ondataavailable = e => e.data.size && chunks.push(e.data);
  const promise = new Promise(res => {
    rec.onstop = async () => {
      activeClip = null;
      const blob = new Blob(chunks, { type: "video/webm" });
      const name = `wisewatch_alert_${fileStamp(startedMs)}_${tag}.webm`;
      res(blob.size ? { name, blob, seconds: (Date.now() - startedMs) / 1000, sha256: await sha256(blob), startedMs } : null);
    };
  });
  activeClip = { promise, startedMs };
  rec.start(500);
  setTimeout(() => { if (rec.state !== "inactive") rec.stop(); }, seconds * 1000);
  return promise;
}

// ---------------------------------------------------------------- alerts
function beep() {
  try {
    const a = new (window.AudioContext || window.webkitAudioContext)(), g = a.createGain();
    g.gain.value = 0.08; g.connect(a.destination);
    [880, 660, 880].forEach((hz, i) => {      // three tones: the same "red alert" sound as the rest of the dashboard
      const o = a.createOscillator(); o.type = "square"; o.frequency.value = hz; o.connect(g);
      o.start(a.currentTime + i * 0.2); o.stop(a.currentTime + i * 0.2 + 0.17);
    });
    setTimeout(() => a.close(), 900);
  } catch { /* no audio */ }
}

async function raise(ev) {
  const clsName = COCO[ev.cls];
  const inc = { id: nextId++, wallMs: Date.now(), ruleName: ev.ruleName, trigger: ev.trigger, stayed: ev.stayed, clsName, track: ev.track, conf: ev.conf, box: ev.box, frames: [], clip: null, ready: false };
  incidents.push(inc); beep(); stage.classList.add("flash"); setTimeout(() => stage.classList.remove("flash"), 900);
  const title = `${clsName} #${ev.track} ${ev.trigger === "dwell" ? "in zone" : "entered zone"}`;   // English: it goes into the PDF
  const spoken = tr(ev.trigger === "dwell" ? "Alert: {what} #{id} is in the zone" : "Alert: {what} #{id} entered the zone", { what: objName(clsName), id: ev.track });
  toast(spoken);
  window.WWA?.notify(spoken, { urgent: true });      // screen reader, and the spoken cue if it is switched on in the Aa menu
  const seconds = Math.max(3, Number($("#r3Clip").value) || 8);
  inc.clipPromise = recordClip(seconds, `${clsName}-${ev.track}`);
  const before = [...ring].reverse().find(r => inc.wallMs - r.wallMs >= 1800) || ring[0];
  inc.done = (async () => {   // set before the first await, so a report asked for right now waits for this alert
    try {
    const first = await snap(`Alert: ${ev.trigger === "dwell" ? "stayed in zone" : "enters zone"}`, { box: ev.box, title: `ALERT ${title}`, maxW: 1280, q: 0.88 });
    inc.frames.push(...(before ? [{ label: "2 s before", ...before, sha256: await sha256(before.bytes) }] : []), first);
    inc.thumb = URL.createObjectURL(first.blob);
    renderAlerts();
    for (const s of [2, 4]) {
      await new Promise(r => setTimeout(r, 2000));
      if (player.readyState >= 2 && player.videoWidth) {
        const mine = lastDets.find(d => d.track === ev.track);
        inc.frames.push(await snap(`${s} s after`, { box: mine, title: `+${s} s ${clsName} #${ev.track}`, maxW: 960 }));
      }
    }
    } catch (e) { console.error(e); }
    inc.clip = await inc.clipPromise.catch(() => null);
    inc.ready = true; renderAlerts();
  })();
}

function renderAlerts() {
  const ol = $("#r3Alerts"); ol.textContent = "";
  $("#r3AlertCount").textContent = incidents.length ? I18.n("{n} alert", "{n} alerts", incidents.length) : tr("No alerts yet");
  $("#r3Report").disabled = !incidents.length; $("#r3Manifest").disabled = !incidents.length;
  for (const i of [...incidents].reverse()) {
    const hash = i.clip ? el("code", { class: "r3-hash", title: i.clip.sha256 }, `SHA-256 ${shortHash(i.clip.sha256)}`) : el("span", { class: "muted" }, i.ready ? tr("No clip recorded") : tr("Recording the clip…"));
    ol.append(el("li", { class: "r3-alert" },
      el("span", { class: "r3-alert-ico", role: "img", "aria-label": tr("Alert") }, "⚠"),
      i.thumb ? el("img", { src: i.thumb, alt: "" }) : el("div", { class: "r3-noimg" }),
      el("div", { class: "r1-res-main" },
        el("div", { class: "r1-res-title" }, `#${i.id} ${objName(i.clsName)} #${i.track} · ${i.ruleName}`),
        el("div", { class: "r1-res-sub" }, `${stamp(i.wallMs)} · ${Math.round(i.conf * 100)}% · ` + I18.n("{n} frame", "{n} frames", i.frames.length)),
        hash),
      el("div", { class: "r1-res-act" },
        i.clip ? el("button", { class: "btn btn-sm", type: "button", onclick: () => download(i.clip.blob, i.clip.name) }, tr("Clip")) : null,
        i.clip ? el("button", { class: "btn btn-sm btn-ghost", type: "button", onclick: async () => { try { await navigator.clipboard.writeText(i.clip.sha256); toast(tr("Hash copied.")); } catch { toast(i.clip.sha256, 9000); } } }, tr("Copy hash")) : null)));
  }
}

// ---------------------------------------------------------------- report, manifest, hash check
async function allDone() { await Promise.all(incidents.map(i => i.done)); }
const zoneText = () => (zone ? `${zone.length}-point polygon (${zone.map(p => p.map(v => v.toFixed(2)).join(",")).join(" ")})` : "none");

$("#r3Report").addEventListener("click", async e => {
  const btn = e.currentTarget; btn.disabled = true; const label = btn.textContent; btn.textContent = tr("Building…");
  try {
    await allDone();
    const { blob, name } = await buildReport({ incidents, source: lastSourceLabel, zoneText: zoneText() });
    const h = await sha256(blob);
    download(blob, name);
    $("#r3ReportHash").textContent = tr("Report {name} · SHA-256 {hash}", { name, hash: h });
    toast(tr("Report saved ({kb} KB, {n} incidents).", { kb: (blob.size / 1024).toFixed(0), n: incidents.length }));
  } catch (err) { console.error(err); toast(tr("Report failed: {why}", { why: err.message || err }), 6500); }
  finally { btn.disabled = !incidents.length; btn.textContent = label; }
});
$("#r3Manifest").addEventListener("click", async () => {
  await allDone();
  const m = buildManifest({ source: lastSourceLabel, zone, rules: [{ ...readRule(), classes: [...(readRule().classes || [])].map(c => COCO[c]) }], incidents });
  download(new Blob([JSON.stringify(m, null, 2)], { type: "application/json" }), `wisewatch_evidence_${fileStamp(Date.now())}.json`);
});

$("#r3Check").addEventListener("change", async e => {
  const f = e.target.files[0]; e.target.value = ""; if (!f) return;
  const out = $("#r3CheckOut"); out.textContent = tr("Hashing…");
  const h = await sha256(f);
  await allDone().catch(() => {});
  const hit = incidents.find(i => i.clip?.sha256 === h);
  out.className = `r3-check ${hit ? "ok" : "bad"}`;
  out.textContent = hit
    ? tr("Match: {file} is exactly the clip of alert #{id} ({hash}). It has not been changed.", { file: f.name, id: hit.id, hash: shortHash(h) })
    : tr("No match: {file} ({hash}) is not an unchanged clip from this session. It was edited, re-encoded or comes from somewhere else.", { file: f.name, hash: shortHash(h) });
});

$("#r3Clear").addEventListener("click", () => {
  if (incidents.length && !confirm(tr("Remove all alerts from this page? Downloaded files are not affected."))) return;
  incidents.forEach(i => i.thumb && URL.revokeObjectURL(i.thumb)); incidents.length = 0; nextId = 1; renderAlerts(); $("#r3ReportHash").textContent = "";
});

// ---------------------------------------------------------------- overlay + zone drawing
function contentRect() {
  const cw = overlay.clientWidth, ch = overlay.clientHeight, vw = player.videoWidth || 16, vh = player.videoHeight || 9, s = Math.min(cw / vw, ch / vh);
  return { x: (cw - vw * s) / 2, y: (ch - vh * s) / 2, w: vw * s, h: vh * s };
}
function draw() {
  const dpr = (window.devicePixelRatio || 1) * window.WWZoom(), cw = overlay.clientWidth, ch = overlay.clientHeight;
  if (overlay.width !== Math.round(cw * dpr)) { overlay.width = Math.round(cw * dpr); overlay.height = Math.round(ch * dpr); }
  octx.setTransform(dpr, 0, 0, dpr, 0, 0); octx.clearRect(0, 0, cw, ch);
  const R = contentRect(), pts = drawing || zone;
  if (pts?.length) {
    octx.beginPath(); pts.forEach(([x, y], i) => (i ? octx.lineTo : octx.moveTo).call(octx, R.x + x * R.w, R.y + y * R.h));
    if (!drawing) octx.closePath();
    octx.fillStyle = insideNow.size ? "rgba(220,38,38,.20)" : "rgba(21,86,232,.16)"; octx.strokeStyle = insideNow.size ? "#DC2626" : "#1556E8"; octx.lineWidth = 2;
    if (!drawing) octx.fill(); octx.stroke();
    for (const [x, y] of pts) { octx.fillStyle = "#1556E8"; octx.fillRect(R.x + x * R.w - 3, R.y + y * R.h - 3, 6, 6); }
  }
  if (running) {
    octx.font = "12px Hanken Grotesk, system-ui, sans-serif"; octx.textBaseline = "bottom";
    for (const d of lastDets) {
      const hot = insideNow.has(d.track), c = hot ? "#DC2626" : "#1556E8";
      const x = R.x + d.x * R.w, y = R.y + d.y * R.h, w = d.w * R.w, h = d.h * R.h;
      octx.strokeStyle = c; octx.lineWidth = hot ? 3 : 1.5; octx.strokeRect(x, y, w, h);
      const label = `${COCO[d.cls]} #${d.track}`, tw = octx.measureText(label).width + 8;
      octx.fillStyle = c; octx.fillRect(x, y - 16, tw, 16); octx.fillStyle = "#fff"; octx.fillText(label, x + 4, y - 2);
    }
  }
}
(function rafLoop() { if (document.body.dataset.view === "alerts") draw(); requestAnimationFrame(rafLoop); })();
new ResizeObserver(draw).observe(overlay);

function startDrawing() { drawing = []; stage.classList.add("drawing"); $("#r3ZoneHint").hidden = false; $("#r3ZoneDraw").classList.add("active"); }
function finishDrawing(keep) {
  if (!drawing) return;
  if (keep && drawing.length >= 3) { zone = drawing; watcher = new ZoneWatcher(readRule(), zone); saveSettings(); toast(tr("Zone saved. Alerts are live.")); }
  else if (keep) toast(tr("A zone needs at least 3 points."));
  drawing = null; stage.classList.remove("drawing"); $("#r3ZoneHint").hidden = true; $("#r3ZoneDraw").classList.remove("active");
}
$("#r3ZoneDraw").addEventListener("click", () => (drawing ? finishDrawing(true) : startDrawing()));
overlay.addEventListener("click", e => {
  if (!drawing) return;
  const R = contentRect(), r = overlay.getBoundingClientRect();
  const k = overlay.offsetWidth / r.width;      // the page may be zoomed (boot.js)
  const x = ((e.clientX - r.left) * k - R.x) / R.w, y = ((e.clientY - r.top) * k - R.y) / R.h;
  if (x < 0 || y < 0 || x > 1 || y > 1) return;
  drawing.push([+x.toFixed(4), +y.toFixed(4)]);
});
overlay.addEventListener("dblclick", e => { e.preventDefault(); if (drawing) { drawing.pop(); finishDrawing(true); } });
document.addEventListener("keydown", e => {
  if (!drawing) return; e.stopPropagation();
  if (e.key === "Enter") finishDrawing(true); if (e.key === "Escape") finishDrawing(false);
});
$("#r3ZoneClear").addEventListener("click", () => { zone = null; watcher = null; insideNow = new Set(); saveSettings(); });

// ---------------------------------------------------------------- one-click demo
$("#r3Demo").addEventListener("click", async () => {
  zone = DEMO_ZONE.map(p => [...p]);
  document.querySelectorAll("#r3Classes input").forEach(i => { i.checked = Number(i.value) === 0; });
  $("#r3Trigger").value = "enter"; $("#r3RuleName").value = tr("Person enters walkway"); $("#r3Cooldown").value = 5; $("#r3Armed").checked = true;
  $("#r3Source").value = "sample"; syncSourceUI(); saveSettings();
  await start("sample");
});

renderAlerts(); renderNet();
export function show() { draw(); renderNet(); }
// the dashboard calls this when you leave the view: stops the camera and the checking
export function hide() { if (running) { stop(); toast(tr("Camera stopped because you left this view.")); } }
