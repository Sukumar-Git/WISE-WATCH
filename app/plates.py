"""Number plate reading for cars, bikes, buses and trucks.

Two small free models, both bundled in models/plates (nothing downloads at run time):
  1. a YOLOv9-tiny plate finder (open-image-models) finds the plate inside the vehicle's box
  2. a plate reader (fast-plate-ocr, CCT "global" model) turns the plate picture into letters

Plates must be big and sharp enough to read: on a normal CCTV picture a plate is often only
a few pixels tall, and then WiseWatch simply records no plate instead of guessing.
"""
from __future__ import annotations

import logging
import re
import threading
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger("wisewatch.plates")

VEHICLES = {"car", "motorcycle", "bus", "truck"}
MODEL_DIR = Path(__file__).resolve().parent.parent / "models" / "plates"
FINDER = MODEL_DIR / "yolo-v9-t-384-license-plates-end2end.onnx"
READER = MODEL_DIR / "cct_s_v2_global.onnx"
READER_CFG = MODEL_DIR / "cct_s_v2_global_plate_config.yaml"


def clean_plate(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


class PlateReader:
    def __init__(self, min_conf: float = 0.8, min_plate_px: int = 11):
        self.min_conf = min_conf
        self.min_plate_px = min_plate_px
        self.ready = False
        self.error: str | None = None
        self._lock = threading.Lock()
        try:
            for p in (FINDER, READER, READER_CFG):
                if not p.exists():
                    raise FileNotFoundError(f"missing {p.name} in models/plates")
            from fast_plate_ocr import LicensePlateRecognizer
            from open_image_models import create_detector
            self.finder = create_detector(str(FINDER), backend="yolo_v9", class_labels=["License Plate"],
                                          conf_thresh=0.3, providers=["CPUExecutionProvider"])
            self.reader = LicensePlateRecognizer(onnx_model_path=str(READER), plate_config_path=str(READER_CFG),
                                                 device="cpu")
            self.ready = True
        except Exception as exc:  # plate reading is optional: the rest of WiseWatch keeps working
            self.error = str(exc)
            log.warning("Number plate reading is off: %s", exc)

    def find(self, img: np.ndarray) -> list[tuple[float, tuple[int, int, int, int]]]:
        """Plates in a BGR picture: [(confidence, (x1, y1, x2, y2)), ...], best first."""
        if not self.ready or img is None or img.size == 0:
            return []
        with self._lock:
            res = self.finder.predict(img)
        out = []
        for d in res or []:
            b = d.bounding_box
            out.append((float(d.confidence), (int(b.x1), int(b.y1), int(b.x2), int(b.y2))))
        return sorted(out, reverse=True)

    def read_plate(self, plate_img: np.ndarray) -> tuple[str, float]:
        """Letters on one plate picture (BGR) and how sure the reader is (0-1)."""
        rgb = cv2.cvtColor(plate_img, cv2.COLOR_BGR2RGB)
        with self._lock:
            pred = self.reader.run([rgb], return_confidence=True)[0]
        text = clean_plate(pred.plate)
        probs = np.asarray(pred.char_probs, dtype=float)
        conf = float(probs[: max(1, len(text))].mean()) if len(probs) else 0.0
        return text, conf

    def read(self, img: np.ndarray) -> dict | None:
        """Find and read the best plate in a picture (usually one vehicle's box).
        Returns {"plate", "conf", "box"} or None when nothing readable was found."""
        for det_conf, (x1, y1, x2, y2) in self.find(img)[:2]:
            if y2 - y1 < self.min_plate_px:
                continue  # too few pixels to read honestly
            h, w = img.shape[:2]
            px, py = int((x2 - x1) * 0.06), int((y2 - y1) * 0.12)
            crop = img[max(0, y1 - py):min(h, y2 + py), max(0, x1 - px):min(w, x2 + px)]
            if crop.size == 0:
                continue
            text, conf = self.read_plate(crop)
            if len(text) >= 4 and conf >= self.min_conf:
                return {"plate": text, "conf": round(conf * min(1.0, det_conf + 0.3), 3), "box": (x1, y1, x2, y2)}
        return None
