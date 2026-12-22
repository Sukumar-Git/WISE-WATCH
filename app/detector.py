"""The YOLO model, loaded once at startup, plus one tracker per camera.

The tracker gives every object an ID, so one bike that stays in view for
20 seconds counts as one bike, not 60.
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from . import gpu

os.environ.setdefault("YOLO_OFFLINE", "1")  # never try to download anything at run time
os.environ.setdefault("YOLO_VERBOSE", "False")

log = logging.getLogger("wisewatch.detector")


MODEL_DIR = Path(__file__).resolve().parent.parent / "models"
SIZES = {"small": "yolo26n.pt", "medium": "yolo26s.pt", "large": "yolo26m.pt"}
LABELS = {"yolo26n.pt": "YOLO26n (small)", "yolo26s.pt": "YOLO26s (medium)", "yolo26m.pt": "YOLO26m (large)",
          "yolo11n.pt": "YOLO11n (small)", "yolo11s.pt": "YOLO11s (medium)", "yolo11m.pt": "YOLO11m (large)"}
# What "auto" tries, best first, until one is quick enough for all the cameras: (size, picture width)
GPU_LADDER = [("large", 960), ("large", 640), ("medium", 640), ("small", 640)]
CPU_LADDER = [("medium", 640), ("small", 640)]


def pick_device(wanted: str = "auto") -> str:
    """"auto" is the NVIDIA graphics card if there is one this computer can use, else the processor."""
    wanted = str(wanted).strip().lower()
    if wanted == "cpu" or gpu.lost():
        return "cpu"
    try:
        import torch
        if torch.cuda.is_available():
            return "0" if wanted in ("auto", "") else wanted
    except Exception:
        log.warning("Could not look for a graphics card", exc_info=True)
    if wanted != "auto":
        log.warning("model.device is %s, but no usable NVIDIA card was found: using the processor", wanted)
    return "cpu"


class Detector:
    """weights can be a .pt path, or "auto": try the medium model (more accurate) and
    drop to the small one if this computer is too slow for it."""

    def __init__(self, weights: Path | str, confidence: float = 0.35, image_size: int | str = 640,
                 device: str = "cpu", classes: list[str] | None = None, budget_ms: float = 140,
                 class_confidence: dict[str, float] | None = None):
        self.choice_note = ""
        # stricter bar for things the model often invents (a rock as a "dog"): {class name: minimum confidence}
        self.class_confidence = {str(k).lower(): float(v) for k, v in (class_confidence or {}).items()}
        # on a graphics card, 16-bit numbers are about as exact and much quicker
        self.speed = {} if device == "cpu" else {"quantize": 16}
        auto_size = str(image_size).lower() == "auto"
        self._auto_size = auto_size
        choice = str(weights).lower()
        self._auto = choice == "auto"
        if self._auto:
            weights, image_size = self._pick(None if auto_size else int(image_size), device, budget_ms)
        else:
            if choice in SIZES:
                weights = MODEL_DIR / SIZES[choice]
            image_size = (640 if device == "cpu" else 960) if auto_size else int(image_size)
        weights = Path(weights)
        if not weights.exists():
            raise FileNotFoundError(
                f"Model weights not found at {weights}. Put your YOLO .pt file there "
                f"or change model.weights in config.yaml.")
        try:  # stop Ultralytics from phoning home
            from ultralytics import settings as ul_settings
            ul_settings.update({"sync": False})
        except Exception:
            pass

        self._classes = classes
        self._load(weights)
        self.confidence = confidence
        self.image_size = image_size
        self.device = device
        self._lock = threading.Lock()
        # one warm-up run so the first real frame is not slow
        self.detect(np.zeros((image_size, image_size, 3), dtype=np.uint8))

    def _load(self, weights: Path):
        from ultralytics import YOLO
        log.info("Loading YOLO model from %s", weights)
        self.model = YOLO(str(weights))
        self.names: dict[int, str] = {int(k): str(v).lower() for k, v in self.model.names.items()}
        self.keep = {i for i, n in self.names.items() if (not self._classes or n in self._classes)}
        self.weights = weights
        # Ultralytics' own size letters (n, s, m), with WiseWatch's setting name beside them
        self.label = LABELS.get(weights.name, weights.stem)

    def to_cpu(self):
        """The graphics card failed (see gpu.py): carry on with the processor, on "auto" with the quickest model."""
        small = MODEL_DIR / SIZES["small"]
        self.device, self.speed = "cpu", {}
        if self._auto_size:
            self.image_size = 640
        self._load(small if self._auto and small.exists() else self.weights)

    def _pick(self, image_size: int | None, device: str, budget_ms: float) -> tuple[Path, int]:
        """The most accurate (model, picture width) that this computer checks within budget_ms a frame."""
        ladder = CPU_LADDER if device == "cpu" else GPU_LADDER
        if image_size:      # a width set in config.yaml is kept
            ladder = [(size, image_size) for size in dict.fromkeys(s for s, _ in ladder)]
        ladder = [(MODEL_DIR / SIZES[s], w) for s, w in ladder if (MODEL_DIR / SIZES[s]).exists()]
        if not ladder:
            return MODEL_DIR / SIZES["small"], image_size or 640
        for path, width in ladder[:-1]:
            try:
                ms = self._time(path, width, device)
            except Exception:      # for example: not enough memory on the card
                log.warning("Could not time %s at %d", path.stem, width, exc_info=True)
                continue
            log.info("%s at %d takes %.0f ms a frame here (limit %.0f ms)", path.stem, width, ms, budget_ms)
            if ms <= budget_ms:
                return path, width
        log.info("Using the quickest model, so that every camera stays live")
        return ladder[-1]

    def _time(self, path: Path, width: int, device: str) -> float:
        import time
        from ultralytics import YOLO
        m = YOLO(str(path))
        img = np.random.randint(0, 255, (width * 9 // 16, width, 3), dtype=np.uint8)
        run = lambda: m.predict(img, imgsz=width, device=device, verbose=False, **self.speed)  # noqa: E731
        for _ in range(3):
            run()       # warm-up
        times = []
        for _ in range(5):
            t = time.perf_counter()
            run()
            times.append((time.perf_counter() - t) * 1000)
        return sorted(times)[2]

    @property
    def class_names(self) -> list[str]:
        """The classes we keep (all of them if config classes is empty)."""
        return [n for i, n in self.names.items() if i in self.keep]

    def detect(self, frame: np.ndarray):
        """Returns an Ultralytics Boxes object (on CPU, numpy) for one frame."""
        return self.detect_many([frame])[0]

    def detect_many(self, frames: list[np.ndarray]) -> list:
        """The same for a few frames of one video in one go, which is much quicker per frame on a CPU."""
        with self._lock:
            found = gpu.run(self, lambda: [r.boxes.cpu().numpy() for r in self.model.predict(
                frames, conf=self.confidence, imgsz=self.image_size, device=self.device, verbose=False, **self.speed)])
        return [self._wanted(boxes) for boxes in found]

    def _wanted(self, boxes):
        """Only the kinds of things we keep, and only when the model is sure enough."""
        if len(boxes) and len(self.keep) != len(self.names):
            mask = np.array([int(c) in self.keep for c in boxes.cls])
            boxes = boxes[mask]
        if len(boxes) and self.class_confidence:
            ok = np.array([float(c) >= self.class_confidence.get(self.names.get(int(k), ""), 0.0)
                           for c, k in zip(boxes.conf, boxes.cls)])
            boxes = boxes[ok]
        return boxes


class SimpleIoUTracker:
    """Backup tracker, used only if the Ultralytics ByteTrack import ever fails."""

    def __init__(self, max_lost: int = 15, iou_thresh: float = 0.3):
        self.next_id = 1
        self.tracks: dict[int, dict] = {}
        self.max_lost = max_lost
        self.iou_thresh = iou_thresh

    @staticmethod
    def _iou(a, b):
        x1, y1 = max(a[0], b[0]), max(a[1], b[1])
        x2, y2 = min(a[2], b[2]), min(a[3], b[3])
        inter = max(0, x2 - x1) * max(0, y2 - y1)
        union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
        return inter / union if union > 0 else 0.0

    def update(self, boxes, img=None):
        out = []
        xyxy = boxes.xyxy if len(boxes) else np.zeros((0, 4))
        used = set()
        for tid, tr in list(self.tracks.items()):
            best, best_iou = None, self.iou_thresh
            for i, b in enumerate(xyxy):
                if i in used or int(boxes.cls[i]) != tr["cls"]:
                    continue
                v = self._iou(tr["box"], b)
                if v > best_iou:
                    best, best_iou = i, v
            if best is None:
                tr["lost"] += 1
                if tr["lost"] > self.max_lost:
                    del self.tracks[tid]
                continue
            used.add(best)
            tr.update(box=xyxy[best], lost=0)
            out.append([*xyxy[best], tid, float(boxes.conf[best]), int(boxes.cls[best]), best])
        for i, b in enumerate(xyxy):
            if i in used:
                continue
            tid = self.next_id; self.next_id += 1
            self.tracks[tid] = {"box": b, "cls": int(boxes.cls[i]), "lost": 0}
            out.append([*b, tid, float(boxes.conf[i]), int(boxes.cls[i]), i])
        return np.array(out, dtype=float) if out else np.zeros((0, 8))


def make_tracker(fps: float, seconds_to_remember: float = 4.0):
    """ByteTrack (built into Ultralytics), tuned for a low frame rate."""
    buffer = max(5, int(round(fps * seconds_to_remember)))
    try:
        from ultralytics.trackers.byte_tracker import BYTETracker
        args = SimpleNamespace(tracker_type="bytetrack", track_high_thresh=0.25, track_low_thresh=0.1,
                               new_track_thresh=0.3, track_buffer=buffer, match_thresh=0.8, fuse_score=True)
        try:
            return BYTETracker(args)
        except TypeError:  # older Ultralytics versions also want frame_rate
            return BYTETracker(args, frame_rate=30)
    except Exception as exc:  # pragma: no cover - only if Ultralytics changes
        log.warning("ByteTrack not available (%s). Using the simple backup tracker.", exc)
        return SimpleIoUTracker(max_lost=buffer)
