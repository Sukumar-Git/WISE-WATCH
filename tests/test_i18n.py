"""English, Telugu and Hindi: no hard-coded English on the dashboard screens, and the three languages line up."""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import i18n_audit  # noqa: E402


def test_every_screen_text_has_a_telugu_and_a_hindi_translation():
    gaps = i18n_audit.gaps()
    assert gaps["te"] == [] and gaps["hi"] == [], gaps


def test_the_audit_script_runs_clean_from_the_command_line():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "i18n_audit.py")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_both_dictionaries_keep_every_placeholder():
    for lang in ("te", "hi"):
        text = (ROOT / "static" / "i18n" / f"{lang}.js").read_text(encoding="utf-8")
        for m in re.finditer(r'"((?:[^"\\\n]|\\.)*)"\s*:\s*"((?:[^"\\\n]|\\.)*)"', text):
            en, loc = m.group(1), m.group(2)
            if "{" in en and not en.startswith("html:"):
                assert sorted(re.findall(r"\{\w+\}", en)) == sorted(re.findall(r"\{\w+\}", loc)), (lang, en)


def test_the_language_switch_is_on_the_login_page_and_the_dashboard():
    for page in ("login.html", "index.html"):
        html = (ROOT / "static" / page).read_text(encoding="utf-8")
        assert "i18n.js" in html and "/static/i18n/te.js" in html and "/static/i18n/hi.js" in html, page
    assert "setLang" in (ROOT / "static" / "access.js").read_text(encoding="utf-8")


def test_the_dictionaries_load_as_scripts():
    node = subprocess.run(["node", "--version"], capture_output=True, text=True) if True else None
    if node is None or node.returncode != 0:
        return
    for lang in ("te", "hi"):
        code = f"global.window={{}};require({json.dumps(str(ROOT / 'static' / 'i18n' / (lang + '.js')))});console.log(Object.keys(window.WW_I18N.{lang}).length)"
        r = subprocess.run(["node", "-e", code], capture_output=True, text=True)
        assert r.returncode == 0 and int(r.stdout) > 400, r.stderr
