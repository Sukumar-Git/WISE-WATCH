"""Passwords, random tokens, the limit on guessing, and the two outer safety layers around every request."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from collections import deque

MAX_BODY = 1_000_000            # bytes: far more than any real request needs
TRIES_PER_MINUTE = 5

# scrypt needs 16 MB per check. Four at a time keeps a small server from running out of memory.
_scrypt_slots = threading.BoundedSemaphore(4)


def _scrypt(password: str, salt: bytes) -> bytes:
    with _scrypt_slots:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=5, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${_scrypt(password, salt).hex()}"


_DUMMY = hash_password(secrets.token_hex(16))


def check_password(password: str, stored: str | None) -> bool:
    """Takes just as long for an unknown email, so the timing does not tell who has an account."""
    _, salt, want = (stored or _DUMMY).split("$")
    same = hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)).hex(), want)
    return same and stored is not None


def new_token(prefix: str = "") -> tuple[str, str]:
    """(the secret to hand out once, the hash to store)"""
    token = prefix + secrets.token_urlsafe(32)
    return token, token_hash(token)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


def allow_try(conn, key: str) -> bool:
    """Counts a password try BEFORE checking it, in one statement, so parallel guesses cannot slip past."""
    n = conn.execute(
        """INSERT INTO attempts AS a (key, count, window_start) VALUES (%s, 1, now())
           ON CONFLICT (key) DO UPDATE SET
               count = CASE WHEN a.window_start < now() - interval '1 minute' THEN 1 ELSE a.count + 1 END,
               window_start = CASE WHEN a.window_start < now() - interval '1 minute' THEN now() ELSE a.window_start END
           RETURNING count""", (key,)).fetchone()["count"]
    return n <= TRIES_PER_MINUTE


class Limiter:
    """At most so many requests a minute per key. Kept in memory: Render runs one copy of this server."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.hits, self._lock = clock, {}, threading.Lock()

    def allow(self, key: str, most: int) -> bool:
        now = self.clock()
        with self._lock:
            if len(self.hits) > 10_000:         # bounded: forget who has been quiet, and if all are busy, the oldest
                self.hits = {k: v for k, v in self.hits.items() if v and now - v[-1] < 60}
                while len(self.hits) > 9_000:
                    self.hits.pop(next(iter(self.hits)))
            q = self.hits.setdefault(key, deque())
            while q and now - q[0] >= 60:
                q.popleft()
            if len(q) >= most:
                return False
            q.append(now)
            return True


def address(request) -> str:
    """Who is calling. X-Forwarded-For can be made up by the caller, so it is never used. On Render every request comes
    through Cloudflare, which writes CF-Connecting-IP itself. (People using the dashboard share Vercel's addresses.)"""
    given = request.headers.get("cf-connecting-ip") if os.environ.get("RENDER") else None
    return given or (request.client.host if request.client else "?")


HEADERS = {
    "cache-control": "private, no-store",      # Vercel may cache what it passes on: never allow that
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "strict-transport-security": "max-age=31536000",
    "permissions-policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "content-security-policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}


class Shield:
    """Wraps the whole app: refuses huge bodies, and puts the safety headers on every answer."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_safe(message):
            if message["type"] == "http.response.start":
                ours = {k.encode() for k in HEADERS}
                message["headers"] = [h for h in message.get("headers", []) if h[0].lower() not in ours] \
                    + [(k.encode(), v.encode()) for k, v in HEADERS.items()]
            await send(message)

        body, more = b"", scope["method"] not in ("GET", "HEAD")
        read_any = more
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > MAX_BODY:
                answer = json.dumps({"detail": "That is too big."}).encode()
                await send_safe({"type": "http.response.start", "status": 413,
                                 "headers": [(b"content-type", b"application/json"), (b"connection", b"close")]})
                await send_safe({"type": "http.response.body", "body": answer})
                return

        async def replay():
            nonlocal read_any
            if read_any:
                read_any = False
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send_safe)
