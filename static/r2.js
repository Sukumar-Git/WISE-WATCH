// WiseWatch R2 (Ask & metrics view): CLIP text search, measured accuracy, WebGPU vs WASM speed, re-identification.
import { createSession, detect, hasWebGPU, getOrt } from "/static/r1/detector.js";
import { loadVideo } from "/static/r1/indexer.js";

const { api, el, toast, eventCard } = window.WW;
const tr = (s, v) => window.I18N.t(s, v), nf = (x) => window.I18N.num(x);
const $ = (s) => document.querySelector(s);
const EXAMPLES = ["red bike near gate", "గేటు దగ్గర ఎర్ర సైకిల్", "गेट के पास लाल साइकिल", "parking lo tella kaaru", "person in a white shirt", "white car in the parking", "people walking on the grass", "person with a backpack", "man in a black jacket"];
const pct = (v) => (v * 100).toFixed(1) + "%";
const when = (ts) => new Date(ts * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

let inited = false, pollTimer = null, lastAsk = null;

export function show() {
  if (!inited) { init(); inited = true; }
  refreshStatus();
  loadMetrics();
  loadPeople();
}

function init() {
  const ex = $("#p2Examples");
  for (const t of EXAMPLES) ex.append(el("button", { class: "ex", type: "button", onclick: () => { $("#p2q").value = t; ask(t); } }, t));
  $("#p2Form").addEventListener("submit", (e) => { e.preventDefault(); ask($("#p2q").value); });
}

// ---------------------------------------------------------------- CLIP status
async function refreshStatus() {
  clearTimeout(pollTimer);
  let st;
  try { st = await api("/api/p2/status"); } catch { return; }
  const pill = $("#p2Clip"), c = st.clip;
  const text = {
    ready: st.pending ? tr("CLIP ready · {n} objects embedded, {left} to go", { n: nf(st.embedded), left: nf(st.pending) })
                      : tr("CLIP ready · {n} objects embedded", { n: nf(st.embedded) }),
    downloading: tr("Getting CLIP (300 MB, once): {pct}%", { pct: Math.round(c.progress * 100) }),
    loading: tr("Loading CLIP…"), ready_to_load: tr("CLIP not started"), missing: tr("CLIP not downloaded yet"),
    error: tr("CLIP failed: {why}", { why: c.error }), off: tr("CLIP is off"),
  }[c.state] || c.state;
  pill.querySelector(".pill-text").textContent = text;
  pill.className = "pill " + (c.state === "ready" ? (st.pending ? "warn" : "ok") : c.state === "error" ? "bad" : "warn");
  if (["missing", "ready_to_load"].includes(c.state)) api("/api/p2/clip/start", { method: "POST" }).catch(() => {});
  if (c.state !== "ready" || st.pending) pollTimer = setTimeout(() => { if (document.body.dataset.view === "ask") refreshStatus(); }, 2500);
  renderSearchCard(st);
  return st;
}

// ---------------------------------------------------------------- ask in words
async function ask(q) {
  q = (q || "").trim();
  if (!q) return;
  const grid = $("#p2Results");
  grid.textContent = "";
  for (let i = 0; i < 6; i++) grid.append(el("div", { class: "skeleton" }));
  $("#p2ResTitle").textContent = `“${q}”`;
  $("#p2Hint").hidden = true;
  const t0 = performance.now();
  let res;
  try { res = await api(`/api/p2/ask?q=${encodeURIComponent(q)}&limit=24`); }
  catch (e) { grid.textContent = ""; $("#p2Hint").hidden = false; $("#p2Hint").textContent = e.message; return; }
  const total = performance.now() - t0;
  lastAsk = { q, ms: res.ms, text_ms: res.text_ms, searched: res.searched, total };
  grid.textContent = "";
  $("#p2ResInfo").textContent = tr("{n} objects compared in {ms} ms (round trip {total} ms)", { n: nf(res.searched), ms: res.ms, total: Math.round(total) });
  const notes = [];
  if (res.understood?.changed) notes.push(tr("Understood as: “{text}”", { text: res.understood.text }));
  if (res.boosted_cameras?.length) notes.push(tr("Your words name a camera, so that camera's pictures get a small lift."));
  if (notes.length) { $("#p2Hint").hidden = false; $("#p2Hint").textContent = notes.join(" "); }
  if (!res.results.length) { grid.append(el("p", { class: "empty" }, tr("Nothing embedded yet. Wait for CLIP to finish, then ask again."))); return; }
  res.results.forEach((ev, i) => {
    const card = eventCard(ev);
    card.querySelector(".card-body").append(el("span", { class: "also" }, el("b", { text: tr("#{rank} · match ", { rank: i + 1 }) }), `${(ev.score * 100).toFixed(1)}`));
    grid.append(card);
  });
  renderSearchCard();
}

function renderSearchCard(st) {
  const box = $("#p2Search");
  if (st) box.dataset.st = JSON.stringify(st);
  st = st || JSON.parse(box.dataset.st || "{}");
  box.textContent = "";
  box.append(el("h4", {}, tr("Text search (CLIP)")),
    el("p", { class: "p2-big" }, lastAsk ? tr("{ms} ms", { ms: lastAsk.ms }) : "–"),
    el("p", { class: "muted" }, lastAsk ? tr("to rank {n} objects for “{q}”, of which {ms} ms to read the sentence", { n: nf(lastAsk.searched), q: lastAsk.q, ms: lastAsk.text_ms }) : tr("Ask something above to time it")),
    el("dl", { class: "p2-dl" },
      el("dt", {}, tr("Model")), el("dd", {}, st.clip?.model || "CLIP ViT-B/32"),
      el("dt", {}, tr("Objects embedded")), el("dd", {}, nf(st.embedded ?? 0)),
      el("dt", {}, tr("Picture embedding")), el("dd", {}, st.per_image_ms ? tr("{ms} ms each (server CPU)", { ms: st.per_image_ms }) : "–")));
}

// ---------------------------------------------------------------- metrics
async function loadMetrics() {
  let m;
  try { m = await api("/api/p2/metrics"); } catch (e) { return; }
  renderAccuracy(m);
  renderSpeed(m);
  if (m.accuracy_job?.running) setTimeout(loadMetrics, 2000);
}

function renderAccuracy(m) {
  const box = $("#p2Acc"), a = m.accuracy, job = m.accuracy_job || {};
  box.textContent = "";
  box.append(el("h4", {}, tr("Detection accuracy on 200 labelled frames")));
  if (!a) { box.append(el("p", { class: "muted" }, tr("Not measured yet."))); }
  else {
    const n = a.models.find((x) => x.model === "yolo11n") || a.models[0];
    box.append(el("p", { class: "p2-big" }, `${pct(n.overall.precision)} `, el("small", {}, tr("precision")), ` · ${pct(n.overall.recall)} `, el("small", {}, tr("recall"))),
      el("p", { class: "muted" }, tr("{model} (the model the browser uses), {boxes} labelled boxes, IoU ≥ {iou}, confidence ≥ {conf}", { model: n.model, boxes: a.labelled_boxes, iou: a.iou, conf: a.confidence })));
    const tbl = el("table", { class: "p2-table" },
      el("thead", {}, el("tr", {}, ...["Model", "Precision", "Recall", "Right", "Wrong", "Missed"].map((h) => el("th", {}, tr(h))))),
      el("tbody", {}, ...a.models.map((r) => el("tr", {}, el("td", {}, r.model), el("td", {}, pct(r.overall.precision)), el("td", {}, pct(r.overall.recall)),
        el("td", {}, r.overall.tp), el("td", {}, r.overall.fp), el("td", {}, r.overall.fn)))));
    const per = el("table", { class: "p2-table" },
      el("thead", {}, el("tr", {}, ...["yolo11n by class", "Precision", "Recall", "Labels"].map((h) => el("th", {}, tr(h))))),
      el("tbody", {}, ...Object.entries(n.per_class).map(([c, v]) => el("tr", {}, el("td", {}, tr(c.charAt(0).toUpperCase() + c.slice(1)) === c.charAt(0).toUpperCase() + c.slice(1) ? c : tr(c.charAt(0).toUpperCase() + c.slice(1))), el("td", {}, pct(v.precision)), el("td", {}, pct(v.recall)), el("td", {}, v.tp + v.fn)))));
    box.append(tbl, per, el("p", { class: "p2-note" }, tr("Labels: {source}. Rule: {rule}. Measured {when}.", { source: a.source, rule: a.rule, when: when(a.when) })));
  }
  const btn = el("button", { class: "btn btn-sm", type: "button", "data-admin": true }, job.running ? tr("Measuring {model} {pct}%", { model: job.model, pct: Math.round((job.progress || 0) * 100) }) : tr("Measure again"));
  btn.disabled = !!job.running;
  btn.addEventListener("click", async () => { btn.disabled = true; await api("/api/p2/accuracy/run", { method: "POST" }).catch((e) => toast(tr("Could not start"), e.message, { error: true })); loadMetrics(); });
  if (job.error) box.append(el("p", { class: "field-error" }, job.error));
  box.append(btn);
}

function renderSpeed(m) {
  const box = $("#p2Speed"), sp = m.speed;
  box.textContent = "";
  box.append(el("h4", {}, tr("Indexing speed in the browser: WebGPU vs WASM")));
  if (sp?.runs?.length) {
    const g = sp.runs.find((r) => r.backend === "webgpu"), w = sp.runs.find((r) => r.backend === "wasm");
    box.append(el("p", { class: "p2-big" },
      g?.fps ? `${g.fps} ` : "– ", el("small", {}, tr("fps WebGPU")), ` · ${w?.fps ?? "–"} `, el("small", {}, tr("fps WASM"))));
    box.append(el("table", { class: "p2-table" },
      el("thead", {}, el("tr", {}, ...["Backend", "Frames / s", "Frames", "Notes"].map((h) => el("th", {}, tr(h))))),
      el("tbody", {}, ...sp.runs.map((r) => el("tr", {}, el("td", {}, r.backend === "webgpu" ? "WebGPU" : "WebAssembly"),
        el("td", {}, r.fps ?? "–"), el("td", {}, r.frames ?? "–"), el("td", {}, r.note ? tr(r.note) : (r.adapter ? tr("GPU: {name}", { name: r.adapter }) : "")))))));
    box.append(el("p", { class: "p2-note" }, tr("YOLO11n, decoding + detecting real video frames. Measured {when} in {browser}.", { when: when(sp.when), browser: sp.browser.split(") ").pop() }) + (sp.threads ? " " + tr("{n} WASM threads", { n: sp.threads }) : "")));
  } else box.append(el("p", { class: "muted" }, tr("Not measured on this computer yet. Press the button: it takes about a minute.")));
  const a = m.accuracy?.models;
  if (a?.length) box.append(el("p", { class: "p2-note" }, tr("For comparison, the server (PyTorch on CPU, still pictures): {list}.", { list: a.map((r) => `${r.model} ${r.fps_server_cpu} fps`).join(", ") })));
  const btn = el("button", { class: "btn btn-sm", type: "button", "data-admin": true }, tr("Measure speed now"));
  btn.addEventListener("click", () => measureSpeed(btn));
  box.append(btn);
}

async function measureSpeed(btn, frames = 40) {
  btn.disabled = true;
  const say = (t) => { btn.textContent = t; };
  try {
    say(tr("Loading the test video…"));
    const blob = await (await fetch("/api/r1/samples/main_gate.mp4")).blob();
    const url = URL.createObjectURL(blob);
    const ort = await getOrt();
    const runs = [];
    for (const ep of ["webgpu", "wasm"]) {
      if (ep === "webgpu" && !(await hasWebGPU())) { runs.push({ backend: ep, available: false, note: "Not available in this browser" }); continue; }
      let adapter = "";
      if (ep === "webgpu") { try { const ad = await navigator.gpu.requestAdapter(); const info = ad.info || (ad.requestAdapterInfo ? await ad.requestAdapterInfo() : {}); adapter = [info.vendor, info.architecture, info.description].filter(Boolean).join(" ") || "yes"; } catch { adapter = "yes"; } }
      say(tr("Starting {name}…", { name: ep === "webgpu" ? "WebGPU" : "WASM" }));
      let sess;
      try { sess = await createSession(ep); } catch (e) { runs.push({ backend: ep, available: false, note: `Could not start: ${e.message}` }); continue; }
      const video = await loadVideo(url);
      const W = video.videoWidth, H = video.videoHeight, step = Math.min(0.25, (video.duration - 0.1) / frames);
      const seek = (t) => new Promise((res) => { video.addEventListener("seeked", res, { once: true }); video.currentTime = t; });
      await seek(0); await detect(video, W, H, { conf: 0.35 }, sess); // one warm frame, not timed
      const t0 = performance.now();
      for (let k = 1; k <= frames; k++) {
        await seek(k * step);
        await detect(video, W, H, { conf: 0.35 }, sess);
        if (k % 5 === 0) say(tr("{name}: {k}/{total} frames", { name: ep === "webgpu" ? "WebGPU" : "WASM", k, total: frames }));
      }
      const secs = (performance.now() - t0) / 1000;
      runs.push({ backend: ep, available: true, fps: +(frames / secs).toFixed(2), frames, seconds: +secs.toFixed(2), video: "main_gate.mp4", adapter });
      try { await sess.release(); } catch { /* old ort */ }
    }
    URL.revokeObjectURL(url);
    await api("/api/p2/speed", { method: "POST", body: { runs, browser: navigator.userAgent, threads: ort.env.wasm.numThreads } });
    toast(tr("Speed measured"), runs.map((r) => `${r.backend}: ${r.fps ?? "n/a"} fps`).join(", "));
  } catch (e) { toast(tr("Speed test failed"), e.message, { error: true }); }
  btn.disabled = false;
  loadMetrics();
}

// ---------------------------------------------------------------- re-identification
async function loadPeople() {
  const box = $("#p2People");
  let res;
  try { res = await api("/api/p2/people?limit=24"); } catch { return; }
  box.textContent = "";
  if (!res.people.length) { box.append(el("p", { class: "muted" }, tr("No people embedded yet."))); return; }
  for (const p of res.people) {
    const b = el("button", { class: "p2-person", type: "button", title: `${p.camera_name || p.camera}, ${window.WW.fmtWhen(p.ts)}` },
      el("img", { src: `/snapshots/${p.snapshot}`, alt: "", loading: "lazy", style: cropStyle(p) }),
      el("span", {}, p.camera_name || p.camera));
    b.addEventListener("click", () => { box.querySelectorAll(".sel").forEach((x) => x.classList.remove("sel")); b.classList.add("sel"); reid(p); });
    box.append(b);
  }
}

// zoom a snapshot onto the person (x, y are the box centre, w, h its size, all 0..1)
function cropStyle(p) {
  if (p.w == null) return "";
  const z = Math.min(4, Math.max(1, 0.8 / Math.max(p.w, p.h)));
  return `transform:scale(${z.toFixed(2)});transform-origin:${(p.x * 100).toFixed(1)}% ${(p.y * 100).toFixed(1)}%`;
}

async function reid(p) {
  const grid = $("#p2Reid");
  grid.textContent = "";
  let res;
  try { res = await api(`/api/p2/reid/${encodeURIComponent(p.track_uid)}`); } catch (e) { toast(tr("Could not compare"), e.message, { error: true }); return; }
  const strong = res.matches.filter((m) => m.likely_same).length;
  $("#p2ReidInfo").textContent = tr("{n} likely the same person (similarity ≥ {pct}) on other cameras or clips", { n: strong, pct: Math.round(res.threshold * 100) });
  for (const m of res.matches) {
    const card = eventCard(m);
    card.querySelector(".card-body").append(el("span", { class: m.likely_same ? "also p2-same" : "also" }, el("b", { text: m.likely_same ? tr("Likely same · ") : tr("Less likely · ") }), tr("similarity {n}", { n: (m.similarity * 100).toFixed(1) })));
    grid.append(card);
  }
}
