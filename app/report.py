"""Night Report: the busiest hours and anything unusual, for the last 24 hours.

Unusual means:
  - an hour far busier than normal for that hour (compared with the days before)
  - people seen during quiet hours (late at night)
  - someone standing in one spot for a long time (loitering)
  - a sudden crowd (many people in one picture)
  - running, a possible fall, or a bag left behind (from the live checks in app/actions.py)
"""
from __future__ import annotations

import json
import time
from collections import defaultdict
from datetime import datetime

from .db import Database


def _hour_label(h: int) -> str:
    def f(x):
        x %= 24
        return f"{x % 12 or 12} {'AM' if x < 12 else 'PM'}"
    return f"{f(h)} to {f(h + 1)}"


def _parse_hours(text: str) -> tuple[int, int]:
    a, b = (text or "23:00-05:00").split("-")
    ha, ma = [int(x) for x in a.strip().split(":")]
    hb, mb = [int(x) for x in b.strip().split(":")]
    return ha * 60 + ma, hb * 60 + mb


def _in_quiet(ts: float, quiet: tuple[int, int]) -> bool:
    lt = time.localtime(ts)
    m = lt.tm_hour * 60 + lt.tm_min
    a, b = quiet
    return (a <= m < b) if a <= b else (m >= a or m < b)


def build_report(db: Database, settings, camera_names: dict, end_ts: float | None = None,
                 hours: int = 24) -> dict:
    end_ts = end_ts or time.time()
    start_ts = end_ts - hours * 3600
    cfg = lambda k, d: settings.get("night_report", k, default=d)  # noqa: E731
    quiet = _parse_hours(cfg("quiet_hours", "23:00-05:00"))
    loiter_s = float(cfg("loiter_minutes", 5)) * 60
    crowd_size = int(cfg("crowd_size", 8))
    busy_factor = float(cfg("busy_factor", 2.0))

    events = db.query("SELECT id, camera, object, colour, zone, ts, snapshot, track_uid FROM events "
                      "WHERE ts >= ? AND ts < ? ORDER BY ts", (start_ts, end_ts))

    # --- busiest hours -----------------------------------------------------------
    per_hour = defaultdict(lambda: defaultdict(int))  # hour start ts -> camera -> count
    for e in events:
        hstart = int(e["ts"] // 3600 * 3600)
        per_hour[hstart][e["camera"]] += 1
    first_hour = int(start_ts // 3600 * 3600)
    timeline = []
    h = first_hour
    while h < end_ts:
        cams = per_hour.get(h, {})
        timeline.append({"hour_ts": h, "label": datetime.fromtimestamp(h).strftime("%I %p").lstrip("0"),
                         "total": sum(cams.values()), "by_camera": dict(cams)})
        h += 3600
    top = sorted([t for t in timeline if t["total"]], key=lambda t: -t["total"])[:3]
    busiest = [{"label": _hour_label(datetime.fromtimestamp(t["hour_ts"]).hour), "hour_ts": t["hour_ts"],
                "total": t["total"],
                "camera": camera_names.get(max(t["by_camera"], key=t["by_camera"].get), "")} for t in top]

    # --- normal level per hour of day (from the 7 days before) ----------------------
    hist_start = start_ts - 7 * 86400
    hist = db.query("SELECT ts FROM events WHERE ts >= ? AND ts < ?", (hist_start, start_ts))
    hist_counts = defaultdict(lambda: defaultdict(int))  # hour of day -> day -> count
    days_with_data = set()
    for r in hist:
        lt = datetime.fromtimestamp(r["ts"])
        hist_counts[lt.hour][lt.date()] += 1
        days_with_data.add(lt.date())
    ndays = len(days_with_data)

    flags = []
    if ndays >= 2:
        for t in timeline:
            hod = datetime.fromtimestamp(t["hour_ts"]).hour
            normal = sum(hist_counts[hod].values()) / ndays
            t["normal"] = round(normal, 1)
            if t["total"] >= 8 and t["total"] >= busy_factor * max(normal, 1) and t["total"] - normal >= 5:
                flags.append({
                    "kind": "busy", "severity": "medium", "ts": t["hour_ts"],
                    "title": f"Unusually busy: {_hour_label(hod)}",
                    "detail": f"{t['total']} sightings, about {normal:.0f} is normal for this hour.",
                })

    # --- people during quiet hours ------------------------------------------------------
    late = [e for e in events if e["object"] == "person" and _in_quiet(e["ts"], quiet)]
    groups = defaultdict(list)
    for e in late:
        groups[(e["camera"], int(e["ts"] // 3600))].append(e)
    for (cam, hour), evs in sorted(groups.items(), key=lambda kv: kv[0][1]):
        people = len({e["track_uid"] for e in evs})
        when = datetime.fromtimestamp(evs[0]["ts"]).strftime("%I:%M %p").lstrip("0")
        zones = sorted({e["zone"] for e in evs if e["zone"]})
        where = ("at the " + " and the ".join(zones)) if zones else "on camera"
        flags.append({
            "kind": "late", "severity": "high", "ts": evs[0]["ts"], "event_id": evs[0]["id"],
            "snapshot": evs[0]["snapshot"],
            "title": f"{people} {'person' if people == 1 else 'people'} {where} at {when}",
            "detail": f"{camera_names.get(cam, cam)}, during quiet hours.",
        })

    # --- loitering ------------------------------------------------------------------------
    loiter = db.query(
        "SELECT * FROM tracks WHERE object='person' AND first_ts < ? AND last_ts >= ? "
        "AND (last_ts - first_ts) >= ? AND max_move < 0.15 ORDER BY first_ts", (end_ts, start_ts, loiter_s))
    for t in loiter:
        mins = (t["last_ts"] - t["first_ts"]) / 60
        when = datetime.fromtimestamp(t["first_ts"]).strftime("%I:%M %p").lstrip("0")
        where = f"at the {t['zone']}" if t["zone"] else "in one spot"
        flags.append({
            "kind": "loiter", "severity": "medium", "ts": t["first_ts"], "event_id": t["first_event"],
            "snapshot": t["snapshot"],
            "title": f"Someone stood {where} for {mins:.0f} minutes",
            "detail": f"{camera_names.get(t['camera'], t['camera'])}, from {when}.",
        })

    # --- crowds -----------------------------------------------------------------------------
    crowd_rows = db.query("SELECT camera, minute, max_people FROM stats WHERE minute >= ? AND minute < ? "
                          "AND max_people >= ? ORDER BY minute", (start_ts, end_ts, crowd_size))
    by_cam_hour = defaultdict(list)
    for r in crowd_rows:
        by_cam_hour[(r["camera"], int(r["minute"] // 3600))].append(r)
    for (cam, _), rows in sorted(by_cam_hour.items(), key=lambda kv: -max(r["max_people"] for r in kv[1]))[:3]:
        peak = max(rows, key=lambda r: r["max_people"])
        when = datetime.fromtimestamp(peak["minute"]).strftime("%I:%M %p").lstrip("0")
        flags.append({
            "kind": "crowd", "severity": "low", "ts": peak["minute"],
            "title": f"Crowd of {peak['max_people']} people at {when}",
            "detail": f"{camera_names.get(cam, cam)}.",
        })

    # --- running, falls, bags left behind ------------------------------------------------
    acts = db.query("SELECT * FROM events WHERE action IN ('fall','left_behind','running') AND ts >= ? AND ts < ? "
                    "ORDER BY ts", (start_ts, end_ts))
    running = defaultdict(list)
    for e in acts:
        cam = camera_names.get(e["camera"], e["camera"])
        when = datetime.fromtimestamp(e["ts"]).strftime("%I:%M %p").lstrip("0")
        where = f" at the {e['zone']}" if e["zone"] else ""
        if e["action"] == "running":
            running[(e["camera"], int(e["ts"] // 3600))].append(e)
            continue
        title = (f"Possible fall{where} at {when}" if e["action"] == "fall"
                 else f"{(e['colour'] + ' ') if e['colour'] else ''}{e['object']} left alone{where} at {when}".capitalize())
        flags.append({"kind": e["action"], "severity": "high", "ts": e["ts"], "event_id": e["id"],
                      "snapshot": e["snapshot"], "title": title, "detail": f"{cam}. Check the picture."})
    for (cam, _), evs in running.items():
        n = len({e["track_uid"] for e in evs})
        when = datetime.fromtimestamp(evs[0]["ts"]).strftime("%I:%M %p").lstrip("0")
        flags.append({"kind": "running", "severity": "medium", "ts": evs[0]["ts"], "event_id": evs[0]["id"],
                      "snapshot": evs[0]["snapshot"],
                      "title": f"{n} {'person' if n == 1 else 'people'} running at {when}",
                      "detail": f"{camera_names.get(cam, cam)}."})

    order = {"high": 0, "medium": 1, "low": 2}
    flags.sort(key=lambda f: (order[f["severity"]], f["ts"]))

    by_object = defaultdict(int)
    for e in events:
        by_object[e["object"]] += 1
    report = {
        "start_ts": start_ts, "end_ts": end_ts, "total": len(events),
        "by_object": dict(sorted(by_object.items(), key=lambda kv: -kv[1])),
        "by_camera": {camera_names.get(c, c): n for c, n in
                      sorted(((c, sum(1 for e in events if e["camera"] == c)) for c in {e["camera"] for e in events}),
                             key=lambda kv: -kv[1])},
        "timeline": timeline, "busiest": busiest, "flags": flags,
        "history_days": ndays,
    }
    report["message"] = message_text(report)
    return report


def message_text(r: dict) -> str:
    day = datetime.fromtimestamp(r["end_ts"]).strftime("%d %b")
    lines = [f"WiseWatch night report, {day}", f"{r['total']} sightings in the last 24 hours."]
    if r["busiest"]:
        b = r["busiest"][0]
        lines.append(f"Busiest hour: {b['label']} ({b['total']} sightings, mostly {b['camera']}).")
    if r["flags"]:
        lines.append(f"{len(r['flags'])} unusual:")
        for f in r["flags"][:5]:
            lines.append(f"- {f['title']}")
    else:
        lines.append("Nothing unusual.")
    return "\n".join(lines)


def save_report(db: Database, report: dict) -> int:
    day = datetime.fromtimestamp(report["end_ts"]).strftime("%Y-%m-%d")
    cur = db.execute("INSERT INTO reports (day, created_ts, data, message) VALUES (?,?,?,?)",
                     (day, time.time(), json.dumps(report), report["message"]))
    return int(cur.lastrowid)
