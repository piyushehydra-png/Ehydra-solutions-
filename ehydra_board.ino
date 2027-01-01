#include <ESP8266WiFi.h>
#include <ESP8266WebServer.h>
#include <ESP8266HTTPUpdateServer.h>

const char* HOTSPOT = "Ehydra-Board";
const char* HOTSPOT_PASS = "ehydra1234";   // badlein
const char* UPDATE_PASS = "admin1234";     // badlein, user: admin

ESP8266WebServer server(80);
ESP8266HTTPUpdateServer updater;

void page() {
  server.send(200, "text/html",
    "<meta name=viewport content='width=device-width'><h2>Ehydra Board</h2>"
    "<p><a href=/on>LED ON</a> | <a href=/off>LED OFF</a></p>"
    "<p><a href=/update>Upload new code</a></p>");
}

void setup() {
  pinMode(LED_BUILTIN, OUTPUT);
  digitalWrite(LED_BUILTIN, HIGH);  // LED band
  WiFi.mode(WIFI_AP);
  WiFi.softAP(HOTSPOT, HOTSPOT_PASS);
  server.on("/", page);
  server.on("/on", []() { digitalWrite(LED_BUILTIN, LOW); page(); });
  server.on("/off", []() { digitalWrite(LED_BUILTIN, HIGH); page(); });
  updater.setup(&server, "/update", "admin", UPDATE_PASS);
  server.begin();
}

void loop() {
  server.handleClient();
}
