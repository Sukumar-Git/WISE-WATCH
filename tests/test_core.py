"""Fast tests: no camera, no model. Run with:  python -m pytest -q"""
import time
from datetime import datetime, timedelta

import numpy as np
import pytest

from app.colour import dominant_colour
from app.config import load_settings
from app.db import Database
from app.notify import Notifier
from app.query import QueryParser, event_matches, in_time_window
from app.report import build_report
from app.search import search
from app.watch import LiveWatch
from app.follow import follow

CLASSES = ["person", "bicycle", "car", "motorcycle", "bus", "truck", "backpack", "handbag", "suitcase"]
ZONES = ["main gate", "parking", "walkway", "lawn"]
CAMS = [("cam1", "Gate Camera"), ("cam2", "Courtyard Camera")]


@pytest.fixture
def parser():
    return QueryParser(CLASSES, ZONES, CAMS)


@pytest.fixture
def settings(tmp_path):
    s = load_settings()
    s.raw["storage"] = {"database": str(tmp_path / "t.db"), "snapshots": str(tmp_path / "snaps")}
    s.env = {}
    return s


@pytest.fixture
def db(settings):
    return Database(settings.db_path)


def at(hour, minute=0, days_ago=0):
    d = datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0) - timedelta(days=days_ago)
    return d.timestamp()


def ev(db, obj, colour=None, zone=None, cam="cam1", ts=None, track=None, source="live"):
    e = {"camera": cam, "track_uid": track or f"t{np.random.randint(1e9)}", "object": obj, "colour": colour,
         "zone": zone, "ts": ts or time.time(), "conf": 0.9, "snapshot": None, "video_pos": 1.0,
         "source": source, "x": 0.5, "y": 0.5, "w": 0.1, "h": 0.1}
    e["id"] = db.add_event(e)
    return e


# ---------------------------------------------------------------- parsing
def test_red_bike_at_main_gate(parser):
    r = parser.parse("red bike at the main gate")
    assert r["zone"] == "main gate"
    assert r["items"][0]["colour"] == "red"
    assert set(r["items"][0]["objects"]) == {"bicycle", "motorcycle"}


def test_person_with_black_bag_after_6pm(parser):
    r = parser.parse("person with a black bag after 6 PM")
    assert r["items"][0]["objects"] == ["person"] and r["items"][0]["colour"] is None
    assert r["items"][1]["colour"] == "black" and "backpack" in r["items"][1]["objects"]
    assert r["after"] == 18 * 60


def test_colour_after_noun(parser):
    r = parser.parse("people in red on the lawn")
    assert r["items"][0]["colour"] == "red" and r["zone"] == "lawn"


@pytest.mark.parametrize("text,after,before", [
    ("cars between 2 and 4 pm", 14 * 60, 16 * 60),
    ("person before 9 am", None, 9 * 60),
    ("anyone at night", 20 * 60, 5 * 60),
    ("truck at 2:30 am", 2 * 60, 3 * 60),
    ("person after 10:30 pm", 22 * 60 + 30, None),
])
def test_times(parser, text, after, before):
    r = parser.parse(text)
    assert (r["after"], r["before"]) == (after, before)


def test_camera_and_dates(parser):
    r = parser.parse("people on camera 2 yesterday")
    assert r["camera"] == "cam2"
    assert r["start_ts"] < r["end_ts"] <= time.time()


def test_unknown_words(parser):
    r = parser.parse("purple elephant dancing")
    assert r["items"][0]["colour"] == "purple"
    assert "elephant" in r["unknown"]


def test_time_window_wraps_midnight():
    assert in_time_window(at(2), 23 * 60, 5 * 60)
    assert not in_time_window(at(12), 23 * 60, 5 * 60)


# ---------------------------------------------------------------- colour
def _img(bgr):
    img = np.zeros((200, 200, 3), np.uint8)
    img[:] = bgr
    return img


@pytest.mark.parametrize("bgr,name", [((30, 30, 220), "red"), ((220, 60, 30), "blue"), ((40, 200, 40), "green"),
                                      ((245, 245, 245), "white"), ((15, 15, 15), "black"), ((128, 128, 128), "grey"),
                                      ((20, 210, 230), "yellow")])
def test_colours(bgr, name):
    assert dominant_colour(_img(bgr), (0, 0, 200, 200), "bicycle") == name


def test_person_colour_uses_shirt():
    img = _img((15, 15, 15))           # dark trousers / background
    img[40:110, :] = (30, 30, 220)     # red shirt on the upper body
    assert dominant_colour(img, (0, 0, 200, 200), "person") == "red"


# ---------------------------------------------------------------- live watch
class FakeNotifier:
    def __init__(self):
        self.sent = []

    def send(self, text, photo=None):
        from app.notify import SendResult
        self.sent.append(text)
        return SendResult("sent", "whatsapp", "mock")

    def channels(self):
        return {"whatsapp": True, "telegram": False}


def make_watch(settings, db, parser, notifier=None):
    w = LiveWatch(settings, db, parser, notifier or FakeNotifier(), camera_names=dict(CAMS))
    w.sync_send = True
    return w


def test_watch_fires_once_then_waits(settings, db, parser):
    n = FakeNotifier()
    w = make_watch(settings, db, parser, n)
    w.add("red bike at the main gate")
    w.on_event(ev(db, "bicycle", "blue", "main gate"))   # wrong colour
    w.on_event(ev(db, "bicycle", "red", "parking"))      # wrong zone
    assert n.sent == []
    w.on_event(ev(db, "motorcycle", "red", "main gate"))  # match
    assert len(n.sent) == 1 and "red motorcycle at the main gate" in n.sent[0]
    w.on_event(ev(db, "bicycle", "red", "main gate"))     # within cooldown: no second ping
    assert len(n.sent) == 1
    a = db.query("SELECT * FROM alerts")
    assert len(a) == 1 and a[0]["status"] == "sent"


def test_watch_without_whatsapp_shows_on_dashboard(settings, db, parser):
    w = make_watch(settings, db, parser, Notifier(settings))  # no keys in .env
    w.add("person at the main gate")
    w.on_event(ev(db, "person", "black", "main gate"))
    a = db.query("SELECT * FROM alerts")[0]
    assert a["status"] == "not_configured" and a["channel"] == "dashboard"


def test_watch_with_companion(settings, db, parser):
    n = FakeNotifier()
    w = make_watch(settings, db, parser, n)
    w.add("person with a black bag")
    t = time.time()
    w.on_event(ev(db, "person", "white", "walkway", ts=t))
    assert n.sent == []
    w.on_event(ev(db, "backpack", "black", "walkway", ts=t + 3))
    assert len(n.sent) == 1


def test_watch_time_window(settings, db, parser):
    n = FakeNotifier()
    w = make_watch(settings, db, parser, n)
    w.add("person at the main gate at night")
    w.on_event(ev(db, "person", None, "main gate", ts=at(12)))
    assert n.sent == []
    w.on_event(ev(db, "person", None, "main gate", ts=at(2)))
    assert len(n.sent) == 1


def test_whatsapp_request_is_built_right(settings):
    import httpx
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, text="Message queued. You will receive it in a few seconds.")

    settings.env = {"CALLMEBOT_PHONE": "+91 98765 43210", "CALLMEBOT_APIKEY": "123456"}
    n = Notifier(settings, http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    res = n.send("hello & bye")
    assert res.status == "sent"
    q = dict(calls[0].url.params)
    assert calls[0].url.host == "api.callmebot.com"
    assert q == {"phone": "+919876543210", "text": "hello & bye", "apikey": "123456"}


def test_whatsapp_error_is_reported(settings):
    import httpx
    settings.env = {"CALLMEBOT_PHONE": "+911", "CALLMEBOT_APIKEY": "bad"}
    n = Notifier(settings, http_client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, text="<p>APIKey is invalid</p>"))))
    res = n.send("x")
    assert res.status == "failed" and "invalid" in res.detail


# ---------------------------------------------------------------- search
def test_search_and_companion(settings, db, parser):
    t = at(19)
    ev(db, "person", "white", "walkway", "cam2", ts=t, track="a")
    ev(db, "backpack", "black", "walkway", "cam2", ts=t + 2, track="b")
    ev(db, "person", "white", "walkway", "cam2", ts=at(10), track="c")
    res = search(db, parser, "person with a black bag after 6 PM")
    assert res["count"] == 1 and res["results"][0]["track_uid"] == "a"
    assert res["results"][0]["with"][0]["object"] == "backpack"


def test_search_one_result_per_object(settings, db, parser):
    ev(db, "person", "red", "walkway", "cam2", track="same")
    ev(db, "person", "red", "lawn", "cam2", track="same")
    assert search(db, parser, "person in red")["count"] == 1


# ---------------------------------------------------------------- night report
def test_report_flags(settings, db):
    for d in range(1, 4):  # normal days: ~5 events at 9 AM
        for i in range(5):
            ev(db, "person", None, "walkway", "cam2", ts=at(9, i, days_ago=d))
    now = time.time()
    spike = (now - 3 * 3600) // 3600 * 3600 + 600  # all 40 inside one hour, whatever the time is now
    for i in range(40):
        ev(db, "person", None, "walkway", "cam2", ts=spike + i)
    ev(db, "person", None, "main gate", "cam1", ts=now - 3600 * 1.5, track="late")
    db.upsert_track({"track_uid": "loiter", "camera": "cam2", "object": "person", "colour": None,
                     "first_ts": now - 7200, "last_ts": now - 7200 + 420, "first_x": .5, "first_y": .5,
                     "last_x": .51, "last_y": .5, "max_move": 0.02, "zone": "walkway", "snapshot": None,
                     "source": "live", "first_event": None})
    db.bump_stats("cam2", (now - 600) // 60 * 60, 20, 0, "live")
    settings.raw["night_report"]["quiet_hours"] = "{:02d}:00-{:02d}:00".format(
        datetime.fromtimestamp(now - 3600 * 1.5).hour, (datetime.fromtimestamp(now - 3600 * 1.5).hour + 1) % 24)
    rep = build_report(db, settings, dict(CAMS), end_ts=now)
    kinds = {f["kind"] for f in rep["flags"]}
    assert {"busy", "late", "loiter", "crowd"} <= kinds, rep["flags"]
    assert rep["busiest"][0]["total"] >= 40
    assert "night report" in rep["message"]


# ---------------------------------------------------------------- follow
def test_follow_across_cameras(settings, db):
    t = time.time() - 600
    for uid, cam, colour, f, l in [("p1", "cam1", "red", t, t + 20), ("p2", "cam2", "red", t + 60, t + 90),
                                   ("x", "cam2", "blue", t + 50, t + 70)]:
        db.upsert_track({"track_uid": uid, "camera": cam, "object": "person", "colour": colour, "first_ts": f,
                         "last_ts": l, "first_x": .1, "first_y": .1, "last_x": .2, "last_y": .2, "max_move": .1,
                         "zone": None, "snapshot": None, "source": "live", "first_event": None})
    e = ev(db, "person", "red", None, "cam1", ts=t, track="p1")
    res = follow(db, settings, e["id"], dict(CAMS))
    assert [p["track_uid"] for p in res["path"]] == ["p1", "p2"]

def test_a_colour_describes_clothes_not_the_person():
    from app.actions import thing
    assert thing({"object": "person", "colour": "black"}) == "person in black"
    assert thing({"object": "car", "colour": "black"}) == "black car"
    assert thing({"object": "person", "colour": None}) == "person"
    ev = {"object": "person", "colour": "black", "zone": "main gate", "camera": "cam1", "ts": 0, "action": "running"}
    from types import SimpleNamespace
    fake = SimpleNamespace(camera_names={}, s=SimpleNamespace(get=lambda *a, default=None: default))
    text = LiveWatch.message(fake, {"text": "person"}, ev)
    assert "Running (person in black) at the main gate" in text and "black person" not in text
