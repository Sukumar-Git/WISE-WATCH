"""Search: "person with a black bag after 6 PM" -> matching moments in recorded footage.

Two places can be searched, and they are kept apart on purpose:
  scope "live"    the cameras (and the sample history that stands in for their past days)
  scope "videos"  the videos you uploaded yourself
Every result carries a confidence (how sure the detector was that it is what we say it is).
"""
from __future__ import annotations

from .db import Database
from .query import QueryParser, describe, event_matches, has_forbidden_companion, item_matches

COMPANION_SECONDS = 10
SCOPES = ("all", "live", "videos")
HIGH, MEDIUM = 0.70, 0.45        # confidence bands shown as High / Medium / Low
# Below this a match is usually a false alarm (a rock or a shadow seen as a "dog"), so Search hides it by default
# and offers "Show weaker matches". Animals are confused most, so they need more.
RELIABLE_DEFAULT = 0.50
RELIABLE_BY_OBJECT = {"dog": 0.60, "cat": 0.60, "person": 0.45, "bicycle": 0.45, "backpack": 0.45}


def reliable_conf(obj: str | None) -> float:
    return RELIABLE_BY_OBJECT.get(obj or "", RELIABLE_DEFAULT)


# An animal "seen" again and again in the same spot without moving is a rock, a bin or a shadow, not an animal.
ANIMALS = ("dog", "cat")
GHOST_CELL, GHOST_MIN_TRACKS, GHOST_MAX_MOVE = 0.05, 10, 0.05


def background_spots(db: Database) -> set[tuple[str, str, int, int]]:
    """(camera, animal, column, row) cells where at least GHOST_MIN_TRACKS still 'animals' were tracked."""
    # events, not tracks: an event's x,y is the same point that search later compares against
    rows = db.query(f"SELECT e.camera, e.object, e.x, e.y, e.track_uid FROM events e JOIN tracks t "
                    f"ON t.track_uid = e.track_uid WHERE e.object IN ({','.join('?' * len(ANIMALS))}) "
                    f"AND t.max_move < ?", [*ANIMALS, GHOST_MAX_MOVE])
    seen: dict[tuple, set] = {}
    for r in rows:
        if r["x"] is None or r["y"] is None:
            continue
        k = (r["camera"], r["object"], int(r["x"] / GHOST_CELL), int(r["y"] / GHOST_CELL))
        seen.setdefault(k, set()).add(r["track_uid"])
    spots = set()
    for (cam, obj, cx, cy) in seen:                  # a spot also counts its eight neighbouring cells
        near = set().union(*(seen.get((cam, obj, cx + dx, cy + dy), set()) for dx in (-1, 0, 1) for dy in (-1, 0, 1)))
        if len(near) >= GHOST_MIN_TRACKS:
            spots.add((cam, obj, cx, cy))
    return spots


def is_background_spot(spots, ev: dict) -> bool:
    if ev.get("object") not in ANIMALS or ev.get("x") is None or ev.get("y") is None:
        return False
    cx, cy = int(ev["x"] / GHOST_CELL), int(ev["y"] / GHOST_CELL)
    return any((ev["camera"], ev["object"], cx + dx, cy + dy) in spots for dx in (-1, 0, 1) for dy in (-1, 0, 1))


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
           camera: str | None = None, min_conf: float | None = None, sort: str = "newest", upload_ids=()) -> dict:
    """min_conf None = hide the weak matches (default); 0 = show everything; a number = that minimum for all."""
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
    if rule.get("not_zone"):
        where.append("(e.zone IS NULL OR e.zone != ?)"); params.append(rule["not_zone"])
    primary = items[0] if items else None
    specs = ([primary] + list(primary.get("alts") or [])) if primary else []   # "red car or blue car"
    objs = {o for s in specs for o in s.get("objects") or []}
    if specs and objs and all(s.get("objects") for s in specs):
        where.append(f"e.object IN ({','.join('?' * len(objs))})"); params += sorted(objs)
    if primary and primary.get("action"):
        where.append("e.action = ?"); params.append(primary["action"])
    if rule.get("plate") or rule.get("plate_any"):
        where.append("e.plate IS NOT NULL")
    for tag in rule.get("tags") or []:
        where.append("e.tags LIKE ?"); params.append(f"%,{tag},%")
    if primary and primary.get("colour") and not primary.get("alts"):
        where.append("e.colour = ?"); params.append(primary["colour"])
    best = "COALESCE(t.conf, e.conf)"
    explicit = min_conf is not None
    if explicit and min_conf > 0:
        where.append(f"{best} >= ?"); params.append(float(min_conf))
    order = f"{best} DESC, e.ts DESC" if sort == "confident" else "e.ts DESC"
    sql = ("SELECT e.*, t.conf AS track_conf FROM events e LEFT JOIN tracks t ON t.track_uid = e.track_uid"
           + (" WHERE " + " AND ".join(where) if where else "") + f" ORDER BY {order} LIMIT 5000")
    rows = db.query(sql, params)

    spots = None

    def is_weak(e: dict) -> bool:
        """Too unsure to trust (or a fixed background spot) unless the person asked to see everything."""
        nonlocal spots
        if explicit or e.get("action"):
            return False
        conf = confidence_of(e)
        if conf is not None and conf < reliable_conf(e.get("object")):
            return True
        if e.get("object") in ANIMALS:
            if spots is None:
                spots = background_spots(db)                       # only worked out when an animal turns up
            return is_background_spot(spots, e)
        return False

    results, seen_tracks, weak = [], set(), set()
    for ev in rows:
        if not event_matches(rule, ev, item=primary):
            continue
        if is_weak(ev):
            weak.add(ev.get("track_uid") or f"e{ev['id']}")        # counted, not shown
            continue
        companions = []
        ok = True
        for item in items[1:]:
            near = db.query(
                "SELECT * FROM events WHERE camera=? AND ts BETWEEN ? AND ? AND id != ? ORDER BY ABS(ts - ?) LIMIT 50",
                (ev["camera"], ev["ts"] - COMPANION_SECONDS, ev["ts"] + COMPANION_SECONDS, ev["id"], ev["ts"]),
            )
            match = next((n for n in near if item_matches(item, n) and not is_weak(n)), None)
            if match is None:
                ok = False
                break
            companions.append(match)
        if not ok or has_forbidden_companion(db, rule, ev):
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
    hidden_weak = len(weak - seen_tracks)
    if not results and hidden_weak and not rule.get("tags"):
        hint = (f"Nothing sure enough. {hidden_weak} weak match{'es' if hidden_weak != 1 else ''} hidden: the camera "
                f"was under about 50% sure of them, and weak ones are often false alarms (a rock or shadow seen as "
                f"a dog). You can still show them.")
    elif not results and rule.get("tags"):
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
    elif results and rule.get("unknown"):
        hint = ("These results ignore " + ", ".join(f'"{w}"' for w in rule["unknown"][:5])
                + ", which I did not understand. Try words like person, bike, car, bag, red, main gate, after 6 PM.")
    elif not items and not rule.get("zone") and not rule.get("not_zone") and not rule.get("camera") \
            and rule.get("after") is None and not rule.get("start_ts"):
        hint = "Showing the latest events. Try: white car in the parking, or person on the lawn after 6 PM."
    return {"query": text, "rule": rule, "understood": describe(rule), "count": len(results),
            "results": results, "hint": hint, "look_closer": look_closer, "scope": scope or "all",
            "hidden_weak": hidden_weak}
