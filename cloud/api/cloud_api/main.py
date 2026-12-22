"""WiseWatch Cloud API: companies, people, sites and alerts.

Two kinds of callers:
  people  - the dashboard on Vercel, /api/...      proven by a login cookie
  boxes   - WiseWatch at a customer's site, /v1/ingest   proven by that site's key

The rule that keeps customers apart: a person's company comes from their login, never from the request,
and every query below is limited to it.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout
from pydantic import AfterValidator, AwareDatetime, BaseModel, BeforeValidator, Field, StringConstraints

from .db import database_url, make_pool, migrate
from .security import Limiter, Shield, address, allow_try, check_password, hash_password, new_token, token_hash

log = logging.getLogger("wisewatch.cloud")
COOKIE = "ww_cloud"
INVITE_DAYS = 7
SIGN_INS_PER_MINUTE = 60      # from one address, all emails together (5 for each email, see allow_try)
REQUESTS_PER_MINUTE = 300     # for each person and for each box: the dashboard needs about 10, a box 1

pool = None      # opened in lifespan()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    url = database_url()
    for name in migrate(url):
        log.warning("Database updated: %s", name)
    pool = make_pool(url)
    pool.open()
    yield
    pool.close()


app = FastAPI(title="WiseWatch Cloud", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(Shield)
limiter = Limiter()


def slow_down(key: str, most: int):
    if not limiter.allow(key, most):
        raise HTTPException(429, "Too many requests. Wait a minute and try again.", {"Retry-After": "60"})


def at_the_door(request: Request):
    """For the addresses that work without a login: nobody tries one password on a thousand emails, or fills the
    table of tries with made-up ones."""
    slow_down("door:" + address(request), SIGN_INS_PER_MINUTE)


# --- errors: short sentences, and never an echo of what was typed (it may be a password) ----------------------
@app.exception_handler(RequestValidationError)
async def _bad_input(request: Request, exc: RequestValidationError):
    fields = sorted({str(e["loc"][-1]) for e in exc.errors() if e.get("loc")})
    return JSONResponse({"detail": "Please check: " + ", ".join(fields)[:200]}, status_code=422)


@app.exception_handler(PoolTimeout)
@app.exception_handler(psycopg.OperationalError)
async def _db_away(request: Request, exc: Exception):
    log.error("Database not reachable: %s", type(exc).__name__)
    return JSONResponse({"detail": "The database is not answering. Try again in a moment."}, status_code=503)


# --- who is asking --------------------------------------------------------------------------------------------
def db():
    """One transaction per request: saved if all went well, undone on any error."""
    with pool.connection() as conn:
        yield conn


# function scope: the transaction is finished BEFORE the answer goes out, so "saved" really means saved
Db = Annotated[psycopg.Connection, Depends(db, scope="function")]


def person(request: Request, conn: Db) -> dict:
    if request.method != "GET" and request.headers.get("x-wisewatch") != "1":
        # Another website can make a browser send our cookie, but it cannot add this header.
        raise HTTPException(403, "This request did not come from the dashboard.")
    row = conn.execute(
        """SELECT u.id, u.company_id, u.email, u.name, u.role, c.name AS company
           FROM sessions s JOIN users u ON u.id = s.user_id JOIN companies c ON c.id = u.company_id
           WHERE s.token_hash = %s AND s.expires_at > now() AND c.active""",
        (token_hash(request.cookies.get(COOKIE, "")),)).fetchone()
    if not row:
        raise HTTPException(401, "Please sign in.")
    slow_down(f"person:{row['id']}", REQUESTS_PER_MINUTE)
    return row


def manager(me: Annotated[dict, Depends(person)]) -> dict:
    if me["role"] not in ("owner", "manager"):
        raise HTTPException(403, "Your role can look, but not change things.")
    return me


def owner(me: Annotated[dict, Depends(person)]) -> dict:
    if me["role"] != "owner":
        raise HTTPException(403, "Only an owner can do this.")
    return me


Person = Annotated[dict, Depends(person)]
Manager = Annotated[dict, Depends(manager)]
Owner = Annotated[dict, Depends(owner)]


def note(conn, me: dict, what: str):
    conn.execute("INSERT INTO activity (company_id, who, what) VALUES (%s, %s, %s)",
                 (me["company_id"], me["name"], what))


# --- what may be sent in --------------------------------------------------------------------------------------
def _clean(v):
    return v.replace("\x00", "") if isinstance(v, str) else v      # PostgreSQL cannot store a NUL


def _email(v: str) -> str:
    name, _, host = v.partition("@")
    if not name or "." not in host or "@" in host or any(c.isspace() for c in v):
        raise ValueError("not an email address")
    return v


def text(most: int):
    return Annotated[str, BeforeValidator(_clean), StringConstraints(strip_whitespace=True, min_length=1, max_length=most)]


Email = Annotated[str, BeforeValidator(_clean),
                  StringConstraints(strip_whitespace=True, to_lower=True, max_length=254), AfterValidator(_email)]
NewPassword = Annotated[str, StringConstraints(min_length=10, max_length=200)]
AnyPassword = Annotated[str, StringConstraints(max_length=200)]
Token = Annotated[str, StringConstraints(max_length=200)]
RowId = Annotated[int, Field(ge=0, le=2**63 - 1)]      # what a bigint column can hold
Role = Literal["owner", "manager", "viewer"]
Kind = Literal["watch", "running", "fall", "left_behind", "loitering", "crowd"]


class LoginIn(BaseModel):
    email: Email
    password: AnyPassword
    remember: bool = False


class TokenIn(BaseModel):
    token: Token


class AcceptIn(TokenIn):
    password: NewPassword


class PasswordIn(BaseModel):
    current: AnyPassword
    password: NewPassword


class InviteIn(BaseModel):
    email: Email
    name: text(80)
    role: Role


class RoleIn(BaseModel):
    role: Role


class SiteIn(BaseModel):
    name: text(80)


class CameraIn(BaseModel):
    id: text(100)
    name: text(100)
    online: bool


class AlertIn(BaseModel):
    id: text(100)
    kind: Kind
    title: text(300)
    camera: text(100)
    zone: text(100) | None = None
    at: AwareDatetime


class HourIn(BaseModel):
    camera: text(100)
    hour: AwareDatetime
    sightings: int = Field(ge=0, le=10_000_000)
    max_people: int = Field(ge=0, le=100_000)


class IngestIn(BaseModel):
    interval: int = Field(ge=10, le=86_400)
    cameras: list[CameraIn] = Field(max_length=300)
    alerts: list[AlertIn] = Field(default=[], max_length=200)
    hourly: list[HourIn] = Field(default=[], max_length=1000)


# --- signing in -----------------------------------------------------------------------------------------------
def start_session(conn, response: Response, user_id, remember: bool = False):
    token, hashed = new_token()
    life = timedelta(days=30) if remember else timedelta(hours=12)
    conn.execute("INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (%s, %s, %s)",
                 (hashed, user_id, datetime.now(timezone.utc) + life))
    conn.execute("UPDATE users SET last_login_at = now() WHERE id = %s", (user_id,))
    response.set_cookie(COOKIE, token, max_age=int(life.total_seconds()) if remember else None, httponly=True,
                        samesite="lax", secure=os.environ.get("WISEWATCH_DEV") != "1", path="/")


@app.get("/healthz")
def healthz():
    """Render asks this every few seconds. It leaves the database alone, or Neon could never sleep."""
    return {"ok": True}


@app.post("/api/login", dependencies=[Depends(at_the_door)])
def login(body: LoginIn, response: Response):
    with pool.connection() as conn:          # saved on its own: a failed try must still be counted
        allowed = allow_try(conn, "login:" + body.email)
        user = conn.execute("""SELECT u.id, u.company_id, u.name, u.password_hash, c.active
                               FROM users u JOIN companies c ON c.id = u.company_id WHERE u.email = %s""",
                            (body.email,)).fetchone()
    if not allowed:
        raise HTTPException(429, "Too many tries. Wait a minute and try again.", {"Retry-After": "60"})
    ok = check_password(body.password, user and user["password_hash"])
    if not ok:
        raise HTTPException(401, "That email and password do not match.")
    if not user["active"]:
        raise HTTPException(403, "This company's account is paused. Contact WiseWatch.")
    with pool.connection() as conn:
        conn.execute("DELETE FROM attempts WHERE key = %s", ("login:" + body.email,))
        start_session(conn, response, user["id"], body.remember)
        note(conn, user, "Signed in")
    return {"ok": True}


@app.post("/api/logout")
def logout(request: Request, response: Response, me: Person, conn: Db):
    conn.execute("DELETE FROM sessions WHERE token_hash = %s", (token_hash(request.cookies.get(COOKIE, "")),))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/me")
def whoami(me: Person):
    return {k: me[k] for k in ("id", "email", "name", "role", "company")}


@app.post("/api/password")
def change_password(body: PasswordIn, response: Response, me: Person):
    with pool.connection() as conn:
        allowed = allow_try(conn, f"password:{me['id']}")
        stored = conn.execute("SELECT password_hash FROM users WHERE id = %s", (me["id"],)).fetchone()
    if not allowed:
        raise HTTPException(429, "Too many tries. Wait a minute and try again.", {"Retry-After": "60"})
    if not check_password(body.current, stored and stored["password_hash"]):
        raise HTTPException(400, "Your current password is not right.")
    hashed = hash_password(body.password)
    with pool.connection() as conn:
        conn.execute("UPDATE users SET password_hash = %s WHERE id = %s", (hashed, me["id"]))
        conn.execute("DELETE FROM sessions WHERE user_id = %s", (me["id"],))     # signs out every other device
        start_session(conn, response, me["id"])
        note(conn, me, "Changed their password")
    return {"ok": True}


# --- invite links (also used for a forgotten password) --------------------------------------------------------
def make_invite(conn, user_id) -> str:
    token, hashed = new_token()
    conn.execute("""INSERT INTO invites (token_hash, user_id, expires_at) VALUES (%s, %s, now() + %s)
                    ON CONFLICT (user_id) DO UPDATE SET token_hash = excluded.token_hash, expires_at = excluded.expires_at""",
                 (hashed, user_id, timedelta(days=INVITE_DAYS)))
    return token


def find_invite(conn, token: str, lock: bool = False) -> dict:
    row = conn.execute(
        """SELECT u.id, u.company_id, u.email, u.name, c.name AS company
           FROM invites i JOIN users u ON u.id = i.user_id JOIN companies c ON c.id = u.company_id
           WHERE i.token_hash = %s AND i.expires_at > now() AND c.active""" + (" FOR UPDATE OF i" if lock else ""),
        (token_hash(token),)).fetchone()
    if not row:
        raise HTTPException(404, "This link has expired or was already used. Ask for a new one.")
    return row


@app.post("/api/invite/check", dependencies=[Depends(at_the_door)])
def check_invite(body: TokenIn, conn: Db):
    row = find_invite(conn, body.token)
    return {k: row[k] for k in ("email", "name", "company")}


@app.post("/api/invite/accept", dependencies=[Depends(at_the_door)])
def accept_invite(body: AcceptIn, response: Response):
    with pool.connection() as conn:
        find_invite(conn, body.token)        # do not spend time hashing for a wrong link
    hashed = hash_password(body.password)
    with pool.connection() as conn:
        user = find_invite(conn, body.token, lock=True)
        conn.execute("DELETE FROM invites WHERE user_id = %s", (user["id"],))
        conn.execute("DELETE FROM sessions WHERE user_id = %s", (user["id"],))
        conn.execute("UPDATE users SET password_hash = %s WHERE id = %s", (hashed, user["id"]))
        start_session(conn, response, user["id"])
        note(conn, user, "Set their password")
    return {"ok": True}


# --- what the dashboard shows ---------------------------------------------------------------------------------
# a box is offline once it has missed three reports
ONLINE = "COALESCE(s.last_seen_at > now() - make_interval(secs => s.interval_seconds * 3), false)"


@app.get("/api/overview")
def overview(me: Person, conn: Db):
    cid = me["company_id"]
    sites = conn.execute(
        f"""SELECT s.id, s.name, s.last_seen_at, {ONLINE} AS online,
                   (SELECT count(*) FROM cameras c WHERE c.site_id = s.id) AS cameras,
                   (SELECT count(*) FROM cameras c WHERE c.site_id = s.id AND c.online) AS cameras_online,
                   (SELECT count(*) FROM alerts a WHERE a.site_id = s.id AND a.acknowledged_at IS NULL) AS open_alerts
            FROM sites s WHERE s.company_id = %s ORDER BY s.name""", (cid,)).fetchall()
    numbers = conn.execute(
        """SELECT count(*) FILTER (WHERE acknowledged_at IS NULL) AS open,
                  count(*) FILTER (WHERE happened_at > now() - interval '24 hours') AS last_day
           FROM alerts WHERE company_id = %s""", (cid,)).fetchone()
    hours = conn.execute(
        """SELECT g.hour, COALESCE(sum(h.sightings), 0)::bigint AS sightings
           FROM generate_series(date_trunc('hour', now(), 'UTC') - interval '23 hours',
                                date_trunc('hour', now(), 'UTC'), interval '1 hour') AS g(hour)
           LEFT JOIN (SELECT h.* FROM hourly h JOIN sites s ON s.id = h.site_id WHERE s.company_id = %s) h
                  ON h.hour = g.hour
           GROUP BY g.hour ORDER BY g.hour""", (cid,)).fetchall()
    return {"sites": sites, "open_alerts": numbers["open"], "alerts_last_day": numbers["last_day"], "hours": hours}


@app.get("/api/alerts")
def alerts(me: Person, conn: Db, site: UUID | None = None, kind: Kind | None = None, open_only: bool = False,
           before: RowId | None = None):
    """Newest first, 50 at a time. `before` is the id of the last alert you already have."""
    where, values = ["a.company_id = %s"], [me["company_id"]]
    if site:
        where.append("a.site_id = %s"); values.append(site)
    if kind:
        where.append("a.kind = %s"); values.append(kind)
    if open_only:
        where.append("a.acknowledged_at IS NULL")
    if before is not None:
        where.append("(a.happened_at, a.id) < (SELECT happened_at, id FROM alerts WHERE id = %s AND company_id = %s)")
        values += [before, me["company_id"]]
    rows = conn.execute(
        f"""SELECT a.id, a.kind, a.title, a.camera_name, a.zone, a.happened_at, a.acknowledged_at, a.acknowledged_by,
                   s.name AS site
            FROM alerts a JOIN sites s ON s.id = a.site_id
            WHERE {' AND '.join(where)} ORDER BY a.happened_at DESC, a.id DESC LIMIT 51""", values).fetchall()
    return {"alerts": rows[:50], "more": len(rows) > 50}


@app.post("/api/alerts/{alert_id}/ack")
def acknowledge(alert_id: RowId, me: Manager, conn: Db):
    """'I have seen this.' The first person to press it is the one who is remembered."""
    conn.execute("""UPDATE alerts SET acknowledged_at = now(), acknowledged_by = %s
                    WHERE id = %s AND company_id = %s AND acknowledged_at IS NULL""",
                 (me["name"], alert_id, me["company_id"]))
    row = conn.execute("SELECT id, acknowledged_at, acknowledged_by FROM alerts WHERE id = %s AND company_id = %s",
                       (alert_id, me["company_id"])).fetchone()
    if not row:
        raise HTTPException(404, "That alert does not exist.")
    return row


# --- sites ----------------------------------------------------------------------------------------------------
@app.get("/api/sites")
def sites(me: Person, conn: Db):
    rows = conn.execute(f"SELECT s.id, s.name, s.last_seen_at, {ONLINE} AS online FROM sites s "
                        "WHERE s.company_id = %s ORDER BY s.name", (me["company_id"],)).fetchall()
    cams = conn.execute("""SELECT c.site_id, c.name, c.online FROM cameras c JOIN sites s ON s.id = c.site_id
                           WHERE s.company_id = %s ORDER BY c.name""", (me["company_id"],)).fetchall()
    for s in rows:
        s["cameras"] = [{"name": c["name"], "online": c["online"] and s["online"]} for c in cams if c["site_id"] == s["id"]]
    return {"sites": rows}


def box_url() -> str | None:
    """The address the boxes report to: this server itself, not the dashboard. Render sets the variable."""
    return os.environ.get("RENDER_EXTERNAL_URL") or None


@app.post("/api/sites", status_code=201)
def add_site(body: SiteIn, me: Owner, conn: Db):
    key, hashed = new_token("ww_")
    row = conn.execute("""INSERT INTO sites (company_id, name, key_hash) VALUES (%s, %s, %s)
                          ON CONFLICT (company_id, name) DO NOTHING RETURNING id, name""",
                       (me["company_id"], body.name, hashed)).fetchone()
    if not row:
        raise HTTPException(409, "You already have a site with that name.")
    note(conn, me, f"Added the site {body.name}")
    return {**row, "key": key, "url": box_url()}          # the only time the key is ever shown


@app.post("/api/sites/{site_id}/key")
def new_site_key(site_id: UUID, me: Owner, conn: Db):
    """A lost or leaked key: the old one stops working at once."""
    key, hashed = new_token("ww_")
    row = conn.execute("UPDATE sites SET key_hash = %s WHERE id = %s AND company_id = %s RETURNING id, name",
                       (hashed, site_id, me["company_id"])).fetchone()
    if not row:
        raise HTTPException(404, "That site does not exist.")
    note(conn, me, f"Made a new key for the site {row['name']}")
    return {**row, "key": key, "url": box_url()}


@app.delete("/api/sites/{site_id}")
def delete_site(site_id: UUID, me: Owner, conn: Db):
    row = conn.execute("DELETE FROM sites WHERE id = %s AND company_id = %s RETURNING name",
                       (site_id, me["company_id"])).fetchone()
    if not row:
        raise HTTPException(404, "That site does not exist.")
    note(conn, me, f"Deleted the site {row['name']} and its alerts")
    return {"ok": True}


# --- people ---------------------------------------------------------------------------------------------------
@app.get("/api/team")
def team(me: Owner, conn: Db):
    return {"team": conn.execute("""SELECT id, email, name, role, last_login_at, password_hash IS NULL AS invited
                                    FROM users WHERE company_id = %s ORDER BY name, email""",
                                 (me["company_id"],)).fetchall()}


@app.post("/api/team", status_code=201)
def invite(body: InviteIn, me: Owner, conn: Db):
    row = conn.execute("""INSERT INTO users (company_id, email, name, role) VALUES (%s, %s, %s, %s)
                          ON CONFLICT (email) DO NOTHING RETURNING id""",
                       (me["company_id"], body.email, body.name, body.role)).fetchone()
    if not row:
        raise HTTPException(409, "That email address already has an account.")
    note(conn, me, f"Invited {body.email} as {body.role}")
    return {"id": row["id"], "token": make_invite(conn, row["id"])}


def _member(conn, me: dict, user_id: UUID) -> dict:
    """Locks the company first, so two owners cannot remove each other at the same moment."""
    conn.execute("SELECT 1 FROM companies WHERE id = %s FOR UPDATE", (me["company_id"],))
    row = conn.execute("SELECT id, email, role FROM users WHERE id = %s AND company_id = %s",
                       (user_id, me["company_id"])).fetchone()
    if not row:
        raise HTTPException(404, "That person does not exist.")
    return row


def _keep_an_owner(conn, me: dict, leaving: dict):
    others = conn.execute("""SELECT count(*) AS n FROM users WHERE company_id = %s AND role = 'owner'
                             AND id <> %s AND password_hash IS NOT NULL""", (me["company_id"], leaving["id"])).fetchone()["n"]
    if leaving["role"] == "owner" and not others:
        raise HTTPException(409, "A company needs at least one owner who can sign in.")


@app.post("/api/team/{user_id}/link")
def new_link(user_id: UUID, me: Owner, conn: Db):
    """A fresh link for a lost invite or a forgotten password. The old password works until it is used."""
    member = _member(conn, me, user_id)
    note(conn, me, f"Made a sign-in link for {member['email']}")
    return {"token": make_invite(conn, member["id"])}


@app.patch("/api/team/{user_id}")
def change_role(user_id: UUID, body: RoleIn, me: Owner, conn: Db):
    member = _member(conn, me, user_id)
    if body.role != "owner":
        _keep_an_owner(conn, me, member)
    conn.execute("UPDATE users SET role = %s WHERE id = %s", (body.role, member["id"]))
    note(conn, me, f"Changed {member['email']} to {body.role}")
    return {"ok": True}


@app.delete("/api/team/{user_id}")
def remove_person(user_id: UUID, me: Owner, conn: Db):
    member = _member(conn, me, user_id)
    _keep_an_owner(conn, me, member)
    conn.execute("DELETE FROM users WHERE id = %s", (member["id"],))      # their sessions and invite go with them
    note(conn, me, f"Removed {member['email']}")
    return {"ok": True}


@app.get("/api/activity")
def activity(me: Owner, conn: Db):
    return {"activity": conn.execute("SELECT who, what, at FROM activity WHERE company_id = %s ORDER BY id DESC LIMIT 200",
                                     (me["company_id"],)).fetchall()}


# --- reports from the boxes -----------------------------------------------------------------------------------
def box(request: Request, conn: Db) -> dict:
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    site = conn.execute("""SELECT s.id, s.company_id, c.active FROM sites s JOIN companies c ON c.id = s.company_id
                           WHERE s.key_hash = %s""", (token_hash(key.strip()),)).fetchone()
    if scheme.lower() != "bearer" or not site:
        raise HTTPException(401, "This site key is not known.")
    if not site["active"]:
        raise HTTPException(403, "This company's account is paused.")
    slow_down(f"box:{site['id']}", REQUESTS_PER_MINUTE)
    return site


@app.post("/v1/ingest")
def ingest(body: IngestIn, site: Annotated[dict, Depends(box)], conn: Db, later: BackgroundTasks):
    """One report from one box. Safe to send twice: alerts are stored once, and hours only ever go up."""
    sid = site["id"]
    conn.execute("UPDATE sites SET last_seen_at = now(), interval_seconds = %s WHERE id = %s", (body.interval, sid))
    conn.execute("DELETE FROM cameras WHERE site_id = %s AND NOT camera_key = ANY(%s)", (sid, [c.id for c in body.cameras]))
    with conn.cursor() as cur:
        cur.executemany("""INSERT INTO cameras (site_id, camera_key, name, online) VALUES (%s, %s, %s, %s)
                           ON CONFLICT (site_id, camera_key) DO UPDATE SET name = excluded.name, online = excluded.online""",
                        [(sid, c.id, c.name, c.online) for c in body.cameras])
        cur.executemany("""INSERT INTO alerts (company_id, site_id, external_id, kind, title, camera_name, zone, happened_at)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (site_id, external_id) DO NOTHING""",
                        [(site["company_id"], sid, a.id, a.kind, a.title, a.camera, a.zone, a.at) for a in body.alerts])
        cur.executemany("""INSERT INTO hourly AS h (site_id, camera_key, hour, sightings, max_people)
                           VALUES (%s, %s, date_trunc('hour', %s::timestamptz, 'UTC'), %s, %s)
                           ON CONFLICT (site_id, camera_key, hour) DO UPDATE SET
                               sightings = GREATEST(h.sightings, excluded.sightings),
                               max_people = GREATEST(h.max_people, excluded.max_people)""",
                        [(sid, h.camera, h.hour, h.sightings, h.max_people) for h in body.hourly])
    later.add_task(housekeeping)
    return {"ok": True}


# --- forgetting old things ------------------------------------------------------------------------------------
_last_clean = 0.0
_clean_lock = threading.Lock()


def housekeeping(force: bool = False):
    """At most once a day: delete what is past its keep date."""
    global _last_clean
    with _clean_lock:
        if not force and time.time() - _last_clean < 86400:
            return
        _last_clean = time.time()
    try:
        with pool.connection() as conn:
            conn.execute("""DELETE FROM alerts a USING companies c
                            WHERE c.id = a.company_id AND a.received_at < now() - make_interval(days => c.keep_days)""")
            conn.execute("DELETE FROM hourly WHERE hour < now() - interval '400 days'")
            conn.execute("DELETE FROM activity WHERE at < now() - interval '400 days'")
            conn.execute("DELETE FROM sessions WHERE expires_at < now()")
            conn.execute("DELETE FROM invites WHERE expires_at < now()")
            conn.execute("DELETE FROM attempts WHERE window_start < now() - interval '1 hour'")
    except psycopg.Error:
        log.exception("Clean-up failed; it will be tried again tomorrow")
