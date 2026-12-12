/*
  RFID Attendance - ESP32 + MFRC522 + I2C LCD + low-level-trigger buzzer

  Wiring (labels printed on the ESP32 board):
    RC522   SDA=D5  SCK=D18  MOSI=D23  MISO=D19  RST=D4  3.3V  GND   (NOT 5V!)
    LCD     SDA=D21 SCL=D22  VCC=5V(VIN)  GND
    Buzzer  I/O=D27  VCC=3V3  GND

  Settings (Wi-Fi, server address, API key) live in config.h.

  The server decides everything (who the card belongs to, late or on time,
  duplicate taps). The server's clock is used, so this sketch does not need
  internet or NTP. It only needs to reach the PC running server/run.py.
*/

#include <SPI.h>
#include <MFRC522.h>
#include <Wire.h>
#include <LiquidCrystal_I2C.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>   // ArduinoJson v7 (Library Manager)
#include "config.h"
#include <WiFiClientSecure.h>

// Works with both a laptop server (http://...) and a cloud server (https://...).
// setInsecure() skips the certificate check: fine for a class demo.
WiFiClient& netClient() {
  static WiFiClient plainClient;
  static WiFiClientSecure secureClient;
  if (String(SERVER_URL).startsWith("https://")) {
    secureClient.setInsecure();
    return secureClient;
  }
  return plainClient;
}

// true = only show the card UID, never contact the server (to test the hardware)
#define OFFLINE_TEST_MODE false

#define SS_PIN     5
#define RST_PIN    4
#define BUZZER_PIN 27
#define SDA_PIN    21
#define SCL_PIN    22

const unsigned long WIFI_TIMEOUT_MS      = 15000;
const unsigned long MESSAGE_SHOW_MS      = 1800;
const unsigned long HEARTBEAT_EVERY_MS   = 20000;
const unsigned long HEARTBEAT_BACKOFF_MS = 60000;

MFRC522 rfid(SS_PIN, RST_PIN);
LiquidCrystal_I2C* lcd = nullptr;   // created in setup() once the LCD address is found

enum Result { RES_OK, RES_DUPLICATE, RES_UNKNOWN, RES_DISABLED, RES_ENROLLED, RES_ERROR };

bool showingMessage = false;
unsigned long messageShownAt = 0;
bool idleShowsWifiOk = true;

// ---------------------------------------------------------------- LCD
// Finds the LCD on its own (0x27 or 0x3F), so no editing is needed.
uint8_t findLcdAddress() {
  const uint8_t candidates[] = {0x27, 0x3F, 0x26, 0x20};
  for (uint8_t a : candidates) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) return a;
  }
  return 0x27;
}

void showMessage(const String& l1, const String& l2) {
  lcd->clear();
  lcd->setCursor(0, 0);
  lcd->print(l1.substring(0, 16));
  lcd->setCursor(0, 1);
  lcd->print(l2.substring(0, 16));
}

void showIdle() {
  idleShowsWifiOk = OFFLINE_TEST_MODE || (WiFi.status() == WL_CONNECTED);
  showMessage("RFID Attendance", idleShowsWifiOk ? "Scan your card" : "No Wi-Fi!");
  showingMessage = false;
}

void showTimed(const String& l1, const String& l2) {
  showMessage(l1, l2);
  messageShownAt = millis();
  showingMessage = true;
}

// ------------------------------------------------------------- buzzer
// ACTIVE buzzer with LOW-level trigger: LOW = sound, HIGH = silent.
// tone() does not work on it, so the patterns differ by length, not pitch.
void buzz(int onMs, int offMs, int times) {
  for (int i = 0; i < times; i++) {
    digitalWrite(BUZZER_PIN, LOW);
    delay(onMs);
    digitalWrite(BUZZER_PIN, HIGH);
    delay(offMs);
  }
}
void beepSuccess()   { buzz(300, 80, 1); }    // 1 long-ish
void beepDuplicate() { buzz(200, 120, 2); }   // 2 medium
void beepUnknown()   { buzz(900, 80, 1); }    // 1 very long
void beepEnrolled()  { buzz(350, 120, 2); }   // 2 long
void beepError()     { buzz(120, 100, 3); }   // 3 fast

// --------------------------------------------------------------- Wi-Fi
bool connectWiFi() {
  showMessage("Connecting Wi-Fi", WIFI_SSID);
  Serial.print("Connecting to Wi-Fi");
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);          // sleep mode makes the connection flaky
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);

  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < WIFI_TIMEOUT_MS) {
    delay(500);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("Wi-Fi connected, my IP: ");
    Serial.println(WiFi.localIP());
    return true;
  }
  Serial.println("Wi-Fi FAILED (wrong name/password, or the network is 5 GHz)");
  return false;
}

void keepWiFiAlive() {
  static unsigned long lastTry = 0;
  if (WiFi.status() != WL_CONNECTED && millis() - lastTry > 10000) {
    lastTry = millis();
    Serial.println("Wi-Fi lost, reconnecting...");
    WiFi.reconnect();
  }
  if (!showingMessage && idleShowsWifiOk != (WiFi.status() == WL_CONNECTED)) showIdle();
}

// -------------------------------------------------------------- server
// Describes an HTTP code in two LCD lines, so problems can be diagnosed
// from the LCD alone, without a laptop and Serial Monitor.
void describeHttpError(int code, String& l1, String& l2) {
  if (WiFi.status() != WL_CONNECTED) { l1 = "No Wi-Fi";        l2 = "Check router";     }
  else if (code < 0)                 { l1 = "Can't reach PC";  l2 = "Check IP/firewall"; }
  else if (code == 401)              { l1 = "Wrong API key";   l2 = "See config.h";     }
  else if (code == 503)              { l1 = "Database down";   l2 = "Start PostgreSQL"; }
  else                               { l1 = "Server error";    l2 = "HTTP " + String(code); }
}

// Called once at boot: tells the user if the server can be reached.
bool pingServer(String& l1, String& l2) {
  WiFiClient& client = netClient();
  HTTPClient http;
  http.setConnectTimeout(8000);
  http.setTimeout(8000);
  String url = String(SERVER_URL) + "/api/health";
  int code = -1;
  if (http.begin(client, url)) {
    code = http.GET();
    http.end();
  }
  Serial.printf("Server check %s -> %d (%s)\n", url.c_str(), code,
                code < 0 ? HTTPClient::errorToString(code).c_str() : "ok");
  if (code == 200) return true;
  describeHttpError(code, l1, l2);
  return false;
}

// Tells the dashboard "this reader is online".
void maybeHeartbeat() {
  static unsigned long nextAt = 5000;
  if (millis() < nextAt || WiFi.status() != WL_CONNECTED) return;

  WiFiClient& client = netClient();
  HTTPClient http;
  http.setConnectTimeout(5000);
  http.setTimeout(5000);
  int code = -1;
  if (http.begin(client, String(SERVER_URL) + "/api/heartbeat")) {
    http.addHeader("Content-Type", "application/json");
    http.addHeader("X-API-Key", API_KEY);
    JsonDocument doc;
    doc["device"] = DEVICE_ID;
    doc["ip"]     = WiFi.localIP().toString();
    doc["rssi"]   = WiFi.RSSI();
    String body;
    serializeJson(doc, body);
    code = http.POST(body);
    http.end();
  }
  nextAt = millis() + (code == 200 ? HEARTBEAT_EVERY_MS : HEARTBEAT_BACKOFF_MS);
}

Result sendTap(const String& uid, String& name, bool& late, String& e1, String& e2) {
  late = false;
  int code = -1;
  String payload;

  for (int attempt = 0; attempt < 2; attempt++) {     // one retry on network trouble
    if (WiFi.status() != WL_CONNECTED) break;
    WiFiClient& client = netClient();
    HTTPClient http;
    http.setConnectTimeout(8000);
    http.setTimeout(8000);
    http.setReuse(false);
    if (!http.begin(client, String(SERVER_URL) + "/api/tap")) break;

    http.addHeader("Content-Type", "application/json");
    http.addHeader("X-API-Key", API_KEY);
    JsonDocument req;
    req["uid"]    = uid;
    req["device"] = DEVICE_ID;
    String body;
    serializeJson(req, body);

    code = http.POST(body);
    if (code == 200) payload = http.getString();
    else Serial.printf("HTTP error: %d (%s)\n", code, HTTPClient::errorToString(code).c_str());
    http.end();
    if (code >= 0) break;          // got an answer (even an error one): do not retry
    delay(300);
  }

  if (code != 200) { describeHttpError(code, e1, e2); return RES_ERROR; }

  JsonDocument res;
  if (deserializeJson(res, payload)) { e1 = "Bad reply"; e2 = "From server"; return RES_ERROR; }

  name = res["name"] | "";
  late = res["late"] | false;
  String status = res["status"] | "";
  if (status == "ok")        return RES_OK;
  if (status == "duplicate") return RES_DUPLICATE;
  if (status == "unknown")   return RES_UNKNOWN;
  if (status == "disabled")  return RES_DISABLED;
  if (status == "enrolled")  return RES_ENROLLED;
  e1 = "Bad reply"; e2 = status;
  return RES_ERROR;
}

// --------------------------------------------------------------- setup
void setup() {
  Serial.begin(115200);

  pinMode(BUZZER_PIN, OUTPUT);
  digitalWrite(BUZZER_PIN, HIGH);          // silent (low-level trigger)

  Wire.begin(SDA_PIN, SCL_PIN);
  uint8_t addr = findLcdAddress();
  Serial.printf("LCD address: 0x%02X\n", addr);
  lcd = new LiquidCrystal_I2C(addr, 16, 2);
  lcd->init();
  lcd->backlight();
  showMessage("RFID Attendance", "Starting...");

  SPI.begin(18, 19, 23, SS_PIN);
  rfid.PCD_Init();
  byte v = rfid.PCD_ReadRegister(MFRC522::VersionReg);
  Serial.printf("RC522 version register: 0x%02X\n", v);
  if (v == 0x00 || v == 0xFF) {
    Serial.println("RC522 NOT FOUND. Check the 7 wires and the 3.3V power.");
    showMessage("RC522 not found", "Check wiring");
    beepError();
    delay(2500);
  }

#if OFFLINE_TEST_MODE
  showMessage("TEST MODE", "No server used");
  delay(1500);
#else
  if (connectWiFi()) {
    showMessage("Wi-Fi connected", WiFi.localIP().toString());
    delay(1500);
    String l1, l2;
    if (pingServer(l1, l2)) {
      showMessage("Server: OK", "Ready!");
      delay(1000);
    } else {
      showMessage(l1, l2);
      beepError();
      delay(3000);
    }
  } else {
    showMessage("Wi-Fi failed", "Check config.h");
    beepError();
    delay(2500);
  }
#endif

  showIdle();
  Serial.println("RFID Attendance ready");
}

// ---------------------------------------------------------------- loop
void loop() {
#if !OFFLINE_TEST_MODE
  keepWiFiAlive();
#endif

  if (showingMessage && millis() - messageShownAt > MESSAGE_SHOW_MS) showIdle();

  if (!rfid.PICC_IsNewCardPresent()) {
#if !OFFLINE_TEST_MODE
    if (!showingMessage) maybeHeartbeat();
#endif
    return;
  }
  if (!rfid.PICC_ReadCardSerial()) return;

  String uid = "";
  for (byte i = 0; i < rfid.uid.size; i++) {
    if (rfid.uid.uidByte[i] < 0x10) uid += "0";
    uid += String(rfid.uid.uidByte[i], HEX);
  }
  uid.toUpperCase();
  Serial.println("Card UID: " + uid);

#if OFFLINE_TEST_MODE
  showTimed("Card UID:", uid);
  beepSuccess();
#else
  showMessage("Checking...", uid);

  String name, e1, e2;
  bool late = false;
  Result result = sendTap(uid, name, late, e1, e2);

  switch (result) {
    case RES_OK:
      showTimed(name, late ? "Present - Late" : "Attendance OK");
      beepSuccess();
      Serial.println(name + ": PRESENT" + (late ? " (late)" : ""));
      break;
    case RES_DUPLICATE:
      showTimed(name, "Already Recorded");
      beepDuplicate();
      Serial.println(name + ": already recorded today");
      break;
    case RES_UNKNOWN:
      showTimed("Unknown Card", uid);       // the UID is shown so it can be registered
      beepUnknown();
      Serial.println("UNKNOWN CARD: " + uid);
      break;
    case RES_DISABLED:
      showTimed(name, "Card Disabled");
      beepUnknown();
      Serial.println(name + ": card is disabled");
      break;
    case RES_ENROLLED:
      showTimed(name, "Card Registered");
      beepEnrolled();
      Serial.println("Card " + uid + " registered to " + name);
      break;
    case RES_ERROR:
      showTimed(e1, e2);
      beepError();
      Serial.println("ERROR: " + e1 + " / " + e2);
      break;
  }
#endif

  rfid.PICC_HaltA();
  rfid.PCD_StopCrypto1();
}
