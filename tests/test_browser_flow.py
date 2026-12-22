"""The main user flow in a real browser, against the real server, model and sample videos.

Sign in -> see the cameras -> search in words -> open a sighting -> index 3 recordings in the browser and
find "person in zone > 10 s" -> reopen the page and reuse the saved index -> raise a live zone alert ->
export the PDF report -> sign out.

It uses an installed Chrome or Edge, or Playwright's Chromium (python -m playwright install chromium).
The server runs on its own port with its own database, so a WiseWatch that is already open is not touched.
"""
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

import pytest
import yaml

from app.config import ROOT

pw = pytest.importorskip("playwright.sync_api")
USER, PASSWORD = "e2e-admin", "e2e-only-password"


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("browser")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    cfg["storage"] = {"database": str(tmp / "e2e.db"), "snapshots": str(tmp / "snapshots")}
    cfg["model"]["weights"] = "small"
    cfg["features"] = {"number_plates": False, "wider_object_list": False}
    shutil.copytree(ROOT / "data" / "snapshots" / "sample", tmp / "snapshots" / "sample")
    (tmp / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    (tmp / ".env").write_text(f"WISEWATCH_USERNAME={USER}\nWISEWATCH_PASSWORD={PASSWORD}\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("WISEWATCH_")}
    env |= {"WISEWATCH_CONFIG": str(tmp / "config.yaml"), "WISEWATCH_ENV": str(tmp / ".env"), "WISEWATCH_PORT": str(port),
            "WISEWATCH_NO_BROWSER": "1", "WISEWATCH_NO_CLIP": "1", "PYTHONUTF8": "1"}
    with (tmp / "server.log").open("w", encoding="utf-8") as log:
        proc = subprocess.Popen([sys.executable, "-m", "app"], cwd=ROOT, env=env, stdout=log, stderr=log)
        url = f"http://127.0.0.1:{port}"
        try:
            for _ in range(180):
                if proc.poll() is not None:
                    break
                try:
                    urllib.request.urlopen(url + "/login", timeout=2)
                    break
                except OSError:
                    time.sleep(0.5)
            else:
                proc.kill()
            assert proc.poll() is None, "The server did not start:\n" + (tmp / "server.log").read_text(encoding="utf-8")
            yield url
        finally:
            proc.terminate()
            proc.wait(timeout=20)


@pytest.fixture(scope="module")
def page(base):
    from scripts.perf import launch_browser
    with pw.sync_playwright() as p:
        try:
            browser = launch_browser(p)
        except RuntimeError as exc:
            pytest.skip(str(exc))
        pg = browser.new_context(base_url=base, accept_downloads=True, viewport={"width": 1366, "height": 900}).new_page()
        pg.set_default_timeout(60_000)
        yield pg
        browser.close()


def sign_in(page, password):
    page.fill("#username", USER)
    page.fill("#password", password)
    page.click("#signIn")


def test_main_user_flow(page, tmp_path):
    expect = pw.expect
    expect.set_options(timeout=60_000)   # a busy laptop can be slow to answer
    errors, uploads = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: uploads.append(r.url) if r.method != "GET"
            and re.match(r"(video|audio)/|multipart/", r.headers.get("content-type", "")) else None)

    # 1. nothing opens without a login, and a wrong password is refused
    page.goto("/")
    expect(page).to_have_url(re.compile(r"/login"))
    sign_in(page, "wrong")
    expect(page.get_by_text("not right")).to_be_visible()
    sign_in(page, PASSWORD)

    # a first visit starts the tour: at most 5 steps, and then it stays away
    tour, steps = page.locator(".tour"), 0
    expect(tour).to_be_visible()
    while tour.count() and steps < 6:
        page.locator(".tour-actions button").last.click()
        steps += 1
    assert 1 <= steps <= 5 and tour.count() == 0

    # 2. the dashboard, with both cameras
    expect(page.locator("#tab-overview")).to_be_visible()
    page.click("#tab-overview")          # the tour leaves you on the view it showed last
    expect(page.locator("#panel-overview").get_by_text("Courtyard Camera").first).to_be_visible()

    # 3. search in plain words and open the first sighting
    page.click("#tab-search")
    page.fill("#q", "person in the walkway")
    page.press("#q", "Enter")
    expect(page.locator("#resTitle")).to_contain_text("person in the walkway")
    first = page.locator("#results > *:not(.skeleton)").first
    expect(first).to_be_visible()
    first.click()
    expect(page.locator("#evTitle")).to_be_visible()
    page.click("#evClose")

    # 4. index three recordings in the browser, then "person in zone > 10 s"
    page.click("#tab-timeline")
    page.select_option("#r1Fps", "1")
    page.click("#r1Samples")
    expect(page.locator("#r1Recs .r1-tag", has_text=re.compile("^Indexed$"))).to_have_count(3, timeout=180_000)
    page.click("#r1Preset")
    expect(page.locator("#r1Results li").first).to_be_visible()
    recordings = {t.strip() for t in page.locator("#r1Results li").all_inner_texts()}
    assert any("courtyard.mp4" in t for t in recordings)

    # a result jumps to its moment, and the clip around it (10 s each side) is saved as a real file
    page.locator("#r1Results li").first.click()
    expect(page.locator("#r1Results li").first).to_have_class(re.compile("sel"))
    with page.expect_download(timeout=90_000) as d:
        page.locator("#r1Results li button").first.click()
    clip = tmp_path / "clip"
    d.value.save_as(clip)
    assert re.search(r"\.(mp4|webm)$", d.value.suggested_filename) and clip.stat().st_size > 20_000

    # 5. a second visit reuses the saved index (IndexedDB): nothing is indexed again
    page.reload()
    page.click("#tab-timeline")
    expect(page.locator("#r1Recs .r1-tag", has_text="Loaded saved index")).to_have_count(3)

    # 6. a live zone alert, with a hashed clip
    page.click("#tab-alerts")
    page.click("#r3Demo")
    expect(page.locator(".r3-alert").first).to_be_visible(timeout=90_000)
    expect(page.locator("#r3Alerts").get_by_text("SHA-256").first).to_be_visible(timeout=60_000)
    page.click("#r3Start")   # the button says Stop while it runs

    # 7. the incident report
    with page.expect_download(timeout=90_000) as d:
        page.click("#r3Report")
    pdf = tmp_path / "report.pdf"
    d.value.save_as(pdf)
    assert d.value.suggested_filename.endswith(".pdf")
    assert pdf.read_bytes().startswith(b"%PDF-") and pdf.stat().st_size > 20_000

    # 8. no video ever left the page, and the page had no script errors
    expect(page.locator("#r3Net")).to_contain_text("0 bytes of video uploaded")
    assert uploads == []
    assert errors == []

    # 9. signed out means locked again
    page.goto("/logout")
    page.goto("/")
    expect(page).to_have_url(re.compile(r"/login"))


def test_pressing_stop_while_a_picture_is_being_checked(base, page):
    """Alerts & reports: Stop during a check used to raise an alert with no camera left to record from."""
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    # the real detector, but it always sees one person standing in the zone, and takes its time to say so
    code = (ROOT / "static" / "r1" / "detector.js").read_text(encoding="utf-8")
    assert code.count("export async function detect(") == 1
    code = code.replace("export async function detect(", """export async function detect() {
  window.checks = (window.checks || 0) + 1;
  await new Promise(r => setTimeout(r, 400));
  return [{ x: 0.7, y: 0.4, w: 0.05, h: 0.15, cls: 0, conf: 0.9 }];
}
async function detectForReal(""")
    page.route("**/static/r1/detector.js", lambda r: r.fulfill(content_type="text/javascript", body=code))
    if os.environ.get("WISEWATCH_TEST_R3"):       # to check that this test really fails with another r3.js
        page.route("**/static/r3.js", lambda r: r.fulfill(content_type="text/javascript", path=os.environ["WISEWATCH_TEST_R3"]))
    page.goto(base)
    sign_in(page, PASSWORD)
    pw.expect(page.locator("#tab-alerts")).to_be_visible()
    page.wait_for_timeout(1500)                   # the first-visit tour, unless another test already closed it
    while page.locator(".tour").count():
        page.locator(".tour-actions button").last.click()
    page.click("#tab-alerts")
    errors.clear()
    for stop_in in range(4):
        before = page.evaluate("window.checks || 0")
        page.click("#r3Demo")
        # the tracker needs a few checks before it is sure, so stop inside the 1st, 2nd, 3rd and 4th
        page.wait_for_function("n => (window.checks || 0) > n", arg=before + stop_in, timeout=60_000)
        page.click("#r3Start")
        page.wait_for_timeout(700)
        pw.expect(page.locator("#r3Start")).to_have_text("Start")
    assert errors == []
