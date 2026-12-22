"""The light online demo: WiseWatch without its AI models, for a very small server (512 MB).

  WISEWATCH_DEMO=1 python -m app        run the demo
  python -m app.replay                  record it again (needs the full install; only if the sample videos change)

Recording: the sample videos go once through the real pipeline (YOLO, tracker, colours, tags). Every picture it drew and
every sighting it made is saved in data/replay. Running: ReplayWorker takes the place of CameraWorker and plays that
back in a loop, so the cameras, new sightings, watches and alerts behave as they do live. Nothing here is made up,
but nothing new is detected either.
"""
from __future__ import annotations

import json
import logging
import math
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from .actions import LABELS as ACTION_LABELS
from .config import ROOT, Camera, Settings
from .db import Database

log = logging.getLogger("wisewatch.replay")
FOLDER = ROOT / "data" / "replay"
SNAPSHOTS = "sample/replay"       # under the snapshots folder; "sample/" is never cleaned up
NO_AI = "This online demo replays saved results, so it cannot read new videos. The full WiseWatch can."


def on() -> bool:
    return os.environ.get("WISEWATCH_DEMO") == "1"


def lighten(settings: Settings) -> Settings:
    """Switch off everything that needs a model or much processor time."""
    raw = settings.raw
    raw["features"] = {**raw.get("features", {}), "number_plates": False, "wider_object_list": False}
    raw["phase2"] = {**raw.get("phase2", {}), "clip": False}
    # the stamp redraws every picture for every viewer, too much for a tenth of a processor; these are sample videos
    raw["protection"] = {**raw.get("protection", {}), "watermark": False}
    raw["demo"] = {**raw.get("demo", {}), "enabled": True}
    return settings


def words() -> set[str]:
    """The extra things (jacket, helmet ...) that were seen in the sample videos, so search knows them."""
    from .demo import load_template
    clips = [*(load_template() or {}).get("cameras", {}).values()]
    clips += [json.loads(p.read_text(encoding="utf-8")) for p in FOLDER.glob("*.json")]
    return {w for c in clips for e in c["events"] for w in (e.get("tags") or "").split(",") if w}


class ReplayWorker:
    """Looks like a CameraWorker to the rest of the app."""

    def __init__(self, camera: Camera, db: Database, emit: Callable[[str, dict], None]):
        self.cam, self.db, self.emit = camera, db, emit
        clip = json.loads((FOLDER / f"{camera.id}.json").read_text(encoding="utf-8"))
        self.fps, self.frames, self.people = clip["fps"], clip["frames"], clip["people"]
        self.tracks = {t["track_uid"]: t for t in clip["tracks"]}
        # what happens when: a sighting starts, or somebody leaves the picture
        self.steps = sorted([(e["ts"], 0, e) for e in clip["events"]] + [(t["last_ts"], 1, t) for t in clip["tracks"]],
                            key=lambda s: s[:2])
        self.status, self.error, self.progress = "starting", None, None
        self.latest_jpeg: bytes | None = None
        self.viewed_ts, self.processed, self.events_made, self._active = 0.0, 0, 0, 0
        self._first: dict[str, int] = {}
        self._minute = None
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> "ReplayWorker":
        self.thread = threading.Thread(target=self._run, name=f"replay-{self.cam.id}", daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                self.status, self.error = "running", None
                self._play()
            except Exception as exc:
                log.exception("Replay of %s failed", self.cam.id)
                self.status, self.error = "error", str(exc)
                self._stop.wait(5)
        self.status = "stopped"

    def _play(self):
        """The recording once, at normal speed."""
        begin, tag, todo, n = time.time(), f"{time.time_ns():x}", list(self.steps), 0
        self._first.clear()
        while n < self.frames:
            if self._stop.wait(max(0.0, begin + n / self.fps - time.time())):
                return
            pos = n / self.fps
            made = 0
            while todo and todo[0][0] <= pos:
                _, leaving, item = todo.pop(0)
                if leaving:
                    self._save_track(item, begin, tag, item["last_ts"])
                else:
                    self._sighting(item, begin, tag)
                    made += 1
            if self.latest_jpeg is None or time.time() - self.viewed_ts < 10:       # nobody looking: leave the disk alone
                self.latest_jpeg = (FOLDER / self.cam.id / f"{n:04d}.jpg").read_bytes()
            self._active = sum(t["first_ts"] <= pos <= t["last_ts"] for t in self.tracks.values())
            minute = math.floor(time.time() / 60) * 60
            if made or minute != self._minute:
                self._minute = minute
                self.db.bump_stats(self.cam.id, minute, self.people[n], made, "live")
            self.processed += 1
            n = max(n + 1, int((time.time() - begin) * self.fps))       # a busy server skips pictures, not time
        for _, leaving, item in todo:
            if leaving:
                self._save_track(item, begin, tag, item["last_ts"])

    def _save_track(self, t: dict, begin: float, tag: str, until: float):
        uid = f"{t['track_uid']}-{tag}"
        if uid not in self._first:
            return
        done = until >= t["last_ts"]
        self.db.upsert_track({**{k: t[k] for k in ("object", "colour", "first_x", "first_y", "last_x", "last_y", "zone", "snapshot", "conf")},
                              "track_uid": uid, "camera": self.cam.id, "source": "live", "first_event": self._first[uid],
                              "first_ts": begin + t["first_ts"], "last_ts": begin + until,
                              "max_move": t["max_move"] if done else 0.0, "path": t["path"] if done else None})

    def _sighting(self, e: dict, begin: float, tag: str):
        ev = {**e, "track_uid": f"{e['track_uid']}-{tag}", "camera": self.cam.id, "source": "live", "ts": begin + e["ts"]}
        ev["id"] = self.db.add_event(ev)
        self._first.setdefault(ev["track_uid"], ev["id"])
        track = self.tracks.get(e["track_uid"])
        if track:
            self._save_track(track, begin, tag, min(e["ts"], track["last_ts"]))
        self.events_made += 1
        ev["camera_name"] = self.cam.name
        if ev.get("action"):
            ev["action_label"] = ACTION_LABELS.get(ev["action"], ev["action"])
        self.emit("event", ev)

    def info(self) -> dict:
        return {"id": self.cam.id, "name": self.cam.name, "status": self.status, "error": self.error,
                "processed": self.processed, "events": self.events_made, "fps": self.fps, "ms_per_frame": 0.0,
                "zones": [z.name for z in self.cam.zones], "is_file": True, "active_tracks": self._active, "progress": None}


# --- recording ------------------------------------------------------------------------------------------------
def record(quality: int = 60):
    import cv2

    from .config import load_settings
    from .detector import Detector, pick_device
    from .phase2 import Clip
    from .pipeline import CameraWorker
    from .tagger import Tagger
    from .vehicle_colour import ColourJudge

    class Recorder(CameraWorker):
        def __init__(self, *args, folder: Path, **kw):
            super().__init__(*args, **kw)
            self.folder, self.draw_always, self.times, self.people = folder, True, [], []

        def process(self, frame, ts, pos, found=None):
            super().process(frame, ts, pos, found)
            img = cv2.imdecode(_np(self.latest_jpeg), cv2.IMREAD_COLOR)
            img = cv2.resize(img, (640, round(640 * img.shape[0] / img.shape[1])), interpolation=cv2.INTER_AREA)
            cv2.imwrite(str(self.folder / f"{len(self.times):04d}.jpg"), img,
                        [cv2.IMWRITE_JPEG_QUALITY, quality, cv2.IMWRITE_JPEG_OPTIMIZE, 1])
            self.times.append(pos)
            self.people.append(sum(t["object"] == "person" and t["last_ts"] == ts for t in self.tracks.values()))

    def _np(data: bytes):
        import numpy as np
        return np.frombuffer(data, np.uint8)

    s = load_settings()
    s.raw["processing"]["fps"] = 4
    det = Detector(s.weights, confidence=float(s.get("model", "confidence", default=0.35)),
                   image_size=s.get("model", "image_size", default="auto"), device=pick_device("auto"),
                   classes=s.get("model", "classes", default=[]) or None,
                   class_confidence=s.get("model", "class_confidence", default={}) or None)
    clip = Clip()
    clip._prepare()
    shutil.rmtree(FOLDER, ignore_errors=True)
    shutil.rmtree(s.snapshot_dir / SNAPSHOTS, ignore_errors=True)
    for cam in s.cameras:
        folder = FOLDER / cam.id
        folder.mkdir(parents=True)
        db = Database(Path(tempfile.mkdtemp()) / "record.db")
        w = Recorder(cam, s, db, det, lambda kind, data: None, realtime=False, source_tag="sample", start_time=0.0,
                     loop=False, snap_prefix=SNAPSHOTS, tagger=Tagger(), colours=ColourJudge(clip), folder=folder)
        w.run()
        if w.status != "finished":
            raise RuntimeError(f"{cam.id}: {w.error}")
        events = db.query("SELECT track_uid, object, colour, zone, ts, conf, snapshot, video_pos, x, y, w, h, action, plate, "
                          "plate_conf, tags FROM events ORDER BY ts, id")
        tracks = db.query("SELECT track_uid, object, colour, first_ts, last_ts, first_x, first_y, last_x, last_y, max_move, "
                          "zone, snapshot, path, conf FROM tracks ORDER BY first_ts")
        fps = (len(w.times) - 1) / w.times[-1]
        (FOLDER / f"{cam.id}.json").write_text(json.dumps({"fps": round(fps, 3), "frames": len(w.times), "people": w.people,
                                                           "events": events, "tracks": tracks}), encoding="utf-8")
        print(f"{cam.name}: {len(w.times)} pictures at {fps:.1f} a second, {len(events)} sightings, {len(tracks)} tracks")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    record()
