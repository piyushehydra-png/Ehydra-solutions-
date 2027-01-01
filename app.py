import os, re, shutil, json, time, socket, secrets, hashlib, subprocess, urllib.request
from pathlib import Path
from flask import Flask, request, session, redirect, send_file, render_template_string, abort, Response

PASSWORD = os.environ["APP_PASSWORD"]
def my_ip():
    c = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        c.connect(("8.8.8.8", 80))
        return c.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        c.close()

SERVER = (os.environ.get("SERVER_URL") or f"http://{my_ip()}:5000").rstrip("/")
LOGS = {}
SEEN = {}  # board id -> (time, version)
FQBN = "esp8266:esp8266:nodemcuv2"
ROOT = Path(__file__).parent.resolve() / "data"
ROOT.mkdir(exist_ok=True)
DB = ROOT / "devices.json"

app = Flask(__name__)
app.secret_key = secrets.token_hex(32)
app.config.update(SESSION_COOKIE_SAMESITE="Lax", MAX_CONTENT_LENGTH=5 * 1024 * 1024)

EXAMPLE_BLINK = '''void setup() {
  pinMode(LED_BUILTIN, OUTPUT);
}

void loop() {
  digitalWrite(LED_BUILTIN, !digitalRead(LED_BUILTIN));
  delay(500);
}
'''

EXAMPLE = EXAMPLE_BLINK

ELOG = r'''#pragma once
#include <Arduino.h>
extern String eLog;
class ELogger : public Stream {
 public:
  template <class... A> void begin(A...) {}
  void setDebugOutput(bool) {}
  size_t write(uint8_t c) override { if (eLog.length() < 1500) eLog += (char)c; return ::Serial.write(c); }
  using Print::write;
  int available() override { return ::Serial.available(); }
  int read() override { return ::Serial.read(); }
  int peek() override { return ::Serial.peek(); }
  operator bool() { return true; }
};
extern ELogger ESerial;
'''

EXAMPLES = {
    "Blink LED": EXAMPLE_BLINK,
    "Serial Hello": 'void setup() {\n  Serial.begin(115200);\n}\n\nvoid loop() {\n  Serial.println("Hello Ehydra");\n  delay(1000);\n}\n',
    "Button (D2)": 'void setup() {\n  pinMode(D2, INPUT_PULLUP);\n}\n\nvoid loop() {\n  Serial.println(digitalRead(D2) ? "Released" : "Pressed");\n  delay(500);\n}\n',
    "Analog sensor (A0)": 'void setup() {\n}\n\nvoid loop() {\n  Serial.println(analogRead(A0));\n  delay(1000);\n}\n',
}

AGENT = r'''#include <Arduino.h>
#include <ESP8266HTTPClient.h>
#include "elog.h"
String eLog;
ELogger ESerial;
#include <ESP8266WiFi.h>
#include <ESP8266httpUpdate.h>
void userSetup();
void userLoop();
static unsigned long lastCheck = 0;
static void checkUpdate() {
  if (WiFi.status() != WL_CONNECTED) return;
  WiFiClient client;
  ESPhttpUpdate.update(client, OTA_URL, VERSION);
}
static void sendLog() {
  if (WiFi.status() != WL_CONNECTED || !eLog.length()) return;
  WiFiClient client;
  HTTPClient http;
  if (http.begin(client, LOG_URL)) { http.POST(eLog); http.end(); }
  eLog = "";
}
void setup() {
  Serial.begin(115200);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_NAME, WIFI_PASS);
  for (int i = 0; i < 40 && WiFi.status() != WL_CONNECTED; i++) delay(500);
  checkUpdate();
  userSetup();
}
void loop() {
  userLoop();
  static unsigned long lastLog = 0;
  if (millis() - lastLog > 2000) { lastLog = millis(); sendLog(); }
  if (millis() - lastCheck > 10000) { lastCheck = millis(); checkUpdate(); }
}
'''

def load():
    return json.loads(DB.read_text()) if DB.exists() else {}

def save(d):
    DB.write_text(json.dumps(d))

def defines(i, dev, version):
    vals = {"WIFI_NAME": dev["ssid"], "WIFI_PASS": dev["wifi"], "VERSION": version,
            "OTA_URL": f"{SERVER}/ota/{i}?key={dev['key']}",
            "LOG_URL": f"{SERVER}/log/{i}?key={dev['key']}"}
    return "".join(f"#define {k} {json.dumps(v, ensure_ascii=False)}\n" for k, v in vals.items())

def cli(*args):
    env = dict(os.environ, ARDUINO_LIBRARY_ENABLE_UNSAFE_INSTALL="true")
    try:
        r = subprocess.run(["arduino-cli", *args], capture_output=True, text=True, timeout=240, env=env)
        return r.returncode == 0, r.stdout + r.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)

def build(i, code, publish):
    dev = load()[i]
    folder = ROOT / i / "sketch"
    out = ROOT / i / "out"
    folder.mkdir(parents=True, exist_ok=True)
    version = str(time.time_ns())
    (folder / "sketch.ino").write_text(
        '#include <Arduino.h>\n#include "elog.h"\n#define Serial ESerial\n#define setup userSetup\n#define loop userLoop\n#line 1 "aapka_code"\n' + code, encoding="utf-8")
    (folder / "elog.h").write_text(ELOG)
    (folder / "agent.cpp").write_text(defines(i, dev, version) + AGENT, encoding="utf-8")
    ok, log = cli("compile", "--fqbn", FQBN, "--output-dir", str(out), str(folder))
    if ok and publish:
        shutil.copy(out / "sketch.ino.bin", ROOT / i / "fw.bin")
        d = load()
        d[i]["version"] = version
        save(d)
        log += "\nAb upar Board status dekhein. Board update lega."
    head = "✅ COMPILE SUCCESSFUL" if ok else "❌ COMPILE FAILED: neeche 'error:' wali line dekhein"
    log = head + "\n\n" + log
    return log

def ask_ai(question, code, log):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        return "AI ke liye Gemini API key chahiye. start.bat dobara chala kar key daalein."
    prompt = ("You are an IoT helper. Reply in the user's language. For errors give line, cause and fixed code. "
              "For projects give parts, wiring, libraries and code. Say when unsure.\n"
              f"Question: {question}\n\nCode:\n{code}\n\nCompiler output:\n{log[-4000:]}")
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
        json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode(),
        {"x-goog-api-key": key, "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return "".join(p.get("text", "") for p in json.load(r)["candidates"][0]["content"]["parts"])
    except Exception as e:
        return f"AI error: {e}"

PAGE = '''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Ehydra IoT Solutions</title>
<style>body{font:16px sans-serif;max-width:720px;margin:auto;padding:12px;background:#070606;color:#f3e7df}section{background:#131010;border:1px solid #4a342a;border-radius:16px;padding:14px;margin:12px 0}input,select,textarea,button{font:inherit;color:#f3e7df;background:#070606;border:1px solid #4a342a;border-radius:10px;padding:10px;margin:4px 0;max-width:100%;box-sizing:border-box}button{background:#d99c80;color:#160d08}textarea{width:100%;font:13px monospace}pre{white-space:pre-wrap;word-break:break-word}h1{text-align:center;color:#d99c80}img{display:block;margin:auto}</style>
<img src="/logo.png" width="110" alt="Ehydra"><h1>Ehydra IoT Solutions</h1>
{% if not session.ok %}<section><form method=post><input type=password name=password placeholder=Password><button>Login</button></form></section>
{% else %}
<section><h3>1. My Board</h3><div id=st>{% if not devices %}Abhi koi board nahi. Neeche jodein.{% endif %}</div>
<form method=post><input name=name placeholder="Board naam" required> <input name=ssid placeholder="WiFi naam" required> <input name=wifi type=password placeholder="WiFi password"> <button name=do value=add>Board jodein</button></form></section>
<form method=post enctype=multipart/form-data>
<section><h3>2. Code</h3><select name=device>{% for i,d in devices.items() %}<option value="{{i}}" {{'selected' if i==sel}}>{{d.name}}</option>{% endfor %}</select> <select name=example>{% for n in examples %}<option>{{n}}</option>{% endfor %}</select> <button name=do value=example>Example load karein</button> <button name=do value=first>Pehli baar wala code (USB)</button>
<textarea name=code rows=16>{{code}}</textarea><button name=do value=check>Compile check</button> <button name=do value=upload>WiFi se Upload</button><br><input name=port placeholder="COM port, jaise COM3" value="{{request.form.get('port','')}}"> <button name=do value=usb>USB wire se Upload</button></section>
<section><h3>3. Result</h3><pre>{{output or 'Compile karne par yahan result aayega.'}}</pre></section>
<section><h3>Serial Monitor (WiFi)</h3><pre id=mon style="height:180px;overflow:auto">Board ka Serial.print yahan aayega.</pre></section>
<section><h3>4. Libraries</h3><input name=lib placeholder="Library ka naam"> <button name=do value=lib>Install</button><br><input type=file name=zip accept=.zip> <button name=do value=zip>ZIP Upload</button></section>
<section><h3>5. AI helper</h3><input name=question style="width:100%" placeholder="Error ya project ki detail"><button name=do value=ai>Poochhein</button></section>
<input type=hidden name=log value="{{log}}"></form>
<script>async function poll(){const r=await fetch('/status');if(!r.ok)return;const l=await r.json();if(l.length)st.textContent=l.join(' | ')}async function serial(){const d=document.querySelector('[name=device]').value;if(!d)return;const r=await fetch('/serial/'+d);const t=await r.text();if(r.ok&&t&&t!==mon.textContent){mon.textContent=t;mon.scrollTop=mon.scrollHeight}}poll();setInterval(poll,3000);setInterval(serial,2000)</script>{% endif %}'''

@app.route("/logo.png")
def logo():
    return send_file(Path(__file__).parent.resolve() / "logo.png")

@app.route("/status")
def status():
    if not session.get("ok"):
        abort(403)
    out = []
    for i, d in load().items():
        t, v = SEEN.get(i, (0, ""))
        state = "🔴 Offline" if time.time() - t > 30 else "🟢 Online"
        if d["version"]:
            state += ", naya code chal raha hai ✅" if v == d["version"] else ", update baaki ⏳"
        out.append(f"{d['name']}: {state}")
    return out

@app.route("/", methods=["GET", "POST"])
def home():
    f = request.form
    if not session.get("ok"):
        if secrets.compare_digest(f.get("password", "").encode(), PASSWORD.encode()):
            session["ok"] = True
            return redirect("/")
        if request.method == "POST":
            time.sleep(2)
        return render_template_string(PAGE)
    devices = load()
    action, sel = f.get("do"), f.get("device")
    code, log = f.get("code", EXAMPLE).replace("\r\n", "\n"), f.get("log", "")
    output = ""
    if action == "add":
        sel = secrets.token_hex(4)
        devices[sel] = {"name": f["name"], "ssid": f["ssid"], "wifi": f["wifi"], "key": secrets.token_hex(16), "version": ""}
        save(devices)
    elif action == "example":
        code = EXAMPLES.get(f.get("example"), code)
    elif action in ("first", "check", "upload", "usb") and sel not in devices:
        output = "Pehle board jodein."
    elif action == "first":
        text = defines(sel, devices[sel], "first") + AGENT + "void userSetup() {}\nvoid userLoop() {}\n"
        return Response(text, mimetype="text/plain", headers={"Content-Disposition": "attachment; filename=first_upload.ino"})
    elif action in ("check", "upload"):
        output = log = build(sel, code, action == "upload")
    elif action == "usb":
        port = f.get("port", "").strip()
        if not re.fullmatch(r"COM\d+|/dev/[\w.]+", port):
            output = "COM port likhein, jaise COM3 (Device Manager > Ports mein milega)."
        else:
            output = log = build(sel, code, True)
            if "COMPILE SUCCESSFUL" in log:
                ok, text = cli("upload", "-p", port, "--fqbn", FQBN, "--input-dir", str(ROOT / sel / "out"), str(ROOT / sel / "sketch"))
                output = ("✅ USB UPLOAD HO GAYA" if ok else "❌ USB UPLOAD FAILED") + "\n\n" + text
    elif action == "lib" and f.get("lib"):
        output = cli("lib", "install", "--", f["lib"])[1]
    elif action == "zip" and request.files["zip"].filename:
        path = ROOT / "library.zip"
        request.files["zip"].save(path)
        output = cli("lib", "install", "--zip-path", str(path))[1]
    elif action == "ai":
        output = ask_ai(f.get("question", ""), code, log)
    return render_template_string(PAGE, devices=devices, sel=sel, code=code, log=log, output=output, examples=EXAMPLES)

@app.route("/log/<i>", methods=["POST"])
def board_log(i):
    dev = load().get(i)
    if not dev or not secrets.compare_digest(request.args.get("key", "").encode(), dev["key"].encode()):
        abort(403)
    LOGS[i] = (LOGS.get(i, "") + request.get_data(as_text=True))[-4000:]
    return "OK"

@app.route("/serial/<i>")
def serial_text(i):
    if not session.get("ok"):
        abort(403)
    return Response(LOGS.get(i, ""), mimetype="text/plain")

@app.route("/ota/<i>")
def ota(i):
    dev = load().get(i)
    if not dev or not secrets.compare_digest(request.args.get("key", "").encode(), dev["key"].encode()):
        abort(403)
    SEEN[i] = (time.time(), request.headers.get("x-ESP8266-version", ""))
    fw = ROOT / i / "fw.bin"
    if not fw.exists() or request.headers.get("x-ESP8266-version") == dev["version"]:
        return "", 304
    res = send_file(fw, mimetype="application/octet-stream")
    res.headers["x-MD5"] = hashlib.md5(fw.read_bytes()).hexdigest()
    return res

if __name__ == "__main__":
    print("Browser mein kholein:", SERVER)
    app.run(host="0.0.0.0", port=5000)
