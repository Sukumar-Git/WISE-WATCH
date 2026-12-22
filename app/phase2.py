"""Phase 2 (MC-2): R1 timeline storage and R2 "ask in words", accuracy, speed and re-identification.

R1  The browser builds the detection index of each recording (YOLO11n in ONNX Runtime Web) and keeps
    it in IndexedDB. A copy is also kept here in SQLite, so another browser on this computer can reuse it.
R2  - Text search: CLIP ViT-B/32 (DataComp weights, Ultralytics TorchScript build) turns every tracked
      object's picture into a 512-number embedding. A typed sentence is embedded the same way, and the
      closest pictures win.
    - Accuracy: precision and recall of the detector on 200 hand-labelled frames (PASCAL VOC 2007 test).
    - Speed: the browser measures frames per second with WebGPU and with WebAssembly and sends it here.
    - Re-identification: the CLIP embedding of a person's picture, compared with people seen on other
      cameras and in other clips.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import re
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np

from . import gpu
from .config import ROOT
from .search import level

log = logging.getLogger("wisewatch.phase2")

MODEL_DIR = ROOT / "models"
CLIP_FILE = MODEL_DIR / "clip_b32_datacomp.ts"
CLIP_URL = "https://github.com/ultralytics/assets/releases/download/v8.4.0/clip_b32_datacomp.ts"
CLIP_SHA256 = "ffd6ea9ca4cd53831eae55a60168eb5cf97ddbb8d53bed17d8bf063d42c1d8b1"      # a model file can run code: load only this one
CLIP_NAME = "CLIP ViT-B/32 (DataComp, Ultralytics build)"
EVAL_DIR = ROOT / "data" / "eval" / "voc200"
METRICS_FILE = ROOT / "data" / "metrics.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS clip_embeds (
    track_uid TEXT PRIMARY KEY, event_id INTEGER, camera TEXT, object TEXT, source TEXT, ts REAL,
    snap_key TEXT, crop BLOB, frame BLOB
);
CREATE INDEX IF NOT EXISTS idx_clip_obj ON clip_embeds(object);
CREATE TABLE IF NOT EXISTS r1_index (
    key TEXT PRIMARY KEY, name TEXT, model TEXT, created REAL, size INTEGER, data BLOB
);
"""


# ---------------------------------------------------------------- metrics file
_mlock = threading.Lock()


def load_metrics() -> dict:
    try:
        return json.loads(METRICS_FILE.read_text())
    except Exception:
        return {}


def save_metrics(update: dict) -> dict:
    with _mlock:
        m = load_metrics()
        m.update(update)
        METRICS_FILE.parent.mkdir(parents=True, exist_ok=True)
        METRICS_FILE.write_text(json.dumps(m, indent=1))
        return m


# ---------------------------------------------------------------- CLIP
class Clip:
    """Loads CLIP once (downloads the 303 MB file the first time) and embeds text and pictures."""

    def __init__(self, path: Path = CLIP_FILE, url: str = CLIP_URL, sha256: str = CLIP_SHA256):
        self.path, self.url, self.sha256 = path, url, sha256
        self.state = "ready_to_load" if path.exists() else "missing"
        self.progress = 0.0
        self.error = ""
        self.model = None
        self.device = "cpu"
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self):
        """Download (if needed) and load, in the background. Safe to call many times."""
        if self.model is not None or (self._thread and self._thread.is_alive()):
            return
        self._thread = threading.Thread(target=self._prepare, name="clip-load", daemon=True)
        self._thread.start()

    def _prepare(self):
        try:
            if not self.path.exists():
                self.state = "downloading"
                self._download()
            self.state = "loading"
            import torch
            from .detector import pick_device
            dev = pick_device()
            try:
                m, self.device = self._load(f"cuda:{dev}" if dev.isdigit() else dev)
            except Exception as exc:
                if dev == "cpu" or not gpu.is_gpu_error(exc):
                    raise
                log.warning("CLIP could not be loaded on the graphics card (%s): it uses the processor", str(exc)[:200])
                m, self.device = self._load("cpu")
            self.model = m
            try:  # throw-away runs, so the first real question is not the slow one. TorchScript optimises itself during
                # the first runs of each input shape, and a question is always 3 sentences (see Embedder.ask)
                from .cliptok import tokenize
                with self._lock, torch.inference_mode():
                    words = torch.from_numpy(tokenize(["warm up", "a CCTV photo of warm up", "a security camera picture of warm up"]))
                    for _ in range(3):
                        gpu.run(self, lambda: self.model(words.to(self.device)).cpu())
                    gpu.run(self, lambda: self.model.encode_image(torch.zeros(1, 3, 224, 224, device=self.device)).cpu())
            except Exception:
                log.debug("CLIP warm-up skipped", exc_info=True)
            self.state = "ready"
            log.info("CLIP loaded from %s", self.path)
        except Exception as exc:  # shown in the dashboard
            self.state, self.error = "error", str(exc)
            log.exception("CLIP could not be loaded")

    def _load(self, device: str):
        import torch
        loader = getattr(torch.jit, "_serialization").load
        return loader(str(self.path), map_location=device).float().eval(), device

    def to_cpu(self):
        """The graphics card failed (see gpu.py)."""
        self.model, self.device = self._load("cpu")

    def _download(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".part")
        log.info("Downloading CLIP (about 300 MB, once) from %s", self.url)
        with urllib.request.urlopen(self.url, timeout=60) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done, digest = 0, hashlib.sha256()
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                self.progress = done / total if total else 0.0
        if digest.hexdigest() != self.sha256:
            tmp.unlink(missing_ok=True)
            raise RuntimeError("The downloaded CLIP model is damaged or was changed, so it was not used. Restart WiseWatch to try again.")
        tmp.replace(self.path)

    @property
    def ready(self) -> bool:
        return self.model is not None

    def encode_text(self, texts: list[str]) -> np.ndarray:
        import torch
        from .cliptok import tokenize
        with self._lock, torch.inference_mode():
            words = torch.from_numpy(tokenize(texts))
            v = gpu.run(self, lambda: self.model(words.to(self.device)).float().cpu().numpy())
        return _norm(v)

    def encode_images(self, images) -> np.ndarray:
        """images: list of RGB PIL images."""
        import torch
        arr = np.stack([np.asarray(im.convert("RGB").resize((224, 224), 2), dtype=np.float32) / 255.0 for im in images])
        x = torch.from_numpy(arr).permute(0, 3, 1, 2).contiguous()
        with self._lock, torch.inference_mode():
            v = gpu.run(self, lambda: self.model.encode_image(x.to(self.device)).float().cpu().numpy())
        return _norm(v)


def _norm(v: np.ndarray) -> np.ndarray:
    return v / (np.linalg.norm(v, axis=1, keepdims=True) + 1e-9)


def _blob(v: np.ndarray) -> bytes:
    return v.astype(np.float16).tobytes()


def _vec(b: bytes) -> np.ndarray:
    return np.frombuffer(b, dtype=np.float16).astype(np.float32)


def crop_box(img, x: float, y: float, w: float, h: float, pad: float = 0.12, min_px: int = 48):
    """Centre x, y and size w, h are fractions of the picture."""
    W, H = img.size
    bw, bh = w * W * (1 + 2 * pad), h * H * (1 + 2 * pad)
    bw, bh = max(bw, min_px), max(bh, min_px)
    x1, y1 = max(0, x * W - bw / 2), max(0, y * H - bh / 2)
    x2, y2 = min(W, x * W + bw / 2), min(H, y * H + bh / 2)
    return img.crop((int(x1), int(y1), int(x2), int(y2)))


# ---------------------------------------------------------------- embeddings of every tracked object
class Embedder:
    """Keeps clip_embeds filled: one row per tracked object (its best picture)."""

    def __init__(self, db, clip: Clip, snapshot_dir: Path):
        self.db, self.clip, self.snap_dir = db, clip, Path(snapshot_dir)
        self.db.ensure_schema(SCHEMA)
        self._cache: dict[str, tuple[bytes, bytes]] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_batch_ms = 0.0
        self.per_image_ms = 0.0
        self._mat = None  # cached matrix for searching
        self._mat_n = -1
        self._mat_max = 0
        self._mat_lock = threading.RLock()
        self._meta: dict = {}

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="clip-embed", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        tidied = False
        while not self._stop.is_set():
            if self.clip.ready and not tidied:
                self.tidy()
                self._matrix()  # build the search table now, so the first question is quick
                tidied = True
            try:
                n = self.step() if self.clip.ready else 0
            except Exception:
                log.exception("Embedding step failed")
                n = 0
            # CLIP shares the CPU with the cameras: small steps, with a rest between them
            self._stop.wait(1.0 if n else 4.0)

    def pending(self) -> int:
        r = self.db.one("SELECT COUNT(*) AS n FROM tracks t WHERE t.snapshot IS NOT NULL AND NOT EXISTS "
                        "(SELECT 1 FROM clip_embeds c WHERE c.track_uid = t.track_uid)")
        return int(r["n"]) if r else 0

    def done(self) -> int:
        r = self.db.one("SELECT COUNT(*) AS n FROM clip_embeds")
        return int(r["n"]) if r else 0

    def tidy(self):
        """Keep vectors of pictures we know, and drop rows whose event is gone (the demo week is rebuilt
        at every start, which gives its events new numbers)."""
        for r in self.db.query("SELECT snap_key, crop, frame FROM clip_embeds WHERE crop IS NOT NULL"):
            self._cache.setdefault(r["snap_key"], (r["crop"], r["frame"]))
        self.db.execute("DELETE FROM clip_embeds WHERE event_id IS NULL OR NOT EXISTS (SELECT 1 FROM events e "
                        "WHERE e.id = clip_embeds.event_id AND e.track_uid = clip_embeds.track_uid)")
        self._mat = None

    def step(self, batch: int = 64) -> int:
        """Embed up to `batch` new tracked objects. Returns how many were added."""
        from PIL import Image
        tracks = self.db.query(
            "SELECT t.track_uid, t.camera, t.object, t.source, t.snapshot AS tsnap FROM tracks t "
            "WHERE t.snapshot IS NOT NULL AND NOT EXISTS (SELECT 1 FROM clip_embeds c WHERE c.track_uid = t.track_uid) "
            "ORDER BY t.first_ts DESC LIMIT ?", (batch,))
        best = {}
        if tracks:
            uids = [t["track_uid"] for t in tracks]
            evs = self.db.query(f"SELECT id, track_uid, ts, snapshot, conf, x, y, w, h FROM events WHERE snapshot IS NOT NULL "
                                f"AND track_uid IN ({','.join('?' * len(uids))})", uids)
            want = {t["track_uid"]: t["tsnap"] for t in tracks}
            for e in evs:
                rank = (e["snapshot"] == want[e["track_uid"]], e["conf"] or 0)
                if e["track_uid"] not in best or rank > best[e["track_uid"]][0]:
                    best[e["track_uid"]] = (rank, e)
        rows = []
        for t in tracks:
            e = best.get(t["track_uid"], (None, {"id": None, "ts": None, "snapshot": None, "x": None}))[1]
            rows.append({**t, **{k: e.get(k) for k in ("id", "ts", "snapshot", "x", "y", "w", "h")}})
        if not rows:
            self._matrix()      # all caught up: add the new pictures to the search table now, not during the next question
            return 0
        todo = {}
        for ev in rows:
            if ev.get("x") is None:
                ev["key"] = None
                continue
            ev["key"] = f"{ev['snapshot']}|{ev['x']:.3f},{ev['y']:.3f},{ev['w']:.3f},{ev['h']:.3f}"
            if ev["key"] not in self._cache:
                todo[ev["key"]] = ev
        for i in range(0, len(todo), 16):  # 16 pictures (32 images) at a time
            images, keys = [], []
            for key, ev in list(todo.items())[i:i + 16]:
                try:
                    img = Image.open(self.snap_dir / ev["snapshot"]).convert("RGB")
                except Exception:
                    self._cache[key] = (b"", b"")
                    continue
                images += [crop_box(img, ev["x"], ev["y"], ev["w"], ev["h"]), img]
                keys.append(key)
            if images:
                t0 = time.perf_counter()
                vecs = self.clip.encode_images(images)
                ms = (time.perf_counter() - t0) * 1000
                self.last_batch_ms, self.per_image_ms = ms, ms / len(images)
                for j, key in enumerate(keys):
                    self._cache[key] = (_blob(vecs[2 * j]), _blob(vecs[2 * j + 1]))
        vals = []
        for ev in rows:
            crop, frame = self._cache.get(ev["key"], (b"", b"")) if ev["key"] else (b"", b"")
            vals.append((ev["track_uid"], ev["id"], ev["camera"], ev["object"], ev["source"], ev["ts"],
                         ev["key"], crop or None, frame or None))
        with self.db._lock:
            self.db.conn.executemany(
                "INSERT OR REPLACE INTO clip_embeds (track_uid, event_id, camera, object, source, ts, snap_key, crop, frame) "
                "VALUES (?,?,?,?,?,?,?,?,?)", vals)
            self.db.conn.commit()
        return len(rows)

    _MATRIX_SQL = (
        "SELECT c.track_uid, c.event_id, c.camera, c.object, c.source, c.ts, c.snap_key, c.crop, c.frame, "
        "e.colour AS colour, e.zone AS zone, COALESCE(t.conf, e.conf) AS det_conf "
        "FROM clip_embeds c LEFT JOIN events e ON e.id = c.event_id LEFT JOIN tracks t ON t.track_uid = c.track_uid "
        "WHERE c.crop IS NOT NULL")

    @staticmethod
    def _vectors(rows):
        """crop and frame vectors of these rows as two float32 matrices."""
        if all(len(r["crop"]) == len(rows[0]["crop"]) == len(r["frame"]) for r in rows):
            # every vector has the same size: turn them all into numbers in one go (much quicker than one by one)
            crop = np.frombuffer(b"".join(r["crop"] for r in rows), dtype=np.float16).reshape(len(rows), -1).astype(np.float32)
            frame = np.frombuffer(b"".join(r["frame"] for r in rows), dtype=np.float16).reshape(len(rows), -1).astype(np.float32)
        else:
            crop = np.stack([_vec(r["crop"]) for r in rows])
            frame = np.stack([_vec(r["frame"]) for r in rows])
        return crop, frame

    @staticmethod
    def _facts(rows):
        """The same facts as plain arrays, so a question can pick a scope / object / colour in one vectorised step."""
        meta = {k: np.array([r.get(k) or "" for r in rows], dtype=str)    # "" = not known
                for k in ("camera", "object", "source", "colour", "zone")}
        meta["det"] = np.array([0.5 if r.get("det_conf") is None else float(r["det_conf"]) for r in rows])
        return meta

    def _matrix(self):
        """The search table. Built once, then only the newly embedded objects are added to it: rebuilding
        75,000 rows on every new camera sighting made every question take ten seconds."""
        with self._mat_lock:
            n = self.done()
            if self._mat is not None and self._mat_n == n:
                return self._mat
            if self._mat is not None and self._mat[0] and n > self._mat_n:   # an empty table has nothing to add to
                newer = self.db.one("SELECT COUNT(*) AS n FROM clip_embeds WHERE rowid > ?", (self._mat_max,))["n"]
                if newer == n - self._mat_n:                # rows were only added: append them
                    fresh = self.db.query(self._MATRIX_SQL + " AND c.rowid > ?", (self._mat_max,))
                    top = self.db.one("SELECT MAX(rowid) AS m FROM clip_embeds")["m"] or self._mat_max
                    if fresh:
                        rows0, crop0, frame0 = self._mat
                        crop1, frame1 = self._vectors(fresh)
                        for r in fresh:
                            r.pop("crop"), r.pop("frame")
                        meta1 = self._facts(fresh)
                        self._meta = {k: np.concatenate([self._meta[k], meta1[k]]) for k in meta1}
                        self._mat = (rows0 + fresh, np.vstack([crop0, crop1]), np.vstack([frame0, frame1]))
                    self._mat_n, self._mat_max = n, top
                    return self._mat
            # first time, or rows were removed (nightly clean-up, tidy): build it all again
            rows = self.db.query(self._MATRIX_SQL)
            top = (self.db.one("SELECT MAX(rowid) AS m FROM clip_embeds") or {}).get("m") or 0
            if not rows:
                self._mat, self._mat_n, self._mat_max = ([], np.zeros((0, 512)), np.zeros((0, 512))), n, top
                self._meta = {}
                return self._mat
            crop, frame = self._vectors(rows)
            for r in rows:
                r.pop("crop"), r.pop("frame")
            self._meta = self._facts(rows)
            self._mat, self._mat_n, self._mat_max = (rows, crop, frame), n, top
            return self._mat

    # ---- R2: ask in words
    def ask(self, text: str, limit: int = 24, camera_words: dict[str, str] | None = None, scope: str | None = None,
            camera: str | None = None, upload_ids=(), rule: dict | None = None, zones=(), min_match: float = 0.3) -> dict:
        """Rank tracked objects for a sentence.

        1. CLIP (picture-and-words embeddings) gives every picture a similarity to the sentence.
        2. The detector's facts sharpen it: when the words name a thing (bike, car, dog) only objects the detector
           saw as that thing are ranked (CLIP on small CCTV crops alone puts people first for "dog"); a colour and
           a place named in the words add a lift.
        3. Each result gets a `match` confidence (0..1) = how sure the detector is x how well it agrees with the
           colour and place asked for x how strongly CLIP prefers the picture. Free words the detector does not
           know ("tripod") rest on CLIP alone, so they are capped lower."""
        text = (text or "").strip()
        if not text:
            return {"results": [], "ms": 0, "searched": 0, "found": 0, "scope": scope or "all", "notes": []}
        t0 = time.perf_counter()
        prompts = [text, f"a CCTV photo of {text}", f"a security camera picture of {text}"]
        q = self.clip.encode_text(prompts).mean(axis=0)
        q /= np.linalg.norm(q) + 1e-9
        t_text = (time.perf_counter() - t0) * 1000
        rows, crop, frame = self._matrix()
        base = {"scope": scope or "all", "notes": [], "facts": {}}
        if not rows:
            return {**base, "results": [], "ms": round(t_text, 1), "searched": 0, "found": 0}
        meta = self._meta
        upload_ids = set(upload_ids or ())
        n = len(rows)

        # --- 1. only the place being searched: live cameras, or your own videos, or one camera/video
        src, cam = meta["source"], meta["camera"]
        if scope == "videos":
            mask = src == "upload"
        elif scope == "live":
            mask = np.isin(src, ["live", "demo"]) & ~np.isin(cam, list(upload_ids))
        else:
            mask = np.ones(n, bool)
        if camera:
            mask = mask & (cam == camera)
        in_pool = int(mask.sum())

        # --- 2. what the words say, in the detector's terms
        first = ((rule or {}).get("items") or [{}])[0]
        alts = first.get("alts") or []
        objs = list(dict.fromkeys(list(first.get("objects") or []) + [o for a in alts for o in a.get("objects") or []]))
        colour = None if alts else first.get("colour")        # "red car or blue car": no single colour to favour
        notes, class_filtered = [], False
        if objs:
            om = mask & np.isin(meta["object"], objs)
            if om.any():
                mask, class_filtered = om, True
            else:
                notes.append({"code": "none_detected", "word": first.get("word") or objs[0]})
        words = set(re.findall(r"[a-z]+", text.lower()))
        generic = {"the", "camera", "cam", "near", "in", "at", "on"}
        not_zone = (rule or {}).get("not_zone")                # "not in the parking" must not favour the parking
        asked_zones = [z for z in zones if (set(z.lower().split()) - generic) & words and z.lower() != not_zone]
        asked_cams = [c for c, name in (camera_words or {}).items() if (set(name.lower().split()) - generic) & words]
        place_asked = bool(asked_zones or asked_cams)
        idx = np.flatnonzero(mask)
        if idx.size == 0:
            return {**base, "results": [], "ms": round((time.perf_counter() - t0) * 1000, 1), "text_ms": round(t_text, 1),
                    "searched": in_pool, "found": 0, "notes": notes}

        sim = (0.65 * (crop @ q) + 0.35 * (frame @ q))[idx]
        det = meta["det"][idx]
        col_have = meta["colour"][idx] != ""
        col_ok = (meta["colour"][idx] == colour) if colour else np.zeros(idx.size, bool)
        place_ok = (np.isin(meta["zone"][idx], asked_zones) | np.isin(cam[idx], asked_cams)) if place_asked \
            else np.zeros(idx.size, bool)
        rank = sim + 0.05 * det + (0.06 * col_ok if colour else 0) + (0.04 * place_ok if place_asked else 0)

        # --- 3. match confidence
        lo = float(np.percentile(sim, 50))
        hi = float(np.percentile(sim, 99.5)) if idx.size > 20 else float(sim.max())
        rel = np.clip((sim - lo) / max(hi - lo, 1e-3), 0, 1)             # how much CLIP prefers it within this pool
        if class_filtered:
            match = det * (0.7 + 0.3 * rel)
        else:
            match = 0.6 * np.clip((sim - 0.20) / 0.10, 0, 1) * (0.5 + 0.5 * rel)
        if colour:
            match = match * np.where(col_ok, 1.0, np.where(col_have, 0.6, 0.85))
        if place_asked:
            match = match * np.where(place_ok, 1.0, 0.85)
        match = np.clip(match, 0, 0.99)

        order = np.argsort(-rank)
        seen, out = set(), []
        found = int((match >= min_match).sum())
        for j in order:
            if match[j] < min_match:
                continue
            r = rows[int(idx[j])]
            # the demo week and the looping sample videos repeat the same picture: show each one once
            dup = (r["camera"], r["object"], round(float(rank[j]), 3))
            if r["snap_key"] in seen or dup in seen:
                continue
            seen.update((r["snap_key"], dup))
            out.append({**r, "score": round(float(rank[j]), 4), "match": round(float(match[j]), 3),
                        "match_level": level(float(match[j])), "confidence": round(float(det[j]), 3),
                        "confidence_level": level(float(det[j]))})
            if len(out) >= limit:
                break
        if colour and class_filtered and out and not any(r.get("colour") == colour for r in out[:5]):
            notes.append({"code": "colour_differs", "colour": colour})
        if not out and not notes:
            notes.append({"code": "weak", "best": round(float(match.max()), 3)})
        ms = (time.perf_counter() - t0) * 1000
        return {**base, "results": out, "ms": round(ms, 1), "text_ms": round(t_text, 1), "searched": in_pool,
                "found": found, "notes": notes,
                "facts": {"objects": objs, "colour": colour, "places": sorted(set(asked_zones) | {
                    (camera_words or {}).get(c, c) for c in asked_cams})},
                "boosted_cameras": sorted(asked_cams)}

    # ---- R2: re-identification
    def people(self, limit: int = 60) -> list[dict]:
        rows, crop, _ = self._matrix()
        ppl = [r for r in rows if r["object"] == "person"]
        seen, out = set(), []
        for r in sorted(ppl, key=lambda r: (r["source"] == "demo", -(r["ts"] or 0))):
            if r["snap_key"] in seen:
                continue
            seen.add(r["snap_key"])
            out.append(r)
            if len(out) >= limit:
                break
        return out

    def reid(self, track_uid: str, limit: int = 8, threshold: float = 0.85) -> dict:
        rows, crop, _ = self._matrix()
        idx = next((i for i, r in enumerate(rows) if r["track_uid"] == track_uid), None)
        if idx is None:
            return {"query": None, "matches": []}
        me = rows[idx]
        sims = crop @ crop[idx]
        cand = [i for i, r in enumerate(rows)
                if r["object"] == "person" and r["snap_key"] != me["snap_key"]
                and (r["camera"] != me["camera"] or r["source"] != me["source"])]
        cand.sort(key=lambda i: -sims[i])
        seen, out = set(), []
        for i in cand:
            r = rows[i]
            s = float(sims[i])
            dup = (r["camera"], round(s, 3))
            if r["snap_key"] in seen or dup in seen:
                continue
            seen.update((r["snap_key"], dup))
            out.append({**r, "similarity": round(s, 4), "likely_same": s >= threshold})
            if len(out) >= limit:
                break
        return {"query": me, "matches": out, "threshold": threshold}


# ---------------------------------------------------------------- R1: detection indexes kept on this computer
def _r1_schema(db):
    db.ensure_schema(SCHEMA)
    if not any(c["name"] == "owner" for c in db.query("SELECT name FROM pragma_table_info('r1_index')")):
        db.execute("ALTER TABLE r1_index ADD COLUMN owner TEXT")       # who saved it; empty for indexes from before this


def r1_owner(db, key: str) -> tuple[bool, str | None]:
    """(is there an index with this key, who saved it)"""
    _r1_schema(db)
    r = db.one("SELECT owner FROM r1_index WHERE key = ?", (key,))
    return r is not None, r["owner"] if r else None


def r1_put(db, key: str, name: str, model: str, data: bytes, owner: str | None = None):
    _r1_schema(db)
    db.execute("INSERT OR REPLACE INTO r1_index (key, name, model, created, size, data, owner) VALUES (?,?,?,?,?,?,?)",
               (key, name, model, time.time(), len(data), gzip.compress(data, 5), owner))


def r1_get(db, key: str) -> bytes | None:
    db.ensure_schema(SCHEMA)
    r = db.one("SELECT data FROM r1_index WHERE key = ?", (key,))
    return gzip.decompress(r["data"]) if r else None


def r1_list(db) -> list[dict]:
    db.ensure_schema(SCHEMA)
    return db.query("SELECT key, name, model, created, size FROM r1_index ORDER BY created DESC")


# ---------------------------------------------------------------- R2: accuracy on 200 labelled frames
def _iou(a, b) -> float:
    x1, y1, x2, y2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


def score_frames(frames: list[dict], preds: list[list[dict]], iou_thr: float = 0.5) -> dict:
    """Standard VOC-style matching at one confidence threshold.
    frames[i]["boxes"]: [{"cls", "box": [x1,y1,x2,y2], "difficult"}]; preds[i]: [{"cls", "box", "conf"}].
    A prediction is a true positive when it overlaps an unmatched label of the same class by IoU >= 0.5.
    Predictions on "difficult" labels count as neither right nor wrong (the VOC rule)."""
    per = {}
    for fr, pr in zip(frames, preds):
        gts = fr["boxes"]
        used = [False] * len(gts)
        for c in {g["cls"] for g in gts if not g["difficult"]}:
            per.setdefault(c, {"tp": 0, "fp": 0, "fn": 0})
        for p in sorted(pr, key=lambda p: -p["conf"]):
            st = per.setdefault(p["cls"], {"tp": 0, "fp": 0, "fn": 0})
            best, bi = iou_thr, -1
            for j, g in enumerate(gts):
                if g["cls"] != p["cls"] or used[j]:
                    continue
                v = _iou(p["box"], g["box"])
                if v >= best:
                    best, bi = v, j
            if bi < 0:
                st["fp"] += 1
            elif gts[bi]["difficult"]:
                used[bi] = True  # ignored
            else:
                used[bi] = True
                st["tp"] += 1
        for j, g in enumerate(gts):
            if not used[j] and not g["difficult"]:
                per[g["cls"]]["fn"] += 1
    tot = {k: sum(v[k] for v in per.values()) for k in ("tp", "fp", "fn")}

    def pr(d):
        p = d["tp"] / (d["tp"] + d["fp"]) if d["tp"] + d["fp"] else 0.0
        r = d["tp"] / (d["tp"] + d["fn"]) if d["tp"] + d["fn"] else 0.0
        return {**d, "precision": round(p, 4), "recall": round(r, 4)}

    return {"overall": pr(tot), "per_class": {c: pr(v) for c, v in sorted(per.items())}}


def run_accuracy(model_files: list[Path], conf: float = 0.35, eval_dir: Path = EVAL_DIR, on_progress=None) -> dict:
    from ultralytics import YOLO
    from .detector import pick_device
    device = pick_device()
    meta = json.loads((eval_dir / "labels.json").read_text())
    frames = meta["frames"]
    keep = set(meta["classes"])
    results = []
    for mf in model_files:
        model = YOLO(str(mf))
        names = {int(k): str(v).lower() for k, v in model.names.items()}
        preds, t0 = [], time.perf_counter()
        for i, fr in enumerate(frames):
            r = model.predict(str(eval_dir / fr["file"]), conf=conf, imgsz=640, device=device, verbose=False)[0]
            b = r.boxes.cpu().numpy()
            preds.append([{"cls": names[int(c)], "box": [float(v) for v in xy], "conf": float(s)}
                          for xy, c, s in zip(b.xyxy, b.cls, b.conf) if names[int(c)] in keep])
            if on_progress:
                on_progress(mf.name, (i + 1) / len(frames))
        secs = time.perf_counter() - t0
        res = score_frames(frames, preds)
        results.append({"model": mf.stem, **res, "frames": len(frames), "seconds": round(secs, 1),
                        "fps_server_cpu": round(len(frames) / secs, 2)})
    n_boxes = sum(1 for f in frames for b in f["boxes"] if not b["difficult"])
    return {"when": time.time(), "confidence": conf, "iou": 0.5, "frames": len(frames), "labelled_boxes": n_boxes,
            "source": meta["source"], "rule": meta["rule"], "classes": meta["classes"], "models": results}


# ---------------------------------------------------------------- R2: how good is searching by words?
TEXT_QUERIES = {   # detector class -> the words a guard would type
    "person": ["a person", "people walking"],
    "car": ["a car", "a car parked on the road"],
    "bicycle": ["a bicycle", "a bike"],
    "motorcycle": ["a motorbike", "a scooter"],
    "bus": ["a bus", "a large bus"],
}


def _average_precision(hits: list[bool]) -> float:
    """Mean of the precision at every right answer in a ranked list (1.0 = every right one is on top)."""
    good, total = 0, 0.0
    for i, h in enumerate(hits, 1):
        if h:
            good += 1
            total += good / i
    return total / good if good else 0.0


def run_text_eval(clip: Clip, eval_dir: Path = EVAL_DIR, k: int = 10, on_progress=None) -> dict:
    """Searching by words, measured. The same 200 hand-labelled frames: for each query (words), rank all 200
    frames by CLIP similarity and check the top k against the human labels. precision@k = how many of the top
    k really contain that thing; AP = how early the right frames come."""
    from PIL import Image
    meta = json.loads((eval_dir / "labels.json").read_text())
    frames = meta["frames"]
    t0 = time.perf_counter()
    vecs = []
    for i in range(0, len(frames), 16):
        imgs = [Image.open(eval_dir / f["file"]).convert("RGB") for f in frames[i:i + 16]]
        vecs.append(clip.encode_images(imgs))
        if on_progress:
            on_progress(min(1.0, (i + 16) / len(frames)))
    emb = np.concatenate(vecs)
    out = []
    for cls, phrases in TEXT_QUERIES.items():
        if cls not in meta["classes"]:
            continue
        truth = np.array([any(b["cls"] == cls and not b["difficult"] for b in f["boxes"]) for f in frames])
        for words in phrases:
            q = clip.encode_text([words, f"a CCTV photo of {words}"]).mean(axis=0)
            q /= np.linalg.norm(q) + 1e-9
            order = np.argsort(-(emb @ q))
            hits = [bool(truth[j]) for j in order]
            out.append({"query": words, "class": cls, "positives": int(truth.sum()),
                        "precision_at_k": round(sum(hits[:k]) / k, 3), "ap": round(_average_precision(hits), 3)})
    return {"when": time.time(), "frames": len(frames), "k": k, "queries": out,
            "mean_precision_at_k": round(float(np.mean([q["precision_at_k"] for q in out])), 3),
            "mean_ap": round(float(np.mean([q["ap"] for q in out])), 3),
            "seconds": round(time.perf_counter() - t0, 1), "source": meta["source"]}
