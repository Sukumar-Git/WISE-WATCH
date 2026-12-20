"""Recordings are checked a few frames at a time. The result must be the same as one frame at a time."""
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from app import pipeline
from app.config import Camera, ROOT, load_settings
from app.db import Database
from app.detector import Detector


@pytest.fixture(scope="module")
def detector():
    return Detector("small")


def frames(n):
    cap = cv2.VideoCapture(str(ROOT / "samples" / "courtyard.mp4"))
    out = []
    while len(out) < n:
        ok, f = cap.read()
        assert ok
        out.append(f)
        for _ in range(11):
            cap.grab()
    cap.release()
    return out


def test_a_batch_finds_the_same_things_as_single_frames(detector):
    fr = frames(pipeline.RECORDING_BATCH)
    many, one = detector.detect_many(fr), [detector.detect(f) for f in fr]
    assert sum(len(b) for b in one) > 0
    for a, b in zip(many, one):
        assert a.cls.tolist() == b.cls.tolist()
        assert np.allclose(a.xyxy, b.xyxy, atol=1.0) and np.allclose(a.conf, b.conf, atol=0.02)


def test_every_frame_is_tracked_once_and_in_order(tmp_path):
    """11 frames with a batch of 4: the last, smaller batch must not be lost."""
    video = tmp_path / "v.avi"
    w = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 48))
    for _ in range(11):
        w.write(np.zeros((48, 64, 3), np.uint8))
    w.release()
    sizes = []

    def detect_many(fs):
        sizes.append(len(fs))
        return [None] * len(fs)
    s = load_settings()
    s.raw["storage"] = {"database": str(tmp_path / "r.db"), "snapshots": str(tmp_path)}
    db = Database(tmp_path / "r.db")
    wk = pipeline.CameraWorker(Camera(id="v", name="V", source=str(video), loop=False), s, db,
                               SimpleNamespace(names={}, detect_many=detect_many), lambda k, d: None,
                               realtime=False, loop=False, fps=10, source_tag="upload", start_time=100.0)
    seen = []
    wk.process = lambda frame, ts, pos, found=None: seen.append(round(ts, 1))
    wk.run()
    db.close()
    assert wk.status == "finished", wk.error
    assert sizes == [4, 4, 3]
    assert seen == [round(100 + i / 10, 1) for i in range(11)]
