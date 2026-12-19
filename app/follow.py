"""Follow: pick one sighting and see the same person's likely path from camera to camera.

This is a best guess, not face recognition. We match on what the object is,
its colour, and whether the time gap fits walking between neighbouring cameras.
"""
from __future__ import annotations

from .db import Database


def _score(a: dict, b: dict, gap: float, max_gap: float) -> float:
    s = 1.0 - min(abs(gap), max_gap) / max_gap * 0.6
    if a.get("colour") and b.get("colour"):
        s += 0.4 if a["colour"] == b["colour"] else -1.0
    return s


def follow(db: Database, settings, event_id: int, camera_names: dict, hops: int = 4) -> dict:
    ev = db.event(event_id)
    if not ev:
        raise LookupError("That sighting no longer exists.")
    track = db.one("SELECT * FROM tracks WHERE track_uid=?", (ev["track_uid"],)) or {
        "track_uid": ev["track_uid"], "camera": ev["camera"], "object": ev["object"], "colour": ev["colour"],
        "first_ts": ev["ts"], "last_ts": ev["ts"], "snapshot": ev["snapshot"], "first_event": ev["id"],
    }
    max_gap = float(settings.get("follow", "max_gap_seconds", default=180))
    neighbours = {c.id: (c.neighbours or [o.id for o in settings.cameras if o.id != c.id]) for c in settings.cameras}

    def step(cur: dict, forward: bool, used: set) -> dict | None:
        cams = neighbours.get(cur["camera"], [])
        if not cams:
            return None
        ph = ",".join("?" * len(cams))
        if forward:
            rows = db.query(
                f"SELECT * FROM tracks WHERE camera IN ({ph}) AND object=? AND first_ts BETWEEN ? AND ? LIMIT 200",
                (*cams, cur["object"], cur["last_ts"] - 5, cur["last_ts"] + max_gap))
            gap = lambda r: r["first_ts"] - cur["last_ts"]  # noqa: E731
        else:
            rows = db.query(
                f"SELECT * FROM tracks WHERE camera IN ({ph}) AND object=? AND last_ts BETWEEN ? AND ? LIMIT 200",
                (*cams, cur["object"], cur["first_ts"] - max_gap, cur["first_ts"] + 5))
            gap = lambda r: cur["first_ts"] - r["last_ts"]  # noqa: E731
        best, best_s = None, 0.5
        for r in rows:
            if r["track_uid"] in used:
                continue
            sc = _score(cur, r, gap(r), max_gap)
            if sc > best_s:
                best, best_s = r, sc
        if best:
            best = dict(best)
            best["match"] = round(min(1.0, best_s / 1.4), 2)
        return best

    used = {track["track_uid"]}
    path = [dict(track, match=1.0, picked=True)]
    cur = track
    for _ in range(hops):
        nxt = step(cur, True, used)
        if not nxt:
            break
        used.add(nxt["track_uid"]); path.append(nxt); cur = nxt
    cur = track
    for _ in range(hops):
        prv = step(cur, False, used)
        if not prv:
            break
        used.add(prv["track_uid"]); path.insert(0, prv); cur = prv

    for p in path:
        p["camera_name"] = camera_names.get(p["camera"], p["camera"])
        p["seconds"] = round((p["last_ts"] or p["first_ts"]) - p["first_ts"], 1)
    return {"event": ev, "path": path, "cameras_visited": len({p["camera"] for p in path})}
