"""Roles against the real web app (no model, no cameras): what a user (the non-admin login) can read and change,
what only an admin can, whose watches and videos are whose, which websocket set each role lands in, and what the hub
sends to each set."""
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
    from app.notify import Notifier
    from app.query import QueryParser
    from app.watch import LiveWatch
    main.S.parser = QueryParser(["person", "car", "bicycle"], ["gate"], [(c.id, c.name) for c in s.cameras])
    main.S.notifier = Notifier(s)
    main.S.watch = LiveWatch(s, main.S.db, main.S.parser, main.S.notifier)
    main.S.detector = None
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


def test_user_reads_the_whole_dashboard_but_sees_no_secrets(app_client):
    _, s = app_client
    u = signed_in(app_client, "guard", "guard-pass-1")
    assert u.get("/").status_code == 200 and "app.js" in u.get("/").text      # the full dashboard, not a small page
    live = u.get("/api/live").json()
    assert set(live) == {"title", "cameras"} and "error" not in json.dumps(live)
    st = u.get("/api/status").json()
    assert st["alerts"] == {"dashboard": True} and st["public_url"] == ""
    assert all("error" not in c and "problem" in c for c in st["cameras"])    # error text can carry a camera's address and password
    assert u.get("/api/overview").status_code == 200 and u.get("/api/unusual").status_code == 200
    ev = u.get("/api/events").json()
    assert len(ev) == 4 and any(e.get("plate") for e in ev)                   # users see plates, sources and all, like admins
    assert u.get("/api/search?q=person").status_code == 200
    assert u.get("/api/live/feed?limit=500").status_code == 422               # capped


def test_user_cannot_use_the_admin_parts(app_client):
    u = signed_in(app_client, "guard", "guard-pass-1")
    assert u.get("/api/protection").status_code == 403
    for path in ("/api/p2/status", "/api/p2/ask?q=car", "/api/p2/people", "/api/p2/metrics", "/api/p2/reid/x"):
        assert u.get(path).status_code == 403, path                       # Ask & metrics is admin-only
    for method, path in (("POST", "/api/demo/rebuild"), ("DELETE", "/api/demo"), ("POST", "/api/report/run"),
                         ("POST", "/api/alerts/test"), ("POST", "/api/p2/accuracy/run"), ("POST", "/api/p2/speed")):
        assert u.request(method, path, json={}).status_code == 403, (method, path)
    a = signed_in(app_client, "boss", "boss-pass-1")
    assert a.get("/api/protection").status_code == 200


def test_a_users_watch_is_theirs_alone(app_client):
    a, u = signed_in(app_client, "boss", "boss-pass-1"), signed_in(app_client, "guard", "guard-pass-1")
    mine = u.post("/api/watches", json={"text": "person at the gate"}).json()
    theirs = a.post("/api/watches", json={"text": "car at the gate"}).json()
    assert mine["owner"] == "guard"
    assert [w["id"] for w in u.get("/api/watches").json()] == [mine["id"]]            # a user sees only their own
    assert {mine["id"], theirs["id"]} <= {w["id"] for w in a.get("/api/watches").json()}   # an admin sees all
    assert u.patch(f"/api/watches/{theirs['id']}", json={"active": False}).status_code == 404   # not even hinting it exists
    assert u.delete(f"/api/watches/{theirs['id']}").status_code == 404
    assert u.patch(f"/api/watches/{mine['id']}", json={"active": False}).status_code == 200
    assert a.delete(f"/api/watches/{mine['id']}").status_code == 200                  # an admin may delete a user's watch
    assert u.delete(f"/api/watches/{mine['id']}").status_code == 404
    a.delete(f"/api/watches/{theirs['id']}")


def test_a_users_watch_alerts_the_dashboard_only_never_the_shared_phone(app_client):
    a, u = signed_in(app_client, "boss", "boss-pass-1"), signed_in(app_client, "guard", "guard-pass-1")
    sent = []
    main.S.notifier.send = lambda text, photo=None: sent.append(text)      # the shared WhatsApp/Telegram
    main.S.watch.sync_send = True
    wu = u.post("/api/watches", json={"text": "person at the gate"}).json()
    wa = a.post("/api/watches", json={"text": "person at the gate"}).json()
    ev = main.S.db.query("SELECT * FROM events WHERE object='person' ORDER BY id DESC LIMIT 1")[0]
    main.S.watch.cooldown = 0
    main.S.watch.on_event(ev)
    assert len(sent) == 1                                                   # only the admin's watch used the phone
    mine, everyone = u.get("/api/alerts").json(), a.get("/api/alerts").json()
    assert [x["watch_id"] for x in mine] == [wu["id"]] and mine[0]["status"] == "shown" and mine[0]["channel"] == "dashboard"
    assert "detail" not in mine[0]
    assert {wu["id"], wa["id"]} <= {x["watch_id"] for x in everyone}
    for w in (wu, wa):
        a.delete(f"/api/watches/{w['id']}")


def test_a_user_deletes_only_their_own_videos(app_client):
    _, s = app_client
    from app.config import Camera
    for cid, owner in (("up71", "guard"), ("up72", "boss")):
        s.cameras.append(Camera(id=cid, name=cid, source="x.mp4", loop=False))
        main.S.uploads[cid] = None
        main.S.upload_owner[cid] = owner
    try:
        u, a = signed_in(app_client, "guard", "guard-pass-1"), signed_in(app_client, "boss", "boss-pass-1")
        vids = {v["id"]: v for v in u.get("/api/videos").json()}
        assert {"up71", "up72"} <= set(vids) and vids["up71"]["owner"] == "guard"      # everyone sees every video
        assert u.delete("/api/videos/up72").status_code == 403
        assert u.delete("/api/videos/up71").status_code == 200
        assert a.delete("/api/videos/up72").status_code == 200                           # an admin may delete any
    finally:
        for cid in ("up71", "up72"):
            main.S.uploads.pop(cid, None); main.S.upload_owner.pop(cid, None)
            s.cameras[:] = [c for c in s.cameras if c.id != cid]


def test_users_see_uploaded_videos_pictures_too(app_client):
    _, s = app_client
    from app.config import Camera
    s.cameras.append(Camera(id="up1", name="My upload", source="x.mp4", loop=False))
    main.S.uploads["up1"] = None
    try:
        v = signed_in(app_client, "guard", "guard-pass-1")
        assert v.get("/snapshots/up1/x.jpg").status_code == 404      # allowed through the gate (the file is just not there)
        assert v.get("/snapshots/sample/cam1/x.jpg").status_code == 404
        assert v.get("/api/cameras/up1/stream").status_code == 404   # no such live worker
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


def test_hub_sends_users_everything_except_other_peoples_alerts():
    async def run():
        hub = main.Hub()
        hub.loop = asyncio.get_running_loop()
        admin_q, guard_q, other_q = asyncio.Queue(), asyncio.Queue(), asyncio.Queue()
        hub.clients.add(admin_q)
        hub.viewers[guard_q] = "guard"
        hub.viewers[other_q] = "someone"
        ev = {"id": 7, "plate": "KA01AB1234", "action": "fall", "source": "upload"}
        hub.publish("event", ev)
        hub.publish("plate", {"plate": "KA01AB1234"})
        hub.publish("alert", {"watch_text": "mine", "owner": "Guard"})        # a user's alert: that user (and admins)
        hub.publish("alert", {"watch_text": "admin rule", "owner": "boss"})  # another login's alert: not for guard
        hub.publish("alert", {"watch_text": "old", "owner": None})            # no owner: admins only
        hub.publish("alert_status", {"id": 1, "status": "sent"})              # WhatsApp progress: admins only
        await asyncio.sleep(0.05)
        got = lambda q: [json.loads(q.get_nowait()) for _ in range(q.qsize())]   # noqa: E731
        admin, guard, other = got(admin_q), got(guard_q), got(other_q)
        assert [m["type"] for m in admin] == ["event", "plate", "alert", "alert", "alert", "alert_status"]
        assert [m["type"] for m in guard] == ["event", "plate", "alert"] and guard[2]["data"]["watch_text"] == "mine"
        assert guard[0]["data"]["plate"] == "KA01AB1234" and guard[0]["data"]["source"] == "upload"   # the full event
        assert [m["type"] for m in other] == ["event", "plate"]
    asyncio.run(run())
