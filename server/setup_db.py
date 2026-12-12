"""One-command database setup (replaces the manual pgAdmin steps).

  python setup_db.py           create the database + tables if they are missing
  python setup_db.py --seed    also load the fake students/attendance (only if empty)
  python setup_db.py --demo    add example history: students without any attendance get
                               some, and a few absences become sick or excused
  python setup_db.py --reset-today   delete today's attendance rows (for testing)
  python setup_db.py --restore FILE  replace ALL data with a backup from the dashboard
"""
import json
import os
import sys
from pathlib import Path

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import make_dsn, parse_dsn
from dotenv import load_dotenv

from migrate import migrate

BASE = Path(__file__).resolve().parent
SQL_DIR = BASE.parent / "sql"
load_dotenv(BASE / ".env")
URL = os.getenv("DATABASE_URL", "")
TZ = os.getenv("APP_TIMEZONE", "Asia/Jakarta")


def fail(msg):
    print("\nERROR:", msg)
    sys.exit(1)


if not URL:
    fail("DATABASE_URL is empty in server/.env")

params = parse_dsn(URL)
dbname = params.get("dbname", "AttendanceRFID")

# 1) create the database if it does not exist
try:
    conn = psycopg2.connect(URL, connect_timeout=5)
except psycopg2.OperationalError as e:
    text = str(e)
    if "does not exist" in text and dbname in text:
        try:
            admin = psycopg2.connect(make_dsn(URL, dbname="postgres"), connect_timeout=5)
            admin.autocommit = True
            admin.cursor().execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))
            admin.close()
            print(f"Created database '{dbname}'")
            conn = psycopg2.connect(URL, connect_timeout=5)
        except Exception as e2:
            fail(f"Could not create database '{dbname}': {e2}")
    elif "password authentication failed" in text:
        fail("Wrong PostgreSQL password. Fix DATABASE_URL in server/.env")
    else:
        fail(f"Cannot connect to PostgreSQL. Is it running? Details: {text.strip()}")

conn.autocommit = True
cur = conn.cursor()

# 2) tables
cur.execute("SELECT to_regclass('students') IS NOT NULL")
if not cur.fetchone()[0]:
    cur.execute((SQL_DIR / "Schema.sql").read_text(encoding="utf-8"))
    print("Created tables")
migrate(cur)          # adds whatever an older database is missing

# 3) optional commands
if "--seed" in sys.argv:
    cur.execute("SELECT COUNT(*) FROM students")
    if cur.fetchone()[0] == 0:
        cur.execute((SQL_DIR / "FakeDataForAttendanceRFID.sql").read_text(encoding="utf-8"))
        print("Loaded fake data")
    else:
        print("Students table is not empty, fake data NOT loaded")

if "--demo" in sys.argv:
    # "days" are past days on which somebody tapped. md5 gives each student and day a
    # fixed "random" number from 0 to 99, so running this twice does not add more.
    PICK = """
        WITH days AS (SELECT DISTINCT attendance_date AS day FROM attendance
                       WHERE class_id IS NULL AND attendance_date < (now() AT TIME ZONE %(tz)s)::date
                         AND attendance_date > (now() AT TIME ZONE %(tz)s)::date - 30),
             pick AS (SELECT s.id, s.added_on, d.day,
                             ('x' || substr(md5(s.id || ' ' || d.day), 1, 6))::bit(24)::int %% 100 AS r
                        FROM students s CROSS JOIN days d)
        INSERT INTO attendance (student_id, device, tapped_at, attendance_date, status) """
    # they get absences too, as if they had been here from the start
    cur.execute("""UPDATE students s SET added_on = NULL
                    WHERE NOT EXISTS (SELECT 1 FROM attendance a WHERE a.student_id = s.id)""")
    cur.execute(PICK + """
        SELECT id, 'demo', (day + CASE WHEN r < 15 THEN TIME '07:35' ELSE TIME '07:00' END
                                + make_interval(mins => r %% 25)) AT TIME ZONE %(tz)s,
               day, CASE WHEN r < 15 THEN 'late' ELSE 'on_time' END
          FROM pick WHERE r < 88 AND NOT EXISTS (SELECT 1 FROM attendance a WHERE a.student_id = pick.id)
        ON CONFLICT DO NOTHING""", {"tz": TZ})
    print(f"Demo: added {cur.rowcount} attendance rows for students without history")
    cur.execute(PICK + """
        SELECT id, 'demo', day::timestamp AT TIME ZONE %(tz)s, day,
               CASE WHEN r %% 2 = 0 THEN 'sick' ELSE 'excused' END
          FROM pick WHERE r %% 3 = 0 AND (added_on IS NULL OR added_on <= day)
        ON CONFLICT DO NOTHING""", {"tz": TZ})
    print(f"Demo: marked {cur.rowcount} absences as sick or excused")

if "--restore" in sys.argv:
    path = Path(sys.argv[sys.argv.index("--restore") + 1])
    tables = json.loads(path.read_text(encoding="utf-8"))["tables"]
    print("This REPLACES all data in the database with", path.name)
    print("The backup holds", ", ".join(f"{len(rows)} {t}" for t, rows in tables.items()))
    if input("Type RESTORE to continue: ").strip() != "RESTORE":
        fail("Cancelled, nothing was changed")
    conn.autocommit = False             # all or nothing
    cur.execute("TRUNCATE students, classes, cards, attendance, unknown, settings, changes RESTART IDENTITY")
    for t in ("students", "classes", "cards", "attendance", "unknown", "settings"):
        cur.execute(sql.SQL("""INSERT INTO {t} OVERRIDING SYSTEM VALUE
                               SELECT * FROM jsonb_populate_recordset((SELECT r FROM {t} r LIMIT 0), %s::jsonb)""")
                    .format(t=sql.Identifier(t)), (json.dumps(tables[t]),))
        if t not in ("cards", "settings"):      # continue numbering after the restored ids
            cur.execute(sql.SQL("""SELECT setval(pg_get_serial_sequence(%s, 'id'), COALESCE(MAX(id), 0) + 1, false)
                                     FROM {}""").format(sql.Identifier(t)), (t,))
    conn.commit()
    conn.autocommit = True
    print("Backup restored")

if "--reset-today" in sys.argv:
    cur.execute("DELETE FROM attendance WHERE attendance_date = (now() AT TIME ZONE %s)::date", (TZ,))
    print(f"Deleted {cur.rowcount} attendance row(s) for today")

cur.execute("""SELECT (SELECT COUNT(*) FROM students), (SELECT COUNT(*) FROM cards),
                      (SELECT COUNT(*) FROM attendance), (SELECT COUNT(*) FROM unknown)""")
st, ca, at, un = cur.fetchone()
print(f"Database '{dbname}' ready: {st} students, {ca} cards, {at} attendance rows, {un} unknown scans")
conn.close()
