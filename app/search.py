"""Search: "person with a black bag after 6 PM" -> matching moments in recorded footage.

Two places can be searched, and they are kept apart on purpose:
  scope "live"    the cameras (and the sample history that stands in for their past days)
  scope "videos"  the videos you uploaded yourself
Every result carries a confidence (how sure the detector was that it is what we say it is).
"""
from __future__ import annotations

from .db import Database
from .query import QueryParser, describe, event_matches, item_matches

COMPANION_SECONDS = 10
SCOPES = ("all", "live", "videos")
HIGH, MEDIUM = 0.70, 0.45        # confidence bands shown as High / Medium / Low


def level(conf: float | None) -> str:
    """'high', 'medium' or 'low' for a 0..1 confidence (None counts as low)."""
    c = conf or 0.0
    return "high" if c >= HIGH else "medium" if c >= MEDIUM else "low"


def scope_sql(scope: str | None, upload_ids, alias: str = "") -> tuple[str, list]:
    """The SQL condition (and its values) that keeps only one scope. 'all' / None keeps everything.
    An uploaded video can never leak into 'live', and live cameras never into 'videos'."""
    a = f"{alias}." if alias else ""
    ids = sorted(upload_ids or [])
    if scope == "videos":
        return f"{a}source = 'upload'", []
    if scope == "live":
        if ids:
            return f"{a}source IN ('live','demo') AND {a}camera NOT IN ({','.join('?' * len(ids))})", ids
        return f"{a}source IN ('live','demo')", []
    return "", []


def in_scope(row: dict, scope: str | None, upload_ids) -> bool:
    """The same rule as scope_sql, for a row already in memory (used by the picture-embedding search)."""
    if scope == "videos":
        return row.get("source") == "upload"
    if scope == "live":
        return row.get("source") in ("live", "demo") and row.get("camera") not in (upload_ids or ())
    return True


def confidence_of(ev: dict) -> float | None:
    """The track's average detector confidence when we have it, else the confidence of that one sighting."""
    c = ev.get("track_conf")
    if c is None:
        c = ev.get("conf")
    return None if c is None else round(float(c), 3)


def search(db: Database, parser: QueryParser, text: str, limit: int = 60, scope: str | None = None,
           camera: str | None = None, min_conf: float = 0.0, sort: str = "newest", upload_ids=()) -> dict:
    rule = parser.parse(text or "")
    items = rule.get("items") or []

    where, params = [], []
    sc_sql, sc_params = scope_sql(scope, upload_ids, "e")
    if sc_sql:
        where.append(sc_sql); params += sc_params
    if rule.get("start_ts"):
        where.append("e.ts >= ?"); params.append(rule["start_ts"])
    if rule.get("end_ts"):
        where.append("e.ts <= ?"); params.append(rule["end_ts"])
    if camera:                                  # picked from the list: beats a camera named in the words
        where.append("e.camera = ?"); params.append(camera)
        rule["camera"] = camera
    elif rule.get("camera"):
        where.append("e.camera = ?"); params.append(rule["camera"])
    if rule.get("zone"):
        where.append("e.zone = ?"); params.append(rule["zone"])
    primary = items[0] if items else None
    if primary and primary.get("objects"):
        where.append(f"e.object IN ({','.join('?' * len(primary['objects']))})"); params += primary["objects"]
    if primary and primary.get("action"):
        where.append("e.action = ?"); params.append(primary["action"])
    if rule.get("plate") or rule.get("plate_any"):
        where.append("e.plate IS NOT NULL")
    for tag in rule.get("tags") or []:
        where.append("e.tags LIKE ?"); params.append(f"%,{tag},%")
    if primary and primary.get("colour"):
        where.append("e.colour = ?"); params.append(primary["colour"])
    best = "COALESCE(t.conf, e.conf)"
    if min_conf and min_conf > 0:
        where.append(f"{best} >= ?"); params.append(float(min_conf))
    order = f"{best} DESC, e.ts DESC" if sort == "confident" else "e.ts DESC"
    sql = ("SELECT e.*, t.conf AS track_conf FROM events e LEFT JOIN tracks t ON t.track_uid = e.track_uid"
           + (" WHERE " + " AND ".join(where) if where else "") + f" ORDER BY {order} LIMIT 5000")
    rows = db.query(sql, params)

    results, seen_tracks = [], set()
    for ev in rows:
        if not event_matches(rule, ev, item=primary):
            continue
        companions = []
        ok = True
        for item in items[1:]:
            near = db.query(
                "SELECT * FROM events WHERE camera=? AND ts BETWEEN ? AND ? AND id != ? ORDER BY ABS(ts - ?) LIMIT 50",
                (ev["camera"], ev["ts"] - COMPANION_SECONDS, ev["ts"] + COMPANION_SECONDS, ev["id"], ev["ts"]),
            )
            match = next((n for n in near if item_matches(item, n)), None)
            if match is None:
                ok = False
                break
            companions.append(match)
        if not ok:
            continue
        key = ev.get("track_uid") or f"e{ev['id']}"
        if key in seen_tracks:
            continue  # one object walking through two zones = one result
        seen_tracks.add(key)
        ev["with"] = companions
        ev["confidence"] = confidence_of(ev)
        ev["confidence_level"] = level(ev["confidence"])
        results.append(ev)
        if len(results) >= limit:
            break

    hint = None
    look_closer = None
    if not results and rule.get("tags"):
        look_closer = rule["tags"][0]
        hint = (f"No tracked sighting is tagged \"{look_closer}\" yet. Look closer scans recent pictures "
                f"for it with the wider object list (less sure than the main model).")
    elif not results and rule.get("plate"):
        hint = (f"No plate like {rule['plate']} has been read. Plates are only read when they are big and "
                f"sharp enough in the picture.")
    elif not results and min_conf and min_conf > 0 and items:
        hint = "Nothing reaches that confidence. Lower the minimum confidence to see weaker matches."
    elif not results and rule.get("unknown"):
        hint = "I did not understand: " + ", ".join(rule["unknown"][:5]) + ". Try words like person, bike, car, bag, red, main gate, after 6 PM."
    elif not items and not rule.get("zone") and not rule.get("camera") and rule.get("after") is None and not rule.get("start_ts"):
        hint = "Showing the latest events. Try: white car in the parking, or person on the lawn after 6 PM."
    return {"query": text, "rule": rule, "understood": describe(rule), "count": len(results),
            "results": results, "hint": hint, "look_closer": look_closer, "scope": scope or "all"}
