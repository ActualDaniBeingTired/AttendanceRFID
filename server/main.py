"""
Attendance RFID - one server for everything.

  * ESP32 reader  -> POST /api/tap, POST /api/heartbeat
  * Web dashboard -> GET  /            (static/index.html) and /api/*
  * PostgreSQL    -> the same database for both

Run with:  python run.py      (NOT "uvicorn main:app", see run.py for why)
"""
import csv
import hmac
import io
import os
import re
import socket
import time
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import psycopg2
from psycopg2.extras import RealDictCursor
from psycopg2.pool import ThreadedConnectionPool
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")

DATABASE_URL = os.getenv("DATABASE_URL", "")
APP_TIMEZONE = os.getenv("APP_TIMEZONE", "Asia/Jakarta")
API_KEY = os.getenv("API_KEY", "")          # shared with the ESP32 (config.h)
ADMIN_KEY = os.getenv("ADMIN_KEY", "")      # asked by the dashboard for edits
LATE_AFTER = os.getenv("LATE_AFTER", "07:30")
PORT = int(os.getenv("PORT", "8000"))

if not re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", LATE_AFTER):
    raise SystemExit(f"LATE_AFTER must look like 07:30, got '{LATE_AFTER}'")

# ---------------------------------------------------------------- in-memory
# Live feed + reader status. Not stored in the database, so it resets when the
# server restarts. That is fine: it is only for the "what is happening now" view.
LIVE_EVENTS = deque(maxlen=50)
DEVICES: dict = {}
ENROL: dict = {}          # {"student_id", "name", "expires"} while waiting for a new card
ONLINE_SECONDS = 60


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def touch_device(device: str, ip: str = "", rssi=None):
    d = DEVICES.setdefault(device, {})
    d["last_seen"] = time.time()
    if ip:
        d["ip"] = ip
    if rssi is not None:
        d["rssi"] = rssi


def log_event(uid, name, status, device, late=False):
    LIVE_EVENTS.appendleft({"at": utc_iso(), "uid": uid, "name": name,
                            "status": status, "late": late, "device": device})


# ------------------------------------------------------------------ database
pool: Optional[ThreadedConnectionPool] = None


def get_pool() -> ThreadedConnectionPool:
    global pool
    if pool is None:
        if not DATABASE_URL:
            raise HTTPException(500, "DATABASE_URL is empty. Fill it in server/.env")
        try:
            pool = ThreadedConnectionPool(1, 10, DATABASE_URL, connect_timeout=5,
                                          cursor_factory=RealDictCursor)
        except Exception as exc:
            raise HTTPException(503, f"Cannot connect to PostgreSQL: {exc}")
    return pool


@contextmanager
def cursor():
    """One transaction: commits on success, rolls back on error."""
    p = get_pool()
    conn = p.getconn()
    try:
        with conn:
            with conn.cursor() as cur:
                yield cur
    except psycopg2.OperationalError:
        # connection went bad (PostgreSQL restarted?) -> throw the pool away
        global pool
        try:
            p.closeall()
        except Exception:
            pass
        pool = None
        raise HTTPException(503, "Lost connection to PostgreSQL, try again")
    finally:
        try:
            if pool is p:
                p.putconn(conn)
        except Exception:
            pass


def query(sql, params=None):
    with cursor() as cur:
        cur.execute(sql, params or {})
        return [dict(r) for r in cur.fetchall()] if cur.description else []


def local_today() -> date:
    return query("SELECT (now() AT TIME ZONE %(tz)s)::date AS d", {"tz": APP_TIMEZONE})[0]["d"]


# ---------------------------------------------------------------------- auth
def require_device(x_api_key: Optional[str] = Header(default=None)):
    if not API_KEY:
        return  # no key configured -> open (a warning is printed at startup)
    if not x_api_key or not hmac.compare_digest(x_api_key, API_KEY):
        raise HTTPException(401, "Invalid API key")


def require_admin(x_admin_key: Optional[str] = Header(default=None)):
    if not ADMIN_KEY:
        raise HTTPException(403, "ADMIN_KEY is not set in server/.env, editing is disabled")
    if not x_admin_key or not hmac.compare_digest(x_admin_key, ADMIN_KEY):
        raise HTTPException(401, "Wrong admin key")


# --------------------------------------------------------------------- start
def lan_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))     # no packet is sent, no internet needed
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except Exception:
        pass
    return sorted(i for i in ips if not i.startswith("127."))


@asynccontextmanager
async def lifespan(app: FastAPI):
    print("\n" + "=" * 60)
    print(" Attendance RFID server is running")
    print("=" * 60)
    for ip in lan_ips():
        print(f" Dashboard:           http://{ip}:{PORT}")
        print(f" ESP32 SERVER_URL:    \"http://{ip}:{PORT}\"   (in sketch/config.h)")
    print(f" Late after:          {LATE_AFTER} ({APP_TIMEZONE})")
    if not API_KEY:
        print(" WARNING: API_KEY is empty, anyone on the network can send taps")
    if not ADMIN_KEY:
        print(" WARNING: ADMIN_KEY is empty, dashboard editing is disabled")
    try:
        get_pool()
        print(" Database:            connected")
    except HTTPException as e:
        print(f" Database:            NOT connected -> {e.detail}")
    print("=" * 60 + "\n")
    yield


app = FastAPI(title="Attendance RFID", version="2.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(BASE / "static" / "index.html")


# ====================================================== ESP32 -> server =====
class TapPayload(BaseModel):
    uid: str = Field(min_length=1, max_length=32)
    device: str = Field(default="door-1", min_length=1, max_length=80)
    # Older firmware also sent "date" and "time". They are accepted but ignored:
    # the server clock is the only clock that counts.


UID_RE = re.compile(r"^[0-9A-F]{4,20}$")


@app.post("/api/tap", dependencies=[Depends(require_device)])
def receive_tap(p: TapPayload):
    uid = p.uid.strip().upper()
    if not UID_RE.match(uid):
        raise HTTPException(400, "uid must be 4-20 hex characters")
    touch_device(p.device)

    with cursor() as cur:
        cur.execute("""SELECT c.uid, c.active, s.id, s.name
                         FROM cards c JOIN students s ON s.id = c.student_id
                        WHERE upper(c.uid) = %(uid)s LIMIT 1""", {"uid": uid})
        card = cur.fetchone()

        # --- enrol mode: the dashboard is waiting for a new card -------------
        if ENROL and ENROL["expires"] > time.time() and not card:
            cur.execute("INSERT INTO cards (uid, student_id) VALUES (%(u)s, %(s)s)",
                        {"u": uid, "s": ENROL["student_id"]})
            cur.execute("DELETE FROM unknown WHERE upper(uid) = %(u)s", {"u": uid})
            name = ENROL["name"]
            ENROL.clear()
            log_event(uid, name, "enrolled", p.device)
            return {"status": "enrolled", "name": name, "uid": uid}

        if not card:
            cur.execute("INSERT INTO unknown (uid, device) VALUES (%(u)s, %(d)s)",
                        {"u": uid, "d": p.device})
            log_event(uid, "", "unknown", p.device)
            return {"status": "unknown", "name": "", "uid": uid}

        if not card["active"]:
            log_event(uid, card["name"], "disabled", p.device)
            return {"status": "disabled", "name": card["name"], "uid": uid}

        cur.execute("""
            INSERT INTO attendance (student_id, device, tapped_at, attendance_date, status)
            VALUES (%(sid)s, %(dev)s, now(), (now() AT TIME ZONE %(tz)s)::date,
                    CASE WHEN (now() AT TIME ZONE %(tz)s)::time > %(cut)s::time
                         THEN 'late' ELSE 'on_time' END)
            ON CONFLICT (student_id, attendance_date) DO NOTHING
            RETURNING status""",
            {"sid": card["id"], "dev": p.device, "tz": APP_TIMEZONE, "cut": LATE_AFTER})
        row = cur.fetchone()

    if row is None:
        log_event(uid, card["name"], "duplicate", p.device)
        return {"status": "duplicate", "name": card["name"], "uid": uid}
    late = row["status"] == "late"
    log_event(uid, card["name"], "ok", p.device, late)
    return {"status": "ok", "name": card["name"], "uid": uid, "late": late}


class Heartbeat(BaseModel):
    device: str = Field(default="door-1", max_length=80)
    ip: str = ""
    rssi: Optional[int] = None


@app.post("/api/heartbeat", dependencies=[Depends(require_device)])
def heartbeat(h: Heartbeat):
    touch_device(h.device, h.ip, h.rssi)
    return {"status": "ok"}


# ======================================================== dashboard (read) ==
@app.get("/api/health")
def health():
    r = query("SELECT current_database() AS database, now() AS server_time")[0]
    return {"status": "ok", **r, "timezone": APP_TIMEZONE, "late_after": LATE_AFTER}


@app.get("/api/live")
def live():
    now = time.time()
    devices = [{"device": k, "ip": v.get("ip", ""), "rssi": v.get("rssi"),
                "seconds_ago": int(now - v["last_seen"]),
                "online": now - v["last_seen"] < ONLINE_SECONDS}
               for k, v in DEVICES.items()]
    enrol = None
    if ENROL and ENROL["expires"] > now:
        enrol = {"student_id": ENROL["student_id"], "name": ENROL["name"],
                 "seconds_left": int(ENROL["expires"] - now)}
    return {"events": list(LIVE_EVENTS)[:12], "devices": devices, "enrol": enrol}


@app.get("/api/dashboard")
def dashboard(day: Optional[date] = None):
    if day is None:
        day = local_today()
    s = query("""
        SELECT (SELECT COUNT(*) FROM students) AS total_students,
               COUNT(*) FILTER (WHERE status = 'on_time') AS on_time,
               COUNT(*) FILTER (WHERE status = 'late')    AS late,
               COUNT(*)                                   AS present
          FROM attendance WHERE attendance_date = %(d)s""", {"d": day})[0]
    s["absent"] = max(int(s["total_students"]) - int(s["present"]), 0)
    s["attendance_rate"] = round(s["present"] / s["total_students"] * 100, 1) if s["total_students"] else 0
    s["date"] = day.isoformat()
    recent = query(UID_SELECT + """
        WHERE a.attendance_date = %(d)s ORDER BY a.tapped_at DESC LIMIT 8""",
                   {"d": day, "tz": APP_TIMEZONE})
    return {"summary": s, "recent": recent}


# Shared SELECT: card UIDs are aggregated with a subquery, so a student with two
# cards no longer produces duplicate rows or inflated counts.
UID_SELECT = """
    SELECT a.id, st.name, st.student_no,
           (SELECT string_agg(c.uid, ', ' ORDER BY c.uid) FROM cards c WHERE c.student_id = st.id) AS uid,
           a.device, a.tapped_at, a.attendance_date, a.status,
           to_char(a.tapped_at AT TIME ZONE %(tz)s, 'HH24:MI:SS') AS tap_time
      FROM attendance a JOIN students st ON st.id = a.student_id """


def like_filter(search: str, params: dict) -> str:
    params["like"] = f"%{search}%"
    return """ AND (st.name ILIKE %(like)s OR st.student_no ILIKE %(like)s OR EXISTS
              (SELECT 1 FROM cards c WHERE c.student_id = st.id AND c.uid ILIKE %(like)s))"""


def attendance_rows(start, end, status=None, search=None, limit=300):
    start = start or (local_today() - timedelta(days=30))
    end = end or local_today()
    if start > end:
        raise HTTPException(400, "Start date is after end date")
    params = {"start": start, "end": end, "limit": limit, "tz": APP_TIMEZONE}
    sql = UID_SELECT + " WHERE a.attendance_date BETWEEN %(start)s AND %(end)s"
    if status in ("on_time", "late"):
        sql += " AND a.status = %(status)s"
        params["status"] = status
    if search:
        sql += like_filter(search, params)
    sql += " ORDER BY a.tapped_at DESC LIMIT %(limit)s"
    return query(sql, params)


@app.get("/api/attendance")
def attendance(start: Optional[date] = None, end: Optional[date] = None,
               status: Optional[str] = None, search: Optional[str] = None,
               limit: int = Query(300, ge=1, le=2000)):
    return attendance_rows(start, end, status, search, limit)


@app.get("/api/students")
def students(search: Optional[str] = None):
    params = {}
    where = ""
    if search:
        params["like"] = f"%{search}%"
        where = """WHERE s.name ILIKE %(like)s OR s.student_no ILIKE %(like)s OR EXISTS
                   (SELECT 1 FROM cards c WHERE c.student_id = s.id AND c.uid ILIKE %(like)s)"""
    return query(f"""
        SELECT s.id, s.name, s.student_no,
               COALESCE((SELECT json_agg(json_build_object('uid', c.uid, 'active', c.active) ORDER BY c.uid)
                           FROM cards c WHERE c.student_id = s.id), '[]'::json) AS cards,
               (SELECT COUNT(*) FROM attendance a WHERE a.student_id = s.id) AS attendance_count,
               (SELECT COUNT(*) FROM attendance a WHERE a.student_id = s.id AND a.status = 'late') AS late_count
          FROM students s {where} ORDER BY s.name""", params)


@app.get("/api/unknown")
def unknown(start: Optional[date] = None, end: Optional[date] = None):
    start = start or (local_today() - timedelta(days=30))
    end = end or local_today()
    return query("""
        SELECT g.uid, g.scans, g.last_seen, g.device,
               (SELECT s.name FROM cards c JOIN students s ON s.id = c.student_id
                 WHERE upper(c.uid) = g.uid LIMIT 1) AS registered_to
          FROM (SELECT upper(u.uid) AS uid, COUNT(*) AS scans, MAX(u.tapped_at) AS last_seen,
                       (array_agg(u.device ORDER BY u.tapped_at DESC))[1] AS device
                  FROM unknown u
                 WHERE (u.tapped_at AT TIME ZONE %(tz)s)::date BETWEEN %(s)s AND %(e)s
                 GROUP BY upper(u.uid)) g
         ORDER BY g.last_seen DESC LIMIT 300""",
        {"tz": APP_TIMEZONE, "s": start, "e": end})


@app.get("/api/trends")
def trends(days: int = Query(14, ge=7, le=90)):
    return query("""
        WITH d AS (SELECT generate_series(%(end)s::date - (%(n)s - 1), %(end)s::date, '1 day')::date AS day)
        SELECT d.day, COUNT(a.id) AS present,
               COUNT(a.id) FILTER (WHERE a.status = 'late')    AS late,
               COUNT(a.id) FILTER (WHERE a.status = 'on_time') AS on_time
          FROM d LEFT JOIN attendance a ON a.attendance_date = d.day
         GROUP BY d.day ORDER BY d.day""", {"end": local_today(), "n": days})


@app.get("/api/export.csv")
def export_csv(start: Optional[date] = None, end: Optional[date] = None,
               status: Optional[str] = None, search: Optional[str] = None):
    rows = attendance_rows(start, end, status, search, 2000)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["student_no", "name", "uid", "date", "time", "status", "device"])
    for r in rows:
        w.writerow([r["student_no"], r["name"], r["uid"], r["attendance_date"],
                    r["tap_time"],
                    r["status"], r["device"]])
    name = f"attendance-{start or 'start'}-{end or 'today'}.csv"
    return StreamingResponse(iter([out.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ======================================================= dashboard (edit) ===
@app.get("/api/admin/check", dependencies=[Depends(require_admin)])
def admin_check():
    return {"status": "ok"}


class NewStudent(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    student_no: Optional[str] = Field(default=None, max_length=40)


@app.post("/api/students", dependencies=[Depends(require_admin)])
def add_student(s: NewStudent):
    try:
        with cursor() as cur:
            cur.execute("INSERT INTO students (name, student_no) VALUES (%s, %s) RETURNING id",
                        (s.name.strip(), (s.student_no or "").strip() or None))
            return {"status": "ok", "id": cur.fetchone()["id"]}
    except psycopg2.errors.UniqueViolation:
        raise HTTPException(409, "That student ID already exists")


class AssignCard(BaseModel):
    uid: str
    student_id: int


@app.post("/api/cards/assign", dependencies=[Depends(require_admin)])
def assign_card(a: AssignCard):
    uid = a.uid.strip().upper()
    if not UID_RE.match(uid):
        raise HTTPException(400, "Invalid UID")
    try:
        with cursor() as cur:
            cur.execute("INSERT INTO cards (uid, student_id) VALUES (%s, %s)", (uid, a.student_id))
            cur.execute("DELETE FROM unknown WHERE upper(uid) = %s", (uid,))
    except psycopg2.errors.UniqueViolation:
        raise HTTPException(409, "That card is already assigned")
    except psycopg2.errors.ForeignKeyViolation:
        raise HTTPException(404, "Student not found")
    return {"status": "ok"}


class CardActive(BaseModel):
    active: bool


@app.post("/api/cards/{uid}/active", dependencies=[Depends(require_admin)])
def card_active(uid: str, c: CardActive):
    with cursor() as cur:
        cur.execute("UPDATE cards SET active = %s WHERE upper(uid) = upper(%s)", (c.active, uid))
        if cur.rowcount == 0:
            raise HTTPException(404, "Card not found")
    return {"status": "ok"}


@app.delete("/api/cards/{uid}", dependencies=[Depends(require_admin)])
def remove_card(uid: str):
    with cursor() as cur:
        cur.execute("DELETE FROM cards WHERE upper(uid) = upper(%s)", (uid,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Card not found")
    return {"status": "ok"}


@app.delete("/api/attendance/{att_id}", dependencies=[Depends(require_admin)])
def delete_attendance(att_id: int):
    with cursor() as cur:
        cur.execute("DELETE FROM attendance WHERE id = %s", (att_id,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Record not found")
    return {"status": "ok"}


@app.delete("/api/unknown/{uid}", dependencies=[Depends(require_admin)])
def dismiss_unknown(uid: str):
    with cursor() as cur:
        cur.execute("DELETE FROM unknown WHERE upper(uid) = upper(%s)", (uid,))
    return {"status": "ok"}


class EnrolRequest(BaseModel):
    student_id: int
    seconds: int = Field(default=60, ge=10, le=300)


@app.post("/api/enrol", dependencies=[Depends(require_admin)])
def start_enrol(e: EnrolRequest):
    rows = query("SELECT name FROM students WHERE id = %(i)s", {"i": e.student_id})
    if not rows:
        raise HTTPException(404, "Student not found")
    ENROL.clear()
    ENROL.update(student_id=e.student_id, name=rows[0]["name"], expires=time.time() + e.seconds)
    return {"status": "ok", "seconds": e.seconds}


@app.delete("/api/enrol", dependencies=[Depends(require_admin)])
def cancel_enrol():
    ENROL.clear()
    return {"status": "ok"}
