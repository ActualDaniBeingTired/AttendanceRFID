// Copy this file to "config.h" and fill it in. config.h is in .gitignore.
#pragma once

#define WIFI_SSID   "YOUR_WIFI_NAME"      // 2.4 GHz Wi-Fi only
#define WIFI_PASS   "YOUR_WIFI_PASSWORD"

// Address of the PC running server/run.py. When the server starts, it prints
// the exact line to paste here. No trailing slash, no /api/tap.
#define SERVER_URL  "http://192.168.1.10:8000"

// Must be identical to API_KEY in server/.env
#define API_KEY     "change-this-to-a-long-random-key"

#define DEVICE_ID   "door-1"
