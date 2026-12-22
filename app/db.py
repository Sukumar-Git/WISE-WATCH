"""The event store: one SQLite file that every feature reads from.

Tables
  events  - one row each time an object is first seen, or enters a new zone
  tracks  - one row per tracked object (first/last time seen, how far it moved)
  stats   - per camera, per minute: most people seen at once, objects seen
  watches - Live Watch rules, like "red bike at the main gate"
  alerts  - every time a watch matched (and whether the WhatsApp message went out)
  reports - saved Night Reports
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    camera      TEXT NOT NULL,
    track_uid   TEXT,
    object      TEXT NOT NULL,
    colour      TEXT,
    zone        TEXT,
    ts          REAL NOT NULL,
    conf        REAL,
    snapshot    TEXT,
    video_pos   REAL,
    source      TEXT DEFAULT 'live',
    x           REAL, y REAL, w REAL, h REAL
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_obj ON events(object, colour);
CREATE INDEX IF NOT EXISTS idx_events_cam ON events(camera, ts);
CREATE INDEX IF NOT EXISTS idx_events_obj_ts ON events(object, ts);
CREATE INDEX IF NOT EXISTS idx_events_track ON events(track_uid);
CREATE INDEX IF NOT EXISTS idx_events_source ON events(source, ts);

CREATE TABLE IF NOT EXISTS tracks (
    track_uid   TEXT PRIMARY KEY,
    camera      TEXT NOT NULL,
    object      TEXT NOT NULL,
    colour      TEXT,
    first_ts    REAL, last_ts REAL,
    first_x     REAL, first_y REAL, last_x REAL, last_y REAL,
    max_move    REAL DEFAULT 0,
    zone        TEXT,
    snapshot    TEXT,
    source      TEXT DEFAULT 'live',
    first_event INTEGER
);
CREATE INDEX IF NOT EXISTS idx_tracks_cam ON tracks(camera, first_ts);
CREATE INDEX IF NOT EXISTS idx_tracks_follow_first ON tracks(camera, object, first_ts);
CREATE INDEX IF NOT EXISTS idx_tracks_follow_last ON tracks(camera, object, last_ts);
CREATE INDEX IF NOT EXISTS idx_tracks_obj_ts ON tracks(object, first_ts);

CREATE TABLE IF NOT EXISTS saved (
    event_id    INTEGER PRIMARY KEY,
    note        TEXT DEFAULT '',
    who         TEXT,
    saved_ts    REAL
);

CREATE TABLE IF NOT EXISTS stats (
    camera      TEXT NOT NULL,
    minute      REAL NOT NULL,
    max_people  INTEGER DEFAULT 0,
    objects     INTEGER DEFAULT 0,
    source      TEXT DEFAULT 'live',
    PRIMARY KEY (camera, minute)
);

CREATE TABLE IF NOT EXISTS watches (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    text        TEXT NOT NULL,
    rule        TEXT NOT NULL,
    active      INTEGER DEFAULT 1,
    created_ts  REAL,
    last_fired  REAL
);

CREATE TABLE IF NOT EXISTS alerts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id    INTEGER,
    event_id    INTEGER,
    ts          REAL,
    message     TEXT,
    channel     TEXT,
    status      TEXT,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts);

CREATE TABLE IF NOT EXISTS reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    day         TEXT,
    created_ts  REAL,
    data        TEXT,
    message     TEXT
);
"""


def _plain(v):
    """numpy numbers -> normal Python numbers (SQLite would store numpy float32 as bytes)."""
    if v is None or isinstance(v, (str, int, float)):
        return v
    if hasattr(v, "item"):
        return v.item()
    return v


class Database:
    """A small thread-safe wrapper. Every camera thread and the web server share it.

    Writes go through one locked connection. Reads (query/one) use a connection of their own per
    thread, so a slow dashboard query never stops the cameras from saving (SQLite's WAL mode lets
    readers and the writer work at the same time)."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._local = threading.local()
        self._readers: list[sqlite3.Connection] = []
        self._readers_lock = threading.Lock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.executescript(SCHEMA)
            self._migrate()
            self.conn.commit()

    def _reader(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA query_only=ON")
            self._local.conn = c
            with self._readers_lock:
                self._readers.append(c)
        return c

    # columns added after the first version: add them to an older database file
    EXTRA_COLUMNS = {
        "events": {"action": "TEXT", "plate": "TEXT", "plate_conf": "REAL", "tags": "TEXT"},
        "tracks": {"path": "TEXT", "plate": "TEXT", "plate_conf": "REAL", "action": "TEXT", "conf": "REAL"},
        # who made a watch (login name) and with which role: a user's watch alerts only that user, on the dashboard
        "watches": {"owner": "TEXT", "owner_role": "TEXT"},
    }

    def _migrate(self):
        for table, cols in self.EXTRA_COLUMNS.items():
            have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for col, typ in cols.items():
                if col not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_events_action ON events(action)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_events_plate ON events(plate)")
        # the dashboard's 24-hour numbers read only this index, never the big table itself
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_events_cover ON events(ts, object, action)")

    # --- low level ------------------------------------------------------------
    def execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    def query(self, sql: str, params: tuple | list = ()) -> list[dict]:
        return [dict(r) for r in self._reader().execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | list = ()) -> dict | None:
        row = self._reader().execute(sql, params).fetchone()
        return dict(row) if row else None

    def ensure_schema(self, script: str):
        """Run a CREATE ... IF NOT EXISTS script once per database, safely beside the cameras."""
        done = self.__dict__.setdefault("_schemas", set())
        if script in done:
            return
        with self._lock:
            self.conn.executescript(script)
            self.conn.commit()
        done.add(script)

    def close(self):
        with self._readers_lock:
            for c in self._readers:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
            self._readers.clear()
        self._local = threading.local()
        with self._lock:
            self.conn.close()

    # --- events ---------------------------------------------------------------
    def add_event(self, ev: dict) -> int:
        cols = ["camera", "track_uid", "object", "colour", "zone", "ts", "conf", "snapshot",
                "video_pos", "source", "x", "y", "w", "h", "action", "plate", "plate_conf", "tags"]
        cur = self.execute(
            f"INSERT INTO events ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
            [_plain(ev.get(c)) for c in cols],
        )
        return int(cur.lastrowid)

    def set_event_snapshot(self, event_id: int, snapshot: str):
        self.execute("UPDATE events SET snapshot=? WHERE id=?", (snapshot, event_id))

    def set_track_colour(self, track_uid: str, colour: str):
        with self._lock:
            self.conn.execute("UPDATE events SET colour=? WHERE track_uid=?", (colour, track_uid))
            self.conn.execute("UPDATE tracks SET colour=? WHERE track_uid=?", (colour, track_uid))
            self.conn.commit()

    def set_track_object(self, track_uid: str, obj: str):
        with self._lock:
            self.conn.execute("UPDATE events SET object=? WHERE track_uid=?", (obj, track_uid))
            self.conn.execute("UPDATE tracks SET object=? WHERE track_uid=?", (obj, track_uid))
            self.conn.commit()

    def set_track_plate(self, track_uid: str, plate: str, conf: float):
        with self._lock:
            self.conn.execute("UPDATE events SET plate=?, plate_conf=? WHERE track_uid=?", (plate, conf, track_uid))
            self.conn.execute("UPDATE tracks SET plate=?, plate_conf=? WHERE track_uid=?", (plate, conf, track_uid))
            self.conn.commit()

    def set_event_tags(self, event_id: int, tags: list[str]):
        self.execute("UPDATE events SET tags=? WHERE id=?", ("," + ",".join(tags) + "," if tags else ",", event_id))

    def event(self, event_id: int) -> dict | None:
        return self.one("SELECT * FROM events WHERE id=?", (event_id,))

    # --- tracks ---------------------------------------------------------------
    _UPSERT_TRACK = """INSERT INTO tracks (track_uid, camera, object, colour, first_ts, last_ts,
                       first_x, first_y, last_x, last_y, max_move, zone, snapshot, source, first_event, path, conf)
                   VALUES (:track_uid, :camera, :object, :colour, :first_ts, :last_ts,
                       :first_x, :first_y, :last_x, :last_y, :max_move, :zone, :snapshot, :source, :first_event, :path, :conf)
                   ON CONFLICT(track_uid) DO UPDATE SET
                       last_ts=excluded.last_ts, last_x=excluded.last_x, last_y=excluded.last_y,
                       max_move=MAX(tracks.max_move, excluded.max_move),
                       colour=excluded.colour, zone=COALESCE(excluded.zone, tracks.zone),
                       path=COALESCE(excluded.path, tracks.path),
                       conf=COALESCE(excluded.conf, tracks.conf)"""

    def upsert_track(self, t: dict):
        self.upsert_tracks([t])

    def upsert_tracks(self, tracks: list[dict]):
        """Save many tracks in one go (one commit instead of one per track)."""
        if not tracks:
            return
        rows = [{"path": None, "conf": None, **{k: _plain(v) for k, v in t.items()}} for t in tracks]
        with self._lock:
            self.conn.executemany(self._UPSERT_TRACK, rows)
            self.conn.commit()

    def bump_stats(self, camera: str, minute: float, people: int, objects: int, source: str):
        with self._lock:
            self.conn.execute(
                """INSERT INTO stats (camera, minute, max_people, objects, source) VALUES (?,?,?,?,?)
                   ON CONFLICT(camera, minute) DO UPDATE SET
                       max_people=MAX(stats.max_people, excluded.max_people),
                       objects=stats.objects + excluded.objects""",
                (camera, _plain(minute), int(people), int(objects), source),
            )
            self.conn.commit()

    # --- watches ----------------------------------------------------------------
    def add_watch(self, text: str, rule: dict, owner: str | None = None, owner_role: str | None = None) -> int:
        cur = self.execute("INSERT INTO watches (text, rule, active, created_ts, owner, owner_role) VALUES (?,?,1,?,?,?)",
                           (text, json.dumps(rule), time.time(), owner, owner_role))
        return int(cur.lastrowid)

    def watches(self, active_only: bool = False, owner: str | None = None) -> list[dict]:
        """owner given: only that login's watches (what a user sees). None: all of them (admin, and the checker)."""
        where, params = [], []
        if active_only:
            where.append("active=1")
        if owner is not None:
            where.append("owner = ?"); params.append(owner)
        sql = "SELECT * FROM watches" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC"
        rows = self.query(sql, params)
        for r in rows:
            r["rule"] = json.loads(r["rule"])
        return rows

    def set_watch_active(self, watch_id: int, active: bool):
        self.execute("UPDATE watches SET active=? WHERE id=?", (1 if active else 0, watch_id))

    def delete_watch(self, watch_id: int):
        self.execute("DELETE FROM watches WHERE id=?", (watch_id,))

    def mark_watch_fired(self, watch_id: int, ts: float):
        self.execute("UPDATE watches SET last_fired=? WHERE id=?", (ts, watch_id))

    # --- alerts -----------------------------------------------------------------
    def add_alert(self, a: dict) -> int:
        cur = self.execute(
            "INSERT INTO alerts (watch_id, event_id, ts, message, channel, status, detail) VALUES (?,?,?,?,?,?,?)",
            (a.get("watch_id"), a.get("event_id"), a.get("ts", time.time()), a.get("message"),
             a.get("channel"), a.get("status"), a.get("detail")),
        )
        return int(cur.lastrowid)

    def update_alert(self, alert_id: int, status: str, detail: str, channel: str | None = None):
        if channel:
            self.execute("UPDATE alerts SET status=?, detail=?, channel=? WHERE id=?", (status, detail, channel, alert_id))
        else:
            self.execute("UPDATE alerts SET status=?, detail=? WHERE id=?", (status, detail, alert_id))

    # --- housekeeping -------------------------------------------------------------
    def clear_source(self, source: str):
        with self._lock:
            for table in ("events", "tracks", "stats"):
                self.conn.execute(f"DELETE FROM {table} WHERE source=?", (source,))
            self.conn.commit()

    def purge_before(self, cutoff_ts: float, source: str = "live") -> list[str]:
        """Delete this source's sightings, tracks, minute stats and alerts older than cutoff_ts.
        Returns the snapshot files (paths under the snapshots folder) that are no longer needed."""
        snaps = {r["snapshot"] for r in self.query(
            "SELECT snapshot FROM events WHERE source=? AND ts < ? AND snapshot IS NOT NULL", (source, cutoff_ts))}      # saved ones are put back by `keep`
        snaps |= {r["snapshot"] for r in self.query(
            "SELECT snapshot FROM tracks WHERE source=? AND first_ts < ? AND snapshot IS NOT NULL", (source, cutoff_ts))}
        with self._lock:
            c = self.conn
            # what somebody saved stays until they remove it
            old = "SELECT id FROM events WHERE source=? AND ts < ? AND id NOT IN (SELECT event_id FROM saved)"
            c.execute(f"DELETE FROM alerts WHERE event_id IN ({old})", (source, cutoff_ts))
            try:  # the picture-embedding table only exists once phase 2 has started
                c.execute(f"DELETE FROM clip_embeds WHERE event_id IN ({old})", (source, cutoff_ts))
            except sqlite3.OperationalError:
                pass
            c.execute("DELETE FROM events WHERE source=? AND ts < ? AND id NOT IN (SELECT event_id FROM saved)", (source, cutoff_ts))
            c.execute("DELETE FROM tracks WHERE source=? AND first_ts < ?", (source, cutoff_ts))
            c.execute("DELETE FROM stats WHERE source=? AND minute < ?", (source, cutoff_ts))
            c.commit()
        # a picture still used by a newer sighting must stay
        keep = {r["snapshot"] for r in self.query("SELECT DISTINCT snapshot FROM events WHERE snapshot IS NOT NULL")}
        keep |= {r["snapshot"] for r in self.query("SELECT DISTINCT snapshot FROM tracks WHERE snapshot IS NOT NULL")}
        return sorted(snaps - keep)

    def counts(self) -> dict:
        return {
            "events": self.one("SELECT COUNT(*) n FROM events")["n"],
            "tracks": self.one("SELECT COUNT(*) n FROM tracks")["n"],
            "watches": self.one("SELECT COUNT(*) n FROM watches")["n"],
            "alerts": self.one("SELECT COUNT(*) n FROM alerts")["n"],
        }
