"""Three roles (operator, supervisor, admin), hashed passwords, the admin audit log, safe errors, input checks.
Everything here talks to the real web app with no model and no cameras, so it runs in seconds."""
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import hashpw, main
from app.auth import (ADMIN, DEFAULT_PASSWORD, OPERATOR, SUPERVISOR, Auth, LoginGate, hash_password, is_hash,
                      verify_password)
from app.config import load_settings
from app.db import Database
from app.protect import Protection

ROOT = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------ password hashing
def test_hash_is_salted_slow_and_checks_only_the_right_password():
    a, b = hash_password("correct horse"), hash_password("correct horse")
    assert a != b                                       # a new salt every time
    assert is_hash(a) and a.startswith("pbkdf2_sha256:")
    assert verify_password("correct horse", a) and verify_password("correct horse", b)
    assert not verify_password("Correct horse", a) and not verify_password("", a)
    assert "correct" not in a


@pytest.mark.parametrize("junk", ["", "plain", "pbkdf2_sha256:x:y:z", "pbkdf2_sha256:10:!!:??", "a:b:c:d", None])
def test_a_damaged_hash_never_raises_and_never_matches(junk):
    assert verify_password("anything", junk) is False
    assert is_hash(junk) is False


def test_production_default_is_a_slow_hash():
    import os
    old = os.environ.pop("WISEWATCH_PBKDF2_ROUNDS", None)
    try:
        assert int(hash_password("x").split(":")[1]) >= 100_000
    finally:
        if old:
            os.environ["WISEWATCH_PBKDF2_ROUNDS"] = old


def test_auth_keeps_no_plain_password_anywhere(tmp_path):
    a = Auth(username="boss", password="Sup3r-Secret-pw", supervisor_password="Sup-Secret-2", operator_password="Op-Secret-3",
             key_path=tmp_path / "k")
    dump = repr(a.users) + repr(vars(a))
    for secret in ("Sup3r-Secret-pw", "Sup-Secret-2", "Op-Secret-3"):
        assert secret not in dump
    assert not hasattr(a, "password")


def test_a_ready_made_hash_in_env_works_and_the_plain_password_is_not_needed(tmp_path):
    h = hash_password("from-the-hash-1")
    a = Auth(username="boss", password_hash=h, key_path=tmp_path / "k")
    assert a.authenticate("boss", "from-the-hash-1") == ("boss", ADMIN)
    assert a.authenticate("boss", DEFAULT_PASSWORD) is None and not a.default_password


def test_default_password_is_noticed_for_plain_and_hashed(tmp_path):
    assert Auth(key_path=tmp_path / "a").default_password
    assert Auth(password_hash=hash_password(DEFAULT_PASSWORD), key_path=tmp_path / "b").default_password
    assert not Auth(password="not-the-default", key_path=tmp_path / "c").default_password


def test_hashpw_prints_a_hash_that_verifies(capsys):
    assert hashpw.main(["a-long-password"]) == 0
    out = capsys.readouterr().out.strip()
    assert verify_password("a-long-password", out)
    assert hashpw.main(["short"]) == 1


# ------------------------------------------------------------------ roles in the gate
@pytest.fixture
def trio(tmp_path):
    return Auth(username="boss", password="boss-pass-1", supervisor_username="lead", supervisor_password="lead-pass-1",
                operator_username="guard", operator_password="guard-pass-1", secret=b"k" * 32, key_path=tmp_path / "k")


def test_three_roles_log_in_with_their_own_role(trio):
    assert trio.authenticate("boss", "boss-pass-1") == ("boss", ADMIN)
    assert trio.authenticate("LEAD", "lead-pass-1") == ("lead", SUPERVISOR)
    assert trio.authenticate("guard", "guard-pass-1") == ("guard", OPERATOR)
    assert trio.authenticate("guard", "lead-pass-1") is None and trio.authenticate("nobody", "x") is None
    assert trio.supervisor_enabled and trio.operator_enabled


def test_roles_without_a_password_have_no_login(tmp_path):
    a = Auth(username="boss", password="boss-pass-1", key_path=tmp_path / "k")
    assert not a.supervisor_enabled and not a.operator_enabled and len(a.users) == 1


def test_a_clashing_name_keeps_the_higher_role_only(tmp_path):
    a = Auth(username="same", password="boss-pass-1", supervisor_username="same", supervisor_password="x-pass-123",
             key_path=tmp_path / "k")
    assert a.authenticate("same", "boss-pass-1") == ("same", ADMIN) and a.authenticate("same", "x-pass-123") is None
    assert SUPERVISOR in a.clashes


def test_legacy_viewer_settings_still_mean_operator(tmp_path):
    a = Auth(username="boss", password="boss-pass-1", viewer_username="oldguard", viewer_password="old-pass-12", key_path=tmp_path / "k")
    assert a.authenticate("oldguard", "old-pass-12") == ("oldguard", OPERATOR)
    b = Auth(username="boss", password="boss-pass-1", viewer_password="old-pass-12", key_path=tmp_path / "k")
    assert b.authenticate("viewer", "old-pass-12") == ("viewer", OPERATOR)       # an old .env with only the password


@pytest.mark.parametrize("role,path,method,ok", [
    (ADMIN, "/api/protection", "GET", True), (ADMIN, "/api/audit", "GET", True), (ADMIN, "/api/demo", "DELETE", True),
    (SUPERVISOR, "/api/p2/ask", "GET", True), (SUPERVISOR, "/api/report/run", "POST", True),
    (SUPERVISOR, "/api/alerts/test", "POST", True), (SUPERVISOR, "/api/videos/up1", "DELETE", True),
    (SUPERVISOR, "/api/protection", "GET", False), (SUPERVISOR, "/api/audit", "GET", False),
    (SUPERVISOR, "/api/audit.csv", "GET", False), (SUPERVISOR, "/api/demo", "DELETE", False),
    (SUPERVISOR, "/api/demo/rebuild", "POST", False),
    (OPERATOR, "/api/search", "GET", True), (OPERATOR, "/api/watches", "POST", True),
    (OPERATOR, "/api/p2/ask", "GET", False), (OPERATOR, "/api/report/run", "POST", False),
    (OPERATOR, "/api/audit", "GET", False), (OPERATOR, "/api/protection", "GET", False),
    (None, "/api/search", "GET", False), ("hacker", "/api/search", "GET", False), ("", "/", "GET", False),
])
def test_what_each_role_may_do(role, path, method, ok):
    gate = LoginGate(None, lambda: None, ROOT / "static" / "login.html")
    assert gate.may(role, method, path) is ok


# ------------------------------------------------------------------ the real app
@pytest.fixture(scope="module")
def client(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("v3")
    s = load_settings()
    main.S.__init__()
    main.S.settings = s
    main.S.db = Database(tmp / "v3.db")
    main.S.camera_names = {c.id: c.name for c in s.cameras}
    from app.notify import Notifier
    from app.query import QueryParser
    from app.watch import LiveWatch
    main.S.parser = QueryParser(["person", "car"], ["gate"], [(c.id, c.name) for c in s.cameras])
    main.S.notifier = Notifier(s)
    main.S.watch = LiveWatch(s, main.S.db, main.S.parser, main.S.notifier)
    main.S.detector = None
    main.S.auth = Auth(s, username="boss", password="boss-pass-1", supervisor_username="lead",
                       supervisor_password="lead-pass-1", operator_username="guard", operator_password="guard-pass-1",
                       secret=b"v3-secret" * 4, key_path=tmp / "k")
    main.S.protect = Protection(s, log_path=tmp / "audit.jsonl")
    yield
    main.S.db.close()


def sign_in(user, pw):
    c = TestClient(main.app, raise_server_exceptions=False)
    r = c.post("/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return c


def test_me_reports_the_role_for_each_login(client):
    for user, pw, role in (("boss", "boss-pass-1", "admin"), ("lead", "lead-pass-1", "supervisor"), ("guard", "guard-pass-1", "operator")):
        assert sign_in(user, pw).get("/api/me").json()["role"] == role


def test_wrong_role_gets_403_and_the_right_role_gets_through(client):
    op, sup, adm = sign_in("guard", "guard-pass-1"), sign_in("lead", "lead-pass-1"), sign_in("boss", "boss-pass-1")
    # operator: no Ask & metrics, no report run, no audit
    assert op.get("/api/p2/status").status_code == 403
    assert op.post("/api/report/run").status_code == 403
    assert op.get("/api/audit").status_code == 403
    # supervisor: Ask & metrics and the report yes, audit and access log no
    assert sup.get("/api/p2/status").status_code == 200
    assert sup.post("/api/report/run").status_code == 200
    assert sup.get("/api/audit").status_code == 403 and sup.get("/api/protection").status_code == 403
    assert sup.get("/api/audit.csv").status_code == 403
    # admin: everything
    assert adm.get("/api/audit").status_code == 200 and adm.get("/api/protection").status_code == 200


def test_a_supervisor_manages_everybodys_watches_an_operator_only_their_own(client):
    op, sup = sign_in("guard", "guard-pass-1"), sign_in("lead", "lead-pass-1")
    mine = op.post("/api/watches", json={"text": "person at the gate"}).json()
    other = sup.post("/api/watches", json={"text": "car at the gate"}).json()
    assert {w["id"] for w in op.get("/api/watches").json()} >= {mine["id"]} and other["id"] not in {w["id"] for w in op.get("/api/watches").json()}
    assert {mine["id"], other["id"]} <= {w["id"] for w in sup.get("/api/watches").json()}
    assert op.delete(f"/api/watches/{other['id']}").status_code == 404           # not revealed
    assert sup.delete(f"/api/watches/{mine['id']}").status_code == 200           # a supervisor may remove it


# ------------------------------------------------------------------ audit log
def test_audit_log_has_user_time_and_action_and_only_admins_read_it(client):
    adm = sign_in("boss", "boss-pass-1")
    op = sign_in("guard", "guard-pass-1")
    before = time.time()
    op.post("/api/watches", json={"text": "person at the gate"})
    op.get("/api/audit")                                                         # refused, and noted
    rows = adm.get("/api/audit?limit=200").json()
    assert rows["count"] == len(rows["entries"]) > 0
    mine = [e for e in rows["entries"] if e["user"] == "guard" and e["kind"] == "action"]
    assert mine and mine[0]["ts"] >= before - 1 and "POST /api/watches" in mine[0]["target"] and mine[0]["role"] == "operator"
    assert any(e["kind"] == "denied" and e["user"] == "guard" for e in rows["entries"])
    assert any(e["kind"] == "login" and e["user"] == "boss" for e in rows["entries"])
    assert set(rows["entries"][0]) == {"ts", "user", "role", "kind", "target", "ip", "detail"}


def test_audit_log_filters_and_csv(client):
    adm = sign_in("boss", "boss-pass-1")
    only = adm.get("/api/audit?kind=login").json()["entries"]
    assert only and all(e["kind"] == "login" for e in only)
    assert all("boss" in e["user"] for e in adm.get("/api/audit?user=boss").json()["entries"])
    assert adm.get("/api/audit?q=zzzzzz-nothing").json()["count"] == 0
    csv = adm.get("/api/audit.csv")
    assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
    assert csv.text.splitlines()[0] == "time,user,role,action,target,address,detail" and "attachment" in csv.headers["content-disposition"]
    assert adm.get("/api/audit?limit=0").status_code == 422 and adm.get("/api/audit?limit=99999").status_code == 422


def test_audit_log_never_holds_passwords_or_bodies(client):
    c = TestClient(main.app)
    c.post("/login", json={"username": "guard", "password": "TOPSECRET-wrong-pw"})
    sign_in("guard", "guard-pass-1").post("/api/watches", json={"text": "person at the gate TOKEN-IN-BODY"})
    text = json.dumps(sign_in("boss", "boss-pass-1").get("/api/audit?limit=1000").json())
    assert "TOPSECRET" not in text and "TOKEN-IN-BODY" not in text and "guard-pass-1" not in text
    assert "login_failed" in text


# ------------------------------------------------------------------ errors never crash the app, never leak
def test_a_bug_gives_a_plain_500_without_internals(client):
    @main.app.get("/api/_boom")
    def boom():
        raise RuntimeError("secret path C:\\private\\file and password=hunter2")
    c = sign_in("boss", "boss-pass-1")
    r = c.get("/api/_boom")
    assert r.status_code == 500
    assert "hunter2" not in r.text and "private" not in r.text and "ref " in r.json()["detail"]
    assert c.get("/api/me").status_code == 200                                    # and the app carries on


@pytest.mark.parametrize("method,path,kw", [
    ("GET", "/api/search?q=" + "a" * 400, {}), ("GET", "/api/events?limit=-5", {}), ("GET", "/api/events?limit=abc", {}),
    ("GET", "/api/unusual?hours=99999", {}), ("GET", "/api/audit?limit=x", {}),
    ("POST", "/api/watches", {"json": [1, 2]}), ("POST", "/api/look-closer", {"json": "text"}),
    ("PUT", "/api/r1/index/" + "k" * 300, {"content": b"{}"}), ("PUT", "/api/r1/index/bad key!", {"content": b"{}"}),
    ("PUT", "/api/r1/index/ok", {"content": b"\xff\xfe not json"}), ("DELETE", "/api/videos/../../etc", {}),
    ("PATCH", "/api/watches/abc", {"json": {"active": True}}), ("PATCH", "/api/watches/1", {"json": {"active": "maybe"}}),
])
def test_bad_input_is_refused_politely_never_a_crash(client, method, path, kw):
    c = sign_in("boss", "boss-pass-1")
    r = c.request(method, path, **kw)
    assert 400 <= r.status_code < 500, (r.status_code, r.text)
    assert isinstance(r.json()["detail"], str) and "Traceback" not in r.text


def test_watch_text_is_checked(client):
    c = sign_in("guard", "guard-pass-1")
    assert c.post("/api/watches", json={"text": ""}).status_code == 400
    assert c.post("/api/watches", json={"text": "x" * 1000}).status_code == 400
    assert c.post("/api/watches", json={"text": "person at the gate"}).status_code == 200


def test_look_closer_survives_a_silly_seconds_value(client):
    c = sign_in("boss", "boss-pass-1")
    r = c.post("/api/look-closer", json={"word": "ladder", "q": "x", "seconds": "banana"})
    assert 400 <= r.status_code < 500


# ------------------------------------------------------------------ rate limits answer 429
def test_the_write_limit_answers_429_with_retry_after(client, monkeypatch):
    monkeypatch.setitem(main.S.settings.raw.setdefault("protection", {}), "rate_limit_changes_per_minute", 3)
    main.LIMITER.hits.clear()
    c = sign_in("guard", "guard-pass-1")
    codes = [c.post("/api/watches/preview", json={"text": "person"}).status_code for _ in range(3)]
    codes += [c.post("/api/watches", json={"text": "person at the gate"}).status_code for _ in range(6)]
    assert 429 in codes
    r = c.post("/api/watches", json={"text": "person at the gate"})
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1 and "Too many" in r.json()["detail"]
    other = sign_in("lead", "lead-pass-1")                                          # someone else has their own budget
    assert other.post("/api/watches", json={"text": "car at the gate"}).status_code == 200


def test_five_wrong_passwords_pause_the_login_with_429(client):
    c = TestClient(main.app)
    codes = [c.post("/login", json={"username": "boss", "password": f"wrong-{i}"}).status_code for i in range(7)]
    assert codes[:5] == [401] * 5 and codes[5] == 429
    main.S.auth.failures.clear()


# ------------------------------------------------------------------ secrets and sensitive fields
def test_api_answers_never_carry_secrets(client):
    adm = sign_in("boss", "boss-pass-1")
    blob = " ".join(adm.get(p).text for p in ("/api/me", "/api/status", "/api/protection", "/api/audit", "/api/live"))
    for needle in ("boss-pass-1", "lead-pass-1", "guard-pass-1", "pbkdf2", "v3-secret", "CALLMEBOT_APIKEY", "TELEGRAM_BOT_TOKEN"):
        assert needle not in blob, needle


def test_env_file_is_ignored_by_git_and_docker():
    assert ".env" in (ROOT / ".gitignore").read_text().split() or any(l.strip() in (".env", ".env*") for l in (ROOT / ".gitignore").read_text().splitlines())
    assert any(l.strip().startswith(".env") and not l.strip().endswith("example") for l in (ROOT / ".dockerignore").read_text().splitlines())


def test_session_cookie_is_httponly_and_samesite(client):
    r = TestClient(main.app).post("/login", json={"username": "boss", "password": "boss-pass-1"})
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "boss-pass-1" not in cookie


# ------------------------------------------------------------------ the main flow, start to finish, across the three roles
def test_main_flow_operator_supervisor_admin_then_sign_out(client):
    main.LIMITER.hits.clear()
    op, sup, adm = sign_in("guard", "guard-pass-1"), sign_in("lead", "lead-pass-1"), sign_in("boss", "boss-pass-1")
    # the operator works the dashboard
    assert op.get("/api/me").json() == {"user": "guard", "role": "operator", "login": True, "default_password": False}
    assert op.get("/api/search?q=person").status_code == 200
    w = op.post("/api/watches", json={"text": "person at the gate"}).json()
    assert w["owner"] == "guard"
    assert op.get("/api/p2/metrics").status_code == 403                      # wrong role
    # the supervisor sees and runs what the operator cannot
    assert w["id"] in {x["id"] for x in sup.get("/api/watches").json()}
    assert sup.post("/api/report/run").status_code == 200 and sup.get("/api/p2/metrics").status_code == 200
    assert sup.get("/api/audit").status_code == 403
    # the admin reads who did what
    log = adm.get("/api/audit?limit=500").json()["entries"]
    who = {(e["user"], e["kind"]) for e in log}
    assert ("guard", "action") in who and ("guard", "denied") in who and ("lead", "action") in who and ("lead", "denied") in who
    assert "guard,operator" in adm.get("/api/audit.csv").text.replace(" ", "") or "guard" in adm.get("/api/audit.csv").text
    # signing out ends the session
    assert op.get("/logout", follow_redirects=False).status_code == 303
    assert op.get("/api/me").status_code == 401


def test_supervisor_and_operator_never_see_camera_error_text_or_the_public_address(client):
    for user, pw in (("lead", "lead-pass-1"), ("guard", "guard-pass-1")):
        st = sign_in(user, pw).get("/api/status").json()
        assert all("error" not in c and "problem" in c for c in st["cameras"]) and st["public_url"] == ""


def test_a_hash_in_env_wins_over_a_plain_password_and_a_damaged_one_stops_the_start(tmp_path, monkeypatch):
    monkeypatch.setenv("WISEWATCH_PASSWORD", "the-plain-one")
    monkeypatch.setenv("WISEWATCH_PASSWORD_HASH", hash_password("the-hashed-one"))
    a = Auth(username="boss", key_path=tmp_path / "k")
    assert a.authenticate("boss", "the-hashed-one") and not a.authenticate("boss", "the-plain-one")
    monkeypatch.setenv("WISEWATCH_PASSWORD_HASH", "pbkdf2_sha256:cut-off")
    with pytest.raises(ValueError, match="damaged"):      # never a silent fall back to the starting password
        Auth(username="boss", key_path=tmp_path / "k")
