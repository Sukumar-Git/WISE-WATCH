"""Live-camera plumbing: newest-frame grabber, database reads beside writes, clean-up of old sightings.
No model and no camera needed."""
import threading
import time

import numpy as np
import pytest

from app.db import Database
from app.pipeline import FrameGrabber


class FakeCap:
    """A camera that sends `n` frames, one every `gap` seconds, then stops."""

    def __init__(self, n, gap=0.0):
        self.n, self.gap, self.i, self.released = n, gap, 0, False

    def read(self):
        if self.i >= self.n:
            return False, None
        time.sleep(self.gap)
        self.i += 1
        return True, np.full((2, 2, 3), self.i, dtype=np.uint8)

    def release(self):
        self.released = True


def test_grabber_gives_the_newest_frame_not_a_backlog():
    cap = FakeCap(50)
    g = FrameGrabber(cap)
    time.sleep(0.3)  # the consumer is busy: 50 frames arrive meanwhile
    got = g.wait_newer(0, 1.0)
    assert got is not None and int(got[0][0, 0, 0]) == 50 and got[1] == 50  # the last one, not frame 1
    assert g.wait_newer(50, 0.05) is None  # nothing newer yet
    g.stop()


def test_grabber_reports_a_stream_that_stops_and_lets_go_of_the_camera():
    cap = FakeCap(3)
    g = FrameGrabber(cap)
    time.sleep(0.3)
    assert g.failed and cap.released
    g2 = FrameGrabber(FakeCap(10, gap=0.05))
    g2.stop()
    time.sleep(0.3)
    assert not g2.failed  # stopped on purpose is not a failure


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "live.db")
    yield d
    d.close()


def ev(db, cam, ts, source="live", snap=None, track=None):
    return db.add_event({"camera": cam, "track_uid": track or f"{cam}-{ts}", "object": "person", "colour": None,
                         "zone": None, "ts": ts, "conf": 0.9, "snapshot": snap, "video_pos": None,
                         "source": source, "x": .5, "y": .5, "w": .1, "h": .1})


def test_reads_in_another_thread_see_new_writes(db):
    ev(db, "cam1", 1.0)
    seen = []
    t = threading.Thread(target=lambda: seen.append(db.one("SELECT COUNT(*) n FROM events")["n"]))
    t.start(); t.join()
    assert seen == [1]
    ev(db, "cam1", 2.0)
    assert db.one("SELECT COUNT(*) n FROM events")["n"] == 2


def test_many_tracks_saved_in_one_go(db):
    rows = [{"track_uid": f"t{i}", "camera": "cam1", "object": "person", "colour": "red", "first_ts": i,
             "last_ts": i + 1, "first_x": 0, "first_y": 0, "last_x": 1, "last_y": 1, "max_move": 1.0, "zone": None,
             "snapshot": None, "source": "live", "first_event": None} for i in range(5)]
    db.upsert_tracks(rows)
    db.upsert_tracks([{**rows[0], "last_ts": 99.0, "max_move": 0.5}])  # saving again updates, never duplicates
    assert db.one("SELECT COUNT(*) n FROM tracks")["n"] == 5
    t0 = db.one("SELECT last_ts, max_move FROM tracks WHERE track_uid='t0'")
    assert t0["last_ts"] == 99.0 and t0["max_move"] == 1.0
    db.upsert_tracks([])  # nothing to do is fine


def test_cleanup_removes_old_live_sightings_only(db):
    now = time.time()
    old, new = now - 40 * 86400, now - 1 * 86400
    ev(db, "cam1", old, snap="cam1/old.jpg")
    ev(db, "cam1", old + 5, snap="cam1/shared.jpg")
    ev(db, "cam1", new, snap="cam1/shared.jpg")      # a newer sighting still uses this picture
    ev(db, "cam1", new, snap="cam1/new.jpg")
    ev(db, "cam1", old, source="demo", snap="sample/demo.jpg")
    ev(db, "up1", old, source="upload", snap="up1/clip.jpg")
    db.bump_stats("cam1", old // 60 * 60, 3, 1, "live")
    gone = db.purge_before(now - 30 * 86400, "live")
    assert gone == ["cam1/old.jpg"]
    left = {(r["source"], r["snapshot"]) for r in db.query("SELECT source, snapshot FROM events")}
    assert left == {("live", "cam1/shared.jpg"), ("live", "cam1/new.jpg"), ("demo", "sample/demo.jpg"),
                    ("upload", "up1/clip.jpg")}
    assert db.one("SELECT COUNT(*) n FROM stats")["n"] == 0


# ---------------------------------------------------------------- a whole live camera, with a pretend stream
class FakeStream(FakeCap):
    def isOpened(self):
        return True

    def get(self, prop):
        return 0.0

    def set(self, prop, value):
        return True


class StubDetector:
    names = {0: "person"}

    def detect(self, frame):
        return np.zeros((0, 6))  # sees nothing: this test is about reading the camera, not about YOLO


def test_live_worker_follows_the_stream_and_reports_a_drop(tmp_path, monkeypatch):
    import app.pipeline as pl
    from app.config import Camera, load_settings

    streams = []

    def fake_capture(src):
        streams.append(FakeStream(25, gap=0.02))
        return streams[-1]

    monkeypatch.setattr(pl.cv2, "VideoCapture", fake_capture)
    s = load_settings()
    s.raw["storage"] = {"database": str(tmp_path / "w.db"), "snapshots": str(tmp_path / "snaps")}
    s.raw["processing"] = {**s.raw.get("processing", {}), "fps": 50}
    d = Database(s.db_path)
    cam = Camera(id="camx", name="Pretend", source="rtsp://pretend/stream")
    w = pl.CameraWorker(cam, s, d, StubDetector(), lambda k, data: None, realtime=True)
    w.start()
    try:
        deadline = time.time() + 5
        while time.time() < deadline and not (w.processed >= 3 and w.error):
            time.sleep(0.05)
        assert w.processed >= 3, "no frames were checked"
        assert w.error == "Camera stream stopped sending frames"  # the stream ended: reported, will reconnect
        assert streams[0].released  # the dead connection was let go
        assert w.latest_jpeg is not None  # a first picture is always drawn for the dashboard
    finally:
        w.stop()
        w.thread.join(timeout=5)
        d.close()
