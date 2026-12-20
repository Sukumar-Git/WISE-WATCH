"""Runs the browser-side logic tests (tests/js, Node's own test runner) as part of `pytest`,
and checks their coverage too: at least 60% of every file of the browser logic."""
import re
import shutil
import subprocess

import pytest

from app.config import ROOT

LOGIC = ["search.js", "tracker.js", "yolo.js", "zonewatch.js", "evidence.js"]


def node_version() -> tuple[int, int]:
    if not shutil.which("node"):
        return (0, 0)
    out = subprocess.run(["node", "--version"], capture_output=True, text=True).stdout
    m = re.match(r"v(\d+)\.(\d+)", out)
    return (int(m[1]), int(m[2])) if m else (0, 0)


@pytest.mark.skipif(node_version() < (22, 7), reason="needs Node.js 22.7 or newer")
def test_browser_logic():
    files = sorted(str(f.relative_to(ROOT)) for f in (ROOT / "tests" / "js").glob("*.test.mjs"))
    r = subprocess.run(["node", "--test", "--experimental-test-coverage", "--test-reporter=tap", *files],
                       cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    covered = {m[1]: float(m[2]) for m in re.finditer(r"#\s+([\w.-]+\.js)\s*\|\s*([\d.]+)", r.stdout)}
    print("Browser logic, % of lines covered:", covered)
    for name in LOGIC:
        assert covered.get(name, 0) >= 60, f"{name}: {covered.get(name)}% of lines covered\n{r.stdout[-3000:]}"
