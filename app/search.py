"""Search: "person with a black bag after 6 PM" -> matching moments in recorded footage."""
from __future__ import annotations

from .db import Database
from .query import QueryParser, describe, event_matches, item_matches

COMPANION_SECONDS = 10


def search(db: Database, parser: QueryParser, text: str, limit: int = 60) -> dict:
    rule = parser.parse(text or "")
    items = rule.get("items") or []

    where, params = [], []
    if rule.get("start_ts"):
        where.append("ts >= ?"); params.append(rule["start_ts"])
    if rule.get("end_ts"):
        where.append("ts <= ?"); params.append(rule["end_ts"])
    if rule.get("camera"):
        where.append("camera = ?"); params.append(rule["camera"])
    if rule.get("zone"):
        where.append("zone = ?"); params.append(rule["zone"])
    primary = items[0] if items else None
    if primary and primary.get("objects"):
        where.append(f"object IN ({','.join('?' * len(primary['objects']))})"); params += primary["objects"]
    if primary and primary.get("action"):
        where.append("action = ?"); params.append(primary["action"])
    if rule.get("plate") or rule.get("plate_any"):
        where.append("plate IS NOT NULL")
    for tag in rule.get("tags") or []:
        where.append("tags LIKE ?"); params.append(f"%,{tag},%")
    if primary and primary.get("colour"):
        where.append("colour = ?"); params.append(primary["colour"])
    sql = "SELECT * FROM events" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY ts DESC LIMIT 5000"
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
    elif not results and rule.get("unknown"):
        hint = "I did not understand: " + ", ".join(rule["unknown"][:5]) + ". Try words like person, bike, car, bag, red, main gate, after 6 PM."
    elif not items and not rule.get("zone") and not rule.get("camera") and rule.get("after") is None and not rule.get("start_ts"):
        hint = "Showing the latest events. Try: white car in the parking, or person on the lawn after 6 PM."
    return {"query": text, "rule": rule, "understood": describe(rule), "count": len(results),
            "results": results, "hint": hint, "look_closer": look_closer}
