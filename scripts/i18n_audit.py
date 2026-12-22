"""List English text on the dashboard that has no Telugu or Hindi translation yet.

    python scripts/i18n_audit.py          (prints the gaps and exits 1 if there are any)

The pages are written in English and the English sentence is the dictionary key (static/i18n/te.js, hi.js).
This finds every piece of visible text in the HTML pages and every t("...") in the scripts, and checks both dictionaries.
tests/test_i18n.py runs the same check, so a new untranslated sentence fails the tests.
"""
from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"
PAGES = ["index.html", "login.html"]
SCRIPTS = ["app.js", "stage.js", "motion.js", "saved.js", "home.js", "login.js", "liquid.js", "access.js", "onboarding.js", "r3.js", "r3/source.js", "r1/exporter.js",
           "r1/search.js", "r1/indexer.js", "boot.js"]
ATTRS = ("placeholder", "aria-label", "title", "alt")
SKIP_TAGS = {"script", "style", "svg", "kbd", "code", "pre", "noscript"}
SKIP = {"WiseWatch", "admin"}            # the product name and a placeholder that the script replaces
KEY = re.compile(r'"((?:[^"\\\n]|\\.)*)"\s*:\s*"')


def dictionary(lang: str) -> set[str]:
    text = (STATIC / "i18n" / f"{lang}.js").read_text(encoding="utf-8")
    return {m.group(1).replace('\\"', '"').replace("\\'", "'") for m in KEY.finditer(text)}


def words(s: str) -> bool:
    return bool(re.search(r"[A-Za-z]{2}", s))


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.stack: list[tuple[str, bool]] = []     # (tag, skipped)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        skip = tag in SKIP_TAGS or "data-i18n-html" in a or "data-no-i18n" in a
        if tag not in ("br", "img", "input", "meta", "link", "hr", "source"):
            self.stack.append((tag, skip or any(s for _, s in self.stack[-1:])))
        for k in ATTRS:
            if a.get(k) and words(a[k]) and not (self.stack and self.stack[-1][1] and k != "aria-label" and tag in SKIP_TAGS):
                self.out.append(a[k])

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self.stack and self.stack[-1][1]:
            return
        s = re.sub(r"\s+", " ", data).strip()
        if s and words(s):
            self.out.append(s)


def page_strings() -> set[str]:
    found: set[str] = set()
    for name in PAGES:
        p = _Text()
        p.feed((STATIC / name).read_text(encoding="utf-8"))
        found.update(p.out)
    return found


T_CALL = re.compile(r"""\b(?:t|tr)\(\s*(?:"((?:[^"\\\n]|\\.)*)"|'((?:[^'\\\n]|\\.)*)')""")


def script_strings() -> set[str]:
    found: set[str] = set()
    for name in SCRIPTS:
        path = STATIC / name
        if not path.exists():
            continue
        for m in T_CALL.finditer(path.read_text(encoding="utf-8")):
            s = (m.group(1) or m.group(2) or "").replace('\\"', '"').replace("\\'", "'")
            if words(s):
                found.add(s)
    return found


def html_keys() -> set[str]:
    return set(re.findall(r'data-i18n-html="([^"]+)"', (STATIC / "index.html").read_text(encoding="utf-8")
                          + (STATIC / "login.html").read_text(encoding="utf-8")))


def dynamic_strings() -> set[str]:
    """Words the scripts pick at run time (t(ROLE_NAMES[x])): listed in app.js tables, so checked here by name."""
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    found = set(re.findall(r'\[\s*"([^"]+)",\s*"(?:ok|warn|bad)"', app))          # AUDIT_KINDS labels
    found |= {"admin", "supervisor", "operator", "Motorcycle", "Model", "Precision", "Recall", "Right", "Wrong", "Missed", "Labels",
              "Backend", "Frames / s", "Frames", "Notes", "yolo11n by class", "Not available in this browser"}
    return found


def gaps() -> dict[str, list[str]]:
    wanted = page_strings() | script_strings()
    out = {}
    for lang in ("te", "hi"):
        have = dictionary(lang)
        out[lang] = sorted(s for s in wanted - SKIP if s not in have)
        out[lang] += sorted(f"html:{k}" for k in html_keys() if f"html:{k}" not in have)
        out[lang] += sorted(s for s in dynamic_strings() if s not in have)
    return out


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    g = gaps()
    for lang, missing in g.items():
        print(f"{lang}: {len(missing)} untranslated")
        for s in missing:
            print("   ", s[:110])
    sys.exit(1 if any(g.values()) else 0)
