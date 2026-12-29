"""builder: compile a sketch on another machine (arduino-build service). UI-free.

The service (`arduino-build`) takes a sketch and an fqbn and returns a
ready-to-flash artifact (.bin merged @0x0 / .uf2 / .hex). Any host running the
same image works; the list comes from [[builder]] entries in
~/.config/cp0/agent-providers.toml (cp0providers), else the setting

    FLASHER_BUILDERS = name=http://host:8095,other=https://...

else one on this machine (http://localhost:8095). The first is the default; a
host that doesn't answer falls through to the next.
FLASHER_BUILD_TOKEN names a cp0 secret if the
service wants a bearer token. API: GET /health, GET /boards, POST /build.
"""
import base64
import binascii
import os
import time

try:
    import cp0
    _setting = cp0.setting
except Exception:                                       # noqa: BLE001
    cp0 = None

    def _setting(name, default=None):
        return os.environ.get("CP0_" + name, default)

import boards

DEFAULT_BUILDERS = "local=http://localhost:8095"     # the config's [[builder]] list or FLASHER_BUILDERS replace it

# Used when no builder answers, so the board picker still works offline.
OFFLINE_BOARDS = [
    ("esp32:esp32:XIAO_ESP32C3", "XIAO ESP32-C3", "esp32", "bin"),
    ("esp32:esp32:XIAO_ESP32C6", "XIAO ESP32-C6", "esp32", "bin"),
    ("esp32:esp32:XIAO_ESP32S3", "XIAO ESP32-S3", "esp32", "bin"),
    ("esp32:esp32:esp32", "ESP32 Dev Module", "esp32", "bin"),
    ("esp32:esp32:esp32s3", "ESP32-S3 Dev Module", "esp32", "bin"),
    ("rp2040:rp2040:seeed_xiao_rp2040", "XIAO RP2040", "rp2040", "uf2"),
    ("rp2040:rp2040:rpipico", "Raspberry Pi Pico", "rp2040", "uf2"),
    ("rp2040:rp2040:rpipico2", "Raspberry Pi Pico 2", "rp2040", "uf2"),
    ("Seeeduino:nrf52:xiaonRF52840", "XIAO nRF52840", "nrf52", "uf2"),
    ("Seeeduino:nrf52:xiaonRF52840Sense", "XIAO nRF52840 Sense", "nrf52", "uf2"),
    ("Seeeduino:samd:seeed_XIAO_m0", "XIAO SAMD21", "samd", "uf2"),
    ("arduino:avr:uno", "Arduino Uno", "avr", "hex"),
    ("arduino:avr:nano", "Arduino Nano", "avr", "hex"),
    ("arduino:avr:mega", "Arduino Mega", "avr", "hex"),
]


def builders():
    """[(name, url)], default first: the config, else the setting, else localhost."""
    try:
        import cp0providers
        conf = cp0providers.builders()
    except Exception:                                   # noqa: BLE001
        conf = None
    if conf and not _setting("FLASHER_BUILDERS"):
        return conf
    raw = _setting("FLASHER_BUILDERS") or DEFAULT_BUILDERS
    out = []
    for part in raw.split(","):
        if "=" in part:
            n, u = part.split("=", 1)
            out.append((n.strip(), u.strip().rstrip("/")))
    return out or [("local", "http://localhost:8095")]


def url_of(name):
    for n, u in builders():
        if n == name:
            return u
    return builders()[0][1]


def _fetch(url, method="GET", json=None, timeout=20):
    tok = _setting("FLASHER_BUILD_TOKEN")
    if cp0 is not None:
        return cp0.fetch(url, token=tok, method=method, json=json, timeout=timeout)
    import requests
    h = {}
    return requests.request(method, url, json=json, timeout=timeout, headers=h)


def health(name):
    if boards.fake():
        return {"ok": True, "cores": {"esp32:esp32": "3.x"}, "busy": False}
    try:
        r = _fetch(url_of(name) + "/health", timeout=6)
        return r.json()
    except Exception as e:                              # noqa: BLE001
        return {"ok": False, "error": _neterr(e)}


def board_list(name):
    """[{"fqbn","name","family","format"}]; falls back to OFFLINE_BOARDS."""
    if not boards.fake():
        try:
            r = _fetch(url_of(name) + "/boards", timeout=8)
            data = r.json()
            if isinstance(data, list) and data:
                return data
        except Exception:                               # noqa: BLE001
            pass
    return [{"fqbn": f, "name": n, "family": fam, "format": fmt}
            for f, n, fam, fmt in OFFLINE_BOARDS]


def _neterr(e):
    s = str(e)
    if "Name or service not known" in s or "Failed to resolve" in s:
        return "build host not found (DNS / mesh down?)"
    if "timed out" in s.lower():
        return "build host timed out"
    if "Connection refused" in s:
        return "build host refused the connection (service down?)"
    if "CERTIFICATE" in s.upper():
        return "TLS certificate not trusted"
    return s[:160]


def build(name, fqbn, files, libraries=None, properties=None):
    """Compile remotely. files = {relpath: text}. Returns
    {ok, log, seconds, artifact: {name, format, offset, data(bytes)} | None, error}."""
    t0 = time.time()
    if boards.fake():
        time.sleep(0.6)
        fam = boards.family_of_fqbn(fqbn)
        fmt = {"esp32": "bin", "avr": "hex"}.get(fam, "uf2")
        return {"ok": True, "seconds": 0.6, "error": None,
                "log": "Sketch uses 52344 bytes (2%) of program storage space.\n",
                "artifact": {"name": "sketch." + fmt, "format": fmt, "offset": 0,
                             "data": b"UF2\n" + b"\0" * 508}}
    body = {"fqbn": fqbn, "files": files, "libraries": libraries or []}
    if properties:
        body["properties"] = properties
    try:
        r = _fetch(url_of(name) + "/build", method="POST", json=body, timeout=360)
        data = r.json()
    except Exception as e:                              # noqa: BLE001
        return {"ok": False, "seconds": time.time() - t0, "log": "", "artifact": None,
                "error": _neterr(e)}
    return parse_build(data, t0)


FORMATS = ("bin", "uf2", "hex")


def parse_build(data, t0=None):
    """Check a /build response before anyone flashes it. A malformed reply is
    a build-host problem (log "" so the fix loop doesn't count it as a try)."""
    t0 = time.time() if t0 is None else t0

    def bad(why):
        return {"ok": False, "seconds": time.time() - t0, "log": "", "artifact": None,
                "error": "build host sent a bad reply: %s" % why}
    if not isinstance(data, dict):
        return bad("not a JSON object")
    log = data.get("log") if isinstance(data.get("log"), str) else ""
    secs = data.get("seconds")
    secs = secs if isinstance(secs, (int, float)) else time.time() - t0
    if not data.get("ok"):
        return {"ok": False, "seconds": secs, "log": log, "artifact": None,
                "error": str(data.get("error") or "compile failed")}
    art = data.get("artifact")
    if not isinstance(art, dict):
        return bad("no artifact")
    fmt = art.get("format")
    if fmt not in FORMATS:
        return bad("unknown artifact format %r" % (fmt,))
    off = art.get("offset", 0) or 0
    if not isinstance(off, int) or off < 0:
        return bad("bad offset %r" % (off,))
    try:
        blob = base64.b64decode(art.get("data_b64") or "", validate=True)
    except (binascii.Error, ValueError, TypeError) as e:
        return bad("artifact isn't base64 (%s)" % e)
    if not blob:
        return bad("empty artifact")
    art = {k: v for k, v in art.items() if k != "data_b64"}
    art.update(format=fmt, offset=off, data=blob)
    return {"ok": True, "seconds": secs, "log": log, "artifact": art, "error": None}


def errors_only(log, limit=40):
    """The compiler lines worth reading on a 40-column screen."""
    keep = [ln for ln in log.splitlines()
            if "error" in ln.lower() or "warning:" in ln.lower() or ln.startswith("  ")
            or "undefined reference" in ln]
    return (keep or log.splitlines())[-limit:]
