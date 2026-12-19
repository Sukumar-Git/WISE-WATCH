"""Telugu and Hindi questions for "Ask in words".

CLIP was trained on English, so a Telugu or Hindi question is first turned into English here, word by
word, with a CCTV word list (colours, people, vehicles, bags, places, actions). It understands both
scripts (తెలుగు, हिन्दी) and the same words typed in English letters ("gate daggara erra cycle",
"gate ke paas laal cycle"). English words pass through untouched, so mixed questions work too.
Words it does not know are kept as they are; the reply shows what it understood.
"""
from __future__ import annotations

import re

# English -> the Telugu and Hindi words for it (native script and common English-letter spellings)
WORDS: dict[str, list[str]] = {
    # colours
    "red": ["ఎరుపు", "ఎర్ర", "ఎర్రని", "erra", "erupu", "errani", "लाल", "laal", "lal"],
    "white": ["తెల్ల", "తెలుపు", "తెల్లని", "tella", "telupu", "tellani", "सफ़ेद", "सफेद", "safed", "safaid"],
    "black": ["నల్ల", "నలుపు", "నల్లని", "nalla", "nalupu", "nallani", "काला", "काली", "काले", "kala", "kaala", "kali", "kaali", "kaale"],
    "blue": ["నీలం", "నీలి", "నీలపు", "neelam", "neeli", "nili", "नीला", "नीली", "नीले", "neela", "nila"],
    "green": ["ఆకుపచ్చ", "పచ్చ", "aakupacha", "akupacha", "pachcha", "pacha", "हरा", "हरी", "हरे", "hara", "hari"],
    "yellow": ["పసుపు", "pasupu", "पीला", "पीली", "पीले", "peela", "pila", "peeli"],
    "grey": ["బూడిద", "boodida", "budida", "सलेटी", "स्लेटी", "धूसर", "sleti", "saleti"],
    "orange": ["నారింజ", "narinja", "kasha", "नारंगी", "narangi"],
    "brown": ["గోధుమ", "godhuma", "भूरा", "भूरी", "bhura", "bhuri"],
    "pink": ["గులాబీ", "gulabi", "गुलाबी"],
    # people
    "person": ["మనిషి", "వ్యక్తి", "manishi", "vyakti", "व्यक्ति", "आदमी", "इंसान", "aadmi", "admi", "insaan", "insan"],
    "people": ["మనుషులు", "జనం", "ప్రజలు", "manushulu", "janam", "prajalu", "लोग", "log", "logon"],
    "man": ["మగవాడు", "అబ్బాయి", "magavadu", "abbayi", "पुरुष", "आदमी", "purush", "ladka", "लड़का"],
    "woman": ["ఆడది", "మహిళ", "అమ్మాయి", "స్త్రీ", "aadadi", "mahila", "ammayi", "औरत", "महिला", "aurat", "ladki", "लड़की"],
    "child": ["పిల్లవాడు", "పిల్లలు", "pillavadu", "pillalu", "बच्चा", "बच्चे", "bachcha", "bacha", "bachche"],
    # vehicles and things
    "bicycle": ["సైకిల్", "సైకిలు", "saikil", "cycle", "साइकिल", "साईकल", "saikil", "cycle"],
    "motorbike": ["బైక్", "బండి", "bandi", "बाइक", "मोटरसाइकिल", "मोटर साइकिल"],
    "car": ["కారు", "కార్", "kaaru", "karu", "कार", "गाड़ी", "gaadi", "gadi"],
    "bus": ["బస్సు", "బస్", "bassu", "बस"],
    "truck": ["లారీ", "ట్రక్", "lorry", "laari", "lari", "ट्रक", "लॉरी"],
    "bag": ["సంచి", "బ్యాగ్", "బ్యాగు", "sanchi", "byag", "बैग", "थैला", "झोला", "thaila", "jhola"],
    "backpack": ["బ్యాక్‌ప్యాక్", "బ్యాక్ ప్యాక్", "बस्ता", "बैकपैक", "basta"],
    "dog": ["కుక్క", "kukka", "कुत्ता", "कुत्ते", "kutta", "kutte"],
    "cat": ["పిల్లి", "pilli", "बिल्ली", "billi"],
    "umbrella": ["గొడుగు", "godugu", "छाता", "छतरी", "chhata", "chata", "chhatri"],
    "shirt": ["చొక్కా", "షర్ట్", "chokka", "कमीज़", "कमीज", "शर्ट", "kameez", "kamiz"],
    "jacket": ["జాకెట్", "जैकेट"],
    "helmet": ["హెల్మెట్", "हेलमेट"],
    "phone": ["ఫోన్", "फ़ोन", "फोन"],
    # places
    "gate": ["గేటు", "గేట్", "గేటు", "gatu", "गेट", "फाटक", "phatak"],
    "door": ["తలుపు", "talupu", "दरवाज़ा", "दरवाजा", "darwaza", "darvaja"],
    "parking": ["పార్కింగ్", "పార్కింగ్", "पार्किंग"],
    "road": ["రోడ్డు", "రోడ్", "రహదారి", "roddu", "rodu", "सड़क", "sadak", "sarak"],
    "grass": ["గడ్డి", "gaddi", "घास", "ghaas", "ghas"],
    "lawn": ["పచ్చిక", "pachika", "लॉन", "मैदान", "maidan"],
    "path": ["దారి", "daari", "dari", "रास्ता", "rasta", "raasta"],
    "night": ["రాత్రి", "ratri", "raatri", "रात", "raat", ],
    "morning": ["ఉదయం", "పొద్దున", "udayam", "podduna", "सुबह", "subah"],
    "evening": ["సాయంత్రం", "sayantram", "शाम", "shaam"],
    # actions
    "walking": ["నడుస్తున్న", "నడుస్తూ", "నడక", "nadustunna", "nadustu", "nadaka", "चलता", "चलती", "चलते", "चल", "chalta", "chalti", "chalte"],
    "running": ["పరిగెత్తుతున్న", "పరుగెత్తుతున్న", "పరుగు", "parigettu", "parugu", "parigettutunna", "दौड़ता", "दौड़ती", "दौड़", "भागता", "भागती", "daudta", "daud", "bhagta", "bhaagta"],
    "standing": ["నిలబడి", "నిల్చున్న", "nilabadi", "nilchunna", "खड़ा", "खड़ी", "खड़े", "khada", "khadi", "khade"],
    "sitting": ["కూర్చుని", "కూర్చున్న", "koorchuni", "kurchuni", "बैठा", "बैठी", "बैठे", "baitha", "baithi"],
    "riding": ["నడుపుతున్న", "naduputunna", "चलाता", "चलाती", "chalata"],
    "wearing": ["వేసుకున్న", "ధరించిన", "vesukunna", "पहने", "पहना", "पहनी", "pehne", "pahne", "pehna"],
    # small words that change the meaning
    "near": ["దగ్గర", "వద్ద", "daggara", "vadda", "पास", "नज़दीक", "नजदीक", "paas", "pas", "najdeek", "nazdeek"],
    "on": ["మీద", "పైన", "meeda", "mida", "paina", "पर", "ऊपर", "upar"],
    "in": ["లో", "లోపల", "lo", "lopala", "में", "अंदर", "mein", "andar"],
    "with": ["తో", "తోపాటు", "tho", "topatu", "साथ", "वाला", "वाली", "वाले", "saath", "sath", "wala", "wali", "wale"],
    "and": ["మరియు", "mariyu", "और", "aur"],
}
# Hindi/Telugu filler words with no meaning of their own here ("ke paas" -> "paas")
SKIP = {"के", "की", "का", "को", "है", "हैं", "एक", "ke", "ki", "ka", "ko", "hai", "hain", "ek",
        "ఒక", "ఉన్న", "unna", "oka", "కనిపించిన", "kanipinchina", "दिखा", "dikha"}
# postpositions come after the noun in Telugu and Hindi: "gate near" -> "near gate"
POST = {"near", "on", "in", "with"}
# Telugu case endings glued to a word: పార్కింగ్‌లో = parking + lo (in)
SUFFIX = [("లో", "in"), ("తో", "with"), ("మీద", "on"), ("పైన", "on"), ("దగ్గర", "near"), ("కి", None), ("ని", None), ("ను", None)]

_LOOKUP = {}
for en, forms in WORDS.items():
    for f in forms:
        _LOOKUP.setdefault(f.lower(), en)

_NATIVE = re.compile(r"[\u0900-\u097F\u0C00-\u0C7F]")
_TOKEN = re.compile(r"[\w\u0900-\u097F\u0C00-\u0C7F\u200c\u200d']+")


def _word(w: str) -> tuple[list[str], bool]:
    """English words for one token, and whether it was translated."""
    lw = w.lower().replace("\u200c", "").replace("\u200d", "")
    if lw in _LOOKUP:
        return [_LOOKUP[lw]], True
    if lw in SKIP:
        return [], True
    for suf, en in SUFFIX:  # Telugu ending glued on
        if lw.endswith(suf) and len(lw) > len(suf) + 1:
            base = lw[: -len(suf)]
            if base in _LOOKUP or not _NATIVE.search(base):
                return [_LOOKUP.get(base, base)] + ([en] if en else []), True
    return [w], False


def _postpositions(out: list[str]) -> list[str]:
    """Move "X near" to the end as "near X" (Telugu/Hindi word order -> English order)."""
    words, tail, i = [], [], 0
    while i < len(out):
        if i + 1 < len(out) and out[i + 1] in POST and out[i] not in POST:
            tail += [out[i + 1], out[i]]
            i += 2
        else:
            words.append(out[i])
            i += 1
    return words + tail


def _reorder(out: list[str]) -> list[str]:
    # "black jacket wala person" / "nalla shirt vesukunna manishi" -> "person with/wearing black jacket"
    for rel in ("wearing", "with"):
        if rel in out:
            i = out.index(rel)
            before, after = out[:i], out[i + 1:]
            if before and after:
                return _postpositions(after) + [rel] + _postpositions(before)
    return _postpositions(out)


_ROMAN = sorted({(f.lower(), en) for en, forms in WORDS.items() for f in forms
                 if f.isascii() and len(f) >= 5})
# plain English words that happen to be in the list: they are translated but do not make the question "Telugu"
ENGLISH_FORMS = {"cycle", "lorry"}
# English small words: if the question already uses them, it is in English word order
ENGLISH_ORDER = {"near", "on", "in", "with", "at", "by", "the", "a", "an", "of", "and", "from", "after", "before",
                 "beside", "behind", "inside", "outside", "between"}


def fuzzy_word(word: str) -> str | None:
    """'telupo' -> 'white': a Telugu/Hindi word typed in English letters with one slip. None when unsure."""
    from .query import _close          # late import: query.py imports this module
    w = (word or "").lower()
    if len(w) < 5 or not w.isascii():
        return None
    hits = {en for f, en in _ROMAN if _close(w, f)}
    return hits.pop() if len(hits) == 1 else None


def to_english(text: str) -> dict:
    """Returns {"text": English text for CLIP, "changed": bool, "language": "te"/"hi"/"en"/"mixed"}."""
    tokens = _TOKEN.findall(text or "")
    out, changed = [], False
    for i, t in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        prev = tokens[i - 1] if i else ""
        if t.isascii() and len(t) <= 3 and t.lower() in SKIP and (t.isupper() or nxt[:1].isdigit()
                                                                  or prev[-1:].isdigit()):
            out.append(t)                 # "KA 01 AB 1234": a plate's state code, not the Hindi word "ka"
            continue
        ws, tr = _word(t)
        changed |= tr and ws != [t] and t.lower() not in ENGLISH_FORMS
        out += ws
    if changed:
        # a question that already uses English small words ("telupu car near gate") keeps its English order
        english_order = any(t.lower() in ENGLISH_ORDER for t in tokens)
        out = out if english_order else _reorder(out)
    te = bool(re.search(r"[\u0C00-\u0C7F]", text or ""))
    hi = bool(re.search(r"[\u0900-\u097F]", text or ""))
    lang = "te" if te and not hi else "hi" if hi and not te else "mixed" if changed else "en"
    return {"text": " ".join(out) if changed else (text or "").strip(), "changed": changed, "language": lang}
