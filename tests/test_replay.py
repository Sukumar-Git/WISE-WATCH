"""The light online demo (app/replay.py): the whole dashboard with no AI package installed."""
import json
import subprocess
import sys
import time

import pytest

from app import replay
from app.config import ROOT, load_settings
from app.db import Database


@pytest.fixture
def clip():
    return json.loads((replay.FOLDER / "cam2.json").read_text(encoding="utf-8"))


def test_every_recorded_picture_is_there():
    for cam in load_settings().cameras:
        clip = json.loads((replay.FOLDER / f"{cam.id}.json").read_text(encoding="utf-8"))
        assert clip["frames"] == len(clip["people"]) == len(list((replay.FOLDER / cam.id).glob("*.jpg")))
        for e in clip["events"]:
            assert (ROOT / "data" / "snapshots" / e["snapshot"]).exists()


def test_a_replay_makes_live_sightings_like_a_camera(tmp_path, clip, monkeypatch):
    db, sent = Database(tmp_path / "t.db"), []
    w = replay.ReplayWorker(load_settings().camera("cam2"), db, lambda kind, ev: sent.append((kind, ev)))
    w.fps = 4000        # the whole recording in a blink
    w.steps = [(at / 1000, leaving, item) for at, leaving, item in w.steps]
    monkeypatch.setattr(time, "time_ns", iter([1, 2]).__next__)
    w._play()
    assert len(sent) == len(clip["events"]) and all(k == "event" and e["source"] == "live" for k, e in sent)
    assert db.one("SELECT COUNT(*) n FROM events WHERE source='live'")["n"] == len(clip["events"])
    assert w.latest_jpeg[:2] == b"\xff\xd8" and w.info()["events"] == len(clip["events"])
    tracks = db.query("SELECT * FROM tracks")
    assert len(tracks) == len(clip["tracks"]) and all(t["path"] and t["first_event"] for t in tracks if t["last_ts"] > t["first_ts"] + 2)
    w._play()           # the loop starts again: new people, not the old ones once more
    assert db.one("SELECT COUNT(*) n FROM tracks")["n"] == 2 * len(clip["tracks"])


def test_the_demo_starts_without_any_ai_package(tmp_path):
    """In its own process, with the AI packages blocked, as on the small server."""
    code = f"""
import sys, os, time
for name in ("torch", "torchvision", "ultralytics", "onnxruntime", "fast_plate_ocr", "open_image_models", "PIL"):
    sys.modules[name] = None
from app import main
from app.config import load_settings
from app.search import search
s = load_settings(); s.raw["storage"]["database"] = r"{tmp_path / 'demo.db'}"
main.start_everything(s)
time.sleep(4)
S = main.S
assert S.detector is None and S.model_error is None
assert [w.status for w in S.workers.values()] == ["running", "running"]
assert all(w.latest_jpeg for w in S.workers.values())
assert search(S.db, S.parser, "person in a jacket")["count"] > 0
assert search(S.db, S.parser, "man with a dog")["count"] == 0
from fastapi.testclient import TestClient
c = TestClient(main.app)
assert c.post("/login", data=dict(username="admin", password="a-test-password", next="/"), follow_redirects=False).status_code == 303
assert c.get("/api/status").json()["model"] == {{**c.get("/api/status").json()["model"], "loaded": True, "label": "Demo replay"}}
for r in (c.post("/api/videos", files=dict(file=("a.mp4", b"x"))), c.post("/api/p2/accuracy/run"), c.post("/api/p2/clip/start")):
    assert r.status_code == 400 and "demo" in r.json()["detail"], r.text
main.stop_everything()
print("FINE", flush=True)
os._exit(0)
"""
    import os
    env = {**os.environ, "WISEWATCH_DEMO": "1", "WISEWATCH_ENV": str(tmp_path / "none.env"), "WISEWATCH_USERNAME": "admin",
           "WISEWATCH_PASSWORD": "a-test-password", "WISEWATCH_PBKDF2_ROUNDS": "1000"}
    r = subprocess.run([sys.executable, "-W", "ignore", "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert "FINE" in r.stdout, r.stdout[-2000:] + r.stderr[-3000:]


def test_the_full_app_is_not_a_demo(monkeypatch):
    monkeypatch.delenv("WISEWATCH_DEMO", raising=False)
    assert not replay.on()
