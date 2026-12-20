"""The login in front of the dashboard.

Your username and password live in the .env file:
    WISEWATCH_USERNAME=admin
    WISEWATCH_PASSWORD=wisewatch
If they are empty, WiseWatch uses those two defaults (change them before you show it to anyone).

Two roles:
- admin  (the login above): can use and change everything.
- viewer (optional second login): can only watch the live cameras and the live sightings list.
    WISEWATCH_VIEWER_USERNAME=viewer      (empty means "viewer")
    WISEWATCH_VIEWER_PASSWORD=...         (empty means there is no viewer login at all)
  The viewer is held to that by the server, not just by hiding buttons: every other page, API call,
  search, video and setting answers "403" for a viewer (see LoginGate.viewer_may).

How it works, in short:
- After a good login the browser gets a signed cookie ("ww_session"). Nobody can fake it
  without the secret key in data/session.key, which WiseWatch makes on the first start.
- Every page, API call, picture, video and the live websocket checks that cookie.
- The login page itself and the files in /static (styles, script, font) stay open.
- Five wrong passwords in a row from one computer pause logins from it for a minute.

Pure Python, no extra packages, works offline.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Callable, NamedTuple
from urllib.parse import parse_qs, quote

COOKIE = "ww_session"
DEFAULT_USER = "admin"
DEFAULT_PASSWORD = "wisewatch"
ADMIN = "admin"
VIEWER = "viewer"
DEFAULT_VIEWER = "viewer"
TOKEN_CACHE = 512      # signed cookies remembered after their signature was checked (bounded)
MAX_TRIES = 5          # wrong passwords in a row before a pause
PAUSE_SECONDS = 60     # how long the pause lasts


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class User(NamedTuple):
    name: str        # as typed in .env
    pw: bytes        # sha256 of the password: compared at a fixed length, so its length never leaks
    role: str
    fp: str = ""     # fingerprint of the password, put in the cookie so a password change ends old logins


class Auth:
    """Checks passwords and makes and reads the signed session cookie."""

    def __init__(self, settings=None, username: str | None = None, password: str | None = None,
                 secret: bytes | None = None, key_path: Path | None = None,
                 viewer_username: str | None = None, viewer_password: str | None = None):
        get = settings.get if settings is not None else (lambda *k, default=None: default)
        sec = settings.secret if settings is not None else (lambda name: os.environ.get(name, ""))
        self.enabled = bool(get("app", "login", default=True))
        self.username = username or sec("WISEWATCH_USERNAME") or DEFAULT_USER
        self.password = password or sec("WISEWATCH_PASSWORD") or DEFAULT_PASSWORD
        # lower-case name -> User. At most two entries, so every lookup is O(1). A cookie names its user, role
        # and password fingerprint, and all three must still match this table: changing .env ends old logins.
        users = {self.username.lower(): (self.username, self.password, ADMIN)}
        viewer_pw = viewer_password or sec("WISEWATCH_VIEWER_PASSWORD")
        viewer_name = viewer_username or sec("WISEWATCH_VIEWER_USERNAME") or DEFAULT_VIEWER
        self.viewer_clash = False
        if viewer_pw:
            if viewer_name.lower() == self.username.lower():
                self.viewer_clash = True   # the admin name wins; the viewer login stays off
            else:
                users[viewer_name.lower()] = (viewer_name, viewer_pw, VIEWER)
        self.hours = float(get("app", "session_hours", default=12) or 12)
        self.remember_days = float(get("app", "remember_days", default=30) or 30)
        self.secret = secret or self._load_secret(sec("WISEWATCH_SECRET"), key_path, settings)
        self.users: dict[str, User] = {
            key: User(name, hashlib.sha256(pw.encode()).digest(), role, self._fingerprint(pw))
            for key, (name, pw, role) in users.items()}
        self.failures: dict[str, list[float]] = {}
        self._seen: dict[str, tuple[str, int, str, str]] = {}   # token -> (user, expiry, role, fp) once its signature checked out

    def _fingerprint(self, password: str) -> str:
        return _b64(hmac.new(self.secret, b"pw:" + password.encode(), hashlib.sha256).digest())[:12]

    @property
    def viewer_enabled(self) -> bool:
        return any(u.role == VIEWER for u in self.users.values())

    @property
    def viewer_name(self) -> str | None:
        return next((u.name for u in self.users.values() if u.role == VIEWER), None)

    @property
    def default_password(self) -> bool:
        return self.password == DEFAULT_PASSWORD

    # ---------------------------------------------------------------- secret key
    @staticmethod
    def _load_secret(from_env: str, key_path: Path | None, settings) -> bytes:
        if from_env:
            return from_env.encode()
        if key_path is None:
            base = settings.db_path.parent if settings is not None else Path("data")
            key_path = base / "session.key"
        try:
            if key_path.exists():
                key = key_path.read_text(encoding="utf-8").strip()
                if len(key) >= 32:
                    return key.encode()
            key_path.parent.mkdir(parents=True, exist_ok=True)
            key = secrets.token_urlsafe(48)
            key_path.write_text(key, encoding="utf-8")
            return key.encode()
        except OSError:
            # a read-only folder: logins still work, they just end when WiseWatch restarts
            return secrets.token_bytes(48)

    # ---------------------------------------------------------------- passwords
    def authenticate(self, username: str, password: str) -> tuple[str, str] | None:
        """(name, role) for a right username and password, else None.
        Every account is compared even after a match, so the time taken does not say which names exist."""
        u = (username or "").strip().lower().encode()
        p = hashlib.sha256((password or "").encode()).digest()
        found = None
        for key, user in self.users.items():
            ok_user = hmac.compare_digest(hashlib.sha256(u).digest(), hashlib.sha256(key.encode()).digest())
            ok_pass = hmac.compare_digest(p, user.pw)
            if ok_user and ok_pass:
                found = (user.name, user.role)
        return found

    def check_password(self, username: str, password: str) -> bool:
        return self.authenticate(username, password) is not None

    def role_of(self, username: str | None) -> str | None:
        rec = self.users.get((username or "").lower())
        return rec.role if rec and rec.name == username else None

    def paused_for(self, who: str) -> int:
        """Seconds left before this computer may try again (0 = it may)."""
        now = time.time()
        tries = [t for t in self.failures.get(who, []) if now - t < PAUSE_SECONDS]
        self.failures[who] = tries
        if len(tries) >= MAX_TRIES:
            return max(1, int(PAUSE_SECONDS - (now - tries[-MAX_TRIES])) + 1)
        return 0

    def failed(self, who: str):
        self.failures.setdefault(who, []).append(time.time())

    def succeeded(self, who: str):
        self.failures.pop(who, None)

    # ---------------------------------------------------------------- the cookie
    def _sign(self, body: str) -> str:
        return _b64(hmac.new(self.secret, body.encode(), hashlib.sha256).digest())

    def make_token(self, remember: bool = False, user: str | None = None) -> tuple[str, int]:
        seconds = int(self.remember_days * 86400 if remember else self.hours * 3600)
        rec = self.users.get((user or self.username).lower())
        body = _b64(json.dumps({"u": rec.name, "r": rec.role, "pv": rec.fp,
                                "exp": int(time.time()) + seconds}).encode())
        return f"{body}.{self._sign(body)}", seconds

    def read_session(self, token: str | None) -> tuple[str, str] | None:
        """(username, role) for a valid, unexpired cookie, or None.
        A cookie is verified once (HMAC + JSON); after that it is one dict lookup until it expires.
        Either way the user, role and password fingerprint must still match the current .env."""
        if not token:
            return None
        hit = self._seen.get(token)
        if hit is None:
            if token.count(".") != 1:
                return None
            body, sig = token.split(".")
            if not hmac.compare_digest(sig, self._sign(body)):
                return None
            try:
                data = json.loads(_unb64(body))
                hit = (str(data["u"]), int(data["exp"]), str(data["r"]), str(data["pv"]))
            except Exception:
                return None
            if hit[1] >= time.time():
                if len(self._seen) >= TOKEN_CACHE:
                    self._seen.pop(next(iter(self._seen)))   # oldest first: the cache never grows
                self._seen[token] = hit
        user, exp, role, fp = hit
        if exp < time.time():
            self._seen.pop(token, None)
            return None
        rec = self.users.get(user.lower())
        if not rec or rec.name != user or rec.role != role or not hmac.compare_digest(rec.fp, fp):
            return None   # renamed, re-roled or given a new password in .env: sign in again
        return user, rec.role

    def read_token(self, token: str | None) -> str | None:
        """The username in a valid, unexpired cookie, or None."""
        session = self.read_session(token)
        return session[0] if session else None


# -------------------------------------------------------------------- the gate (ASGI)
def _cookies(scope) -> dict[str, str]:
    out = {}
    for k, v in scope.get("headers", []):
        if k == b"cookie":
            for part in v.decode("latin-1").split(";"):
                if "=" in part:
                    a, _, b = part.strip().partition("=")
                    out[a] = b
    return out


def _header(scope, name: bytes) -> str:
    for k, v in scope.get("headers", []):
        if k == name:
            return v.decode("latin-1")
    return ""


def safe_next(target: str | None) -> str:
    """Only send people back to a page on this dashboard."""
    t = (target or "/").strip()
    if not t.startswith("/") or t.startswith("//") or "\\" in t or "\n" in t or "\r" in t:
        return "/"
    if t.startswith("/login") or t.startswith("/logout"):
        return "/"
    return t


class LoginGate:
    """Wraps the web app: everything needs a login except the login page and /static files.
    A viewer login is allowed through only to the live cameras and the live sightings list."""

    OPEN_PREFIXES = ("/static/",)
    # What a viewer may fetch (GET/HEAD only). Anything else is refused with 403 before it reaches the app.
    VIEWER_EXACT = frozenset({"/", "/api/me", "/api/live", "/api/live/feed", "/ws", "/favicon.ico"})
    VIEWER_PREFIXES = ("/static/",)                           # styles and script
    # pictures: only /snapshots/<live camera id>/<file>, never sample data or uploaded videos (see live_camera)
    VIEWER_CAMERA_FILES = frozenset({"stream"})  # /api/cameras/<id>/stream and /frame.jpg

    def __init__(self, app, get_auth, login_page: Path, viewer_page: Path | None = None,
                 live_camera: Callable[[str], bool] | None = None, on_event: Callable | None = None):
        self.app = app
        self.on_event = on_event      # (user, role, kind, target, ip, detail): the audit trail hears about sign-ins and refusals
        self.live_camera = live_camera or (lambda cam_id: False)   # no answer given: a viewer gets no snapshots
        self.get_auth = get_auth
        self.login_page = login_page
        self.viewer_page = viewer_page or login_page.with_name("viewer.html")
        self._files: dict[Path, tuple[int, bytes]] = {}

    def viewer_may(self, method: str, path: str) -> bool:
        """O(length of the path): set lookups and one prefix check, never a scan of the routes."""
        if method not in ("GET", "HEAD"):
            return False
        if path in self.VIEWER_EXACT or path.startswith(self.VIEWER_PREFIXES):
            return True
        if path.startswith("/api/cameras/"):
            parts = path.split("/")   # ['', 'api', 'cameras', <id>, <file>]
            return len(parts) == 5 and bool(parts[3]) and parts[4] in self.VIEWER_CAMERA_FILES
        if path.startswith("/snapshots/"):
            parts = path.split("/", 3)   # ['', 'snapshots', <camera id>, <rest>]
            return len(parts) == 4 and bool(parts[3]) and self.live_camera(parts[2])
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        auth: Auth = self.get_auth()
        path = scope.get("path", "/")
        if auth.enabled:
            session = auth.read_session(_cookies(scope).get(COOKIE))
        else:
            session = ("guest", ADMIN)
        user, role = session if session else (None, None)
        scope["ww_user"], scope["ww_role"] = user, role   # the app reads these (e.g. the websocket)

        if scope["type"] == "http":
            if path == "/login":
                return await self._login(scope, receive, send, auth, user, role)
            if path == "/logout":
                self._event(scope, user, role, "logout", "/logout")
                return await self._redirect(send, "/login?out=1", clear=True)
            if path == "/healthz":     # for Docker, load balancers and uptime checks: no login, no secrets
                return await self._json(send, 200, {"ok": True})
            if path == "/api/me":
                if not user:
                    return await self._json(send, 401, {"detail": "Please sign in again."})
                return await self._json(send, 200, {
                    "user": user, "role": role, "login": auth.enabled,
                    "default_password": auth.enabled and role == ADMIN and auth.default_password})
        if user and role == VIEWER:
            allowed = path == "/ws" if scope["type"] == "websocket" else self.viewer_may(scope.get("method", "GET"), path)
            if not allowed:
                if scope["type"] == "websocket":
                    await receive()
                    return await send({"type": "websocket.close", "code": 1008})
                self._event(scope, user, role, "denied", f"{scope.get('method', 'GET')} {path}", "viewer login: not allowed")
                return await self._json(send, 403, {"detail": "This login can only watch the live cameras."})
            if path == "/" and scope["type"] == "http":
                return await self._file(send, self.viewer_page)   # the small viewer page, not the full dashboard
        if user or path.startswith(self.OPEN_PREFIXES) or path == "/favicon.ico":
            return await self.app(scope, receive, send)

        # not signed in
        if scope["type"] == "websocket":
            await receive()  # the connect message
            return await send({"type": "websocket.close", "code": 1008})
        wants_page = scope.get("method") == "GET" and not path.startswith("/api/") \
            and "text/html" in _header(scope, b"accept")
        if wants_page:
            query = scope.get("query_string", b"").decode("latin-1")
            target = path + (f"?{query}" if query else "")
            return await self._redirect(send, "/login" + ("" if target == "/" else f"?next={quote(target, safe='')}"))
        return await self._json(send, 401, {"detail": "Please sign in again."})

    # ---------------------------------------------------------------- /login
    async def _login(self, scope, receive, send, auth: Auth, user, role):
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        nxt = safe_next((query.get("next") or ["/"])[0])
        if scope.get("method") == "GET":
            if user and auth.enabled:
                return await self._redirect(send, "/" if role == VIEWER else nxt)
            return await self._file(send, self.login_page)
        if scope.get("method") != "POST":
            return await self._json(send, 405, {"detail": "Use the login form."})

        body = b""
        while True:
            msg = await receive()
            body += msg.get("body", b"")
            if len(body) > 16_384:
                return await self._json(send, 413, {"detail": "That is too long."})
            if not msg.get("more_body"):
                break
        is_json = "application/json" in _header(scope, b"content-type")
        try:
            if is_json:
                form = json.loads(body or b"{}")
            else:
                form = {k: v[0] for k, v in parse_qs(body.decode("utf-8")).items()}
        except Exception:
            form = {}
        if not isinstance(form, dict):
            form = {}
        nxt = safe_next(str(form.get("next") or nxt))
        remember = str(form.get("remember", "")).lower() in ("1", "true", "on", "yes")
        who = (scope.get("client") or ("?",))[0]

        wait = auth.paused_for(who)
        if wait:
            self._event(scope, str(form.get("username", ""))[:40], None, "rate_limited", "POST /login", f"wait {wait}s")
            return await self._fail(send, is_json, 429, f"Too many tries. Wait {wait} seconds, then try again.", nxt)
        who_ok = auth.authenticate(str(form.get("username", "")), str(form.get("password", "")))
        if not who_ok:
            self._event(scope, str(form.get("username", ""))[:40], None, "login_failed", "POST /login")
            auth.failed(who)
            left = 5 - len(auth.failures.get(who, []))
            msg = "That username or password is not right." + (f" {left} tries left before a short pause." if 0 < left <= 2 else "")
            return await self._fail(send, is_json, 401, msg, nxt)

        auth.succeeded(who)
        name, role = who_ok
        self._event(scope, name, role, "login", "POST /login")
        if role == VIEWER:
            nxt = "/"   # a viewer has only one page
        token, seconds = auth.make_token(remember, user=name)
        https = scope.get("scheme") == "https" or _header(scope, b"x-forwarded-proto").split(",")[0].strip() == "https"
        cookie = (f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if https else "")
                  + (f"; Max-Age={seconds}" if remember else ""))
        if is_json:
            return await self._json(send, 200, {"ok": True, "next": nxt, "role": role}, cookie=cookie)
        return await self._redirect(send, nxt, cookie=cookie)

    def _event(self, scope, user, role, kind, target, detail=""):
        if self.on_event:
            try:
                self.on_event(user, role, kind, target, (scope.get("client") or ("?",))[0], detail)
            except Exception:
                pass    # the audit log must never break a sign-in

    async def _fail(self, send, is_json, status, message, nxt):
        if is_json:
            return await self._json(send, status, {"detail": message})
        code = "wait" if status == 429 else "1"
        return await self._redirect(send, f"/login?error={code}&next={quote(nxt, safe='')}")

    # ---------------------------------------------------------------- replies
    @staticmethod
    def _security_headers() -> list[tuple[bytes, bytes]]:
        return [(b"cache-control", b"no-store"), (b"x-frame-options", b"DENY"),
                (b"referrer-policy", b"same-origin"), (b"x-content-type-options", b"nosniff")]

    async def _json(self, send, status, data, cookie: str | None = None):
        body = json.dumps(data).encode()
        headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
        headers += self._security_headers()
        if cookie:
            headers.append((b"set-cookie", cookie.encode("latin-1")))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def _redirect(self, send, location, cookie: str | None = None, clear: bool = False):
        headers = [(b"location", location.encode("latin-1")), (b"content-length", b"0")] + self._security_headers()
        if cookie:
            headers.append((b"set-cookie", cookie.encode("latin-1")))
        if clear:
            headers.append((b"set-cookie", f"{COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0".encode()))
        await send({"type": "http.response.start", "status": 303, "headers": headers})
        await send({"type": "http.response.body", "body": b""})

    def _read(self, path: Path) -> bytes:
        """A page is read from disk again only when its file changed."""
        stamp = path.stat().st_mtime_ns
        hit = self._files.get(path)
        if hit is None or hit[0] != stamp:
            hit = self._files[path] = (stamp, path.read_bytes())
        return hit[1]

    async def _file(self, send, path: Path):
        body = self._read(path)
        headers = [(b"content-type", b"text/html; charset=utf-8"), (b"content-length", str(len(body)).encode())]
        headers += self._security_headers()
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": body})
