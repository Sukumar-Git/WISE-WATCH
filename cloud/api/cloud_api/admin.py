"""Your own tool for running the business. Customers never see it. Needs DATABASE_URL (and WEB_URL for links).

  python -m cloud_api.admin create-company "Acme Stores" owner@acme.com "Asha Rao"
  python -m cloud_api.admin link owner@acme.com        a new sign-in link (lost password)
  python -m cloud_api.admin list
  python -m cloud_api.admin suspend "Acme Stores"      stops sign-in and uploads; nothing is deleted
  python -m cloud_api.admin resume "Acme Stores"
"""
from __future__ import annotations

import argparse
import os

import psycopg

from .db import OPTIONS, database_url, migrate
from .main import _email, make_invite


def link(token: str) -> str:
    # after the #, so the secret never reaches a server log
    return f"{os.environ.get('WEB_URL', 'http://127.0.0.1:8100').rstrip('/')}/#invite={token}"


def create_company(conn, company: str, email: str, name: str) -> str:
    company, email, name = company.strip(), _email(email.strip().lower()), name.strip()
    if not company or not name:
        raise SystemExit("The company and the owner both need a name.")
    if conn.execute("SELECT 1 FROM companies WHERE name = %s", (company,)).fetchone():
        raise SystemExit("There is already a company with that name.")
    if conn.execute("SELECT 1 FROM users WHERE email = %s", (email,)).fetchone():
        raise SystemExit("That email address already has an account.")
    cid = conn.execute("INSERT INTO companies (name) VALUES (%s) RETURNING id", (company,)).fetchone()["id"]
    uid = conn.execute("INSERT INTO users (company_id, email, name, role) VALUES (%s, %s, %s, 'owner') RETURNING id",
                       (cid, email, name)).fetchone()["id"]
    return make_invite(conn, uid)


def main(argv: list[str] | None = None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-company")
    for arg in ("company", "email", "name"):
        c.add_argument(arg)
    sub.add_parser("link").add_argument("email")
    sub.add_parser("list")
    for cmd in ("suspend", "resume"):
        sub.add_parser(cmd).add_argument("company")
    a = p.parse_args(argv)

    url = database_url()
    migrate(url)
    with psycopg.connect(url, **OPTIONS) as conn:
        if a.cmd == "create-company":
            try:
                token = create_company(conn, a.company, a.email, a.name)
            except ValueError as exc:
                raise SystemExit(f"{a.email} is {exc}") from None
            print(f"Created. Send this link to {a.email} (works once, for 7 days):\n{link(token)}")
        elif a.cmd == "link":
            row = conn.execute("SELECT id FROM users WHERE email = %s", (a.email.strip().lower(),)).fetchone()
            if not row:
                raise SystemExit("Nobody has that email address.")
            print(link(make_invite(conn, row["id"])))
        elif a.cmd == "list":
            for r in conn.execute("""SELECT c.name, c.active, (SELECT count(*) FROM sites WHERE company_id = c.id) AS sites,
                                            (SELECT count(*) FROM users WHERE company_id = c.id) AS people
                                     FROM companies c ORDER BY c.name"""):
                print(f"{r['name']}: {r['sites']} sites, {r['people']} people{'' if r['active'] else ', SUSPENDED'}")
        else:
            n = conn.execute("UPDATE companies SET active = %s WHERE name = %s", (a.cmd == "resume", a.company)).rowcount
            print("Done." if n else "There is no company with that name.")


if __name__ == "__main__":
    main()
