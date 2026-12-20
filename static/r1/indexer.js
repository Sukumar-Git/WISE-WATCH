// Builds the detection index for one video: seek through it at a fixed step, detect, track.
import { detect } from "./detector.js";
import { Tracker } from "./tracker.js";
import { toColumns } from "./search.js";

function seek(video, t) {
  return new Promise((resolve, reject) => {
    const done = () => { video.removeEventListener("seeked", done); video.removeEventListener("error", fail); resolve(); };
    const fail = () => { video.removeEventListener("seeked", done); reject(video.error || new Error("Video seek failed")); };
    video.addEventListener("seeked", done);
    video.addEventListener("error", fail);
    video.currentTime = t;
  });
}

export function loadVideo(url) {
  return new Promise((resolve, reject) => {
    const v = document.createElement("video");
    v.muted = true; v.preload = "auto"; v.playsInline = true; v.crossOrigin = "anonymous";
    v.onloadeddata = () => resolve(v);
    v.onerror = () => reject(new Error("This browser cannot play that video file"));
    v.src = url;
  });
}

/**
 * url: object URL of the video. Returns { duration, width, height, sampleFps, t, cls, track, conf, x, y, w, h }.
 * onProgress(fraction, framesDone, framesTotal). signal: AbortSignal to stop.
 */
export async function buildIndex(url, { sampleFps = 4, conf = 0.35, onProgress = () => {}, signal } = {}) {
  const video = await loadVideo(url);
  const { duration, videoWidth: W, videoHeight: H } = video;
  const step = 1 / sampleFps;
  const total = Math.max(1, Math.floor(duration / step) + 1);
  const tracker = new Tracker();
  const rows = [];
  const started = performance.now();
  const at = k => Math.min(k * step, Math.max(0, duration - 0.05));
  await seek(video, at(0));
  for (let k = 0; k < total; k++) {
    if (signal?.aborted) throw new DOMException("Stopped", "AbortError");
    const t = at(k);
    // detect() copies the picture before it first waits, so the video can move on to the next one meanwhile
    const [dets] = await Promise.all([detect(video, W, H, { conf }), k + 1 < total ? seek(video, at(k + 1)) : null]);
    tracker.update(t, dets);
    for (const d of dets) rows.push({ t, ...d });
    onProgress((k + 1) / total, k + 1, total);
  }
  video.removeAttribute("src"); video.load();
  return {
    duration, width: W, height: H, sampleFps, frames: total,
    indexMs: Math.round(performance.now() - started), ...toColumns(rows),
  };
}
