"""How well plain-words search understands people. Run:  python -m pytest tests/test_query_accuracy.py -q -s

GOLD is a table of sentences a guard might really type, with what each must turn into.
Only the fields named in a row are checked. The test prints the overall score and fails if
any row is wrong, so a change to the parser cannot quietly make it worse.
"""
import time
from datetime import datetime

import pytest

from app.db import Database
from app.query import QueryParser, describe
from app.search import search

CLASSES = ["person", "bicycle", "car", "motorcycle", "bus", "truck", "backpack", "handbag", "suitcase",
           "dog", "cat", "umbrella"]
ZONES = ["main gate", "parking", "walkway", "lawn"]
CAMS = [("cam1", "Gate Camera"), ("cam2", "Courtyard Camera")]
VOCAB = {"helmet", "jacket", "ladder", "hard hat", "face mask"}
NOW = datetime(2026, 12, 19, 15, 0).timestamp()          # a fixed "now" so relative times can be checked

BIKE = {"bicycle", "motorcycle"}
BAGS = {"handbag", "backpack", "suitcase"}
VEHICLES = {"car", "truck", "bus", "motorcycle"}

# (sentence, what it must mean)
GOLD = [
    # --- the basics (these worked before and must keep working)
    ("red bike at the main gate", dict(objs=BIKE, colour="red", zone="main gate")),
    ("white car in the parking", dict(objs={"car"}, colour="white", zone="parking")),
    ("person with a black bag after 6 PM", dict(objs={"person"}, second=BAGS, second_colour="black", after=18 * 60)),
    ("man with a dog", dict(objs={"person"}, second={"dog"})),
    ("people in the parking after 6pm", dict(objs={"person"}, zone="parking", after=18 * 60)),
    ("motorbike on cam 2", dict(objs={"motorcycle"}, camera="cam2")),
    ("green truck", dict(objs={"truck"}, colour="green")),
    ("person in red", dict(objs={"person"}, colour="red")),
    ("red bicyle at the main gtae", dict(objs={"bicycle"}, colour="red", zone="main gate")),   # two typos
    ("car with plate KA01", dict(objs={"car"}, plate="KA01")),
    ("number plate 5341", dict(objs=VEHICLES, plate="5341")),
    ("bag left behind", dict(objs=BAGS, action="left_behind")),
    ("someone running on the lawn", dict(objs={"person"}, action="running", zone="lawn")),
    # --- words people really use
    ("kids on the lawn", dict(objs={"person"}, zone="lawn")),
    ("a lady with an umbrella", dict(objs={"person"}, second={"umbrella"})),
    ("grey sedan", dict(objs={"car"}, colour="grey")),
    ("silver car near the walkway", dict(objs={"car"}, colour="grey", zone="walkway")),
    ("taxis in the parking", dict(objs={"car"}, zone="parking")),
    ("delivery guy on a scooter", dict(objs={"person"}, second={"motorcycle"})),
    ("who was loitering by the gate", dict(objs={"person"}, action="loitering", zone="main gate")),
    ("crowd near the main gate", dict(objs={"person"}, action="crowd", zone="main gate")),
    ("show me everything at the gate", dict(zone="main gate", no_items=True)),
    ("what happened at the gate last night", dict(zone="main gate", no_items=True, has_dates=True)),
    ("person fell down near the lawn", dict(objs={"person"}, action="fall", zone="lawn")),
    ("person on the left side of the walkway", dict(objs={"person"}, zone="walkway", action=None)),
    ("a woman in a blue jacket", dict(objs={"person"}, colour="blue", tags=["jacket"])),
    # --- times
    ("person at 5:30pm", dict(objs={"person"}, plate=None, after=17 * 60, before=18 * 60)),   # 30 min either side
    ("people between 2 and 4 pm", dict(objs={"person"}, after=14 * 60, before=16 * 60)),
    ("people between two and four pm", dict(objs={"person"}, after=14 * 60, before=16 * 60)),
    ("person after six pm", dict(objs={"person"}, after=18 * 60)),
    ("car before 8 am", dict(objs={"car"}, before=8 * 60)),
    ("bike yesterday at 3 o'clock", dict(objs=BIKE, after=14 * 60 + 30, before=15 * 60 + 30, has_dates=True)),
    ("anyone at night", dict(objs={"person"}, after=20 * 60, before=5 * 60)),
    ("person this morning", dict(objs={"person"}, after=5 * 60, before=12 * 60, has_dates=True)),
    ("bus in the afternoon", dict(objs={"bus"}, after=12 * 60, before=17 * 60, no_dates=True)),
    ("person last night", dict(objs={"person"}, has_dates=True)),
    ("person in the last 2 hours", dict(objs={"person"}, window=(NOW - 7200, NOW))),
    ("person in the last hour", dict(objs={"person"}, window=(NOW - 3600, NOW))),
    ("car past 30 minutes", dict(objs={"car"}, window=(NOW - 1800, NOW))),
    ("vehicle in the parking an hour ago", dict(objs=VEHICLES, zone="parking", window=(NOW - 5400, NOW - 1800))),
    ("2 hours ago", dict(window=(NOW - 7200 - 3600, NOW - 7200 + 3600), no_items=True)),
    # --- not / without / other than
    ("cars not in the parking", dict(objs={"car"}, zone=None, not_zone="parking")),
    ("people not at the main gate", dict(objs={"person"}, zone=None, not_zone="main gate")),
    ("anything except the lawn", dict(not_zone="lawn")),
    ("vehicles other than trucks", dict(objs={"car", "bus", "motorcycle"})),
    ("person without helmet", dict(objs={"person"}, not_tags=["helmet"], tags=[])),
    ("person without a hard hat", dict(objs={"person"}, not_tags=["hard hat"], tags=[])),
    ("person with no bag", dict(objs={"person"}, not_item=BAGS)),
    ("car not red", dict(objs={"car"}, not_colour="red", colour=None)),
    ("person not in red", dict(objs={"person"}, not_colour="red", colour=None)),
    # --- either / or
    ("red car or blue car", dict(objs={"car"}, colour="red", alt_colours=["blue"])),
    ("red or blue car", dict(objs={"car"}, colour="red", alt_colours=["blue"])),
    ("person or dog at the lawn", dict(objs={"person"}, alt_objs=[{"dog"}], zone="lawn")),
]


def check(rule: dict, want: dict) -> list[str]:
    """Returns what is wrong (empty list = understood correctly)."""
    bad = []
    items = rule["items"]
    first = items[0] if items else {}

    def eq(name, got, exp):
        if got != exp:
            bad.append(f"{name}: wanted {exp!r}, got {got!r}")

    if "objs" in want:
        eq("objects", set(first.get("objects") or []), want["objs"])
    if want.get("no_items"):
        eq("items", items, [])
    if "colour" in want:
        eq("colour", first.get("colour"), want["colour"])
    if "zone" in want:
        eq("zone", rule["zone"], want["zone"])
    if "not_zone" in want:
        eq("not_zone", rule["not_zone"], want["not_zone"])
    if "camera" in want:
        eq("camera", rule["camera"], want["camera"])
    if "action" in want:
        eq("action", first.get("action"), want["action"])
    if "plate" in want:
        eq("plate", rule["plate"], want["plate"])
    if "after" in want:
        eq("after", rule["after"], want["after"])
    if "before" in want:
        eq("before", rule["before"], want["before"])
    if "tags" in want:
        eq("tags", rule["tags"], want["tags"])
    if "not_tags" in want:
        eq("not_tags", rule["not_tags"], want["not_tags"])
    if "second" in want:
        second = items[1] if len(items) > 1 else {}
        eq("second object", set(second.get("objects") or []), want["second"])
        if "second_colour" in want:
            eq("second colour", second.get("colour"), want["second_colour"])
    if "not_colour" in want:
        eq("not_colour", first.get("not_colour"), want["not_colour"])
    if "not_item" in want:
        got = {o for n in rule["not_items"] for o in n["objects"]}
        eq("not_items", got, want["not_item"])
    if "alt_colours" in want:
        eq("alt colours", [a.get("colour") for a in first.get("alts") or []], want["alt_colours"])
    if "alt_objs" in want:
        eq("alt objects", [set(a.get("objects") or []) for a in first.get("alts") or []], want["alt_objs"])
    if want.get("has_dates"):
        eq("has dates", bool(rule["start_ts"]), True)
    if want.get("no_dates"):
        eq("no dates", rule["start_ts"], None)
    if "window" in want:
        lo, hi = want["window"]
        if rule["start_ts"] is None or abs(rule["start_ts"] - lo) > 1 or abs((rule["end_ts"] or 0) - hi) > 1:
            bad.append(f"time window: wanted {lo:.0f}..{hi:.0f}, got {rule['start_ts']}..{rule['end_ts']}")
    return bad


@pytest.fixture(scope="module")
def parser():
    return QueryParser(CLASSES, ZONES, CAMS, extra_vocab=VOCAB)


def test_gold_sentences(parser):
    failures = []
    for text, want in GOLD:
        problems = check(parser.parse(text, now=NOW), want)
        if problems:
            failures.append(f"  {text!r}: " + "; ".join(problems))
    score = 100 * (len(GOLD) - len(failures)) / len(GOLD)
    print(f"\nPlain-words search understood {len(GOLD) - len(failures)} of {len(GOLD)} sentences ({score:.0f}%)")
    assert not failures, "\n" + "\n".join(failures)


def test_a_clock_time_is_never_a_number_plate(parser):
    for text in ("person at 5:30pm", "car at 6:45 pm", "bike after 530pm", "person 7pm"):
        assert parser.parse(text, now=NOW)["plate"] is None, text


def test_real_plates_still_found(parser):
    assert parser.parse("car 5AU5341")["plate"] == "5AU5341"
    assert parser.parse("number plate KA01AB1234")["plate"] == "KA01AB1234"


def test_unclear_words_are_listed_not_guessed(parser):
    r = parser.parse("purple flibbertigibbet near the lawn")
    assert "flibbertigibbet" in r["unknown"]


def test_understood_chips_mention_negation_and_alternatives(parser):
    chips = {c["label"]: c["value"] for c in describe(parser.parse("red car or blue car not in the parking", now=NOW))}
    assert chips["looking for"] == "red car or blue car"
    assert chips["not in"] == "parking"


# ------------------------------------------------------------------ end to end: real rows in a real database
@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "t.db")


def add(db, obj, colour=None, zone=None, cam="cam1", ts=None, tags=None, track=None, action=None):
    e = {"camera": cam, "track_uid": track or f"{obj}-{colour}-{zone}-{time.time_ns()}", "object": obj,
         "colour": colour, "zone": zone, "ts": ts or time.time(), "conf": 0.9, "snapshot": None, "video_pos": 1.0,
         "source": "live", "x": 0.5, "y": 0.5, "w": 0.1, "h": 0.1, "tags": tags, "action": action}
    e["id"] = db.add_event(e)
    return e


def found(db, parser, text, **kw):
    return {(r["object"], r["colour"], r["zone"]) for r in search(db, parser, text, **kw)["results"]}


def test_not_in_a_zone_leaves_that_zone_out(db, parser):
    add(db, "car", "white", "parking")
    add(db, "car", "white", "main gate")
    add(db, "car", "white", None)
    got = found(db, parser, "cars not in the parking")
    assert ("car", "white", "parking") not in got
    assert ("car", "white", "main gate") in got and ("car", "white", None) in got


def test_other_than_trucks(db, parser):
    add(db, "car", None, "parking")
    add(db, "truck", None, "parking")
    add(db, "bus", None, "parking")
    got = {o for o, _, _ in found(db, parser, "vehicles other than trucks")}
    assert got == {"car", "bus"}


def test_without_a_tag_drops_the_ones_that_have_it(db, parser):
    add(db, "person", None, "main gate", tags=",helmet,")
    add(db, "person", None, "main gate", tags=",jacket,")
    res = search(db, parser, "person without helmet")["results"]
    assert len(res) == 1 and ",helmet," not in (res[0]["tags"] or "")


def test_person_with_no_bag_needs_no_bag_nearby(db, parser):
    t = time.time()
    add(db, "person", None, "main gate", ts=t, track="alone")
    add(db, "person", None, "main gate", ts=t - 3600, track="carrier")
    add(db, "backpack", None, "main gate", ts=t - 3598, track="bag")
    res = search(db, parser, "person with no bag")["results"]
    assert [r["track_uid"] for r in res] == ["alone"]


def test_red_or_blue_car_finds_both_but_not_green(db, parser):
    add(db, "car", "red", "parking")
    add(db, "car", "blue", "parking")
    add(db, "car", "green", "parking")
    got = {c for _, c, _ in found(db, parser, "red car or blue car")}
    assert got == {"red", "blue"}


def test_person_or_dog_finds_either(db, parser):
    add(db, "person", None, "lawn")
    add(db, "dog", None, "lawn")
    add(db, "car", None, "lawn")
    got = {o for o, _, _ in found(db, parser, "person or dog on the lawn")}
    assert got == {"person", "dog"}


def test_car_not_red(db, parser):
    add(db, "car", "red", "parking")
    add(db, "car", "white", "parking")
    assert {c for _, c, _ in found(db, parser, "car not red")} == {"white"}


def test_an_hour_ago_window_finds_the_right_moment(db, parser):
    now = time.time()
    add(db, "car", None, "parking", ts=now - 3600, track="then")
    add(db, "car", None, "parking", ts=now - 60, track="just now")
    add(db, "car", None, "parking", ts=now - 6 * 3600, track="long ago")
    res = search(db, parser, "car an hour ago")["results"]
    assert [r["track_uid"] for r in res] == ["then"]


def test_gate_alone_means_the_main_gate(db, parser):
    add(db, "person", None, "main gate")
    add(db, "person", None, "lawn")
    assert found(db, parser, "who was at the gate") == {("person", None, "main gate")}


# ------------------------------------------------------------------ Telugu / Hindi typed into the main search box
def test_telugu_colour_typed_in_english_letters(parser):
    r = parser.parse("telupu car")                      # telupu = white
    assert r["items"][0]["colour"] == "white" and r["items"][0]["objects"] == ["car"]
    assert r["english"] == "white car" and not r["unknown"]


def test_one_slip_in_a_telugu_word_is_forgiven(parser):
    assert parser.parse("telupo car")["items"][0]["colour"] == "white"


def test_mixed_english_and_telugu_keeps_english_order(parser):
    r = parser.parse("telupu car near gate")           # must not become "white gate near car"
    assert r["items"][0]["colour"] == "white" and r["items"][0]["objects"] == ["car"] and r["zone"] == "main gate"


def test_native_script_works_in_main_search(parser):
    assert parser.parse("తెల్ల కారు")["items"][0]["colour"] == "white"
    assert parser.parse("लाल गाड़ी")["items"][0]["colour"] == "red"


def test_english_cycle_is_not_scrambled(parser):
    r = parser.parse("cycle near gate")
    assert r["items"][0]["objects"] == ["bicycle"] and r["zone"] == "main gate" and r["english"] is None


def test_a_word_we_cannot_use_is_shown_not_dropped(db, parser):
    add(db, "car", "white", "parking")
    res = search(db, parser, "zorbles car")
    assert res["count"] == 1 and "zorbles" in res["hint"]
    assert ("not understood", "zorbles") in [(c["label"], c["value"]) for c in res["understood"]]


def test_white_means_white_not_every_car(db, parser):
    add(db, "car", "white", "parking")
    add(db, "car", "red", "parking")
    assert {c for _, c, _ in found(db, parser, "telupu car")} == {"white"}


def test_plate_state_codes_survive_the_hindi_word_list(parser):
    for text in ("car with plate KA 01 AB 1234", "car plate ka 01 ab 1234", "KA01AB1234", "ko 12 car"):
        r = parser.parse(text)
        if text.startswith("ko"):
            continue                                    # not a plate: just must not crash
        assert r["plate"] == "KA01AB1234", text


# ------------------------------------------------------------------ weak detections (a rock seen as a "dog")
_UID = __import__("itertools").count()


def add_conf(db, obj, conf, zone="lawn", action=None):
    e = {"camera": "cam2", "track_uid": f"{obj}-{conf}-{next(_UID)}", "object": obj, "colour": "yellow",
         "zone": zone, "ts": time.time(), "conf": conf, "snapshot": None, "video_pos": 1.0, "source": "live",
         "x": 0.5, "y": 0.5, "w": 0.1, "h": 0.1, "tags": None, "action": action}
    e["id"] = db.add_event(e)


def test_weak_dog_detections_are_hidden_by_default(db, parser):
    for _ in range(5):
        add_conf(db, "dog", 0.36)            # the rock on the lawn
    add_conf(db, "dog", 0.82)                # a real dog
    res = search(db, parser, "dog")
    assert res["count"] == 1 and res["hidden_weak"] == 5


def test_only_weak_matches_says_so_and_can_show_them(db, parser):
    add_conf(db, "dog", 0.36)
    res = search(db, parser, "kukka")                       # Telugu for dog
    assert res["count"] == 0 and res["hidden_weak"] == 1 and "weak" in res["hint"]
    assert search(db, parser, "kukka", min_conf=0)["count"] == 1


def test_a_dog_needs_more_confidence_than_a_person(db, parser):
    add_conf(db, "dog", 0.55)
    add_conf(db, "person", 0.55)
    assert search(db, parser, "dog")["count"] == 0
    assert search(db, parser, "person")["count"] == 1


def test_unusual_events_are_never_hidden_as_weak(db, parser):
    add_conf(db, "person", 0.2, action="running")
    assert search(db, parser, "person running")["count"] == 1


def add_dog_track(db, x, y, move, conf=0.66):
    uid = f"dog-{next(_UID)}"
    db.upsert_track({"track_uid": uid, "camera": "cam2", "object": "dog", "colour": "yellow", "first_ts": time.time(),
                     "last_ts": time.time() + 2, "first_x": x, "first_y": y, "last_x": x, "last_y": y,
                     "max_move": move, "zone": "lawn", "snapshot": None, "source": "live", "first_event": None,
                     "conf": conf})
    e = {"camera": "cam2", "track_uid": uid, "object": "dog", "colour": "yellow", "zone": "lawn", "ts": time.time(),
         "conf": conf, "snapshot": None, "video_pos": 1.0, "source": "live", "x": x, "y": y, "w": 0.1, "h": 0.1,
         "tags": None, "action": None}
    db.add_event(e)
    return uid


def test_a_rock_seen_over_and_over_in_one_spot_is_not_a_dog(db, parser):
    for _ in range(12):
        add_dog_track(db, 0.23, 0.46, 0.02)          # the same fixed spot, 66% sure each time: still a rock
    real = add_dog_track(db, 0.7, 0.3, 0.4)         # a dog that actually moves
    res = search(db, parser, "kukka")
    assert [r["track_uid"] for r in res["results"]] == [real]
    assert res["hidden_weak"] == 12
    assert search(db, parser, "dog", min_conf=0)["count"] == 13     # still there if asked for


def test_one_still_dog_seen_once_is_kept(db, parser):
    only = add_dog_track(db, 0.5, 0.5, 0.0)          # a dog asleep: seen once, so nothing says it is background
    assert [r["track_uid"] for r in search(db, parser, "dog")["results"]] == [only]


def test_a_weak_dog_is_not_a_companion_either(db, parser):
    t = time.time()
    add(db, "person", None, "lawn", cam="cam2", ts=t, track="p1")
    add_conf(db, "dog", 0.36)                                # the rock next to the person
    assert search(db, parser, "man with a dog")["count"] == 0
    assert search(db, parser, "man with a dog", min_conf=0)["count"] == 1
