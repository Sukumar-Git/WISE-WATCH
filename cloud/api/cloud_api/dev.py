"""The whole cloud on your own computer: a real PostgreSQL, the API and the dashboard. No accounts needed.

  python -m cloud_api.dev        then open http://127.0.0.1:8100

The data is kept in cloud/api/.devdb. Delete that folder to start again.
"""
from __future__ import annotations

import os
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
PORT = 8100


def main():
    import psycopg
    import uvicorn
    from fastapi.staticfiles import StaticFiles
    import pgserver

    os.environ["WISEWATCH_DEV"] = "1"          # http:// on this computer, so the cookie cannot be https-only
    server = pgserver.get_server(HERE / ".devdb")
    os.environ["DATABASE_URL"] = url = server.get_uri()

    from .admin import create_company, link
    from .db import OPTIONS, migrate
    from .main import app
    migrate(url)
    with psycopg.connect(url, **OPTIONS) as conn:
        if not conn.execute("SELECT 1 FROM companies").fetchone():
            os.environ["WEB_URL"] = f"http://127.0.0.1:{PORT}"
            print("\n  First start. Open this link and choose a password for owner@example.com:\n  "
                  + link(create_company(conn, "Demo Company", "owner@example.com", "Demo Owner")) + "\n", flush=True)
    # in production Vercel serves these files
    app.mount("/", StaticFiles(directory=HERE.parent / "web", html=True))
    uvicorn.run(app, host="127.0.0.1", port=PORT)


if __name__ == "__main__":
    main()
