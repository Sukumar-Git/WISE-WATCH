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


# ------------------------------------------------------------------ roles: admin and viewer
@pytest.fixture
def duo(tmp_path):
    return Auth(username="admin", password="s3cret-pass", viewer_username="guard", viewer_password="look-only",
                key_path=tmp_path / "session.key")


@pytest.fixture
def duo_gate(duo):
    return LoginGate(inner_app, lambda: duo, ROOT / "static" / "login.html",
                     live_camera=lambda cam_id: cam_id in ("cam1", "cam2"))


def cookie_for(gate, user, pw):
    status, h, _ = login(gate, user=user, pw=pw)
    assert status == 200
    return cookie_of(h)


VIEWER_OK = ["/", "/api/me", "/api/live", "/api/live/feed", "/api/cameras/cam1/stream",
             "/snapshots/cam1/a.jpg", "/snapshots/cam2/sub/a.jpg", "/static/style.css"]
VIEWER_NO = ["/api/status", "/api/overview", "/api/events", "/api/events/1", "/api/search", "/api/unusual",
             "/api/watches", "/api/alerts", "/api/report/latest", "/api/follow/1", "/api/people", "/api/videos",
             "/api/p2/ask", "/api/p2/metrics", "/api/r1/index", "/api/r1/samples/main_gate.mp4",
             "/media/cam1", "/api/parse", "/api/cameras", "/api/cameras/cam1", "/api/cameras//stream",
             "/api/cameras/cam1/stream/x", "/api/cameras/cam1/frame.jpg", "/snapshots/sample/cam1/a.jpg", "/snapshots/up1/a.jpg",
             "/snapshots/", "/snapshots/cam1", "/snapshots/cam1/", "/snapshots//cam1/a.jpg", "/snapshots/nope/a.jpg", "/api/cameras/cam1/other", "/api/live/feed/x", "/index.html", "//api/live"]
VIEWER_WRITES = [("POST", "/api/watches"), ("PATCH", "/api/watches/1"), ("DELETE", "/api/watches/1"),
                 ("POST", "/api/videos"), ("DELETE", "/api/videos/up1"), ("POST", "/api/demo/rebuild"),
                 ("DELETE", "/api/demo"), ("POST", "/api/report/run"), ("POST", "/api/alerts/test"),
                 ("POST", "/api/look-closer"), ("PUT", "/api/r1/index/k"), ("POST", "/api/p2/speed"),
                 ("POST", "/api/p2/accuracy/run"), ("POST", "/api/p2/clip/start"),
                 ("POST", "/api/live"), ("DELETE", "/api/cameras/cam1/stream")]


def test_viewer_login_is_off_without_a_password(auth):
    assert not auth.viewer_enabled
    assert auth.authenticate("viewer", "") is None
    assert auth.authenticate("admin", "s3cret-pass") == ("admin", "admin")


def test_viewer_name_cannot_take_over_the_admin_name(tmp_path):
    clash = Auth(username="admin", password="a-pass", viewer_username="ADMIN", viewer_password="v-pass",
                 key_path=tmp_path / "k")
    assert clash.viewer_clash and not clash.viewer_enabled
    assert clash.authenticate("admin", "v-pass") is None


def test_each_login_gets_its_own_role(duo_gate, duo):
    assert duo.authenticate("admin", "s3cret-pass") == ("admin", "admin")
    assert duo.authenticate("GUARD", "look-only") == ("guard", "viewer")
    assert duo.authenticate("guard", "s3cret-pass") is None       # the admin password does not open the viewer
    assert duo.authenticate("admin", "look-only") is None         # and the viewer password does not open admin
    status, h, body = login(duo_gate, user="guard", pw="look-only")
    assert status == 200 and json.loads(body)["role"] == "viewer" and json.loads(body)["next"] == "/"
    me = json.loads(call(duo_gate, "/api/me", headers={"cookie": cookie_of(h)})[2])
    assert me["user"] == "guard" and me["role"] == "viewer" and me["default_password"] is False
    me = json.loads(call(duo_gate, "/api/me", headers={"cookie": cookie_for(duo_gate, "admin", "s3cret-pass")})[2])
    assert me["role"] == "admin"


def test_admin_reaches_everything(duo_gate):
    c = cookie_for(duo_gate, "admin", "s3cret-pass")
    for path in VIEWER_OK + VIEWER_NO + ["/api/status", "/api/watches"]:
        if path in ("/", "/api/me") or path.endswith(("/", "/cam1", "/cam1/stream/x", "/stream/x")) or "//" in path:
            continue
        assert call(duo_gate, path, headers={"cookie": c})[0] == 200, path
    for method, path in VIEWER_WRITES:
        assert call(duo_gate, path, method, b"{}", {"cookie": c})[0] == 200, (method, path)
    assert call(duo_gate, "/", headers={"cookie": c})[2] == b"inside"     # the full dashboard


def test_viewer_gets_only_the_live_views(duo_gate):
    c = cookie_for(duo_gate, "guard", "look-only")
    for path in VIEWER_OK:
        if path in ("/", "/api/me"):
            continue
        assert call(duo_gate, path, headers={"cookie": c})[0] == 200, path
    # "/" is the small viewer page, not the dashboard
    status, h, body = call(duo_gate, "/", headers={"cookie": c, "accept": "text/html"})
    assert status == 200 and b"viewer.js" in body and b"inside" != body
    assert b"app.js" not in body
    for path in VIEWER_NO:
        status, _, body = call(duo_gate, path, headers={"cookie": c})
        assert status == 403, path
        assert b"watch the live cameras" in body
    for method, path in VIEWER_WRITES:
        assert call(duo_gate, path, method, b"{}", {"cookie": c, "content-type": "application/json"})[0] == 403, (method, path)


def test_viewer_websocket_is_allowed_and_sees_its_role(duo_gate):
    c = cookie_for(duo_gate, "guard", "look-only")
    assert call(duo_gate, "/ws", kind="websocket", headers={"cookie": c}) == {"type": "websocket.accept"}
    assert call(duo_gate, "/ws", kind="websocket") == {"type": "websocket.close", "code": 1008}


def test_viewer_cannot_use_a_cookie_to_become_admin(duo_gate, duo):
    c = cookie_for(duo_gate, "guard", "look-only")
    body, sig = c.split("=", 1)[1].split(".")
    import base64
    forged = base64.urlsafe_b64encode(json.dumps({"u": "admin", "exp": int(time.time()) + 999}).encode()).decode().rstrip("=")
    assert call(duo_gate, "/api/status", headers={"cookie": f"{COOKIE}={forged}.{sig}"})[0] == 401   # signature fails
    # a real cookie for the viewer name can never be read as admin: the role comes from the user table
    assert duo.read_session(c.split("=", 1)[1]) == ("guard", "viewer")


def test_role_changes_in_env_apply_to_old_cookies(tmp_path):
    a = Auth(username="admin", password="a", viewer_username="guard", viewer_password="v", secret=b"k" * 32)
    token, _ = a.make_token(user="guard")
    assert a.read_session(token) == ("guard", "viewer")
    b = Auth(username="admin", password="a", secret=b"k" * 32)      # the viewer login was removed from .env
    assert b.read_session(token) is None
    c = Auth(username="guard", password="a", secret=b"k" * 32)      # or the name became the admin: NOT promoted
    assert c.read_session(token) is None


def test_changing_a_password_ends_old_logins(tmp_path):
    kw = dict(username="admin", viewer_username="guard", secret=b"k" * 32)
    old = Auth(password="a-pass", viewer_password="v-pass", **kw)
    admin_cookie, viewer_cookie = old.make_token()[0], old.make_token(user="guard")[0]
    assert old.read_session(admin_cookie) and old.read_session(viewer_cookie)
    same = Auth(password="a-pass", viewer_password="v-pass", **kw)       # a restart with the same .env keeps logins
    assert same.read_session(admin_cookie) and same.read_session(viewer_cookie)
    new_viewer = Auth(password="a-pass", viewer_password="other", **kw)
    assert new_viewer.read_session(viewer_cookie) is None and new_viewer.read_session(admin_cookie)
    new_admin = Auth(password="changed", viewer_password="v-pass", **kw)
    assert new_admin.read_session(admin_cookie) is None and new_admin.read_session(viewer_cookie)


def test_signature_cache_is_bounded_and_respects_expiry(auth):
    from app.auth import TOKEN_CACHE
    tokens = []
    for i in range(TOKEN_CACHE + 50):
        auth.hours = 1 + i / 100000
        tokens.append(auth.make_token()[0])
    for t in tokens:
        assert auth.read_session(t) == ("admin", "admin")
    assert len(auth._seen) <= TOKEN_CACHE
    short = Auth(username="admin", password="x", secret=b"s" * 32)
    short.hours = 1 / 3600 * 1.5
    t, _ = short.make_token()
    assert short.read_session(t)
    short._seen[t] = ("admin", int(time.time()) - 5, "admin", short.users["admin"].fp)                 # a remembered cookie that has since run out
    assert short.read_session(t) is None and t not in short._seen


def test_viewer_may_is_a_plain_allow_list(duo_gate):
    may = duo_gate.viewer_may
    assert may("GET", "/api/cameras/cam-1/stream") and may("HEAD", "/api/live") and may("GET", "/snapshots/cam1/x.jpg")
    assert not may("POST", "/api/live") and not may("GET", "/api/cameras/cam1/stream/") and not may("GET", "/api/cameras/")
    assert not may("OPTIONS", "/api/live") and not may("GET", "/snapshots/sample/cam1/x.jpg")
    assert not LoginGate(inner_app, lambda: None, ROOT / "static" / "login.html").viewer_may("GET", "/snapshots/cam1/x.jpg")


def test_viewer_websocket_to_other_paths_is_closed(duo_gate):
    c = cookie_for(duo_gate, "guard", "look-only")
    assert call(duo_gate, "/api/cameras/x/stream", kind="websocket", headers={"cookie": c}) == {"type": "websocket.close", "code": 1008}


def test_viewer_login_next_is_always_the_viewer_page(duo_gate):
    body = b"username=guard&password=look-only&next=%2F%23watch"
    status, h, _ = call(duo_gate, "/login", "POST", body, {"content-type": "application/x-www-form-urlencoded"})
    assert status == 303 and h["location"] == ["/"]
    c = cookie_of(h)
    assert call(duo_gate, "/login", headers={"cookie": c}, query=b"next=%2Fapi%2Fstatus")[1]["location"] == ["/"]
