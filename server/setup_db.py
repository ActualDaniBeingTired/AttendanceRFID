"""One-command database setup (replaces the manual pgAdmin steps).

  python setup_db.py           create the database + tables if they are missing
  python setup_db.py --seed    also load the fake students/attendance (only if empty)
  python setup_db.py --reset-today   delete today's attendance rows (for testing)
"""
import os
import sys
from pathlib import Path

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import make_dsn, parse_dsn
from dotenv import load_dotenv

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
cur.execute("SELECT to_regclass('public.students') IS NOT NULL")
if not cur.fetchone()[0]:
    cur.execute((SQL_DIR / "Schema.sql").read_text(encoding="utf-8"))
    print("Created tables")
else:
    # keep old databases working: make sure the new indexes exist
    cur.execute("CREATE INDEX IF NOT EXISTS idx_attendance_date ON attendance (attendance_date)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_unknown_tapped ON unknown (tapped_at)")

# 3) optional commands
if "--seed" in sys.argv:
    cur.execute("SELECT COUNT(*) FROM students")
    if cur.fetchone()[0] == 0:
        cur.execute((SQL_DIR / "FakeDataForAttendanceRFID.sql").read_text(encoding="utf-8"))
        print("Loaded fake data")
    else:
        print("Students table is not empty, fake data NOT loaded")

if "--reset-today" in sys.argv:
    cur.execute("DELETE FROM attendance WHERE attendance_date = (now() AT TIME ZONE %s)::date", (TZ,))
    print(f"Deleted {cur.rowcount} attendance row(s) for today")

cur.execute("""SELECT (SELECT COUNT(*) FROM students), (SELECT COUNT(*) FROM cards),
                      (SELECT COUNT(*) FROM attendance), (SELECT COUNT(*) FROM unknown)""")
st, ca, at, un = cur.fetchone()
print(f"Database '{dbname}' ready: {st} students, {ca} cards, {at} attendance rows, {un} unknown scans")
conn.close()
