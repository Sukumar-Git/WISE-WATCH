"""Turns plain sentences into filters. Used by both Search and Live Watch.

"red bike at the main gate"              -> colour=red, object=bike, zone=main gate
"person with a black bag after 6 PM"     -> person + black bag, after 18:00
"people in the courtyard between 2 and 4 pm yesterday"

No language model: we scan the sentence for words from three lists
(objects, colours, zones), plus a few time phrases.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta

from .colour import COLOUR_WORDS
from .lang import fuzzy_word, to_english

# word -> list of detector class names it can mean
DEFAULT_SYNONYMS: dict[str, list[str]] = {
    "person": ["person"], "people": ["person"], "persons": ["person"], "man": ["person"],
    "men": ["person"], "woman": ["person"], "women": ["person"], "guy": ["person"],
    "someone": ["person"], "somebody": ["person"], "anyone": ["person"], "student": ["person"],
    "students": ["person"], "guard": ["person"], "kid": ["person"], "child": ["person"],
    "boy": ["person"], "girl": ["person"], "pedestrian": ["person"], "pedestrians": ["person"],
    "human": ["person"], "humans": ["person"], "stranger": ["person"], "intruder": ["person"],
    "bike": ["bicycle", "motorcycle"], "bikes": ["bicycle", "motorcycle"],
    "bicycle": ["bicycle"], "bicycles": ["bicycle"], "cycle": ["bicycle"], "cycles": ["bicycle"],
    "motorcycle": ["motorcycle"], "motorcycles": ["motorcycle"], "motorbike": ["motorcycle"],
    "scooter": ["motorcycle"], "scooty": ["motorcycle"],
    "car": ["car"], "cars": ["car"],
    "vehicle": ["car", "truck", "bus", "motorcycle"], "vehicles": ["car", "truck", "bus", "motorcycle"],
    "truck": ["truck"], "trucks": ["truck"], "lorry": ["truck"], "van": ["truck", "car"],
    "bus": ["bus"], "buses": ["bus"], "auto": ["car"],
    "bag": ["handbag", "backpack", "suitcase"], "bags": ["handbag", "backpack", "suitcase"],
    "backpack": ["backpack"], "rucksack": ["backpack"], "schoolbag": ["backpack"],
    "handbag": ["handbag"], "purse": ["handbag"], "suitcase": ["suitcase"], "luggage": ["suitcase"],
    "umbrella": ["umbrella"], "dog": ["dog"], "dogs": ["dog"], "cat": ["cat"], "cats": ["cat"],
    "phone": ["cell phone"], "mobile": ["cell phone"], "laptop": ["laptop"], "bottle": ["bottle"],
    "puppy": ["dog"], "puppies": ["dog"], "pup": ["dog"], "doggy": ["dog"], "kitten": ["cat"],
    "taxi": ["car"], "cab": ["car"], "jeep": ["car"], "suv": ["car"], "lorries": ["truck"],
    "lady": ["person"], "ladies": ["person"], "gentleman": ["person"], "gentlemen": ["person"], "gent": ["person"],
    "gents": ["person"], "kids": ["person"], "children": ["person"], "visitor": ["person"], "visitors": ["person"],
    "worker": ["person"], "workers": ["person"], "staff": ["person"], "employee": ["person"],
    "employees": ["person"], "customer": ["person"], "customers": ["person"], "watchman": ["person"],
    "security": ["person"], "rider": ["person"], "riders": ["person"], "cyclist": ["person", "bicycle"],
    "cyclists": ["person", "bicycle"], "biker": ["person", "motorcycle"], "bikers": ["person", "motorcycle"],
    "sedan": ["car"], "sedans": ["car"], "hatchback": ["car"], "hatchbacks": ["car"], "pickup": ["truck"],
    "tempo": ["truck"], "minibus": ["bus"], "rickshaw": ["car"], "autorickshaw": ["car"],
    "two-wheeler": ["bicycle", "motorcycle"], "twowheeler": ["bicycle", "motorcycle"],
    "four-wheeler": ["car", "truck", "bus"], "ambulance": ["car", "truck", "bus"],
    "luggage bag": ["suitcase"], "school bag": ["backpack"], "hand bag": ["handbag"],
}
PLATE_WORDS = {"plate", "plates", "number", "registration", "reg", "numberplate", "licence", "license"}
VEHICLE_CLASSES = ["car", "motorcycle", "bus", "truck"]
BAG_CLASSES = ["handbag", "backpack", "suitcase"]


def clean_plate(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def plate_matches(query: str, plate: str | None) -> bool:
    """'5341' finds 5AU5341; one wrong letter is forgiven on longer numbers (the reader can misread one)."""
    q, p = clean_plate(query), clean_plate(plate or "")
    if not q or not p:
        return False
    if q in p:
        return True
    if len(q) >= 5:
        for i in range(0, max(1, len(p) - len(q) + 1)):
            if _close(q, p[i:i + len(q)]) or _close(q, p):
                return True
    return False

# what a tracked object is doing (found by app/actions.py from how its box moves)
ACTION_WORDS: dict[str, str] = {
    "run": "running", "runs": "running", "running": "running", "ran": "running", "runner": "running",
    "sprint": "running", "sprinting": "running", "rushing": "running", "hurrying": "running", "jogging": "running",
    "fall": "fall", "falls": "fall", "falling": "fall", "fell": "fall", "fallen": "fall", "collapse": "fall",
    "collapsed": "fall", "tripped": "fall", "lying down": "fall", "on the ground": "fall", "on the floor": "fall",
    "unattended": "left_behind", "abandoned": "left_behind", "left behind": "left_behind",
    "left alone": "left_behind", "forgotten": "left_behind", "unclaimed": "left_behind", "left": "left_behind",
    "loiter": "loitering", "loiters": "loitering", "loitering": "loitering", "loiterer": "loitering",
    "loiterers": "loitering", "lingering": "loitering", "hanging around": "loitering",
    "standing around": "loitering", "waiting around": "loitering", "idling": "loitering",
    "crowd": "crowd", "crowds": "crowd", "crowded": "crowd", "gathering": "crowd", "gathered": "crowd",
}
ACTION_LABEL = {"running": "running", "fall": "possible fall", "left_behind": "left behind",
                "loitering": "loitering", "crowd": "crowd"}
ACTION_DEFAULT = {"running": ["person"], "fall": ["person"], "left_behind": ["backpack", "handbag", "suitcase"],
                  "loitering": ["person"], "crowd": ["person"]}
ACTION_NOUN = {"left_behind": "bag", "crowd": "people"}      # what we assume is meant when only the action is typed
# "the left side", "on the left": not "left behind"
LEFT_NOT_ACTION_BEFORE = {"the", "on", "to", "from", "at", "far", "extreme", "towards", "toward", "turn", "turns"}
LEFT_NOT_ACTION_AFTER = {"side", "of", "corner", "part", "hand", "lane", "most", "wing", "door", "turn"}
NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}


def _close(a: str, b: str) -> bool:
    """True when two words are one typo apart (one letter added, missing or changed)."""
    if a == b:
        return True
    if len(a) == len(b):  # two letters swapped: "gtae" -> "gate"
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]:
            return True
    if abs(len(a) - len(b)) > 1:
        return False
    i = j = edits = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1; j += 1
            continue
        edits += 1
        if edits > 1:
            return False
        if len(a) > len(b):
            i += 1
        elif len(a) < len(b):
            j += 1
        else:
            i += 1; j += 1
    return edits + (len(a) - i) + (len(b) - j) <= 1


STOPWORDS = set("""a an the at in on of with near by and or to from show me find any all who were was is are
there some having carrying holding wearing that this which where when what one two around inside outside
entering leaving coming going near by into onto over under past for
please show display list tell give get happened happening everything anything something footage video clip clips
picture pictures photo photos camera cameras how many much did do does have has had been seen see saw look looking
every each also again down up out off away back just only ever recent recently latest ones thing things
small big large tall short young old little new tiny huge
shirt tshirt tee pants trousers jeans dress hoodie cap hat saree kurta uniform coat sweater shorts shoes""".split())

PERIODS = {  # name -> (start minute, end minute) of the day; may wrap past midnight
    "late night": (23 * 60, 5 * 60),
    "midnight": (23 * 60 + 30, 30),
    "night": (20 * 60, 5 * 60), "tonight": (20 * 60, 5 * 60), "nighttime": (20 * 60, 5 * 60),
    "morning": (5 * 60, 12 * 60), "afternoon": (12 * 60, 17 * 60), "evening": (17 * 60, 21 * 60),
    "noon": (11 * 60 + 30, 12 * 60 + 30),
}

_TIME = r"(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?"


def _to_minutes(h: str, m: str | None, ampm: str | None, default_ampm: str | None = None) -> int | None:
    hour = int(h)
    minute = int(m) if m else 0
    ap = (ampm or default_ampm or "").replace(".", "")
    if hour > 24 or minute > 59:
        return None
    if ap == "pm" and hour < 12:
        hour += 12
    if ap == "am" and hour == 12:
        hour = 0
    if not ap and hour <= 6 and default_ampm is None:
        # "after 6" with no am/pm: a guard usually means the evening
        hour += 12
    return (hour % 24) * 60 + minute


def fmt_minutes(m: int | None) -> str | None:
    if m is None:
        return None
    h, mm = divmod(int(m) % 1440, 60)
    suffix = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12}:{mm:02d} {suffix}" if mm else f"{h12} {suffix}"


class QueryParser:
    def __init__(self, class_names: list[str], zones: list[str], cameras: list[tuple[str, str]],
                 extra_synonyms: dict[str, list[str]] | None = None, extra_vocab: set[str] | None = None):
        self.classes = [c.lower() for c in class_names]
        self.extra_vocab = set(extra_vocab or ())  # the wider object list (tags), e.g. "helmet", "ladder"
        self.zones = sorted({z.lower() for z in zones}, key=len, reverse=True)
        self.cameras = cameras  # (id, name)
        syn = {k: list(v) for k, v in DEFAULT_SYNONYMS.items()}
        for k, v in (extra_synonyms or {}).items():
            syn[k.lower()] = [x.lower() for x in (v if isinstance(v, list) else [v])]
        # every class name (and simple plural) maps to itself
        for c in self.classes:
            syn.setdefault(c, [c])
            syn.setdefault(c + "s", [c])
        for word in list(syn):                      # "taxi" -> "taxis", "scooter" -> "scooters"
            if len(word) >= 3 and not word.endswith("s"):
                syn.setdefault(word + "s", syn[word])
        # keep only classes the model really has
        self.synonyms = {}
        for word, targets in syn.items():
            keep = [t for t in targets if t in self.classes]
            if keep:
                self.synonyms[word] = keep
        self.multiword = sorted([w for w in self.synonyms if " " in w], key=len, reverse=True)
        # zone names, plus a lone word of a longer name when it points at one zone only: "gate" -> "main gate"
        self.zone_labels: list[tuple[str, str]] = [(z, z) for z in self.zones]
        owners: dict[str, set[str]] = {}
        for z in self.zones:
            for w in z.split():
                owners.setdefault(w, set()).add(z)
        for w, zs in owners.items():
            if len(w) >= 4 and len(zs) == 1 and w not in self.synonyms and w not in COLOUR_WORDS \
                    and w not in STOPWORDS and w not in {z for z in self.zones}:
                self.zone_labels.append((w, next(iter(zs))))

    # ------------------------------------------------------------------
    def _names(self) -> set[str]:
        """Words that are already names here: zones, cameras, the wider object list and the owner's own synonyms."""
        names = [*self.zones, *(n.lower() for _, n in self.cameras), *self.extra_vocab, *self.synonyms]
        if getattr(self, "_names_n", None) != len(names):
            self._names_set, self._names_n = {w for n in names for w in re.findall(r"\w+", n)}, len(names)
        return self._names_set

    def parse(self, text: str, now: float | None = None) -> dict:
        now = now or time.time()
        original = text
        english = to_english(text, self._names())        # Telugu / Hindi words, in their own script or English letters
        if english["changed"]:
            text = english["text"]
        t = " " + re.sub(r"[^\w:.\s-]", " ", text.lower()) + " "
        t = re.sub(r"\s+", " ", t)
        t = self._spoken_times(t)
        rule: dict = {"text": original.strip(), "items": [], "zone": None, "camera": None,
                      "after": None, "before": None, "start_ts": None, "end_ts": None, "unknown": [],
                      "plate": None, "plate_any": False, "tags": [],
                      "not_zone": None, "not_tags": [], "not_items": [],
                      "english": english["text"] if english["changed"] else None}

        # 0. number plates: "plate KA 01 AB 1234", "car 5AU5341", "number plate 5341"
        m = re.search(r"\b(?:number\s+plate|license\s+plate|licence\s+plate|registration|reg\.?|plate|number)"
                      r"(?:\s+(?:no|number|is|of))?\.?\s+((?:[a-z0-9]{1,5}[\s-]?){1,5})", t)
        if m and re.search(r"\d", m.group(1)) and len(clean_plate(m.group(1))) >= 3:
            rule["plate"] = clean_plate(m.group(1))
            t = t.replace(m.group(0), " ")
        # an Indian number plate typed with spaces: "KA 01 AB 1234"
        m = None if rule["plate"] else re.search(r"\b([a-z]{2}[\s-]?\d{1,2}[\s-]?(?!am\b|pm\b)[a-z]{1,3}[\s-]?\d{4})\b", t)
        if m and m.group(1)[:2] not in ("at", "by", "to", "in", "on"):
            rule["plate"] = clean_plate(m.group(1))
            t = t.replace(m.group(0), " ")
        if not rule["plate"]:
            for tok in t.split():
                c = clean_plate(tok)
                if 4 <= len(c) <= 11 and re.search(r"\d", c) and re.search(r"[A-Z]", c) \
                        and not re.fullmatch(r"\d{1,4}(AM|PM)", c) and not re.fullmatch(r"CAM\d+|CAMERA\d+", c):
                    rule["plate"] = c
                    t = t.replace(f" {tok} ", " ")
                    break
        if re.search(r"\b(?:number plates?|license plates?|licence plates?|plates|registrations?)\b", t):
            rule["plate_any"] = not rule["plate"]
            t = re.sub(r"\b(?:number plates?|license plates?|licence plates?|plates|registrations?)\b", " ", t)

        # words that turn the next thing around: "without helmet", "other than trucks", "no bag", "not in the parking"
        t = re.sub(r"\b(?:other than|apart from|aside from|as opposed to)\b", " not ", t)
        t = re.sub(r"\b(?:without|except|excluding|besides|never|no)\b", " not ", t)

        # 1. zones (longest names first, so "main gate" beats "gate")
        for lab, z in self.zone_labels:             # "not in the parking" -> everything except that zone
            m = re.search(rf"\bnot\s+(?:(?:in|at|on|near|by|inside|from|around|the)\s+)*{re.escape(lab)}\b", t)
            if m:
                rule["not_zone"] = z
                t = t.replace(m.group(0), " ")
                break
        for z in self.zones:
            if re.search(rf"\b{re.escape(z)}\b", t):
                rule["zone"] = z
                t = re.sub(rf"\b{re.escape(z)}\b", " ", t)
                break

        # 2. cameras: "camera 2", "cam2", "cam 1", or the camera's name
        m = re.search(r"\b(?:camera|cam)\s*(\d+)\b", t)
        if m:
            idx = int(m.group(1))
            ids = [c[0] for c in self.cameras]
            cid = f"cam{idx}" if f"cam{idx}" in ids else (ids[idx - 1] if 0 < idx <= len(ids) else None)
            if cid:
                rule["camera"] = cid
                t = t.replace(m.group(0), " ")
        if not rule["camera"]:
            for cid, name in sorted(self.cameras, key=lambda c: -len(c[1])):
                for label in {name.lower(), cid.lower()}:
                    if label and re.search(rf"\b{re.escape(label)}\b", t):
                        rule["camera"] = cid
                        t = re.sub(rf"\b{re.escape(label)}\b", " ", t)
                        break
                if rule["camera"]:
                    break

        if not rule["zone"]:  # one typo in a zone name: "main gtae", "parkng"
            words = t.split()
            for z in self.zones:
                n = len(z.split())
                for i in range(len(words) - n + 1):
                    cand = " ".join(words[i:i + n])
                    zw = z.split()
                    if len(cand) >= 5 and (_close(cand, z) or all(
                            a == b or (len(b) >= 4 and _close(a, b)) for a, b in zip(words[i:i + n], zw))):
                        rule["zone"] = z
                        t = " " + " ".join(words[:i] + words[i + n:]) + " "
                        break
                if rule["zone"]:
                    break
        if not rule["zone"]:  # one word of a longer name: "gate" -> "main gate"
            for lab, z in self.zone_labels[len(self.zones):]:
                if re.search(rf"\b{re.escape(lab)}\b", t):
                    rule["zone"] = z
                    t = re.sub(rf"\b{re.escape(lab)}\b", " ", t)
                    break

        # 3. times
        t = self._parse_times(t, rule, now)

        # 4. objects and colours, in order
        for phrase in self.multiword:
            if f" {phrase} " in t:
                t = t.replace(f" {phrase} ", f" {phrase.replace(' ', '_')} ")
        rule["action"] = None
        for phrase in sorted((a for a in ACTION_WORDS if " " in a), key=len, reverse=True):
            if f" {phrase} " in t:
                rule["action"] = ACTION_WORDS[phrase]
                t = t.replace(f" {phrase} ", " ")
        for phrase in sorted((v for v in self.extra_vocab if " " in v and v not in self.synonyms), key=len,
                             reverse=True):
            m = re.search(rf"\bnot\s+(?:(?:a|an|the|any)\s+)?{re.escape(phrase)}\b", t)
            if m:  # "without hard hat"
                rule["not_tags"].append(phrase)
                t = t.replace(m.group(0), " ")
            if f" {phrase} " in t:  # two-word things from the wider list: "hard hat", "face mask"
                rule["tags"].append(phrase)
                t = t.replace(f" {phrase} ", " ")
        tokens = [w for w in t.split() if w]
        seq: list[tuple[str, str | list[str]]] = []
        neg = False                                  # a "not" is waiting for the thing it applies to
        for idx, w in enumerate(tokens):
            key = w.replace("_", " ")
            if key == "not":
                neg = True
                continue
            if key == "or":
                if seq:
                    seq.append(("or", None))
                continue
            if key not in self.synonyms and key not in COLOUR_WORDS and key not in ACTION_WORDS \
                    and key not in STOPWORDS and len(key) >= 4 and not key.isdigit():
                key = self._fix_typo(key)
            if key == "left" and ((tokens[idx - 1] if idx else "") in LEFT_NOT_ACTION_BEFORE
                                  or (tokens[idx + 1] if idx + 1 < len(tokens) else "") in LEFT_NOT_ACTION_AFTER):
                continue                             # "on the left side" is a place, not "left behind"
            if key in self.synonyms:
                seq.append(("nobj" if neg else "obj", key))
                neg = False
            elif key in COLOUR_WORDS:
                seq.append(("ncol" if neg else "col", COLOUR_WORDS[key]))
                neg = False
            elif key in ACTION_WORDS:
                if not neg and (key != "left" or not rule["action"]):
                    rule["action"] = ACTION_WORDS[key]
                neg = False
            elif key in PLATE_WORDS:
                rule["plate_any"] = rule["plate_any"] or not rule["plate"]
            elif key not in STOPWORDS and not key.isdigit() and len(key) > 1:
                tag = self._tag_word(w)
                if tag:
                    (rule["not_tags"] if neg else rule["tags"]).append(tag)
                else:
                    rule["unknown"].append(key)
                neg = False
        while seq and seq[-1][0] == "or":
            seq.pop()
        # "red or blue car" -> "red car or blue car"
        spread: list[tuple[str, str | list[str]]] = []
        i = 0
        while i < len(seq):
            if i + 3 < len(seq) and [k for k, _ in seq[i:i + 4]] == ["col", "or", "col", "obj"]:
                spread += [seq[i], seq[i + 3], seq[i + 1], seq[i + 2], seq[i + 3]]
                i += 4
            else:
                spread.append(seq[i])
                i += 1
        seq = spread

        items: list[dict] = []
        not_objs: list[str] = []
        pending_colour = pending_not_colour = None
        or_next = False
        for kind, val in seq:
            if kind == "col":
                pending_colour = val
            elif kind == "ncol":
                pending_not_colour = val
            elif kind == "or":
                or_next = True
            elif kind == "nobj":
                not_objs.append(val)
            else:
                spec = {"word": val, "objects": self.synonyms[val], "colour": pending_colour}
                if pending_not_colour:
                    spec["not_colour"] = pending_not_colour
                if or_next and items:
                    items[-1].setdefault("alts", []).append(spec)   # "red car or blue car": either one will do
                else:
                    items.append(spec)
                pending_colour = pending_not_colour = None
                or_next = False
        if pending_colour:  # "person in red" -> colour belongs to the last object
            if items and items[-1]["colour"] is None:
                items[-1]["colour"] = pending_colour
            else:
                items.append({"word": None, "objects": [], "colour": pending_colour})
        if pending_not_colour and items and not items[-1].get("not_colour"):
            items[-1]["not_colour"] = pending_not_colour             # "car not red"
        if rule["action"]:
            wanted = [o for o in ACTION_DEFAULT[rule["action"]] if o in self.classes] or ACTION_DEFAULT[rule["action"]]
            if not items:
                items.append({"word": ACTION_NOUN.get(rule["action"], "person"), "objects": wanted, "colour": None})
            elif not items[0].get("objects"):
                items[0]["objects"] = wanted
                items[0]["word"] = items[0].get("word") or ACTION_NOUN.get(rule["action"], "person")
            items[0]["action"] = rule["action"]
        self._apply_not_objects(rule, items, not_objs)
        if (rule["plate"] or rule["plate_any"]) and not any(it.get("objects") for it in items):
            colour = items[0]["colour"] if items else None
            items = [{"word": "vehicle", "objects": [c for c in VEHICLE_CLASSES if c in self.classes]
                      or VEHICLE_CLASSES, "colour": colour}] + items[1:]
        rule["items"] = items
        return rule

    def _apply_not_objects(self, rule: dict, items: list[dict], not_objs: list[str]) -> None:
        """'vehicles other than trucks' removes trucks from the list; 'person without bag' means no bag nearby."""
        def family(o: str) -> str:
            return "vehicle" if o in VEHICLE_CLASSES or o == "bicycle" else "bag" if o in BAG_CLASSES else o

        for word in not_objs:
            objs = self.synonyms[word]
            if not items:                            # "anything except trucks"
                rest = [c for c in self.classes if c not in objs]
                items.append({"word": "anything", "objects": rest, "colour": None})
                continue
            first = items[0].get("objects") or []
            if first and {family(o) for o in objs} <= {family(o) for o in first}:
                kept = [o for o in first if o not in objs]
                if kept:
                    items[0]["objects"] = kept
            else:
                rule["not_items"].append({"word": word, "objects": objs, "colour": None})

    @staticmethod
    def _spoken_times(t: str) -> str:
        """'six pm' -> '6 pm', 'between two and four pm' -> 'between 2 and 4 pm', '3 o clock' -> '3:00'."""
        names = "|".join(NUMBER_WORDS)
        t = re.sub(rf"\b(between|from)\s+({names})\s+(and|to)\s+({names})\b",
                   lambda m: f"{m.group(1)} {NUMBER_WORDS[m.group(2)]} {m.group(3)} {NUMBER_WORDS[m.group(4)]}", t)
        t = re.sub(rf"\b({names})\b(?=\s*(?:am|pm|a\.m\.|p\.m\.|o clock)\b)", lambda m: str(NUMBER_WORDS[m.group(1)]), t)
        return re.sub(r"\b(\d{1,2})\s+o\s*clock\b", r"\1:00", t)

    def _tag_word(self, word: str) -> str | None:
        if not self.extra_vocab:
            return None
        for cand in (word, word[:-1] if word.endswith("s") else None, word[:-2] if word.endswith("es") else None):
            if cand and cand in self.extra_vocab:
                return cand
        return None

    def _fix_typo(self, word: str) -> str:
        """'bicyle' -> 'bicycle', 'parkng' is handled by zones, 'runing' -> 'running'."""
        if not hasattr(self, "_vocab"):
            self._vocab = [w for w in list(self.synonyms) + list(COLOUR_WORDS) + list(ACTION_WORDS)
                           if " " not in w and len(w) >= 4]
            self._vocab3 = [w for w in list(self.synonyms) + list(COLOUR_WORDS) if " " not in w and len(w) >= 3]
        plain = re.sub(r"(.)\1+", r"\1", word)      # "caaaar", "reddd"
        for v in self._vocab3 if len(word) > 4 else ():
            if plain == re.sub(r"(.)\1+", r"\1", v):
                return v
        for v in self._vocab:
            if _close(word, v):
                return v
        as_english = fuzzy_word(word)              # "telupo" -> white
        if as_english and (as_english in self.synonyms or as_english in COLOUR_WORDS):
            return as_english
        return word

    # ------------------------------------------------------------------
    def _parse_times(self, t: str, rule: dict, now: float) -> str:
        today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)

        def unit_secs(unit: str) -> int:
            return 60 if unit.startswith("min") else 3600 if unit.startswith("h") else 86400

        t = re.sub(r"\b(?:yesterday|last)\s+(?:late\s+)?night\b", "last night", t)
        # "after 6 in the morning", "evening after 6": the part of the day says am or pm
        day = re.search(r"\b(?:in the |this )?(morning|afternoon|evening|night)\b", t)
        hour = re.search(r"\b(after|since|before|until|till|at|around)\s+(\d{1,2})(:\d{2})?(?!\d|:|\s*(?:am|pm|a\.m|p\.m|min|hour|hr|day))\b", t)
        if day and hour and not t[:day.start()].endswith("last ") and 1 <= int(hour.group(2)) <= 12:
            early = day.group(1) == "morning" or (day.group(1) == "night" and (int(hour.group(2)) <= 4 or hour.group(2) == "12"))
            t = t.replace(hour.group(0), f"{hour.group(0)} {'am' if early else 'pm'}", 1).replace(day.group(0), " ", 1)

        # "2 hours ago", "an hour ago", "half an hour ago", "3 days ago": around that moment, with some slack
        m = re.search(r"\b(\d+(?:\.\d+)?|an?|one|half an?)\s*(minutes?|mins?|hours?|hrs?|days?)\s+ago\b", t)
        if m:
            raw = m.group(1)
            n = 0.5 if raw.startswith("half") else 1.0 if raw in ("a", "an", "one") else float(raw)
            unit = m.group(2)
            if unit.startswith("d"):
                rule["start_ts"] = (today - timedelta(days=int(n))).timestamp()
                rule["end_ts"] = rule["start_ts"] + 86400
            else:
                secs = n * unit_secs(unit)
                slack = max(600.0, secs * 0.5)
                rule["start_ts"], rule["end_ts"] = now - secs - slack, min(now, now - secs + slack)
            t = t.replace(m.group(0), " ")
        m = re.search(r"\b(?:last|past)\s+(\d+|an?|one)?\s*(minutes?|mins?|hours?|hrs?|days?)\b", t)
        if m:
            n = int(m.group(1)) if m.group(1) and m.group(1).isdigit() else 1
            secs = n * unit_secs(m.group(2))
            rule["start_ts"], rule["end_ts"] = now - secs, now
            t = t.replace(m.group(0), " ")
        if re.search(r"\blast night\b", t):
            rule["start_ts"] = (today - timedelta(days=1)).replace(hour=18).timestamp()
            rule["end_ts"] = today.replace(hour=6).timestamp()
            t = re.sub(r"\blast night\b", " ", t)
        if re.search(r"\byesterday\b", t):
            rule["start_ts"] = (today - timedelta(days=1)).timestamp()
            rule["end_ts"] = today.timestamp()
            t = re.sub(r"\byesterday\b", " ", t)
        if re.search(r"\btoday\b", t):
            rule["start_ts"], rule["end_ts"] = today.timestamp(), now + 60
            t = re.sub(r"\btoday\b", " ", t)
        if re.search(r"\bthis week\b|\blast week\b", t):
            rule["start_ts"], rule["end_ts"] = now - 7 * 86400, now + 60
            t = re.sub(r"\bthis week\b|\blast week\b", " ", t)

        m = re.search(rf"\b(?:between|from)\s+{_TIME}\s+(?:and|to|-)\s+{_TIME}", t)
        if m:
            h1, m1, a1, h2, m2, a2 = m.groups()
            end = _to_minutes(h2, m2, a2)
            start = _to_minutes(h1, m1, a1, default_ampm=None if a1 else (a2 or None))
            if a1 is None and a2 and start is not None and end is not None and start > end:
                start = _to_minutes(h1, m1, None, default_ampm="am" if a2.startswith("p") else "pm")
            rule["after"], rule["before"] = start, end
            t = t.replace(m.group(0), " ")
        for word, key in (("after", "after"), ("since", "after"), ("before", "before"), ("until", "before"), ("till", "before")):
            m = re.search(rf"\b{word}\s+{_TIME}", t)
            if m:
                rule[key] = _to_minutes(*m.groups())
                t = t.replace(m.group(0), " ")
        m = re.search(rf"\b(?:at|around)\s+{_TIME}\b", t)
        if m and (m.group(3) or m.group(2)):
            c = _to_minutes(*m.groups())
            if c is not None:
                rule["after"], rule["before"] = (c - 30) % 1440, (c + 30) % 1440
                t = t.replace(m.group(0), " ")
        for name in sorted(PERIODS, key=len, reverse=True):
            m = re.search(rf"\b(this\s+)?(?:(?:at|in the|during the)\s+)?{name}\b", t)
            if m and rule["after"] is None and rule["before"] is None:
                rule["after"], rule["before"] = PERIODS[name]
                if m.group(1) and rule["start_ts"] is None:      # "this morning" = today only
                    rule["start_ts"], rule["end_ts"] = today.timestamp(), now + 60
                t = t.replace(m.group(0), " ")
        return t


# ----------------------------------------------------------------------
def minute_of_day(ts: float) -> int:
    lt = time.localtime(ts)
    return lt.tm_hour * 60 + lt.tm_min


def in_time_window(ts: float, after: int | None, before: int | None) -> bool:
    if after is None and before is None:
        return True
    m = minute_of_day(ts)
    if after is not None and before is not None:
        if after <= before:
            return after <= m < before
        return m >= after or m < before  # wraps past midnight
    if after is not None:
        return m >= after
    return m < before


def _spec_matches(spec: dict, ev: dict) -> bool:
    if spec.get("objects") and ev.get("object") not in spec["objects"]:
        return False
    if spec.get("colour") and ev.get("colour") != spec["colour"]:
        return False
    if spec.get("not_colour") and ev.get("colour") == spec["not_colour"]:
        return False
    return True


def item_matches(item: dict, ev: dict) -> bool:
    """One thing the user asked for. 'red car or blue car' is one item with an alternative."""
    if item.get("action") and ev.get("action") != item["action"]:
        return False
    return _spec_matches(item, ev) or any(_spec_matches(a, ev) for a in item.get("alts") or [])


def has_forbidden_companion(db, rule: dict, ev: dict, seconds: int = 10) -> bool:
    """'person without bag': true when a bag was seen on the same camera at about the same time."""
    nots = rule.get("not_items") or []
    if not nots:
        return False
    near = db.query("SELECT * FROM events WHERE camera=? AND ts BETWEEN ? AND ? AND id != ?",
                    (ev["camera"], ev["ts"] - seconds, ev["ts"] + seconds, ev.get("id") or -1))
    return any(item_matches(n, r) for n in nots for r in near)


def event_matches(rule: dict, ev: dict, item: dict | None = None, check_dates: bool = True) -> bool:
    """Does one event match a rule? item = which object in the rule to test (default: the first)."""
    if rule.get("zone") and (ev.get("zone") or "") != rule["zone"]:
        return False
    if rule.get("not_zone") and (ev.get("zone") or "") == rule["not_zone"]:
        return False
    for tag in rule.get("not_tags") or []:
        if f",{tag}," in (ev.get("tags") or ""):
            return False
    if rule.get("camera") and ev.get("camera") != rule["camera"]:
        return False
    if not in_time_window(ev["ts"], rule.get("after"), rule.get("before")):
        return False
    if check_dates:
        if rule.get("start_ts") and ev["ts"] < rule["start_ts"]:
            return False
        if rule.get("end_ts") and ev["ts"] > rule["end_ts"]:
            return False
    if rule.get("plate") and not plate_matches(rule["plate"], ev.get("plate")):
        return False
    if rule.get("plate_any") and not ev.get("plate"):
        return False
    for tag in rule.get("tags") or []:
        if f",{tag}," not in (ev.get("tags") or ""):
            return False
    items = rule.get("items") or []
    target = item if item is not None else (items[0] if items else None)
    return True if target is None else item_matches(target, ev)


def describe(rule: dict) -> list[dict]:
    """Small labelled chips for the dashboard: what we understood."""
    chips = []

    def words_of(it: dict) -> str:
        noun = it.get("word") or "anything"
        if it.get("colour") and it.get("objects") == ["person"]:
            words = f"{noun} in {it['colour']}"  # "person in red" reads better than "red person"
        else:
            words = " ".join(x for x in [it.get("colour"), noun] if x)
        if it.get("not_colour"):
            words += f", not {it['not_colour']}"
        return words

    for i, it in enumerate(rule.get("items") or []):
        label = "with" if i else "looking for"
        words = " or ".join([words_of(it)] + [words_of(a) for a in it.get("alts") or []])
        if it.get("action") == "crowd":
            words = "crowd of people"
        elif it.get("action"):
            words = f"{words} {ACTION_LABEL.get(it['action'], it['action'])}" if it["action"] != "fall" else f"{words}, possible fall"
        chips.append({"label": label, "value": words})
    for n in rule.get("not_items") or []:
        chips.append({"label": "without", "value": n.get("word") or "that"})
    if rule.get("not_tags"):
        chips.append({"label": "without", "value": ", ".join(rule["not_tags"])})
    if rule.get("not_zone"):
        chips.append({"label": "not in", "value": rule["not_zone"]})
    if rule.get("plate"):
        chips.append({"label": "plate", "value": rule["plate"]})
    elif rule.get("plate_any"):
        chips.append({"label": "plate", "value": "any plate read"})
    if rule.get("tags"):
        chips.append({"label": "also seen", "value": ", ".join(rule["tags"])})
    if rule.get("zone"):
        chips.append({"label": "zone", "value": rule["zone"]})
    if rule.get("camera"):
        chips.append({"label": "camera", "value": rule["camera"]})
    if rule.get("after") is not None or rule.get("before") is not None:
        a, b = fmt_minutes(rule.get("after")), fmt_minutes(rule.get("before"))
        val = f"{a} to {b}" if a and b else (f"after {a}" if a else f"before {b}")
        chips.append({"label": "time", "value": val})
    if rule.get("start_ts"):
        s = datetime.fromtimestamp(rule["start_ts"]).strftime("%d %b %H:%M")
        e = datetime.fromtimestamp(rule["end_ts"]).strftime("%d %b %H:%M") if rule.get("end_ts") else "now"
        chips.append({"label": "dates", "value": f"{s} to {e}"})
    if rule.get("english"):
        chips.append({"label": "read as", "value": rule["english"]})
    if rule.get("unknown"):                       # words we could not use: shown, never dropped silently
        chips.append({"label": "not understood", "value": ", ".join(rule["unknown"][:5])})
    return chips
