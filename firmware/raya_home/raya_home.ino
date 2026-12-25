/*
  Raya home control for an ESP32 and a relay board.

  Libraries (Arduino IDE > Library Manager):
    "WebSockets" by Markus Sattler, "ArduinoJson" by Benoit Blanchon (version 7)
  Board: "ESP32 Dev Module" (esp32 by Espressif Systems, version 3 or later)

  Make secrets.h first:   python tools/home_board_setup.py
  then type your Wi-Fi name and password into it. Git ignores that file.

  The board calls out to Raya and stays connected. Nothing connects in to it.
*/
#include <WiFi.h>
#include <ESPmDNS.h>
#include <WebSocketsClient.h>
#include <ArduinoJson.h>
#include <mbedtls/md.h>
#include <driver/gpio.h>
#include "secrets.h"
#if RAYA_TLS
#include "roots.h"
#endif

// Most relay boards switch ON when the pin goes LOW. If yours is reversed, set this to false.
const bool RELAY_ON_IS_LOW = true;

struct Device { const char *id; uint8_t pin; bool on; };
// These pins are safe at start-up. 21 and 22 are left free for an OLED or a sensor.
Device devices[] = {
  {"fan",     32, false},
  {"light1",  16, false}, {"light2",  17, false}, {"light3",  18, false},
  {"switch1", 19, false}, {"switch2", 23, false}, {"switch3", 25, false},
  {"charge1", 26, false}, {"charge2", 27, false},
};

WebSocketsClient ws;
String nonce;
bool joined = false, started = false;
uint32_t lastWifiTry = 0, lastLookup = 0, lastPing = 0;

String randomHex(size_t bytes) {
  String s;
  char b[9];
  for (size_t i = 0; i < bytes; i += 4) { snprintf(b, sizeof b, "%08lx", (unsigned long)esp_random()); s += b; }
  return s;
}

String hmacHex(const String &text) {
  uint8_t out[32];
  mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256),
                  (const uint8_t *)RAYA_SECRET, strlen(RAYA_SECRET),
                  (const uint8_t *)text.c_str(), text.length(), out);
  String s;
  char b[3];
  for (uint8_t v : out) { snprintf(b, sizeof b, "%02x", v); s += b; }
  return s;
}

bool same(const String &a, const String &b) {          // takes equally long whether or not they match
  if (a.length() != b.length()) return false;
  uint8_t d = 0;
  for (size_t i = 0; i < a.length(); i++) d |= a[i] ^ b[i];
  return d == 0;
}

void apply(Device &d, bool on) {
  d.on = on;
  digitalWrite(d.pin, on == RELAY_ON_IS_LOW ? LOW : HIGH);
}

void sendJson(JsonDocument &doc) {
  String s;
  serializeJson(doc, s);
  ws.sendTXT(s);
}

void sendState() {
  JsonDocument doc;
  doc["t"] = "state";
  JsonObject s = doc["s"].to<JsonObject>();
  for (Device &d : devices) s[d.id] = d.on ? 1 : 0;
  sendJson(doc);
}

void onMessage(const char *text, size_t length) {
  JsonDocument m;
  if (deserializeJson(m, text, length)) return;
  String t = m["t"] | "";
  if (t == "challenge") {
    if (!same(m["h"] | "", hmacHex("hub:" + nonce))) {  // not Raya: don't answer it
      Serial.println("That isn't my Raya. Check RAYA_SECRET.");
      ws.disconnect();
      return;
    }
    JsonDocument a;
    a["t"] = "auth";
    a["h"] = hmacHex(String("board:") + (m["n"] | ""));
    sendJson(a);
    joined = true;                                      // she proved who she is; commands count from here
  } else if (t == "ok") {
    Serial.println("Connected to Raya.");
    sendState();
  } else if (t == "set" && joined) {
    JsonObject s = m["s"].as<JsonObject>();
    for (Device &d : devices)
      if (s[d.id].is<int>()) apply(d, s[d.id].as<int>() != 0);
    sendState();
  }
}

void onEvent(WStype_t type, uint8_t *payload, size_t length) {
  if (type == WStype_CONNECTED) {
    joined = false;
    nonce = randomHex(16);
    JsonDocument h;
    h["t"] = "hello";
    h["id"] = "home";
    h["n"] = nonce;
    sendJson(h);
  } else if (type == WStype_TEXT) {
    onMessage((const char *)payload, length);
  } else if (type == WStype_DISCONNECTED) {
    if (joined) Serial.println("Lost Raya. Trying again.");
    joined = false;
  }
}

bool startSocket() {
  String host = RAYA_HOST;
#if RAYA_TLS
  // The right date is needed to check the certificate. Ask once: asking again starts the wait over.
  static bool asked = false;
  if (!asked) { configTime(0, 0, "pool.ntp.org"); asked = true; }
  if (time(nullptr) < 1700000000) return false;
  ws.beginSslWithCA(host.c_str(), RAYA_PORT, "/board", RAYA_ROOTS);
  // The server's address is public, so it opens /board only to someone who knows the secret.
  ws.setExtraHeaders(("X-Raya-Board: " + hmacHex("door")).c_str());   // after begin, which resets it
#else
  if (host.endsWith(".local")) {                        // the Mac, by name on the home Wi-Fi
    IPAddress ip = MDNS.queryHost(host.substring(0, host.length() - 6), 2000);
    if (ip == IPAddress()) { Serial.println("Can't find the Mac on this Wi-Fi yet."); return false; }
    host = ip.toString();
  }
  ws.begin(host, RAYA_PORT, "/board");
#endif
  ws.onEvent(onEvent);
  ws.setReconnectInterval(3000);
  ws.enableHeartbeat(15000, 5000, 2);
  return true;
}

void setup() {
  Serial.begin(115200);
  for (Device &d : devices) {                           // off before the pin drives anything, so nothing clicks on
    // digitalWrite does nothing on a pin that isn't an output yet, so set its level directly.
    gpio_set_level((gpio_num_t)d.pin, RELAY_ON_IS_LOW ? 1 : 0);
    pinMode(d.pin, OUTPUT);
    apply(d, false);
  }
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_NAME, WIFI_PASSWORD);
  lastWifiTry = millis();
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    if (millis() - lastWifiTry > 20000) {
      lastWifiTry = millis();
      WiFi.disconnect();
      WiFi.begin(WIFI_NAME, WIFI_PASSWORD);
    }
    delay(50);
    return;
  }
  // The Mac's address can change, so look it up again after a minute without her.
  if (joined) lastLookup = millis();
  if (!started || (!joined && millis() - lastLookup > 60000)) {
    if (!started) MDNS.begin("raya-home");
    else ws.disconnect();
    started = startSocket();
    lastLookup = millis();
    if (!started) { delay(2000); return; }
  }
  ws.loop();
  if (joined && millis() - lastPing > 20000) {          // a sleeping server only notices these
    lastPing = millis();
    ws.sendTXT("ping");
  }
}
