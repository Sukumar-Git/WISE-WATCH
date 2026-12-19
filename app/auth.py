"""The login in front of the dashboard.

Your username and password live in the .env file:
    WISEWATCH_USERNAME=admin
    WISEWATCH_PASSWORD=wisewatch
If they are empty, WiseWatch uses those two defaults (change them before you show it to anyone).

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
from urllib.parse import parse_qs, quote

COOKIE = "ww_session"
DEFAULT_USER = "admin"
DEFAULT_PASSWORD = "wisewatch"
MAX_TRIES = 5          # wrong passwords in a row before a pause
PAUSE_SECONDS = 60     # how long the pause lasts


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Auth:
    """Checks passwords and makes and reads the signed session cookie."""

    def __init__(self, settings=None, username: str | None = None, password: str | None = None,
                 secret: bytes | None = None, key_path: Path | None = None):
        get = settings.get if settings is not None else (lambda *k, default=None: default)
        sec = settings.secret if settings is not None else (lambda name: os.environ.get(name, ""))
        self.enabled = bool(get("app", "login", default=True))
        self.username = username or sec("WISEWATCH_USERNAME") or DEFAULT_USER
        self.password = password or sec("WISEWATCH_PASSWORD") or DEFAULT_PASSWORD
        self.hours = float(get("app", "session_hours", default=12) or 12)
        self.remember_days = float(get("app", "remember_days", default=30) or 30)
        self.secret = secret or self._load_secret(sec("WISEWATCH_SECRET"), key_path, settings)
        self.failures: dict[str, list[float]] = {}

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
    def check_password(self, username: str, password: str) -> bool:
        u = hmac.compare_digest((username or "").strip().lower().encode(), self.username.lower().encode())
        p = hmac.compare_digest((password or "").encode(), self.password.encode())
        return u and p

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

    def make_token(self, remember: bool = False) -> tuple[str, int]:
        seconds = int(self.remember_days * 86400 if remember else self.hours * 3600)
        body = _b64(json.dumps({"u": self.username, "exp": int(time.time()) + seconds}).encode())
        return f"{body}.{self._sign(body)}", seconds

    def read_token(self, token: str | None) -> str | None:
        """The username in a valid, unexpired cookie, or None."""
        if not token or token.count(".") != 1:
            return None
        body, sig = token.split(".")
        if not hmac.compare_digest(sig, self._sign(body)):
            return None
        try:
            data = json.loads(_unb64(body))
        except Exception:
            return None
        if data.get("exp", 0) < time.time() or data.get("u") != self.username:
            return None  # expired, or the username was changed in .env
        return data["u"]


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
    """Wraps the web app: everything needs a login except the login page and /static files."""

    OPEN_PREFIXES = ("/static/",)

    def __init__(self, app, get_auth, login_page: Path):
        self.app = app
        self.get_auth = get_auth
        self.login_page = login_page

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        auth: Auth = self.get_auth()
        path = scope.get("path", "/")
        user = auth.read_token(_cookies(scope).get(COOKIE)) if auth.enabled else "guest"

        if scope["type"] == "http":
            if path == "/login":
                return await self._login(scope, receive, send, auth, user)
            if path == "/logout":
                return await self._redirect(send, "/login?out=1", clear=True)
            if path == "/api/me":
                if not user:
                    return await self._json(send, 401, {"detail": "Please sign in again."})
                return await self._json(send, 200, {
                    "user": user, "login": auth.enabled,
                    "default_password": auth.enabled and auth.default_password})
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
    async def _login(self, scope, receive, send, auth: Auth, user):
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        nxt = safe_next((query.get("next") or ["/"])[0])
        if scope.get("method") == "GET":
            if user and auth.enabled:
                return await self._redirect(send, nxt)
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
            return await self._fail(send, is_json, 429, f"Too many tries. Wait {wait} seconds, then try again.", nxt)
        if not auth.check_password(str(form.get("username", "")), str(form.get("password", ""))):
            auth.failed(who)
            left = 5 - len(auth.failures.get(who, []))
            msg = "That username or password is not right." + (f" {left} tries left before a short pause." if 0 < left <= 2 else "")
            return await self._fail(send, is_json, 401, msg, nxt)

        auth.succeeded(who)
        token, seconds = auth.make_token(remember)
        cookie = f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax" + (f"; Max-Age={seconds}" if remember else "")
        if is_json:
            return await self._json(send, 200, {"ok": True, "next": nxt}, cookie=cookie)
        return await self._redirect(send, nxt, cookie=cookie)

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

    async def _file(self, send, path: Path):
        body = path.read_bytes()
        headers = [(b"content-type", b"text/html; charset=utf-8"), (b"content-length", str(len(body)).encode())]
        headers += self._security_headers()
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": body})
