// Exports a short clip around an event. First choice: ffmpeg.wasm (stream copy, fast, keeps quality).
const tr = (s, v) => (globalThis.I18N ? globalThis.I18N.t(s, v) : s);
// Fallback: record the clip while it plays (MediaRecorder, WebM), for browsers or files ffmpeg.wasm cannot take.
import { FFmpeg } from "/static/vendor/ffmpeg/index.js";
import { fetchFile, toBlobURL } from "/static/vendor/ffmpeg-util/index.js";

const CORE = new URL("/static/vendor/ffmpeg-core", location.origin).href;
const MAX_WASM_BYTES = 1.5 * 1024 ** 3; // ffmpeg.wasm keeps the whole input in memory
let ff = null, loading = null, loadedKey = null;

async function getFFmpeg(onStatus) {
  if (ff) return ff;
  if (!loading) {
    loading = (async () => {
      onStatus(tr("Loading ffmpeg.wasm (first export only)…"));
      const f = new FFmpeg();
      await f.load({
        coreURL: await toBlobURL(`${CORE}/ffmpeg-core.js`, "text/javascript"),
        wasmURL: await toBlobURL(`${CORE}/ffmpeg-core.wasm`, "application/wasm"),
      });
      ff = f;
      return f;
    })().catch(e => { loading = null; throw e; });
  }
  return loading;
}

const fmt = s => s.toFixed(3);

async function withFFmpeg(file, key, start, end, onStatus) {
  const f = await getFFmpeg(onStatus);
  const ext = (file.name.match(/\.[a-z0-9]+$/i)?.[0] || ".mp4").toLowerCase();
  const input = `in${ext}`;
  if (loadedKey !== key) {
    onStatus(tr("Reading the video…"));
    try { await f.deleteFile(input); } catch {}
    await f.writeFile(input, await fetchFile(file));
    loadedKey = key;
  }
  onStatus(tr("Cutting the clip…"));
  const out = `clip${ext === ".webm" ? ".webm" : ".mp4"}`;
  const code = await f.exec(["-ss", fmt(start), "-i", input, "-t", fmt(end - start), "-c", "copy",
    "-avoid_negative_ts", "make_zero", ...(out.endsWith(".mp4") ? ["-movflags", "+faststart"] : []), out]);
  if (code !== 0) throw new Error(`ffmpeg exited with code ${code}`);
  const data = await f.readFile(out);
  await f.deleteFile(out);
  if (!data.length) throw new Error("ffmpeg made an empty clip");
  return new Blob([data.buffer], { type: out.endsWith(".mp4") ? "video/mp4" : "video/webm" });
}

async function withRecorder(url, start, end, onStatus) {
  onStatus(tr("Recording the clip while it plays…"));
  const v = document.createElement("video");
  v.src = url; v.muted = true; v.playsInline = true;
  await new Promise((res, rej) => { v.onloadeddata = res; v.onerror = () => rej(new Error(tr("Cannot read the video"))); });
  v.currentTime = start;
  await new Promise(r => v.addEventListener("seeked", r, { once: true }));
  const stream = v.captureStream ? v.captureStream() : v.mozCaptureStream();
  const type = ["video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm"].find(t => MediaRecorder.isTypeSupported(t));
  const rec = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
  const chunks = [];
  rec.ondataavailable = e => e.data.size && chunks.push(e.data);
  const stopped = new Promise(r => { rec.onstop = r; });
  rec.start(250);
  await v.play();
  await new Promise(r => {
    const tick = () => (v.currentTime >= end || v.ended ? r() : requestAnimationFrame(tick));
    tick();
  });
  v.pause(); rec.stop(); await stopped;
  return new Blob(chunks, { type: "video/webm" });
}

/** Returns { blob, method }. start/end in seconds of the source video. */
export async function exportClip({ file, url, key, start, end, onStatus = () => {} }) {
  if (file && file.size <= MAX_WASM_BYTES) {
    try { return { blob: await withFFmpeg(file, key, start, end, onStatus), method: "ffmpeg.wasm" }; }
    catch (e) { console.warn("ffmpeg.wasm export failed, falling back to recording", e); }
  }
  return { blob: await withRecorder(url, start, end, onStatus), method: "MediaRecorder" };
}

export function download(blob, name) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}
