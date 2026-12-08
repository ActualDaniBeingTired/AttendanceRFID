This project was made by Group 7 : 
- Daniel Satrio Pamungkas / 2802411600 
- Jovin Amadeus Christovel / 2802424295
- Nicolas Sebastian Tirtawan / 2802425253
- Audi Joel Rahardja / 2802425921
- Deneta Evelyn Simamora / 2802520684
as a project for an Embedded System Groupwork.

# RFID-Based Attendance System (ESP32 + Wi-Fi Dashboard)

An ESP32 reads RFID cards and sends each tap over Wi-Fi to **one server** (FastAPI + PostgreSQL).
The same server hosts the dashboard, so the reader and the web page always show the same data.

```
 RFID card -> RC522 -> ESP32 --Wi-Fi/HTTP--> server (python run.py) --> PostgreSQL
                         |                          |
                    LCD + buzzer               Dashboard in the browser
```

## Folders
| Folder | What it is |
|---|---|
| `sketch/` | ESP32 firmware. Settings are in `config.h` (private, not uploaded to Git) |
| `server/` | The single backend + dashboard (`main.py`, `static/`) |
| `sql/` | Database schema and fake data |
| `start.bat` | Windows: installs, prepares the database and starts the server |
| `allow_firewall.bat` | Windows: opens port 8000 for the ESP32 (run once, as administrator) |

## Setup (Windows)
1. Install **PostgreSQL** (remember the `postgres` password) and **Python 3.12** from python.org (tick "Add python.exe to PATH"; very old versions such as 3.7 will not work well).
2. Open `server/.env` and put your PostgreSQL password into `DATABASE_URL`.
3. Right-click `allow_firewall.bat` -> **Run as administrator** (once).
4. Double-click `start.bat`. The first run installs everything and creates the database and tables by itself
   (no pgAdmin needed). To also load the fake students use `start.bat --seed`.
5. The server prints something like:
   `ESP32 SERVER_URL: "http://10.211.138.3:8000"`. Copy that address into `sketch/config.h`.
6. In Arduino IDE open `sketch/sketch.ino`, set Board = ESP32 Dev Module, upload.
   Libraries: see `libraries.txt`.
7. Open the dashboard at `http://localhost:8000` (or the IP above from any device on the same Wi-Fi).

The PC and the ESP32 must be on the same Wi-Fi (2.4 GHz). Keep the `start.bat` window open while using the system.

## Registering real cards (no SQL, no Serial Monitor)
- Dashboard -> **Students** -> **+ Add card** next to a student -> tap the new card on the reader within 60 s.
  The LCD shows "Card Registered".
- Or scan an unregistered card, then open **Unknown Cards** -> **Assign**.
- Editing asks for `ADMIN_KEY` (from `server/.env`) once per browser tab.

## What the reader tells you
| LCD | Buzzer | Meaning |
|---|---|---|
| Name / Attendance OK | 1 short | Saved, on time |
| Name / Present - Late | 1 short | Saved, after `LATE_AFTER` |
| Name / Already Recorded | 2 medium | Already tapped today |
| Unknown Card / UID | 1 long | Card not registered (UID is shown) |
| Name / Card Disabled | 1 long | Card switched off in the dashboard |
| Name / Card Registered | 2 long | New card linked to the student |
| Can't reach PC / Check IP/firewall | 3 fast | Server not reachable |
| Wrong API key | 3 fast | `API_KEY` differs between `config.h` and `server/.env` |
| Database down | 3 fast | PostgreSQL is not running |

## Troubleshooting
| Problem | Fix |
|---|---|
| "Can't reach PC" / `HTTP error: -1` | Wrong IP in `config.h`, PC on another Wi-Fi, firewall (run `allow_firewall.bat`), or `start.bat` not running |
| Phone cannot open `http://PC_IP:8000` | Same causes. Campus Wi-Fi may block device-to-device traffic: use a phone hotspot for both |
| LCD blank | Turn the blue knob on the LCD backpack (the sketch finds the I2C address itself) |
| "RC522 not found" | Check the 7 wires; the module must use 3.3V |
| Everything is "late" | Change `LATE_AFTER` in `server/.env` and restart the server |
| Reset today's attendance for testing | Dashboard trash icon, or `python setup_db.py --reset-today` in `server/` |

Never upload `server/.env` or `sketch/config.h` to GitHub (they hold passwords). They are already in `.gitignore`.
