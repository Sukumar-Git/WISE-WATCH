"""The camera pipeline: frames in, events out.

For each camera:  read about N frames a second -> YOLO -> tracker -> colour + zone
-> save ONE event when an object first appears (and again only if it walks
into a different zone) -> tell everyone who is listening (Live Watch, dashboard).
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Callable

# RTSP over TCP: UDP drops packets on busy Wi-Fi and that shows up as smeared or grey frames
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

import cv2
import numpy as np

from . import disk
from .actions import LABELS as ACTION_LABELS, ActionChecker, thing
from .colour import dominant_colour
from .config import Camera, Settings
from .db import Database
from .detector import Detector, make_tracker

log = logging.getLogger("wisewatch.pipeline")

# drawing colours (BGR): green = normal sighting, amber = worth a look, red = alert
GREEN = (120, 214, 96)
AMBER = (36, 170, 245)
RED = (72, 72, 235)
INK = (16, 14, 12)
WHITE = (240, 240, 240)
SEVERITY = {"fall": RED, "left_behind": RED, "running": AMBER, "loitering": AMBER, "crowd": AMBER}
VEHICLES = {"car", "motorcycle", "bus", "truck"}


def point_in_polygon(x: float, y: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-9) + xi:
            inside = not inside
        j = i
    return inside


def zone_of(camera: Camera, fx: float, fy: float) -> str | None:
    for z in camera.zones:
        if point_in_polygon(fx, fy, z.polygon):
            return z.name
    return None


RECORDING_BATCH = 4    # frames of a recording checked together (small, so live cameras never wait long for the model)
STALL_SECONDS = 20  # a live camera that sends nothing for this long is reconnected


class FrameGrabber:
    """Reads a live camera as fast as it sends and keeps only the NEWEST picture.

    Without this, a slow computer lets old frames pile up inside the camera library and the picture
    on the dashboard drifts further and further behind. Now a busy computer simply checks fewer frames."""

    def __init__(self, cap):
        self._cap = cap
        self._frame = None
        self._seq = 0
        self.last_ok = time.time()
        self.failed = False
        self._cond = threading.Condition()
        self._stop = threading.Event()
        threading.Thread(target=self._run, name="grab", daemon=True).start()

    def _run(self):
        try:
            while not self._stop.is_set():
                ok, frame = self._cap.read()
                if not ok:
                    break
                with self._cond:
                    self._frame, self._seq, self.last_ok = frame, self._seq + 1, time.time()
                    self._cond.notify_all()
        except Exception:
            log.debug("frame grabber stopped", exc_info=True)
        finally:
            self.failed = not self._stop.is_set()
            try:
                self._cap.release()  # released here: OpenCV captures must not be touched from two threads
            except Exception:
                pass
            with self._cond:
                self._cond.notify_all()

    def wait_newer(self, seq: int, timeout: float):
        """The newest (frame, number) if it is newer than `seq`, else None after `timeout` seconds."""
        with self._cond:
            if self._seq == seq and not self.failed:
                self._cond.wait(timeout)
            if self._seq == seq or self._frame is None:
                return None
            return self._frame, self._seq

    def stop(self):
        self._stop.set()


class CameraWorker:
    """Runs one camera in its own thread."""

    def __init__(self, camera: Camera, settings: Settings, db: Database, detector: Detector,
                 emit: Callable[[str, dict], None], realtime: bool = True, source_tag: str = "live",
                 start_time: float | None = None, loop: bool | None = None, fps: float | None = None,
                 max_seconds: float | None = None, snap_prefix: str = "", plates=None, tagger=None, colours=None):
        self.cam = camera
        self.s = settings
        self.db = db
        self.det = detector
        self.emit = emit
        self.realtime = realtime
        self.source_tag = source_tag
        self.start_time = start_time
        self.loop = camera.loop if loop is None else loop
        want = fps or settings.get("processing", "fps", default=4)
        self.fps = 4.0 if str(want).lower() == "auto" else float(want)      # "auto" is worked out in main.py
        self.max_seconds = max_seconds
        self.snapshot_width = int(settings.get("processing", "snapshot_width", default=640))
        self.max_width = int(settings.get("processing", "max_frame_width", default=960))
        self.min_box_frac = float(settings.get("processing", "min_box_size", default=0.012))
        self.min_hits = int(settings.get("processing", "min_hits", default=2))
        self.relink_seconds = float(settings.get("processing", "relink_seconds", default=4))
        self.relink_distance = float(settings.get("processing", "relink_distance", default=0.12))
        self.snap_prefix = snap_prefix.strip("/")
        self.snap_rel = f"{self.snap_prefix}/{camera.id}" if self.snap_prefix else camera.id
        self.snap_dir = settings.snapshot_dir / self.snap_rel
        self.snap_dir.mkdir(parents=True, exist_ok=True)
        self.actions = ActionChecker(settings)
        self.plates = plates if plates is not None and getattr(plates, "ready", False) else None
        self.tagger = tagger if tagger is not None and getattr(tagger, "ready", False) else None
        self.colours = colours        # judges vehicle colours (app/vehicle_colour.py)
        self.crowd_people = int(settings.get("night_report", "crowd_size", default=8))
        self._last_crowd = 0.0
        self._room, self._room_ts = True, 0.0      # is there space for pictures, and when that was checked
        self.trails = bool(settings.get("processing", "draw_trails", default=True))

        self.thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.status = "starting"
        self.error: str | None = None
        self.latest_jpeg: bytes | None = None
        self.frame_size: tuple[int, int] | None = None
        self.processed = 0
        self.events_made = 0
        self.last_frame_ts: float | None = None
        self.proc_ms: float = 0.0
        self.progress: float | None = None  # 0..1 while a video file is being read through once
        self.draw_always = False   # app/replay.py saves every picture
        self.viewed_ts = 0.0   # when a dashboard last asked for this camera's picture
        self._stat_minute: float | None = None
        self._stat_people = 0
        self._new_tracker()

    # ------------------------------------------------------------------
    def _new_tracker(self):
        self.tracker = make_tracker(self.fps)
        self.session = uuid.uuid4().hex[:6]
        self.tracks: dict[int, dict] = {}
        self.lost: list[dict] = []  # objects that vanished a moment ago (may come back with a new ID)
        self._counter = 0

    def start(self):
        self.thread = threading.Thread(target=self.run, name=f"cam-{self.cam.id}", daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self._stop.set()

    # ------------------------------------------------------------------
    def run(self):
        backoff = 2.0
        while not self._stop.is_set():
            try:
                finished = self._run_once()
                if finished and not self.loop:
                    self.status = "finished"
                    break
                backoff = 2.0
            except Exception as exc:  # keep the camera alive whatever happens
                log.exception("Camera %s crashed", self.cam.id)
                self.status = "error"
                self.error = str(exc)
                if self.cam.is_file and not self.loop:
                    break  # a one-off video run (sample build, upload) reports the error instead of retrying
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 30)
        self._flush_tracks(force=True)
        if self.status not in ("finished", "error"):
            self.status = "stopped"

    def _run_once(self) -> bool:
        src = self.cam.resolved_source()
        if self.cam.is_file and not Path(str(src)).exists():
            raise FileNotFoundError(f"Video file not found: {src}")
        cap = cv2.VideoCapture(src)
        if not cap.isOpened():
            raise RuntimeError(f"Could not open camera source: {self.cam.source}")
        if not self.cam.is_file:
            return self._run_live(cap)
        try:
            video_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            if not (1 <= video_fps <= 240):
                video_fps = 25.0
            step = max(1, int(round(video_fps / self.fps)))
            total = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
            self.status = "running"
            self.error = None
            idx = 0
            wall_start = time.time()
            base = self.start_time if self.start_time is not None else wall_start
            waiting = []    # recordings only: frames read but not checked yet, as (frame, ts, pos)
            while not self._stop.is_set():
                if idx % step:
                    if not cap.grab():
                        break
                    idx += 1
                    continue
                ok, frame = cap.read()
                if not ok:
                    break
                pos = idx / video_fps
                if self.max_seconds and pos > self.max_seconds:
                    break
                if self.realtime:
                    # play the file at normal speed, like a real camera
                    delay = (wall_start + pos) - time.time()
                    if delay > 0:
                        self._stop.wait(delay)
                ts = time.time() if self.source_tag == "live" else base + pos
                if total > 0:
                    self.progress = min(1.0, idx / total)
                idx += 1
                if not self.realtime:
                    # nobody is waiting for this frame, so check a few at a time (quicker); they are tracked in order
                    waiting.append((frame, ts, pos))
                    if len(waiting) == RECORDING_BATCH:
                        self._process_many(waiting)
                        waiting = []
                else:
                    self.process(frame, ts, pos)
                    # a slow computer skips frames to stay in step with the video, instead of falling behind
                    target = int((time.time() - wall_start) * video_fps)
                    while idx < target and not self._stop.is_set():
                        if not cap.grab():
                            break
                        idx += 1
            ended = not self._stop.is_set()
            if ended:
                self._process_many(waiting)
        finally:
            cap.release()
        self._flush_tracks(force=True)
        if ended:
            self._new_tracker()  # the video starts again: old IDs mean nothing now
            if self.start_time is not None:
                self.start_time = base + idx / video_fps
            return True
        return False

    def _run_live(self, cap) -> bool:
        """A webcam or rtsp:// camera: always check the newest picture, at most `fps` times a second."""
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        grabber = FrameGrabber(cap)  # it owns the capture from here on
        self.status = "running"
        self.error = None
        period = 1.0 / max(0.5, self.fps)
        seq = 0
        try:
            while not self._stop.is_set():
                t0 = time.time()
                got = grabber.wait_newer(seq, 1.0)
                if got is None:
                    if grabber.failed:
                        raise RuntimeError("Camera stream stopped sending frames")
                    if time.time() - grabber.last_ok > STALL_SECONDS:
                        raise RuntimeError(f"No picture from the camera for {STALL_SECONDS} seconds")
                    continue
                frame, seq = got
                self.process(frame, time.time(), None)
                rest = period - (time.time() - t0)
                if rest > 0:
                    self._stop.wait(rest)  # busy computers have no rest: they go straight to the next picture
        finally:
            grabber.stop()
        self._flush_tracks(force=True)
        return False

    # ------------------------------------------------------------------
    def _shrink(self, frame: np.ndarray) -> np.ndarray:
        h, w = frame.shape[:2]
        if w <= self.max_width:
            return frame
        return cv2.resize(frame, (self.max_width, int(h * self.max_width / w)), interpolation=cv2.INTER_AREA)

    def _process_many(self, waiting: list[tuple]):
        if not waiting:
            return
        small = [self._shrink(f) for f, _, _ in waiting]
        t0 = time.perf_counter()
        found = self.det.detect_many(small)
        each_ms = (time.perf_counter() - t0) * 1000 / len(small)
        for (frame, ts, pos), s, boxes in zip(waiting, small, found):
            self.process(frame, ts, pos, (s, boxes))
            self.proc_ms += each_ms

    def process(self, frame: np.ndarray, ts: float, video_pos: float | None, found: tuple | None = None):
        """One frame: detect, track, record. `found` = (smaller frame, boxes) when it was already checked."""
        t0 = time.perf_counter()
        orig = frame
        frame, boxes = found or (self._shrink(frame), None)
        h, w = frame.shape[:2]
        self.frame_size = (w, h)

        if boxes is None:
            boxes = self.det.detect(frame)
        try:
            rows = self.tracker.update(boxes, frame)
        except Exception:
            log.debug("tracker update failed", exc_info=True)
            rows = np.zeros((0, 8))
        seen_now = set()
        people = 0
        new_events = 0
        drawn = []
        oscale = orig.shape[1] / w
        people_boxes = [tuple(float(v) for v in r[:4]) for r in rows if self.det.names.get(int(r[6])) == "person"]
        bikes = [tuple(float(v) for v in r[:4]) for r in rows if self.det.names.get(int(r[6])) in ("bicycle", "motorcycle")]
        frame_tids = {int(r[4]) for r in rows}
        for r in rows:
            x1, y1, x2, y2, tid, score, cls = (float(v) for v in r[:7])
            tid = int(tid)
            obj = self.det.names.get(int(cls), str(int(cls)))
            bw, bh = (x2 - x1) / w, (y2 - y1) / h
            if bw * bh < self.min_box_frac ** 2:
                continue  # too small to be useful
            seen_now.add(tid)
            if obj == "person":
                people += 1
            cx, cy = (x1 + x2) / 2 / w, (y1 + y2) / 2 / h
            fx, fy = (x1 + x2) / 2 / w, min(1.0, y2 / h)  # feet / wheels touch the ground here
            zone = zone_of(self.cam, fx, fy)
            st = self.tracks.get(tid)
            # the colour is decided by the first few looks only, so do not work it out again after that
            colour = dominant_colour(frame, (x1, y1, x2, y2), obj) if st is None or (st["hits"] < 6 and not st.get("judged")) else None
            if st is None:
                st = self._catch_up(obj, (x1, y1, x2, y2), ts, frame_tids)
            if st is None:
                st = self._relink(obj, cx, cy, ts)
                if st is None:
                    self._counter += 1
                    st = {
                        "uid": f"{self.cam.id}-{self.session}-{self._counter}", "object": obj,
                        "votes": Counter(), "obj_votes": Counter(), "colour": colour,
                        "first_ts": ts, "last_ts": ts, "first": (cx, cy), "last": (cx, cy),
                        "max_move": 0.0, "zones": set(), "zone": zone, "event_ids": [], "dirty": True,
                        "last_flush": 0.0, "hits": 0, "snapshot": None, "path": [], "path_ts": 0.0,
                        "plate": None, "plate_conf": 0.0, "plate_tries": 0, "plate_ts": 0.0, "action": None,
                    }
                self.tracks[tid] = st
            st["hits"] += 1
            st["conf_sum"] = st.get("conf_sum", 0.0) + float(score)   # the track's average detector confidence
            st["conf_n"] = st.get("conf_n", 0) + 1
            if st["hits"] <= 6:
                st["obj_votes"][obj] += 1
                top = st["obj_votes"].most_common(1)[0][0]
                if top != st["object"]:  # e.g. car/truck flicker: keep the most common answer
                    st["object"] = top
                    if st["event_ids"]:
                        self.db.set_track_object(st["uid"], top)
            obj = st["object"]
            if colour and st["hits"] <= 6:
                st["votes"][colour] += 1
                voted = st["votes"].most_common(1)[0][0]
                if voted != st["colour"] and st["event_ids"]:
                    st["colour"] = voted
                    self.db.set_track_colour(st["uid"], voted)
                    for eid in st["event_ids"]:
                        self.emit("colour_changed", {"event_id": eid, "colour": voted})
                st["colour"] = voted
            if self.colours is not None and self.colours.wants(st, (x2 - x1) * (y2 - y1)):
                self.colours.look(st, frame, (x1, y1, x2, y2), wait=not self.realtime)
            st["last_ts"] = ts
            st["last"] = (cx, cy)
            lb = st.get("last_box")
            if lb is not None and ts > st.get("box_ts", ts):
                dtb = ts - st["box_ts"]
                v = (((x1 + x2) - (lb[0] + lb[2])) / 2 / dtb, ((y1 + y2) - (lb[1] + lb[3])) / 2 / dtb)
                pv = st.get("vel")
                st["vel"] = v if pv is None else (0.5 * v[0] + 0.5 * pv[0], 0.5 * v[1] + 0.5 * pv[1])
            st["last_box"], st["box_ts"] = (x1, y1, x2, y2), ts
            st["max_move"] = max(st["max_move"], math.dist(st["first"], (cx, cy)))
            st["dirty"] = True
            if ts - st["path_ts"] >= 0.5:  # the motion trail, kept small
                st["path"].append((round(cx, 4), round(fy, 4)))
                st["path_ts"] = ts
                if len(st["path"]) > 120:
                    st["path"] = st["path"][::2]
            if obj in VEHICLES and self.plates:
                self._try_plate(orig, (x1, y1, x2, y2), oscale, st, ts)
            action = self.actions.update(st, (x1, y1, x2, y2), ts, (w, h), people_boxes, bikes)

            make_event = False
            if not st["event_ids"]:
                make_event = st["hits"] >= self.min_hits  # seen twice = real, not a flicker
            elif zone and zone not in st["zones"]:
                make_event = True  # walked into a new zone
            if zone:
                st["zones"].add(zone)
                st["zone"] = zone
            drawn.append((x1, y1, x2, y2, tid, obj, st, zone))
            if make_event:
                eid = self._make_event(frame, st, (x1, y1, x2, y2), ts, video_pos, float(score), zone,
                                       (cx, cy, bw, bh))
                new_events += 1
                st["event_ids"].append(eid)
            if action and st["event_ids"]:
                st["action"] = action
                eid = self._make_event(frame, st, (x1, y1, x2, y2), ts, video_pos, float(score), zone,
                                       (cx, cy, bw, bh), action=action)
                new_events += 1
                st["event_ids"].append(eid)

        # objects not seen in this frame may be hidden for a moment
        for tid in list(self.tracks):
            st = self.tracks[tid]
            if tid not in seen_now and ts - st["last_ts"] > 1.5:
                if st["event_ids"]:
                    self._flush_track(st)
                del self.tracks[tid]
                self.lost.append(st)
        self.lost = [st for st in self.lost if ts - st["last_ts"] <= self.relink_seconds]
        self._flush_tracks()

        if people >= self.crowd_people and ts - self._last_crowd >= 300:
            self._last_crowd = ts
            self._crowd_event(frame, people_boxes, people, ts, video_pos)
            new_events += 1

        minute = math.floor(ts / 60) * 60
        if minute != self._stat_minute:
            self._stat_minute, self._stat_people = minute, 0
        if new_events or people > self._stat_people:  # write only when something changed
            self.db.bump_stats(self.cam.id, minute, people, new_events, self.source_tag)
            self._stat_people = max(self._stat_people, people)
        self.processed += 1
        self.last_frame_ts = ts
        self.proc_ms = (time.perf_counter() - t0) * 1000
        if self.draw_always or self.realtime and (self.latest_jpeg is None or time.time() - self.viewed_ts < 10):
            self._draw(frame, drawn)  # nobody is looking: skip the drawing and the JPEG

    # ------------------------------------------------------------------
    def _catch_up(self, obj: str, box: tuple, ts: float, frame_tids: set) -> dict | None:
        """A fast mover (someone running) can jump further between two checked frames than the tracker
        expects, and gets a new ID. If a person of the same kind was already moving fast, is missing from
        this frame, and the new box sits where that motion would have carried it, it is the same one, so
        its motion history and trail carry on. Slow movers are left to the tracker."""
        x1, y1, x2, y2 = box
        h = max(1.0, y2 - y1)
        c = ((x1 + x2) / 2, (y1 + y2) / 2)
        best_tid, best_d = None, None
        for tid, st in self.tracks.items():
            lb, vel = st.get("last_box"), st.get("vel")
            dt = ts - st["last_ts"]
            if tid in frame_tids or lb is None or vel is None or st["object"] != obj or not (0 < dt <= 1.0):
                continue
            lh = max(1.0, lb[3] - lb[1])
            if not (0.7 <= h / lh <= 1.4) or math.hypot(*vel) / lh < 0.9:
                continue  # not a fast mover
            guess = ((lb[0] + lb[2]) / 2 + vel[0] * dt, (lb[1] + lb[3]) / 2 + vel[1] * dt)
            d = math.dist(c, guess)
            if d <= 0.6 * (h + lh) / 2 and (best_d is None or d < best_d):
                best_tid, best_d = tid, d
        if best_tid is None:
            return None
        return self.tracks.pop(best_tid)

    def _relink(self, obj: str, cx: float, cy: float, ts: float) -> dict | None:
        """A 'new' object right where an old one just vanished is the same object."""
        best, best_d = None, self.relink_distance
        for st in self.lost:
            if st["object"] != obj or ts - st["last_ts"] > self.relink_seconds:
                continue
            d = math.dist(st["last"], (cx, cy))
            if d < best_d:
                best, best_d = st, d
        if best is not None:
            self.lost.remove(best)
        return best

    def _make_event(self, frame, st, box, ts, video_pos, conf, zone, geom, action: str | None = None) -> int:
        rel = None
        if self._room_for_pictures():
            name = f"{st['uid']}_{len(st['event_ids'])}.jpg"
            self._save_snapshot(frame, box, st["object"], st["colour"], self.snap_dir / name, action=action)
            rel = f"{self.snap_rel}/{name}"
        ev = {
            "camera": self.cam.id, "track_uid": st["uid"], "object": st["object"], "colour": st["colour"],
            "zone": zone, "ts": ts, "conf": round(conf, 3), "snapshot": rel, "video_pos": video_pos,
            "source": self.source_tag, "x": geom[0], "y": geom[1], "w": geom[2], "h": geom[3],
            "action": action, "plate": st.get("plate"), "plate_conf": st.get("plate_conf") or None,
        }
        crop = None
        if self.tagger and not action:
            x1, y1, x2, y2 = [int(v) for v in box]
            fh, fw = frame.shape[:2]
            px, py = int((x2 - x1) * 0.15), int((y2 - y1) * 0.08)
            crop = frame[max(0, y1 - py):min(fh, y2 + py), max(0, x1 - px):min(fw, x2 + px)].copy()
            if not self.realtime:  # building the sample data: tag right away
                tags = self.tagger.tags_for(crop, st["object"])
                ev["tags"] = "," + ",".join(tags) + "," if tags else None
                crop = None
        ev["id"] = self.db.add_event(ev)
        if crop is not None:
            self.tagger.submit(ev["id"], crop, st["object"])
        if not st["snapshot"]:
            st["snapshot"] = rel
            st.setdefault("first_event", ev["id"])
        self._flush_track(st)
        self.events_made += 1
        ev["camera_name"] = self.cam.name
        if action:
            ev["action_label"] = ACTION_LABELS.get(action, action)
        self.emit("event", ev)
        return ev["id"]

    def _crowd_event(self, frame, people_boxes, people, ts, video_pos):
        """A camera-wide sighting: many people in the picture at once."""
        self._counter += 1
        uid = f"{self.cam.id}-{self.session}-crowd{self._counter}"
        h, w = frame.shape[:2]
        xs = [b[0] for b in people_boxes] + [b[2] for b in people_boxes]
        ys = [b[1] for b in people_boxes] + [b[3] for b in people_boxes]
        box = (min(xs), min(ys), max(xs), max(ys))
        st = {"uid": uid, "object": "person", "colour": None, "event_ids": [], "snapshot": None,
              "first_ts": ts, "last_ts": ts, "first": (0.5, 0.5), "last": (0.5, 0.5), "max_move": 0.0,
              "plate": None, "plate_conf": None, "path": []}
        geom = ((box[0] + box[2]) / 2 / w, (box[1] + box[3]) / 2 / h, (box[2] - box[0]) / w, (box[3] - box[1]) / h)
        self._make_event(frame, st, box, ts, video_pos, 1.0, None, geom, action="crowd")

    def _try_plate(self, orig, box, oscale, st, ts):
        """Read the number plate now and then while a vehicle is in view; keep the surest reading."""
        if st["plate_tries"] >= 12 or ts - st["plate_ts"] < 0.75 or st["plate_conf"] >= 0.97:
            return
        x1, y1, x2, y2 = [v * oscale for v in box]
        if y2 - y1 < 40:
            return  # too small for a readable plate
        st["plate_ts"] = ts
        st["plate_tries"] += 1
        H, W = orig.shape[:2]
        crop = orig[max(0, int(y1)):min(H, int(y2)), max(0, int(x1)):min(W, int(x2))]
        try:
            got = self.plates.read(crop)
        except Exception:
            log.debug("plate read failed", exc_info=True)
            return
        if got and got["conf"] > st["plate_conf"]:
            st["plate"], st["plate_conf"] = got["plate"], got["conf"]
            if st["event_ids"]:
                self.db.set_track_plate(st["uid"], got["plate"], got["conf"])
                self.emit("plate", {"track_uid": st["uid"], "plate": got["plate"], "conf": got["conf"],
                                    "event_ids": list(st["event_ids"]), "camera": self.cam.id})

    def _room_for_pictures(self) -> bool:
        """False while the disk is almost full: the sighting is saved without its picture (see disk.py)."""
        if time.time() - self._room_ts > 15:
            room = disk.has_room(self.snap_dir)
            if self._room and not room:
                log.error("The disk is almost full: camera %s saves sightings without pictures", self.cam.id)
            self._room, self._room_ts = room, time.time()
        return self._room

    def _save_snapshot(self, frame, box, obj, colour, path: Path, action: str | None = None):
        img = frame.copy()
        x1, y1, x2, y2 = [int(v) for v in box]
        col = SEVERITY.get(action, GREEN)
        cv2.rectangle(img, (x1, y1), (x2, y2), col, 2)
        label = ACTION_LABELS.get(action, action).upper() if action else thing({"colour": colour, "object": obj})
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
        cv2.rectangle(img, (x1, max(0, y1 - th - 8)), (x1 + tw + 8, y1), col, -1)
        cv2.putText(img, label, (x1 + 4, max(th, y1 - 5)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, INK, 1, cv2.LINE_AA)
        h, w = img.shape[:2]
        if w > self.snapshot_width:
            img = cv2.resize(img, (self.snapshot_width, int(h * self.snapshot_width / w)), interpolation=cv2.INTER_AREA)
        cv2.imwrite(str(path), img, [cv2.IMWRITE_JPEG_QUALITY, 82])

    def _track_row(self, st) -> dict:
        return {
            "track_uid": st["uid"], "camera": self.cam.id, "object": st["object"], "colour": st["colour"],
            "first_ts": st["first_ts"], "last_ts": st["last_ts"],
            "first_x": st["first"][0], "first_y": st["first"][1], "last_x": st["last"][0], "last_y": st["last"][1],
            "max_move": st["max_move"], "zone": st.get("zone"), "snapshot": st.get("snapshot"),
            "source": self.source_tag, "first_event": st.get("first_event"),
            "path": json.dumps(st["path"]) if st.get("path") else None,
            "conf": round(st["conf_sum"] / st["conf_n"], 3) if st.get("conf_n") else None,
        }

    def _flush_track(self, st):
        self.db.upsert_tracks([self._track_row(st)])
        st["dirty"] = False
        st["last_flush"] = time.time()

    def _flush_tracks(self, force: bool = False):
        now = time.time()
        due = [st for st in self.tracks.values()
               if st["event_ids"] and st["dirty"] and (force or now - st["last_flush"] > 3)]
        if due:
            self.db.upsert_tracks([self._track_row(st) for st in due])  # one commit for all of them
            for st in due:
                st["dirty"] = False
                st["last_flush"] = now

    # ------------------------------------------------------------------
    def _draw(self, frame, drawn):
        img = frame.copy()
        h, w = img.shape[:2]
        overlay = img.copy()
        for z in self.cam.zones:
            pts = np.array([[int(x * w), int(y * h)] for x, y in z.polygon], dtype=np.int32)
            cv2.fillPoly(overlay, [pts], WHITE)
        img = cv2.addWeighted(overlay, 0.06, img, 0.94, 0)
        for z in self.cam.zones:
            pts = np.array([[int(x * w), int(y * h)] for x, y in z.polygon], dtype=np.int32)
            cv2.polylines(img, [pts], True, (150, 150, 150), 1, cv2.LINE_AA)
            tx, ty = max(pts[:, 0].min() + 6, 0.13 * w), max(pts[:, 1].min() + 16, 0.17 * h)
            for ink, thick in ((INK, 3), (WHITE, 1)):       # white with a dark edge: readable on grass and on sky
                cv2.putText(img, z.name.upper(), (int(tx), int(ty)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, ink, thick, cv2.LINE_AA)
        for x1, y1, x2, y2, tid, obj, st, zone in drawn:
            p1, p2 = (int(x1), int(y1)), (int(x2), int(y2))
            act = st.get("action")
            col = SEVERITY.get(act, GREEN)
            if self.trails and len(st.get("path", [])) > 1:
                pts = np.array([[int(px * w), int(py * h)] for px, py in st["path"][-40:]], dtype=np.int32)
                cv2.polylines(img, [pts], False, col, 1, cv2.LINE_AA)
            cv2.rectangle(img, p1, p2, col, 2, cv2.LINE_AA)
            label = f"#{tid} {thing(st)}"
            if act:
                label = f"#{tid} {ACTION_LABELS.get(act, act).upper()}"
            elif st.get("plate"):
                label = f"#{tid} {st['plate']}"
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
            cv2.rectangle(img, (p1[0], max(0, p1[1] - th - 8)), (p1[0] + tw + 8, p1[1]), col, -1)
            cv2.putText(img, label, (p1[0] + 4, max(th, p1[1] - 5)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, INK, 1, cv2.LINE_AA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 75])
        if ok:
            self.latest_jpeg = buf.tobytes()

    def info(self) -> dict:
        return {
            "id": self.cam.id, "name": self.cam.name, "status": self.status, "error": self.error,
            "processed": self.processed, "events": self.events_made, "fps": self.fps,
            "ms_per_frame": round(self.proc_ms, 1), "zones": [z.name for z in self.cam.zones],
            "is_file": self.cam.is_file, "active_tracks": len(self.tracks), "progress": self.progress,
        }
