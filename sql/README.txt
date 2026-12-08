Database setup
--------------
You normally do NOT need to do this by hand: start.bat (or "python setup_db.py" inside server/)
creates the database and tables automatically. Add --seed to load the fake data.

Manual way (pgAdmin), if you prefer:
1. Create a database named AttendanceRFID.
2. Query Tool -> run Schema.sql (safe to run again, it only creates missing tables).
3. Optional: run FakeDataForAttendanceRFID.sql ONCE for demo students.
4. Query.sql has handy test queries.

Tables: students, cards (a student may own several cards), attendance (one row per student per day),
unknown (taps of cards that are not registered).
