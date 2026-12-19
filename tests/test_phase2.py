"""Phase 2 (MC-2): R1 index storage, R2 CLIP text search, re-identification, accuracy scoring, speed records."""
import json

import pytest
from fastapi.testclient import TestClient

from app import main, phase2
from app.auth import Auth
from app.config import load_settings


def test_score_frames_counts_right_wrong_missed():
    frames = [{"boxes": [{"cls": "person", "box": [0, 0, 10, 10], "difficult": False},
                         {"cls": "car", "box": [20, 20, 40, 40], "difficult": False},
                         {"cls": "person", "box": [50, 50, 60, 60], "difficult": True}]}]
    preds = [[{"cls": "person", "box": [0, 0, 10, 11], "conf": .9},      # right
              {"cls": "person", "box": [0, 0, 10, 10], "conf": .8},      # duplicate: wrong
              {"cls": "car", "box": [100, 100, 120, 120], "conf": .7},   # wrong place
              {"cls": "person", "box": [50, 50, 60, 60], "conf": .6}]]   # on a "difficult" label: ignored
    r = phase2.score_frames(frames, preds)
    assert r["per_class"]["person"] == {"tp": 1, "fp": 1, "fn": 0, "precision": .5, "recall": 1.0}
    assert r["per_class"]["car"]["fn"] == 1 and r["per_class"]["car"]["fp"] == 1
    assert r["overall"]["tp"] == 1 and r["overall"]["fp"] == 2 and r["overall"]["fn"] == 1


def test_eval_set_has_200_hand_labelled_frames():
    meta = json.loads((phase2.EVAL_DIR / "labels.json").read_text())
    assert len(meta["frames"]) == 200
    assert "VOC 2007" in meta["source"]
    assert all((phase2.EVAL_DIR / f["file"]).exists() for f in meta["frames"])


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    if not phase2.CLIP_FILE.exists():
        pytest.skip("CLIP model not downloaded yet")
    tmp = tmp_path_factory.mktemp("p2")
    real = phase2.METRICS_FILE
    phase2.METRICS_FILE = tmp / "metrics.json"          # never touch the real results file
    if real.exists():
        phase2.METRICS_FILE.write_text(real.read_text())
    s = load_settings()
    s.raw["storage"] = {"database": str(tmp / "p2.db"), "snapshots": str(main.load_settings().snapshot_dir)}
    s.raw["app"]["open_browser"] = False
    main.S.__init__()
    main.start_everything(settings=s, start_cameras=False)
    main.S.auth = Auth(s, username="tester", password="test-pass-123", secret=b"p2-secret", key_path=tmp / "session.key")
    main.S.clip._prepare()                      # load CLIP now (no thread)
    while main.S.embedder.step():               # embed the demo week
        pass
    with TestClient(main.app) as c:
        assert c.post("/login", json={"username": "tester", "password": "test-pass-123"}).status_code == 200
        yield c
    main.stop_everything()
    main.S.db.close()
    phase2.METRICS_FILE = real


def test_ask_in_words_finds_the_right_things(client):
    st = client.get("/api/p2/status").json()
    assert st["clip"]["state"] == "ready" and st["embedded"] > 1000 and st["pending"] == 0
    r = client.get("/api/p2/ask", params={"q": "red bike near gate"}).json()
    assert r["ms"] < 2000 and r["results"]
    assert r["results"][0]["object"] == "bicycle" and r["results"][0]["camera_name"] == "Gate Camera"
    car = client.get("/api/p2/ask", params={"q": "white car in the parking"}).json()["results"][0]
    assert car["object"] == "car"


def test_reidentification_returns_ranked_people_from_other_clips(client):
    ppl = client.get("/api/p2/people").json()["people"]
    assert ppl
    r = client.get(f"/api/p2/reid/{ppl[0]['track_uid']}").json()
    sims = [m["similarity"] for m in r["matches"]]
    assert sims == sorted(sims, reverse=True)
    assert all(m["object"] == "person" for m in r["matches"])


def test_r1_index_saved_and_reused(client):
    idx = {"key": "abc123", "name": "clip.mp4", "model": "yolo11n-640-v1", "t": [0.0, 0.25], "cls": [0, 0],
           "track": [1, 1], "conf": [.9, .8], "x": [.1, .1], "y": [.2, .2], "w": [.1, .1], "h": [.3, .3]}
    assert client.put("/api/r1/index/abc123", content=json.dumps(idx)).status_code == 200
    assert client.get("/api/r1/index/abc123").json()["t"] == [0.0, 0.25]
    assert any(i["key"] == "abc123" for i in client.get("/api/r1/index").json()["indexes"])
    assert client.put("/api/r1/index/other", content=json.dumps(idx)).status_code == 400
    assert client.get("/api/r1/samples/main_gate.mp4").status_code == 200
    assert client.get("/api/r1/samples/../config.yaml").status_code == 404


def test_speed_and_metrics_records(client):
    body = {"browser": "test", "threads": 1, "runs": [{"backend": "wasm", "fps": 3.2, "frames": 40}, {"backend": "nope"}]}
    rec = client.post("/api/p2/speed", json=body).json()
    assert [r["backend"] for r in rec["runs"]] == ["wasm"]
    m = client.get("/api/p2/metrics").json()
    assert m["speed"]["runs"][0]["fps"] == 3.2
    assert m["accuracy"]["frames"] == 200


def test_telugu_and_hindi_become_english_for_clip():
    from app.lang import to_english
    assert to_english("గేటు దగ్గర ఎర్ర సైకిల్")["text"] == "red bicycle near gate"
    assert to_english("gate daggara red bike")["text"] == "red bike near gate"
    assert to_english("गेट के पास लाल साइकिल")["text"] == "red bicycle near gate"
    assert to_english("పార్కింగ్‌లో తెల్ల కారు")["text"] == "white car in parking"
    assert to_english("काली जैकेट वाला आदमी")["text"] == "person with black jacket"
    en = to_english("red bike near gate")
    assert en["text"] == "red bike near gate" and not en["changed"]


def test_ask_in_telugu_and_hindi(client):
    for q in ("గేటు దగ్గర ఎర్ర సైకిల్", "गेट के पास लाल साइकिल"):
        r = client.get("/api/p2/ask", params={"q": q}).json()
        assert r["understood"]["changed"]
        assert r["results"][0]["object"] == "bicycle" and r["results"][0]["camera_name"] == "Gate Camera"
