"""buildloop: compiler output a small model can fix from, and the fix loop's rules. UI-free.

parse(log, files) turns arduino-cli output into a few structured errors:

    {"file": "blink.ino", "line": 5, "col": 31, "msg": "expected ';' before '}' token",
     "where": "setup()", "code": [(4, "void setup() {"), (5, "  pinMode(...)"), (6, "}")],
     "hint": "add the missing ';' at the end of line 5", "kind": "syntax"}

de-duplicated (same message on the same line once), library/core errors told apart
from the sketch's, linker errors demangled, missing headers mapped to the Arduino
library that has them (a table of the usual ones; else `cp0-fw lib` looks it up),
failed library installs called out. report() renders that as short plain text.

Loop (one per agent turn, state in <project>/.agent/loop.json): each build is an
attempt; MAX_TRIES failed builds in a turn and `cp0-fw build` stops building and
says to report instead. The same errors twice in a row = no progress: the report
says so and asks for a different approach (read the library's docs or examples,
the datasheet, or search the error). A new turn starts when the app sends a new
message (CP0_FW_TURN) or, from a shell, after IDLE_RESET s without a build.
"""
import json
import os
import re
import time

MAX_TRIES = int(os.environ.get("CP0_FW_MAX_TRIES") or 5)
IDLE_RESET = 15 * 60
SHOW = 4                     # errors shown in full; the rest are counted

# header -> Arduino library name (as `arduino-cli lib install` wants it)
LIBS = {
    "Adafruit_NeoPixel.h": "Adafruit NeoPixel", "FastLED.h": "FastLED",
    "Adafruit_GFX.h": "Adafruit GFX Library", "Adafruit_SSD1306.h": "Adafruit SSD1306",
    "Adafruit_SH110X.h": "Adafruit SH110X", "U8g2lib.h": "U8g2", "U8x8lib.h": "U8g2",
    "TFT_eSPI.h": "TFT_eSPI", "LiquidCrystal_I2C.h": "LiquidCrystal I2C",
    "Adafruit_Sensor.h": "Adafruit Unified Sensor", "Adafruit_BME280.h": "Adafruit BME280 Library",
    "Adafruit_BMP280.h": "Adafruit BMP280 Library", "Adafruit_BME680.h": "Adafruit BME680 Library",
    "Adafruit_AHTX0.h": "Adafruit AHTX0", "Adafruit_SHT31.h": "Adafruit SHT31 Library",
    "Adafruit_MPU6050.h": "Adafruit MPU6050", "Adafruit_LIS3DH.h": "Adafruit LIS3DH",
    "Adafruit_VL53L0X.h": "Adafruit_VL53L0X", "VL53L0X.h": "VL53L0X", "BH1750.h": "BH1750",
    "SparkFun_BMI270_Arduino_Library.h": "SparkFun BMI270 Arduino Library",
    "Arduino_BMI270_BMM150.h": "Arduino_BMI270_BMM150", "bsec2.h": "BSEC2 Software Library",
    "SensirionI2CScd4x.h": "Sensirion I2C SCD4x", "DHT.h": "DHT sensor library",
    "OneWire.h": "OneWire", "DallasTemperature.h": "DallasTemperature",
    "ArduinoJson.h": "ArduinoJson", "PubSubClient.h": "PubSubClient",
    "ESP32Servo.h": "ESP32Servo", "Bounce2.h": "Bounce2", "OneButton.h": "OneButton",
    "TinyGPS++.h": "TinyGPSPlus", "TinyGPSPlus.h": "TinyGPSPlus", "RadioLib.h": "RadioLib",
    "IRremote.hpp": "IRremote", "IRremote.h": "IRremote", "IRremoteESP8266.h": "IRremoteESP8266",
    "MFRC522.h": "MFRC522", "NimBLEDevice.h": "NimBLE-Arduino", "M5Unified.h": "M5Unified",
    "M5GFX.h": "M5GFX", "M5Cardputer.h": "M5Cardputer", "Adafruit_TinyUSB.h": "Adafruit TinyUSB Library",
    "AccelStepper.h": "AccelStepper", "Encoder.h": "Encoder", "QMC5883LCompass.h": "QMC5883LCompass",
    "INA219.h": "INA219", "Adafruit_INA219.h": "Adafruit INA219", "MPU6050.h": "MPU6050",
    "Adafruit_ADS1X15.h": "Adafruit ADS1X15", "RTClib.h": "RTClib", "SdFat.h": "SdFat",
    "ESPAsyncWebServer.h": "ESP Async WebServer", "AsyncTCP.h": "Async TCP",
    "WebSockets.h": "WebSockets", "WebSocketsServer.h": "WebSockets", "lvgl.h": "lvgl",
}
# headers that come with every core: a "missing" one means the wrong board, not a library
CORE = {"Wire.h", "SPI.h", "WiFi.h", "BLEDevice.h", "Preferences.h", "EEPROM.h", "SD.h", "FS.h",
        "SPIFFS.h", "LittleFS.h", "HTTPClient.h", "WebServer.h", "esp_now.h", "Arduino.h",
        "SoftwareSerial.h", "Servo.h", "USB.h", "USBHIDKeyboard.h", "bluefruit.h", "hardware/pio.h"}

_LOC = re.compile(r"^(?P<path>[^\s:][^:]*?):(?P<line>\d+):(?:(?P<col>\d+):)?\s*"
                  r"(?P<sev>fatal error|error|warning|note):\s*(?P<msg>.*)$")
_IN_FN = re.compile(r"^(?P<path>[^:]+): In (?:member )?function '(?P<fn>[^']+)':")
_UNDEF = re.compile(r"undefined reference to `([^']+)'")
_LDLOC = re.compile(r"^(?P<path>[^\s:][^:]*?):(?P<line>\d+):\([^)]*\): undefined reference to `(?P<sym>[^']+)'")
_LIBFAIL = re.compile(r"Error installing (.+?): (.*)$")
_MISSING = re.compile(r"fatal error: (\S+): No such file or directory")


def demangle(sym):
    """_Z3foov -> foo(), _ZN5Class3barEi -> Class::bar(...). Good enough to name it."""
    m = re.match(r"^_Z(N)?((?:\d+\w+?)+)(E)?", sym)
    if not m:
        return sym
    rest, parts = sym[2 + (1 if m.group(1) else 0):], []
    while True:
        n = re.match(r"^(\d+)", rest)
        if not n:
            break
        k = int(n.group(1))
        rest = rest[len(n.group(1)):]
        parts.append(rest[:k])
        rest = rest[k:]
        if not m.group(1):
            break
    return "::".join(parts) + "()" if parts else sym


def _rel(path, files):
    """The sketch-relative name of a path in the build log, or None (library/core)."""
    p = path.replace("\\", "/")
    m = re.search(r"/tmp/build-[^/]+/[^/]+/(.+)$", p)
    if m and (m.group(1) in files or not files):
        return m.group(1)
    base = os.path.basename(p)
    for rel in files:
        if rel == base or rel.endswith("/" + base):
            if "/libraries/" not in p and "/packages/" not in p:
                return rel
    return None


def _owner(path):
    """'library Adafruit_NeoPixel' / 'the esp32 core' for an error outside the sketch."""
    m = re.search(r"/libraries/([^/]+)/", path)
    if m:
        return "library " + m.group(1)
    m = re.search(r"/packages/([^/]+)/", path)
    if m:
        return "the %s core" % m.group(1)
    return os.path.basename(path)


def _hint(msg, code_line):
    """One line of advice for the usual mistakes (the message is often enough)."""
    m = msg
    if "expected ';'" in m:
        return "a ';' is missing at the end of the statement before this point"
    if "was not declared in this scope" in m:
        name = re.search(r"'([^']+)' was not declared", m)
        name = name.group(1) if name else "it"
        if "did you mean" in m:
            return ("%s isn't defined: a typo (the compiler's guess after 'did you mean' may be wrong), or "
                    "your own function/variable that still needs writing above its first use" % name)
        if re.match(r"^[A-Z0-9_]+$", name):
            return ("%s isn't defined for this board: check `cp0-fw pins` for the board's pin names, "
                    "or #define it" % name)
        return "declare %s before use, include the header that has it, or fix the spelling" % name
    if "has no member named" in m:
        return "that object has no such method: check the library's header or examples for the right name"
    if "no matching function for call" in m:
        return "wrong arguments: the notes below list the versions that exist"
    if "redefinition of" in m:
        return "defined twice: remove one of them"
    if "expected" in m and ("before" in m or "at end of input" in m):
        return "unbalanced braces/parentheses or a missing ';' near here"
    if "invalid conversion" in m or "cannot convert" in m:
        return "type mismatch: cast it or use the right type"
    if "does not name a type" in m:
        return "unknown type: missing #include or library, or a typo"
    if "too many arguments" in m or "too few arguments" in m:
        return "the function takes a different number of arguments"
    return ""


def parse(log, files=None):
    """-> {"errors": [...], "count": n, "libs_missing": [...], "lib_install_failed": [...],
    "warnings": n, "summary": "3 errors"}"""
    files = files or {}
    lines = (log or "").splitlines()
    errors, seen = [], set()
    current_fn = None
    lib_failed, missing, plain_undef = [], [], []
    warnings = 0
    for i, ln in enumerate(lines):
        m = _IN_FN.match(ln)
        if m:
            current_fn = re.sub(r"^\w[\w:<>\s\*&]*?\s(?=[\w:~]+\()", "", m.group("fn"))
            continue
        lf = _LIBFAIL.search(ln)
        if lf:
            lib_failed.append({"lib": lf.group(1).strip(), "why": lf.group(2).strip()[:120]})
            continue
        m = _LOC.match(ln)
        if m:
            sev = m.group("sev")
            if sev == "warning":
                warnings += 1
                continue
            if sev == "note":
                if errors and len(errors[-1].setdefault("notes", [])) < 2:
                    note = m.group("msg").strip()
                    if note and "in expansion of macro" not in note:
                        errors[-1]["notes"].append(note[:140])
                continue
            path, msg = m.group("path"), m.group("msg").strip()
            rel = _rel(path, files)
            line_no, col = int(m.group("line")), int(m.group("col") or 0)
            mm = _MISSING.search(ln)
            if mm:
                missing.append(mm.group(1))
            und = _UNDEF.search(msg)
            if und:
                msg = "undefined reference to %s" % demangle(und.group(1))
            key = (rel or path, line_no, re.sub(r"\d+", "#", msg))
            if key in seen:
                continue
            seen.add(key)
            e = {"file": rel or _owner(path), "line": line_no, "col": col, "msg": msg[:220],
                 "in_sketch": bool(rel)}
            if current_fn and rel:
                e["where"] = current_fn
            if rel and rel in files:
                src = files[rel].splitlines()
                lo, hi = max(1, line_no - 2), min(len(src), line_no + 2)
                code = [(n, src[n - 1].rstrip()[:90]) for n in range(lo, hi + 1)]
                while code and not code[-1][1].strip() and code[-1][0] != line_no:
                    code.pop()
                while code and not code[0][1].strip() and code[0][0] != line_no:
                    code.pop(0)
                e["code"] = code
            if mm:
                hdr = mm.group(1)
                lib = LIBS.get(os.path.basename(hdr))
                e["kind"] = "missing header"
                if hdr in CORE or os.path.basename(hdr) in CORE:
                    e["hint"] = ("%s comes with the board's core, so this board's core doesn't have it: "
                                 "check the board (fqbn) is right" % hdr)
                elif lib:
                    e["hint"] = 'install the library: cp0-fw set --libs "%s" (keep the others)' % lib
                    e["lib"] = lib
                else:
                    e["hint"] = ("find the library that has %s: cp0-fw lib %s, then "
                                 "cp0-fw set --libs \"Exact Name\"" % (hdr, os.path.splitext(os.path.basename(hdr))[0]))
            elif und:
                e["kind"] = "link"
                e["hint"] = ("declared but never defined: write the function, or add the library (.cpp) that "
                             "has it; check the spelling matches")
            else:
                h = _hint(msg, "")
                if h:
                    e["hint"] = h
            errors.append(e)
            continue
        ld = _LDLOC.match(ln)
        if ld:
            rel = _rel(ld.group("path"), files)
            name = demangle(ld.group("sym"))
            key = ("ld", 0, name)
            if key not in seen:
                seen.add(key)
                e = {"file": rel or _owner(ld.group("path")), "line": int(ld.group("line")) if rel else 0,
                     "col": 0, "in_sketch": True, "kind": "link", "msg": "undefined reference to %s" % name,
                     "hint": "declared but never defined: write %s, or add the library (.cpp) that has it; "
                             "check the spelling matches the declaration" % name}
                if rel and rel in files:
                    src = files[rel].splitlines()
                    n_ = e["line"]
                    e["code"] = [(k, src[k - 1].rstrip()[:90]) for k in range(max(1, n_ - 1), min(len(src), n_ + 1) + 1)]
                errors.append(e)
            continue
        und = _UNDEF.search(ln)
        if und and "error" not in ln.split("undefined")[0].lower():
            plain_undef.append(demangle(und.group(1)))
    for name in dict.fromkeys(plain_undef):          # only those no located line explained
        if ("ld", 0, name) not in seen:
            seen.add(("ld", 0, name))
            errors.append({"file": "linker", "line": 0, "col": 0, "in_sketch": True, "kind": "link",
                           "msg": "undefined reference to %s" % name,
                           "hint": "declared but never defined: write it, or add the library that has it"})
    if not errors and not lib_failed:
        tail = [ln for ln in lines if "error" in ln.lower() and not ln.startswith("Error during build")]
        if tail:
            errors.append({"file": "build", "line": 0, "col": 0, "in_sketch": False, "msg": tail[-1][:220]})
    for lf in lib_failed:
        lf["hint"] = ("'%s' isn't a library name the Arduino index knows: find the exact name with "
                      "cp0-fw lib \"%s\"" % (lf["lib"], lf["lib"]))
    # sketch errors first (those are the ones to fix), keep their order
    errors.sort(key=lambda e: (not e["in_sketch"],))
    n = len(errors) + len(lib_failed)
    return {"errors": errors, "count": n, "libs_missing": sorted(set(missing)),
            "lib_install_failed": lib_failed, "warnings": warnings,
            "summary": "%d error%s" % (n, "" if n == 1 else "s")}


def signature(parsed):
    """What the errors are, without line numbers: same signature = no progress."""
    parts = sorted("%s|%s" % (e["file"], re.sub(r"\d+", "#", e["msg"])) for e in parsed["errors"])
    parts += sorted("lib|" + lf["lib"] for lf in parsed["lib_install_failed"])
    return "\n".join(parts)


# ---------------------------------------------------------------- loop state
def _path(project_path):
    return os.path.join(project_path, ".agent", "loop.json")


def load(project_path):
    try:
        with open(_path(project_path)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(project_path, st):
    p = _path(project_path)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".tmp", "w") as f:
        json.dump(st, f)
    os.replace(p + ".tmp", p)


def begin(project_path, turn_id=None):
    """Start a fresh loop (a new message from the user)."""
    st = {"turn": turn_id or str(time.time()), "tries": [], "max": MAX_TRIES, "t": time.time()}
    save(project_path, st)
    return st


def current(project_path):
    """The loop this build belongs to: the app's turn (CP0_FW_TURN), else a new
    one after IDLE_RESET without a build."""
    st = load(project_path)
    tid = os.environ.get("CP0_FW_TURN")
    if tid:
        if st.get("turn") != tid:
            st = begin(project_path, tid)
    elif not st or time.time() - st.get("t", 0) > IDLE_RESET:
        st = begin(project_path)
    return st


def failed_tries(st):
    return sum(1 for t in st.get("tries") or [] if not t.get("ok"))


def blocked(st):
    """True once the loop has used up its failed builds."""
    tr = st.get("tries") or []
    return failed_tries(st) >= st.get("max", MAX_TRIES) and tr and not tr[-1].get("ok")


def record(project_path, st, ok, parsed=None, seconds=0.0, host=""):
    """Add a build attempt. Returns the attempt dict (with .repeat = same errors as last time)."""
    tr = st.setdefault("tries", [])
    sig = signature(parsed) if parsed and not ok else ""
    prev = next((t for t in reversed(tr) if not t.get("ok")), None)
    att = {"n": len(tr) + 1, "ok": ok, "t": time.time(), "seconds": round(seconds or 0, 1), "host": host,
           "count": 0 if ok else (parsed or {}).get("count", 0), "sig": sig,
           "first": "" if ok or not parsed else first_line(parsed),
           "repeat": bool(not ok and prev and prev.get("sig") == sig and sig)}
    if att["repeat"]:
        att["repeats"] = (prev.get("repeats") or 1) + 1
    tr.append(att)
    st["t"] = time.time()
    save(project_path, st)
    return att


def first_line(parsed):
    if parsed.get("lib_install_failed"):
        return "library '%s' not found" % parsed["lib_install_failed"][0]["lib"]
    if parsed["errors"]:
        e = parsed["errors"][0]
        at = "%s:%d" % (e["file"], e["line"]) if e.get("line") else e["file"]
        return "%s %s" % (at, e["msg"][:90])
    return "build failed"


def status_text(st):
    """'build 2/5 · 3 errors' / 'built (try 3)' / '' for titles."""
    tr = st.get("tries") or []
    if not tr:
        return ""
    last = tr[-1]
    if last.get("ok"):
        return "built" if len(tr) == 1 else "built (try %d)" % len(tr)
    n = failed_tries(st)
    if blocked(st):
        return "stuck after %d tries" % n
    return "build %d/%d · %d error%s" % (n, st.get("max", MAX_TRIES), last.get("count", 0),
                                          "" if last.get("count") == 1 else "s")


def summary(st):
    """A plain 'Stuck: ...' report, for when the model gives up without saying so."""
    tr = st.get("tries") or []
    if not tr:
        return ""
    if tr[-1].get("ok"):
        return "Done: it builds (try %d)." % len(tr)
    firsts = []
    for t in tr:
        if not t.get("ok") and t.get("first") and t["first"] not in firsts:
            firsts.append(t["first"])
    return ("Stuck: %s\nTried: %d builds; errors seen: %s\nNext: tell me more (board, wiring, library) "
            "or say 'keep going'." % (tr[-1].get("first") or "the build fails", len(tr),
                                       "; ".join(f[:60] for f in firsts[-3:])))


# ---------------------------------------------------------------- report
def report(parsed, att, st, host="", seconds=0.0):
    """The build result as short plain text: what failed, where, the lines
    around it, one hint each, and what to do next (loop rules included)."""
    mx = st.get("max", MAX_TRIES)
    n = failed_tries(st)
    out = ["BUILD FAILED (try %d of %d%s, %.1f s): %s" % (
        n, mx, ", on " + host if host else "", seconds, parsed["summary"])]
    for lf in parsed["lib_install_failed"]:
        out.append("- library install failed: %s (%s)" % (lf["lib"], lf["why"]))
        out.append("  hint: " + lf["hint"])
    for i, e in enumerate(parsed["errors"][:SHOW], 1):
        at = ("%s:%d" % (e["file"], e["line"]) + (":%d" % e["col"] if e.get("col") else "")
              if e.get("line") else e["file"])
        out.append("%d) %s: %s%s" % (i, at, e["msg"], "  (in %s)" % e["where"] if e.get("where") else ""))
        for ln_no, text in e.get("code") or []:
            out.append("   %s%4d | %s" % (">" if ln_no == e["line"] else " ", ln_no, text))
        for nt in (e.get("notes") or [])[:1]:
            out.append("   note: " + nt)
        if e.get("hint"):
            out.append("   hint: " + e["hint"])
    more = len(parsed["errors"]) - SHOW
    if more > 0:
        out.append("(+%d more; often they go away once the first ones are fixed)" % more)
    if parsed["errors"] and not any(e["in_sketch"] for e in parsed["errors"]):
        out.append("All errors are inside a library/core, not the sketch: usually the wrong board, a "
                   "library that doesn't support this board, or a missing dependency.")
    if blocked(st):
        out.append("STOP: that was the last try for this request (%d failed builds). Don't build again. "
                   "Reply now, starting with 'Stuck:' + the error in plain words, then what you tried, "
                   "then one question or idea for the user." % n)
    elif att.get("repeat"):
        out.append("SAME ERRORS AS THE LAST TRY: that fix didn't work. Change approach before building again: "
                   "re-read the code around the line, check the library's real API (its header or an "
                   "example: cp0-tool search \"<library> example\"), or search the exact error message.")
        out.append("NEXT: %d tries left." % (mx - n))
    else:
        out.append("NEXT: fix the sketch with the edit tool (line numbers above are the file's own), then "
                   "cp0-fw build. %d tries left." % (mx - n))
    return "\n".join(out)


def ok_report(r, att, st):
    rec = r.get("record") or {}
    tail = [ln for ln in (r.get("log") or "").splitlines() if "Sketch uses" in ln or "Global variables" in ln]
    return ("BUILD OK (try %d, %.1f s on %s): %s, %s bytes\n%s\nNEXT: flash it if a board is plugged in "
            "(cp0-fw flash --yes, then cp0-fw monitor), else tell the user it builds." % (
                len(st.get("tries") or []), rec.get("seconds") or 0, rec.get("host", "?"),
                rec.get("format", "?"), rec.get("size", "?"), "\n".join(tail[:2])))


def _selftest():
    files = {"t.ino": "#include <Wire.h>\nvoid setup() {\n  Serial.begin(115200);\n"
                      "  pinMode(LED_BUILTIN, OUTPUT)\n}\n\nvoid loop() {\n  blinkk(3);\n}\n"}
    log = ("/tmp/build-ab/t/t.ino: In function 'void setup()':\n"
           "/tmp/build-ab/t/t.ino:4:31: error: expected ';' before '}' token\n"
           "    4 |   pinMode(LED_BUILTIN, OUTPUT)\n"
           "/tmp/build-ab/t/t.ino: In function 'void loop()':\n"
           "/tmp/build-ab/t/t.ino:8:3: error: 'blinkk' was not declared in this scope; did you mean 'link'?\n"
           "/tmp/build-ab/t/t.ino:8:3: error: 'blinkk' was not declared in this scope; did you mean 'link'?\n")
    p = parse(log, files)
    assert p["count"] == 2, p
    assert p["errors"][0]["line"] == 4 and p["errors"][0]["where"] == "setup()", p["errors"][0]
    assert p["errors"][0]["code"][2] == (4, "  pinMode(LED_BUILTIN, OUTPUT)"), p["errors"][0]["code"]
    miss = parse("/tmp/build-x/t/t.ino:1:10: fatal error: Adafruit_NeoPixel.h: No such file or directory\n",
                 {"t.ino": "#include <Adafruit_NeoPixel.h>\n"})
    assert miss["errors"][0]["lib"] == "Adafruit NeoPixel", miss
    link = parse("/x/ld: /data/cache/t.ino.cpp.o: in function `_Z5setupv':\n"
                 "/tmp/build-9/t/t.ino:2:(.text._Z5setupv+0x3): undefined reference to `_Z3foov'\n"
                 "collect2: error: ld returned 1 exit status\n", {"t.ino": "void foo();\nvoid setup(){foo();}\n"})
    assert link["errors"][0]["msg"] == "undefined reference to foo()", link
    lib = parse("Error installing No Such Lib: Library 'No Such Lib@latest' not found\n", {})
    assert lib["lib_install_failed"][0]["lib"] == "No Such Lib", lib
    assert demangle("_ZN7TwoWire5beginEv") == "TwoWire::begin()", demangle("_ZN7TwoWire5beginEv")
    import tempfile
    d = tempfile.mkdtemp()
    os.environ["CP0_FW_TURN"] = "t1"
    st = current(d)
    a1 = record(d, st, False, p)
    a2 = record(d, st, False, p)
    assert not a1["repeat"] and a2["repeat"], (a1, a2)
    assert "SAME ERRORS" in report(p, a2, st)
    assert status_text(st) == "build 2/5 · 2 errors", status_text(st)
    for _ in range(3):
        record(d, st, False, miss)
    assert blocked(st) and "STOP" in report(miss, st["tries"][-1], st)
    assert summary(st).startswith("Stuck:")
    os.environ["CP0_FW_TURN"] = "t2"
    assert not current(d)["tries"]
    del os.environ["CP0_FW_TURN"]
    import shutil
    shutil.rmtree(d)
    return 0


if __name__ == "__main__":
    raise SystemExit(_selftest())
