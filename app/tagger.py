"""A wider object list: 4,585 everyday things (jacket, helmet, ladder, umbrella, dog ...).

The main model knows 80 kinds of things. To answer searches for anything else, WiseWatch also
runs YOLOE's prompt-free model (bundled, offline) in the background:

  * on each new sighting, it looks at the object's own picture and stores what it sees there
    as tags ("jacket", "hat", "backpack"), so "man with a hat" can be searched later
  * "Look closer" scans recent saved pictures for one word, for things nobody tracked

These tags are less sure than the main model's labels. The dashboard says so.
"""
from __future__ import annotations

import logging
import queue
import re
import threading
from pathlib import Path

import cv2
import numpy as np

from . import gpu

log = logging.getLogger("wisewatch.tagger")

MODEL = Path(__file__).resolve().parent.parent / "models" / "yoloe-11s-seg-pf.pt"

# words in the model's list that describe a place, weather or an idea rather than a thing you would search for
SKIP = {
    "person", "people", "man", "woman", "adult", "community", "snowfield", "snow", "hail", "action", "activity",
    "add", "adjust", "aid", "act", "adaptation", "adventure", "road", "street", "floor", "ground", "wall", "sky",
    "building", "city", "town", "night", "day", "light", "shadow", "image", "photo", "picture", "screen",
    "basketball court", "tennis court", "field", "grass", "lawn", "path", "walkway", "sidewalk", "pavement",
    "parking lot", "parking", "plaza", "square", "park", "area", "scene", "view", "space", "surface", "pattern",
    "texture", "color", "white", "black", "red", "blue", "green", "fog", "rain", "weather", "tour bus",
}


# Tags stored on each sighting are kept to things people actually search CCTV for. The model's list
# is huge and loose ("ski jacket", "rock climber"), so a label is kept only when it, or its last
# word, is in this list: "ski jacket" and "leather jacket" are both stored as "jacket".
USEFUL = {
    "hat", "cap", "helmet", "hood", "hoodie", "backpack", "bag", "handbag", "luggage", "umbrella", "jacket",
    "coat", "raincoat", "vest", "sweater", "shirt", "t-shirt", "dress", "shorts", "jeans", "scarf", "glasses",
    "sunglasses", "mask", "boot", "uniform", "dog", "cat", "bird", "horse", "cow", "goat", "sheep", "monkey",
    "bottle", "cup", "phone", "laptop", "book", "box", "package", "ladder", "broom", "toolbox", "crate", "barrel",
    "bin", "cart", "trolley", "shopping bag", "shopping cart", "basket", "cooler", "baby carriage", "wheelchair",
    "crutch", "cane", "skateboard", "scooter", "tricycle", "bicycle", "motorcycle", "stick", "pole", "flag",
    "banner", "bouquet", "balloon", "ball", "football", "guitar", "camera", "tripod", "drone", "kite", "knife",
    "baseball bat", "car", "taxi", "van", "bus", "truck", "ambulance", "police car", "fire truck", "tractor",
    "trailer", "rickshaw",
}


VEHICLE_WORDS = {"car", "taxi", "van", "bus", "truck", "ambulance", "police car", "fire truck", "tractor", "trailer",
                 "rickshaw", "motorcycle", "bicycle", "scooter", "tricycle"}


def useful(label: str) -> str | None:
    label = norm(label)
    if label in USEFUL:
        return label
    head = label.rsplit(" ", 1)[-1]
    return head if head in USEFUL and head != label else None


def norm(word: str) -> str:
    return re.sub(r"\s+", " ", word.strip().lower())


class Tagger:
    def __init__(self, conf: float = 0.4, min_area: float = 0.06, enabled: bool = True):
        self.conf = conf
        self.min_area = min_area
        self.ready = False
        self.error: str | None = None
        self.vocab: set[str] = set()
        self._lock = threading.Lock()
        self._q: queue.Queue = queue.Queue(maxsize=300)
        self._seen: dict[str, list] = {}  # snapshot path -> what the scan saw, so a second search is instant
        self.on_tags = None  # callback(event_id, tags)
        if not enabled:
            self.error = "turned off in config.yaml"
            return
        try:
            if not MODEL.exists():
                raise FileNotFoundError(f"missing {MODEL.name} in models")
            from ultralytics import YOLO
            from .detector import pick_device
            self.device = pick_device()
            self.model = YOLO(str(MODEL))
            self.names = {int(k): norm(v) for k, v in self.model.names.items()}
            self.vocab = set(self.names.values())
            self._detect(np.zeros((320, 320, 3), np.uint8), 320)
            self.ready = True
            threading.Thread(target=self._worker, name="tagger", daemon=True).start()
        except Exception as exc:
            self.error = str(exc)
            log.warning("Wider object list is off: %s", exc)

    # ------------------------------------------------------------------
    def to_cpu(self):
        """The graphics card failed (see gpu.py)."""
        from ultralytics import YOLO
        self.model, self.device = YOLO(str(MODEL)), "cpu"

    def knows(self, word: str) -> bool:
        w = norm(word)
        return w in self.vocab and w not in SKIP

    def _detect(self, img: np.ndarray, imgsz: int) -> list[tuple[str, float, tuple]]:
        with self._lock:
            boxes = gpu.run(self, lambda: self.model.predict(img, imgsz=imgsz, conf=min(self.conf, 0.3), device=self.device,
                                                             verbose=False)[0].boxes.cpu())
        out = []
        for c, s, b in zip(boxes.cls.tolist(), boxes.conf.tolist(), boxes.xyxy.tolist()):
            out.append((self.names.get(int(c), str(c)), float(s), tuple(int(v) for v in b)))
        return out

    def tags_for(self, crop: np.ndarray, skip: str | None = None) -> list[str]:
        """Things seen inside one object's picture."""
        if not self.ready or crop is None or crop.size == 0:
            return []
        h, w = crop.shape[:2]
        area = float(h * w) or 1.0
        best: dict[str, float] = {}
        for name, conf, (x1, y1, x2, y2) in self._detect(crop, 320):
            name = useful(name)
            if conf < self.conf or not name or name == skip:
                continue
            if skip in VEHICLE_WORDS and name in VEHICLE_WORDS:
                continue  # a vehicle's "kind" is the main model's job; the wider list mixes up vans and buses
            if (x2 - x1) * (y2 - y1) / area < self.min_area:
                continue
            best[name] = max(best.get(name, 0.0), conf)
        return [n for n, _ in sorted(best.items(), key=lambda kv: -kv[1])][:6]

    # background tagging of new sightings ---------------------------------
    def submit(self, event_id: int, crop: np.ndarray, skip: str | None = None):
        if not self.ready:
            return
        try:
            self._q.put_nowait((event_id, crop, skip))
        except queue.Full:
            pass  # busy: skip this one rather than fall behind the cameras

    def _worker(self):
        while True:
            event_id, crop, skip = self._q.get()
            try:
                tags = self.tags_for(crop, skip)
                if self.on_tags:
                    self.on_tags(event_id, tags)
            except Exception:
                log.debug("tagging failed", exc_info=True)

    # on-demand scan ----------------------------------------------------------
    def scan(self, word: str, snapshots: list[tuple[int, Path]], time_limit: float = 12.0) -> dict[int, tuple]:
        """Look for one word in saved pictures. Returns {event_id: (confidence, box as fractions)}."""
        import time
        w = norm(word)
        found: dict[int, tuple] = {}
        if not self.ready or w not in self.vocab:
            return found
        t0 = time.time()
        for eid, path in snapshots:
            key = str(path)
            if key not in self._seen:
                if time.time() - t0 > time_limit:
                    break
                img = cv2.imread(key)
                if img is None:
                    self._seen[key] = []
                    continue
                h, wd = img.shape[:2]
                self._seen[key] = [(n, c, (b[0] / wd, b[1] / h, b[2] / wd, b[3] / h))
                                   for n, c, b in self._detect(img, 480)]
            hits = [(c, b) for n, c, b in self._seen[key] if n == w and c >= self.conf]
            if hits:
                found[eid] = max(hits)
        return found
