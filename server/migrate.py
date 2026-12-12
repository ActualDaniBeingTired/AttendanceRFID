"""Brings an existing database up to date. Safe to run many times, deletes no data.

Used by main.py when the server connects (so Render upgrades the database by
itself) and by setup_db.py.
"""

MIGRATION = """
SELECT pg_advisory_xact_lock(727001);   -- two servers starting together wait for each other

CREATE TABLE IF NOT EXISTS classes (
  id            INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name          TEXT NOT NULL,
  class_date    DATE NOT NULL,
  start_time    TIME NOT NULL,
  end_time      TIME NOT NULL,
  late_minutes  INT NOT NULL DEFAULT 15,
  CHECK (end_time > start_time)
);

CREATE TABLE IF NOT EXISTS settings (
  key    TEXT PRIMARY KEY,
  value  TEXT NOT NULL
);

-- every edit made from the dashboard, with the old and new rows, so it can be undone
CREATE TABLE IF NOT EXISTS changes (
  id         INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  summary    TEXT NOT NULL,
  steps      JSONB NOT NULL,
  undone_at  TIMESTAMPTZ
);

-- NULL means "was always here"; new students get the day they were added, so
-- they are not counted absent for days before that
ALTER TABLE students ADD COLUMN IF NOT EXISTS added_on DATE;

-- NULL class_id means general attendance (no class was running)
ALTER TABLE attendance ADD COLUMN IF NOT EXISTS class_id INT REFERENCES classes(id);
ALTER TABLE attendance DROP CONSTRAINT IF EXISTS attendance_status_check;
ALTER TABLE attendance ADD CONSTRAINT attendance_status_check
  CHECK (status IN ('on_time', 'late', 'sick', 'excused'));

-- one record per student per day becomes one per student per class
CREATE UNIQUE INDEX IF NOT EXISTS uq_attendance_session
  ON attendance (student_id, attendance_date, (COALESCE(class_id, 0)));
ALTER TABLE attendance DROP CONSTRAINT IF EXISTS attendance_student_id_attendance_date_key;

CREATE INDEX IF NOT EXISTS idx_attendance_date ON attendance (attendance_date);
CREATE INDEX IF NOT EXISTS idx_unknown_tapped  ON unknown (tapped_at);
CREATE INDEX IF NOT EXISTS idx_classes_date    ON classes (class_date);
"""


def migrate(cur):
    cur.execute(MIGRATION)
