require('dotenv').config();
const express = require('express');
const { Pool } = require('pg');

const app = express();
app.use(express.json());

const pool = new Pool({ connectionString: process.env.DATABASE_URL });
const API_KEY = process.env.API_KEY;
const LATE_AFTER = process.env.LATE_AFTER || '07:30'; // after this time = 'late'
const TZ = 'Asia/Jakarta';

function auth(req, res, next) {
  if (req.get('X-API-Key') !== API_KEY) return res.status(401).json({ status: 'error' });
  next();
}

// ESP32 calls this on every card tap.
// Reply: {"status":"ok|duplicate|unknown","name":"..."}
app.post('/api/tap', auth, async (req, res) => {
  const uid = String(req.body.uid || '').trim().toUpperCase();
  const device = String(req.body.device || 'unknown');
  if (!/^[0-9A-F]{4,20}$/.test(uid)) return res.status(400).json({ status: 'error' });

  try {
    const card = await pool.query(
      `SELECT s.id, s.name
         FROM cards c JOIN students s ON s.id = c.student_id
        WHERE c.uid = $1 AND c.active`,
      [uid]
    );

    if (card.rowCount === 0) {
      await pool.query('INSERT INTO unknown (uid, device) VALUES ($1, $2)', [uid, device]);
      console.log(`UNKNOWN card ${uid} @ ${device}`);
      return res.json({ status: 'unknown', name: '' });
    }

    const { id, name } = card.rows[0];

    // UNIQUE (student_id, attendance_date) in Schema.sql makes a second tap
    // on the same day insert nothing -> "duplicate".
    const ins = await pool.query(
      `INSERT INTO attendance (student_id, device, attendance_date, status)
       VALUES ($1, $2,
               (now() AT TIME ZONE $3::text)::date,
               CASE WHEN (now() AT TIME ZONE $3::text)::time > $4::time
                    THEN 'late' ELSE 'on_time' END)
       ON CONFLICT (student_id, attendance_date) DO NOTHING
       RETURNING status`,
      [id, device, TZ, LATE_AFTER]
    );

    const status = ins.rowCount ? 'ok' : 'duplicate';
    console.log(`${name}: ${status}${ins.rowCount ? ' (' + ins.rows[0].status + ')' : ''}`);
    res.json({ status, name });
  } catch (e) {
    console.error(e);
    res.status(500).json({ status: 'error' });
  }
});

app.get('/health', (req, res) => res.send('ok'));

const PORT = process.env.PORT || 3000;
app.listen(PORT, '0.0.0.0', () => console.log(`Server listening on port ${PORT}`));
