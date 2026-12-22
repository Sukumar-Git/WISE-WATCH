"""Tests run against a real PostgreSQL: TEST_DATABASE_URL if you set it (its tables are dropped!), else a
private one that the pgserver package starts and removes."""
import os
import sys
from pathlib import Path

import psycopg
import pytest

os.environ["WISEWATCH_DEV"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture(scope="session")
def url(tmp_path_factory):
    given = os.environ.get("TEST_DATABASE_URL")
    if given:
        yield given
        return
    import pgserver
    server = pgserver.get_server(tmp_path_factory.mktemp("pg"), cleanup_mode="stop")
    yield server.get_uri()
    server.cleanup()


@pytest.fixture
def cloud(url, monkeypatch):
    """A running API on an empty database."""
    from fastapi.testclient import TestClient
    from cloud_api.main import app, limiter
    limiter.hits.clear()
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE")
        c.execute("CREATE SCHEMA public")
    monkeypatch.setenv("DATABASE_URL", url)
    with TestClient(app):
        yield Cloud(url)


class Cloud:
    def __init__(self, url):
        self.url = url

    def sql(self, query, params=()):
        from cloud_api.db import OPTIONS
        with psycopg.connect(self.url, **OPTIONS) as c:
            cur = c.execute(query, params)
            return cur.fetchall() if cur.description else cur.rowcount

    def client(self):
        """A browser with its own cookies."""
        from fastapi.testclient import TestClient
        from cloud_api.main import app
        return TestClient(app, headers={"X-WiseWatch": "1"})     # no `with`: the app is already running

    def company(self, name, email, password="correct horse"):
        """Makes a company; returns its owner's signed-in browser."""
        from cloud_api.admin import create_company
        from cloud_api.db import OPTIONS
        with psycopg.connect(self.url, **OPTIONS) as c:
            token = create_company(c, name, email, f"{name} Owner")
        return self.join(token, password)

    def join(self, token, password="correct horse"):
        browser = self.client()
        r = browser.post("/api/invite/accept", json={"token": token, "password": password})
        assert r.status_code == 200, r.text
        return browser

    def member(self, owner, role, email):
        r = owner.post("/api/team", json={"email": email, "name": role.title(), "role": role})
        assert r.status_code == 201, r.text
        return self.join(r.json()["token"])
