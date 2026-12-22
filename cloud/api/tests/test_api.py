from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

NOW = datetime.now(timezone.utc)


def report(n=1, start=0, **over):
    return {"interval": 60,
            "cameras": [{"id": "cam1", "name": "Gate", "online": True}],
            "alerts": [{"id": f"box:e{i}", "kind": "running", "title": f"Running {i}", "camera": "Gate", "zone": "main gate",
                        "at": (NOW - timedelta(minutes=i)).isoformat()} for i in range(start, start + n)],
            "hourly": [{"camera": "cam1", "hour": NOW.isoformat(), "sightings": 5, "max_people": 2}], **over}


def send(cloud, key, body):
    return cloud.client().post("/v1/ingest", json=body, headers={"Authorization": f"Bearer {key}"})


@pytest.fixture
def acme(cloud):
    owner = cloud.company("Acme", "owner@acme.com")
    site = owner.post("/api/sites", json={"name": "Shop 1"}).json()
    return owner, site


# --- alerts coming in ---------------------------------------------------------------------------------
def test_a_report_shows_up_on_the_dashboard(cloud, acme):
    owner, site = acme
    before = owner.get("/api/overview").json()
    assert before["sites"][0]["online"] is False
    assert send(cloud, site["key"], report(3)).status_code == 200
    o = owner.get("/api/overview").json()
    assert o["sites"][0]["online"] is True and o["sites"][0]["cameras_online"] == 1
    assert o["open_alerts"] == 3 and o["alerts_last_day"] == 3
    assert len(o["hours"]) == 24 and o["hours"][-1]["sightings"] == 5
    a = owner.get("/api/alerts").json()["alerts"]
    assert [x["title"] for x in a] == ["Running 0", "Running 1", "Running 2"] and a[0]["site"] == "Shop 1"


def test_sending_twice_stores_once_and_hours_never_shrink(cloud, acme):
    owner, site = acme
    send(cloud, site["key"], report(3))
    smaller = report(4, hourly=[{"camera": "cam1", "hour": NOW.isoformat(), "sightings": 1, "max_people": 0}])
    assert send(cloud, site["key"], smaller).status_code == 200
    assert len(owner.get("/api/alerts").json()["alerts"]) == 4
    assert owner.get("/api/overview").json()["hours"][-1]["sightings"] == 5


def test_a_site_goes_offline_and_its_cameras_with_it(cloud, acme):
    owner, site = acme
    send(cloud, site["key"], report())
    cloud.sql("UPDATE sites SET last_seen_at = now() - interval '170 seconds'")
    assert owner.get("/api/sites").json()["sites"][0]["online"] is True
    cloud.sql("UPDATE sites SET last_seen_at = now() - interval '190 seconds'")
    s = owner.get("/api/sites").json()["sites"][0]
    assert s["online"] is False and s["cameras"] == [{"name": "Gate", "online": False}]


def test_a_removed_camera_disappears(cloud, acme):
    owner, site = acme
    send(cloud, site["key"], report())
    send(cloud, site["key"], report(cameras=[{"id": "cam2", "name": "Yard", "online": True}]))
    assert [c["name"] for c in owner.get("/api/sites").json()["sites"][0]["cameras"]] == ["Yard"]
    assert send(cloud, site["key"], report(cameras=[])).status_code == 200
    assert owner.get("/api/sites").json()["sites"][0]["cameras"] == []


def test_wrong_old_and_deleted_keys_are_refused(cloud, acme):
    owner, site = acme
    assert send(cloud, "ww_wrong", report()).status_code == 401
    assert cloud.client().post("/v1/ingest", json=report()).status_code == 401
    new = owner.post(f"/api/sites/{site['id']}/key").json()["key"]
    assert send(cloud, site["key"], report()).status_code == 401
    assert send(cloud, new, report()).status_code == 200
    assert owner.delete(f"/api/sites/{site['id']}").status_code == 200
    assert send(cloud, new, report()).status_code == 401
    assert cloud.sql("SELECT count(*) AS n FROM alerts")[0]["n"] == 0


@pytest.mark.parametrize("bad", [
    {"interval": 1}, {"cameras": "x"}, {"alerts": [{"id": "1"}]},
    {"hourly": [{"camera": "c", "hour": "2026-01-01T00:00:00", "sightings": 1, "max_people": 1}]},   # no time zone
    {"hourly": [{"camera": "c", "hour": NOW.isoformat(), "sightings": -1, "max_people": 1}]}])
def test_bad_reports_are_refused(cloud, acme, bad):
    assert send(cloud, acme[1]["key"], {**report(), **bad}).status_code == 422
    assert cloud.sql("SELECT count(*) AS n FROM alerts")[0]["n"] == 0


def test_odd_characters_do_not_break_it(cloud, acme):
    body = report()
    body["alerts"][0]["title"] = "గేటు \x00 <script>alert(1)</script> 🚲"
    assert send(cloud, acme[1]["key"], body).status_code == 200
    assert acme[0].get("/api/alerts").json()["alerts"][0]["title"] == "గేటు  <script>alert(1)</script> 🚲"


# --- customers are kept apart ---------------------------------------------------------------------------
def test_one_company_can_never_touch_another(cloud, acme):
    owner, site = acme
    send(cloud, site["key"], report(2))
    alert = owner.get("/api/alerts").json()["alerts"][0]["id"]
    person = owner.get("/api/me").json()["id"]
    rival = cloud.company("Rival", "owner@rival.com")

    assert rival.get("/api/overview").json()["sites"] == []
    assert sum(h["sightings"] for h in rival.get("/api/overview").json()["hours"]) == 0
    assert rival.get("/api/sites").json()["sites"] == []
    assert rival.get("/api/alerts").json()["alerts"] == []
    assert rival.get("/api/alerts", params={"site": site["id"]}).json()["alerts"] == []
    assert rival.get("/api/alerts", params={"before": alert}).json()["alerts"] == []
    assert [p["email"] for p in rival.get("/api/team").json()["team"]] == ["owner@rival.com"]
    assert all("Acme" not in a["who"] for a in rival.get("/api/activity").json()["activity"])
    for r in (rival.post(f"/api/alerts/{alert}/ack"), rival.post(f"/api/sites/{site['id']}/key"),
              rival.delete(f"/api/sites/{site['id']}"), rival.post(f"/api/team/{person}/link"),
              rival.patch(f"/api/team/{person}", json={"role": "viewer"}), rival.delete(f"/api/team/{person}")):
        assert r.status_code == 404, r.request.url
    # and nothing changed
    assert send(cloud, site["key"], report()).status_code == 200
    assert owner.get("/api/alerts").json()["alerts"][0]["acknowledged_at"] is None
    assert owner.get("/api/me").json()["role"] == "owner"


def test_two_companies_may_use_the_same_site_name(cloud, acme):
    assert acme[0].post("/api/sites", json={"name": "Shop 1"}).status_code == 409
    assert cloud.company("Rival", "r@rival.com").post("/api/sites", json={"name": "Shop 1"}).status_code == 201


# --- roles ----------------------------------------------------------------------------------------------
OWNER_ONLY = [("GET", "/api/team"), ("POST", "/api/team"), ("GET", "/api/activity"), ("POST", "/api/sites"),
              ("POST", "/api/sites/{s}/key"), ("DELETE", "/api/sites/{s}"), ("POST", "/api/team/{p}/link"),
              ("PATCH", "/api/team/{p}"), ("DELETE", "/api/team/{p}")]
LOOK = ["/api/me", "/api/overview", "/api/alerts", "/api/sites"]
BODIES = {"/api/team": {"email": "x@x.com", "name": "x", "role": "viewer"}, "/api/sites": {"name": "x"},
          "/api/team/{p}": {"role": "viewer"}}


def test_roles(cloud, acme):
    owner, site = acme
    send(cloud, site["key"], report())
    alert = owner.get("/api/alerts").json()["alerts"][0]["id"]
    ids = {"s": site["id"], "p": owner.get("/api/me").json()["id"]}
    man, view = cloud.member(owner, "manager", "m@acme.com"), cloud.member(owner, "viewer", "v@acme.com")
    for who in (man, view, cloud.client()):
        want = 401 if who not in (man, view) else 403
        for method, path in OWNER_ONLY:
            assert who.request(method, path.format(**ids), json=BODIES.get(path)).status_code == want, path
    for path in LOOK:
        assert man.get(path).status_code == view.get(path).status_code == 200
        assert cloud.client().get(path).status_code == 401
    assert view.post(f"/api/alerts/{alert}/ack").status_code == 403
    assert man.post(f"/api/alerts/{alert}/ack").json()["acknowledged_by"] == "Manager"
    assert owner.post(f"/api/alerts/{alert}/ack").json()["acknowledged_by"] == "Manager"      # the first one stays
    assert owner.get("/api/alerts", params={"open_only": True}).json()["alerts"] == []


def test_every_route_is_covered_by_a_login_check():
    """A new route must be put in one of these lists on purpose."""
    from cloud_api.main import app
    public = {"/healthz", "/api/login", "/api/invite/check", "/api/invite/accept"}
    known = public | {"/v1/ingest", "/api/logout", "/api/password", "/api/alerts/{alert_id}/ack"} | set(LOOK) \
        | {p.replace("{s}", "{site_id}").replace("{p}", "{user_id}") for _, p in OWNER_ONLY}
    assert {r.path for r in app.routes} == known


# --- people ---------------------------------------------------------------------------------------------
def test_there_is_always_an_owner(cloud, acme):
    owner, _ = acme
    me = owner.get("/api/me").json()["id"]
    assert owner.patch(f"/api/team/{me}", json={"role": "viewer"}).status_code == 409
    assert owner.delete(f"/api/team/{me}").status_code == 409
    # an invited owner who never signed in does not count
    pending = owner.post("/api/team", json={"email": "b@acme.com", "name": "B", "role": "owner"}).json()
    assert owner.delete(f"/api/team/{me}").status_code == 409
    second = cloud.join(pending["token"])
    # both remove each other at the same moment: exactly one may win
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(lambda a: a[0].delete(f"/api/team/{a[1]}").status_code,
                                [(owner, pending["id"]), (second, me)]))
    assert codes[0] == 200 and codes[1] in (401, 404, 409)
    assert cloud.sql("SELECT count(*) AS n FROM users WHERE role = 'owner'")[0]["n"] == 1


def test_removing_a_person_signs_them_out(cloud, acme):
    owner, _ = acme
    v = cloud.member(owner, "viewer", "v@acme.com")
    vid = v.get("/api/me").json()["id"]
    assert owner.delete(f"/api/team/{vid}").status_code == 200
    assert v.get("/api/me").status_code == 401


def test_invite_links_work_once_and_expire(cloud, acme):
    owner, _ = acme
    r = owner.post("/api/team", json={"email": " New@Acme.com ", "name": "N", "role": "viewer"}).json()
    guest = cloud.client()
    assert guest.post("/api/invite/check", json={"token": r["token"]}).json()["email"] == "new@acme.com"
    assert guest.post("/api/invite/accept", json={"token": r["token"], "password": "short"}).status_code == 422
    newer = owner.post(f"/api/team/{r['id']}/link").json()["token"]
    assert guest.post("/api/invite/check", json={"token": r["token"]}).status_code == 404      # replaced
    cloud.join(newer)
    assert guest.post("/api/invite/accept", json={"token": newer, "password": "another one"}).status_code == 404
    last = owner.post(f"/api/team/{r['id']}/link").json()["token"]
    cloud.sql("UPDATE invites SET expires_at = now() - interval '1 second'")
    assert guest.post("/api/invite/check", json={"token": last}).status_code == 404
    assert owner.post("/api/team", json={"email": "new@acme.com", "name": "N", "role": "viewer"}).status_code == 409


# --- signing in -----------------------------------------------------------------------------------------
def login(cloud, email, password, **kw):
    c = cloud.client()
    return c, c.post("/api/login", json={"email": email, "password": password, **kw})


def test_login_and_logout(cloud, acme):
    c, r = login(cloud, "OWNER@acme.com", "correct horse", remember=True)
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "max-age=2592000" in cookie
    saved = c.cookies["ww_cloud"]
    assert c.post("/api/logout").status_code == 200
    c.cookies.set("ww_cloud", saved)
    assert c.get("/api/me").status_code == 401      # the old cookie is dead, not only forgotten by the browser


def test_the_cookie_is_https_only_in_production(cloud, acme, monkeypatch):
    monkeypatch.delenv("WISEWATCH_DEV")
    assert "secure" in login(cloud, "owner@acme.com", "correct horse")[1].headers["set-cookie"].lower()


def test_guessing_is_slowed_down_even_in_parallel(cloud, acme):
    with ThreadPoolExecutor(12) as pool:
        codes = list(pool.map(lambda i: login(cloud, "owner@acme.com", f"guess {i}")[1].status_code, range(12)))
    assert codes.count(401) == 5 and codes.count(429) == 7
    assert login(cloud, "owner@acme.com", "correct horse")[1].status_code == 429
    cloud.sql("UPDATE attempts SET window_start = now() - interval '61 seconds'")
    assert login(cloud, "owner@acme.com", "correct horse")[1].status_code == 200


def test_unknown_and_invited_people_get_the_same_answer(cloud, acme):
    acme[0].post("/api/team", json={"email": "inv@acme.com", "name": "I", "role": "viewer"})
    answers = {(r.status_code, r.text) for r in (login(cloud, e, "whatever pw")[1]
                                                 for e in ("nobody@x.com", "inv@acme.com", "owner@acme.com"))}
    assert len(answers) == 1 and answers.pop()[0] == 401


def test_changing_the_password_signs_out_other_devices(cloud, acme):
    owner, _ = acme
    other, _ = login(cloud, "owner@acme.com", "correct horse")
    assert owner.post("/api/password", json={"current": "wrong", "password": "new password 1"}).status_code == 400
    assert owner.post("/api/password", json={"current": "correct horse", "password": "new password 1"}).status_code == 200
    assert owner.get("/api/me").status_code == 200 and other.get("/api/me").status_code == 401
    assert login(cloud, "owner@acme.com", "correct horse")[1].status_code == 401


def test_sessions_expire(cloud, acme):
    cloud.sql("UPDATE sessions SET expires_at = now() - interval '1 second'")
    assert acme[0].get("/api/me").status_code == 401


def test_a_suspended_company_is_locked_out(cloud, acme, capsys):
    from cloud_api.admin import main
    owner, site = acme
    main(["suspend", "Acme"])
    assert owner.get("/api/me").status_code == 401
    assert login(cloud, "owner@acme.com", "correct horse")[1].status_code == 403
    assert send(cloud, site["key"], report()).status_code == 403
    main(["resume", "Acme"])
    assert owner.get("/api/me").status_code == 200


# --- safety ---------------------------------------------------------------------------------------------
def test_other_websites_cannot_press_buttons(cloud, acme):
    owner, _ = acme
    r = owner.post("/api/sites", json={"name": "Evil"}, headers={"X-WiseWatch": ""})
    assert r.status_code == 403
    r = owner.options("/api/sites", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
                                             "Access-Control-Request-Headers": "x-wisewatch"})
    assert "access-control-allow-origin" not in r.headers


def test_answers_are_never_cached_and_huge_bodies_refused(cloud, acme):
    for r in (acme[0].get("/api/me"), cloud.client().get("/api/me"), cloud.client().get("/nope")):
        assert r.headers["cache-control"] == "private, no-store" and r.headers["x-frame-options"] == "DENY"
    r = cloud.client().post("/api/login", content=b"x" * 1_000_001)
    assert r.status_code == 413
    r = cloud.client().post("/api/login", content=(b"x" * 100_000 for _ in range(11)))     # no length given
    assert r.status_code == 413


def test_errors_never_repeat_what_was_typed(cloud, acme):
    r = cloud.client().post("/api/invite/accept", json={"token": "t", "password": "hunter2"})
    assert r.status_code == 422 and "hunter2" not in r.text


def test_nothing_secret_is_stored(cloud, acme):
    owner, site = acme
    everything = str([cloud.sql(f"SELECT * FROM {t}") for t in ("users", "sessions", "sites", "activity", "invites")])
    for secret in ("correct horse", site["key"], owner.cookies["ww_cloud"]):
        assert secret not in everything


# --- paging, cleaning, migrations -----------------------------------------------------------------------
def test_paging_misses_and_repeats_nothing(cloud, acme):
    owner, site = acme
    same = NOW.isoformat()
    body = report(120)
    for a in body["alerts"][:80]:
        a["at"] = same           # many alerts in the same instant
    send(cloud, site["key"], body)
    seen, before = [], None
    while True:
        page = owner.get("/api/alerts", params={"before": before} if before else {}).json()
        seen += [a["id"] for a in page["alerts"]]
        if not page["more"]:
            break
        before = seen[-1]
    assert len(seen) == len(set(seen)) == 120


def test_old_things_are_forgotten(cloud, acme):
    from cloud_api.main import housekeeping
    owner, site = acme
    send(cloud, site["key"], report(2))
    cloud.sql("UPDATE alerts SET received_at = now() - interval '91 days' WHERE external_id = 'box:e0'")
    housekeeping(force=True)
    assert [a["title"] for a in owner.get("/api/alerts").json()["alerts"]] == ["Running 1"]
    assert owner.get("/api/me").status_code == 200


def test_migrating_again_changes_nothing(cloud):
    from cloud_api.db import migrate
    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(lambda _: migrate(cloud.url), range(3))) == [[], [], []]


def test_admin_tool(cloud, capsys, monkeypatch):
    from cloud_api.admin import main
    monkeypatch.setenv("WEB_URL", "https://app.example.com/")
    main(["create-company", "Acme", "Boss@Acme.com", "Boss"])
    link = capsys.readouterr().out.strip().splitlines()[-1]
    assert link.startswith("https://app.example.com/#invite=")
    cloud.join(link.split("=", 1)[1])
    for args in (["create-company", "Acme", "b@b.com", "B"], ["create-company", "New", "boss@acme.com", "B"],
                 ["create-company", "New", "not-an-email", "B"], ["link", "nobody@x.com"]):
        with pytest.raises(SystemExit):
            main(args)
    main(["list"])
    assert "Acme: 0 sites, 1 people" in capsys.readouterr().out


def test_one_address_cannot_try_a_password_on_everybody(cloud, acme):
    from cloud_api import main
    main.limiter.hits.clear()
    codes = [login(cloud, f"x{i}@a.com", "Summer2026!")[1].status_code for i in range(main.SIGN_INS_PER_MINUTE + 5)]
    assert codes.count(401) == main.SIGN_INS_PER_MINUTE and codes[-1] == 429
    assert cloud.client().post("/api/invite/check", json={"token": "guess"}).status_code == 429
    assert cloud.sql("SELECT count(*) AS n FROM attempts")[0]["n"] <= main.SIGN_INS_PER_MINUTE + 1
    assert acme[0].get("/api/me").status_code == 200       # people who are signed in notice nothing
    main.limiter.hits.clear()


def test_a_made_up_address_does_not_get_around_the_limit(monkeypatch):
    from starlette.requests import Request
    from cloud_api.security import address
    headers = [(b"x-forwarded-for", b"6.6.6.6"), (b"cf-connecting-ip", b"7.7.7.7")]
    request = Request({"type": "http", "headers": headers, "client": ("1.2.3.4", 1)})
    monkeypatch.delenv("RENDER", raising=False)
    assert address(request) == "1.2.3.4"
    monkeypatch.setenv("RENDER", "true")
    assert address(request) == "7.7.7.7"


def test_a_person_and_a_box_cannot_flood_the_server(cloud, acme, monkeypatch):
    from cloud_api import main
    monkeypatch.setattr(main, "REQUESTS_PER_MINUTE", 3)
    main.limiter.hits.clear()
    assert [acme[0].get("/api/me").status_code for _ in range(5)] == [200, 200, 200, 429, 429]
    assert [send(cloud, acme[1]["key"], report()).status_code for _ in range(5)] == [200, 200, 200, 429, 429]
    main.limiter.hits.clear()


def test_numbers_too_big_for_the_database_are_refused(cloud, acme):
    assert acme[0].get("/api/alerts", params={"before": 10**30}).status_code == 422
    assert acme[0].post(f"/api/alerts/{10**30}/ack").status_code == 422


@pytest.mark.parametrize("given, want", [
    ("postgresql://u:p@db.example/x", "require"), ("postgresql://u:p@db.example/x?sslmode=disable", "require"),
    ("postgresql://u:p@db.example/x?sslmode=verify-full", "verify-full"), ("postgresql://u:p@localhost/x", None)])
def test_the_database_connection_is_encrypted(monkeypatch, given, want):
    from psycopg.conninfo import conninfo_to_dict
    from cloud_api.db import database_url
    monkeypatch.setenv("DATABASE_URL", given)
    assert conninfo_to_dict(database_url()).get("sslmode") == want
