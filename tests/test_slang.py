"""Telugu and Hindi the way people type it: slang, stretched words, any spelling, glued endings, mixed with English."""
import time
from datetime import datetime

import pytest

from app.lang import sound, to_english
from app.query import QueryParser

CLASSES = ["person", "bicycle", "car", "motorcycle", "bus", "truck", "cat", "dog", "backpack", "umbrella", "handbag", "suitcase"]


@pytest.fixture(scope="module")
def parser():
    return QueryParser(CLASSES, ["main gate", "parking", "walkway", "lawn"], [("cam1", "Gate Camera"), ("cam2", "Courtyard Camera")],
                       extra_vocab={"helmet", "jacket", "cow", "monkey", "ladder", "stick", "knife", "hat", "gate"})


CASES = [  # what is typed, colour, object, place
    *[(f"{a} {b}", "white", "car", None) for a in ("tella", "tellaaa", "thella", "telaga unna", "safed", "suffed")
      for b in ("caruu", "caruuuu", "kaaru", "caru", "karuuu", "car", "carulu", "gaadi")],
    ("yerra kaaru", "red", "car", None), ("nallati karu", "black", "car", None), ("neelam rangu caru", "blue", "car", None),
    ("kaale rang ki gaadi dikhao", "black", "car", None), ("erra bandi", "red", "motorcycle", None),
    ("nalla baiku", "black", "motorcycle", None), ("tella bassu", "white", "bus", None), ("pasupu auto", "yellow", "car", None),
    ("erra saikilu", "red", "bicycle", None), ("pedda laari", None, "truck", None), ("nalla kukkalu", "black", "dog", None),
    ("parkinglo unna tella caruu chupinchu", "white", "car", "parking"), ("parkinglo caru", None, "car", "parking"),
    ("gate daggara evaraina unnara", None, "person", "main gate"), ("gate ke paas koi hai", None, "person", "main gate"),
    ("gate daggara erra chokka vesukunna abbayi", "red", "person", "main gate"),
    ("laal shirt wala aadmi", "red", "person", None), ("laal shirt pehne ladka", "red", "person", None),
    ("reddd caaar", "red", "car", None), ("whiteee car", "white", "car", None),
]


@pytest.mark.parametrize("text,colour,thing,place", CASES)
def test_understood(parser, text, colour, thing, place):
    r = parser.parse(text)
    assert not r["unknown"] and r["zone"] == place
    assert r["items"][0]["colour"] == colour and thing in r["items"][0]["objects"]


@pytest.mark.parametrize("text,action", [
    ("evaraina padipoyara", "fall"), ("padipoyindi ammayi", "fall"), ("gir gaya aadmi", "fall"), ("parigethutunna abbayi", "running"),
    ("bhaagta hua aadmi", "running"), ("vadilesina bag", "left_behind"), ("lawaris bag", "left_behind")])
def test_verbs_in_any_form(parser, text, action):
    r = parser.parse(text)
    assert r["action"] == action and not r["unknown"]


@pytest.mark.parametrize("text", ["helmet lekunda manishi", "helmet leni vyakti", "bina helmet ke aadmi"])
def test_without(parser, text):
    r = parser.parse(text)
    assert r["not_tags"] == ["helmet"] and "person" in r["items"][0]["objects"] and not r["unknown"]


def test_either_one(parser):
    for text in ("erra caru leda tella caru", "laal gaadi ya safed gaadi"):
        item = parser.parse(text)["items"][0]
        assert item["colour"] == "red" and item["alts"][0]["colour"] == "white"


def test_times(parser):
    now = datetime(2026, 12, 22, 15, 0).timestamp()
    for text in ("rendu gantala kritam tella caru", "do ghante pehle safed gaadi"):
        r = parser.parse(text, now)
        assert r["start_ts"] < now - 7200 < r["end_ts"] and r["items"][0]["colour"] == "white" and not r["unknown"]
    clock = {"sayantram 6 tarvata manishi": (18 * 60, None), "sham 6 baje ke baad aadmi": (18 * 60, None),
             "podduna 6 tarvata manishi": (6 * 60, None), "person after 6 in the morning": (6 * 60, None),
             "6 gantala tarvata manishi": (18 * 60, None), "person before 9 at night": (None, 21 * 60)}
    for text, want in clock.items():
        r = parser.parse(text, now)
        assert (r["after"], r["before"]) == want and not r["unknown"], text
    r = parser.parse("ninna ratri evaru vachcharu", now)
    assert datetime.fromtimestamp(r["start_ts"]) == datetime(2026, 12, 21, 18) and datetime.fromtimestamp(r["end_ts"]) == datetime(2026, 12, 22, 6)


def test_a_number_plate_with_spaces(parser):
    assert parser.parse("car KA 01 AB 1234")["plate"] == "KA01AB1234"
    assert parser.parse("tella caru ts 09 ea 4521")["plate"] == "TS09EA4521"
    r = parser.parse("people at 10 pm")
    assert r["plate"] is None


def test_english_is_left_alone(parser):
    for text in ("cute dog near the bucket", "statue near the main road", "a policeman with a guitar", "saved videos of a banner", "red circle"):
        assert to_english(text)["text"] == text and not to_english(text)["changed"], text
    r = parser.parse("person in black on the lawn after 6 pm")
    assert (r["items"][0]["colour"], r["zone"], r["after"]) == ("black", "lawn", 1080) and r["english"] is None


def test_no_common_english_word_is_taken_for_telugu_or_hindi():
    from app.lang import WORDS, SKIP, _common_english
    listed = {w for ws in WORDS.values() for w in ws} | SKIP
    words = [w for w in _common_english() if w not in listed]
    assert len(words) > 5000
    assert [w for w in words if to_english(w)["changed"]] == []


def test_nonsense_is_not_guessed(parser):
    assert parser.parse("zzqx blorfing")["unknown"] == ["zzqx", "blorfing"]


def test_sounds():
    assert len({sound(w) for w in ("caruuu", "kaaru", "caru", "karu", "kaaruu")}) == 1
    assert sound("tella") != sound("nalla")


def test_it_stays_quick(parser):
    parser.parse("tella caruu")
    t = time.perf_counter()
    for _ in range(50):
        parser.parse("gate daggara erra chokka vesukunna abbayi chupinchu")
    assert (time.perf_counter() - t) / 50 < 0.05
