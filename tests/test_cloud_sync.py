"""Reporting to WiseWatch Cloud: nothing lost, nothing doubled, nothing private."""
import json
import time

import httpx
import pytest

from app.cloud_sync import HOUR, CloudSync, from_settings
from app.config import Settings
from app.db import Database

CAMS = [{"id": "cam1", "name": "Gate Camera", "online": True}]


class FakeCloud:
    def __init__(self):
        self.answer, self.reports = 200, []

    def __call__(self, request):
        if self.answer is None:
            raise httpx.ConnectError("no internet")
        if self.answer == 200:
            assert request.headers["authorization"] == "Bearer ww_key"
            self.reports.append(json.loads(request.content))
        return httpx.Response(self.answer, json={})

    @property
    def alerts(self):
        return [a for r in self.reports for a in r["alerts"]]


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    yield d
    d.close()


@pytest.fixture
def cloud():
    return FakeCloud()


def make(db, cloud, cams=CAMS):
    return CloudSync(db, "https://cloud.example", "ww_key", lambda: cams, client=httpx.Client(transport=httpx.MockTransport(cloud)))


def event(db, action=None, **over):
    return db.add_event({"camera": "cam1", "object": "person", "colour": "red", "zone": "main gate", "ts": time.time(),
                         "source": "live", "action": action, "plate": "KA01AB1234", "snapshot": "cam1/secret.jpg", **over})


def watch_alert(db, text="red person", rule=None, role=None, **ev):
    w = db.add_watch(text, rule or {"plate": None, "plate_any": False}, "someone", role)
    return db.add_alert({"watch_id": w, "event_id": event(db, **ev), "ts": time.time(), "message": "Plate read: KA01AB1234"})


def test_sends_new_unusual_events_once(db, cloud):
    event(db, "running")                    # before it was connected: stays here
    sync = make(db, cloud)
    event(db, "fall")
    event(db)                               # an ordinary sighting
    event(db, "running", source="demo")
    event(db, "running", source="upload")
    sync.sync_once()
    sync.sync_once()
    assert [(a["kind"], a["title"], a["camera"], a["zone"]) for a in cloud.alerts] == \
        [("fall", "Possible fall", "Gate Camera", "main gate")]
    assert cloud.reports[0]["cameras"] == CAMS


@pytest.mark.parametrize("answer", [None, 401, 500, 503, 302])
def test_nothing_is_lost_while_the_cloud_is_away(db, cloud, answer):
    sync = make(db, cloud)
    event(db, "fall")
    watch_alert(db)
    cloud.answer = answer
    for _ in range(2):
        with pytest.raises((httpx.HTTPError, RuntimeError)):
            sync.sync_once()
    event(db, "running")
    cloud.answer = 200
    make(db, cloud).sync_once()             # even after a restart
    assert sorted(a["kind"] for a in cloud.alerts) == ["fall", "running", "watch"]


def test_a_retry_uses_the_same_ids_and_a_new_database_uses_others(db, cloud, tmp_path):
    sync = make(db, cloud)
    event(db, "fall")
    mark = sync._get("event")
    sync.sync_once()
    sync._set(event=mark)                   # the cloud got it, but its answer was lost on the way
    sync.sync_once()
    assert len(cloud.alerts) == 2 and cloud.alerts[0]["id"] == cloud.alerts[1]["id"]
    fresh = Database(tmp_path / "fresh.db")
    s2 = make(fresh, cloud)
    event(fresh, "fall")
    s2.sync_once()
    assert cloud.alerts[2]["id"] != cloud.alerts[0]["id"]
    fresh.close()


def test_a_long_backlog_is_sent_in_parts(db, cloud):
    sync = make(db, cloud)
    for _ in range(250):
        event(db, "running")
    rounds = 1
    while sync.sync_once():
        rounds += 1
    assert rounds == 3 and len({a["id"] for a in cloud.alerts}) == 250


def test_nothing_private_leaves(db, cloud):
    sync = make(db, cloud)
    watch_alert(db, "red person at the gate")
    watch_alert(db, "car with plate KA01AB1234", {"plate": "KA01AB1234", "plate_any": False})
    watch_alert(db, "a guard's own watch", role="operator")
    watch_alert(db, "someone running", action="running")        # sent once, as the running event
    watch_alert(db, "from an upload", source="upload")
    sync.sync_once()
    assert sorted((a["kind"], a["title"]) for a in cloud.alerts) == [
        ("running", "Running"), ("watch", "Person in red"), ("watch", "Person in red (watch: red person at the gate)")]
    sent = json.dumps(cloud.reports)
    for secret in ("KA01AB1234", "secret.jpg", "guard", "someone"):
        assert secret not in sent


def test_hourly_counts(db, cloud):
    now = time.time()
    hour = now // HOUR * HOUR
    db.bump_stats("cam1", hour, 2, 3, "live")
    db.bump_stats("cam1", hour - 60, 4, 5, "live")
    db.bump_stats("cam1", hour - 120, 1, 1, "live")
    db.bump_stats("cam2", hour, 9, 9, "demo")
    sync = make(db, cloud)
    while sync.sync_once():
        pass
    got = {(h["camera"], h["hour"]): (h["sightings"], h["max_people"]) for r in cloud.reports for h in r["hourly"]}
    assert sorted(got.values()) == [(3, 2), (6, 4)]
    db.bump_stats("cam1", hour, 2, 7, "live")           # the current hour keeps growing
    sync.sync_once()
    assert max(h["sightings"] for h in cloud.reports[-1]["hourly"]) == 10


def test_hourly_counts_catch_up_and_fit_the_clouds_limit(db, cloud):
    cams = [{"id": f"c{i}", "name": f"C{i}", "online": True} for i in range(60)]
    sync = make(db, cloud, cams)
    hour = time.time() // HOUR * HOUR
    for c in cams:
        for h in range(30):
            db.bump_stats(c["id"], hour - h * HOUR, 1, 1, "live")
    sync._set(hour=hour - 29 * HOUR)
    rounds = 1
    while sync.sync_once():
        rounds += 1
        assert rounds < 20
    assert all(len(r["hourly"]) <= 1000 for r in cloud.reports)
    assert len({(h["camera"], h["hour"]) for r in cloud.reports for h in r["hourly"]}) == 60 * 30


def test_off_unless_set_up_and_never_stops_the_cameras(db):
    def settings(**env):
        return Settings(raw={}, env=env, cameras=[])
    assert from_settings(settings(), db, list) is None
    assert from_settings(settings(WISEWATCH_CLOUD_URL="https://x.example"), db, list) is None
    # the key would travel unprotected
    assert from_settings(settings(WISEWATCH_CLOUD_URL="http://x.example", WISEWATCH_CLOUD_KEY="k"), db, list) is None
    assert from_settings(settings(WISEWATCH_CLOUD_URL="https://x.example", WISEWATCH_CLOUD_KEY="k"), db, list)


def test_the_loop_survives_errors_and_stops(db, cloud):
    sync = make(db, cloud)
    sync.interval = 0.05
    cloud.answer = None
    sync.start()
    time.sleep(0.2)
    assert "not connected" in sync.state
    cloud.answer = 200
    end = time.time() + 5
    while sync.state != "connected" and time.time() < end:
        time.sleep(0.02)
    assert sync.state == "connected"
    sync.stop()
    sync.thread.join(5)
    assert not sync.thread.is_alive()


def test_the_app_sends_no_camera_address(monkeypatch):
    from app import main
    from app.config import Camera
    s = Settings(raw={}, env={}, cameras=[Camera("cam1", "Gate", "rtsp://admin:pw@10.0.0.5/1")])
    monkeypatch.setattr(main.S, "settings", s)
    monkeypatch.setattr(main.S, "workers", {})
    monkeypatch.setattr(main.S, "uploads", {})
    assert main._cloud_cameras() == [{"id": "cam1", "name": "Gate", "online": False}]
