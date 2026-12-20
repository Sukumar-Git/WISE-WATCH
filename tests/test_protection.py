"""Protection of live streams and recordings, against the real web app (no model, no cameras)."""
import json
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import main
from app.auth import Auth
from app.config import load_settings
from app.db import Database
from app.protect import Protection


def make_jpeg(w=640, h=360):
    img = np.full((h, w, 3), 90, np.uint8)
    cv2.rectangle(img, (100, 80), (300, 280), (30, 160, 60), -1)
    return cv2.imencode(".jpg", img)[1].tobytes()


def decode(jpg):
    return cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)


@pytest.fixture()
def app_client(tmp_path):
    s = load_settings()
    main.S.__init__()
    main.S.settings = s
    main.S.db = Database(tmp_path / "p.db")
    main.S.camera_names = {c.id: c.name for c in s.cameras}
    main.S.auth = Auth(s, username="boss", password="boss-pass-1", viewer_username="guard", viewer_password="guard-pass-1",
                       secret=b"prot-secret" * 3, key_path=tmp_path / "k")
    main.S.protect = Protection(log_path=tmp_path / "access_log.jsonl")
    main.S.workers = {"cam1": SimpleNamespace(latest_jpeg=make_jpeg(), viewed_ts=0)}
    yield tmp_path
    main.S.db.close()


def signed_in(user, pw):
    c = TestClient(main.app)
    assert c.post("/login", json={"username": user, "password": pw}).status_code == 200
    return c


# ---------------------------------------------------------------- watermark
def test_stamp_changes_the_picture_and_names_the_viewer():
    p = Protection()
    original = make_jpeg()
    a, b = p.stamp(original, "alice"), p.stamp(original, "bob")
    base, sa, sb = decode(original), decode(a), decode(b)
    assert sa.shape == base.shape
    assert np.abs(sa.astype(int) - base).mean() > 0.5          # visibly marked
    assert np.abs(sa.astype(int) - sb).mean() > 0.2            # and differently for each person
    assert decode(original).tobytes() == base.tobytes()         # the camera's own picture is untouched


def test_stamp_covers_the_whole_picture_not_just_a_corner():
    p = Protection()
    base, stamped = decode(make_jpeg()), decode(p.stamp(make_jpeg(), "alice"))
    diff = np.abs(stamped.astype(int) - base).sum(axis=2) > 25
    h, w = diff.shape
    for ys in (slice(0, h // 2), slice(h // 2, h)):
        for xs in (slice(0, w // 2), slice(w // 2, w)):
            assert diff[ys, xs].any(), "every quarter of the picture carries the stamp"


def test_stamp_can_be_switched_off_and_survives_bad_input(tmp_path):
    class Off:
        db_path = tmp_path / "x.db"

        def get(self, *k, default=None):
            return False if k == ("protection", "watermark") else default
    off = Protection(Off())
    jpg = make_jpeg()
    assert off.stamp(jpg, "alice") == jpg
    assert Protection().stamp(b"not a picture", "alice") == b"not a picture"
    assert Protection().stamp(b"", "alice") == b""


def test_stamp_overlay_is_cached_per_person_and_size():
    p = Protection()
    jpg = make_jpeg()
    p.stamp(jpg, "alice"); p.stamp(jpg, "alice")
    assert len(p._overlays) == 1
    p.stamp(jpg, "bob")
    assert len(p._overlays) == 2


# ---------------------------------------------------------------- live stream and frame
def test_frame_is_stamped_for_whoever_asks_and_not_cached(app_client):
    admin, guard = signed_in("boss", "boss-pass-1"), signed_in("guard", "guard-pass-1")
    raw = decode(main.S.workers["cam1"].latest_jpeg)
    r = admin.get("/api/cameras/cam1/frame.jpg")
    assert r.status_code == 200 and "no-store" in r.headers["cache-control"]
    assert np.abs(decode(r.content).astype(int) - raw).mean() > 0.5
    g = guard.get("/api/cameras/cam1/frame.jpg")                           # users get single frames too, stamped with their own name
    assert g.status_code == 200 and np.abs(decode(g.content).astype(int) - raw).mean() > 0.5 and g.content != r.content


def test_stream_is_stamped_logged_and_counted(app_client):
    guard = signed_in("guard", "guard-pass-1")
    raw = decode(main.S.workers["cam1"].latest_jpeg)
    with guard.stream("GET", "/api/cameras/cam1/stream") as r:
        assert r.status_code == 200 and "no-store" in r.headers["cache-control"]
        buf, open_now = b"", None
        for chunk in r.iter_bytes():
            buf += chunk
            if buf.count(b"--frame") >= 1 and b"\xff\xd9" in buf:
                open_now = main.S.protect.status()["streams_open_now"]   # read while the picture is still open
                break                                                    # (leaving the loop lets go of the stream)
        jpg = buf[buf.index(b"\xff\xd8"):buf.index(b"\xff\xd9") + 2]
        assert np.abs(decode(jpg).astype(int) - raw).mean() > 0.5
        assert open_now == {"guard": 1}
    for _ in range(100):                                   # the count drops when the browser lets go
        if not main.S.protect.status()["streams_open_now"]:
            break
        time.sleep(0.02)
    assert main.S.protect.status()["streams_open_now"] == {}
    entries = main.S.protect.recent()
    assert entries[0]["user"] == "guard" and entries[0]["kind"] == "stream" and entries[0]["target"] == "cam1"
    line = json.loads((app_client / "access_log.jsonl").read_text().splitlines()[-1])
    assert line["user"] == "guard" and line["role"] == "operator"


def test_one_login_cannot_open_more_streams_than_the_limit(app_client):
    main.S.protect.max_streams = 1
    guard = signed_in("guard", "guard-pass-1")
    with guard.stream("GET", "/api/cameras/cam1/stream") as first:
        assert first.status_code == 200
        r = guard.get("/api/cameras/cam1/stream")
        assert r.status_code == 429
        other = signed_in("boss", "boss-pass-1")             # another login has its own allowance
        with other.stream("GET", "/api/cameras/cam1/stream") as second:
            assert second.status_code == 200
    assert any(e["kind"] == "stream_refused" for e in main.S.protect.recent())


def test_repeat_opens_of_one_camera_are_one_log_line(app_client):
    p = main.S.protect
    for _ in range(5):
        p.log("guard", "operator", "stream", "cam1")
    p.log("guard", "operator", "stream", "cam2")
    assert [e["target"] for e in p.recent()] == ["cam2", "cam1"]


# ---------------------------------------------------------------- recordings
def test_recording_is_logged_sent_without_caching_and_open_to_users_under_their_name(app_client):
    s = main.S.settings
    cam = s.camera("cam1")
    assert cam.is_file
    admin, guard = signed_in("boss", "boss-pass-1"), signed_in("guard", "guard-pass-1")
    r = admin.get("/media/cam1", headers={"Range": "bytes=0-99"})
    assert r.status_code in (200, 206)
    assert "no-store" in r.headers["cache-control"] and r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-disposition"] == "inline"
    e = main.S.protect.recent()[0]
    assert e["kind"] == "recording" and e["user"] == "boss" and e["target"] == "cam1"
    assert guard.get("/media/cam1").status_code in (200, 206)             # users may watch recordings; it is logged
    e = main.S.protect.recent()[0]
    assert e["kind"] == "recording" and e["user"] == "guard" and e["role"] == "operator"


def test_only_admins_can_read_the_access_list(app_client):
    admin, guard = signed_in("boss", "boss-pass-1"), signed_in("guard", "guard-pass-1")
    main.S.protect.log("guard", "operator", "stream", "cam1", "10.0.0.5")
    body = admin.get("/api/protection").json()
    assert body["watermark"] is True and body["recent"][0]["ip"] == "10.0.0.5"
    assert guard.get("/api/protection").status_code == 403
    assert TestClient(main.app).get("/api/protection").status_code == 401


def test_log_file_is_bounded_and_a_dead_disk_never_breaks_streaming(tmp_path):
    p = Protection(log_path=tmp_path / "log.jsonl")
    import app.protect as mod
    old, mod.MAX_LOG_BYTES = mod.MAX_LOG_BYTES, 2000
    try:
        for i in range(200):
            p.log(f"u{i}", "operator", "stream", "cam1")
        assert (tmp_path / "log.jsonl").stat().st_size < 4000
    finally:
        mod.MAX_LOG_BYTES = old
    broken = Protection(log_path=tmp_path)            # a folder, not a file: writing fails
    broken.log("x", "admin", "stream", "cam1")        # must not raise
    assert broken.recent()[0]["user"] == "x"
