"""Protection for live streams and saved recordings.

Three things, all switched on by default (see the `protection:` block in config.yaml):

1. Watermark. Every live picture a person watches is stamped with THEIR login name and the time,
   so a leaked screen recording or phone photo can be traced back to who was signed in.
   Each viewer gets their own stamped copy; the camera's own picture is never changed.
2. Access log. Who opened which live camera and who opened which saved recording, with the time
   and the address they came from. Kept in data/access_log.jsonl and shown to admins at /api/protection.
3. Limits. One login can hold only so many live streams open at once, so a stolen login cannot
   quietly pull every camera many times over. Recordings are sent with headers that stop
   browsers and proxies from keeping a copy.

Honest limit: nothing can stop someone filming their own screen. The watermark is what makes that traceable.
"""
from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path

import cv2
import numpy as np

KEEP_RECENT = 200          # entries kept in memory for the admin page
MAX_LOG_BYTES = 2_000_000  # the log file is cut to its newest half when it grows past this
ALWAYS_LOG = frozenset({"action", "login", "login_failed", "logout", "denied"})   # never merged
AUDIT_KINDS = ("action", "login", "login_failed", "logout", "denied", "rate_limited", "stream", "recording", "stream_refused")
SAME_STREAM_SECONDS = 60   # reopening the same camera within this time is one log line, not many
OVERLAY_CACHE = 16         # stamped overlays remembered (one per person, picture size and minute)

NO_COPY_HEADERS = {
    "Cache-Control": "no-store, private",   # no browser or proxy cache keeps a copy
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "Content-Disposition": "inline",         # plays in the page; no suggested file name to save under
    "Cross-Origin-Resource-Policy": "same-origin",   # other websites cannot embed it
}


class Protection:
    def __init__(self, settings=None, log_path: Path | None = None):
        get = settings.get if settings is not None else (lambda *k, default=None: default)
        self.watermark = bool(get("protection", "watermark", default=True))
        self.audit = bool(get("protection", "access_log", default=True))
        self.max_streams = int(get("protection", "max_streams_per_user", default=10) or 0)   # 0 = no limit
        if log_path is None and settings is not None:
            log_path = settings.db_path.parent / "access_log.jsonl"
        self.log_path = log_path
        self._lock = threading.Lock()
        self._recent: deque[dict] = deque(maxlen=KEEP_RECENT)
        self._open: dict[str, int] = {}                  # user -> live streams open now
        self._last_logged: dict[tuple, float] = {}       # (user, kind, camera) -> time of last log line
        self._overlays: OrderedDict[tuple, tuple] = OrderedDict()
        self._ov_lock = threading.Lock()   # streams are stamped in worker threads
        self._load_recent()

    # ---------------------------------------------------------------- access log
    def _load_recent(self):
        try:
            if self.log_path and self.log_path.exists():
                for line in self.log_path.read_text(encoding="utf-8").splitlines()[-KEEP_RECENT:]:
                    try:
                        self._recent.append(json.loads(line))
                    except ValueError:
                        pass
        except OSError:
            pass

    def log(self, user: str | None, role: str | None, kind: str, target: str, ip: str = "", detail: str = ""):
        """kind: 'stream' (live camera), 'recording' (saved video), 'stream_refused', 'rate_limited';
        repeats are merged. Critical actions (ALWAYS_LOG: action, login, login_failed, logout, denied) are each kept."""
        if not self.audit:
            return
        now = time.time()
        # "slow down" answers are merged per address: a flood must not push the real entries out of the log
        key = (ip, kind, target) if kind == "rate_limited" else (user, kind, target)
        with self._lock:
            if kind not in ALWAYS_LOG and now - self._last_logged.get(key, 0) < SAME_STREAM_SECONDS:
                return
            self._last_logged[key] = now
            if len(self._last_logged) > 2000:   # bounded: forget the oldest half
                for k in sorted(self._last_logged, key=self._last_logged.get)[:1000]:
                    self._last_logged.pop(k, None)
            entry = {"ts": round(now, 1), "user": user or "?", "role": role or "?", "kind": kind,
                     "target": target, "ip": ip, "detail": detail}
            self._recent.append(entry)
            self._write(entry)

    def _write(self, entry: dict):
        if not self.log_path:
            return
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            if self.log_path.exists() and self.log_path.stat().st_size > MAX_LOG_BYTES:
                lines = self.log_path.read_text(encoding="utf-8").splitlines()
                self.log_path.write_text("\n".join(lines[len(lines) // 2:]) + "\n", encoding="utf-8")
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError:
            pass   # a full or read-only disk must never stop the cameras

    def recent(self, limit: int = 50) -> list[dict]:
        with self._lock:
            return list(self._recent)[-limit:][::-1]   # newest first

    def audit_rows(self, limit: int = 100, kind: str | None = None, user: str | None = None,
                   text: str | None = None) -> list[dict]:
        """The audit log, newest first, optionally only one kind of entry, one user, or lines containing some text.
        Reads the log file (so it survives a restart), falling back to what is in memory."""
        rows: list[dict] = []
        try:
            if self.log_path and self.log_path.exists():
                with self._lock:
                    lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-5000:]
                for line in lines:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        pass
        except OSError:
            rows = []
        if not rows:
            rows = list(self.recent(KEEP_RECENT))[::-1]
        kind, user, text = (kind or "").strip(), (user or "").strip().lower(), (text or "").strip().lower()
        out = []
        for r in reversed(rows):
            if kind and r.get("kind") != kind:
                continue
            if user and user not in str(r.get("user", "")).lower():
                continue
            if text and text not in " ".join(str(r.get(k, "")) for k in ("user", "kind", "target", "detail", "ip")).lower():
                continue
            out.append({k: r.get(k, "") for k in ("ts", "user", "role", "kind", "target", "ip", "detail")})
            if len(out) >= limit:
                break
        return out

    def status(self, limit: int = 50) -> dict:
        with self._lock:
            open_now = {u: n for u, n in self._open.items() if n}
        return {"watermark": self.watermark, "access_log": self.audit, "max_streams_per_user": self.max_streams,
                "streams_open_now": open_now, "recent": self.recent(limit)}

    # ---------------------------------------------------------------- stream limit
    def open_stream(self, user: str) -> bool:
        """True and counted if this login may open one more live stream, False if it is at its limit."""
        with self._lock:
            if self.max_streams and self._open.get(user, 0) >= self.max_streams:
                return False
            self._open[user] = self._open.get(user, 0) + 1
            return True

    def close_stream(self, user: str):
        with self._lock:
            n = self._open.get(user, 0) - 1
            if n > 0:
                self._open[user] = n
            else:
                self._open.pop(user, None)

    # ---------------------------------------------------------------- watermark
    @staticmethod
    def stamp_text(user: str, now: float | None = None) -> str:
        return f"{user}  {time.strftime('%Y-%m-%d %H:%M', time.localtime(now or time.time()))}"

    def _overlay(self, text: str, w: int, h: int):
        """(which pixels, how much of the picture to keep there, how much white to add) for a picture this size:
        the text tiled across it, white with a dark edge.
        Built once per (text, size); every later frame costs one blend."""
        key = (text, w, h)
        with self._ov_lock:
            hit = self._overlays.get(key)
            if hit is not None:
                self._overlays.move_to_end(key)
                return hit
        scale = max(0.4, min(w, h) / 1000)
        thick = max(1, round(scale * 2))
        (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, thick)
        # draw the text once on a small tile, rotate nothing (keeps it sharp), then repeat the tile over the picture
        pad_x, pad_y = int(tw * 0.6), int(th * 10)          # wide gaps: the stamp is everywhere but hides little
        tile = np.zeros((th + pad_y, tw + pad_x * 2), np.uint8)
        org = (pad_x, th + pad_y // 2)
        cv2.putText(tile, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, 255, thick + 2, cv2.LINE_AA)
        edge = tile.copy()
        tile[:] = 0
        cv2.putText(tile, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, 255, thick, cv2.LINE_AA)
        reps_y, reps_x = -(-h // tile.shape[0]) + 1, -(-w // tile.shape[1]) + 1
        big_edge = np.tile(edge, (reps_y, reps_x))
        big_fill = np.tile(tile, (reps_y, reps_x))
        # every other row of tiles is shifted half a tile, so the stamp cannot be cropped out along one edge
        for r in range(1, reps_y, 2):
            y0, y1 = r * tile.shape[0], (r + 1) * tile.shape[0]
            shift = tile.shape[1] // 2
            big_edge[y0:y1] = np.roll(big_edge[y0:y1], shift, axis=1)
            big_fill[y0:y1] = np.roll(big_fill[y0:y1], shift, axis=1)
        big_edge, big_fill = big_edge[:h, :w], big_fill[:h, :w]
        fill = big_fill > 0
        edge_only = (big_edge > 0) & ~fill
        mask = fill | edge_only                   # only these pixels are touched: the rest of the picture is not blended
        # letters: 26% white. Their outline: 16% black, so the stamp reads on bright and dark parts of the picture alike
        a = np.where(fill, 0.26, 0.16).astype(np.float32)[mask][:, None]
        white = fill[mask][:, None].astype(np.float32)
        entry = (mask, 1.0 - a, 255.0 * a * white)   # out = picture * (1 - a) + white * a, on the masked pixels only
        with self._ov_lock:
            self._overlays[key] = entry
            while len(self._overlays) > OVERLAY_CACHE:
                self._overlays.popitem(last=False)
        return entry

    def stamp(self, jpeg: bytes, user: str) -> bytes:
        """The picture with this person's name and the time tiled over it. Returns the original if it cannot be read."""
        if not self.watermark or not jpeg:
            return jpeg
        frame = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return jpeg
        h, w = frame.shape[:2]
        mask, keep, add = self._overlay(self.stamp_text(user), w, h)
        px = frame[mask].astype(np.float32)
        frame[mask] = (px * keep + add).astype(np.uint8)
        out = frame
        ok, buf = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, 80])
        return buf.tobytes() if ok else jpeg
