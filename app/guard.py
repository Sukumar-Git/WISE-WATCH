"""Two small guards that sit between the login gate and the dashboard's API.

AuditTrail  writes every critical action (anything that changes data, plus sign-ins, sign-outs, refusals and
            "slow down" answers) to the same log as the camera access log: who, when, what, from where.
            Admins read it at /api/protection (the login gate keeps viewers out). Request bodies are never logged,
            so passwords and keys cannot end up in it.
RateLimit   answers 429 when one login (or address) asks too often: one budget for changes and uploads, one for the
            expensive searches. Normal dashboard polling (cameras, feed, numbers) is not counted.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict, deque

QUIET = ("/api/r1/index",)                      # the browser saving its own index: not a critical action
READ_ONLY_POSTS = ("/api/look-closer", "/api/watches/preview", "/api/p2/speed")   # POSTs that change nothing
HEAVY_PREFIXES = ("/api/search", "/api/parse", "/api/p2/ask", "/api/p2/reid", "/api/follow")


def _client(scope) -> str:
    return (scope.get("client") or ("?",))[0]


def kind_of(method: str, path: str) -> str | None:
    """'write', 'heavy' or None (not counted)."""
    if method in ("GET", "HEAD"):
        return "heavy" if path.startswith(HEAVY_PREFIXES) else None
    if path.startswith(QUIET) or path in ("/login", "/logout"):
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
    """ASGI wrapper. `audit(user, role, kind, target, ip, detail)` is Protection.log."""

    def __init__(self, app, limiter: RateLimiter, audit):
        self.app, self.limiter, self.audit = app, limiter, audit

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
        if method in ("GET", "HEAD") or path.startswith(QUIET) or path in READ_ONLY_POSTS:
            return await self.app(scope, receive, send)
        status = {"code": 0}

        async def watch(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, watch)
        finally:
            self._log(scope, "action", f"{method} {path}", f"status {status['code'] or 'error'}")

    def _log(self, scope, kind, target, detail):
        try:
            self.audit(scope.get("ww_user"), scope.get("ww_role"), kind, target, _client(scope), detail)
        except Exception:
            pass    # the audit log must never break a request


async def send_json(send, status: int, body: bytes, extra=()):
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), *extra]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
