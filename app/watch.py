"""Live Watch: you type "red bike at the main gate", WiseWatch pings you when it happens.

Every new event is checked against every active watch. On a match we save an
alert, show it on the dashboard at once, and send a WhatsApp message.
We then wait (cooldown) before pinging again for the same watch.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from typing import Callable

from .db import Database
from .notify import Notifier
from .query import QueryParser, event_matches, has_forbidden_companion, item_matches

log = logging.getLogger("wisewatch.watch")

COMPANION_SECONDS = 10  # "person with a bag": the bag must be seen within 10 s of the person


MAX_WATCH_TEXT = 300

class LiveWatch:
    def __init__(self, settings, db: Database, parser: QueryParser, notifier: Notifier,
                 broadcast: Callable[[str, dict], None] | None = None, camera_names: dict | None = None):
        self.s = settings
        self.db = db
        self.parser = parser
        self.notifier = notifier
        self.broadcast = broadcast or (lambda kind, data: None)
        self.camera_names = camera_names or {}
        self.cooldown = float(settings.get("live_watch", "cooldown_seconds", default=60))
        self._lock = threading.Lock()
        self._fired: set[tuple[int, int]] = set()  # (watch_id, event_id) already alerted
        self.sync_send = False  # tests set this so sending happens before the call returns

    # --- managing watches ----------------------------------------------------
    def add(self, text: str, owner: str | None = None, owner_role: str | None = None) -> dict:
        text = (text or "").strip()
        if not text:
            raise ValueError("Type what to watch for, for example: red bike at the main gate")
        if len(text) > MAX_WATCH_TEXT:
            raise ValueError(f"That is too long. Keep a watch under {MAX_WATCH_TEXT} characters.")
        rule = self.parser.parse(text)
        if not rule["items"] and not rule["zone"] and not rule["camera"]:
            raise ValueError("I could not find an object, colour or zone in that. Try: person at the main gate")
        wid = self.db.add_watch(text, rule, owner, owner_role)
        return {"id": wid, "text": text, "rule": rule, "owner": owner}

    # --- checking events --------------------------------------------------------
    def on_event(self, ev: dict):
        for w in self.db.watches(active_only=True):
            try:
                self._check(w, ev)
            except Exception:
                log.exception("Watch %s failed on event %s", w["id"], ev.get("id"))

    def on_detail_added(self, event_id: int, detail: str):
        """A plate was read, or tags arrived, after the sighting was saved: check the watches that need it."""
        ev = self.db.event(event_id)
        if not ev:
            return
        for w in self.db.watches(active_only=True):
            r = w["rule"]
            needs = (r.get("plate") or r.get("plate_any")) if detail == "plate" else r.get("tags")
            if needs:
                try:
                    self._check(w, ev)
                except Exception:
                    log.exception("Watch %s failed on event %s", w["id"], event_id)

    def on_colour_changed(self, event_id: int):
        ev = self.db.event(event_id)
        if ev:
            self.on_event(ev)

    def matches(self, rule: dict, ev: dict) -> bool:
        items = rule.get("items") or []
        if not items:
            return event_matches(rule, ev, check_dates=False) and not has_forbidden_companion(self.db, rule, ev)
        for i, item in enumerate(items):
            if not event_matches(rule, ev, item=item, check_dates=False):
                continue
            others = [it for j, it in enumerate(items) if j != i]
            if all(self._companion_seen(rule, ev, it) for it in others) \
                    and not has_forbidden_companion(self.db, rule, ev):
                return True
        return False

    def _companion_seen(self, rule: dict, ev: dict, item: dict) -> bool:
        rows = self.db.query(
            "SELECT * FROM events WHERE camera=? AND ts BETWEEN ? AND ? AND id != ?",
            (ev["camera"], ev["ts"] - COMPANION_SECONDS, ev["ts"] + COMPANION_SECONDS, ev.get("id") or -1),
        )
        return any(item_matches(item, r) for r in rows)

    def _check(self, w: dict, ev: dict):
        if not self.matches(w["rule"], ev):
            return
        now = time.time()
        with self._lock:
            key = (w["id"], ev["id"])
            if key in self._fired:
                return
            fresh = self.db.one("SELECT last_fired FROM watches WHERE id=?", (w["id"],))
            last = (fresh or {}).get("last_fired")
            if last and now - last < self.cooldown:
                return  # we pinged for this watch moments ago
            self._fired.add(key)
            self.db.mark_watch_fired(w["id"], now)

        text = self.message(w, ev)
        # a user's watch shows on that user's dashboard only; the shared WhatsApp/Telegram goes for admin watches
        dashboard_only = w.get("owner_role") in ("operator", "viewer")
        alert = {"watch_id": w["id"], "event_id": ev["id"], "ts": now, "message": text,
                 "channel": "dashboard" if dashboard_only else "whatsapp",
                 "status": "shown" if dashboard_only else "sending", "detail": ""}
        alert["id"] = self.db.add_alert(alert)
        payload = {**alert, "watch_text": w["text"], "event": ev, "owner": w.get("owner")}
        self.broadcast("alert", payload)
        if dashboard_only:
            return
        if self.sync_send:
            self._send(alert["id"], text, ev, payload)
        else:
            threading.Thread(target=self._send, args=(alert["id"], text, ev, payload), daemon=True).start()

    def _send(self, alert_id: int, text: str, ev: dict, payload: dict):
        photo = self.s.snapshot_dir / ev["snapshot"] if ev.get("snapshot") else None
        try:
            res = self.notifier.send(text, photo)
        except Exception as exc:  # never let a phone problem stop the cameras
            log.exception("Sending alert failed")
            from .notify import SendResult
            res = SendResult("failed", "whatsapp", str(exc))
        self.db.update_alert(alert_id, res.status, res.detail, res.channel)
        self.broadcast("alert_status", {"id": alert_id, "status": res.status, "detail": res.detail,
                                        "channel": res.channel})

    def message(self, w: dict, ev: dict) -> str:
        when = datetime.fromtimestamp(ev["ts"]).strftime("%I:%M %p").lstrip("0")
        from .actions import LABELS
        what = " ".join(x for x in [ev.get("colour"), ev.get("object")] if x)
        if ev.get("action"):
            what = f"{LABELS.get(ev['action'], ev['action'])} ({what})"
        where = f" at the {ev['zone']}" if ev.get("zone") else ""
        cam = self.camera_names.get(ev["camera"], ev["camera"])
        lines = [f"WiseWatch alert: {what}{where}", f"{cam}, {when}", f'Watch: "{w["text"]}"']
        if ev.get("plate"):
            lines.insert(1, f"Plate read: {ev['plate']}")
        base = (self.s.get("app", "public_url", default="") or "").rstrip("/")
        if base and ev.get("snapshot"):
            lines.append(f"Photo: {base}/snapshots/{ev['snapshot']}")
        return "\n".join(lines)

    # --- try a watch on past events -------------------------------------------------
    def preview(self, text: str, hours: float = 24 * 7, limit: int = 50000) -> dict:
        """How often this watch would have fired over the last week (one per tracked object)."""
        rule = self.parser.parse(text)
        since = time.time() - hours * 3600
        rows = self.db.query("SELECT * FROM events WHERE ts >= ? ORDER BY ts DESC LIMIT ?", (since, limit))
        hits, seen = [], set()
        for r in rows:
            if r["track_uid"] in seen or not self.matches(rule, r):
                continue
            seen.add(r["track_uid"])
            hits.append(r)
        return {"rule": rule, "count": len(hits), "days": round(hours / 24), "latest": hits[:6]}
