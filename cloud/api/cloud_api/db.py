"""The connection to PostgreSQL, and the migrations that create the tables."""
from __future__ import annotations

import os
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

MIGRATIONS = Path(__file__).parent / "migrations"
LOCK_ID = 727274     # any fixed number: two servers starting together must not migrate at the same time

# prepare_threshold=None: Neon's pooled address (PgBouncer) does not get on with prepared statements
OPTIONS = {"row_factory": dict_row, "prepare_threshold": None, "connect_timeout": 15}


def database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("DATABASE_URL is not set. Copy the connection string from Neon.")
    parts = conninfo_to_dict(url)
    host = str(parts.get("host") or "")
    local = host in ("", "localhost", "127.0.0.1", "::1") or host.startswith("/")       # "/...": a socket on this computer
    if not local and parts.get("sslmode", "prefer") in ("disable", "allow", "prefer"):
        url = make_conninfo(url, sslmode="require")      # never send customers' data over the internet unencrypted
    return url


def make_pool(url: str) -> ConnectionPool:
    """check: Neon sleeps when idle and drops connections, so test one before using it.
    min_size=0: hold nothing open while nobody is asking, so Neon can sleep."""
    return ConnectionPool(url, min_size=0, max_size=8, max_idle=120, timeout=20, kwargs=OPTIONS,
                          check=ConnectionPool.check_connection, open=False)


def migrate(url: str) -> list[str]:
    """Run every migrations/*.sql file that this database has not had yet. All or nothing."""
    done = []
    with psycopg.connect(url, **OPTIONS) as conn:     # one transaction: an error undoes everything
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations "
                     "(name text PRIMARY KEY, at timestamptz NOT NULL DEFAULT now())")
        have = {r["name"] for r in conn.execute("SELECT name FROM schema_migrations")}
        for f in sorted(MIGRATIONS.glob("*.sql")):
            if f.name not in have:
                conn.execute(f.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (f.name,))
                done.append(f.name)
    return done
