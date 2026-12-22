"""End-to-end test with the real YOLO model and the real sample video.

Video -> YOLO -> tracker -> event store -> Live Watch alert (WhatsApp send mocked)
-> dashboard API (search, alerts, report, follow, snapshots, live push).
"""
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.auth import Auth

from app import main
from app.config import load_settings
from app.notify import SendResult


class MockWhatsApp:
    def __init__(self):
        self.sent = []

    def send(self, text, photo=None):
        self.sent.append((text, photo))
        return SendResult("sent", "whatsapp", "mocked in test")

    def channels(self):
        return {"whatsapp": True, "telegram": False}


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("e2e")
    s = load_settings()
    s.raw["storage"] = {"database": str(tmp / "e2e.db"), "snapshots": str(main.load_settings().snapshot_dir)}
    s.raw["app"]["open_browser"] = False
    main.S.__init__()
    main.start_everything(settings=s, start_cameras=False)
    mock = MockWhatsApp()
    main.S.notifier = mock
    main.S.watch.notifier = mock
    main.S.watch.sync_send = True
    # WiseWatch is behind a login now: sign this test client in once.
    main.S.auth = Auth(s, username="tester", password="test-pass-123", secret=b"e2e-secret", key_path=tmp / "session.key")
    with TestClient(main.app) as c:
        assert c.get("/api/status").status_code == 401
        r = c.post("/login", json={"username": "tester", "password": "test-pass-123"})
        assert r.status_code == 200, r.text
        c.mock = mock
        yield c
    main.stop_everything()
    main.S.db.close()


def test_status_and_demo_history(client):
    st = client.get("/api/status").json()
    assert st["model"]["loaded"] is True
    assert "bicycle" in st["model"]["classes"]
    assert st["demo"]["events"] > 1000
    ov = client.get("/api/overview").json()
    assert ov["events"] > 100 and len(ov["hours"]) >= 10


def test_full_pipeline_alert(client):
    r = client.post("/api/watches", json={"text": "white car in the parking"})
    assert r.status_code == 200, r.text
    assert {c["value"] for c in r.json()["understood"]} >= {"white car", "parking"}

    received = []
    with client.websocket_connect("/ws") as ws:
        # run the real gate video through the real pipeline, as a live camera
        from app.pipeline import CameraWorker
        cam = main.S.settings.camera("cam1")
        w = CameraWorker(cam, main.S.settings, main.S.db, main.S.detector, main.emit,
                         realtime=False, source_tag="live", loop=False)
        t = threading.Thread(target=w.run)
        t.start()
        deadline = time.time() + 120
        while time.time() < deadline and not any(m["type"] == "alert" for m in received):
            received.append(json.loads(ws.receive_text()))
        t.join(timeout=120)
    assert w.status == "finished" and w.events_made >= 5
    kinds = {m["type"] for m in received}
    assert "event" in kinds and "alert" in kinds

    alerts = client.get("/api/alerts").json()
    mine = [a for a in alerts if a["watch_text"] == "white car in the parking"]
    assert mine and mine[0]["status"] == "sent"
    assert mine[0]["event"]["object"] == "car" and mine[0]["event"]["colour"] == "white"
    text, photo = client.mock.sent[0]
    assert "white car at the parking" in text and photo.exists()
    snap = client.get("/snapshots/" + mine[0]["event"]["snapshot"])
    assert snap.status_code == 200 and snap.headers["content-type"] == "image/jpeg"


def test_search_finds_live_and_demo(client):
    res = client.get("/api/search", params={"q": "white car in the parking"}).json()
    assert res["count"] >= 1
    first = res["results"][0]
    assert first["has_clip"] is True and first["video_pos"] is not None
    clip = client.get(f"/media/{first['camera']}", headers={"Range": "bytes=0-99"})
    assert clip.status_code in (200, 206)
    res = client.get("/api/search", params={"q": "person in red on the lawn"}).json()
    assert res["count"] >= 1


def test_report(client):
    rep = client.post("/api/report/run").json()
    assert rep["total"] > 100
    kinds = {f["kind"] for f in rep["flags"]}
    assert {"busy", "late", "loiter"} <= kinds, rep["flags"]
    assert client.get("/api/report/latest").json()["id"] == rep["id"]


def test_follow(client):
    people = client.get("/api/people").json()
    assert people
    res = client.get(f"/api/follow/{people[0]['event_id']}").json()
    assert res["path"] and res["path"][0]["camera_name"]


def test_bad_input_is_friendly(client):
    r = client.post("/api/watches", json={"text": "   "})
    assert r.status_code == 400 and "Type what to watch" in r.json()["detail"]
    assert client.get("/api/follow/999999999").status_code == 404


def test_status_shows_features(client):
    st = client.get("/api/status").json()
    assert st["model"]["label"].startswith("YOLO26")
    assert st["features"]["plates"]["on"] is True, st["features"]
    print(st["features"])
    assert st["features"]["wider_list"]["on"] is True


def test_unusual_feed(client):
    r = client.get("/api/unusual?hours=48").json()
    assert "events" in r and "counts" in r


def test_look_closer_finds_the_tripod(client):
    # the courtyard sample has a camera tripod standing on the grass that nobody tracks
    r = client.post("/api/look-closer", json={"word": "tripod", "q": "courtyard", "seconds": 60})
    assert r.status_code == 200, r.text
    assert r.json()["results"], r.json()
    bad = client.post("/api/look-closer", json={"word": "zzzz"})
    assert bad.status_code == 400


def test_upload_a_video(client, tmp_path):
    import cv2
    src = cv2.VideoCapture(str(main.ROOT / "samples" / "courtyard.mp4"))
    fps = src.get(cv2.CAP_PROP_FPS) or 25
    clip = tmp_path / "my clip.mp4"
    out = None
    for _ in range(int(fps * 6)):
        ok, f = src.read()
        if not ok:
            break
        if out is None:
            out = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"mp4v"), fps, (f.shape[1], f.shape[0]))
        out.write(f)
    out.release()
    src.release()
    assert client.post("/api/videos", files={"file": ("notes.txt", b"hello", "text/plain")}).status_code == 400
    assert client.post("/api/videos", files={"file": ("broken.mp4", b"not a video", "video/mp4")}).status_code == 400
    with clip.open("rb") as fh:
        r = client.post("/api/videos", files={"file": ("my clip.mp4", fh, "video/mp4")})
    assert r.status_code == 200, r.text
    cam_id = r.json()["id"]
    for _ in range(240):
        info = [v for v in client.get("/api/videos").json() if v["id"] == cam_id][0]
        if info["state"] in ("done", "error"):
            break
        time.sleep(0.5)
    assert info["state"] == "done", info
    found = client.get("/api/search", params={"q": "people"}).json()
    assert any(e["camera"] == cam_id for e in found["results"]), "uploaded video is not searchable"
    assert client.delete(f"/api/videos/{cam_id}").status_code == 200
