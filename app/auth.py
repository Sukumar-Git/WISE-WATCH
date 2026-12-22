"""The login in front of the dashboard.

Three roles, each with its own login in the .env file:
- admin       WISEWATCH_USERNAME / WISEWATCH_PASSWORD        can use and change everything, and read the audit log.
- supervisor  WISEWATCH_SUPERVISOR_USERNAME / _PASSWORD      everything except the admin-only parts: the audit log
                                                             and the sample data. Sees every watch and every video.
- operator    WISEWATCH_OPERATOR_USERNAME / _PASSWORD        the front-line guard: watches the cameras, searches, sets
                                                             their OWN watches, adds and deletes their OWN videos.
  (WISEWATCH_VIEWER_USERNAME / _PASSWORD still work and mean the operator.)
A role with no password has no login. The server holds everybody to this, not just the buttons: a page or API call
the role may not use answers "403" before it reaches the app (see LoginGate.may).

Passwords: the server keeps only a salted PBKDF2-SHA256 hash of each password, never the plain text.
  - Easiest:   WISEWATCH_PASSWORD=my-password in .env (hashed as soon as WiseWatch starts).
  - Safest:    run  python -m app.hashpw  and put its output in .env as WISEWATCH_PASSWORD_HASH=...
               (so the .env file never holds the real password). Every role has a *_PASSWORD_HASH twin.

How it works, in short:
- After a good login the browser gets a signed cookie ("ww_session"). Nobody can fake it
  without the secret key in data/session.key, which WiseWatch makes on the first start.
- Every page, API call, picture, video and the live websocket checks that cookie.
- The login page itself and the files in /static (styles, script, font) stay open.
- Five wrong passwords in a row from one computer pause logins from it for a minute (429), and so do
  twenty a minute for one username, wherever they come from.
- Signing out ends that login on the server too: a copied cookie stops working (data/session.revoked).
- A change (or the live websocket) asked for by another website is refused, see LoginGate.from_elsewhere.

Pure Python, no extra packages, works offline.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import time
from pathlib import Path
from typing import Callable, NamedTuple
from urllib.parse import parse_qs, quote, urlsplit

COOKIE = "ww_session"
DEFAULT_USER = "admin"
DEFAULT_PASSWORD = "wisewatch"
ADMIN = "admin"
SUPERVISOR = "supervisor"
OPERATOR = "operator"
VIEWER = OPERATOR      # the old name of the operator role
ROLES = (ADMIN, SUPERVISOR, OPERATOR)
DEFAULT_SUPERVISOR = "supervisor"
DEFAULT_OPERATOR = "operator"
DEFAULT_VIEWER = DEFAULT_OPERATOR
TOKEN_CACHE = 512      # signed cookies remembered after their signature was checked (bounded)
MAX_TRIES = 5          # wrong passwords in a row before a pause
PAUSE_SECONDS = 60     # how long the pause lasts
MAX_NAME_TRIES = 20    # wrong passwords a minute for one username, from all computers together
MAX_WATCHED = 10_000   # computers and usernames remembered for the two limits above (bounded)
PBKDF2_ROUNDS = 600_000   # OWASP's advice for PBKDF2-SHA256. A hash keeps its own number, so older ones still work
HASH_PREFIX = "pbkdf2_sha256"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str, rounds: int | None = None, salt: bytes | None = None) -> str:
    """'pbkdf2_sha256:<rounds>:<salt>:<hash>': a salted, slow hash. Safe to keep in a file or a database."""
    rounds = int(rounds or int(os.environ.get("WISEWATCH_PBKDF2_ROUNDS", "") or PBKDF2_ROUNDS))
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"), salt, rounds)
    return f"{HASH_PREFIX}:{rounds}:{_b64(salt)}:{_b64(dk)}"


def is_hash(stored: str) -> bool:
    parts = (stored or "").split(":")
    if len(parts) != 4 or parts[0] != HASH_PREFIX or not parts[1].isdigit():
        return False
    try:
        return 1 <= int(parts[1]) <= 5_000_000 and bool(_unb64(parts[2])) and bool(_unb64(parts[3]))
    except Exception:
        return False


def verify_password(password: str, stored: str) -> bool:
    """True if `password` is the one behind the stored hash. Never raises on a damaged hash."""
    if not is_hash(stored):
        return False
    _, rounds, salt, want = stored.split(":")
    try:
        got = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"), _unb64(salt), int(rounds))
        return hmac.compare_digest(got, _unb64(want))
    except Exception:
        return False


class User(NamedTuple):
    name: str        # as typed in .env
    hash: str        # salted PBKDF2 hash of the password (the password itself is never kept)
    role: str
    fp: str = ""     # fingerprint of the password, put in the cookie so a password change ends old logins


class Auth:
    """Checks passwords and makes and reads the signed session cookie."""

    def __init__(self, settings=None, username: str | None = None, password: str | None = None,
                 secret: bytes | None = None, key_path: Path | None = None,
                 viewer_username: str | None = None, viewer_password: str | None = None,
                 operator_username: str | None = None, operator_password: str | None = None,
                 supervisor_username: str | None = None, supervisor_password: str | None = None,
                 password_hash: str | None = None, operator_hash: str | None = None,
                 supervisor_hash: str | None = None):
        get = settings.get if settings is not None else (lambda *k, default=None: default)
        sec = settings.secret if settings is not None else (lambda name: os.environ.get(name, ""))
        self.enabled = bool(get("app", "login", default=True))
        self.hours = float(get("app", "session_hours", default=12) or 12)
        self.remember_days = float(get("app", "remember_days", default=30) or 30)
        if key_path is None and settings is not None:
            key_path = settings.db_path.parent / "session.key"
        self.secret = secret or self._load_secret(sec("WISEWATCH_SECRET"), key_path or Path("data") / "session.key")
        self._revoked_path = key_path.with_suffix(".revoked") if key_path else None      # None: kept in memory only
        self.revoked = self._load_revoked()      # signature of a signed-out cookie -> when it would have expired

        self.username = username or sec("WISEWATCH_USERNAME") or DEFAULT_USER
        admin_pw = password or sec("WISEWATCH_PASSWORD")
        admin_hash = password_hash or ("" if password else sec("WISEWATCH_PASSWORD_HASH"))
        # (role, name, plain password, ready-made hash): the plain text lives only inside this constructor
        wanted = [(ADMIN, self.username, admin_pw, admin_hash)]
        if not admin_pw and not admin_hash:
            wanted[0] = (ADMIN, self.username, DEFAULT_PASSWORD, "")
        wanted.append((SUPERVISOR,
                       supervisor_username or sec("WISEWATCH_SUPERVISOR_USERNAME") or DEFAULT_SUPERVISOR,
                       supervisor_password or sec("WISEWATCH_SUPERVISOR_PASSWORD"),
                       supervisor_hash or ("" if supervisor_password else sec("WISEWATCH_SUPERVISOR_PASSWORD_HASH"))))
        op_pw = (operator_password or viewer_password or sec("WISEWATCH_OPERATOR_PASSWORD")
                 or sec("WISEWATCH_VIEWER_PASSWORD"))
        legacy = bool(viewer_password or sec("WISEWATCH_VIEWER_PASSWORD")) and not (
            operator_password or sec("WISEWATCH_OPERATOR_PASSWORD"))     # an old .env: the login is called "viewer"
        wanted.append((OPERATOR,
                       operator_username or viewer_username or sec("WISEWATCH_OPERATOR_USERNAME")
                       or sec("WISEWATCH_VIEWER_USERNAME") or ("viewer" if legacy else DEFAULT_OPERATOR),
                       op_pw, operator_hash or ("" if operator_password or viewer_password
                                               else sec("WISEWATCH_OPERATOR_PASSWORD_HASH"))))
        # lower-case name -> User. At most three entries, so every lookup is O(1). A cookie names its user, role
        # and password fingerprint, and all three must still match this table: changing .env ends old logins.
        self.users: dict[str, User] = {}
        self.clashes: list[str] = []          # roles switched off because their name is already taken by a higher role
        self.default_password = False
        for role, name, plain, ready in wanted:
            if ready and not is_hash(ready):     # never fall back to another password behind the owner's back
                raise ValueError(f"The password hash for the {role} login is damaged. Make a new one: python -m app.hashpw")
            if ready:                            # a ready-made hash wins over a plain password
                stored, fp = ready, self._fingerprint(ready)
                is_default = role == ADMIN and verify_password(DEFAULT_PASSWORD, ready)
            elif plain:
                stored, fp = hash_password(plain), self._fingerprint(plain)
                is_default = plain == DEFAULT_PASSWORD
            else:
                continue                      # no password for this role: no login for it
            if name.lower() in self.users:
                self.clashes.append(role)     # the higher role keeps the name
                continue
            self.users[name.lower()] = User(name, stored, role, fp)
            if role == ADMIN:
                self.default_password = is_default
        self.failures: dict[str, list[float]] = {}
        self._seen: dict[str, tuple[str, int, str, str]] = {}   # token -> (user, expiry, role, fp) once its signature checked out
        self._dummy: str | None = None      # a hash compared when no name matches: same time either way

    def _fingerprint(self, password: str) -> str:
        return _b64(hmac.new(self.secret, b"pw:" + password.encode(), hashlib.sha256).digest())[:12]

    def _first(self, role: str) -> User | None:
        return next((u for u in self.users.values() if u.role == role), None)

    @property
    def viewer_clash(self) -> bool:
        return OPERATOR in self.clashes

    @property
    def viewer_enabled(self) -> bool:
        return self._first(OPERATOR) is not None

    @property
    def viewer_name(self) -> str | None:
        u = self._first(OPERATOR)
        return u.name if u else None

    operator_enabled, operator_name = viewer_enabled, viewer_name

    @property
    def supervisor_enabled(self) -> bool:
        return self._first(SUPERVISOR) is not None

    @property
    def supervisor_name(self) -> str | None:
        u = self._first(SUPERVISOR)
        return u.name if u else None

    # ---------------------------------------------------------------- secret key
    @staticmethod
    def _load_secret(from_env: str, key_path: Path) -> bytes:
        if from_env:
            return from_env.encode()
        try:
            if key_path.exists():
                key = key_path.read_text(encoding="utf-8").strip()
                if len(key) >= 32:
                    return key.encode()
            key_path.parent.mkdir(parents=True, exist_ok=True)
            key = secrets.token_urlsafe(48)
            key_path.write_text(key, encoding="utf-8")
            key_path.chmod(0o600)      # Mac and Linux: only the account that runs WiseWatch may read it
            return key.encode()
        except OSError:
            # a read-only folder: logins still work, they just end when WiseWatch restarts
            return secrets.token_bytes(48)

    # ---------------------------------------------------------------- passwords
    def authenticate(self, username: str, password: str) -> tuple[str, str] | None:
        """(name, role) for a right username and password, else None.
        Exactly one slow hash is computed whether or not the name exists (a dummy one for an unknown name),
        so the time taken does not say which names exist."""
        user = self.users.get((username or "").strip().lower())
        if user is None and self._dummy is None:
            self._dummy = hash_password("not-a-real-account", salt=b"x" * 16)
        ok = verify_password(password, user.hash if user else self._dummy)
        return (user.name, user.role) if user and ok else None

    def check_password(self, username: str, password: str) -> bool:
        return self.authenticate(username, password) is not None

    def role_of(self, username: str | None) -> str | None:
        rec = self.users.get((username or "").lower())
        return rec.role if rec and rec.name == username else None

    def paused_for(self, who: str, most: int = MAX_TRIES) -> int:
        """Seconds left before this computer (or this username) may try again (0 = it may)."""
        now = time.time()
        tries = [t for t in self.failures.get(who, []) if now - t < PAUSE_SECONDS]
        if not tries:
            self.failures.pop(who, None)
            return 0
        self.failures[who] = tries
        if len(tries) >= most:
            return max(1, int(PAUSE_SECONDS - (now - tries[-most])) + 1)
        return 0

    def failed(self, who: str):
        if who not in self.failures and len(self.failures) >= MAX_WATCHED:
            self.failures.pop(next(iter(self.failures)))     # oldest first: a flood cannot fill the memory
        self.failures.setdefault(who, []).append(time.time())

    def succeeded(self, who: str):
        self.failures.pop(who, None)

    # ---------------------------------------------------------------- the cookie
    def _sign(self, body: str) -> str:
        return _b64(hmac.new(self.secret, body.encode(), hashlib.sha256).digest())

    def make_token(self, remember: bool = False, user: str | None = None) -> tuple[str, int]:
        seconds = int(self.remember_days * 86400 if remember else self.hours * 3600)
        rec = self.users.get((user or self.username).lower()) or self.users[self.username.lower()]
        body = _b64(json.dumps({"u": rec.name, "r": rec.role, "pv": rec.fp, "n": secrets.token_hex(6),
                                "exp": int(time.time()) + seconds}).encode())      # n: every login has its own cookie
        return f"{body}.{self._sign(body)}", seconds

    # ---------------------------------------------------------------- signing out
    def _load_revoked(self) -> dict[str, int]:
        out = {}
        if self._revoked_path is None:
            return out
        try:
            for line in self._revoked_path.read_text(encoding="utf-8").splitlines():
                sig, _, exp = line.partition(" ")
                if exp.isdigit() and int(exp) > time.time():
                    out[sig] = int(exp)
        except (OSError, UnicodeDecodeError):
            pass       # nobody signed out yet
        return out

    def revoke(self, token: str | None):
        """This cookie never works again, not even a copy of it and not even after a restart."""
        if not self.read_session(token):
            return
        exp = self._seen.pop(token)[1]
        now = time.time()
        self.revoked = {s: e for s, e in self.revoked.items() if e > now} | {token.split(".")[1]: exp}
        if self._revoked_path is None:
            return
        try:
            self._revoked_path.write_text("".join(f"{s} {e}\n" for s, e in self.revoked.items()), encoding="utf-8")
        except OSError:
            pass       # a read-only folder: it still holds until WiseWatch restarts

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
            if not hmac.compare_digest(sig.encode(), self._sign(body).encode()) or sig in self.revoked:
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
    if not t.startswith("/") or t.startswith("//") or "\\" in t or any(c <= " " or c == "\x7f" for c in t):
        return "/"      # browsers drop tabs and newlines, so "/<tab>/evil.example" would be another website
    if t.startswith("/login") or t.startswith("/logout"):
        return "/"
    return t


class LoginGate:
    """Wraps the web app: everything needs a login except the login page and /static files.
    Admin may do everything. A supervisor may do everything except ADMIN_ONLY. An operator may do only what the
    allow-list below names (and what they own is checked again inside the endpoint)."""

    OPEN_PREFIXES = ("/static/",)
    # What a user (the non-admin login) may do. Anything not listed here is admin-only and is refused with 403
    # before it reaches the app. Who owns a watch or an uploaded video is checked again inside the endpoint.
    USER_GET_EXACT = frozenset({
        "/", "/api/me", "/ws", "/favicon.ico",
        "/api/live", "/api/live/feed", "/api/status", "/api/overview", "/api/events", "/api/unusual",
        "/api/search", "/api/parse", "/api/watches", "/api/alerts", "/api/report/latest", "/api/reports",
        "/api/people", "/api/follow-examples", "/api/videos", "/api/saved", "/api/paths", "/api/r1/index"})
    USER_GET_PREFIXES = ("/static/", "/api/events/", "/api/follow/", "/api/r1/samples/",
                         "/api/r1/index/", "/media/", "/snapshots/")
    USER_POST_EXACT = frozenset({"/api/look-closer", "/api/watches", "/api/watches/preview", "/api/videos"})
    USER_CHANGE_PREFIXES = {"PATCH": ("/api/watches/",), "DELETE": ("/api/watches/", "/api/videos/", "/api/saved/"),
                            "PUT": ("/api/r1/index/", "/api/saved/")}
    CAMERA_FILES = frozenset({"stream", "frame.jpg"})   # /api/cameras/<id>/stream and /frame.jpg
    # the parts only an admin may open: who did what (audit log, access log) and the sample data
    ADMIN_ONLY_EXACT = frozenset({"/api/protection", "/api/audit", "/api/audit.csv", "/api/demo", "/api/demo/rebuild"})

    def __init__(self, app, get_auth, login_page: Path, viewer_page: Path | None = None,
                 live_camera: Callable[[str], bool] | None = None, on_event: Callable | None = None,
                 public_url: Callable[[], str] | None = None):
        self.app = app
        self.public_url = public_url  # the address from config.yaml, for a proxy that hides the real one
        self.on_event = on_event      # (user, role, kind, target, ip, detail): the audit trail hears about sign-ins and refusals
        self.live_camera = live_camera     # kept for old callers: users now see every camera's pictures
        self.get_auth = get_auth
        self.login_page = login_page
        self._files: dict[Path, tuple[int, bytes]] = {}

    def may(self, role: str | None, method: str, path: str) -> bool:
        """Is this role allowed to make this request? Unknown roles may do nothing."""
        if role == ADMIN:
            return True
        if role == SUPERVISOR:
            return path not in self.ADMIN_ONLY_EXACT and not path.startswith("/api/demo/")
        return role == OPERATOR and self.operator_may(method, path)

    def viewer_may(self, method: str, path: str) -> bool:
        return self.operator_may(method, path)

    def operator_may(self, method: str, path: str) -> bool:
        """A plain allow-list: set lookups and a few prefix checks, never a scan of the routes."""
        if method in ("GET", "HEAD"):
            if path in self.USER_GET_EXACT or path.startswith(self.USER_GET_PREFIXES):
                return True
            if path.startswith("/api/cameras/"):
                parts = path.split("/")   # ['', 'api', 'cameras', <id>, <file>]
                return len(parts) == 5 and bool(parts[3]) and parts[4] in self.CAMERA_FILES
            return False
        if method == "POST":
            return path in self.USER_POST_EXACT
        prefixes = self.USER_CHANGE_PREFIXES.get(method)
        return bool(prefixes) and any(path.startswith(p) and len(path) > len(p) for p in prefixes)

    def from_elsewhere(self, scope) -> bool:
        """True when a page of another website (or of another program on this computer) made the browser send this.
        Browsers say so themselves and a page cannot change it. Programs that are not browsers send neither header."""
        site = _header(scope, b"sec-fetch-site")
        if site:
            return site not in ("same-origin", "none")
        origin = _header(scope, b"origin")
        ours = {_header(scope, b"host"), _header(scope, b"x-forwarded-host"), self._public_host()}
        return bool(origin) and urlsplit(origin).netloc not in ours - {""}

    def _public_host(self) -> str:
        return urlsplit(str(self.public_url() or "")).netloc if self.public_url else ""

    def strange_host(self, scope) -> bool:
        """Only used while the login is off: the address bar must show this computer, not somebody's domain name.
        (A website can point its own name at 127.0.0.1 and would then be allowed to read every answer.)"""
        host = _header(scope, b"host")
        name = (urlsplit("//" + host).hostname or "").lower()
        if "." not in name or name.endswith((".local", ".localhost")) or host == self._public_host():
            return False
        try:
            ipaddress.ip_address(name)
            return False
        except ValueError:
            return True

    async def _refuse(self, scope, receive, send, message: str):
        if scope["type"] == "websocket":
            await receive()
            return await send({"type": "websocket.close", "code": 1008})
        return await self._json(send, 403, {"detail": message})

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        auth: Auth = self.get_auth()
        path = scope.get("path", "/")
        if not auth.enabled and path != "/healthz" and self.strange_host(scope):
            return await self._refuse(scope, receive, send, "Open WiseWatch by this computer's address, not by a domain name.")
        if (scope["type"] == "websocket" or scope.get("method") not in ("GET", "HEAD", "OPTIONS")) and self.from_elsewhere(scope):
            return await self._refuse(scope, receive, send, "This request did not come from the WiseWatch page. If you use your own "
                                                            "domain name, set public_url in config.yaml to it.")
        if auth.enabled:
            token = _cookies(scope).get(COOKIE)
            session = auth.read_session(token)
            scope["ww_alive"] = lambda: auth.read_session(token) is not None     # long answers (live pictures) ask again
        else:
            session = ("guest", ADMIN)
        user, role = session if session else (None, None)
        scope["ww_user"], scope["ww_role"] = user, role   # the app reads these (e.g. the websocket)

        if scope["type"] == "http":
            if path == "/login":
                return await self._login(scope, receive, send, auth, user, role)
            if path == "/logout":
                self._event(scope, user, role, "logout", "/logout")
                if auth.enabled:
                    auth.revoke(token)
                return await self._redirect(send, "/login?out=1", clear=True)
            if path == "/healthz":     # for Docker, load balancers and uptime checks: no login, no secrets
                return await self._json(send, 200, {"ok": True})
            if path == "/api/me":
                if not user:
                    return await self._json(send, 401, {"detail": "Please sign in again."})
                return await self._json(send, 200, {
                    "user": user, "role": role, "login": auth.enabled,
                    "default_password": auth.enabled and role == ADMIN and auth.default_password})
        if user and role != ADMIN:
            if scope["type"] == "websocket":
                allowed = path == "/ws" and role in (SUPERVISOR, OPERATOR)
            else:
                allowed = self.may(role, scope.get("method", "GET"), path)
            if not allowed:
                if scope["type"] == "websocket":
                    await receive()
                    return await send({"type": "websocket.close", "code": 1008})
                self._event(scope, user, role, "denied", f"{scope.get('method', 'GET')} {path}", f"role {role}: not allowed")
                who = "an admin" if role == SUPERVISOR else "a supervisor or an admin"
                return await self._json(send, 403, {"detail": f"Your role ({role}) may not do this. Ask {who}."})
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
                return await self._redirect(send, "/" if role == OPERATOR else nxt)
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

        name_key = "name:" + str(form.get("username", ""))[:80].strip().lower()
        wait = auth.paused_for(who) or auth.paused_for(name_key, MAX_NAME_TRIES)
        if wait:
            self._event(scope, str(form.get("username", ""))[:40], None, "rate_limited", "POST /login", f"wait {wait}s")
            return await self._fail(send, is_json, 429, f"Too many tries. Wait {wait} seconds, then try again.", nxt)
        auth.failed(who)        # counted first (and forgotten if it is right): guesses sent all at once cannot slip past
        auth.failed(name_key)
        who_ok = await asyncio.to_thread(auth.authenticate, str(form.get("username", ""))[:80], str(form.get("password", ""))[:200])
        if not who_ok:
            self._event(scope, str(form.get("username", ""))[:40], None, "login_failed", "POST /login")
            left = 5 - len(auth.failures.get(who, []))
            msg = "That username or password is not right." + (f" {left} tries left before a short pause." if 0 < left <= 2 else "")
            return await self._fail(send, is_json, 401, msg, nxt)

        auth.succeeded(who)
        auth.succeeded(name_key)
        name, role = who_ok
        self._event(scope, name, role, "login", "POST /login")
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
