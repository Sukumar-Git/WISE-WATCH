"""Demo history, so the dashboard has a full week of data the moment it opens.

How it works
  1. Once (already done for you): the sample videos are run through the real
     pipeline. Every real detection is saved to data/sample_template.json.
  2. Every time WiseWatch starts: those real detections are replayed at
     different times over the last 7 days, following a normal campus day
     (quiet at night, busy at 9 AM and 5 PM). A few unusual moments are added
     in the last 24 hours so the Night Report has something to show:
     a busy spike, two people at the main gate around 2 AM, and someone
     standing still for 7 minutes.

All of this is marked as demo data (source = 'demo'). It never mixes with
real camera events, and the dashboard has a button to clear it.

Build the template again (only if you change the sample videos):
    python -m app.demo --build-template
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import random
import shutil
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from .config import ROOT, load_settings
from .db import Database

log = logging.getLogger("wisewatch.demo")

TEMPLATE_PATH = ROOT / "data" / "sample_template.json"

# how many replays of each sample clip per hour of the day (a normal campus day)
HOUR_PROFILE = [0, 0, 0, 0, 0, 0, 0.3, 1, 3, 4, 2, 2, 3, 3, 2, 2, 3, 4, 3, 2, 1, 0.5, 0.2, 0]


# ----------------------------------------------------------------------------
def build_template(settings, detector, out_path: Path = TEMPLATE_PATH, plates=None, tagger=None, colours=None) -> dict:
    """Runs each camera's sample video through the real pipeline once."""
    from .pipeline import CameraWorker

    tmp_db_path = ROOT / "data" / "_template_build.db"
    if tmp_db_path.exists():
        tmp_db_path.unlink()
    snap_root = settings.snapshot_dir / "sample"
    if snap_root.exists():
        shutil.rmtree(snap_root)
    db = Database(tmp_db_path)
    template = {"built_at": time.time(), "cameras": {}}
    for cam in settings.cameras:
        if not cam.is_file:
            continue
        w = CameraWorker(cam, settings, db, detector, emit=lambda k, d: None, realtime=False,
                         source_tag="sample", start_time=0.0, loop=False, snap_prefix="sample",
                         plates=plates, tagger=tagger, colours=colours)
        w.run()
        if w.status != "finished":
            raise RuntimeError(f"{cam.id}: {w.error}")
        evs = db.query("SELECT * FROM events WHERE camera=? ORDER BY ts", (cam.id,))
        trs = db.query("SELECT * FROM tracks WHERE camera=?", (cam.id,))
        sts = db.query("SELECT * FROM stats WHERE camera=? ORDER BY minute", (cam.id,))
        duration = max([e["ts"] for e in evs] + [t["last_ts"] for t in trs] + [1.0])
        # people visible per 10-second slice (better than per minute for a short clip)
        template["cameras"][cam.id] = {
            "duration": duration,
            "events": [{k: e[k] for k in ("track_uid", "object", "colour", "zone", "ts", "conf", "snapshot",
                                          "video_pos", "x", "y", "w", "h", "action", "plate", "plate_conf",
                                          "tags")} for e in evs],
            "tracks": [{k: t[k] for k in ("track_uid", "object", "colour", "first_ts", "last_ts", "first_x",
                                          "first_y", "last_x", "last_y", "max_move", "zone", "snapshot", "path",
                                          "plate", "plate_conf")}
                       for t in trs],
            "peak_people": max([s["max_people"] for s in sts] + [0]),
        }
        log.info("Template %s: %d events, %d tracks", cam.id, len(evs), len(trs))
    db.close()
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(tmp_db_path) + suffix)
        if p.exists():
            p.unlink()
    out_path.write_text(json.dumps(template), encoding="utf-8")
    return template


def load_template(path: Path = TEMPLATE_PATH) -> dict | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


# ----------------------------------------------------------------------------
class _Writer:
    def __init__(self, db: Database):
        self.db = db
        self.events, self.tracks = [], []
        self.people = defaultdict(int)  # (camera, minute) -> people (overlapping replays add up)
        self.objects = defaultdict(int)
        self.n = 0

    def replay(self, cam_id: str, clip: dict, start: float, only_people: bool = False, max_tracks: int | None = None):
        self.n += 1
        tag = f"demo{self.n}"
        tracks = clip["tracks"]
        if only_people:
            tracks = [t for t in tracks if t["object"] == "person"]
        if max_tracks:
            tracks = tracks[:max_tracks]
        keep = {t["track_uid"] for t in tracks}
        for t in tracks:
            self.tracks.append({**t, "track_uid": f"{tag}-{t['track_uid']}", "camera": cam_id,
                                "first_ts": start + t["first_ts"], "last_ts": start + t["last_ts"],
                                "source": "demo", "first_event": None})
        for e in clip["events"]:
            if e["track_uid"] not in keep:
                continue
            self.events.append({**e, "track_uid": f"{tag}-{e['track_uid']}", "camera": cam_id,
                                "ts": start + e["ts"], "source": "demo"})
            self.objects[(cam_id, math.floor((start + e["ts"]) / 60) * 60)] += 1
        # people per minute: count tracks alive in each minute, per this replay
        alive = defaultdict(int)
        for t in tracks:
            if t["object"] != "person":
                continue
            m0 = math.floor((start + t["first_ts"]) / 60) * 60
            m1 = math.floor((start + t["last_ts"]) / 60) * 60
            m = m0
            while m <= m1:
                alive[m] += 1
                m += 60
        peak = clip.get("peak_people") or 0
        for m, n in alive.items():
            self.people[(cam_id, m)] += min(n, peak) if peak else n

    def flush(self):
        cols = ["camera", "track_uid", "object", "colour", "zone", "ts", "conf", "snapshot", "video_pos",
                "source", "x", "y", "w", "h", "action", "plate", "plate_conf", "tags"]
        with self.db._lock:
            c = self.db.conn
            c.executemany(f"INSERT INTO events ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                          [[e.get(k) for k in cols] for e in self.events])
            tcols = ["track_uid", "camera", "object", "colour", "first_ts", "last_ts", "first_x", "first_y",
                     "last_x", "last_y", "max_move", "zone", "snapshot", "source", "first_event", "path",
                     "plate", "plate_conf"]
            c.executemany(f"INSERT OR REPLACE INTO tracks ({','.join(tcols)}) VALUES ({','.join('?' * len(tcols))})",
                          [[t.get(k) for k in tcols] for t in self.tracks])
            keys = set(self.people) | set(self.objects)
            c.executemany(
                """INSERT INTO stats (camera, minute, max_people, objects, source) VALUES (?,?,?,?, 'demo')
                   ON CONFLICT(camera, minute) DO UPDATE SET max_people=MAX(stats.max_people, excluded.max_people),
                   objects=stats.objects + excluded.objects""",
                [(k[0], k[1], self.people.get(k, 0), self.objects.get(k, 0)) for k in keys])
            # link each demo track to its first event
            c.execute("""UPDATE tracks SET first_event = (SELECT MIN(id) FROM events e WHERE e.track_uid = tracks.track_uid)
                         WHERE source='demo' AND first_event IS NULL""")
            c.commit()


def rebuild_demo(db: Database, template: dict, now: float | None = None, days: int = 7) -> dict:
    """Deletes old demo rows and writes a fresh week of demo history ending now."""
    now = now or time.time()
    t0 = time.time()
    db.clear_source("demo")
    cams = template.get("cameras", {})
    if not cams:
        return {"events": 0}
    w = _Writer(db)
    today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    spike_hour = datetime.fromtimestamp(now - 5 * 3600).replace(minute=0, second=0, microsecond=0)

    for d in range(days, -1, -1):
        day = today - timedelta(days=d)
        rng = random.Random(day.strftime("%Y%m%d"))  # same day -> same history
        weekend = day.weekday() >= 5
        for hour in range(24):
            hstart = day + timedelta(hours=hour)
            if hstart.timestamp() > now:
                break
            for cam_id, clip in cams.items():
                weight = HOUR_PROFILE[hour] * (0.5 if weekend else 1.0)
                n = int(weight * rng.uniform(0.7, 1.3) + rng.random())
                if hstart == spike_hour:
                    n = max(n, 3) * 3  # the unusual busy hour
                for _ in range(n):
                    span = max(60.0, 3600 - clip["duration"])
                    start = hstart.timestamp() + rng.uniform(0, span)
                    if start + clip["duration"] > now:
                        continue
                    w.replay(cam_id, clip, start)

    # two people at the main gate around 2 AM (the most recent 2 AM)
    two_am = datetime.fromtimestamp(now).replace(hour=2, minute=7, second=0, microsecond=0)
    if two_am.timestamp() > now - 600:
        two_am -= timedelta(days=1)
    gate_cam = next((c for c, clip in cams.items() if any(e["zone"] == "main gate" for e in clip["events"])),
                    next(iter(cams)))
    w.replay(gate_cam, cams[gate_cam], two_am.timestamp(), only_people=True, max_tracks=2)

    # someone standing still for 7 minutes, about 9 hours ago
    loiter_cam = max(cams, key=lambda c: len(cams[c]["tracks"]))
    people = [t for t in cams[loiter_cam]["tracks"] if t["object"] == "person" and t.get("zone")]
    if people:
        base = people[len(people) // 2]
        start = now - 9 * 3600
        w.n += 1
        uid = f"demo{w.n}-loiter"
        w.tracks.append({**base, "track_uid": uid, "camera": loiter_cam, "first_ts": start,
                         "last_ts": start + 7 * 60, "max_move": 0.04, "last_x": base["first_x"],
                         "last_y": base["first_y"], "source": "demo", "first_event": None})
        ev = next((e for e in cams[loiter_cam]["events"] if e["track_uid"] == base["track_uid"]), None)
        if ev:
            w.events.append({**ev, "track_uid": uid, "camera": loiter_cam, "ts": start, "source": "demo"})
            # the loitering check fires once the person has stayed 5 minutes, as it would live
            w.events.append({**ev, "track_uid": uid, "camera": loiter_cam, "ts": start + 300, "source": "demo",
                             "action": "loitering", "tags": None})

    # one person in the same colour walking from the gate camera to the next camera, about 3 hours ago,
    # so Follow has a clear two-camera example. Both pictures are real crops from the sample videos.
    if len(cams) >= 2:
        ids = list(cams)
        pairs = []
        for colour in ("blue", "red", "grey", "black"):
            a = [t for t in cams[ids[0]]["tracks"] if t["object"] == "person" and t["colour"] == colour]
            b = [t for t in cams[ids[1]]["tracks"] if t["object"] == "person" and t["colour"] == colour]
            if a and b:
                pairs.append((a[0], b[0]))
        if pairs:
            ta, tb = pairs[0]
            start = now - 3 * 3600 - 17 * 60
            for cam_id, t, t_start, dur in ((ids[0], ta, start, 20.0), (ids[1], tb, start + 20.0 + 48.0, 35.0)):
                w.n += 1
                uid = f"demo{w.n}-walk"
                w.tracks.append({**t, "track_uid": uid, "camera": cam_id, "first_ts": t_start,
                                 "last_ts": t_start + dur, "source": "demo", "first_event": None})
                ev = next((e for e in cams[cam_id]["events"] if e["track_uid"] == t["track_uid"]), None)
                if ev:
                    w.events.append({**ev, "track_uid": uid, "camera": cam_id, "ts": t_start, "source": "demo"})

    w.flush()
    log.info("Demo history: %d events, %d tracks in %.1fs", len(w.events), len(w.tracks), time.time() - t0)
    return {"events": len(w.events), "tracks": len(w.tracks), "seconds": round(time.time() - t0, 2)}


# ----------------------------------------------------------------------------
# Making the demo week takes up to 20 seconds, so a restart keeps the last one if it was made a moment ago.
_STATE = "CREATE TABLE IF NOT EXISTS demo_state (id INTEGER PRIMARY KEY CHECK (id = 1), template TEXT, made REAL);"
FRESH_SECONDS = 6 * 3600


def still_fresh(db: Database, template: dict) -> float | None:
    """When the demo history in this database was made, if it is recent and from this same template. Else None."""
    db.ensure_schema(_STATE)
    row = db.one("SELECT template, made FROM demo_state")
    if not row or row["template"] != str(template.get("built_at")) or not 0 <= time.time() - row["made"] < FRESH_SECONDS:
        return None
    return row["made"] if db.one("SELECT 1 AS x FROM events WHERE source='demo' LIMIT 1") else None


def remember(db: Database, template: dict, made: float):
    db.ensure_schema(_STATE)
    db.execute("INSERT OR REPLACE INTO demo_state (id, template, made) VALUES (1, ?, ?)", (str(template.get("built_at")), made))


# ----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="WiseWatch demo data")
    ap.add_argument("--build-template", action="store_true", help="run the sample videos through the pipeline")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    s = load_settings()
    if args.build_template:
        from .detector import Detector, pick_device
        det = Detector(s.weights, confidence=float(s.get("model", "confidence", default=0.35)),
                       image_size=s.get("model", "image_size", default="auto"),
                       device=pick_device(s.get("model", "device", default="auto")),
                       classes=s.get("model", "classes", default=[]) or None)
        from .plates import PlateReader
        from .tagger import Tagger
        from .phase2 import Clip
        from .vehicle_colour import ColourJudge
        clip = Clip()
        clip._prepare()          # here, not in the background: the colours need it from the first car on
        build_template(s, det, plates=PlateReader(), tagger=Tagger(), colours=ColourJudge(clip))
        print("Template saved to", TEMPLATE_PATH)


if __name__ == "__main__":
    main()
