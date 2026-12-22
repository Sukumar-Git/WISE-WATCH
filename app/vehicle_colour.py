"""What colour is this car? Asked of two judges that make different mistakes.

  the paint   counts pixels by colour in the middle of the box. Good at clear colours, fooled by glass, tyres and shadows.
  CLIP        compares the picture with "a photo of a white car" and so on. Knows that a white car has black windows,
              but takes dark blue for black.

Together they get about 100 of 118 real cars right that they were not tuned on; the simple check in colour.py gets 85.
Each vehicle is looked at a few times as it moves, and the clearer looks count for more. Until CLIP is loaded
(or if it is switched off) the colour from colour.py stays.
"""
from __future__ import annotations

import logging
import queue
import threading

import cv2
import numpy as np

log = logging.getLogger("wisewatch.colour")

VEHICLES = {"car", "truck", "bus"}
COLOURS = ["red", "orange", "yellow", "green", "blue", "purple", "pink", "brown", "white", "grey", "black"]
SENTENCES = ["a photo of a {c} {o}", "a {c} coloured {o} seen by a security camera", "the paint of this {o} is {c}"]
# grey is also road and shadow, black is also glass and tyres, white is only ever paint
_WEIGHT = np.array([1, 1.2, 1, 1, 1, 1, 1, .7, 1.5, .8, .4])
MAX_LOOKS = 4


def paint_share(bgr: np.ndarray) -> np.ndarray:
    """How much of the middle of a picture is each of COLOURS (0..1). The corners are road, so they do not count."""
    k = 96 / max(bgr.shape[:2])
    if k < 1:
        bgr = cv2.resize(bgr, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    h, w = bgr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    inside = ((xx - (w - 1) / 2) / (w * .46 + .5)) ** 2 + ((yy - (h - 1) / 2) / (h * .46 + .5)) ** 2 <= 1
    # Lab: light (0-100) apart from colour, so a dark car with a blue shine is still dark
    light, a, b = cv2.cvtColor(bgr.astype(np.float32) / 255, cv2.COLOR_BGR2LAB)[inside].T
    strength, hue = np.hypot(a, b), np.degrees(np.arctan2(b, a)) % 360
    lab = np.where(light >= 58, 8, 9)
    named = np.select([hue < 48, hue < 72, hue < 105, hue < 185, hue < 300, hue < 325, hue < 345], [0, 1, 2, 3, 4, 5, 6], 0)
    lab = np.where(strength >= 9, named, lab)
    lab = np.where((strength >= 9) & (hue > 35) & (hue < 100) & (strength < 35) & (light < 60), 7, lab)
    lab = np.where(light < 22, 10, lab)
    return np.bincount(lab, minlength=len(COLOURS)) / max(1, len(lab))


class ColourJudge:
    """One per app. Cameras hand in looks; a background thread decides and corrects the saved sightings."""

    def __init__(self, clip, db=None, emit=None):
        self.clip, self.db, self.emit = clip, db, emit or (lambda kind, data: None)
        self._words: dict[str, np.ndarray] = {}
        self._q: queue.Queue = queue.Queue(maxsize=200)
        self._thread: threading.Thread | None = None

    @property
    def ready(self) -> bool:
        return self.clip is not None and self.clip.ready

    def scores(self, bgr: np.ndarray, obj: str) -> np.ndarray:
        """One number per colour for a picture cut to the vehicle; the highest is the answer."""
        from PIL import Image
        if obj not in self._words:
            v = np.mean([self.clip.encode_text([s.format(c="silver grey" if c == "grey" else c, o=obj) for c in COLOURS])
                         for s in SENTENCES], axis=0)
            self._words[obj] = v / np.linalg.norm(v, axis=1, keepdims=True)
        seen = self.clip.encode_images([Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))])[0]
        z = 100 * (self._words[obj] @ seen)
        z -= z.max()
        return np.log(paint_share(bgr) * _WEIGHT + .04) + .5 * (z - np.log(np.exp(z).sum()))

    # ---------------------------------------------------------------- one tracked vehicle
    def wants(self, st: dict, area: float) -> bool:
        """Look at the second sight of it, then each time it is clearly bigger, and once more after a while."""
        if not self.ready or st["object"] not in VEHICLES or st.get("looks", 0) >= MAX_LOOKS:
            return False
        return (st["hits"] >= 2 and "look_area" not in st) or area >= 1.5 * st.get("look_area", 1e12) or \
            (st["hits"] >= 12 and st.get("looks", 0) == 1)

    def look(self, st: dict, frame: np.ndarray, box: tuple, wait: bool = False):
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = box
        dx, dy = (x2 - x1) * .05, (y2 - y1) * .05
        crop = frame[int(max(0, y1 + dy)):int(min(h, y2 - dy)), int(max(0, x1 + dx)):int(min(w, x2 - dx))]
        if min(crop.shape[:2]) < 8:
            return
        area = (x2 - x1) * (y2 - y1)
        cut_off = x1 <= 2 or y1 <= 2 or x2 >= w - 2 or y2 >= h - 2       # only part of it is in the picture
        st["looks"], st["look_area"] = st.get("looks", 0) + 1, area
        job = (st, crop.copy(), st["object"], area * (.2 if cut_off else 1.0))
        if wait:            # a recording: nobody is waiting for the next frame
            self._decide(*job)
            return
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="vehicle-colour", daemon=True)
            self._thread.start()
        try:
            self._q.put_nowait(job)
        except queue.Full:
            pass            # busy: the simple colour stays

    def _run(self):
        while True:
            job = self._q.get()
            try:
                self._decide(*job)
            except Exception:
                log.exception("Could not judge a colour")

    def _decide(self, st: dict, crop: np.ndarray, obj: str, weight: float):
        st["colour_score"] = st.get("colour_score", 0) + weight * self.scores(crop, obj)
        colour = COLOURS[int(np.argmax(st["colour_score"]))]
        st["judged"] = colour           # from now on pipeline.py leaves the colour alone
        if colour == st["colour"]:
            return
        st["colour"] = colour
        if st["event_ids"] and self.db is not None:
            self.db.set_track_colour(st["uid"], colour)
            for eid in list(st["event_ids"]):
                self.emit("colour_changed", {"event_id": eid, "colour": colour})
