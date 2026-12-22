"""Phase 2 logic and API without the 300 MB CLIP file, so it is tested on every computer.

ColourClip stands in for CLIP: a picture's "embedding" is its average colour and a sentence's is the colour it
names. The ranking, filters, re-identification, scoring and API around it are the real code."""
import hashlib
import json
import time
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import main, phase2
from app.auth import Auth
from app.config import load_settings
from app.db import Database
from app.query import QueryParser

COLOURS = {"red": (255, 0, 0), "green": (0, 255, 0), "blue": (0, 0, 255)}


class ColourClip:
    ready, state, progress, error = True, "ready", 1.0, ""

    def start(self):
        pass

    def encode_text(self, texts):
        return phase2._norm(np.array([next((c for w, c in COLOURS.items() if w in t), (90, 90, 90)) for t in texts], float))

    def encode_images(self, images):
        return phase2._norm(np.array([np.asarray(i.convert("RGB"), float).mean(axis=(0, 1)) + 1 for i in images]))


# uid, camera, source, object, colour, zone
THINGS = [("car-red", "cam1", "live", "car", "red", "parking"), ("car-blue", "cam1", "live", "car", "blue", "main gate"),
          ("p-red-1", "cam1", "live", "person", "red", "main gate"), ("p-red-2", "cam2", "live", "person", "red", "walkway"),
          ("p-green", "cam2", "live", "person", "green", "lawn"), ("p-up", "up1", "upload", "person", "blue", None)]


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(phase2, "METRICS_FILE", tmp_path / "metrics.json")
    s = load_settings()
    s.raw["storage"] = {"database": str(tmp_path / "p.db"), "snapshots": str(tmp_path)}
    main.S.__init__()
    main.S.settings, main.S.db = s, Database(tmp_path / "p.db")
    main.S.camera_names = {"cam1": "Gate Camera", "cam2": "Courtyard Camera", "up1": "My video"}
    main.S.parser = QueryParser(["person", "car", "bicycle"], ["main gate", "parking", "walkway", "lawn"],
                                list(main.S.camera_names.items()), {})
    main.S.uploads = {"up1": None}
    main.S.auth = Auth(s, username="boss", password="boss-pass-1", viewer_username="guard", viewer_password="guard-pass-1",
                       secret=b"phase2-secret" * 3)
    main.S.clip = ColourClip()
    main.S.embedder = phase2.Embedder(main.S.db, main.S.clip, tmp_path)
    now = time.time()
    for i, (uid, cam, src, obj, colour, zone) in enumerate(THINGS):
        Image.new("RGB", (200, 100), tuple(max(0, v - i * 3) for v in COLOURS[colour])).save(tmp_path / f"{uid}.png")
        eid = main.S.db.add_event({"camera": cam, "track_uid": uid, "object": obj, "colour": colour, "zone": zone,
                                   "ts": now - i, "conf": 0.9, "snapshot": f"{uid}.png", "source": src,
                                   "x": 0.5, "y": 0.5, "w": 0.3, "h": 0.6})
        main.S.db.upsert_track({"track_uid": uid, "camera": cam, "object": obj, "colour": colour, "first_ts": now - i,
                                "last_ts": now - i + 1, "first_x": .5, "first_y": .5, "last_x": .5, "last_y": .5, "max_move": 0,
                                "zone": zone, "snapshot": f"{uid}.png", "source": src, "first_event": eid, "conf": 0.9})
    yield main.S
    main.S.db.close()
    main.S.__init__()


@pytest.fixture()
def client(world):
    world.embedder.step()
    c = TestClient(main.app)
    assert c.post("/login", json={"username": "boss", "password": "boss-pass-1"}).status_code == 200
    return c


def ask(client, q, **kw):
    r = client.get("/api/p2/ask", params={"q": q, **kw})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- embeddings
def test_every_tracked_object_is_embedded_once(world):
    e = world.embedder
    assert (e.pending(), e.done()) == (len(THINGS), 0)
    assert e.step() == len(THINGS)
    assert (e.pending(), e.done(), e.step()) == (0, len(THINGS), 0)


def test_a_missing_picture_is_skipped_not_fatal(world, tmp_path):
    (tmp_path / "p-up.png").unlink()
    assert world.embedder.step() == len(THINGS)
    assert len(world.embedder._matrix()[0]) == len(THINGS) - 1


def test_tidy_drops_rows_whose_sighting_is_gone(world):
    world.embedder.step()
    world.db.execute("DELETE FROM events WHERE track_uid='car-red'")
    world.embedder.tidy()
    assert world.embedder.done() == len(THINGS) - 1


def test_crop_box_stays_inside_the_picture():
    img = Image.new("RGB", (100, 80))
    assert crop_size(img, 0.02, 0.02, 0.1, 0.1) <= (100, 80)
    assert phase2.crop_box(img, 0.5, 0.5, 2, 2).size == (100, 80)


def crop_size(img, *box):
    return phase2.crop_box(img, *box).size


# ---------------------------------------------------------------- ask in words
def test_ask_ranks_the_named_thing_and_colour_first(client):
    r = ask(client, "red car")
    assert r["results"][0]["track_uid"] == "car-red"
    assert {x["object"] for x in r["results"]} == {"car"}
    assert r["results"][0]["match"] > r["results"][-1]["match"]


def test_ask_can_be_limited_to_videos_live_or_one_camera(client):
    assert {x["track_uid"] for x in ask(client, "person", scope="videos")["results"]} == {"p-up"}
    assert "p-up" not in {x["track_uid"] for x in ask(client, "person", scope="live")["results"]}
    assert {x["camera"] for x in ask(client, "person", camera="cam2")["results"]} == {"cam2"}


def test_ask_uses_the_place_in_the_sentence(client):
    r = ask(client, "red person in the walkway")
    assert r["results"][0]["track_uid"] == "p-red-2"
    assert "walkway" in r["facts"]["places"]


def test_ask_says_so_when_nothing_like_that_was_seen(client):
    assert ask(client, "bicycle")["notes"][0]["code"] == "none_detected"
    assert ask(client, "")["results"] == []


def test_ask_refuses_bad_input_and_waits_for_the_model(client, world):
    assert client.get("/api/p2/ask", params={"q": "x" * 301}).status_code == 422
    assert client.get("/api/p2/ask", params={"q": "car", "scope": "moon"}).status_code == 422
    world.clip = phase2.Clip(path=phase2.ROOT / "no-such-model.ts")
    assert client.get("/api/p2/ask", params={"q": "car"}).status_code == 409


# ---------------------------------------------------------------- the same person elsewhere
def test_reid_finds_the_same_person_on_another_camera(client):
    r = client.get("/api/p2/reid/p-red-1").json()
    assert r["matches"][0]["track_uid"] == "p-red-2" and r["matches"][0]["likely_same"]
    assert all(m["track_uid"] != "p-red-1" and m["object"] == "person" for m in r["matches"])
    assert not next(m for m in r["matches"] if m["track_uid"] == "p-green")["likely_same"]
    assert client.get("/api/p2/reid/nobody").status_code == 404


def test_people_lists_only_people(client):
    people = client.get("/api/p2/people").json()["people"]
    assert {p["track_uid"] for p in people} == {"p-red-1", "p-red-2", "p-green", "p-up"}


# ---------------------------------------------------------------- saved indexes and roles
def test_index_is_saved_listed_and_checked(client):
    idx = {"key": "k1", "name": "a.mp4", "model": "m", "t": [0.0]}
    assert client.put("/api/r1/index/k1", content=json.dumps(idx)).json()["ok"]
    assert client.get("/api/r1/index/k1").json() == idx
    assert [i["key"] for i in client.get("/api/r1/index").json()["indexes"]] == ["k1"]
    assert client.get("/api/r1/index/none").status_code == 404
    for bad in (b"not json", json.dumps({**idx, "key": "k2"}).encode(), b'{"key": "k1"}'):
        assert client.put("/api/r1/index/k1", content=bad).status_code == 400
    assert client.get("/api/r1/samples/secret.mp4").status_code == 404


def test_ask_and_metrics_is_for_admins_only(client):
    v = TestClient(main.app)
    assert v.post("/login", json={"username": "guard", "password": "guard-pass-1"}).status_code == 200
    for path in ("/api/p2/ask?q=car", "/api/p2/people", "/api/p2/metrics", "/api/p2/status", "/api/p2/reid/x"):
        assert v.get(path).status_code == 403, path
    for path in ("/api/r1/index", "/api/r1/samples/main_gate.mp4"):      # the Timeline (R1) stays open to users
        assert v.get(path).status_code == 200, path
    for path in ("/api/p2/accuracy/run", "/api/p2/speed", "/api/p2/clip/start"):
        assert v.post(path, json={}).status_code == 403, path
    assert TestClient(main.app).get("/api/p2/people").status_code == 401


# ---------------------------------------------------------------- metrics
def fake_yolo(path):
    """Finds one person, in the right place, in every picture."""
    boxes = SimpleNamespace(xyxy=np.array([[0, 0, 10, 10.]]), cls=np.array([0]), conf=np.array([.9]))
    boxes.cpu = lambda: SimpleNamespace(numpy=lambda: boxes)
    return SimpleNamespace(names={0: "person"}, predict=lambda *a, **k: [SimpleNamespace(boxes=boxes)])


@pytest.fixture()
def eval_dir(tmp_path):
    d = tmp_path / "eval"
    d.mkdir()
    person = {"cls": "person", "box": [0, 0, 10, 10], "difficult": False}
    frames = []
    for i, boxes in enumerate([[person], [person], [{**person, "cls": "car"}]]):
        Image.new("RGB", (20, 20), (200, 10 * i, 0)).save(d / f"{i}.png")
        frames.append({"file": f"{i}.png", "boxes": boxes})
    (d / "labels.json").write_text(json.dumps({"frames": frames, "classes": ["person", "car"], "source": "s", "rule": "r"}))
    return d


def test_accuracy_run_measures_precision_and_recall(eval_dir, monkeypatch, tmp_path):
    import ultralytics
    monkeypatch.setattr(ultralytics, "YOLO", fake_yolo)
    seen = []
    r = phase2.run_accuracy([tmp_path / "yolo-x.pt"], eval_dir=eval_dir, on_progress=lambda m, f: seen.append(f))
    got = r["models"][0]
    assert got["model"] == "yolo-x" and r["labelled_boxes"] == 3 and seen[-1] == 1
    assert (got["overall"]["precision"], got["overall"]["recall"]) == (0.6667, 0.6667)


def test_text_search_eval_scores_every_query(eval_dir):
    r = phase2.run_text_eval(ColourClip(), eval_dir, k=2)
    assert {q["class"] for q in r["queries"]} == {"person", "car"}
    assert 0 <= r["mean_ap"] <= 1 and r["frames"] == 3


def test_average_precision():
    assert phase2._average_precision([True, True, False]) == 1
    assert phase2._average_precision([False, True]) == 0.5
    assert phase2._average_precision([False]) == 0


def wait_for_job():
    for _ in range(200):
        if not main.S.acc_job["running"]:
            return
        time.sleep(0.02)
    raise AssertionError("The accuracy job did not finish")


def test_accuracy_job_saves_its_result_and_reports_a_failure(client, monkeypatch):
    monkeypatch.setattr(phase2, "run_accuracy", lambda files, conf, on_progress: (on_progress("m", .5), {"frames": 200})[1])
    assert client.post("/api/p2/accuracy/run").json()["started"]
    wait_for_job()
    assert client.get("/api/p2/metrics").json()["accuracy"]["frames"] == 200

    def broken(*a, **k):
        raise RuntimeError("no disk")
    monkeypatch.setattr(phase2, "run_accuracy", broken)
    client.post("/api/p2/accuracy/run")
    wait_for_job()
    assert "no disk" in client.get("/api/p2/metrics").json()["accuracy_job"]["error"]


def test_speed_history_keeps_the_last_ten(client):
    for i in range(12):
        client.post("/api/p2/speed", json={"runs": [{"backend": "webgpu", "fps": i}]})
    m = client.get("/api/p2/metrics").json()
    assert len(m["speed_history"]) == 10 and m["speed"]["runs"][0]["fps"] == 11


# ---------------------------------------------------------------- loading the model
def test_clip_download_and_a_broken_file_are_reported(tmp_path):
    src = tmp_path / "server.bin"
    src.write_bytes(b"not a model")
    c = phase2.Clip(path=tmp_path / "m" / "clip.ts", url=src.as_uri(), sha256=hashlib.sha256(b"not a model").hexdigest())
    assert c.state == "missing"
    c._prepare()
    assert c.path.read_bytes() == b"not a model" and c.progress == 1
    assert c.state == "error" and c.error and not c.ready


# ---------------------------------------------------------------- settings used by Docker and the tests
def test_host_and_port_can_come_from_the_environment(monkeypatch):
    s = load_settings()
    monkeypatch.delenv("WISEWATCH_HOST", raising=False)
    monkeypatch.delenv("WISEWATCH_PORT", raising=False)
    s.env = {}
    assert (s.host, s.port) == ("127.0.0.1", 8000)
    monkeypatch.setenv("WISEWATCH_HOST", "0.0.0.0")
    monkeypatch.setenv("WISEWATCH_PORT", "8055")
    assert (s.host, s.port) == ("0.0.0.0", 8055)


def test_perf_script_verdict():
    from scripts.perf import verdict
    ok = verdict({"seconds": 60, "frames": 600}, 10, 120)
    assert ok["pass"] and ok["frames_per_second"] == 10 and ok["times_faster_than_real_time"] == 10
    assert not verdict({"seconds": 120, "frames": 600}, 10, 120)["pass"]
