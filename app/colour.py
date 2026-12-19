"""Finds the main colour of an object from its box. Simple HSV check, no extra model."""
from __future__ import annotations

import cv2
import numpy as np

COLOURS = ["red", "orange", "yellow", "green", "blue", "purple", "pink",
           "brown", "white", "grey", "black"]
CHROMATIC = {"red", "orange", "yellow", "green", "blue", "purple", "pink", "brown"}

# Words people type -> the colour name we store
COLOUR_WORDS = {
    "red": "red", "maroon": "red", "crimson": "red",
    "orange": "orange",
    "yellow": "yellow", "golden": "yellow", "gold": "yellow",
    "green": "green",
    "blue": "blue", "navy": "blue", "cyan": "blue", "teal": "blue",
    "purple": "purple", "violet": "purple",
    "pink": "pink",
    "brown": "brown",
    "white": "white", "silver": "grey",
    "grey": "grey", "gray": "grey",
    "black": "black", "dark": "black",
}


def _pixel_labels(hsv: np.ndarray) -> np.ndarray:
    """Gives every pixel a colour index into COLOURS."""
    h = hsv[..., 0].astype(np.int16)
    s = hsv[..., 1].astype(np.int16)
    v = hsv[..., 2].astype(np.int16)
    lab = np.full(h.shape, COLOURS.index("grey"), dtype=np.int8)

    chroma = (s >= 60) & (v >= 50)
    hue_idx = np.select(
        [(h < 8) | (h >= 170), h < 20, h < 34, h < 85, h < 128, h < 150, h < 170],
        [COLOURS.index(c) for c in ["red", "orange", "yellow", "green", "blue", "purple", "pink"]],
        default=COLOURS.index("red"),
    ).astype(np.int8)
    lab[chroma] = hue_idx[chroma]

    # dark orange/red with medium brightness reads as brown
    brown = chroma & (h >= 5) & (h < 25) & (v < 150)
    lab[brown] = COLOURS.index("brown")

    lab[(s < 60) & (v >= 185)] = COLOURS.index("white")
    lab[v < 50] = COLOURS.index("black")
    return lab


def dominant_colour(frame: np.ndarray, box: tuple[float, float, float, float], obj: str = "") -> str | None:
    """box = (x1, y1, x2, y2) in pixels. For people we look at the upper body (shirt)."""
    H, W = frame.shape[:2]
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    if bw < 4 or bh < 4:
        return None
    if obj == "person":
        fx1, fx2, fy1, fy2 = 0.25, 0.75, 0.18, 0.55
    else:
        fx1, fx2, fy1, fy2 = 0.15, 0.85, 0.15, 0.85
    cx1 = int(max(0, x1 + bw * fx1)); cx2 = int(min(W, x1 + bw * fx2))
    cy1 = int(max(0, y1 + bh * fy1)); cy2 = int(min(H, y1 + bh * fy2))
    crop = frame[cy1:cy2, cx1:cx2]
    if crop.size == 0:
        return None
    scale = 48.0 / max(crop.shape[:2])
    if scale < 1:
        crop = cv2.resize(crop, (max(1, int(crop.shape[1] * scale)), max(1, int(crop.shape[0] * scale))),
                          interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    labels = _pixel_labels(hsv).ravel()
    counts = np.bincount(labels, minlength=len(COLOURS)).astype(float)
    total = counts.sum()
    if total == 0:
        return None
    share = counts / total
    # A clear colour (like a red shirt) wins even if shadows make up more pixels.
    chroma_idx = [COLOURS.index(c) for c in CHROMATIC]
    best_chroma = max(chroma_idx, key=lambda i: share[i])
    if share[best_chroma] >= 0.22:
        return COLOURS[best_chroma]
    # Grey is what shadows and road look like, so white and black win
    # as soon as they are a clear part of the object.
    white, black = share[COLOURS.index("white")], share[COLOURS.index("black")]
    if white >= 0.25 and white >= black:
        return "white"
    if black >= 0.35:
        return "black"
    return COLOURS[int(np.argmax(counts))]
