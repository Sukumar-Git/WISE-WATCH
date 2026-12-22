"""Safety fixes: guessing in parallel, headers on every answer, big bodies, uploads at the same moment, model choice."""
import asyncio
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from app import detector, main
from app.auth import Auth, LoginGate
from app.config import ROOT


async def _app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"in"})


def test_many_guesses_at_the_same_moment_do_not_slip_past_the_limit():
    auth = Auth(username="boss", password="right-password", secret=b"k" * 40)
    real = auth.authenticate

    def slow(*a):
        import time
        time.sleep(0.15)
        return real(*a)
    auth.authenticate = slow
    gate = LoginGate(_app, lambda: auth, ROOT / "static" / "login.html")

    async def rush():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(gate), base_url="http://t") as c:
            return await asyncio.gather(*(c.post("/login", json={"username": "boss", "password": f"no{i}"}) for i in range(12)))
    codes = [r.status_code for r in asyncio.run(rush())]
    assert codes.count(401) == 5 and codes.count(429) == 7


def test_the_right_password_clears_the_count():
    auth = Auth(username="boss", password="right-password", secret=b"k" * 40)
    client = TestClient(LoginGate(_app, lambda: auth, ROOT / "static" / "login.html"))
    for _ in range(4):
        assert client.post("/login", json={"username": "boss", "password": "no"}).status_code == 401
    assert client.post("/login", json={"username": "boss", "password": "right-password"}).status_code == 200
    assert not auth.failures.get("testclient")


@pytest.mark.parametrize("path", ["/", "/login", "/static/app.js", "/api/status", "/healthz", "/nope"])
def test_every_answer_carries_the_safety_headers(path):
    h = TestClient(main.app).get(path, follow_redirects=False).headers
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
    rules = h["content-security-policy"]
    assert "frame-ancestors 'none'" in rules and "unsafe-inline" not in rules.split("script-src")[1].split(";")[0]
    assert len(h.get_list("x-frame-options")) == 1


def test_no_page_needs_an_inline_script():
    for page in ("index.html", "login.html"):
        html = (ROOT / "static" / page).read_text(encoding="utf-8")
        assert not re.search(r"<script(?![^>]*\bsrc=)", html) and not re.search(r"\son[a-z]+=[\"']", html), page


def test_a_huge_index_is_refused_before_it_is_all_read(monkeypatch):
    from fastapi import HTTPException
    from starlette.requests import Request
    monkeypatch.setattr(main.S, "db", None)          # whatever another test left open or closed there
    monkeypatch.setattr(main, "R1_MAX_BYTES", 1000)
    read = []

    async def receive():
        read.append(1)
        return {"type": "http.request", "body": b"x" * 600, "more_body": True}
    with pytest.raises(HTTPException) as e:
        asyncio.run(main.r1_put("k", Request({"type": "http", "method": "PUT", "headers": []}, receive)))
    assert e.value.status_code == 413 and len(read) == 2


def test_two_uploads_at_the_same_moment_get_different_names(monkeypatch):
    seen = []

    async def fake(request, file, cam_id, name, ext):
        seen.append(cam_id)
        await asyncio.sleep(0.01)
        return {}
    monkeypatch.setattr(main, "_receive_video", fake)
    monkeypatch.setattr(main.S, "detector", object())
    monkeypatch.setattr(main.S, "uploads", {"up3": None})

    class F:
        filename = "a.mp4"

    async def both():
        await asyncio.gather(main.upload_video(None, F()), main.upload_video(None, F()))
    asyncio.run(both())
    assert seen == ["up4", "up5"] and not main._uploading


# --- choosing the model -----------------------------------------------------------------------------------
def pick(monkeypatch, times, device, size=None, budget=50):
    d = detector.Detector.__new__(detector.Detector)

    def fake(path, width, dev):
        ms = times[(path.stem[-1], width)]
        if ms is None:
            raise RuntimeError("out of memory")
        return ms
    monkeypatch.setattr(d, "_time", fake)
    path, width = d._pick(size, device, budget)
    return path.stem, width


def test_auto_takes_the_most_accurate_model_that_keeps_up(monkeypatch):
    fast = {("m", 960): 30, ("m", 640): 20, ("s", 640): 10}
    assert pick(monkeypatch, fast, "0") == ("yolo26m", 960)
    assert pick(monkeypatch, fast, "0", budget=25) == ("yolo26m", 640)
    assert pick(monkeypatch, fast, "0", budget=1) == ("yolo26n", 640)          # never none at all
    assert pick(monkeypatch, {**fast, ("m", 960): None, ("m", 640): None}, "0") == ("yolo26s", 640)   # small card
    assert pick(monkeypatch, {("s", 640): 40}, "cpu") == ("yolo26s", 640)
    assert pick(monkeypatch, {("s", 640): 90}, "cpu") == ("yolo26n", 640)
    assert pick(monkeypatch, {("m", 1280): 40}, "0", size=1280) == ("yolo26m", 1280)


def test_without_a_graphics_card_everything_uses_the_processor(monkeypatch):
    import torch
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    assert [detector.pick_device(w) for w in ("auto", "cpu", "0", "")] == ["cpu"] * 4
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    assert [detector.pick_device(w) for w in ("auto", "cpu", "0", "1")] == ["0", "cpu", "0", "1"]


def test_a_restart_keeps_a_recent_demo_week(tmp_path):
    import time
    from app import demo
    from app.db import Database
    db, tpl = Database(tmp_path / "d.db"), {"built_at": 5}
    now = time.time()
    assert demo.still_fresh(db, tpl) is None
    demo.remember(db, tpl, now)
    assert demo.still_fresh(db, tpl) is None                      # it was cleared since: make it again
    db.add_event({"camera": "c", "object": "car", "ts": now, "source": "demo"})
    assert demo.still_fresh(db, tpl) == now
    assert demo.still_fresh(db, {"built_at": 6}) is None          # the samples changed
    demo.remember(db, tpl, now - 7 * 3600)
    assert demo.still_fresh(db, tpl) is None                      # too old
    db.close()


# --- alerts that were not real ------------------------------------------------------------------------------
def _walk(boxes, bikes=(), step=0.125):
    from app.actions import ActionChecker
    from app.config import Settings
    check, st, fired = ActionChecker(Settings({}, {}, [])), {"object": "person", "first_ts": 0.0, "max_move": 1.0}, []
    for i, b in enumerate(boxes):
        got = check.update(st, b, i * step, (960, 540), [], [tuple(k) for k in (bikes(b) if callable(bikes) else bikes)])
        if got:
            fired.append(got)
    return fired


def test_a_cyclist_is_not_a_runner():
    run = [(100 + 20 * i, 100, 130 + 20 * i, 180) for i in range(20)]          # tall and narrow, 2 body heights a second
    assert _walk(run) == ["running"]
    assert _walk(run, bikes=lambda b: [(b[0] - 10, b[1] + 40, b[2] + 10, b[3] + 10)]) == []
    assert _walk([(100 + 20 * i, 100, 180 + 20 * i, 170) for i in range(20)]) == []        # the bike is part of the box


def test_feet_behind_a_sign_are_not_a_fall():
    up = [(400, 200, 424, 280)] * 10
    assert _walk(up + [(420, 243, 439, 260)] * 10) == []
    assert _walk(up + [(380, 250, 460, 280)] * 10) == ["fall"]                 # really lying down
