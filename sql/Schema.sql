CREATE TABLE IF NOT EXISTS students (
  id          INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name        TEXT NOT NULL,
  student_no  TEXT UNIQUE
);

CREATE TABLE IF NOT EXISTS cards (
  uid         TEXT PRIMARY KEY,                       
  student_id  INT NOT NULL REFERENCES students(id),
  active      BOOLEAN NOT NULL DEFAULT TRUE           
);

CREATE TABLE IF NOT EXISTS attendance (
  id               INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  student_id       INT NOT NULL REFERENCES students(id),
  device           TEXT NOT NULL,
  tapped_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  attendance_date  DATE NOT NULL,                     
  status           TEXT NOT NULL CHECK (status IN ('on_time', 'late')),
  UNIQUE (student_id, attendance_date)                
);

CREATE TABLE IF NOT EXISTS unknown (
  id         INT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  uid        TEXT NOT NULL,
  device     TEXT,
  tapped_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_attendance_date ON attendance (attendance_date);
CREATE INDEX IF NOT EXISTS idx_unknown_tapped   ON unknown (tapped_at);
