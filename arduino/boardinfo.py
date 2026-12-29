"""boardinfo: what the agent needs to know about a board, a part and a library. UI-free.

  pins(fqbn)          the board's real pin numbers (LED_BUILTIN, SDA/SCL, SPI, UART,
                      D0..D10, NeoPixel), read from the core itself: a probe sketch
                      that fails to compile on purpose, each value shows up in an
                      error message (~1-2 s on the build host). Cached per fqbn.
                      Plus a few lines of board notes (active-LOW LEDs, USB serial...).
  datasheet(part)     the part's datasheet through `cp0-tool pdf PART` (the agent's
                      PDF reader finds it by search, maker's site first, and caches
                      its text): the section map, or --find "words" (several ok).
  libs(words)         Arduino library names for a header or a few words, from the
                      Arduino library index pages (search), the usual ones offline.

Everything returns plain short text for a small model to read.
"""
import json
import os
import re
import shutil
import subprocess

import boards
import buildloop
import builder

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(os.path.expanduser(os.environ.get("CP0_FIRMWARE_DIR", "~/firmware")), ".cache")

PROBE = ["LED_BUILTIN", "BUILTIN_LED", "RGB_BUILTIN", "PIN_NEOPIXEL", "SDA", "SCL", "MOSI", "MISO",
         "SCK", "SS", "TX", "RX", "A0", "A1", "A2", "A3"] + ["D%d" % i for i in range(11)]

NOTES = {
    "esp32:esp32:XIAO_ESP32S3": "LED_BUILTIN (GPIO21) is active LOW. Serial is USB CDC (on boot). D4/D5 = I2C.",
    "esp32:esp32:XIAO_ESP32C3": "No user LED on the board. Serial is USB CDC. D4/D5 = I2C.",
    "esp32:esp32:XIAO_ESP32C6": "LED_BUILTIN (GPIO15) is active LOW. Serial is USB CDC. D4/D5 = I2C.",
    "esp32:esp32:XIAO_ESP32C5": "Serial is USB CDC. D4/D5 = I2C.",
    "esp32:esp32:m5stack_cardputer": (
        "M5Stack Cardputer / Cardputer-Adv (ESP32-S3). SDA/SCL here are the core defaults, NOT the Grove "
        "port: Grove is G2 (SDA) / G1 (SCL), so Wire.begin(2, 1) for a Grove unit. Pins of parts inside "
        "(screen, keyboard, the Adv's IMU and codec) differ by model: look them up (cp0-fw datasheet "
        "\"M5Stack Cardputer-Adv\" or cp0-tool search \"Cardputer-Adv pin map\")."),
    "rp2040:rp2040:seeed_xiao_rp2040": "LED_BUILTIN is one colour of the RGB LED, active LOW. D4/D5 = I2C.",
    "Seeeduino:nrf52:xiaonRF52840": "#include <Adafruit_TinyUSB.h> first or Serial won't link. LEDs active LOW.",
    "Seeeduino:nrf52:xiaonRF52840Sense": "#include <Adafruit_TinyUSB.h> first or Serial won't link. "
                                          "Onboard IMU LSM6DS3TR-C on Wire1 at 0x6A.",
}
FAMILY_NOTES = {
    "esp32": "Wire.begin(SDA, SCL) takes any GPIOs. 3.3 V logic.",
    "rp2040": "Wire on SDA/SCL above; set others with Wire.setSDA()/setSCL() before begin(). 3.3 V logic.",
    "nrf52": "3.3 V logic.",
    "samd": "3.3 V logic.",
    "avr": "5 V logic on Uno/Nano/Mega. I2C is fixed to SDA/SCL.",
}


def _json_load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _json_save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(path + ".tmp", path)


# ---------------------------------------------------------------- pins
def probe_sketch():
    return ("template<long N> struct is_;\n" + "".join("is_<(long)(%s)> %s_;\n" % (n, n) for n in PROBE)
            + "void setup() {}\nvoid loop() {}\n")


def parse_probe(log):
    return {name: int(v) for v, name in re.findall(r"'is_<(-?\d+)> (\w+)_'", log or "")}


def pins(fqbn, host=None, fresh=False):
    """{name: number} for the board, from its core. None if no build host answered."""
    if not fqbn:
        return None
    path = os.path.join(CACHE, "pins.json")
    cache = _json_load(path, {})
    if fqbn in cache and not fresh:
        return cache[fqbn]
    if boards.fake():
        vals = {"LED_BUILTIN": 21, "SDA": 5, "SCL": 6, "MOSI": 9, "MISO": 8, "SCK": 7, "SS": 44, "TX": 43,
                "RX": 44, "A0": 1, "D0": 1, "D1": 2, "D4": 5, "D5": 6}
    else:
        hosts = [host] if host else []
        hosts += [n for n, _ in builder.builders() if n not in hosts]
        vals = None
        for h in hosts:
            r = builder.build(h, fqbn, {"probe.ino": probe_sketch()})
            if r.get("log"):
                vals = parse_probe(r["log"])
                if vals:
                    break
        if not vals:
            return None
    cache[fqbn] = vals
    _json_save(path, cache)
    return vals


def pins_text(fqbn, host=None):
    vals = pins(fqbn, host)
    if vals is None:
        return "error: couldn't read the pins (no build host answered)"
    fam = boards.family_of_fqbn(fqbn)
    out = ["board %s (%s)" % (fqbn, fam or "?")]
    led = [("%s=%d" % (k, vals[k])) for k in ("LED_BUILTIN", "BUILTIN_LED", "RGB_BUILTIN", "PIN_NEOPIXEL")
           if k in vals]
    out.append("led: " + (", ".join(led) if led else "LED_BUILTIN not defined for this board"))
    out.append("i2c: SDA=%s SCL=%s (Wire.begin() uses these)" % (vals.get("SDA", "?"), vals.get("SCL", "?")))
    out.append("spi: MOSI=%s MISO=%s SCK=%s SS=%s" % tuple(vals.get(k, "?") for k in ("MOSI", "MISO", "SCK", "SS")))
    if "TX" in vals or "RX" in vals:
        out.append("uart (Serial1): TX=%s RX=%s" % (vals.get("TX", "?"), vals.get("RX", "?")))
    ds = ["D%d=%d" % (i, vals["D%d" % i]) for i in range(11) if "D%d" % i in vals]
    if ds:
        out.append("D pins -> GPIO: " + " ".join(ds))
    an = ["A%d=%d" % (i, vals["A%d" % i]) for i in range(4) if "A%d" % i in vals]
    if an:
        out.append("analog: " + " ".join(an))
    for note in (NOTES.get(fqbn), FAMILY_NOTES.get(fam)):
        if note:
            out.append("note: " + note)
    out.append("(read from the board's core on the build host; use these names in code: LED_BUILTIN, SDA, D4...)")
    return "\n".join(out)


# ---------------------------------------------------------------- web (through cp0-tool)
def _tool():
    for c in (os.path.join(HERE, "..", "agent", "cp0-tool"), shutil.which("cp0-tool") or "",
              os.path.expanduser("~/.local/bin/cp0-tool")):
        if c and os.path.exists(c):
            return os.path.realpath(c)
    return None


def _run_tool(args, timeout=60):
    exe = _tool()
    if not exe:
        return 1, "error: cp0-tool isn't installed (apps/agents)"
    env = dict(os.environ)
    env.pop("CP0_HEADLESS", None)
    try:
        r = subprocess.run(["python3", exe] + args, capture_output=True, text=True, timeout=timeout, env=env)
        return r.returncode, (r.stdout or r.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "error: timed out after %d s" % timeout


def search(query, n=6):
    """[(title, url, snippet)] from `cp0-tool search`."""
    code, out = _run_tool(["search", "-n", str(n), query], timeout=15)
    if code:
        return [], out
    res = []
    for m in re.finditer(r"^\d+\. (.*)\n\s+(\S+)[^\n]*(?:\n\s{3}(?!\d+\. )(.*))?", out, re.M):
        res.append((m.group(1).strip(), m.group(2).strip(), (m.group(3) or "").strip()))
    return res, ""


def datasheet(part, finds=(), pages=None, url=None, limit=6000):
    """A part's datasheet through the agent's PDF reader: `cp0-tool pdf PART` finds
    the PDF by search itself (the maker's site first) and keeps its text cached.
    No --find: the map of its sections. Plain text."""
    part = (part or "").strip()
    if boards.fake():
        return ("FROM: https://example.com/%s.pdf\n(fake) chip id register 0x00 = 0x24; I2C address 0x68 "
                "(SDO low) or 0x69" % part.lower())
    args = []
    for f in finds or ():
        args += ["--find", f]
    if pages:
        args += ["--pages", pages]
    code, out = _run_tool(["pdf", url or part] + args + ["--max", str(limit)], timeout=120)
    if code and not out.startswith("error"):
        out = "error: " + out
    return out


def libs(words):
    """Arduino library names for a header or words: 'name — what it is' lines."""
    w = (words or "").strip()
    out = []
    base = os.path.basename(w)
    if base in buildloop.LIBS:
        out.append('%s  (has %s; known)' % (buildloop.LIBS[base], base))
    q = re.sub(r"\.(h|hpp)$", "", base).replace("_", " ")
    generic = {"arduino", "library", "libraries", "sparkfun", "adafruit", "sensor", "driver", "seeed", "m5stack"}
    keys = [t.lower() for t in re.split(r"[\s_\-]+", q) if len(t) >= 3 and t.lower() not in generic]
    if not boards.fake():
        res, err = search("site:docs.arduino.cc/libraries %s" % q, 8)
        for title, url, snip in res:
            if "docs.arduino.cc/libraries/" not in url or url.rstrip("/").endswith("libraries"):
                continue
            name = re.split(r"\s+[|-]\s+Arduino Documentation", title)[0].strip()
            name = re.sub(r"\s*\(\d{4}-\d\d-\d\d\)$", "", name)
            if not name or name.lower() == "arduino" or any(o.split("  ")[0] == name for o in out):
                continue
            if keys and not any(k in name.lower().replace("_", " ").replace("-", " ") or k in name.lower()
                                for k in keys):
                continue
            snip = re.sub(r"^[A-Z][a-z]{2} \d{1,2}, \d{4} \.\.\. ", "", snip or "")
            if re.match(r"(Browse through hundreds|This library is compatible)", snip):
                snip = ""
            out.append("%s  %s" % (name, ("- " + snip[:90]) if snip else ""))
    if not out:
        return "error: no Arduino library found for %r; try other words (the chip name, the maker)" % w
    return ("Arduino libraries for %r (use the exact name):\n" % w + "\n".join("- " + o.rstrip() for o in out[:6])
            + '\nNEXT: cp0-fw set --libs "Name" (comma separate several; keep the ones already set), '
              "then cp0-fw build.")


def _selftest():
    log = ("/tmp/build-x/probe/probe.ino:2:26: error: aggregate 'is_<21> LED_BUILTIN_' has incomplete type\n"
           "/tmp/build-x/probe/probe.ino:3:18: error: aggregate 'is_<5> SDA_' has incomplete type\n"
           "/tmp/build-x/probe/probe.ino:9:12: error: 'TX' was not declared in this scope\n")
    assert parse_probe(log) == {"LED_BUILTIN": 21, "SDA": 5}, parse_probe(log)
    return 0


if __name__ == "__main__":
    raise SystemExit(_selftest())
