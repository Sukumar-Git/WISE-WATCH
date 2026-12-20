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

os.environ.setdefault("YOLO_OFFLINE", "1")  # never try to download anything at run time
os.environ.setdefault("YOLO_VERBOSE", "False")

log = logging.getLogger("wisewatch.detector")


MODEL_DIR = Path(__file__).resolve().parent.parent / "models"
SIZES = {"small": "yolo11n.pt", "medium": "yolo11s.pt", "large": "yolo11m.pt"}


class Detector:
    """weights can be a .pt path, or "auto": try the medium model (more accurate) and
    drop to the small one if this computer is too slow for it."""

    def __init__(self, weights: Path | str, confidence: float = 0.35, image_size: int = 640,
                 device: str = "cpu", classes: list[str] | None = None, budget_ms: float = 140,
                 class_confidence: dict[str, float] | None = None):
        self.choice_note = ""
        # stricter bar for things the model often invents (a rock as a "dog"): {class name: minimum confidence}
        self.class_confidence = {str(k).lower(): float(v) for k, v in (class_confidence or {}).items()}
        if str(weights).lower() in ("auto", *SIZES):
            weights = self._pick(str(weights).lower(), image_size, device, budget_ms)
        weights = Path(weights)
        if not weights.exists():
            raise FileNotFoundError(
                f"Model weights not found at {weights}. Put your YOLO .pt file there "
                f"or change model.weights in config.yaml.")
        from ultralytics import YOLO  # imported here so the rest of the app loads fast

        try:  # stop Ultralytics from phoning home
            from ultralytics import settings as ul_settings
            ul_settings.update({"sync": False})
        except Exception:
            pass

        log.info("Loading YOLO model from %s (once)", weights)
        self.model = YOLO(str(weights))
        self.names: dict[int, str] = {int(k): str(v).lower() for k, v in self.model.names.items()}
        self.confidence = confidence
        self.image_size = image_size
        self.device = device
        self.keep = {i for i, n in self.names.items() if (not classes or n in classes)}
        self._lock = threading.Lock()
        # one warm-up run so the first real frame is not slow
        self.detect(np.zeros((image_size, image_size, 3), dtype=np.uint8))
        self.weights = weights
        # Ultralytics' own size letters (n, s, m), with WiseWatch's setting name beside them
        self.label = {"yolo11n.pt": "YOLO11n (small)", "yolo11s.pt": "YOLO11s (medium)",
                      "yolo11m.pt": "YOLO11m (large)"}.get(weights.name, weights.stem)

    @staticmethod
    def _pick(choice: str, image_size: int, device: str, budget_ms: float) -> Path:
        if choice in SIZES:
            return MODEL_DIR / SIZES[choice]
        medium, small = MODEL_DIR / SIZES["medium"], MODEL_DIR / SIZES["small"]
        if not medium.exists():
            return small
        try:
            import time
            from ultralytics import YOLO
            m = YOLO(str(medium))
            img = np.random.randint(0, 255, (image_size * 9 // 16, image_size, 3), dtype=np.uint8)
            m.predict(img, imgsz=image_size, device=device, verbose=False)  # warm-up
            t = time.perf_counter()
            for _ in range(3):
                m.predict(img, imgsz=image_size, device=device, verbose=False)
            ms = (time.perf_counter() - t) / 3 * 1000
            log.info("Medium model takes %.0f ms a frame here (limit %.0f ms)", ms, budget_ms)
            if ms > budget_ms and small.exists():
                log.info("This computer is a bit slow for it, so WiseWatch uses the small model")
                return small
        except Exception:
            log.warning("Could not time the medium model, using the small one", exc_info=True)
            return small
        return medium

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
            results = self.model.predict(frames, conf=self.confidence, imgsz=self.image_size,
                                         device=self.device, verbose=False)
        return [self._wanted(r.boxes.cpu().numpy()) for r in results]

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
