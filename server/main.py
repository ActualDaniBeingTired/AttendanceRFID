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
from datetime import date, datetime, time as clock_time, timedelta, timezone
from pathlib import Path
from typing import Optional

import psycopg2
from psycopg2 import sql as pgsql
from psycopg2.extras import Json, RealDictCursor
from psycopg2.pool import ThreadedConnectionPool
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from migrate import check_backup, migrate, restore

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")

DATABASE_URL = os.getenv("DATABASE_URL", "")
APP_TIMEZONE = os.getenv("APP_TIMEZONE", "Asia/Jakarta")
API_KEY = os.getenv("API_KEY", "")          # shared with the ESP32 (config.h)
ADMIN_KEY = os.getenv("ADMIN_KEY", "")      # asked by the dashboard for edits
LATE_AFTER = os.getenv("LATE_AFTER", "07:30")   # only the default, the dashboard can change it
EARLY_MINUTES = 15          # taps count for a class from this long before it starts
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
            new_pool = ThreadedConnectionPool(1, 10, DATABASE_URL, connect_timeout=5,
                                              cursor_factory=RealDictCursor)
            try:
                conn = new_pool.getconn()
                with conn, conn.cursor() as cur:
                    migrate(cur)
                new_pool.putconn(conn)
            except Exception:
                new_pool.closeall()
                raise
            pool = new_pool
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


def late_after(cur) -> clock_time:
    """Late time used when no class is running."""
    cur.execute("SELECT value FROM settings WHERE key = 'late_after'")
    row = cur.fetchone()
    return clock_time(*map(int, (row["value"] if row else LATE_AFTER).split(":")))


# ---------------------------------------------------------- recorded changes
# Every edit from the dashboard goes through change(). It saves the old and new
# version of each row in the "changes" table, which is what makes Undo possible.
KEYS = {"students": "id", "classes": "id", "cards": "uid", "attendance": "id",
        "unknown": "id", "settings": "key"}         # parents first (foreign keys)


class Change:
    def __init__(self, cur, summary=""):
        self.cur, self.summary, self.steps, self.id = cur, summary, [], None

    def _run(self, statement, table, params, **parts):
        self.cur.execute(pgsql.SQL(statement).format(t=pgsql.Identifier(table), **parts), params)
        return [r["r"] for r in self.cur.fetchall()]

    def _add(self, table, before, after):
        self.steps.append({"table": table, "before": before, "after": after})

    def insert(self, table, values):
        row = self._run("INSERT INTO {t} AS t ({cols}) VALUES ({vals}) RETURNING to_jsonb(t) AS r",
                        table, list(values.values()),
                        cols=pgsql.SQL(", ").join(map(pgsql.Identifier, values)),
                        vals=pgsql.SQL(", ").join(pgsql.Placeholder() * len(values)))[0]
        self._add(table, None, row)
        return row

    def update(self, table, where, params, values):
        """Updates one row and returns its old version, or None if it does not exist."""
        found = self._run("SELECT to_jsonb(t) AS r FROM {t} t WHERE " + where + " FOR UPDATE", table, params)
        if not found:
            return None
        key = KEYS[table]
        sets = pgsql.SQL(", ").join(pgsql.SQL("{} = %s").format(pgsql.Identifier(c)) for c in values)
        after = self._run("UPDATE {t} AS t SET {sets} WHERE {key} = %s RETURNING to_jsonb(t) AS r",
                          table, [*values.values(), found[0][key]], key=pgsql.Identifier(key), sets=sets)[0]
        self._add(table, found[0], after)
        return found[0]

    def delete(self, table, where, params):
        rows = self._run("DELETE FROM {t} AS t WHERE " + where + " RETURNING to_jsonb(t) AS r", table, params)
        for r in rows:
            self._add(table, r, None)
        return rows

    def save(self):
        if any(x["before"] != x["after"] for x in self.steps):
            self.cur.execute("INSERT INTO changes (summary, steps) VALUES (%s, %s) RETURNING id",
                             (self.summary, Json(self.steps)))
            self.id = self.cur.fetchone()["id"]


@contextmanager
def change(summary="", unique="That already exists", missing="Not found"):
    """One recorded edit. Database conflicts become readable messages."""
    try:
        with cursor() as cur:
            c = Change(cur, summary)
            yield c
            c.save()
    except psycopg2.errors.UniqueViolation:
        raise HTTPException(409, unique)
    except psycopg2.errors.ForeignKeyViolation:
        raise HTTPException(404, missing)


def undo_steps(cur, steps):
    """Puts the old rows back. Stops if something changed again in the meantime."""
    # (SELECT r FROM table r LIMIT 0) below is an empty row of that table. NULL::table
    # would be shorter, but "unknown" is also the name of a built-in PostgreSQL type.
    order = list(KEYS)

    def run(statement, table, params, **parts):
        cur.execute(pgsql.SQL(statement).format(t=pgsql.Identifier(table),
                                                key=pgsql.Identifier(KEYS[table]), **parts), params)

    for x in sorted(steps, key=lambda x: -order.index(x["table"])):          # children first
        if x["after"] is None:
            continue
        key = x["after"][KEYS[x["table"]]]
        run("SELECT to_jsonb(t) = %s::jsonb AS same FROM {t} t WHERE {key} = %s FOR UPDATE",
            x["table"], (Json(x["after"]), key))
        row = cur.fetchone()
        if not row or not row["same"]:
            raise HTTPException(409, "This was changed again later. Undo the newer change first.")
        if x["before"] is None:
            run("DELETE FROM {t} WHERE {key} = %s", x["table"], (key,))

    for x in sorted(steps, key=lambda x: order.index(x["table"])):           # parents first
        if x["before"] is None:
            continue
        if x["after"] is None:
            run("""INSERT INTO {t} OVERRIDING SYSTEM VALUE
                   SELECT * FROM jsonb_populate_record((SELECT r FROM {t} r LIMIT 0), %s::jsonb)""", x["table"], (Json(x["before"]),))
        else:
            cols = [pgsql.Identifier(c) for c in x["before"] if c != KEYS[x["table"]]]
            run("""UPDATE {t} AS t SET {sets} FROM jsonb_populate_record((SELECT r FROM {t} r LIMIT 0), %s::jsonb) AS old
                    WHERE t.{key} = old.{key}""", x["table"], (Json(x["before"]),),
                sets=pgsql.SQL(", ").join(pgsql.SQL("{c} = old.{c}").format(c=c) for c in cols))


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
    print(f" Time zone:           {APP_TIMEZONE}")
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


def class_late_from(c) -> datetime:
    return datetime.combine(c["class_date"], c["start_time"]) + timedelta(minutes=c["late_minutes"])


def session_at(cur, now: datetime, student_id=0) -> dict:
    """The class a tap belongs to. id is None when no class is running.

    Between two classes a student can fit both (the first still runs, the next is
    about to start). Then the one without a record yet wins.
    """
    cur.execute("""
        SELECT c.*, EXISTS (SELECT 1 FROM attendance a WHERE a.class_id = c.id AND a.student_id = %(sid)s
                               AND a.status IN ('on_time', 'late')) AS done
          FROM classes c
         WHERE c.class_date + c.start_time <= %(now)s + make_interval(mins => %(early)s)
           AND c.class_date + c.end_time >= %(now)s
         ORDER BY done, c.class_date, c.start_time LIMIT 1""",
        {"sid": student_id, "now": now, "early": EARLY_MINUTES})
    c = cur.fetchone()
    if c:
        return {**c, "late_from": class_late_from(c)}
    return {"id": None, "late_from": datetime.combine(now.date(), late_after(cur))}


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
            name = ENROL["name"]
            c = Change(cur, f"Registered card {uid} to {name}")
            c.insert("cards", {"uid": uid, "student_id": ENROL["student_id"]})
            c.delete("unknown", "upper(uid) = %s", (uid,))
            c.save()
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

        cur.execute("SELECT now() AT TIME ZONE %s AS t", (APP_TIMEZONE,))
        now = cur.fetchone()["t"]
        session = session_at(cur, now, card["id"])
        # A student marked sick or excused who shows up anyway becomes present.
        cur.execute("""
            INSERT INTO attendance (student_id, device, tapped_at, attendance_date, class_id, status)
            VALUES (%(sid)s, %(dev)s, now(), %(day)s, %(class)s, %(status)s)
            ON CONFLICT (student_id, attendance_date, (COALESCE(class_id, 0))) DO UPDATE
               SET device = EXCLUDED.device, tapped_at = EXCLUDED.tapped_at, status = EXCLUDED.status
             WHERE attendance.status IN ('sick', 'excused')
            RETURNING status""",
            {"sid": card["id"], "dev": p.device, "day": now.date(), "class": session["id"],
             "status": "late" if now > session["late_from"] else "on_time"})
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
    with cursor() as cur:
        cur.execute("SELECT current_database() AS database, now() AS server_time, now() AT TIME ZONE %s AS t",
                    (APP_TIMEZONE,))
        r = dict(cur.fetchone())
        session = session_at(cur, r.pop("t"))
        current = None
        if session["id"]:
            current = {k: session[k] for k in ("id", "name", "start_time", "end_time")}
            current["late_from"] = session["late_from"].time()
        return {"status": "ok", **r, "timezone": APP_TIMEZONE, "late_after": late_after(cur),
                "current_class": current}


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
def dashboard(day: Optional[date] = None, class_id: Optional[int] = None):
    """Numbers for one day, or for one class when class_id is given."""
    if day is None:
        day = local_today()
    params = {"d": day, "c": class_id, "tz": APP_TIMEZONE}
    # one row per student; with several classes on a day, "late" wins over "on time"
    people = query("""
        SELECT s.id, s.name, s.student_no, m.status
          FROM students s LEFT JOIN LATERAL (
               SELECT a.status FROM attendance a
                WHERE a.student_id = s.id AND a.attendance_date = %(d)s
                  AND (%(c)s::int IS NULL OR a.class_id = %(c)s)
                ORDER BY array_position(ARRAY['late', 'on_time', 'sick', 'excused'], a.status) LIMIT 1) m ON TRUE
         WHERE m.status IS NOT NULL OR s.added_on IS NULL OR s.added_on <= %(d)s
         ORDER BY s.name""", params)

    def count(*statuses):
        return sum(x["status"] in statuses for x in people)

    present, away = count("on_time", "late"), count("sick", "excused")
    expected = len(people) - away
    recent = query(UID_SELECT + """
        WHERE a.attendance_date = %(d)s AND a.status IN ('on_time', 'late')
          AND (%(c)s::int IS NULL OR a.class_id = %(c)s)
        ORDER BY a.tapped_at DESC LIMIT 8""", params)
    day_classes = query("""SELECT id, name, start_time, end_time FROM classes
                            WHERE class_date = %(d)s ORDER BY start_time""", params)
    return {"summary": {"date": day, "total_students": len(people), "present": present,
                        "on_time": count("on_time"), "late": count("late"), "away": away,
                        "absent": count(None),
                        "attendance_rate": round(present / expected * 100, 1) if expected else 0},
            "not_present": [x for x in people if x["status"] not in ("on_time", "late")],
            "classes": day_classes, "recent": recent}


# Shared SELECT: card UIDs are aggregated with a subquery, so a student with two
# cards no longer produces duplicate rows or inflated counts.
UID_SELECT = """
    SELECT a.id, st.name, st.student_no,
           (SELECT string_agg(c.uid, ', ' ORDER BY c.uid) FROM cards c WHERE c.student_id = st.id) AS uid,
           a.device, a.tapped_at, a.attendance_date, a.status, a.class_id, k.name AS class_name,
           CASE WHEN a.status IN ('on_time', 'late')
                THEN to_char(a.tapped_at AT TIME ZONE %(tz)s, 'HH24:MI:SS') END AS tap_time
      FROM attendance a JOIN students st ON st.id = a.student_id
           LEFT JOIN classes k ON k.id = a.class_id """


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
    if status in ("on_time", "late", "sick", "excused"):
        sql += " AND a.status = %(status)s"
        params["status"] = status
    if search:
        sql += like_filter(search, params)
    sql += " ORDER BY a.tapped_at DESC LIMIT %(limit)s"
    return query(sql, params)


@app.get("/api/attendance")
def attendance(start: Optional[date] = None, end: Optional[date] = None,
               status: Optional[str] = None, search: Optional[str] = None,
               limit: int = Query(500, ge=1, le=2000)):
    return attendance_rows(start, end, status, search, limit)


# What each student was expected to attend, and what happened.
#   * a class counts once it has ended (or as soon as the student has a record)
#   * a day without classes counts once it is over, if anybody tapped that day
#     (so weekends and holidays do not make everyone absent)
#   * days before a student was added do not count
# "status" is NULL when the student was absent.
MARKS = """
    WITH sessions AS (
        SELECT c.class_date AS day, c.id AS class_id, c.name AS class_name, c.start_time,
               c.class_date + c.end_time < (now() AT TIME ZONE %(tz)s) AS counts
          FROM classes c
        UNION ALL
        SELECT d.day, NULL, NULL, NULL,
               d.tapped AND d.day < (now() AT TIME ZONE %(tz)s)::date
               AND NOT EXISTS (SELECT 1 FROM classes c WHERE c.class_date = d.day)
          FROM (SELECT attendance_date AS day, bool_or(status IN ('on_time', 'late')) AS tapped
                  FROM attendance WHERE class_id IS NULL GROUP BY 1) d),
    marks AS (
        SELECT s.id AS student_id, x.*, a.status, a.tapped_at
          FROM students s CROSS JOIN sessions x
               LEFT JOIN attendance a ON a.student_id = s.id AND a.attendance_date = x.day
                                     AND a.class_id IS NOT DISTINCT FROM x.class_id
         WHERE a.id IS NOT NULL OR (x.counts AND (s.added_on IS NULL OR x.day >= s.added_on))),
    totals AS (
        SELECT student_id,
               COUNT(*) FILTER (WHERE status = 'on_time')             AS on_time,
               COUNT(*) FILTER (WHERE status = 'late')                AS late,
               COUNT(*) FILTER (WHERE status IN ('sick', 'excused'))  AS away,
               COUNT(*) FILTER (WHERE status IS NULL)                 AS absent
          FROM marks GROUP BY student_id)
"""
# Sick and excused are left out, so they neither help nor hurt the percentage.
RATE = "ROUND((t.on_time + t.late) * 100.0 / NULLIF(t.on_time + t.late + t.absent, 0))::int"


@app.get("/api/students")
def students(search: Optional[str] = None):
    params = {"tz": APP_TIMEZONE}
    where = ""
    if search:
        params["like"] = f"%{search}%"
        where = """WHERE s.name ILIKE %(like)s OR s.student_no ILIKE %(like)s OR EXISTS
                   (SELECT 1 FROM cards c WHERE c.student_id = s.id AND c.uid ILIKE %(like)s)"""
    return query(f"""{MARKS}
        SELECT s.id, s.name, s.student_no,
               COALESCE((SELECT json_agg(json_build_object('uid', c.uid, 'active', c.active) ORDER BY c.uid)
                           FROM cards c WHERE c.student_id = s.id), '[]'::json) AS cards,
               (SELECT COUNT(*) FROM attendance a WHERE a.student_id = s.id) AS attendance_count,
               COALESCE(t.late, 0) AS late_count, COALESCE(t.absent, 0) AS absent_count, {RATE} AS rate
          FROM students s LEFT JOIN totals t ON t.student_id = s.id {where} ORDER BY s.name""", params)


@app.get("/api/students/{student_id}/history")
def student_history(student_id: int):
    params = {"tz": APP_TIMEZONE, "id": student_id}
    found = query(f"""{MARKS}
        SELECT s.id, s.name, s.student_no, COALESCE(t.on_time, 0) AS on_time,
               COALESCE(t.late, 0) AS late, COALESCE(t.away, 0) AS away, COALESCE(t.absent, 0) AS absent,
               {RATE} AS rate
          FROM students s LEFT JOIN totals t ON t.student_id = s.id WHERE s.id = %(id)s""", params)
    if not found:
        raise HTTPException(404, "Student not found")
    history = query(f"""{MARKS}
        SELECT day, class_name, COALESCE(status, 'absent') AS status,
               CASE WHEN status IN ('on_time', 'late')
                    THEN to_char(tapped_at AT TIME ZONE %(tz)s, 'HH24:MI:SS') END AS tap_time
          FROM marks WHERE student_id = %(id)s
         ORDER BY day DESC, start_time DESC NULLS LAST LIMIT 500""", params)
    return {"student": found[0], "history": history}


@app.get("/api/classes")
def classes():
    """Today and later first (soonest on top), then past classes (newest on top)."""
    return query("""
        WITH n AS (SELECT (now() AT TIME ZONE %(tz)s) AS t)
        SELECT c.*, to_char(c.start_time + make_interval(mins => c.late_minutes), 'HH24:MI') AS late_from,
               CASE WHEN c.class_date + c.end_time < n.t THEN 'ended'
                    WHEN c.class_date + c.start_time > n.t THEN 'upcoming' ELSE 'now' END AS state,
               (SELECT COUNT(*) FROM attendance a WHERE a.class_id = c.id) AS records,
               (SELECT COUNT(*) FROM attendance a WHERE a.class_id = c.id
                                                    AND a.status IN ('on_time', 'late')) AS present
          FROM classes c, n
         ORDER BY c.class_date < n.t::date,
                  CASE WHEN c.class_date >= n.t::date THEN c.class_date + c.start_time END,
                  c.class_date + c.start_time DESC
         LIMIT 300""", {"tz": APP_TIMEZONE})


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
        SELECT d.day, COUNT(x.late) AS present,
               COUNT(*) FILTER (WHERE x.late)     AS late,
               COUNT(*) FILTER (WHERE NOT x.late) AS on_time
          FROM d LEFT JOIN (SELECT attendance_date, student_id, bool_or(status = 'late') AS late
                              FROM attendance WHERE status IN ('on_time', 'late')
                             GROUP BY 1, 2) x ON x.attendance_date = d.day
         GROUP BY d.day ORDER BY d.day""", {"end": local_today(), "n": days})


@app.get("/api/export.csv")
def export_csv(start: Optional[date] = None, end: Optional[date] = None,
               status: Optional[str] = None, search: Optional[str] = None):
    rows = attendance_rows(start, end, status, search, 100000)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["student_no", "name", "uid", "date", "class", "time", "status", "device"])
    for r in rows:
        w.writerow([r["student_no"], r["name"], r["uid"], r["attendance_date"],
                    r["class_name"], r["tap_time"],
                    r["status"], r["device"]])
    name = f"attendance-{start or 'start'}-{end or 'today'}.csv"
    return StreamingResponse(iter([out.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ======================================================= dashboard (edit) ===
@app.get("/api/admin/check", dependencies=[Depends(require_admin)])
def admin_check():
    return {"status": "ok"}


class StudentForm(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    student_no: Optional[str] = Field(default=None, max_length=40)

    def cleaned(self):
        """Without extra spaces. An empty student ID becomes NULL."""
        name = self.name.strip()
        if not name:
            raise HTTPException(400, "Name cannot be empty")
        return {"name": name, "student_no": (self.student_no or "").strip() or None}


DUPLICATE_ID = "That student ID already exists"


@app.post("/api/students", dependencies=[Depends(require_admin)])
def add_student(s: StudentForm):
    values = {**s.cleaned(), "added_on": local_today()}
    with change(f"Added student {values['name']}", unique=DUPLICATE_ID) as c:
        row = c.insert("students", values)
    return {"status": "ok", "id": row["id"], "change_id": c.id}


@app.put("/api/students/{student_id}", dependencies=[Depends(require_admin)])
def edit_student(student_id: int, s: StudentForm):
    values = s.cleaned()
    with change(f"Edited student {values['name']}", unique=DUPLICATE_ID) as c:
        if not c.update("students", "id = %s", (student_id,), values):
            raise HTTPException(404, "Student not found")
    if ENROL.get("student_id") == student_id:
        ENROL["name"] = values["name"]
    return {"status": "ok", "change_id": c.id}


@app.delete("/api/students/{student_id}", dependencies=[Depends(require_admin)])
def delete_student(student_id: int):
    """Deletes the student with their cards and attendance, all or nothing."""
    if ENROL.get("student_id") == student_id:
        ENROL.clear()          # do not register a card to a student who is gone
    with change() as c:
        c.delete("attendance", "student_id = %s", (student_id,))
        c.delete("cards", "student_id = %s", (student_id,))
        rows = c.delete("students", "id = %s", (student_id,))
        if not rows:
            raise HTTPException(404, "Student not found")
        c.summary = f"Deleted student {rows[0]['name']}"
    return {"status": "ok", "change_id": c.id}


class AssignCard(BaseModel):
    uid: str
    student_id: int


@app.post("/api/cards/assign", dependencies=[Depends(require_admin)])
def assign_card(a: AssignCard):
    uid = a.uid.strip().upper()
    if not UID_RE.match(uid):
        raise HTTPException(400, "Invalid UID")
    with change(f"Added card {uid}", unique="That card is already assigned", missing="Student not found") as c:
        c.insert("cards", {"uid": uid, "student_id": a.student_id})
        c.delete("unknown", "upper(uid) = %s", (uid,))
    return {"status": "ok", "change_id": c.id}


class CardActive(BaseModel):
    active: bool


@app.post("/api/cards/{uid}/active", dependencies=[Depends(require_admin)])
def card_active(uid: str, a: CardActive):
    with change(f"{'Enabled' if a.active else 'Disabled'} card {uid.upper()}") as c:
        if not c.update("cards", "upper(uid) = upper(%s)", (uid,), {"active": a.active}):
            raise HTTPException(404, "Card not found")
    return {"status": "ok", "change_id": c.id}


class CardOwner(BaseModel):
    student_id: int


@app.put("/api/cards/{uid}", dependencies=[Depends(require_admin)])
def move_card(uid: str, o: CardOwner):
    """Give a registered card to another student."""
    with change(f"Moved card {uid.upper()}", missing="Student not found") as c:
        if not c.update("cards", "upper(uid) = upper(%s)", (uid,), {"student_id": o.student_id}):
            raise HTTPException(404, "Card not found")
    return {"status": "ok", "change_id": c.id}


@app.delete("/api/cards/{uid}", dependencies=[Depends(require_admin)])
def remove_card(uid: str):
    with change(f"Removed card {uid.upper()}") as c:
        if not c.delete("cards", "upper(uid) = upper(%s)", (uid,)):
            raise HTTPException(404, "Card not found")
    return {"status": "ok", "change_id": c.id}


class ClassForm(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    class_date: date
    start_time: clock_time
    end_time: clock_time
    late_minutes: int = Field(default=15, ge=0, le=240)

    def cleaned(self):
        name = self.name.strip()
        if not name:
            raise HTTPException(400, "Class name cannot be empty")
        if self.end_time <= self.start_time:
            raise HTTPException(400, "The class must end after it starts")
        return {"name": name, "class_date": self.class_date, "start_time": self.start_time,
                "end_time": self.end_time, "late_minutes": self.late_minutes}


def check_overlap(cur, v, own_id=0):
    """One reader means one class at a time, otherwise a tap could belong to two."""
    cur.execute("LOCK TABLE classes IN SHARE ROW EXCLUSIVE MODE")     # two people saving at once
    cur.execute("""SELECT name, to_char(start_time, 'HH24:MI') AS s, to_char(end_time, 'HH24:MI') AS e
                     FROM classes WHERE class_date = %s AND start_time < %s AND end_time > %s AND id <> %s LIMIT 1""",
                (v["class_date"], v["end_time"], v["start_time"], own_id))
    other = cur.fetchone()
    if other:
        raise HTTPException(409, f"Overlaps with {other['name']} ({other['s']} to {other['e']})")


@app.post("/api/classes", dependencies=[Depends(require_admin)])
def add_class(f: ClassForm):
    values = f.cleaned()
    with change(f"Added class {values['name']}") as c:
        check_overlap(c.cur, values)
        row = c.insert("classes", values)
    return {"status": "ok", "id": row["id"], "change_id": c.id}


@app.put("/api/classes/{class_id}", dependencies=[Depends(require_admin)])
def edit_class(class_id: int, f: ClassForm):
    values = f.cleaned()
    with change(f"Edited class {values['name']}") as c:
        check_overlap(c.cur, values, class_id)
        old = c.update("classes", "id = %s", (class_id,), values)
        if not old:
            raise HTTPException(404, "Class not found")
        if old["class_date"] != values["class_date"].isoformat():
            c.cur.execute("SELECT 1 FROM attendance WHERE class_id = %s LIMIT 1", (class_id,))
            if c.cur.fetchone():
                raise HTTPException(409, "This class already has attendance, so its date cannot change")
    return {"status": "ok", "change_id": c.id}


@app.delete("/api/classes/{class_id}", dependencies=[Depends(require_admin)])
def delete_class(class_id: int):
    with change() as c:
        c.delete("attendance", "class_id = %s", (class_id,))
        rows = c.delete("classes", "id = %s", (class_id,))
        if not rows:
            raise HTTPException(404, "Class not found")
        c.summary = f"Deleted class {rows[0]['name']}"
    return {"status": "ok", "change_id": c.id}


class SettingsForm(BaseModel):
    late_after: clock_time


@app.put("/api/settings", dependencies=[Depends(require_admin)])
def save_settings(f: SettingsForm):
    value = f.late_after.strftime("%H:%M")
    with change(f"Changed the usual late time to {value}") as c:
        if not c.update("settings", "key = %s", ("late_after",), {"value": value}):
            c.insert("settings", {"key": "late_after", "value": value})
    return {"status": "ok", "change_id": c.id}


class AttendanceForm(BaseModel):
    day: date
    tap_time: clock_time                  # local time in APP_TIMEZONE
    class_id: Optional[int] = None        # None = general attendance
    status: Optional[str] = Field(default=None, pattern="^(on_time|late|sick|excused)$")  # None = from the time

    def values(self, cur):
        """The database columns. Uses the same late rule as a real tap."""
        when = datetime.combine(self.day, self.tap_time.replace(tzinfo=None))
        cur.execute("SELECT (now() AT TIME ZONE %(tz)s)::date AS today, %(when)s AT TIME ZONE %(tz)s AS at",
                    {"tz": APP_TIMEZONE, "when": when})
        r = cur.fetchone()
        if self.day > r["today"]:
            raise HTTPException(400, "The date cannot be in the future")
        if self.class_id:
            late_from = class_late_from(get_class(cur, self.class_id, self.day))
        else:
            late_from = datetime.combine(self.day, late_after(cur))
        return {"tapped_at": r["at"], "attendance_date": self.day, "class_id": self.class_id,
                "status": self.status or ("late" if when > late_from else "on_time")}


def get_class(cur, class_id, day):
    cur.execute("SELECT * FROM classes WHERE id = %s", (class_id,))
    c = cur.fetchone()
    if not c:
        raise HTTPException(404, "Class not found")
    if c["class_date"] != day:
        raise HTTPException(400, "That class is on a different date")
    return c


def student_name(cur, student_id):
    cur.execute("SELECT name FROM students WHERE id = %s", (student_id,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Student not found")
    return row["name"]


class NewAttendance(AttendanceForm):
    student_id: int


DUPLICATE_RECORD = "That student already has a record for this class or day"


@app.post("/api/attendance", dependencies=[Depends(require_admin)])
def add_attendance(a: NewAttendance):
    with change(unique=DUPLICATE_RECORD) as c:
        c.summary = f"Added attendance for {student_name(c.cur, a.student_id)}"
        row = c.insert("attendance", {"student_id": a.student_id, "device": "manual", **a.values(c.cur)})
    return {"status": row["status"], "id": row["id"], "change_id": c.id}


@app.put("/api/attendance/{att_id}", dependencies=[Depends(require_admin)])
def edit_attendance(att_id: int, a: AttendanceForm):
    with change(unique=DUPLICATE_RECORD) as c:
        old = c.update("attendance", "id = %s", (att_id,), a.values(c.cur))
        if not old:
            raise HTTPException(404, "Record not found")
        c.summary = f"Edited attendance of {student_name(c.cur, old['student_id'])}"
    return {"status": "ok", "change_id": c.id}


@app.delete("/api/attendance/{att_id}", dependencies=[Depends(require_admin)])
def delete_attendance(att_id: int):
    with change() as c:
        rows = c.delete("attendance", "id = %s", (att_id,))
        if not rows:
            raise HTTPException(404, "Record not found")
        c.summary = f"Deleted attendance of {student_name(c.cur, rows[0]['student_id'])}"
    return {"status": "ok", "change_id": c.id}


class Absence(BaseModel):
    student_id: int
    day: date
    class_id: Optional[int] = None
    status: str = Field(pattern="^(absent|sick|excused)$")


@app.put("/api/absence", dependencies=[Depends(require_admin)])
def mark_absence(a: Absence):
    """Gives a missing student a reason. 'absent' removes the reason again."""
    where = "student_id = %s AND attendance_date = %s AND class_id IS NOT DISTINCT FROM %s"
    key = (a.student_id, a.day, a.class_id)
    with change(unique=DUPLICATE_RECORD) as c:
        c.summary = f"Marked {student_name(c.cur, a.student_id)} as {a.status}"
        c.cur.execute("SELECT status FROM attendance WHERE " + where, key)
        row = c.cur.fetchone()
        if row and row["status"] in ("on_time", "late"):
            raise HTTPException(409, "That student is already present")
        if a.status == "absent":
            c.delete("attendance", where, key)
        elif row:
            c.update("attendance", where, key, {"status": a.status})
        else:
            form = AttendanceForm(day=a.day, tap_time=clock_time(0, 0), class_id=a.class_id, status=a.status)
            c.insert("attendance", {"student_id": a.student_id, "device": "manual", **form.values(c.cur)})
    return {"status": "ok", "change_id": c.id}


@app.delete("/api/unknown/{uid}", dependencies=[Depends(require_admin)])
def dismiss_unknown(uid: str):
    with change(f"Dismissed unknown card {uid.upper()}") as c:
        c.delete("unknown", "upper(uid) = upper(%s)", (uid,))
    return {"status": "ok", "change_id": c.id}


# ----------------------------------------------------------- undo and backup
@app.get("/api/changes", dependencies=[Depends(require_admin)])
def changes():
    return query("SELECT id, at, summary, undone_at FROM changes ORDER BY id DESC LIMIT 100")


@app.post("/api/changes/{change_id}/undo", dependencies=[Depends(require_admin)])
def undo_change(change_id: int):
    try:
        with cursor() as cur:
            cur.execute("SELECT * FROM changes WHERE id = %s FOR UPDATE", (change_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "Change not found")
            if row["undone_at"]:
                raise HTTPException(409, "Already undone")
            undo_steps(cur, row["steps"])
            cur.execute("UPDATE changes SET undone_at = now() WHERE id = %s", (change_id,))
    except (psycopg2.errors.UniqueViolation, psycopg2.errors.ForeignKeyViolation):
        raise HTTPException(409, "Newer data depends on this, so it cannot be undone")
    return {"status": "ok", "summary": row["summary"]}


@app.get("/api/backup", dependencies=[Depends(require_admin)])
def backup():
    """All data in one file, for /api/restore."""
    with cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")      # all tables from one moment
        tables = {}
        for t, key in KEYS.items():
            cur.execute(pgsql.SQL("SELECT to_jsonb(t) AS r FROM {} t ORDER BY {}")
                        .format(pgsql.Identifier(t), pgsql.Identifier(key)))
            tables[t] = [r["r"] for r in cur.fetchall()]
    return {"created_at": utc_iso(), "tables": tables}


@app.post("/api/restore", dependencies=[Depends(require_admin)])
def restore_backup(data: dict):
    """Replaces all data with a backup, all or nothing."""
    try:
        tables = check_backup(data)
        with cursor() as cur:
            restore(cur, tables)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except (psycopg2.DataError, psycopg2.IntegrityError):
        raise HTTPException(400, "The backup file is damaged. Nothing was changed.")
    ENROL.clear()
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
