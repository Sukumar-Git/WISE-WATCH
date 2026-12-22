"""Attacks that must fail: each test here does what an attacker would do, and checks that it is refused."""
import json
import logging
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main, notify
from app.auth import ADMIN, OPERATOR, SUPERVISOR, Auth, LoginGate, safe_next
from app.config import ROOT, load_settings
from app.db import Database
from app.query import QueryParser
from app.watch import LiveWatch
from tests.test_auth import auth, call, cookie_of, gate, inner_app, login  # noqa: F401  (fixtures)

JSON = {"content-type": "application/json"}


@pytest.fixture
def site(tmp_path, monkeypatch):
    """The real app with its real gate and guards, an empty database and no cameras. site(role) is a signed-in browser."""
    old = dict(main.S.__dict__)
    main.S.__init__()
    s = main.S.settings = load_settings(env_path=tmp_path / "none.env")
    s.raw["storage"] = {"database": str(tmp_path / "t.db"), "snapshots": str(tmp_path / "snaps")}
    s.cameras.clear()
    main.S.db = Database(s.db_path)
    main.S.parser = QueryParser(["person", "car"], [], [], {})
    main.S.notifier = notify.Notifier(s)
    main.S.watch = LiveWatch(s, main.S.db, main.S.parser, main.S.notifier)
    main.S.auth = Auth(username="boss", password="boss-pass", supervisor_password="super-pass",
                       operator_password="guard-pass", secret=b"k" * 40, key_path=tmp_path / "session.key")
    monkeypatch.setattr(main, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(main.phase2, "METRICS_FILE", tmp_path / "metrics.json")
    main.LIMITER.hits.clear()

    def browser(role=None):
        c = TestClient(main.app)     # no `with`: nothing is started
        if role:
            name, pw = {ADMIN: ("boss", "boss-pass"), SUPERVISOR: ("supervisor", "super-pass"),
                        OPERATOR: ("operator", "guard-pass")}[role]
            assert c.post("/login", json={"username": name, "password": pw}).status_code == 200
        return c
    yield browser
    main.S.db.close()
    main.S.__dict__.clear()
    main.S.__dict__.update(old)
    main.LIMITER.hits.clear()


# --- signing in and out -----------------------------------------------------------------------------------
@pytest.mark.parametrize("bad", ["/\t/evil.example", "/\n/evil.example", "/ /evil.example", "\t//evil.example", "/x\x00"])
def test_the_login_page_never_sends_you_to_another_website(bad):
    assert safe_next(bad) == "/"      # browsers drop tabs and newlines: "/<tab>/evil" is "//evil"


def test_a_copied_cookie_is_dead_after_sign_out_even_after_a_restart(tmp_path):
    def start():
        a = Auth(username="admin", password="s3cret-pass", key_path=tmp_path / "session.key")
        return LoginGate(inner_app, lambda: a, ROOT / "static" / "login.html")
    g = start()
    stolen, other = cookie_of(login(g)[1]), cookie_of(login(g)[1])
    assert stolen != other and call(g, "/api/status", headers={"cookie": stolen})[0] == 200
    call(g, "/logout", headers={"cookie": stolen})
    assert call(g, "/api/status", headers={"cookie": stolen})[0] == 401
    assert call(start(), "/api/status", headers={"cookie": stolen})[0] == 401
    assert call(g, "/api/status", headers={"cookie": other})[0] == 200       # another device stays signed in


def test_guessing_one_account_from_many_addresses_is_stopped(auth, gate):
    codes = [login(gate, pw=f"no{i}", client=f"10.0.0.{i}")[0] for i in range(40)]
    assert codes.count(401) == 20 and codes[-1] == 429


def test_the_list_of_failed_sign_ins_cannot_grow_forever(auth):
    for i in range(12_000):
        auth.failed(f"addr{i}")
    assert len(auth.failures) <= 10_000


def test_new_password_hashes_are_slow_enough(monkeypatch):
    from app.auth import hash_password
    monkeypatch.delenv("WISEWATCH_PBKDF2_ROUNDS", raising=False)
    assert int(hash_password("x").split(":")[1]) >= 600_000      # OWASP's advice for PBKDF2-SHA256


# --- other websites ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("headers", [
    {"origin": "https://evil.example"}, {"origin": "null"}, {"origin": "http://testserver:9999"},
    {"sec-fetch-site": "cross-site"}, {"sec-fetch-site": "same-site", "origin": "http://testserver:9999"}])
def test_another_website_cannot_press_buttons_or_listen(site, headers):
    admin = site(ADMIN)
    assert admin.post("/api/watches", json={"text": "person"}, headers=headers).status_code == 403
    assert admin.delete("/api/demo", headers=headers).status_code == 403
    assert main.S.db.watches() == []
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect), admin.websocket_connect("/ws", headers=headers) as ws:
        ws.receive_text()


@pytest.mark.parametrize("headers", [
    {}, {"origin": "http://testserver"}, {"origin": "http://testserver", "sec-fetch-site": "same-origin"},
    {"origin": "https://cctv.example", "x-forwarded-host": "cctv.example"}])
def test_our_own_pages_still_work(site, headers):
    assert site(ADMIN).post("/api/watches", json={"text": "person"}, headers=headers).status_code == 200


def test_with_the_login_off_a_strangers_domain_name_is_refused(tmp_path):
    """DNS rebinding: evil.example suddenly points at 127.0.0.1, so the browser thinks our answers are theirs."""
    off = Auth(username="a", password="b", secret=b"k" * 40)
    off.enabled = False
    g = LoginGate(inner_app, lambda: off, ROOT / "static" / "login.html")
    assert call(g, "/api/status", headers={"host": "evil.example:8000"})[0] == 403
    for ours in ("127.0.0.1:8000", "localhost:8000", "[::1]:8000", "192.168.1.20:8000", "my-pc:8000"):
        assert call(g, "/api/status", headers={"host": ours})[0] == 200, ours


def test_login_off_is_not_allowed_on_a_public_address(monkeypatch, tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"app: {{login: false, host: 0.0.0.0, port: 0}}\nstorage: {{database: '{(tmp_path / 'x.db').as_posix()}'}}\n")
    monkeypatch.setattr(main, "load_settings", lambda: load_settings(cfg, tmp_path / "none.env"))
    monkeypatch.delenv("WISEWATCH_ALLOW_DEFAULT_PASSWORD", raising=False)
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("it started without any login"))
    with pytest.raises(SystemExit):
        main.run()


# --- roles ------------------------------------------------------------------------------------------------
def test_the_api_map_is_not_published(site):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert site(ADMIN).get(path).status_code == 404 and site(SUPERVISOR).get(path).status_code == 404


def test_admin_parts_stay_closed_to_everybody_else(site):
    for path in ("/api/audit", "/api/audit.csv", "/api/protection"):
        assert site().get(path).status_code == 401
        assert site(OPERATOR).get(path).status_code == 403 and site(SUPERVISOR).get(path).status_code == 403
        assert site(ADMIN).get(path).status_code == 200
    assert site(OPERATOR).post("/api/report/run").status_code == 403


def test_a_guard_cannot_replace_somebody_elses_saved_index(site):
    body = {"key": "k1", "t": [], "name": "gate"}
    assert site(ADMIN).put("/api/r1/index/k1", json=body).status_code == 200
    assert site(OPERATOR).put("/api/r1/index/k1", json={**body, "name": "forged"}).status_code == 403
    assert site(ADMIN).get("/api/r1/index/k1").json()["name"] == "gate"
    assert site(OPERATOR).put("/api/r1/index/k2", json={**body, "key": "k2"}).status_code == 200
    assert site(OPERATOR).put("/api/r1/index/k2", json={**body, "key": "k2"}).status_code == 200
    assert site(ADMIN).put("/api/r1/index/k2", json={**body, "key": "k2"}).status_code == 200


# --- too much ---------------------------------------------------------------------------------------------
def test_a_huge_request_is_refused_early(site):
    admin, big = site(ADMIN), b'{"text": "' + b"x" * 1_100_000 + b'"}'
    assert admin.post("/api/watches", content=big, headers=JSON).status_code == 413
    assert admin.post("/api/watches", content=(big[i:i + 65536] for i in range(0, len(big), 65536)), headers=JSON).status_code == 413


def test_an_oversized_video_is_refused_before_it_fills_the_disk(site, monkeypatch):
    main.S.settings.raw["uploads"] = {"max_mb": 1}
    main.S.detector = object()
    reached = []

    async def reading(*a):
        reached.append(1)
        return {}
    monkeypatch.setattr(main, "_receive_video", reading)
    r = site(OPERATOR).post("/api/videos", files={"file": ("a.mp4", b"\0\0\0\x18ftypmp42" + b"x" * 3_000_000, "video/mp4")})
    assert r.status_code == 413 and not reached


def test_a_full_disk_is_never_reached(site, monkeypatch):
    import collections
    main.S.detector = object()
    monkeypatch.setattr(main.shutil, "disk_usage", lambda p: collections.namedtuple("U", "total used free")(10, 10, 1000))
    r = site(OPERATOR).post("/api/videos", files={"file": ("a.mp4", b"\0\0\0\x18ftypmp42", "video/mp4")})
    assert r.status_code == 507
    assert site(OPERATOR).put("/api/r1/index/k", json={"key": "k", "t": []}).status_code == 507


def test_saving_indexes_is_rate_limited_too(site):
    main.S.settings.raw["protection"] = {"rate_limit_changes_per_minute": 3}
    guard = site(OPERATOR)
    codes = [guard.put("/api/r1/index/k", json={"key": "k", "t": []}).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]


def test_flooding_the_sign_in_does_not_push_real_entries_out_of_the_log(site):
    c = site()
    for i in range(60):
        c.post("/login", json={"username": f"x{i}", "password": "no"})
    rows = main._protect().audit_rows(1000)
    assert len([r for r in rows if r["kind"] == "rate_limited"]) <= 2


# --- what is typed or uploaded ----------------------------------------------------------------------------
PLAYLIST = b"#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:10,\nfile:///etc/passwd\n#EXT-X-ENDLIST\n"


@pytest.mark.parametrize("fake", [PLAYLIST, b"ffconcat version 1.0\nfile /etc/passwd\n", b"<svg onload=alert(1)>", b""])
def test_only_real_video_files_reach_the_video_reader(site, monkeypatch, fake):
    """A playlist named .mp4 could make the video library open other files or addresses for the attacker."""
    import cv2
    main.S.detector = object()
    monkeypatch.setattr(cv2, "VideoCapture", lambda *a: pytest.fail("the video library opened it"))
    r = site(OPERATOR).post("/api/videos", files={"file": ("a.mp4", fake, "video/mp4")})
    assert r.status_code == 400 and not list((main.UPLOAD_DIR).glob("up*"))


def test_the_audit_spreadsheet_cannot_carry_a_formula(site):
    site().post("/login", json={"username": '=HYPERLINK("http://evil.example")', "password": "x"})
    text = site(ADMIN).get("/api/audit.csv").text
    assert "HYPERLINK" in text and ',"=HYPERLINK' not in text and ",=HYPERLINK" not in text


def test_odd_input_is_a_polite_no_not_a_crash(site):
    c = TestClient(main.app, raise_server_exceptions=False, cookies=site(SUPERVISOR).cookies)
    for body in ({"runs": 5}, {"runs": ["x", None]}, {"runs": [{"backend": "wasm", "note": "y" * 5000, "fps": {"a": 1}}]}):
        r = c.post("/api/p2/speed", json=body)
        assert r.status_code in (200, 400, 422) and len(r.text) < 2000, body
    assert c.get("/api/parse", params={"q": "x" * 5000}).status_code == 422
    assert c.get("/api/events/99999999999999999999999").status_code in (404, 422)


# --- secrets ----------------------------------------------------------------------------------------------
def test_alert_keys_never_reach_the_log_or_the_dashboard(caplog):
    class Keys:
        def secret(self, name):
            return {"CALLMEBOT_PHONE": "+910000000001", "CALLMEBOT_APIKEY": "key-abc123", "TELEGRAM_BOT_TOKEN": "tok-xyz789",
                    "TELEGRAM_CHAT_ID": "55501"}.get(name, "")

    def answer(request):
        return httpx.Response(500, text=f"error for {request.url}")
    caplog.set_level(logging.INFO)
    main.quiet_logs()
    n = notify.Notifier(Keys(), httpx.Client(transport=httpx.MockTransport(answer)))
    shown = repr(n._whatsapp("hi")) + repr(n._telegram("hi", None)) + caplog.text
    for secret in ("key-abc123", "910000000001", "tok-xyz789"):
        assert secret not in shown


def test_the_clip_download_is_checked(tmp_path):
    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"not the real model")
    c = main.phase2.Clip(path=tmp_path / "clip.ts", url=bad.as_uri())
    with pytest.raises(RuntimeError):
        c._download()
    assert not (tmp_path / "clip.ts").exists()


# --- headers ----------------------------------------------------------------------------------------------
def test_private_answers_are_not_kept_by_browsers_or_proxies(site):
    snaps = main.ROOT / "data" / "snapshots" / "sample"
    pic = next(snaps.rglob("*.jpg")).relative_to(snaps.parent).as_posix()
    admin = site(ADMIN)
    assert "no-store" in admin.get("/api/status").headers["cache-control"]
    r = admin.get(f"/snapshots/{pic}")
    assert r.status_code == 200 and "private" in r.headers["cache-control"]


def test_https_is_remembered_and_unused_browser_features_are_off(site):
    h = site().get("/login").headers
    assert "strict-transport-security" not in h and "geolocation=()" in h["permissions-policy"]
    secure = TestClient(main.app, base_url="https://testserver").get("/login").headers
    assert "max-age=" in secure["strict-transport-security"]


def test_a_live_feed_ends_when_its_login_ends(site):
    from starlette.websockets import WebSocketDisconnect
    admin = site(ADMIN)
    with admin.websocket_connect("/ws") as ws:
        time.sleep(0.2)
        q = next(iter(main.S.hub.clients))
        main.S.auth.revoke(admin.cookies["ww_session"])
        ws.portal.call(q.put_nowait, json.dumps({"type": "event", "data": {"secret": 1}}))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
