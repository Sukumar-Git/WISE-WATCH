"""Unusual-activity checks that look at how one tracked box moves over time.

Every check works from the tracker's boxes only, so it costs almost nothing:

  running      a person whose box moves faster than about 1.7 of its own heights a second, for a moment
  fall         a person whose box goes from tall to wide and drops, then stays that way
  left_behind  a bag (backpack, handbag, suitcase) that stays still with nobody next to it
  loitering    a person who stays in a small area for several minutes

Each one fires at most once per tracked object. They are rules of thumb, not proof:
the dashboard calls them "possible" and shows the picture so a person can judge.
"""
from __future__ import annotations

import math
from collections import deque

BAGS = {"backpack", "handbag", "suitcase"}

LABELS = {
    "running": "Running",
    "fall": "Possible fall",
    "left_behind": "Bag left behind",
    "loitering": "Loitering",
    "crowd": "Sudden crowd",
}


def thing(ev: dict) -> str:
    """"red car", but "person in black": a person's colour is their clothes, so never "black person"."""
    colour, obj = ev.get("colour"), ev["object"]
    if not colour:
        return obj
    return f"person in {colour}" if obj == "person" else f"{colour} {obj}"


class ActionChecker:
    def __init__(self, settings):
        g = lambda key, default: settings.get("unusual", key, default=default)  # noqa: E731
        self.run_speed = float(g("running_speed", 1.7))        # body heights per second
        self.run_hold = float(g("running_seconds", 0.7))       # must keep that speed this long
        self.fall_ratio = float(g("fall_width_ratio", 1.05))   # width / height after the fall
        self.fall_hold = float(g("fall_seconds", 0.6))
        self.bag_seconds = float(g("bag_left_seconds", 30))
        self.bag_alone = float(g("bag_alone_share", 0.85))     # share of the time with nobody near
        self.loiter_minutes = float(settings.get("night_report", "loiter_minutes", default=5))
        self.loiter_move = float(g("loiter_max_move", 0.15))  # fraction of the picture
        self.min_height_px = 36.0

    # ------------------------------------------------------------------
    def update(self, st: dict, box: tuple, ts: float, frame_wh: tuple[int, int],
               people_boxes: list[tuple], bikes: list[tuple] = ()) -> str | None:
        """Feed one new box for one track. Returns the name of a check that just fired, or None."""
        x1, y1, x2, y2 = box
        bw, bh = max(1.0, x2 - x1), max(1.0, y2 - y1)
        hist: deque = st.setdefault("hist", deque(maxlen=160))
        hist.append((ts, (x1 + x2) / 2, (y1 + y2) / 2, bw, bh))
        fired: set = st.setdefault("fired", set())
        obj = st["object"]

        if obj == "person":
            if "running" not in fired and self._running(st, hist) and not self._riding(box, hist, bikes):
                fired.add("running")
                return "running"
            if "fall" not in fired and self._fall(st, hist):
                fired.add("fall")
                return "fall"
            if "loitering" not in fired and self._loitering(st, ts):
                fired.add("loitering")
                return "loitering"
        elif obj in BAGS:
            if "left_behind" not in fired and self._left_behind(st, hist, ts, people_boxes):
                fired.add("left_behind")
                return "left_behind"
        return None

    # ------------------------------------------------------------------
    def _running(self, st, hist) -> bool:
        if len(hist) < 3:
            return False
        t, x, y, w, h = hist[-1]
        # speed over the last ~0.5 s, measured in body heights so near and far people compare
        j = len(hist) - 2
        while j > 0 and t - hist[j][0] < 0.45:
            j -= 1
        t0, x0, y0, _, h0 = hist[j]
        dt = t - t0
        hh = (h + h0) / 2
        if dt <= 0.2 or dt > 2.5 or hh < self.min_height_px:
            st["fast_since"] = None
            return False
        speed = math.hypot(x - x0, y - y0) / hh / dt
        if speed >= self.run_speed:
            if st.get("fast_since") is None:
                st["fast_since"] = t0
            return t - st["fast_since"] >= self.run_hold
        st["fast_since"] = None
        return False

    @staticmethod
    def _riding(box, hist, bikes) -> bool:
        """A cyclist is fast too. Either a bike is seen under them, or their box is as wide as it is tall:
        a runner's is clearly taller than wide."""
        shapes = sorted(s[3] / s[4] for s in list(hist)[-8:])
        if shapes[len(shapes) // 2] > 0.9:
            return True
        x1, y1, x2, y2 = box
        for bx1, by1, bx2, by2 in bikes:
            wide = min(x2, bx2) - max(x1, bx1)
            if wide > 0.4 * min(x2 - x1, bx2 - bx1) and by1 < y2 and by2 > (y1 + y2) / 2:
                return True
        return False

    def _fall(self, st, hist) -> bool:
        if len(hist) < 6:
            return False
        older = [s for s in list(hist)[:-3] if s[4] >= self.min_height_px]
        if len(older) < 3:
            return False
        upright_h = sorted(s[4] for s in older)[len(older) // 2]
        upright_ratio = sorted(s[3] / s[4] for s in older)[len(older) // 2]
        if upright_ratio > 0.75:  # was not standing up to begin with
            return False
        t, x, y, w, h = hist[-1]
        # a body on the ground is still long: someone half hidden behind a sign or a car is a small box, not a fall
        lying = w / h >= self.fall_ratio and h <= upright_h * 0.7 and w >= upright_h * 0.5
        if lying:
            if st.get("down_since") is None:
                st["down_since"] = t
            return t - st["down_since"] >= self.fall_hold
        st["down_since"] = None
        return False

    def _loitering(self, st, ts) -> bool:
        stayed = ts - st["first_ts"]
        return stayed >= self.loiter_minutes * 60 and st["max_move"] <= self.loiter_move

    def _left_behind(self, st, hist, ts, people_boxes) -> bool:
        t, x, y, w, h = hist[-1]
        # how long has it stayed within half its own size of where it is now?
        still_since = t
        for s in reversed(hist):
            if math.hypot(s[1] - x, s[2] - y) > 0.5 * max(w, h):
                break
            still_since = s[0]
        if t - still_since < self.bag_seconds:
            st.pop("alone", None)
            return False
        near = False
        for px1, py1, px2, py2 in people_boxes:
            ph = py2 - py1
            cx = min(max(x, px1), px2)
            cy = min(max(y, py1), py2)
            if math.hypot(cx - x, cy - y) < max(ph * 0.6, 2 * max(w, h)):
                near = True
                break
        alone = st.setdefault("alone", deque(maxlen=40))
        alone.append(0 if near else 1)
        return len(alone) >= 12 and sum(alone) / len(alone) >= self.bag_alone
