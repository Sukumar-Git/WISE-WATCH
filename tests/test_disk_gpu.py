"""The disk limit (app/disk.py) and carrying on after the graphics card fails (app/gpu.py)."""
import os
import subprocess
import sys
import time

import numpy as np
import pytest

from app import disk, gpu
from app.config import ROOT
from app.db import Database

DAY = 86400


@pytest.fixture
def store(tmp_path):
    """10 live sightings, a day apart, each with a 1000-byte picture; plus sample history and an upload, both older."""
    db, root, now = Database(tmp_path / "t.db"), tmp_path / "snaps", time.time()

    def add(cam, name, ts, source="live", saved=True):
        (root / cam).mkdir(parents=True, exist_ok=True)
        (root / cam / name).write_bytes(b"x" * 1000)
        os.utime(root / cam / name, (ts, ts))
        if saved:
            db.add_event({"camera": cam, "track_uid": name, "object": "person", "ts": ts - 0.05, "conf": .9,
                          "snapshot": f"{cam}/{name}", "source": source})
    for i in range(10):
        add("cam1", f"{i}.jpg", now - i * DAY - 3600)
    add("sample", "s.jpg", now - 90 * DAY, "demo")
    add("up1", "u.jpg", now - 90 * DAY, "upload")
    db.root, db.add, db.now = root, add, now
    yield db
    db.close()


def left(db):
    return sorted(int(p.stem) for p in (db.root / "cam1").glob("?.jpg"))


def free(monkeypatch, n):
    monkeypatch.setattr(disk, "free_bytes", lambda folder: n)


def test_over_the_limit_the_oldest_go_with_their_sightings(store, monkeypatch):
    free(monkeypatch, 10 ** 12)
    out = disk.trim(store, store.root, ["cam1"], max_bytes=5000)
    assert left(store) == [0, 1, 2, 3] and out["removed"] == 6 and out["bytes"] == 4000      # under 90% of 5000
    assert store.one("SELECT COUNT(*) n FROM events WHERE source='live'")["n"] == 4
    assert (store.root / "sample/s.jpg").exists() and (store.root / "up1/u.jpg").exists()
    assert store.one("SELECT COUNT(*) n FROM events WHERE source!='live'")["n"] == 2
    assert disk.trim(store, store.root, ["cam1"], max_bytes=5000)["removed"] == 0


def test_saved_moments_stay_and_do_not_count(store, monkeypatch):
    free(monkeypatch, 10 ** 12)
    for name in ("8.jpg", "9.jpg"):
        row = store.one("SELECT id FROM events WHERE snapshot=?", (f"cam1/{name}",))
        store.execute("INSERT INTO saved (event_id, note, who, saved_ts) VALUES (?, '', 'asha', 0)", (row["id"],))
    out = disk.trim(store, store.root, ["cam1"], max_bytes=5000)
    assert left(store) == [0, 1, 2, 3, 8, 9] and out["removed"] == 4 and out["bytes"] == 4000      # the 8 others are over 5000
    assert store.one("SELECT COUNT(*) n FROM saved s JOIN events e ON e.id = s.event_id")["n"] == 2
    disk.trim(store, store.root, ["cam1"], max_bytes=1)
    assert left(store) == [8, 9]


def test_under_the_limit_or_without_one_nothing_is_deleted(store, monkeypatch):
    free(monkeypatch, 10 ** 12)
    for limit in (10_000, 0):
        assert disk.trim(store, store.root, ["cam1"], max_bytes=limit, keep_free=5)["removed"] == 0
    assert len(left(store)) == 10


def test_a_full_disk_never_costs_the_last_24_hours(store, monkeypatch):
    free(monkeypatch, 0)
    disk.trim(store, store.root, ["cam1"], keep_free=3000)
    assert left(store) == [0, 1, 2, 3, 4, 5, 6]                 # only as much as is needed
    disk.trim(store, store.root, ["cam1"], keep_free=10 ** 9)
    assert left(store) == [0]


def test_pictures_without_a_sighting_go_first_and_brand_new_ones_stay(store, monkeypatch):
    free(monkeypatch, 10 ** 12)
    store.add("cam1", "lost.jpg", store.now - 50 * DAY, saved=False)
    store.add("cam1", "new.jpg", store.now, saved=False)
    disk.trim(store, store.root, ["cam1"], max_bytes=11_900)
    assert not (store.root / "cam1/lost.jpg").exists() and 0 in left(store)
    disk.trim(store, store.root, ["cam1"], max_bytes=1)
    assert left(store) == [] and (store.root / "cam1/new.jpg").exists()


def test_remove_stays_inside_the_pictures_folder(tmp_path):
    (tmp_path / "snaps").mkdir()
    (tmp_path / "keep.jpg").write_bytes(b"x")
    assert disk.remove(tmp_path / "snaps", ["../keep.jpg", "sample/a.jpg", "cam1/none.jpg"]) == 0
    assert (tmp_path / "keep.jpg").exists()


def test_on_a_full_disk_sightings_are_saved_without_pictures(tmp_path, monkeypatch):
    from app import pipeline as pl
    from app.config import Camera, load_settings
    s = load_settings()
    s.raw["storage"] = {"database": str(tmp_path / "w.db"), "snapshots": str(tmp_path / "snaps")}
    db, told = Database(s.db_path), []
    w = pl.CameraWorker(Camera(id="c", name="C", source="0"), s, db, None, lambda k, d: told.append(d))
    st = {"uid": "c-1", "object": "person", "colour": None, "event_ids": [], "snapshot": None, "first_ts": 1.0, "last_ts": 1.0,
          "first": (.5, .5), "last": (.5, .5), "max_move": 0.0, "path": []}
    make = lambda: st["event_ids"].append(w._make_event(np.zeros((90, 90, 3), np.uint8), st, (10, 10, 40, 80), 1.0, None, .9,  # noqa: E731
                                                        None, (.5, .5, .3, .7)))
    free(monkeypatch, disk.STOP_FREE - 1)
    make()
    assert told[0]["snapshot"] is None and not list((tmp_path / "snaps").rglob("*.jpg"))
    free(monkeypatch, disk.STOP_FREE)
    w._room_ts = 0
    make()
    assert told[1]["snapshot"] == "c/c-1_1.jpg" and (tmp_path / "snaps/c/c-1_1.jpg").exists()
    assert st["first_event"] == told[0]["id"]
    db.close()


# --- the graphics card ------------------------------------------------------------------------------------
class Model:
    def __init__(self, fails, error="CUDA error: an illegal memory access was encountered"):
        self.device, self.fails, self.error, self.calls = "0", fails, error, []

    def to_cpu(self):
        self.device = "cpu"

    def work(self):
        self.calls.append(self.device)
        if self.device != "cpu" and self.fails:
            self.fails -= 1
            raise RuntimeError(self.error)
        return "found"


@pytest.fixture
def card(monkeypatch):
    monkeypatch.setattr(gpu, "_lost", "")
    return lambda ok: monkeypatch.setattr(gpu, "works", lambda: ok)


def test_a_dead_card_moves_every_model_to_the_processor(card):
    from app.detector import pick_device
    card(False)
    a, b = Model(9), Model(0)
    assert gpu.run(a, a.work) == "found" and a.calls == ["0", "cpu"]     # the same picture, checked again
    assert "illegal memory" in gpu.lost()
    assert gpu.run(b, b.work) == "found" and b.calls == ["cpu"]          # does not even try the dead card
    assert pick_device("auto") == "cpu"


def test_a_card_that_was_full_gets_a_second_try_and_the_others_keep_it(card):
    card(True)
    a, b = Model(1, "CUDA out of memory"), Model(9, "CUDA out of memory")
    assert gpu.run(a, a.work) == "found" and a.calls == ["0", "0"]
    assert gpu.run(b, b.work) == "found" and b.calls == ["0", "0", "cpu"]
    assert not gpu.lost()


def test_other_errors_are_not_hidden(card):
    card(True)
    m = Model(1, "the picture is broken")
    with pytest.raises(RuntimeError, match="broken"):
        gpu.run(m, m.work)
    assert m.device == "0"


def test_a_really_broken_card_does_not_stop_the_detection():
    """Breaks the card for real, in a process of its own (other programs do not notice), then looks for people."""
    import torch
    if not torch.cuda.is_available():
        pytest.skip("needs an NVIDIA card")
    code = """
import cv2, torch
from app import gpu
from app.detector import Detector
from app.phase2 import Clip
from app.tagger import Tagger
cap = cv2.VideoCapture('samples/courtyard.mp4'); cap.set(cv2.CAP_PROP_POS_FRAMES, 100); frame = cap.read()[1]
det, tag, clip = Detector('small', device='0'), Tagger(), Clip()
if clip.path.exists(): clip._prepare()
before = len(det.detect(frame))
try:
    torch.zeros(4, device='cuda')[torch.tensor([99], device='cuda')].cpu()
except Exception as e: print('broke it:', str(e)[:60])
assert not gpu.works()
after = len(det.detect(frame))
assert before and after and det.device == 'cpu' and gpu.lost(), (before, after, det.device)
tag._detect(frame, 320); assert tag.device == 'cpu'
if clip.ready: assert clip.encode_text(['a person']).shape == (1, 512) and clip.device == 'cpu'
print('carried on', before, after)
"""
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=200)
    assert r.returncode == 0 and "carried on" in r.stdout, r.stdout + r.stderr[-3000:]
    print(r.stdout)
