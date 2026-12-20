"""WiseWatch web server: starts the cameras and serves the dashboard.

Run:  python -m app.main      (start.bat does this for you)
Then open http://127.0.0.1:8000
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import mimetypes
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path

import re
import shutil

from fastapi import Body, FastAPI, File, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from . import demo
from .auth import Auth, LoginGate
from .actions import LABELS as ACTION_LABELS
from .config import ROOT, Camera, load_settings
from .db import Database
from .follow import follow as follow_path
from .guard import Guard, RateLimiter
from .notify import Notifier
from .protect import NO_COPY_HEADERS, Protection
from .query import QueryParser, describe
from .report import build_report, save_report
from .search import search as run_search
from .watch import LiveWatch
from . import phase2
from .lang import to_english

log = logging.getLogger("wisewatch")
STATIC = ROOT / "static"


# the only fields a viewer's live list needs (a viewer is never sent plates, tags, alerts or unusual flags)
VIEWER_EVENT_FIELDS = ("id", "ts", "camera", "camera_name", "object", "colour", "zone", "snapshot")


class Hub:
    """Pushes live events and alerts to every open dashboard (WebSocket).

    Admin dashboards get everything. Viewer pages sit in their own set and only get the trimmed
    "event" message, so what a viewer receives is decided here, once per message, not per client."""

    def __init__(self):
        self.loop: asyncio.AbstractEventLoop | None = None
        self.clients: set[asyncio.Queue] = set()   # admins
        self.viewers: set[asyncio.Queue] = set()   # viewers

    def publish(self, kind: str, data: dict):
        if not self.loop or not (self.clients or self.viewers):
            return
        if self.clients:
            msg = json.dumps({"type": kind, "data": data}, default=str)
            for q in list(self.clients):
                self.loop.call_soon_threadsafe(_put_nowait, q, msg)
        if self.viewers and kind == "event" and data.get("source") == "live":   # not uploaded videos or sample data
            msg = json.dumps({"type": "event", "data": {k: data.get(k) for k in VIEWER_EVENT_FIELDS}}, default=str)
            for q in list(self.viewers):
                self.loop.call_soon_threadsafe(_put_nowait, q, msg)


def _put_nowait(q: asyncio.Queue, msg: str):
    if q.qsize() < 500:
        q.put_nowait(msg)


class State:
    """Everything the server holds while running."""

    def __init__(self):
        self.settings = None
        self.db: Database | None = None
        self.detector = None
        self.parser: QueryParser | None = None
        self.notifier: Notifier | None = None
        self.watch: LiveWatch | None = None
        self.workers: dict = {}
        self.hub = Hub()
        self.scheduler = None
        self.camera_names: dict = {}
        self.model_error: str | None = None
        self.started = time.time()
        self.demo_info: dict = {}
        self.plates = None
        self.tagger = None
        self.uploads: dict = {}  # camera id -> worker reading an uploaded video once
        self.auth: Auth | None = None
        self.protect: Protection | None = None   # watermark, access log and stream limit (app/protect.py)
        self.clip = None       # phase 2: CLIP for 'ask in words' and re-identification
        self.embedder = None
        self.acc_job: dict = {}


S = State()


def emit(kind: str, data: dict):
    """Called from camera threads for every new event."""
    if kind == "event":
        S.hub.publish("event", data)
        if S.watch:
            S.watch.on_event(data)
    elif kind == "colour_changed":
        S.hub.publish("colour_changed", data)
        if S.watch:
            S.watch.on_colour_changed(data["event_id"])
    elif kind == "plate":
        S.hub.publish("plate", data)
        if S.watch and data.get("event_ids"):
            S.watch.on_detail_added(data["event_ids"][0], "plate")


def on_tags(event_id: int, tags: list[str]):
    """The wider object list finished looking at one sighting."""
    S.db.set_event_tags(event_id, tags)
    if tags:
        S.hub.publish("tags", {"event_id": event_id, "tags": tags})
        if S.watch:
            S.watch.on_detail_added(event_id, "tags")


def start_everything(settings=None, start_cameras: bool = True, detector=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    S.settings = s = settings or load_settings()
    S.auth = Auth(s)
    S.db = Database(s.db_path)
    S.camera_names = {c.id: c.name for c in s.cameras}
    if S.clip is None:
        S.clip = phase2.Clip()
    S.embedder = phase2.Embedder(S.db, S.clip, s.snapshot_dir)
    zones = [z.name for c in s.cameras for z in c.zones]

    # 1. the model, loaded once
    if detector is not None:
        S.detector = detector
    else:
        try:
            from .detector import Detector
            # All cameras share one model, so "auto" must pick one that is quick enough for ALL of them:
            # three quarters of each second, split between every frame the cameras check in that second.
            frames_a_second = max(1.0, float(s.get("processing", "fps", default=4)) * max(1, len(s.cameras)))
            budget = min(float(s.get("model", "auto_limit_ms", default=140)), 750.0 / frames_a_second)
            S.detector = Detector(
                s.weights, confidence=float(s.get("model", "confidence", default=0.35)),
                image_size=int(s.get("model", "image_size", default=640)),
                device=str(s.get("model", "device", default="cpu")),
                classes=s.get("model", "classes", default=[]) or None,
                class_confidence=s.get("model", "class_confidence", default={}) or None,
                budget_ms=budget)
        except Exception as exc:
            S.model_error = str(exc)
            log.error("Could not load the model: %s", exc)
    if S.plates is None and s.get("features", "number_plates", default=True):
        from .plates import PlateReader
        S.plates = PlateReader()
    if S.tagger is None and s.get("features", "wider_object_list", default=True):
        from .tagger import SKIP, Tagger
        S.tagger = Tagger()
        S.tagger.on_tags = on_tags
    vocab = set()
    if S.tagger and S.tagger.ready:
        from .tagger import SKIP
        vocab = {v for v in S.tagger.vocab if v not in SKIP}
    class_names = S.detector.class_names if S.detector else _template_classes()
    S.parser = QueryParser(class_names, zones, [(c.id, c.name) for c in s.cameras], s.get("synonyms", default={}),
                           extra_vocab=vocab)
    _load_uploads()
    S.notifier = Notifier(s)
    S.watch = LiveWatch(s, S.db, S.parser, S.notifier, broadcast=S.hub.publish, camera_names=S.camera_names)

    # 2. a week of demo history from the sample videos
    if s.get("demo", "enabled", default=True):
        tpl = demo.load_template()
        if tpl:
            S.demo_info = demo.rebuild_demo(S.db, tpl)
            S.demo_ts = time.time()
        else:
            log.info("No demo template found, starting without demo history")
    else:
        S.db.clear_source("demo")

    # 3. a first watch, so the Live Watch tab is not empty
    if not S.db.watches() and s.get("demo", "starter_watch", default=""):
        try:
            S.watch.add(s.get("demo", "starter_watch"))
        except ValueError:
            pass

    # 4. cameras
    if start_cameras and S.detector:
        from .pipeline import CameraWorker
        for cam in s.cameras:
            if cam.id in S.uploads:
                continue  # an uploaded video was read once when it was added; it is not a live camera
            S.workers[cam.id] = CameraWorker(cam, s, S.db, S.detector, emit, realtime=True,
                                             plates=S.plates, tagger=S.tagger).start()
        threading.Thread(target=purge_old, name="purge", daemon=True).start()

    # 5. the nightly report
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        hh, mm = [int(x) for x in str(s.get("night_report", "run_at", default="23:30")).split(":")]
        S.scheduler = BackgroundScheduler(daemon=True)
        S.scheduler.add_job(nightly_job, "cron", hour=hh, minute=mm, id="night_report", replace_existing=True)
        S.scheduler.add_job(purge_old, "cron", hour=3, minute=30, id="purge_old", replace_existing=True)
        S.scheduler.start()
    except Exception as exc:
        log.warning("Night Report schedule not started: %s", exc)


def purge_old():
    """Forget live sightings (and their pictures) older than storage.keep_days, so the disk never fills up.
    Sample history and your uploaded videos are never touched. keep_days: 0 keeps everything."""
    try:
        days = float(S.settings.get("storage", "keep_days", default=30) or 0)
        if days <= 0 or S.db is None:
            return
        files = S.db.purge_before(time.time() - days * 86400, "live")
        root = S.settings.snapshot_dir.resolve()
        removed = 0
        for rel in files:
            p = (root / rel).resolve()
            if root in p.parents and not rel.startswith("sample/"):
                try:
                    p.unlink()
                    removed += 1
                except FileNotFoundError:
                    pass
        if files:
            S.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            log.info("Cleaned up sightings older than %g days (%d pictures removed)", days, removed)
    except Exception:
        log.exception("Clean-up of old sightings failed")


def _template_classes() -> list[str]:
    tpl = demo.load_template() or {}
    names = {e["object"] for c in tpl.get("cameras", {}).values() for e in c["events"]}
    return sorted(names | {"person", "bicycle", "car", "motorcycle", "truck", "bus", "backpack", "handbag"})


def nightly_job():
    rep = make_report()
    if S.settings.get("night_report", "send_whatsapp", default=False):
        res = S.notifier.send(rep["message"])
        log.info("Night report message: %s (%s)", res.status, res.detail)


def make_report() -> dict:
    rep = build_report(S.db, S.settings, S.camera_names)
    rep["id"] = save_report(S.db, rep)
    S.hub.publish("report", {"id": rep["id"]})
    return rep


def stop_everything():
    if S.embedder:
        S.embedder.stop()
    for w in list(S.workers.values()) + [u for u in S.uploads.values() if u]:
        w.stop()
    for w in list(S.workers.values()) + [u for u in S.uploads.values() if u]:
        if w.thread:
            w.thread.join(timeout=5)
    if S.scheduler:
        try:
            S.scheduler.shutdown(wait=False)
        except Exception:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    S.hub.loop = asyncio.get_running_loop()
    if S.db is None:  # tests start things themselves
        await asyncio.to_thread(start_everything)
        if S.settings.get("phase2", "clip", default=True) and os.environ.get("WISEWATCH_NO_CLIP") != "1":
            S.clip.start()      # downloads CLIP once (about 300 MB), then loads it
            S.embedder.start()  # embeds every tracked object in the background
        if S.settings.get("app", "open_browser", default=True) and os.environ.get("WISEWATCH_NO_BROWSER") != "1":
            url = f"http://127.0.0.1:{S.settings.get('app', 'port', default=8000)}"
            threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    yield
    stop_everything()


app = FastAPI(title="WiseWatch", lifespan=lifespan)


def _auth() -> Auth:
    """The login rules. Made from config.yaml and .env when WiseWatch starts."""
    if S.auth is None:
        S.auth = Auth(load_settings())
    return S.auth


# every page, API call, picture and the live feed needs a login (see app/auth.py)
def _live_camera(cam_id: str) -> bool:
    """A real camera, not an uploaded video: the only ones a viewer may see pictures from."""
    return cam_id not in S.uploads and S.settings is not None and S.settings.camera(cam_id) is not None


def _protect() -> Protection:
    """Watermark, access log and stream limit. Made from config.yaml (protection:) the first time it is needed."""
    if S.protect is None:
        S.protect = Protection(S.settings)
    return S.protect


def _who(request: Request) -> tuple[str, str, str]:
    """(login name, role, address) of whoever is asking, as the login gate saw them."""
    client = request.scope.get("client") or ("", 0)
    return request.scope.get("ww_user") or "guest", request.scope.get("ww_role") or "?", client[0]


def _rate_limits() -> dict:
    get = S.settings.get if S.settings is not None else (lambda *k, default=None: default)
    return {"write": int(get("protection", "rate_limit_changes_per_minute", default=60) or 0),
            "heavy": int(get("protection", "rate_limit_searches_per_minute", default=120) or 0)}


def _audit(user, role, kind, target, ip="", detail=""):
    _protect().log(user, role, kind, target, ip, detail)


# order matters: the one added first is the innermost. Guard (audit + 429) sits inside the login gate, so it knows who is asking.
app.add_middleware(Guard, limiter=RateLimiter(_rate_limits), audit=_audit)
app.add_middleware(LoginGate, get_auth=_auth, login_page=STATIC / "login.html", live_camera=_live_camera,
                   on_event=_audit)


class _SmartGzip:
    """Shrinks pages, scripts, styles and API answers (the dashboard script goes from 77 KB to about 20 KB over
    the network). Live pictures, videos, fonts, models and the websocket are never touched: they are already
    compressed, or must reach the browser frame by frame."""

    TEXT = (".js", ".mjs", ".css", ".html", ".json", ".svg", ".txt")

    def __init__(self, inner):
        self.inner = inner
        self.gzip = GZipMiddleware(inner, minimum_size=1024, compresslevel=5)

    def wanted(self, path: str) -> bool:
        if path == "/" or path == "/login":
            return True
        if path.startswith("/static/"):
            return path.endswith(self.TEXT)
        return path.startswith("/api/") and not path.endswith(("/stream", "/frame.jpg"))

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and self.wanted(scope.get("path", "/")):
            return await self.gzip(scope, receive, send)
        return await self.inner(scope, receive, send)


app.add_middleware(_SmartGzip)


def _decorate(ev: dict) -> dict:
    ev = dict(ev)
    ev["camera_name"] = S.camera_names.get(ev.get("camera"), ev.get("camera"))
    if ev.get("action"):
        ev["action_label"] = ACTION_LABELS.get(ev["action"], ev["action"])
    ev["tag_list"] = [t for t in (ev.get("tags") or "").split(",") if t]
    cam = S.settings.camera(ev.get("camera")) if S.settings else None
    ev["has_clip"] = bool(cam and cam.is_file and ev.get("video_pos") is not None
                          and str(cam.source).lower().endswith((".mp4", ".webm", ".m4v")))
    if ev.get("with"):
        ev["with"] = [_decorate(w) for w in ev["with"]]
    return ev


# ---------------------------------------------------------------- pages
@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


# ---------------------------------------------------------------- status
_numbers = {"at": 0.0, "v": None, "db": None}


def _db_numbers() -> dict:
    """The counts at the top of the dashboard. Counting a big table every 5 seconds for every open
    dashboard is wasteful, so they are worked out at most once every 5 seconds."""
    now = time.time()
    if _numbers["v"] is None or _numbers["db"] is not S.db or now - _numbers["at"] > 5:
        today = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        _numbers["v"] = {
            "counts": S.db.counts(),
            "today": S.db.one("SELECT COUNT(*) n FROM events WHERE ts >= ?", (today,))["n"],
            "live_today": S.db.one("SELECT COUNT(*) n FROM events WHERE ts >= ? AND source='live'", (today,))["n"],
            "demo_events": S.db.one("SELECT COUNT(*) n FROM events WHERE source='demo'")["n"],
        }
        _numbers["at"], _numbers["db"] = now, S.db
    return _numbers["v"]


def _cameras_info() -> list[dict]:
    s = S.settings
    return [w.info() for w in S.workers.values()] or [
        {"id": c.id, "name": c.name, "status": "off", "zones": [z.name for z in c.zones]} for c in s.cameras]


@app.get("/api/status")
def status():
    s = S.settings
    nums = _db_numbers()
    det = S.detector
    return {
        "title": s.get("app", "title", default="WiseWatch"),
        "model": {"loaded": det is not None, "error": S.model_error,
                  "weights": det.weights.name if det else str(s.weights), "label": det.label if det else None,
                  "setting": str(s.get("model", "weights", default="auto")),
                  "classes": S.parser.classes if S.parser else []},
        "features": {
            "plates": {"on": bool(S.plates and S.plates.ready), "error": S.plates.error if S.plates else "off"},
            "wider_list": {"on": bool(S.tagger and S.tagger.ready), "error": S.tagger.error if S.tagger else "off",
                           "words": len(S.tagger.vocab) if S.tagger else 0},
            "unusual": list(ACTION_LABELS.values()),
        },
        "uploads": [_upload_info(cid) for cid in S.uploads],
        "cameras": _cameras_info(),
        "zones": sorted({z.name for c in s.cameras for z in c.zones}),
        "counts": nums["counts"],
        "today": nums["today"],
        "live_today": nums["live_today"],
        "alerts": S.notifier.channels(),
        "demo": {"enabled": bool(s.get("demo", "enabled", default=True)), "events": nums["demo_events"]},
        "public_url": s.get("app", "public_url", default=""),
        "uptime": round(time.time() - S.started),
    }


# ---------------------------------------------------------------- what a viewer login may read
@app.get("/api/live")
def live_cameras():
    """The camera list for the viewer page: real cameras only (no uploaded videos), and no error text
    (a camera's error can contain its address and password), just whether something is wrong."""
    return {"title": S.settings.get("app", "title", default="WiseWatch"),
            "cameras": [{"id": c["id"], "name": c["name"], "status": c.get("status"),
                         "problem": bool(c.get("error")), "active_tracks": c.get("active_tracks")}
                        for c in _cameras_info() if c["id"] not in S.uploads]}


@app.get("/api/live/feed")
def live_feed(limit: int = Query(25, ge=1, le=40)):
    """The newest live sightings, for the viewer page. One indexed read (source, ts): O(limit)."""
    rows = S.db.query("SELECT id, ts, camera, object, colour, zone, snapshot FROM events "
                      "WHERE source='live' ORDER BY ts DESC LIMIT ?", (limit,))
    for r in rows:
        r["camera_name"] = S.camera_names.get(r["camera"], r["camera"])
    return rows


_overview = {"at": 0.0, "v": None, "db": None}


@app.get("/api/overview")
def overview():
    """Numbers for the top of the dashboard: last 24 hours. One pass over one index, and kept for 5 seconds
    (every open dashboard asks, and the numbers do not change faster than that)."""
    now = time.time()
    if _overview["v"] is not None and _overview["db"] is S.db and now - _overview["at"] < 5:
        return _overview["v"]
    since = now - 86400
    grid = S.db.query(
        "SELECT CAST(ts/3600 AS INTEGER)*3600 AS hour_ts, object, COUNT(*) n, "
        "SUM(CASE WHEN action IS NOT NULL THEN 1 ELSE 0 END) AS unusual FROM events WHERE ts >= ? "
        "GROUP BY hour_ts, object", (since,))
    per_hour: dict = {}
    per_obj: dict = {}
    unusual = 0
    for r in grid:
        per_hour[r["hour_ts"]] = per_hour.get(r["hour_ts"], 0) + r["n"]
        per_obj[r["object"]] = per_obj.get(r["object"], 0) + r["n"]
        unusual += r["unusual"] or 0
    hours = [{"hour_ts": h, "n": n} for h, n in sorted(per_hour.items())]
    by_obj = [{"object": o, "n": n} for o, n in sorted(per_obj.items(), key=lambda kv: -kv[1])]
    people = S.db.one("SELECT COUNT(*) n FROM tracks WHERE object='person' AND first_ts >= ?", (since,))["n"]
    alerts = S.db.one("SELECT COUNT(*) n FROM alerts WHERE ts >= ?", (since,))["n"]
    plates = S.db.one("SELECT COUNT(DISTINCT plate) n FROM events WHERE plate IS NOT NULL AND ts >= ?", (since,))["n"]
    out = {"hours": hours, "by_object": by_obj, "people": people, "alerts": alerts, "unusual": unusual,
           "plates": plates, "events": sum(per_hour.values())}
    _overview.update(v=out, at=now, db=S.db)
    return out


# ---------------------------------------------------------------- cameras
@app.get("/api/cameras/{cam_id}/frame.jpg")
async def camera_frame(cam_id: str, request: Request):
    w = S.workers.get(cam_id)
    if w:
        w.viewed_ts = time.time()
    if not w or not w.latest_jpeg:
        raise HTTPException(404, "No picture from this camera yet")
    user, _, _ = _who(request)
    jpg = await asyncio.to_thread(_protect().stamp, w.latest_jpeg, user)   # this person's name and the time on it
    return Response(jpg, media_type="image/jpeg", headers=NO_COPY_HEADERS)


@app.get("/api/cameras/{cam_id}/stream")
async def camera_stream(cam_id: str, request: Request):
    w = S.workers.get(cam_id)
    if not w:
        raise HTTPException(404, "Unknown camera")
    prot = _protect()
    user, role, ip = _who(request)
    if not prot.open_stream(user):
        prot.log(user, role, "stream_refused", cam_id, ip, f"more than {prot.max_streams} live streams open")
        raise HTTPException(429, "Too many live pictures are open for this login. Close one and try again.")
    prot.log(user, role, "stream", cam_id, ip)

    async def frames():
        last = None
        try:
            while True:
                w.viewed_ts = time.time()  # tells the camera that somebody is watching
                jpg = w.latest_jpeg
                if jpg is not None and jpg is not last:
                    last = jpg
                    out = await asyncio.to_thread(prot.stamp, jpg, user)   # a copy stamped for this viewer only
                    yield b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(out)).encode() + b"\r\n\r\n" + out + b"\r\n"
                await asyncio.sleep(0.08)
        finally:
            prot.close_stream(user)   # runs when the browser closes the picture, so the count never leaks

    return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame", headers=NO_COPY_HEADERS)


@app.get("/media/{cam_id}")
def camera_video(cam_id: str, request: Request):
    cam = S.settings.camera(cam_id)
    if not cam or not cam.is_file:
        raise HTTPException(404, "This camera has no video file")
    path = Path(cam.resolved_source())
    if not path.exists():
        raise HTTPException(404, "Video file not found")
    user, role, ip = _who(request)
    _protect().log(user, role, "recording", cam_id, ip)   # who opened this saved video, and when
    return FileResponse(path, headers=NO_COPY_HEADERS)


@app.get("/api/protection")
def protection_status(limit: int = Query(50, ge=1, le=200)):
    """Admins only (the login gate refuses viewers): what protection is on, streams open now, and who watched what."""
    return _protect().status(limit)


# ---------------------------------------------------------------- events + search
@app.get("/api/events")
def events(limit: int = Query(40, le=500), camera: str | None = None, source: str | None = None):
    where, params = [], []
    if camera:
        where.append("camera=?"); params.append(camera)
    if source:
        where.append("source=?"); params.append(source)
    sql = "SELECT * FROM events" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY ts DESC LIMIT ?"
    return [_decorate(e) for e in S.db.query(sql, params + [limit])]


@app.get("/api/events/{event_id}")
def one_event(event_id: int):
    ev = S.db.event(event_id)
    if not ev:
        raise HTTPException(404, "That sighting no longer exists.")
    out = _decorate(ev)
    tr = S.db.one("SELECT path, first_ts, last_ts, max_move FROM tracks WHERE track_uid=?", (ev.get("track_uid"),))
    if tr:
        out["path"] = json.loads(tr["path"]) if tr.get("path") else []
        out["seen_seconds"] = round((tr["last_ts"] or ev["ts"]) - (tr["first_ts"] or ev["ts"]), 1)
    return out


@app.get("/api/unusual")
def unusual(hours: float = Query(24, le=24 * 8), limit: int = Query(60, le=300)):
    """Running, possible falls, bags left behind, loitering and crowds: newest first."""
    rows = S.db.query("SELECT * FROM events WHERE action IS NOT NULL AND ts >= ? ORDER BY ts DESC LIMIT ?",
                      (time.time() - hours * 3600, limit))
    counts = S.db.query("SELECT action, COUNT(*) n FROM events WHERE action IS NOT NULL AND ts >= ? GROUP BY action",
                        (time.time() - hours * 3600,))
    return {"events": [_decorate(r) for r in rows],
            "counts": {r["action"]: r["n"] for r in counts}}


@app.post("/api/look-closer")
def look_closer(body: dict = Body(...)):
    """Scan recent saved pictures for one thing from the wider object list (e.g. "ladder")."""
    if not (S.tagger and S.tagger.ready):
        raise HTTPException(400, "The wider object list is not available on this computer.")
    word = str(body.get("word", "")).strip().lower()
    if not S.tagger.knows(word):
        raise HTTPException(400, f'"{word}" is not in the wider object list.')
    rule = S.parser.parse(str(body.get("q", "")))
    rule["tags"] = []
    rule["items"] = []  # the thing may not be tracked at all: look at every picture that fits the place and time
    where, params = ["snapshot IS NOT NULL"], []
    for key, col in (("camera", "camera"), ("zone", "zone")):
        if rule.get(key):
            where.append(f"{col}=?"); params.append(rule[key])
    if rule.get("start_ts"):
        where.append("ts >= ?"); params.append(rule["start_ts"])
    if rule.get("end_ts"):
        where.append("ts <= ?"); params.append(rule["end_ts"])
    rows = S.db.query("SELECT * FROM events WHERE " + " AND ".join(where) + " ORDER BY ts DESC LIMIT 600", params)
    from .query import event_matches
    picked, seen_snap = [], set()
    for r in rows:
        if r["snapshot"] in seen_snap or not event_matches(rule, r):
            continue
        seen_snap.add(r["snapshot"])
        picked.append(r)
        if len(picked) >= 160:
            break
    found = S.tagger.scan(word, [(r["id"], S.settings.snapshot_dir / r["snapshot"]) for r in picked],
                          time_limit=float(body.get("seconds", 12)))
    results = []
    for r in picked:
        if r["id"] in found:
            conf, box = found[r["id"]]
            ev = _decorate(r)
            ev["found"] = {"word": word, "conf": round(conf, 2), "box": box}
            results.append(ev)
    return {"word": word, "scanned": sum(1 for r in picked if str(S.settings.snapshot_dir / r["snapshot"])
                                         in S.tagger._seen), "pictures": len(picked), "results": results}


@app.get("/api/search")
def search(q: str = Query("", max_length=300), limit: int = Query(60, ge=1, le=300),
           scope: str = Query("all", pattern="^(all|live|videos)$"), camera: str | None = Query(None, max_length=40),
           min_conf: float | None = Query(None, ge=0, le=1),   # empty = hide weak matches, 0 = show them all
           sort: str = Query("newest", pattern="^(newest|confident)$")):
    res = run_search(S.db, S.parser, q, limit=limit, scope=scope, camera=camera, min_conf=min_conf, sort=sort,
                     upload_ids=set(S.uploads))
    res["results"] = [_decorate(r) for r in res["results"]]
    return res


@app.get("/api/parse")
def parse(q: str = ""):
    rule = S.parser.parse(q)
    return {"rule": rule, "understood": describe(rule)}


# ---------------------------------------------------------------- live watch
@app.get("/api/watches")
def list_watches():
    out = []
    for w in S.db.watches():
        w["understood"] = describe(w["rule"])
        w["alerts"] = S.db.one("SELECT COUNT(*) n FROM alerts WHERE watch_id=?", (w["id"],))["n"]
        out.append(w)
    return out


@app.post("/api/watches")
def add_watch(body: dict = Body(...)):
    try:
        w = S.watch.add(str(body.get("text", "")))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    w["understood"] = describe(w["rule"])
    return w


@app.post("/api/watches/preview")
def preview_watch(body: dict = Body(...)):
    res = S.watch.preview(str(body.get("text", "")))
    res["understood"] = describe(res["rule"])
    res["latest"] = [_decorate(e) for e in res["latest"]]
    return res


@app.patch("/api/watches/{watch_id}")
def toggle_watch(watch_id: int, body: dict = Body(...)):
    S.db.set_watch_active(watch_id, bool(body.get("active", True)))
    return {"ok": True}


@app.delete("/api/watches/{watch_id}")
def delete_watch(watch_id: int):
    S.db.delete_watch(watch_id)
    return {"ok": True}


@app.get("/api/alerts")
def alerts(limit: int = Query(30, le=200)):
    rows = S.db.query(
        "SELECT a.*, w.text AS watch_text FROM alerts a LEFT JOIN watches w ON w.id = a.watch_id "
        "ORDER BY a.ts DESC LIMIT ?", (limit,))
    for r in rows:
        ev = S.db.event(r["event_id"]) if r["event_id"] else None
        r["event"] = _decorate(ev) if ev else None
    return rows


@app.post("/api/alerts/test")
def test_alert():
    """Sends one test message to YOUR phone, so you can check the WhatsApp setup."""
    res = S.notifier.send("WiseWatch test: your alerts are set up correctly.")
    return {"status": res.status, "channel": res.channel, "detail": res.detail}


# ---------------------------------------------------------------- night report
@app.post("/api/report/run")
def report_run():
    return make_report()


@app.get("/api/report/latest")
def report_latest():
    row = S.db.one("SELECT * FROM reports ORDER BY id DESC LIMIT 1")
    # the sample week is rebuilt at every start, so a report saved before that points at old pictures
    if not row or row["created_ts"] < getattr(S, "demo_ts", 0):
        return make_report()
    data = json.loads(row["data"])
    data["id"] = row["id"]
    data["created_ts"] = row["created_ts"]
    return data


@app.get("/api/reports")
def report_list():
    return S.db.query("SELECT id, day, created_ts, message FROM reports ORDER BY id DESC LIMIT 30")


# ---------------------------------------------------------------- follow
@app.get("/api/follow/{event_id}")
def follow(event_id: int):
    try:
        res = follow_path(S.db, S.settings, event_id, S.camera_names)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    res["event"] = _decorate(res["event"])
    return res


@app.get("/api/people")
def people(limit: int = Query(40, le=200)):
    """Recent people, to pick one to follow."""
    rows = S.db.query(
        "SELECT t.*, e.id AS event_id FROM tracks t JOIN events e ON e.id = t.first_event "
        "WHERE t.object='person' ORDER BY t.first_ts DESC LIMIT ?", (limit,))
    for r in rows:
        r["camera_name"] = S.camera_names.get(r["camera"], r["camera"])
    return rows


_follow_cache: dict = {}


@app.get("/api/follow-examples")
def follow_examples(limit: int = Query(6, le=20)):
    """People from the last day whose path crosses more than one camera, best examples first.
    Working this out follows up to 400 people, so the answer is kept for a minute."""
    hit = _follow_cache.get(limit)
    if hit and hit[2] is S.db and time.time() - hit[0] < 60:
        return hit[1]
    out = _follow_examples(limit)
    _follow_cache[limit] = (time.time(), out, S.db)
    return out


def _follow_examples(limit: int) -> list[dict]:
    since = time.time() - 86400
    rows = S.db.query(
        "SELECT t.*, e.id AS event_id FROM tracks t JOIN events e ON e.id = t.first_event "
        "WHERE t.object='person' AND t.colour IS NOT NULL AND t.first_ts >= ? ORDER BY t.first_ts DESC LIMIT 400",
        (since,))
    out, seen = [], set()
    for r in rows:
        if r["track_uid"] in seen:
            continue
        try:
            res = follow_path(S.db, S.settings, r["event_id"], S.camera_names)
        except LookupError:
            continue
        seen.update(p["track_uid"] for p in res["path"])
        if res["cameras_visited"] > 1:
            r["camera_name"] = S.camera_names.get(r["camera"], r["camera"])
            r["cameras_visited"] = res["cameras_visited"]
            out.append(r)
            if len(out) >= limit:
                break
    return out


# ---------------------------------------------------------------- your own videos
UPLOAD_DIR = ROOT / "data" / "uploads"
VIDEO_TYPES = (".mp4", ".avi", ".mov", ".mkv", ".webm", ".m4v")


def _uploads_file() -> Path:
    return UPLOAD_DIR / "uploads.json"


def _load_uploads():
    """Videos uploaded earlier stay searchable after a restart."""
    f = _uploads_file()
    if not f.exists():
        return
    try:
        for u in json.loads(f.read_text(encoding="utf-8")):
            if (UPLOAD_DIR / u["file"]).exists() and not S.settings.camera(u["id"]):
                _register_upload(u["id"], u["name"], u["file"])
    except Exception:
        log.warning("Could not read the list of uploaded videos", exc_info=True)


def _register_upload(cam_id: str, name: str, filename: str) -> Camera:
    cam = Camera(id=cam_id, name=name, source=str(UPLOAD_DIR / filename), loop=False)
    S.settings.cameras.append(cam)
    S.camera_names[cam_id] = name
    S.uploads.setdefault(cam_id, None)
    if S.parser and all(c[0] != cam_id for c in S.parser.cameras):
        S.parser.cameras.append((cam_id, name))  # so "people in <video name>" works in Search
    return cam


def _save_uploads():
    items = [{"id": c.id, "name": c.name, "file": Path(c.source).name} for c in S.settings.cameras if c.id in S.uploads]
    _uploads_file().write_text(json.dumps(items, indent=1), encoding="utf-8")


def _upload_info(cam_id: str) -> dict:
    w = S.uploads.get(cam_id)
    n = S.db.one("SELECT COUNT(*) n FROM events WHERE camera=?", (cam_id,))["n"]
    state = "done" if w is None or w.status == "finished" else ("error" if w.status == "error" else "reading")
    return {"id": cam_id, "name": S.camera_names.get(cam_id, cam_id), "events": n, "state": state,
            "progress": 1.0 if state == "done" else (w.progress or 0.0), "error": w.error if w else None}


@app.post("/api/videos")
async def upload_video(file: UploadFile = File(...)):
    """Add your own recording. WiseWatch reads it once, as fast as it can, and makes it searchable."""
    if not S.detector:
        raise HTTPException(400, "The model is not loaded, so videos cannot be read.")
    name = Path(file.filename or "video.mp4").name
    ext = Path(name).suffix.lower()
    if ext not in VIDEO_TYPES:
        raise HTTPException(400, "Please choose a video file (mp4, avi, mov, mkv or webm).")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    n = 1 + max([int(m.group(1)) for c in S.uploads if (m := re.fullmatch(r"up(\d+)", c))] + [0])
    cam_id = f"up{n}"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).stem)[:40] or "video"
    dest = UPLOAD_DIR / f"{cam_id}_{safe}{ext}"
    size, limit = 0, int(S.settings.get("uploads", "max_mb", default=800)) * 1024 * 1024
    with dest.open("wb") as out:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                out.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, "That video is too big. The limit is set in config.yaml (uploads, max_mb).")
            out.write(chunk)
    import cv2
    cap = cv2.VideoCapture(str(dest))
    ok = cap.isOpened() and cap.read()[0]
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
    cap.release()
    if not ok:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "This file could not be opened as a video. Try an mp4 file.")
    duration = frames / fps if fps else 0
    cam = _register_upload(cam_id, Path(name).stem[:60], dest.name)
    _save_uploads()
    from .pipeline import CameraWorker
    w = CameraWorker(cam, S.settings, S.db, S.detector, emit, realtime=False, source_tag="upload",
                     start_time=time.time() - duration, loop=False, plates=S.plates, tagger=S.tagger,
                     fps=float(S.settings.get("processing", "upload_fps", default=8)))
    S.uploads[cam_id] = w.start()
    return _upload_info(cam_id) | {"seconds": round(duration, 1)}


@app.get("/api/videos")
def list_videos():
    return [_upload_info(c) for c in S.uploads]


@app.delete("/api/videos/{cam_id}")
def delete_video(cam_id: str):
    if cam_id not in S.uploads:
        raise HTTPException(404, "No uploaded video with that id")
    w = S.uploads.pop(cam_id)
    if w:
        w.stop()
        if w.thread:
            w.thread.join(timeout=5)
    cam = S.settings.camera(cam_id)
    with S.db._lock:
        S.db.conn.execute("DELETE FROM events WHERE camera=?", (cam_id,))
        S.db.conn.execute("DELETE FROM tracks WHERE camera=?", (cam_id,))
        S.db.conn.execute("DELETE FROM stats WHERE camera=?", (cam_id,))
        S.db.conn.commit()
    if cam:
        S.settings.cameras.remove(cam)
        try:
            Path(cam.source).unlink(missing_ok=True)
        except OSError:  # Windows keeps a file locked while the browser is still playing it
            log.warning("Could not delete %s now; it will be left in data/uploads", cam.source)
        shutil.rmtree(S.settings.snapshot_dir / cam_id, ignore_errors=True)
    _save_uploads()
    return {"ok": True}


# ---------------------------------------------------------------- demo data
@app.post("/api/demo/rebuild")
def demo_rebuild():
    tpl = demo.load_template()
    if not tpl:
        raise HTTPException(404, "No demo template found")
    out = demo.rebuild_demo(S.db, tpl)
    _numbers["v"] = None
    S.demo_ts = time.time()
    if S.embedder and S.clip and S.clip.ready:
        S.embedder.tidy()
    return out


@app.delete("/api/demo")
def demo_clear():
    S.db.clear_source("demo")
    _numbers["v"] = None
    if S.embedder and S.clip and S.clip.ready:
        S.embedder.tidy()
    return {"ok": True}


# ---------------------------------------------------------------- websocket
@app.websocket("/ws")
async def ws(socket: WebSocket):
    await socket.accept()
    q: asyncio.Queue = asyncio.Queue()
    clients = S.hub.viewers if socket.scope.get("ww_role") == "viewer" else S.hub.clients
    clients.add(q)
    try:
        while True:
            msg = await q.get()
            await socket.send_text(msg)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        clients.discard(q)


# ---------------------------------------------------------------- phase 2 (MC-2): R1 timeline, R2 ask + metrics
R1_SAMPLES = {"courtyard.mp4", "courtyard_3x_speed_running_test.mp4", "main_gate.mp4"}


@app.get("/api/r1/samples/{name}")
def r1_sample(name: str):
    if name not in R1_SAMPLES:
        raise HTTPException(404, "Unknown sample")
    path = ROOT / "samples" / name
    if not path.exists():
        raise HTTPException(404, "Sample file not found")
    return FileResponse(path, media_type="video/mp4")


@app.get("/api/r1/index")
def r1_list():
    return {"indexes": phase2.r1_list(S.db)}


@app.get("/api/r1/index/{key}")
def r1_get(key: str):
    data = phase2.r1_get(S.db, key)
    if data is None:
        raise HTTPException(404, "No saved index for this video")
    return Response(data, media_type="application/json")


@app.put("/api/r1/index/{key}")
async def r1_put(key: str, request: Request):
    data = await request.body()
    if len(data) > 200 * 1024 * 1024:
        raise HTTPException(413, "Index too big")
    try:
        meta = json.loads(data)
    except ValueError:
        raise HTTPException(400, "Not a detection index")
    if meta.get("key") != key or "t" not in meta:
        raise HTTPException(400, "Not a detection index")
    phase2.r1_put(S.db, key, str(meta.get("name", ""))[:200], str(meta.get("model", ""))[:60], data)
    return {"ok": True, "key": key}


def _p2_status() -> dict:
    c, e = S.clip, S.embedder
    return {"clip": {"state": c.state if c else "off", "progress": round(c.progress, 3) if c else 0,
                     "error": c.error if c else "", "model": phase2.CLIP_NAME},
            "embedded": e.done() if e else 0, "pending": e.pending() if e else 0,
            "per_image_ms": round(e.per_image_ms, 1) if e else 0}


@app.get("/api/p2/status")
def p2_status():
    return _p2_status()


@app.post("/api/p2/clip/start")
def p2_clip_start():
    S.clip.start()
    S.embedder.start()
    return _p2_status()


def _ev_for(row: dict) -> dict:
    ev = S.db.event(row["event_id"]) if row.get("event_id") else None
    ev = _decorate(ev) if ev else {"camera": row["camera"], "object": row["object"], "ts": row["ts"]}
    return ev


@app.get("/api/p2/ask")
def p2_ask(q: str = Query("", max_length=300), limit: int = Query(24, ge=1, le=100),
           scope: str = Query("all", pattern="^(all|live|videos)$"), camera: str | None = Query(None, max_length=40),
           min_match: float = Query(0.3, ge=0, le=1)):
    if not S.clip or not S.clip.ready:
        raise HTTPException(409, "The CLIP model is still getting ready. Try again in a minute.")
    en = to_english(q)  # Telugu / Hindi words -> English for CLIP
    rule = S.parser.parse(en["text"]) if S.parser else None
    res = S.embedder.ask(en["text"], limit=limit, camera_words=S.camera_names, scope=scope, camera=camera,
                         upload_ids=set(S.uploads), rule=rule, zones=S.parser.zones if S.parser else (),
                         min_match=min_match)
    res["understood"] = en
    res["results"] = [{**_ev_for(r), "score": r["score"], "track_uid": r["track_uid"], "match": r["match"],
                       "match_level": r["match_level"], "confidence": r["confidence"],
                       "confidence_level": r["confidence_level"]} for r in res["results"]]
    res["status"] = _p2_status()
    return res


@app.get("/api/p2/people")
def p2_people(limit: int = Query(40, le=200)):
    if not S.embedder:
        return {"people": []}
    return {"people": [{**_ev_for(r), "track_uid": r["track_uid"]} for r in S.embedder.people(limit)]}


@app.get("/api/p2/reid/{track_uid}")
def p2_reid(track_uid: str):
    res = S.embedder.reid(track_uid)
    if not res["query"]:
        raise HTTPException(404, "That person has no picture embedding yet")
    res["query"] = {**_ev_for(res["query"]), "track_uid": track_uid}
    res["matches"] = [{**_ev_for(m), "track_uid": m["track_uid"], "similarity": m["similarity"],
                       "likely_same": m["likely_same"]} for m in res["matches"]]
    return res


@app.get("/api/p2/metrics")
def p2_metrics():
    m = phase2.load_metrics()
    m["accuracy_job"] = S.acc_job
    m["status"] = _p2_status()
    return m


@app.post("/api/p2/accuracy/run")
def p2_accuracy_run():
    if S.acc_job.get("running"):
        return {"started": False, "job": S.acc_job}
    files = [f for f in (ROOT / "models" / n for n in ("yolo11n.pt", "yolo11s.pt", "yolo11m.pt")) if f.exists()]
    S.acc_job = {"running": True, "model": "", "progress": 0.0, "error": ""}

    def work():
        try:
            res = phase2.run_accuracy(files, conf=float(S.settings.get("model", "confidence", default=0.35)),
                                      on_progress=lambda m, f: S.acc_job.update(model=m, progress=round(f, 3)))
            phase2.save_metrics({"accuracy": res})
            S.acc_job.update(running=False, progress=1.0)
        except Exception as exc:
            log.exception("Accuracy run failed")
            S.acc_job.update(running=False, error=str(exc))

    threading.Thread(target=work, name="accuracy", daemon=True).start()
    return {"started": True, "job": S.acc_job}


@app.post("/api/p2/speed")
def p2_speed(body: dict = Body(...)):
    runs = []
    for r in body.get("runs", [])[:4]:
        if r.get("backend") not in ("webgpu", "wasm"):
            continue
        runs.append({k: r.get(k) for k in ("backend", "available", "fps", "frames", "seconds", "video", "note", "adapter")})
    rec = {"when": time.time(), "browser": str(body.get("browser", ""))[:300], "threads": body.get("threads"), "runs": runs}
    m = phase2.load_metrics()
    hist = ([rec] + m.get("speed_history", []))[:10]
    phase2.save_metrics({"speed": rec, "speed_history": hist})
    return rec


@app.exception_handler(Exception)
async def friendly_errors(request, exc):
    log.exception("Request failed: %s", request.url.path)
    return JSONResponse({"detail": f"Something went wrong: {exc}"}, status_code=500)


# snapshots and the dashboard files
def _mount():
    mimetypes.add_type("text/javascript", ".mjs")
    mimetypes.add_type("application/wasm", ".wasm")
    s = load_settings()
    s.snapshot_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/snapshots", StaticFiles(directory=str(s.snapshot_dir)), name="snapshots")
    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


_mount()


def run():
    import uvicorn
    s = load_settings()
    # WISEWATCH_HOST / WISEWATCH_PORT win over config.yaml: a container or a server sets them without editing files
    host = os.environ.get("WISEWATCH_HOST") or str(s.get("app", "host", default="127.0.0.1"))
    port = int(os.environ.get("WISEWATCH_PORT") or s.get("app", "port", default=8000))
    import socket
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind((host, port))
    except OSError:
        print(f"\n  Port {port} is in use. WiseWatch may already be running: open http://127.0.0.1:{port}\n"
              f"  Or change 'port: {port}' in config.yaml to {port + 1} and start again.\n")
        raise SystemExit(1)
    finally:
        probe.close()
    auth = Auth(s)
    if (host not in ("127.0.0.1", "localhost", "::1") and auth.enabled and auth.default_password
            and os.environ.get("WISEWATCH_ALLOW_DEFAULT_PASSWORD") != "1"):
        print("\n  WiseWatch will not start for other computers with the built-in password.\n"
              "  Set WISEWATCH_PASSWORD (and WISEWATCH_USERNAME) in the .env file or the environment, then start again.\n"
              "  (Only for a throw-away test: WISEWATCH_ALLOW_DEFAULT_PASSWORD=1 skips this check.)\n")
        raise SystemExit(1)
    if not auth.enabled:
        who = "  Login is switched off in config.yaml (app: login: false).\n"
    elif auth.default_password:
        who = (f"  Login: username {auth.username}, password {auth.password}\n"
               f"  Change them in the .env file (WISEWATCH_USERNAME and WISEWATCH_PASSWORD).\n")
    else:
        who = "  Login: the username and password in your .env file.\n"
    if auth.enabled:
        if auth.viewer_enabled:
            who += f"  Viewer login on: only the live cameras and live sightings ({auth.viewer_name}).\n"
        elif auth.viewer_clash:
            who += "  The viewer login is OFF: WISEWATCH_VIEWER_USERNAME is the same as the admin name.\n"
    print(f"\n  WiseWatch is starting. Open http://127.0.0.1:{port} in your browser.\n"
          f"{who}"
          f"  Keep this window open. Press Ctrl+C to stop.\n")
    uvicorn.run(app, host=host, port=port, log_level="warning", proxy_headers=True,
                forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"))


if __name__ == "__main__":
    run()
