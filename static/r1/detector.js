// Runs YOLO11n in the browser with ONNX Runtime Web (WebGPU when the browser has it, otherwise WebAssembly).
// ONNX Runtime and the model are served by WiseWatch itself, so this works offline.
import { letterbox, rgbaToTensor, decode } from "./yolo.js";

const ORT_BASE = "/static/vendor/ort/";
export const MODEL_URL = "/static/r1/models/yolo11n.onnx";
export const MODEL_ID = "yolo11n-640-v1";
const SIZE = 640;

let ort = null, modelBytes = null;
let session = null, backend = "";
let canvas, ctx;

export async function getOrt() {
  if (!ort) {
    ort = await import(`${ORT_BASE}ort.webgpu.min.mjs`);
    ort.env.wasm.wasmPaths = ORT_BASE;
    ort.env.wasm.numThreads = self.crossOriginIsolated ? Math.min(4, navigator.hardwareConcurrency || 1) : 1;
  }
  return ort;
}

async function getModel() {
  if (!modelBytes) {
    const r = await fetch(MODEL_URL);
    if (!r.ok) throw new Error(`Model download failed (${r.status})`);
    modelBytes = await r.arrayBuffer();
  }
  return modelBytes;
}

export const hasWebGPU = async () => {
  if (!navigator.gpu) return false;
  try { return !!(await navigator.gpu.requestAdapter()); } catch { return false; }
};

// A session on one backend ("webgpu" or "wasm"). Used by the indexer and by the speed test.
export async function createSession(ep) {
  const o = await getOrt();
  const s = await o.InferenceSession.create(await getModel(), { executionProviders: [ep], graphOptimizationLevel: "all" });
  await s.run({ [s.inputNames[0]]: new o.Tensor("float32", new Float32Array(3 * SIZE * SIZE), [1, 3, SIZE, SIZE]) }); // warm-up
  return s;
}

export async function loadDetector(onStatus = () => {}) {
  if (session) return { backend };
  onStatus("Loading ONNX Runtime…");
  await getOrt();
  onStatus("Loading YOLO11n model…");
  const tries = (await hasWebGPU()) ? ["webgpu", "wasm"] : ["wasm"];
  let lastErr;
  for (const ep of tries) {
    try { session = await createSession(ep); backend = ep; break; } catch (e) { lastErr = e; }
  }
  if (!session) throw lastErr;
  return { backend };
}

function ensureCanvas() {
  if (!canvas) {
    canvas = document.createElement("canvas");
    canvas.width = canvas.height = SIZE;
    ctx = canvas.getContext("2d", { willReadFrequently: true });
  }
}

// source: a <video> (or image/canvas) showing the frame to analyse. sess: optional session (speed test).
export async function detect(source, srcW, srcH, opts, sess = session) {
  ensureCanvas();
  const lb = letterbox(srcW, srcH, SIZE);
  ctx.fillStyle = "#727272";
  ctx.fillRect(0, 0, SIZE, SIZE);
  ctx.drawImage(source, lb.px, lb.py, lb.nw, lb.nh);
  const rgba = ctx.getImageData(0, 0, SIZE, SIZE).data;
  const input = new ort.Tensor("float32", rgbaToTensor(rgba, SIZE), [1, 3, SIZE, SIZE]);
  const out = await sess.run({ [sess.inputNames[0]]: input });
  const o = out[sess.outputNames[0]];
  const data = o.data instanceof Float32Array ? o.data : await o.getData();
  return decode(data, o.dims[2], lb, srcW, srcH, opts);
}

export const detectorBackend = () => backend;
