"""Performance check: index 10 minutes of video at 1 frame a second in under 2 minutes.

    python scripts/perf.py                  # server + browser, 10 minutes of video
    python scripts/perf.py --skip-browser   # server only
    python scripts/perf.py --backend wasm   # force WebAssembly in the browser (no GPU)

Both ways WiseWatch indexes a recording are timed, with the same code the app uses:
- server:  app/pipeline.py CameraWorker (YOLO11 + ByteTrack + colours, plates, tags, snapshots, SQLite),
           which is what "Your videos" runs after an upload
- browser: static/r1/indexer.js buildIndex (YOLO11n in ONNX Runtime Web), the detector that Alerts & reports also uses

The test video is made once from the sample clips, looped to the asked length, and kept in data/perf/.
Model loading is timed separately: it happens once per start, not once per video.
The exit code is 0 when every measured way is under the limit, 1 when one is not.
Results are printed and saved to docs/perf-results.json.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import os
import platform
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
SAMPLES = ["courtyard.mp4", "main_gate.mp4"]
SIZE = (768, 432)
VIDEO_FPS = 10
BROWSERS = ("chrome", "msedge", None)   # an installed Chrome or Edge, else Playwright's own Chromium


def make_video(minutes: float) -> Path:
    """The sample clips, one after the other and looped, as a WebM that both OpenCV and browsers can read."""
    import cv2
    out = ROOT / "data" / "perf" / f"perf_{minutes:g}min.webm"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name("part_" + out.name)
    print(f"Making a {minutes:g}-minute test video from the samples (once)...", flush=True)
    writer = cv2.VideoWriter(str(part), cv2.VideoWriter_fourcc(*"VP80"), VIDEO_FPS, SIZE)
    if not writer.isOpened():
        raise RuntimeError("OpenCV could not open a VP8 video writer")
    need, done = int(minutes * 60 * VIDEO_FPS), 0
    while done < need:
        before = done
        for name in SAMPLES:
            cap = cv2.VideoCapture(str(ROOT / "samples" / name))
            step = (cap.get(cv2.CAP_PROP_FPS) or 25) / VIDEO_FPS
            i, nxt = 0, 0.0
            while done < need and cap.grab():
                if i >= nxt:
                    ok, frame = cap.retrieve()
                    if ok:
                        writer.write(cv2.resize(frame, SIZE))
                        done += 1
                    nxt += step
                i += 1
            cap.release()
        if done == before:
            raise RuntimeError("The sample videos in samples/ could not be read")
    writer.release()
    part.replace(out)
    return out


def index_on_server(video: Path, fps: float) -> dict:
    """Runs the upload pipeline on the video, into a throw-away database."""
    from app.config import Camera, load_settings
    from app.db import Database
    from app.detector import Detector, pick_device
    from app.pipeline import CameraWorker
    from app.plates import PlateReader
    from app.tagger import Tagger

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        s = load_settings()
        s.raw["storage"] = {"database": f"{tmp}/perf.db", "snapshots": f"{tmp}/snapshots"}
        t = time.perf_counter()
        det = Detector(s.weights, confidence=float(s.get("model", "confidence", default=0.35)),
                       image_size=s.get("model", "image_size", default="auto"),
                       device=pick_device(s.get("model", "device", default="auto")),
                       classes=s.get("model", "classes", default=[]) or None,
                       budget_ms=float(s.get("model", "auto_limit_ms", default=140)))
        plates = PlateReader() if s.get("features", "number_plates", default=True) else None
        tagger = Tagger() if s.get("features", "wider_object_list", default=True) else None
        load_s = time.perf_counter() - t
        db = Database(s.db_path)
        worker = CameraWorker(Camera(id="perf", name="Perf", source=str(video), loop=False), s, db, det,
                              lambda kind, data: None, realtime=False, source_tag="upload",
                              start_time=time.time(), loop=False, fps=fps, plates=plates, tagger=tagger)
        t = time.perf_counter()
        worker.run()
        seconds = time.perf_counter() - t
        if worker.status != "finished":
            raise RuntimeError(f"Indexing stopped early: {worker.error or worker.status}")
        res = {"way": "server", "model": det.label, "backend": f"PyTorch {det.device}", "frames": worker.processed,
               "found": db.one("SELECT COUNT(*) n FROM events")["n"], "found_what": "sightings",
               "load_seconds": round(load_s, 1), "seconds": round(seconds, 1)}
        db.close()
        return res


class _Files(http.server.SimpleHTTPRequestHandler):
    """Serves static/ and the test video on this computer only. The page is isolated so WASM may use threads
    only if the real app allows it: no extra headers are added, so the numbers match the app."""
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".mjs": "text/javascript", ".js": "text/javascript", ".wasm": "application/wasm"}

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<!doctype html><title>WiseWatch perf</title>")
            return
        super().do_GET()


SILENT = ("--mute-audio", "--disable-speech-synthesis-api")     # a test browser never beeps or speaks alerts out loud


def launch_browser(p, args=()):
    """An installed Chrome or Edge first (nothing to download), then Playwright's Chromium."""
    last = None
    for channel in BROWSERS:
        try:
            return p.chromium.launch(channel=channel, args=[*SILENT, *args])
        except Exception as exc:
            last = exc
    raise RuntimeError("No browser found. Install Chrome or Edge, or run: python -m playwright install chromium") from last


BROWSER_JS = """async ([video, fps, backend]) => {
  if (backend === "wasm") Object.defineProperty(navigator, "gpu", { value: undefined });
  const det = await import("/static/r1/detector.js");
  const { buildIndex } = await import("/static/r1/indexer.js");
  const t0 = performance.now();
  const got = await det.loadDetector();
  const load = (performance.now() - t0) / 1000;
  const url = URL.createObjectURL(await (await fetch(video)).blob());
  const ix = await buildIndex(url, { sampleFps: fps });
  return { backend: got.backend, load, seconds: ix.indexMs / 1000, frames: ix.frames, found: ix.t.length, duration: ix.duration };
}"""


def index_in_browser(video: Path, fps: float, backend: str) -> dict:
    from playwright.sync_api import sync_playwright
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Files, directory=str(ROOT)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            browser = launch_browser(p, ["--enable-unsafe-webgpu", "--ignore-gpu-blocklist"])
            page = browser.new_page()
            page.set_default_timeout(0)
            page.goto(f"http://127.0.0.1:{srv.server_address[1]}/")
            r = page.evaluate(BROWSER_JS, ["/" + video.relative_to(ROOT).as_posix(), fps, backend])
            version = browser.version
            browser.close()
    finally:
        srv.shutdown()
    names = {"webgpu": "WebGPU", "wasm": "WebAssembly"}
    return {"way": "browser", "model": "YOLO11n (ONNX)", "backend": f"{names[r['backend']]}, Chromium {version.split('.')[0]}",
            "frames": r["frames"], "found": r["found"], "found_what": "detections",
            "load_seconds": round(r["load"], 1), "seconds": round(r["seconds"], 1)}


def verdict(result: dict, minutes: float, limit: float) -> dict:
    """Adds speed and pass/fail to one measurement."""
    s = max(result["seconds"], 1e-6)
    return {**result, "frames_per_second": round(result["frames"] / s, 1),
            "times_faster_than_real_time": round(minutes * 60 / s, 1), "pass": result["seconds"] < limit}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Times how long WiseWatch takes to index a recording.")
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--fps", type=float, default=1, help="frames checked per second of video")
    ap.add_argument("--limit", type=float, default=120, help="most seconds allowed")
    ap.add_argument("--backend", choices=["auto", "wasm"], default="auto", help="browser backend")
    ap.add_argument("--skip-browser", action="store_true")
    ap.add_argument("--skip-server", action="store_true")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "perf-results.json")
    a = ap.parse_args(argv)
    video = make_video(a.minutes)
    print(f"Indexing {a.minutes:g} minutes of video at {a.fps:g} frame(s) a second. Limit: {a.limit:g} s\n", flush=True)
    ways = [] if a.skip_server else [lambda: index_on_server(video, a.fps)]
    if not a.skip_browser:
        ways.append(lambda: index_in_browser(video, a.fps, a.backend))
    runs = []
    for way in ways:
        r = verdict(way(), a.minutes, a.limit)
        runs.append(r)
        print(f"  {'PASS' if r['pass'] else 'FAIL'}  {r['way']:<8}{r['seconds']:>7.1f} s   {r['frames']} frames, "
              f"{r['frames_per_second']} frames/s, {r['found']} {r['found_what']}   "
              f"[{r['model']}, {r['backend']}; model load {r['load_seconds']} s]", flush=True)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps({
        "when": time.strftime("%Y-%m-%d %H:%M"), "video_minutes": a.minutes, "index_fps": a.fps, "limit_seconds": a.limit,
        "computer": {"system": f"{platform.system()} {platform.release()}", "cpu": platform.processor(),
                     "cpu_threads": os.cpu_count()},
        "runs": runs}, indent=1) + "\n", encoding="utf-8")
    ok = bool(runs) and all(r["pass"] for r in runs)
    print(f"\n{'PASS' if ok else 'FAIL'}: saved to {a.out}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
