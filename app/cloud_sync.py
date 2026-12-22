"""Optional: tells WiseWatch Cloud about this site's alerts, so one dashboard can show many sites.

Off unless WISEWATCH_CLOUD_URL and WISEWATCH_CLOUD_KEY are in .env.

What leaves this computer: camera names and whether each one works, alert text (what, where, when) and
sightings per hour. Never video, pictures, number plates or camera addresses. A guard's own watches stay private too.

If the internet is down nothing is lost: a bookmark in the database remembers the last thing the cloud
confirmed, and sending carries on from there. Everything has a fixed id, so sending twice is harmless.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlsplit

import httpx

from .actions import LABELS, thing
from .db import Database

log = logging.getLogger("wisewatch.cloud")

SCHEMA = "CREATE TABLE IF NOT EXISTS cloud_sync (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
BATCH = 100
HOUR = 3600
MAX_BACKLOG_HOURS = 7 * 24      # after a long time offline, catch up on at most a week of hourly counts


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


class CloudSync:
    def __init__(self, db: Database, url: str, key: str, cameras: Callable[[], list[dict]],
                 interval: float = 60, client: httpx.Client | None = None):
        parts = urlsplit(url)
        if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost"):
            raise ValueError("WISEWATCH_CLOUD_URL must start with https://")
        self.db, self.cameras = db, cameras
        self.interval = min(3600, max(15, int(interval)))
        self.url = url.rstrip("/") + "/v1/ingest"
        self.headers = {"Authorization": f"Bearer {key}"}
        self.client = client or httpx.Client(timeout=90)     # a sleeping free server needs a minute to wake up
        self.state: str | None = None
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None

        db.ensure_schema(SCHEMA)
        # This database's own id. If the database is ever deleted, its numbers start again at 1; a new id
        # keeps the cloud from mistaking the new alerts for old ones.
        self.box = self._get("box") or self._set(box=uuid.uuid4().hex[:12])["box"]
        if self._get("event") is None:      # first time: start from now, not with old history
            self._set(event=self._newest("events"), alert=self._newest("alerts"),
                      hour=math.floor(time.time() / HOUR) * HOUR - 23 * HOUR)

    # --- the bookmark -------------------------------------------------------------------------------------
    def _get(self, key: str) -> str | None:
        row = self.db.one("SELECT value FROM cloud_sync WHERE key=?", (key,))
        return row["value"] if row else None

    def _set(self, **values) -> dict:
        for k, v in values.items():
            self.db.execute("INSERT INTO cloud_sync (key, value) VALUES (?,?) "
                            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v)))
        return values

    def _newest(self, table: str) -> int:
        return self.db.one(f"SELECT COALESCE(MAX(id), 0) AS n FROM {table}")["n"]

    # --- what to send -------------------------------------------------------------------------------------
    def _item(self, id_: str, kind: str, title: str, row: dict, names: dict) -> dict:
        return {"id": f"{self.box}:{id_}", "kind": kind, "title": title[:300],
                "camera": (names.get(row["camera"]) or row["camera"])[:100],
                "zone": (row["zone"] or "")[:100] or None, "at": _iso(row["ts"])}

    def _events(self, names: dict) -> tuple[list[dict], int, bool]:
        """Running, falls, bags left behind, loitering and crowds from the live cameras."""
        newest = self._newest("events")      # read first: anything saved after this waits for the next round
        rows = self.db.query("SELECT id, camera, object, colour, zone, ts, action FROM events "
                             "WHERE id > ? AND id <= ? AND action IS NOT NULL AND source='live' ORDER BY id LIMIT ?",
                             (int(self._get("event")), newest, BATCH))
        full = len(rows) == BATCH
        items = [self._item(f"e{r['id']}", r["action"], LABELS[r["action"]], r, names)
                 for r in rows if r["action"] in LABELS]
        return items, rows[-1]["id"] if full else newest, full

    def _watches(self, names: dict) -> tuple[list[dict], int, bool]:
        """Matches of the shared Live Watches."""
        newest = self._newest("alerts")
        rows = self.db.query(
            """SELECT a.id, a.ts, w.id AS watch, w.text, w.rule, w.owner_role, e.camera, e.object, e.colour, e.zone,
                      e.action, e.source
               FROM alerts a LEFT JOIN watches w ON w.id = a.watch_id LEFT JOIN events e ON e.id = a.event_id
               WHERE a.id > ? AND a.id <= ? ORDER BY a.id LIMIT ?""", (int(self._get("alert")), newest, BATCH))
        items = []
        for r in rows:
            if r["watch"] is None or r["source"] != "live" or r["owner_role"] in ("operator", "viewer"):
                continue        # deleted, from an uploaded video, or a guard's private watch
            if r["action"]:
                continue        # _events() already sends this one
            title = thing(r).capitalize()
            if not json.loads(r["rule"]).get("plate"):      # the words of a number plate watch contain the plate
                title += f' (watch: {r["text"]})'
            items.append(self._item(f"a{r['id']}", "watch", title, r, names))
        full = len(rows) == BATCH
        return items, rows[-1]["id"] if full else newest, full

    def _hours(self, now: float, cameras: int) -> tuple[list[dict], float, bool]:
        """Sightings per camera per hour. The newest hours are sent again each time, as they are still growing."""
        this_hour = math.floor(now / HOUR) * HOUR
        start = max(float(self._get("hour")), this_hour - MAX_BACKLOG_HOURS * HOUR)
        end = start + max(2, min(24, 900 // max(1, cameras))) * HOUR      # the cloud takes 1000 rows at a time
        rows = self.db.query(
            """SELECT camera, CAST(minute / 3600 AS INTEGER) * 3600 AS hour, SUM(objects) AS n, MAX(max_people) AS p
               FROM stats WHERE source='live' AND minute >= ? AND minute < ? GROUP BY 1, 2""", (start, end))
        items = [{"camera": r["camera"][:100], "hour": _iso(r["hour"]), "sightings": int(r["n"] or 0),
                  "max_people": int(r["p"] or 0)} for r in rows]
        return items, min(end, this_hour - HOUR), end <= this_hour - HOUR

    # --- sending ------------------------------------------------------------------------------------------
    def sync_once(self) -> bool:
        """Send one report. True when there is more waiting. Raises if the cloud did not confirm it."""
        cams = self.cameras()[:300]
        names = {c["id"]: c["name"] for c in cams}
        events, event_mark, more_e = self._events(names)
        watches, alert_mark, more_w = self._watches(names)
        hours, hour_mark, more_h = self._hours(time.time(), len(cams))
        r = self.client.post(self.url, headers=self.headers, json={
            "interval": self.interval, "alerts": events + watches, "hourly": hours,
            "cameras": [{"id": c["id"][:100], "name": (c["name"].strip() or c["id"])[:100], "online": c["online"]} for c in cams]})
        if r.status_code != 200:
            hint = {401: " (the key in WISEWATCH_CLOUD_KEY is not right)", 403: " (the account is paused)"}
            raise RuntimeError(f"it answered {r.status_code}{hint.get(r.status_code, '')}")
        # only now is it safe to move the bookmark
        self._set(event=event_mark, alert=alert_mark, hour=hour_mark)
        return more_e or more_w or more_h

    def _say(self, state: str, level: int):
        if state != self.state:      # once per change, not once a minute
            self.state = state
            log.log(level, "WiseWatch Cloud: %s", state)

    def run(self):
        while not self._stop.is_set():
            more = False
            try:
                more = self.sync_once()
                self._say("connected", logging.INFO)
            except (httpx.HTTPError, RuntimeError) as exc:
                self._say(f"not connected, will keep trying: {exc or type(exc).__name__}", logging.WARNING)
            except Exception:
                log.exception("WiseWatch Cloud: sending failed, will keep trying")
            self._stop.wait(1 if more else self.interval)

    def start(self) -> "CloudSync":
        self.thread = threading.Thread(target=self.run, name="cloud-sync", daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self._stop.set()


def from_settings(settings, db: Database, cameras: Callable[[], list[dict]]) -> CloudSync | None:
    """None when the cloud is not set up. A wrong setting is reported, but never stops the cameras."""
    url, key = settings.secret("WISEWATCH_CLOUD_URL"), settings.secret("WISEWATCH_CLOUD_KEY")
    if not (url and key):
        return None
    try:
        return CloudSync(db, url, key, cameras, settings.get("cloud", "sync_seconds", default=60))
    except Exception as exc:
        log.error("WiseWatch Cloud is off: %s", exc)
        return None
