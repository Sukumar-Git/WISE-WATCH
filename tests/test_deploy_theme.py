"""Deploy-readiness and theme checks. Fast: no model, no camera."""
import re
import sqlite3
from pathlib import Path

import numpy as np
import pytest

from app.db import Database
from app.main import _SmartGzip
from app.auth import LoginGate
from tests.test_auth import ROOT, auth, call, gate, inner_app, login  # noqa: F401  (fixtures)

STATIC = ROOT / "static"


# ---------------------------------------------------------------- deploy
def test_healthz_needs_no_login_and_shows_nothing_private(gate):
    status, h, body = call(gate, "/healthz")
    assert status == 200 and body == b'{"ok": true}'


def test_cookie_is_secure_behind_https_only(gate):
    _, h, _ = login(gate)
    assert "Secure" not in h["set-cookie"][0]
    import json
    body = json.dumps({"username": "admin", "password": "s3cret-pass"}).encode()
    _, h, _ = call(gate, "/login", "POST", body, {"content-type": "application/json", "x-forwarded-proto": "https"})
    assert "; Secure" in h["set-cookie"][0] and "HttpOnly" in h["set-cookie"][0]


def test_gzip_only_for_text_never_for_streams_or_media():
    g = _SmartGzip(inner_app)
    for path in ("/", "/login", "/static/app.js", "/static/style.css", "/api/events"):
        assert g.wanted(path), path
    for path in ("/api/cameras/cam1/stream", "/api/cameras/cam1/frame.jpg", "/media/cam1", "/ws",
                 "/static/fonts/InterVariable.woff2", "/static/r1/models/yolo11n.onnx", "/snapshots/a.jpg"):
        assert not g.wanted(path), path


def test_container_files_exist_and_point_at_the_health_check():
    assert "/healthz" in (ROOT / "Dockerfile").read_text()
    assert "WISEWATCH_HOST" in (ROOT / "docker-compose.yml").read_text()
    ignore = (ROOT / ".dockerignore").read_text()
    assert ".env" in ignore and "data/session.key" in ignore     # secrets never go into an image


def test_busy_dashboard_queries_have_indexes(tmp_path):
    db = Database(tmp_path / "t.db")
    have = {r[1] for r in db.conn.execute("SELECT * FROM sqlite_master WHERE type='index'")}
    for name in ("idx_events_obj_ts", "idx_events_cover", "idx_tracks_follow_first", "idx_tracks_follow_last",
                 "idx_tracks_obj_ts"):
        assert name in have, name


# ---------------------------------------------------------------- the search table grows without a rebuild
def test_search_table_adds_new_rows_without_rebuilding(tmp_path):
    from app.phase2 import Embedder
    db = Database(tmp_path / "t.db")
    emb = Embedder(db, None, tmp_path)

    def add(uid, vec):
        with db._lock:
            db.conn.execute("INSERT OR REPLACE INTO clip_embeds (track_uid, event_id, camera, object, source, ts, snap_key, crop, frame)"
                            " VALUES (?,?,?,?,?,?,?,?,?)", (uid, None, "cam1", "person", "live", 1.0, uid,
                                                            vec.astype(np.float16).tobytes(), vec.astype(np.float16).tobytes()))
            db.conn.commit()

    assert emb._matrix()[0] == []          # asked on a first start, before anything is embedded: must not break later asks
    add("a", np.ones(512)); add("b", np.ones(512) * 2)
    rows, crop, _ = emb._matrix()
    assert len(rows) == 2
    first_rows = rows
    add("c", np.ones(512) * 3)
    rows, crop, frame = emb._matrix()
    assert [r["track_uid"] for r in rows] == ["a", "b", "c"] and crop.shape == (3, 512) and frame.shape == (3, 512)
    assert rows[:2] == first_rows and len(emb._meta["object"]) == 3          # appended, not rebuilt
    db.execute("DELETE FROM clip_embeds WHERE track_uid='a'")
    rows, crop, _ = emb._matrix()                                             # a removal still rebuilds
    assert [r["track_uid"] for r in rows] == ["b", "c"] and crop.shape == (2, 512)


# ---------------------------------------------------------------- theme
def test_every_page_loads_the_theme_script_before_the_styles_paint():
    for page in ("index.html", "login.html"):
        html = (STATIC / page).read_text(encoding="utf-8")
        assert '<script src="/static/boot.js"></script>' in html, page


def test_boot_script_understands_light_dark_and_system():
    js = (STATIC / "boot.js").read_text(encoding="utf-8")
    for needle in ("ww-theme", "prefers-color-scheme: dark", "dataset.theme", "themePref", '"system"'):
        assert needle in js, needle


def test_dark_palette_overrides_every_colour_the_light_one_defines():
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    root = re.search(r":root \{(.*?)\n\}", css, re.S).group(1)
    dark = re.search(r'html\[data-theme="dark"\] \{(.*?)\n\}', css, re.S).group(1)
    light_vars = set(re.findall(r"(--[a-z0-9-]+):", root))
    dark_vars = set(re.findall(r"(--[a-z0-9-]+):", dark))
    layout = {"--r-1", "--r-2", "--r-3", "--r-4", "--side-w", "--top-h", "--pad", "--ease", "--spring", "--font", "--mono"}
    assert light_vars - layout - dark_vars == set()
    assert "color-scheme: dark" in dark


def test_theme_choice_is_in_the_settings_menu_and_translated():
    js = (STATIC / "access.js").read_text(encoding="utf-8")
    assert 'radioGroup("theme"' in js and '"system"' in js
    for lang in ("hi", "te"):
        d = (STATIC / "i18n" / f"{lang}.js").read_text(encoding="utf-8")
        assert '"Theme":' in d and '"Dark":' in d and '"Light":' in d and '"System":' in d


# ---------------------------------------------------------------- audit trail and rate limit (R4)
def test_rate_limiter_counts_a_minute_and_forgives_after():
    from app.guard import RateLimiter
    now = [0.0]
    lim = RateLimiter(lambda: {"write": 3, "heavy": 0}, clock=lambda: now[0])
    assert [lim.check("a", "write") for _ in range(3)] == [0, 0, 0]
    wait = lim.check("a", "write")
    assert 1 <= wait <= 61
    assert lim.check("b", "write") == 0                  # someone else has their own budget
    assert all(lim.check("a", "heavy") == 0 for _ in range(50))   # 0 = no limit
    now[0] = 61
    assert lim.check("a", "write") == 0


def test_only_changes_and_expensive_reads_are_counted():
    from app.guard import kind_of
    assert kind_of("POST", "/api/watches") == "write" and kind_of("DELETE", "/api/videos/x") == "write"
    assert kind_of("GET", "/api/search") == "heavy" and kind_of("POST", "/api/look-closer") == "heavy"
    assert kind_of("GET", "/api/live/feed") is None and kind_of("GET", "/api/events") is None
    assert kind_of("PUT", "/api/r1/index/abc") == "write" and kind_of("POST", "/login") is None     # saving fills the disk: limited


def _guarded(limit=2):
    from app.guard import Guard, RateLimiter
    log = []
    audit = lambda *a: log.append(a)    # noqa: E731
    inner = Guard(inner_app, RateLimiter(lambda: {"write": limit, "heavy": 0}), audit)
    return inner, log


def test_changes_are_audited_without_the_request_body_and_get_429_when_too_many():
    g, log = _guarded(limit=2)
    hdr = {"content-type": "application/json"}
    for _ in range(2):
        assert call(g, "/api/watches", "POST", b'{"password": "hunter2"}', hdr)[0] == 200
    status, h, body = call(g, "/api/watches", "POST", b"{}", hdr)
    assert status == 429 and h["retry-after"] and b"Too many" in body
    assert [e[2] for e in log] == ["action", "action", "rate_limited"]
    assert log[0][3] == "POST /api/watches" and "hunter2" not in repr(log)
    assert call(g, "/api/events")[0] == 200 and len(log) == 3          # plain reading is not an action


def test_sign_ins_and_refusals_reach_the_audit_log(auth):
    events = []
    gate = LoginGate(inner_app, lambda: auth, ROOT / "static" / "login.html", on_event=lambda *a: events.append(a))
    login(gate, pw="wrong")
    login(gate)
    call(gate, "/logout")
    assert [e[2] for e in events] == ["login_failed", "login", "logout"]
    assert "wrong" not in repr(events)




# ---------------------------------------------------------------- first-run tour (R5.4)
def test_tour_has_at_most_five_steps_can_be_replayed_and_is_translated():
    js = (STATIC / "onboarding.js").read_text(encoding="utf-8")
    steps = re.findall(r'\{ icon: "[^"]*", title: "([^"]+)", body: "([^"]+)"', js)
    assert 1 <= len(steps) <= 5
    assert 'id="tourBtn"' in (STATIC / "index.html").read_text(encoding="utf-8")
    assert '/static/onboarding.js' in (STATIC / "index.html").read_text(encoding="utf-8")
    for lang in ("hi", "te"):
        d = (STATIC / "i18n" / f"{lang}.js").read_text(encoding="utf-8")
        for title, body in steps:
            assert f'"{title}":' in d and f'"{body}":' in d, (lang, title)
        for word in ("Next", "Back", "Skip", "Done", "Step {n} of {total}", "Replay the tour"):
            assert f'"{word}":' in d, (lang, word)


def test_static_files_are_revalidated_so_updates_show_at_once():
    from fastapi.testclient import TestClient
    from app import main
    r = TestClient(main.app).get("/static/boot.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"


# ---------------------------------------------------------------- the user's dashboard
def test_overview_tells_users_about_videos_and_hides_ask_from_them():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="ovVideoList"' in html and 'id="ovAddVideo"' in html          # videos and "Add a video" on the Overview
    assert re.search(r'id="tab-ask"[^>]*data-sup', html)                     # the Ask & metrics menu item is for supervisors and admins
    assert re.search(r'id="tab-audit"[^>]*data-admin', html)                 # the audit log is admin-only
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'TABS.splice(at, 1)' in js                                        # and out of the keys and the Ctrl K list
    css = (STATIC / "access.css").read_text(encoding="utf-8")
    assert 'html:not([data-role="admin"]) [data-admin]' in css
    assert '[data-role="supervisor"]) [data-sup]' in css
