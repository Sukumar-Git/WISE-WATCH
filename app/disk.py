"""Keeps the pictures of live sightings from filling the disk.

  storage.max_pictures_gb   when they take more than this, the oldest go first (with their sightings)
  storage.keep_free_gb      when the disk has less than this left, the oldest go too, but never the last 24 hours:
                            something else may be filling the disk, and deleting everything would not help
  below STOP_FREE           no new pictures are saved, so the database can still write. Sightings are still recorded.

Sample history, uploaded videos and saved moments are never touched, and do not count towards the limit.
"""
from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path

log = logging.getLogger("wisewatch.disk")

GB = 1024 ** 3
STOP_FREE = GB
ROOM = 0.9              # clean up to 90% of the limit, so it does not run again for every new picture
TOO_NEW = 600           # seconds: a picture this new may not have its sighting in the database yet
KEEP_WHEN_LOW = 86400   # a full disk never costs the last 24 hours
_lock = threading.Lock()


def free_bytes(folder: Path) -> int:
    return shutil.disk_usage(folder).free


def has_room(folder: Path) -> bool:
    try:
        return free_bytes(folder) >= STOP_FREE
    except OSError:
        return True     # cannot tell: carry on as normal


def live_pictures(root: Path, cameras) -> list[tuple[float, int, str]]:
    """(time, size, path under root) of every picture of these cameras, oldest first."""
    out = []
    for cam in cameras:
        try:
            with os.scandir(root / cam) as files:
                for f in files:
                    if f.name.endswith(".jpg"):
                        st = f.stat()
                        out.append((st.st_mtime, st.st_size, f"{cam}/{f.name}"))
        except OSError:
            continue
    return sorted(out)


def remove(root: Path, files) -> int:
    """Delete these pictures, and nothing outside the pictures folder or in the sample history."""
    root, n = root.resolve(), 0
    for rel in files:
        p = (root / rel).resolve()
        if root in p.parents and not rel.startswith("sample/"):
            try:
                p.unlink()
                n += 1
            except OSError:
                pass    # already gone, or open in another program: the next clean-up tries again
    return n


def trim(db, root: Path, cameras, max_bytes: float = 0, keep_free: float = 0, now: float | None = None) -> dict:
    """Delete the oldest live sightings and pictures if there is too much. `cameras`: ids of live cameras only."""
    now = now or time.time()
    with _lock:
        # saved moments stay whatever happens: counted here, they would look like freed space, or cost newer pictures their place
        kept = {r["snapshot"] for r in db.query("SELECT e.snapshot FROM saved s JOIN events e ON e.id = s.event_id")}
        pics = [p for p in live_pictures(root, cameras) if p[2] not in kept]
        total, free = sum(p[1] for p in pics), free_bytes(root)
        out = {"bytes": total, "free": free, "removed": 0}
        over = total - max_bytes * ROOM if max_bytes and total > max_bytes else 0
        low = keep_free - free if free < keep_free else 0
        cutoff, gone = None, 0
        for ts, size, _ in pics:
            if ts > now - TOO_NEW or not (gone < over or (gone < low and ts < now - KEEP_WHEN_LOW)):
                break
            cutoff, gone = ts, gone + size
        if cutoff is None:
            return out
        stale = db.purge_before(cutoff, "live")
        used = {r["snapshot"] for t in ("events", "tracks")
                for r in db.query(f"SELECT DISTINCT snapshot FROM {t} WHERE snapshot IS NOT NULL")}
        # also pictures whose sighting is already gone: otherwise they would count for ever, and cost newer ones their place
        stale = set(stale) | {rel for ts, _, rel in pics if ts <= cutoff and rel not in used}
        out["removed"] = remove(root, stale)
        sizes = {rel: size for _, size, rel in pics}
        out["bytes"] = total - sum(sizes.get(rel, 0) for rel in stale if not (root / rel).exists())
        out["free"] = free_bytes(root)
        if out["removed"]:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            log.info("Pictures took %.1f GB, %.1f GB free: removed the %d oldest", total / GB, free / GB, out["removed"])
        return out
