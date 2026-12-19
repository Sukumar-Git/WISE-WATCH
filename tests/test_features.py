"""Tests for the newer checks: unusual activity, number plates, the wider object list and the search words
for them. Fast, except the plate test, which loads the small plate models (about a second)."""
import cv2
import numpy as np
import pytest

from app.actions import ActionChecker
from app.config import load_settings
from app.query import QueryParser, clean_plate, event_matches, plate_matches
from app.tagger import useful

CLASSES = ["person", "bicycle", "car", "motorcycle", "bus", "truck", "backpack", "handbag", "suitcase", "dog", "cat"]


@pytest.fixture
def checker():
    return ActionChecker(load_settings())


def feed(checker, st, boxes, fps=4, people=()):
    """Feed a list of boxes, one per checked frame. Returns the checks that fired."""
    fired = []
    for i, b in enumerate(boxes):
        got = checker.update(st, b, i / fps, (1280, 720), list(people))
        if got:
            fired.append(got)
    return fired


def person():
    return {"object": "person", "uid": "t", "first_ts": 0.0}


# --- unusual activity ---------------------------------------------------------------
def test_walking_is_not_running(checker):
    # 100 px tall person walking 1 body height a second, checked 4 times a second
    boxes = [(100 + 25 * i, 300, 140 + 25 * i, 400) for i in range(20)]
    assert feed(checker, person(), boxes) == []


def test_running_is_caught(checker):
    # same person moving 3 body heights a second
    boxes = [(100 + 75 * i, 300, 140 + 75 * i, 400) for i in range(10)]
    assert feed(checker, person(), boxes) == ["running"]


def test_running_fires_once(checker):
    boxes = [(100 + 75 * i, 300, 140 + 75 * i, 400) for i in range(14)]
    st = person()
    assert feed(checker, st, boxes).count("running") == 1


def test_fall_is_caught(checker):
    standing = [(600, 300, 640, 400)] * 8           # tall and thin
    lying = [(570, 370, 670, 405)] * 6               # wide and low
    assert "fall" in feed(checker, person(), standing + lying)


def test_sitting_still_is_not_a_fall(checker):
    assert feed(checker, person(), [(600, 300, 640, 400)] * 20) == []


def test_bag_left_alone(checker):
    st = {"object": "backpack", "uid": "b", "first_ts": 0.0}
    boxes = [(800, 500, 830, 540)] * (4 * 40)        # 40 seconds, nobody near
    assert feed(checker, st, boxes) == ["left_behind"]


def test_bag_with_its_owner_is_fine(checker):
    st = {"object": "backpack", "uid": "b", "first_ts": 0.0}
    owner = [(780, 420, 840, 560)]                   # a person standing right next to it
    assert feed(checker, st, [(800, 500, 830, 540)] * (4 * 40), people=owner) == []


def test_loitering_after_five_minutes(checker):
    st = person()
    fired = []
    for i in range(4 * 60 * 6):                       # six minutes in one small spot
        x = 600 + (i % 7)
        got = checker.update(st, (x, 300, x + 40, 400), i / 4, (1280, 720), [])
        st["first_ts"], st["max_move"] = 0.0, 0.01  # the camera loop keeps these up to date
        if got:
            fired.append((got, i / 4))
    assert [f for f, _ in fired] == ["loitering"]
    assert fired[0][1] >= 300


# --- search words ---------------------------------------------------------------------
@pytest.fixture
def parser():
    return QueryParser(CLASSES, ["main gate", "parking", "walkway"], [("cam1", "Gate Camera")],
                       extra_vocab={"helmet", "tripod", "jacket", "ladder"})


def test_puppy_means_dog(parser):
    r = parser.parse("man with a puppy")
    assert ["dog"] in [i["objects"] for i in r["items"]]


def test_plate_in_words(parser):
    r = parser.parse("car with plate KA 01 AB 1234")
    assert r["plate"] == "KA01AB1234"
    assert r["items"][0]["objects"] == ["car"]


def test_bare_plate_means_a_vehicle(parser):
    r = parser.parse("TS09EX4321")
    assert r["plate"] == "TS09EX4321"
    assert "car" in r["items"][0]["objects"]


def test_times_and_camera_names_are_not_plates(parser):
    assert parser.parse("people after 6pm")["plate"] is None
    assert parser.parse("car on cam1")["plate"] is None


def test_plate_matching_allows_one_mistake():
    assert plate_matches("KA01AB1234", clean_plate("ka-01-ab-1234"))
    assert plate_matches("KA01AB1284", "KA01AB1234")      # one character misread
    assert plate_matches("AB1234", "KA01AB1234")          # part of a plate
    assert not plate_matches("KA01AB1234", "TS09EX4321")


def test_actions_and_tags(parser):
    assert parser.parse("someone running near the walkway")["action"] == "running"
    assert parser.parse("bag left behind")["action"] == "left_behind"
    assert parser.parse("possible fall")["action"] == "fall"
    assert parser.parse("person wearing a helmet")["tags"] == ["helmet"]


def test_typos(parser):
    r = parser.parse("bicyle at the main gtae")
    assert r["items"][0]["objects"] == ["bicycle"] and r["zone"] == "main gate"
    r = parser.parse("prson runing on the walkwya")
    assert r["items"][0]["objects"] == ["person"] and r["action"] == "running" and r["zone"] == "walkway"


def test_matching_with_tags_and_plates(parser):
    ev = {"object": "person", "colour": None, "zone": "walkway", "camera": "cam1", "ts": 0, "tags": ",helmet,jacket,",
          "action": None, "plate": None}
    assert event_matches(parser.parse("person wearing a helmet"), ev, check_dates=False)
    assert not event_matches(parser.parse("person with a ladder"), ev, check_dates=False)
    car = {"object": "car", "colour": "white", "zone": "parking", "camera": "cam1", "ts": 0, "tags": None,
           "action": None, "plate": "KA01AB1234"}
    assert event_matches(parser.parse("KA01AB1234"), car, check_dates=False)
    assert not event_matches(parser.parse("TS09EX4321"), car, check_dates=False)


def test_wider_list_keeps_only_useful_words():
    assert useful("ski jacket") == "jacket"
    assert useful("helmet") == "helmet"
    assert useful("rock climber") is None
    assert useful("snowfield") is None


# --- number plates (real plate models, a drawn plate) -----------------------------------
def drawn_car(text, plate_h=60):
    img = np.full((360, 520, 3), (70, 70, 80), np.uint8)
    cv2.rectangle(img, (60, 80), (460, 300), (40, 40, 160), -1)
    cv2.rectangle(img, (110, 100), (410, 170), (180, 200, 210), -1)
    scale = plate_h / 46
    thick = max(1, int(2 * scale))
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, thick)
    pw = tw + plate_h // 2
    x0, y0 = 260 - pw // 2, 230
    cv2.rectangle(img, (x0, y0), (x0 + pw, y0 + plate_h), (240, 240, 240), -1)
    cv2.rectangle(img, (x0, y0), (x0 + pw, y0 + plate_h), (20, 20, 20), 2)
    cv2.putText(img, text, (x0 + (pw - tw) // 2, y0 + (plate_h + th) // 2), cv2.FONT_HERSHEY_SIMPLEX, scale,
                (10, 10, 10), thick, cv2.LINE_AA)
    return img


def test_plate_reader_reads_a_clear_plate():
    from app.plates import PlateReader
    r = PlateReader()
    if not r.ready:
        pytest.skip(f"plate reader not available: {r.error}")
    for text in ("KA01AB1234", "TS09EX4321"):
        got = r.read(drawn_car(text))
        assert got and got["plate"] == text


def test_plate_reader_skips_tiny_plates():
    from app.plates import PlateReader
    r = PlateReader()
    if not r.ready:
        pytest.skip(f"plate reader not available: {r.error}")
    small = cv2.resize(drawn_car("KA01AB1234"), None, fx=0.12, fy=0.12, interpolation=cv2.INTER_AREA)
    assert r.read(small) is None  # better nothing than a wrong number
