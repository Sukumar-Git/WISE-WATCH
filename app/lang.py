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
# More of the same: slang, spoken forms and the spellings people use when they type quickly
MORE_WORDS: dict[str, list[str]] = {
    "red": ["erraga", "errati", "yerra", "yerupu"],
    "white": ["tellati", "tellaga", "telaga"],
    "black": ["nallati", "nallaga", "karre"],
    "blue": ["neelapu", "neeliranga"],
    "green": ["patcha", "hare"],
    "orange": ["kashayam", "kesari", "kesariya"],
    "purple": ["ooda", "oodha", "vanga", "baingani", "jamuni"],
    "yellow": ["pasupacha"],
    "grey": ["budidha"],
    "person": ["manisi", "evaraina", "evaro", "evaru", "evarina", "koi", "kisi", "donga", "chor", "police", "policu"],
    "people": ["janalu", "manushyulu", "andaru", "vallu"],
    "man": ["abbai", "abbayyi", "kurradu", "kurrodu", "kurraadu", "musalayana", "musalodu", "taata", "tatayya", "anna", "annayya", "tammudu", "thammudu", "mogodu", "banda", "bande", "ladke", "chora", "bhaiya", "uncle"],
    "woman": ["ammai", "aada", "aadavallu", "aadavaallu", "mahilalu", "akka", "akkayya", "auratein", "aunty", "chelli", "ladkiyan"],
    "child": ["pilladu", "pillodu", "pilla", "pillagadu", "babu", "bacchi", "bachhe", "chinnapillalu"],
    "bicycle": ["saikilu"],
    "motorbike": ["baik", "baiku", "bullet", "phatphati"],
    "car": ["caru", "kaar", "kar", "gaadilu", "gaadiya", "gaadiyan"],
    "auto": ["ఆటో", "ऑटो", "atto", "aato", "aatoo", "rikshaw", "riksha"],
    "bus": ["basu", "bassulu"],
    "truck": ["laareelu", "tippar", "tipperu"],
    "bag": ["bagu", "byagu", "moota"],
    "dog": ["kukkalu", "kuthe"],
    "cat": ["pillulu"],
    "cow": ["ఆవు", "aavu", "aavulu", "गाय", "gaay", "gaaye"],
    "monkey": ["కోతి", "kothi", "kothulu", "बंदर", "bandar"],
    "goat": ["మేక", "meka", "mekalu", "बकरी", "bakri"],
    "bird": ["పక్షి", "pakshi", "pitta", "चिड़िया", "chidiya"],
    "horse": ["గుర్రం", "gurram", "घोड़ा", "ghoda"],
    "stick": ["కర్ర", "karra", "लाठी", "lathi", "danda"],
    "knife": ["కత్తి", "kathi", "katti", "चाकू", "chaku", "chaaku"],
    "box": ["పెట్టె", "pette", "डिब्बा", "dibba", "dabba"],
    "bottle": ["సీసా", "seesa", "बोतल", "botal"],
    "shirt": ["chokkaa", "shirtu"],
    "helmet": ["helmetu", "helmat", "topa"],
    "umbrella": ["chatri"],
    "phone": ["fonu", "phonu", "selfone"],
    "gate": ["getu", "geetu", "gaitu"],
    "door": ["thalupu", "dwaram"],
    "parking": ["parkingu"],
    "road": ["rodd", "raasta"],
    "night": ["rathri", "raatiri", "raathri"],
    "morning": ["poddunna", "poddugala", "udayanne", "savere", "subha"],
    "evening": ["sham", "sayankalam", "saayantram", "sayanthram", "shyam"],
    "afternoon": ["మధ్యాహ్నం", "madhyanam", "madhyaanam", "madhyahnam", "दोपहर", "dopahar", "dopeher"],
    "today": ["ఈరోజు", "ఇవాళ", "నేడు", "eeroju", "iroju", "ivala", "ivvala", "nedu", "आज", "aaj"],
    "yesterday": ["నిన్న", "ninna", "ninnati", "कल", "kal"],
    "ago": ["క్రితం", "kritam", "kritham", "kindata"],
    "hours": ["గంట", "గంటలు", "గంటల", "గంటలకు", "ganta", "gantalu", "gantala", "gantalaku", "gantaku", "घंटे", "घंटा", "ghante", "ghanta"],
    "o'clock": ["बजे", "baje"],
    "minutes": ["నిమిషాలు", "నిమిషాల", "nimishalu", "nimishala", "nimisham", "मिनट"],
    "after": ["తర్వాత", "తరువాత", "tarvata", "tarwata", "taruvata", "tharvatha", "tarvatha", "बाद", "baad"],
    "before": ["ముందు", "mundu", "mundhu", "पहले", "pehle", "pahle"],
    "last": ["గత", "gata", "पिछले", "पिछली", "pichle", "pichli"],
    "running": ["parigethu", "parigethutunna", "parigettina", "parugeduthunna", "parigedutunna", "urukutunna", "urkutunna", "urike", "bhagna", "bhaag", "bhagte", "daudte", "daudna"],
    "fallen": ["పడిపోయిన", "పడిపోయాడు", "padipoyina", "padipoyadu", "padipoyindi", "padipoina", "padipothunna", "paddadu", "गिरा", "गिर", "gira", "gir", "girna", "girgaya"],
    "abandoned": ["వదిలేసిన", "vadilesina", "vadilesi", "vadilina", "marchipoyina", "marchipoina", "लावारिस", "lawaris", "laawaris", "chhoda", "choda"],
    "loitering": ["tirugutunna", "thiruguthunna", "tiruguthunna", "ghoomta", "ghumta", "ghoom"],
    "crowd": ["గుంపు", "gumpu", "भीड़", "bheed", "bhid"],
    "wearing": ["vesukuna", "vesukonna", "vesukunnadu", "vesukundi", "pettukunna", "pahna", "pahne", "pehen"],
    "walking": ["nadusthunna", "naduchukuntu", "chalte"],
    "standing": ["nilchuni", "nilabadda", "nilbadda"],
    "sitting": ["kurchunna", "koorchunna"],
    "without": ["లేకుండా", "లేని", "lekunda", "leekunda", "leni", "बिना", "बगैर", "bina", "binaa", "bagair"],
    "or": ["లేదా", "leda", "ledha", "या", "ya", "leka"],
    "not": ["kaadu", "kadu", "kakunda", "नहीं", "nahi", "nahin"],
    "near": ["degara", "dagara", "daggira", "deggara", "daggarlo", "daggarunna", "pakkana", "pakka", "nazdik"],
    "on": ["midha", "meedha"],
}
for _en, _forms in MORE_WORDS.items():
    WORDS.setdefault(_en, []).extend(_forms)

# Hindi/Telugu filler words with no meaning of their own here ("ke paas" -> "paas")
SKIP = {"के", "की", "का", "को", "है", "हैं", "एक", "ke", "ki", "ka", "ko", "hai", "hain", "ek",
        "ఒక", "ఉన్న", "unna", "oka", "కనిపించిన", "kanipinchina", "दिखा", "dikha"}
# "show me", "where is", "came", "that", "is there": understood, but they do not change what is searched
SKIP |= set("""
    pedda peddha chinna chinnadi bada badi bade chota chhota choti chhoti పెద్ద చిన్న बड़ा बड़ी छोटा छोटी
    చూపించు చూపించండి చూపు chupinchu chupinchandi choopinchu chupinchava chupi chupandi choopu दिखाओ दिखाइए
    दिखाएं dikhao dikhaao dikhaiye dikhaye dikhado do dedo batao bataiye cheppu cheppandi వెతుకు vetuku vethuku
    vetiki dhoondo dhundo khojo ఎక్కడ ekkada ekada ekkadundi ekkadunnadi कहाँ kahan kahaan kaha ఉంది undi undhi
    unda unnada unnaru unnara unnadu unnayi unnaya unnai unaru vundi vunna vachindi vachina vachadu vachadi
    vacharu vachchina vachchindi vachchadu vachcharu vellina velladu velthunna vellindi aayi aaya aaye gaya gayi
    gaye kavali kaavali chahiye chaiye nenu naaku naku mujhe mera meri maaku ento enti emi em kya kaun kab
    eppudu aa ee ye yeh woh wo vo us hua hue hui raha rahi rahe tha thi andi ra raa ga gaa konchem zara oka okka
    ante inka kuda bhi se nundi nunchi varaku tak wahan yahan akkada ikkada ranga rang rangu color colour
""".split())
# postpositions come after the noun in Telugu and Hindi: "gate near" -> "near gate"
POST = {"near", "on", "in", "with", "after", "before"}
# Telugu case endings glued to a word: పార్కింగ్‌లో = parking + lo (in)
SUFFIX = [("లో", "in"), ("తో", "with"), ("మీద", "on"), ("పైన", "on"), ("దగ్గర", "near"), ("కి", None), ("ని", None), ("ను", None)]

_LOOKUP = {}
for en, forms in WORDS.items():
    for f in forms:
        _LOOKUP.setdefault(f.lower(), en)

_NATIVE = re.compile(r"[\u0900-\u097F\u0C00-\u0C7F]")
_TOKEN = re.compile(r"[\w\u0900-\u097F\u0C00-\u0C7F\u200c\u200d']+")


# ---------------------------------------------------------------- matching by sound
# There is no fixed way to write Telugu or Hindi in English letters: karu, kaaru, caru, caruuu and kaaruu are one word.
# So an unknown word is boiled down to how it sounds, and compared with the list boiled down the same way.
_SOUNDS = [("chh", "C"), ("ch", "C"), ("sh", "s"), ("ph", "f"), ("bh", "b"), ("dh", "d"), ("th", "t"), ("gh", "g"), ("kh", "k"),
           ("jh", "j"), ("ck", "k"), ("q", "k"), ("c", "k"), ("w", "v"), ("z", "j"), ("x", "ks"),
           ("ee", "i"), ("oo", "u"), ("ai", "e"), ("ay", "e"), ("ei", "e"), ("ou", "o"), ("au", "o"), ("ow", "o"), ("y", "i")]
# endings glued to a word in English letters: carulo = car + in, carlu = cars, gateki = to the gate
_ENDINGS = [("daggara", "near"), ("lopala", "in"), ("meeda", "on"), ("lonchi", None), ("loni", "in"), ("lo", "in"), ("tho", "with"), ("to", "with"),
            ("lni", None), ("lu", None), ("la", None), ("ni", None), ("nu", None), ("ki", None), ("ku", None), ("vi", None), ("u", None)]


def _common_english() -> set[str]:
    """The 6,000 commonest English words, from the word list that comes with CLIP (most used first).
    They are never taken for a Telugu or Hindi word that happens to sound the same: "cute" is not "kutte"."""
    import gzip
    from .cliptok import __path__ as here
    try:
        with gzip.open(f"{here[0]}/bpe_simple_vocab_16e6.txt.gz", "rt", encoding="utf-8") as f:
            pairs = [line.split() for _, line in zip(range(12_000), f)][1:]
    except OSError:
        return set()
    words = {(p[0] + p[1]).removesuffix("</w>") for p in pairs if len(p) == 2 and p[1].endswith("</w>")}
    return {w for w in words if len(w) >= 4 and w.isascii() and w.isalpha()}


def sound(word: str) -> str:
    """'caruuu', 'kaaru' and 'karu' -> 'karu'."""
    w = re.sub(r"[^a-z]", "", word.lower())
    w = re.sub(r"([aeiou])\1{2,}", r"\1\1", w)              # caruuuu -> caruu
    w = re.sub(r"(?<!^)aa+$|(?<!^)(?:uu|oo)$", lambda m: "a" if m[0][0] == "a" else "u", w)
    for a, b in _SOUNDS:
        w = w.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", w)                       # tella -> tela, bassu -> basu


def _known_english() -> set[str]:
    """The English words the search box already understands."""
    if not _KNOWN:
        from .colour import COLOUR_WORDS        # late import: query.py imports this module
        from .query import ACTION_WORDS, DEFAULT_SYNONYMS, NUMBER_WORDS, PERIODS, PLATE_WORDS, STOPWORDS
        for group in (DEFAULT_SYNONYMS, COLOUR_WORDS, ACTION_WORDS, NUMBER_WORDS, PERIODS, PLATE_WORDS, STOPWORDS, ENGLISH_ORDER, _common_english()):
            _KNOWN.update(w for phrase in group for w in phrase.split())
        _KNOWN.update(w for en in WORDS for w in en.split())
        _LOANS.update({sound(w): w for w in [*DEFAULT_SYNONYMS, "gate", "road", "shirt", "helmet", "jacket", "door", "lawn", "parking", "jeans", "cap"]
                       if " " not in w and len(w) >= 3})
    return _KNOWN


_KNOWN: set[str] = set()
_LOANS: dict[str, str] = {}         # English words used inside Telugu and Hindi: "bus" in "busulo"
_BY_SOUND: dict[str, str | None] = {}
COLOURS = ("red", "white", "black", "blue", "green", "yellow", "grey", "orange", "brown", "pink", "purple")
# Verbs change their ending with who and when (padipoyadu, padipoyindi, padipoyara), so the beginning decides
_STEMS = [("padipo", "fallen"), ("parige", "running"), ("paruge", "running"), ("urukut", "running"), ("bagt", "running"), ("bagr", "running"), ("dodt", "running"), ("dodr", "running"),
          ("vadiles", "abandoned"), ("vadilip", "abandoned"), ("markipo", "abandoned"), ("marCipo", "abandoned"), ("tirugut", "loitering"),
          ("nadusu", "walking"), ("nadust", "walking"), ("nadiCi", "walking"), ("nilabad", "standing"), ("nilCun", "standing"), ("kurCun", "sitting"),
          ("vesukun", "wearing"), ("vesukon", "wearing"), ("petukun", "wearing"), ("CupinC", None), ("kanipinC", None), ("kanapad", None), ("vaCin", None), ("vaCar", None), ("vaCad", None),
          ("velipo", None), ("velin", None), ("velta", None), ("velut", None), ("unar", None), ("unad", None), ("unai", None)]
for _f, _en in _LOOKUP.items():
    if _f.isascii() and len(sound(_f)) >= 3:
        _k = sound(_f)
        if _BY_SOUND.get(_k, _en) == _en:
            _BY_SOUND[_k] = _en
        elif _BY_SOUND[_k] not in COLOURS:       # "thella" can be white or a bag: a colour is what people mean.
            _BY_SOUND[_k] = None                 # Any other two meanings that sound alike: do not guess
_SKIP_SOUNDS = {sound(w) for w in SKIP if w.isascii() and len(sound(w)) >= 4}


def _base(k: str) -> str | None:
    return _BY_SOUND.get(k) or _LOANS.get(k)


def by_sound(word: str) -> list[str] | None:
    """English for a word typed the way it sounds, endings and all. [] = understood, adds nothing. None = no idea."""
    lw = word.lower()
    if not lw.isascii() or not lw.isalpha() or lw in _known_english():
        return None
    k = sound(lw)
    if len(k) < 3:
        return None
    if _base(k):
        return [_base(k)]
    if k in _SKIP_SOUNDS:
        return []
    for stem, en in _STEMS:
        if k.startswith(stem):
            return [en] if en else []
    for end, en in _ENDINGS:
        e = sound(end)
        if k.endswith(e) and len(k) - len(e) >= 3:
            stem = k[:-len(e)]
            got = _base(stem) or _base(stem + "u")            # carulo -> caru, busulo -> bus, carlu -> car
            if not got:
                for e2, en2 in _ENDINGS[-9:]:                 # cyclelulo: two endings
                    e2 = sound(e2)
                    if stem.endswith(e2) and len(stem) - len(e2) >= 3 and _base(stem[:-len(e2)]):
                        got = _base(stem[:-len(e2)])
                        break
            if got:
                return [got] + ([en] if en else [])
    if len(k) >= 5:                                           # one slip in a longer word
        from .query import _close
        near = {en for f, en in _BY_SOUND.items() if en and len(f) >= 5 and f[0] == k[0] and _close(k, f)}
        if len(near) == 1:
            return [near.pop()]
    return None


def _word(w: str, known: set[str] | frozenset = frozenset()) -> tuple[list[str], bool]:
    """English words for one token, and whether it was translated."""
    lw = w.lower().replace("\u200c", "").replace("\u200d", "")
    if lw in _LOOKUP:
        return [_LOOKUP[lw]], True
    if lw in SKIP:
        return [], True
    if lw in known:
        return [w], False
    for suf, en in SUFFIX:  # Telugu ending glued on
        if lw.endswith(suf) and len(lw) > len(suf) + 1:
            base = lw[: -len(suf)]
            if base in _LOOKUP or not _NATIVE.search(base):
                return [_LOOKUP.get(base, base)] + ([en] if en else []), True
    heard = by_sound(lw)
    if heard is not None:
        return heard, True
    return [w], False


# numbers, used only next to a time word: "do" and "das" are too common to translate anywhere else
_NUMBERS = {sound(w): n for n, ws in enumerate(("okati ek oka", "rendu do", "moodu mudu teen", "nalugu naalugu char chaar", "aidu ayidu paanch panch",
            "aaru chhe che chah", "edu yedu saat sat", "enimidi aath", "tommidi thommidi nau", "padi das", "padakondu gyarah", "pannendu barah"), 1) for w in ws.split()}
_TIME_WORDS = {"hours", "minutes", "o'clock", "after", "before"}


def _times(tokens: list[str], out: list[tuple[str, list[str], bool]]) -> list[tuple[str, list[str], bool]]:
    """'rendu gantala kritam' -> 2 hours ago. '6 gantala tarvata' / '6 baje ke baad' -> after 6."""
    out = [x for x in out]
    for i in range(len(out) - 1):
        nxt = next((ws for _, ws, _ in out[i + 1:] if ws), [])
        n = _NUMBERS.get(sound(out[i][0])) if out[i][0].isascii() else None
        if n and nxt and nxt[0] in _TIME_WORDS and not out[i][0].isdigit():
            out[i] = (out[i][0], [str(n)], True)
    flat = [i for i, x in enumerate(out) if x[1]]
    for a, b, c in zip(flat, flat[1:], flat[2:]):
        if not (out[a][1] and out[b][1] and out[c][1]):
            continue
        n, unit, rel = out[a][1][0], out[b][1][0], out[c][1][0]
        if not n.isdigit() or unit not in ("hours", "minutes", "o'clock"):
            continue
        if rel == "before" and unit != "o'clock" and out[c][0].lower() in ("pehle", "pahle", "पहले"):
            out[c] = (out[c][0], ["ago"], True)              # "do ghante pehle" is two hours AGO
        elif rel in ("after", "before") and unit != "minutes":
            out[b] = (out[b][0], [], True)                   # "6 gantala tarvata": the hour is a time of day
    return out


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
    if out[:1] == ["without"] and len(out) > 2:              # "bina helmet ke aadmi": person without helmet
        return _postpositions(out[2:]) + out[:2]
    for rel in ("without", "wearing", "with"):
        if rel in out:
            i = out.index(rel)
            before, after = out[:i], out[i + 1:]
            if before and after:
                return _postpositions(after) + [rel] + _postpositions(before)
    return _postpositions(out)


# plain English words that happen to be in the list: they are translated but do not make the question "Telugu"
ENGLISH_FORMS = {"cycle", "lorry", "bullet", "uncle", "aunty", "police", "auto", "pilla", "anna", "banda", "kar"}
# English small words: if the question already uses them, it is in English word order
ENGLISH_ORDER = {"near", "on", "in", "with", "at", "by", "the", "a", "an", "of", "and", "from", "after", "before",
                 "beside", "behind", "inside", "outside", "between", "without"}
# also English: on their own they do not make a question Telugu or Hindi
ENGLISH_SKIP = {"do", "us", "em", "color", "colour", "ga", "ra", "ante", "se", "tak", "rang", "tha", "ye"}


def fuzzy_word(word: str) -> str | None:
    """'telupo' -> 'white': a Telugu/Hindi word typed in English letters with one slip. None when unsure."""
    got = by_sound(word or "")
    return got[0] if got and len(got) == 1 else None


def to_english(text: str, known: set[str] | frozenset = frozenset()) -> dict:
    """Returns {"text": English text for CLIP, "changed": bool, "language": "te"/"hi"/"en"/"mixed"}.
    known: more English words to leave alone (the names of zones and cameras, the wider object list)."""
    tokens = _TOKEN.findall(text or "")
    steps, changed = [], False
    for i, t in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        prev = tokens[i - 1] if i else ""
        if t.isascii() and len(t) <= 3 and t.lower() in SKIP and (t.isupper() or nxt[:1].isdigit()
                                                                  or prev[-1:].isdigit()):
            steps.append((t, [t], False))     # "KA 01 AB 1234": a plate's state code, not the Hindi word "ka"
            continue
        ws, tr = _word(t, known)
        steps.append((t, ws, tr and ws != [t] and t.lower() not in ENGLISH_FORMS and t.lower() not in ENGLISH_SKIP))
    changed = any(tr for _, _, tr in steps)
    if changed:
        steps = _times(tokens, steps)
        out = [w for _, ws, _ in steps for w in ws]
        # a question that already uses English small words ("telupu car near gate") keeps its English order
        english_order = any(t.lower() in ENGLISH_ORDER for t in tokens)
        out = out if english_order else _reorder(out)
    te = bool(re.search(r"[\u0C00-\u0C7F]", text or ""))
    hi = bool(re.search(r"[\u0900-\u097F]", text or ""))
    lang = "te" if te and not hi else "hi" if hi and not te else "mixed" if changed else "en"
    return {"text": " ".join(out) if changed else (text or "").strip(), "changed": changed, "language": lang}
