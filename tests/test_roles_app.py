"""Roles against the real web app (no model, no cameras): what the viewer endpoints return,
which websocket set each role lands in, and what the hub sends to each set."""
import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from app import main
from app.auth import Auth
from app.config import load_settings
from app.db import Database


@pytest.fixture(scope="module")
def app_client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("roles")
    s = load_settings()
    main.S.__init__()
    main.S.settings = s
    main.S.db = Database(tmp / "roles.db")
    main.S.camera_names = {c.id: c.name for c in s.cameras}
    main.S.auth = Auth(s, username="boss", password="boss-pass-1", viewer_username="guard", viewer_password="guard-pass-1",
                       secret=b"roles-secret" * 3, key_path=tmp / "k")
    for i, src in enumerate(("live", "live", "upload", "demo")):
        main.S.db.add_event({"camera": "cam1", "track_uid": f"t{i}", "object": "person", "colour": "red", "zone": "gate",
                             "ts": time.time() - i, "conf": 0.9, "snapshot": f"cam1/p{i}.jpg", "video_pos": None,
                             "source": src, "x": .5, "y": .5, "w": .1, "h": .2, "action": None, "plate": "KA01AB1234"})
    yield TestClient(main.app), s
    main.S.db.close()


def signed_in(app_client, user, pw):
    c = TestClient(main.app)
    assert c.post("/login", json={"username": user, "password": pw}).status_code == 200
    return c


def test_viewer_endpoints_return_only_what_the_page_needs(app_client):
    _, s = app_client
    v = signed_in(app_client, "guard", "guard-pass-1")
    live = v.get("/api/live").json()
    assert set(live) == {"title", "cameras"} and len(live["cameras"]) == len(s.cameras)
    assert all(set(c) == {"id", "name", "status", "problem", "active_tracks"} for c in live["cameras"])
    assert "error" not in json.dumps(live)                         # error text can carry a camera's address and password
    feed = v.get("/api/live/feed").json()
    assert len(feed) == 2                                       # only source='live', not upload or sample history
    assert all(set(e) == {"id", "ts", "camera", "object", "colour", "zone", "snapshot", "camera_name"} for e in feed)
    assert "plate" not in json.dumps(feed)
    assert v.get("/api/live/feed?limit=500").status_code == 422   # capped
    assert v.get("/api/status").status_code == 403 and v.get("/api/events").status_code == 403
    assert v.get("/snapshots/sample/cam1/x.jpg").status_code == 403 and v.get("/snapshots/up1/x.jpg").status_code == 403
    assert v.get("/").text.count("viewer.js") == 1


def test_uploaded_videos_stay_out_of_the_viewer_view(app_client):
    _, s = app_client
    from app.config import Camera
    s.cameras.append(Camera(id="up1", name="My upload", source="x.mp4", loop=False))
    main.S.uploads["up1"] = None
    try:
        v = signed_in(app_client, "guard", "guard-pass-1")
        assert "up1" not in [c["id"] for c in v.get("/api/live").json()["cameras"]]
        assert v.get("/snapshots/up1/x.jpg").status_code == 403
        assert v.get("/api/cameras/up1/stream").status_code == 404      # allowed through the gate, but no such live worker
    finally:
        main.S.uploads.pop("up1")
        s.cameras.pop()


def test_admin_still_gets_the_dashboard_and_everything(app_client):
    a = signed_in(app_client, "boss", "boss-pass-1")
    assert a.get("/api/me").json()["role"] == "admin"
    assert "app.js" in a.get("/").text
    assert a.get("/api/events").status_code == 200 and a.get("/api/live").status_code == 200


def test_websocket_lands_in_the_right_set(app_client):
    hub = main.S.hub
    for user, pw, mine, other in (("guard", "guard-pass-1", hub.viewers, hub.clients),
                                  ("boss", "boss-pass-1", hub.clients, hub.viewers)):
        c = signed_in(app_client, user, pw)
        with c.websocket_connect("/ws"):
            for _ in range(100):
                if mine:
                    break
                time.sleep(0.01)
            assert len(mine) == 1 and not other
        for _ in range(100):
            if not mine:
                break
            time.sleep(0.01)
        assert not mine


def test_hub_sends_viewers_only_trimmed_live_events():
    async def run():
        hub = main.Hub()
        hub.loop = asyncio.get_running_loop()
        admin_q, viewer_q = asyncio.Queue(), asyncio.Queue()
        hub.clients.add(admin_q)
        hub.viewers.add(viewer_q)
        ev = {"id": 7, "ts": 1.0, "camera": "cam1", "camera_name": "Gate", "object": "car", "colour": "white", "zone": "z",
              "snapshot": "a.jpg", "plate": "KA01AB1234", "tags": ",x,", "action": "fall", "source": "live"}
        hub.publish("event", ev)
        hub.publish("event", {**ev, "id": 8, "source": "upload"})
        hub.publish("alert", {"watch": "secret rule"})
        hub.publish("plate", {"plate": "KA01AB1234"})
        await asyncio.sleep(0.05)
        admin = [json.loads(admin_q.get_nowait()) for _ in range(admin_q.qsize())]
        viewer = [json.loads(viewer_q.get_nowait()) for _ in range(viewer_q.qsize())]
        assert [m["type"] for m in admin] == ["event", "event", "alert", "plate"]       # admins get everything
        assert [m["type"] for m in viewer] == ["event"] and viewer[0]["data"]["id"] == 7  # viewers: live events only
        assert set(viewer[0]["data"]) == set(main.VIEWER_EVENT_FIELDS)
        assert "plate" not in viewer[0]["data"] and "action" not in viewer[0]["data"]
    asyncio.run(run())
