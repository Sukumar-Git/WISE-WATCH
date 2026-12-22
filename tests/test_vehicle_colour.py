"""Vehicle colours: glass, tyres and road must not decide, several looks count together, and nothing breaks without CLIP."""
import time

import cv2
import numpy as np
import pytest

from app.phase2 import CLIP_FILE
from app.vehicle_colour import COLOURS, ColourJudge, paint_share


def car(paint, road=(95, 95, 95), size=(120, 200)):
    """A simple car from the front: painted body, dark windscreen, dark tyres, on a grey road."""
    h, w = size
    img = np.full((h, w, 3), road, np.uint8)
    cv2.rectangle(img, (int(w * .08), int(h * .08)), (int(w * .92), int(h * .88)), paint, -1)
    cv2.rectangle(img, (int(w * .22), int(h * .18)), (int(w * .78), int(h * .45)), (38, 32, 30), -1)
    for x in (.12, .74):
        cv2.rectangle(img, (int(w * x), int(h * .8)), (int(w * (x + .14)), h), (18, 18, 18), -1)
    return img


class FakeClip:
    """Says every picture could be anything, unless told which colour to prefer."""
    def __init__(self, ready=True, likes=None):
        self.ready, self.likes, self.calls = ready, likes, 0

    def encode_text(self, texts):
        return np.eye(len(texts), 16, dtype=np.float32)

    def encode_images(self, images):
        self.calls += 1
        v = np.ones((1, 16), np.float32) * .05
        if self.likes:
            v[0, COLOURS.index(self.likes)] = .15
        return v


@pytest.mark.parametrize("name,bgr", [("red", (40, 40, 190)), ("blue", (170, 80, 30)), ("green", (60, 140, 50)), ("yellow", (30, 200, 230)),
                                      ("white", (235, 235, 235)), ("black", (25, 22, 22))])
def test_the_paint_decides_not_the_glass(name, bgr):
    assert COLOURS[int(np.argmax(ColourJudge(FakeClip()).scores(car(bgr), "car")))] == name


def test_shares_add_up_even_for_tiny_pictures():
    for size in ((8, 8), (9, 60), (300, 500)):
        assert paint_share(car((200, 200, 200), size=size)).sum() == pytest.approx(1)


def track(**over):
    return {"uid": "t1", "object": "car", "colour": "white", "hits": 2, "event_ids": [7], **over}


def test_it_corrects_the_saved_sightings_and_tells_the_dashboard():
    saved, told = [], []

    class Db:
        def set_track_colour(self, uid, colour):
            saved.append((uid, colour))
    j = ColourJudge(FakeClip(), Db(), lambda kind, data: told.append((kind, data)))
    st = track()
    frame = np.full((300, 400, 3), 95, np.uint8)
    frame[100:220, 100:300] = car((40, 40, 190))
    j.look(st, frame, (100, 100, 300, 220), wait=True)
    assert st["colour"] == st["judged"] == "red" and saved == [("t1", "red")]
    assert told == [("colour_changed", {"event_id": 7, "colour": "red"})]
    j.look(st, frame, (100, 100, 300, 220), wait=True)
    assert len(saved) == 1                                  # the same answer again: nothing to do


def test_a_clear_look_beats_a_glimpse_at_the_edge():
    j, st = ColourJudge(FakeClip()), track(event_ids=[])
    frame = np.full((300, 400, 3), 95, np.uint8)
    frame[0:60, 0:100] = car((235, 235, 235), size=(60, 100))
    j.look(st, frame, (0, 0, 100, 60), wait=True)
    assert st["colour"] == "white"
    frame[100:220, 100:300] = car((170, 80, 30))
    j.look(st, frame, (100, 100, 300, 220), wait=True)
    assert st["colour"] == "blue"


def test_when_it_looks():
    j = ColourJudge(FakeClip())
    assert not j.wants(track(hits=1), 1000) and j.wants(track(), 1000)
    seen = track(looks=1, look_area=1000)
    assert not j.wants(seen, 1200) and j.wants(seen, 1600)              # clearly bigger now
    assert j.wants({**seen, "hits": 12}, 1000) and not j.wants({**seen, "looks": 4}, 9000)
    assert not j.wants(track(object="person"), 1000)
    assert not ColourJudge(FakeClip(ready=False)).wants(track(), 1000) and not ColourJudge(None).wants(track(), 1000)


def test_the_background_thread_survives_a_bad_picture(monkeypatch):
    j, st = ColourJudge(FakeClip()), track(event_ids=[])
    real, n = j.scores, []

    def flaky(*a):
        n.append(1)
        if len(n) == 1:
            raise RuntimeError("card out of memory")
        return real(*a)
    monkeypatch.setattr(j, "scores", flaky)
    frame = car((40, 40, 190), size=(240, 400))
    for _ in range(2):
        j.look(st, frame, (3, 3, 397, 237))
    end = time.time() + 5
    while st["colour"] != "red" and time.time() < end:
        time.sleep(.01)
    assert st["colour"] == "red"


@pytest.mark.skipif(not CLIP_FILE.exists(), reason="CLIP is not downloaded")
def test_the_two_cars_at_the_gate():
    """The real sample video: a white car, then a blue-grey one that used to be called white."""
    from app.config import ROOT
    from app.phase2 import Clip
    clip = Clip()
    clip._prepare()
    j, got = ColourJudge(clip), []
    from app.detector import Detector, pick_device
    det = Detector("small", device=pick_device(), classes=["car"])
    cap = cv2.VideoCapture(str(ROOT / "samples" / "main_gate.mp4"))
    fps = cap.get(cv2.CAP_PROP_FPS)
    for start in (14.7, 44.2):
        st = track(event_ids=[])
        for k in range(12):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int((start + k * .4) * fps))
            ok, f = cap.read()
            boxes = det.detect(f) if ok else []
            if len(boxes):
                b = max(boxes.xyxy, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
                j.look(st, f, tuple(float(v) for v in b), wait=True)
        got.append(st["colour"])
    assert got[0] == "white" and got[1] in ("grey", "blue")
