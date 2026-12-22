"""Three small guards that sit between the login gate and the dashboard's API.

AuditTrail  writes every critical action (anything that changes data, plus sign-ins, sign-outs, refusals and
            "slow down" answers) to the same log as the camera access log: who, when, what, from where.
            Admins read it at /api/protection (the login gate keeps viewers out). Request bodies are never logged,
            so passwords and keys cannot end up in it.
BodyLimit   refuses a request that is bigger than its address needs (413), before it fills the memory or the disk.
RateLimit   answers 429 when one login (or address) asks too often: one budget for changes and uploads, one for the
            expensive searches. Normal dashboard polling (cameras, feed, numbers) is not counted.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict, deque

QUIET = ("/api/r1/index",)                      # the browser saving its own index: limited, but not written to the audit log
READ_ONLY_POSTS = ("/api/look-closer", "/api/watches/preview", "/api/p2/speed")   # POSTs that change nothing
HEAVY_PREFIXES = ("/api/search", "/api/parse", "/api/p2/ask", "/api/p2/reid", "/api/follow")


MAX_BODY = 1_000_000      # bytes: far more than any form on the dashboard sends


class BodyTooBig(Exception):
    pass


def _client(scope) -> str:
    return (scope.get("client") or ("?",))[0]


def kind_of(method: str, path: str) -> str | None:
    """'write', 'heavy' or None (not counted)."""
    if method in ("GET", "HEAD"):
        return "heavy" if path.startswith(HEAVY_PREFIXES) else None
    if path in ("/login", "/logout"):
        return None
    return "heavy" if path in READ_ONLY_POSTS else "write"


class RateLimiter:
    """Sliding one-minute window per (login or address, kind). 0 means no limit for that kind."""

    def __init__(self, limits, clock=time.monotonic):
        self.limits = limits            # callable -> {"write": n, "heavy": n} read at every request, so config changes apply
        self.clock = clock
        self.hits: dict[tuple, deque] = defaultdict(deque)

    def check(self, who: str, kind: str) -> int:
        """0 = allowed (and counted). Otherwise the seconds to wait."""
        limit = int(self.limits().get(kind, 0) or 0)
        if limit <= 0:
            return 0
        now = self.clock()
        q = self.hits[(who, kind)]
        while q and now - q[0] >= 60:
            q.popleft()
        if len(q) >= limit:
            return max(1, int(60 - (now - q[0])) + 1)
        q.append(now)
        if len(self.hits) > 5000:       # bounded: forget idle keys
            for k in [k for k, v in self.hits.items() if not v or now - v[-1] >= 60][:2500]:
                self.hits.pop(k, None)
        return 0


class Guard:
    """ASGI wrapper. `audit(user, role, kind, target, ip, detail)` is Protection.log.
    `max_body(method, path)` is the biggest request body in bytes for that address."""

    def __init__(self, app, limiter: RateLimiter, audit, max_body=lambda method, path: MAX_BODY):
        self.app, self.limiter, self.audit, self.max_body = app, limiter, audit, max_body

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        method, path = scope.get("method", "GET"), scope.get("path", "/")
        who = scope.get("ww_user") or _client(scope)
        kind = kind_of(method, path)
        if kind:
            wait = self.limiter.check(who, kind)
            if wait:
                self._log(scope, "rate_limited", f"{method} {path}", f"asked too often, wait {wait}s")
                body = json.dumps({"detail": f"Too many requests. Wait {wait} seconds and try again."}).encode()
                return await send_json(send, 429, body, [(b"retry-after", str(wait).encode())])
        if method in ("GET", "HEAD"):
            return await self.app(scope, receive, send)
        status, most = {"code": 0, "size": 0}, self.max_body(method, path)
        too_big = json.dumps({"detail": "That is too big."}).encode()

        async def measured():
            message = await receive()
            status["size"] += len(message.get("body", b""))
            if status["size"] > most:
                raise BodyTooBig()
            return message

        async def watch(message):
            if status["size"] > most:           # whatever the app made of the cut-off request, the answer is 413
                if not status["code"]:
                    status["code"] = 413
                    await send_json(send, 413, too_big, [(b"connection", b"close")])
                return
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            length = dict(scope.get("headers", [])).get(b"content-length", b"0")
            if length.isdigit() and int(length) > most:     # it says so itself: do not read it at all
                status["code"] = 413
                return await send_json(send, 413, too_big, [(b"connection", b"close")])
            try:
                await self.app(scope, measured, watch)
            except BodyTooBig:
                if not status["code"]:
                    status["code"] = 413
                    await send_json(send, 413, too_big, [(b"connection", b"close")])
        finally:
            if not path.startswith(QUIET) and path not in READ_ONLY_POSTS:
                self._log(scope, "action", f"{method} {path}", f"status {status['code'] or 'error'}")

    def _log(self, scope, kind, target, detail):
        try:
            self.audit(scope.get("ww_user"), scope.get("ww_role"), kind, target, _client(scope), detail)
        except Exception:
            pass    # the audit log must never break a request


# What the pages may load: only our own files. A script that someone manages to sneak into the page does not run.
# wasm + blob: the in-browser models, ffmpeg and PDF. connect/media to other addresses: your own camera gateway.
PAGE_RULES = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval' blob:; worker-src 'self' blob:; "
              "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; "
              "connect-src 'self' http: https: ws: wss: blob: data:; media-src 'self' http: https: blob: data:; "
              "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
# The live check may use a webcam; nothing here needs the rest.
FEATURES = "camera=(self), microphone=(), geolocation=(), payment=(), usb=(), serial=(), bluetooth=(), browsing-topics=()"
SAFETY = {b"x-content-type-options": b"nosniff", b"x-frame-options": b"DENY", b"referrer-policy": b"same-origin",
          b"content-security-policy": PAGE_RULES.encode(), b"permissions-policy": FEATURES.encode(),
          b"cross-origin-opener-policy": b"same-origin"}
HTTPS_ONLY = (b"strict-transport-security", b"max-age=31536000")    # after one https visit the browser never uses http here
NO_STORE = (b"cache-control", b"no-store")                          # what the API says is private


class SafetyHeaders:
    """ASGI wrapper, outermost: every answer carries these, whoever made it."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        wanted = list(SAFETY.items())
        asked = dict(scope.get("headers", []))
        if scope.get("scheme") == "https" or asked.get(b"x-forwarded-proto", b"").split(b",")[0].strip() == b"https":
            wanted.append(HTTPS_ONLY)
        if scope.get("path", "").startswith("/api/"):
            wanted.append(NO_STORE)

        async def safe(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                have = {k.lower() for k, _ in headers}
                message = {**message, "headers": headers + [(k, v) for k, v in wanted if k not in have]}
            await send(message)
        await self.app(scope, receive, safe)


async def send_json(send, status: int, body: bytes, extra=()):
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), *extra]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
