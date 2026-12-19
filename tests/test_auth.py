"""Login tests. Fast: no model, no camera, no extra packages (they talk to the login gate directly)."""
import asyncio
import json
import time
from pathlib import Path

import pytest

from app.auth import COOKIE, Auth, LoginGate, safe_next

ROOT = Path(__file__).resolve().parent.parent


async def inner_app(scope, receive, send):
    """Stands in for the dashboard: answers 200 'inside' to anything that gets through."""
    if scope["type"] == "websocket":
        await receive()
        await send({"type": "websocket.accept"})
        return
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"inside"})


def call(gate, path, method="GET", body=b"", headers=None, kind="http", client="1.2.3.4", query=b""):
    hdrs = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {"type": kind, "path": path, "method": method, "headers": hdrs, "query_string": query,
             "client": (client, 5000)}
    inbox = [{"type": "websocket.connect"}] if kind == "websocket" else [{"type": "http.request", "body": body, "more_body": False}]
    sent = []

    async def receive():
        return inbox.pop(0) if inbox else {"type": "http.disconnect"}

    async def send(msg):
        sent.append(msg)

    asyncio.run(gate(scope, receive, send))
    if kind == "websocket":
        return sent[0]
    start = sent[0]
    h = {}
    for k, v in start["headers"]:
        h.setdefault(k.decode(), []).append(v.decode())
    body = b"".join(m.get("body", b"") for m in sent[1:])
    return start["status"], h, body


@pytest.fixture
def auth(tmp_path):
    return Auth(username="admin", password="s3cret-pass", key_path=tmp_path / "session.key")


@pytest.fixture
def gate(auth):
    return LoginGate(inner_app, lambda: auth, ROOT / "static" / "login.html")


def login(gate, user="admin", pw="s3cret-pass", remember=False, client="1.2.3.4"):
    body = json.dumps({"username": user, "password": pw, "remember": remember}).encode()
    return call(gate, "/login", "POST", body, {"content-type": "application/json"}, client=client)


def cookie_of(headers):
    for c in headers.get("set-cookie", []):
        if c.startswith(COOKIE + "=") and "Max-Age=0" not in c:
            return c.split(";")[0]
    return None


def test_dashboard_sends_you_to_the_login_page(gate):
    status, h, _ = call(gate, "/", headers={"accept": "text/html"})
    assert status == 303 and h["location"] == ["/login"]
    status, h, _ = call(gate, "/snapshots/a.jpg", headers={"accept": "text/html"})
    assert status == 303 and h["location"][0].startswith("/login?next=%2Fsnapshots%2Fa.jpg")


def test_api_pictures_and_videos_are_locked(gate):
    for path in ("/api/status", "/api/events", "/media/cam1", "/snapshots/sample/cam1/x.jpg", "/api/cameras/cam1/stream"):
        status, _, body = call(gate, path, headers={"accept": "image/*"})
        assert status == 401, path
        assert b"sign in" in body
    status, _, _ = call(gate, "/api/watches", "POST", b"{}", {"content-type": "application/json"})
    assert status == 401


def test_websocket_is_locked(gate):
    assert call(gate, "/ws", kind="websocket") == {"type": "websocket.close", "code": 1008}


def test_login_page_and_static_files_stay_open(gate):
    status, h, body = call(gate, "/login")
    assert status == 200 and b"<form" in body and "text/html" in h["content-type"][0]
    assert call(gate, "/static/style.css")[0] == 200


def test_wrong_password_is_refused(gate):
    status, h, body = login(gate, pw="nope")
    assert status == 401 and not cookie_of(h)
    assert b"not right" in body
    status, h, _ = login(gate, user="someone", pw="s3cret-pass")
    assert status == 401


def test_good_login_opens_everything(gate):
    status, h, body = login(gate)
    assert status == 200 and json.loads(body)["ok"] is True
    c = cookie_of(h)
    assert c and "HttpOnly" in h["set-cookie"][0] and "SameSite=Lax" in h["set-cookie"][0]
    assert call(gate, "/api/status", headers={"cookie": c})[0] == 200
    assert call(gate, "/", headers={"cookie": c, "accept": "text/html"})[2] == b"inside"
    assert call(gate, "/ws", kind="websocket", headers={"cookie": c}) == {"type": "websocket.accept"}
    me = call(gate, "/api/me", headers={"cookie": c})
    assert me[0] == 200 and json.loads(me[2])["user"] == "admin"
    # already signed in: the login page sends you on
    assert call(gate, "/login", headers={"cookie": c})[0] == 303


def test_username_ignores_capitals_and_password_does_not(gate):
    assert login(gate, user="ADMIN")[0] == 200
    assert login(gate, pw="S3CRET-PASS")[0] == 401


def test_plain_form_login_redirects_back(gate):
    body = b"username=admin&password=s3cret-pass&next=%2F%23watch"
    status, h, _ = call(gate, "/login", "POST", body, {"content-type": "application/x-www-form-urlencoded"})
    assert status == 303 and h["location"] == ["/#watch"] and cookie_of(h)
    body = b"username=admin&password=bad"
    status, h, _ = call(gate, "/login", "POST", body, {"content-type": "application/x-www-form-urlencoded"})
    assert status == 303 and h["location"][0].startswith("/login?error=1")


def test_forged_or_old_cookies_fail(gate, auth):
    _, h, _ = login(gate)
    c = cookie_of(h)
    body, sig = c.split("=", 1)[1].split(".")
    assert call(gate, "/api/status", headers={"cookie": f"{COOKIE}={body}.{sig[:-2]}xx"})[0] == 401
    assert call(gate, "/api/status", headers={"cookie": f"{COOKIE}=garbage"})[0] == 401
    other = Auth(username="admin", password="s3cret-pass", secret=b"another-key" * 4)
    forged, _ = other.make_token()
    assert call(gate, "/api/status", headers={"cookie": f"{COOKIE}={forged}"})[0] == 401
    auth.hours = -1  # a login that ran out
    old, _ = auth.make_token()
    assert call(gate, "/api/status", headers={"cookie": f"{COOKIE}={old}"})[0] == 401


def test_remember_me_sets_a_lasting_cookie(gate):
    _, h, _ = login(gate, remember=True)
    assert "Max-Age=2592000" in h["set-cookie"][0]
    _, h, _ = login(gate)
    assert "Max-Age" not in h["set-cookie"][0]


def test_logout_clears_the_cookie(gate):
    status, h, _ = call(gate, "/logout")
    assert status == 303 and h["location"] == ["/login?out=1"]
    assert any("Max-Age=0" in c for c in h["set-cookie"])


def test_five_wrong_tries_pause_that_computer(gate):
    for _ in range(5):
        assert login(gate, pw="bad", client="9.9.9.9")[0] == 401
    status, _, body = login(gate, client="9.9.9.9")
    assert status == 429 and b"Wait" in body
    assert login(gate, client="8.8.8.8")[0] == 200  # another computer is not paused


def test_next_only_goes_to_this_dashboard():
    assert safe_next("/#search") == "/#search"
    assert safe_next("https://evil.example") == "/"
    assert safe_next("//evil.example") == "/"
    assert safe_next("/\\evil") == "/"
    assert safe_next("/login") == "/"


def test_login_can_be_switched_off(tmp_path):
    class S:
        db_path = tmp_path / "x.db"

        def get(self, *keys, default=None):
            return False if keys == ("app", "login") else default

        def secret(self, name):
            return ""

    off = Auth(S())
    g = LoginGate(inner_app, lambda: off, ROOT / "static" / "login.html")
    assert call(g, "/api/status")[0] == 200


def test_secret_key_is_kept_between_starts(tmp_path):
    a = Auth(username="a", password="b", key_path=tmp_path / "k")
    token, _ = a.make_token()
    b = Auth(username="a", password="b", key_path=tmp_path / "k")
    assert b.read_token(token) == "a"
    assert a.read_token(token) == "a" and (tmp_path / "k").read_text()
    assert time.time()  # keeps flake8 quiet about time
