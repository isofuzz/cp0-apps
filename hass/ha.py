#!/usr/bin/env python3
"""Home Assistant client for the home app. No UI code.

No entities are hard-coded. The app reads the sensor `sensor.cardputer_manifest`,
whose `items` attribute lists every entity labelled "Cardputer" in Home
Assistant as `{entity_id, name, area, domain}`, and then their live states.
Add or remove the label in Home Assistant and the device follows.

main.py (the GUI) and cli.py (the JSON CLI) both import this. The token never
reaches the UI layer.

Configuration (~/.config/cp0/settings, or env CP0_<NAME>):
  HOME_URL      the Home Assistant address, e.g. https://ha.example.com
  HOME_LAN_URL  optional second address tried if the first fails,
                e.g. http://192.168.1.50:8123
The long-lived access token goes in ~/.config/cp0/tokens/ha-token.

Sample data (six entities, changed in memory so the UI behaves as if live) is
used when CP0_FAKE=1, CP0_NO_NET=1, or when headless without CP0_REAL=1. The
GUI on the device is not headless, so it talks to Home Assistant. The CLI sets
CP0_HEADLESS=1 and CP0_REAL=1, so it does too.
"""
import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001  (cli may import before cp0 is on the path)
    cp0 = None
    HEADLESS = True


def _setting(name):
    if cp0 is not None and hasattr(cp0, "setting"):
        return cp0.setting(name)
    return os.environ.get("CP0_" + name)


# New installs keep tokens in ~/.config/cp0/tokens/; ~/.config/homelab/ is the older spot.
TOKEN_PATH = next((p for p in map(os.path.expanduser, ("~/.config/cp0/tokens/ha-token", "~/.config/homelab/ha-token"))
                   if os.path.exists(p)), os.path.expanduser("~/.config/cp0/tokens/ha-token"))
MANIFEST = "sensor.cardputer_manifest"
URL_KEY = "HOME_URL"
NEED_URL = "set %s in ~/.config/cp0/settings" % URL_KEY
# Tried in order; the second is an optional fallback such as a LAN address.
HOSTS = [u.rstrip("/") for u in (_setting(URL_KEY), _setting("HOME_LAN_URL")) if u]

NO_NET = os.environ.get("CP0_NO_NET") == "1"

# Domains we can switch on/off, and the service that does it.
TOGGLE_DOMAINS = {"switch", "light", "fan", "humidifier", "input_boolean", "siren"}
ON_STATES = {"on", "open", "home", "playing", "cleaning", "true"}


def _has_token():
    return os.path.exists(TOKEN_PATH)


def url_set():
    return bool(HOSTS)


def _fake():
    # The device GUI always talks to Home Assistant. Without a token it shows a
    # setup screen rather than sample data.
    if os.environ.get("CP0_FAKE") == "1" or NO_NET:
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()


# ---------------------------------------------------------------- token
def _token():
    """The Bearer token, read fresh from the file. Only used for the
    Authorization header; never logged or passed to the UI."""
    try:
        with open(TOKEN_PATH) as f:
            return f.read().strip()
    except OSError:
        return None


def token_present():
    return _has_token()


# ---------------------------------------------------------------- real HTTP
def _unsent(e):
    """True when a failed request certainly never reached Home Assistant, so it is
    safe to send it to the next address. urllib wraps errors raised while
    connecting/sending in URLError; once the request is out, a lost reply comes
    back as a bare timeout or disconnect, and an HTTPError is a real answer."""
    return isinstance(e, urllib.error.URLError) and not isinstance(e, urllib.error.HTTPError)


def _request(path, method="GET", payload=None, timeout=6):
    """One REST call, trying each address in turn. Returns parsed JSON (or {}).
    A GET is retried on the next address after any failure. A POST (a service
    call: toggles, set values, voice commands) only when it never got out:
    retrying one whose reply was lost could flip a toggle twice."""
    if not HOSTS:
        raise RuntimeError(NEED_URL)
    tok = _token()
    if not tok:
        raise RuntimeError("no token at %s" % TOKEN_PATH)
    body = json.dumps(payload).encode() if payload is not None else None
    last = None
    for base in HOSTS:
        url = base + path
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header("Authorization", "Bearer " + tok)
        req.add_header("Content-Type", "application/json")
        # Certificates are checked; a private CA goes in the system store or TLS_CA_FILE
        # (cp0.tls_context), a self-signed box in TLS_INSECURE_HOSTS.
        ctx = cp0.tls_context(url) if cp0 else (ssl.create_default_context() if url.startswith("https://") else None)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except Exception as e:  # noqa: BLE001
            last = e
            if method != "GET" and not _unsent(e):
                raise
            continue
    raise last or RuntimeError("Home Assistant unreachable")


# ---------------------------------------------------------------- sample backend
_FAKE_ITEMS = [
    {"entity_id": "switch.living_room_floor_lamp", "name": "Living Room Floor Lamp",
     "area": "Living Room", "domain": "switch"},
    {"entity_id": "switch.bedroom_floor_lamp", "name": "Bedroom Floor Lamp",
     "area": "Bedroom", "domain": "switch"},
    {"entity_id": "humidifier.bedroom_humidifier", "name": "Bedroom Humidifier",
     "area": "Bedroom", "domain": "humidifier"},
    {"entity_id": "sensor.bedroom_humidifier_humidity", "name": "Bedroom Humidifier Humidity",
     "area": "Bedroom", "domain": "sensor"},
    {"entity_id": "number.bedroom_humidifier_mist_level", "name": "Bedroom Humidifier Mist Level",
     "area": "Bedroom", "domain": "number"},
    {"entity_id": "light.bedroom_humidifier_night_light", "name": "Bedroom Humidifier Night Light",
     "area": "Bedroom", "domain": "light"},
]
_FAKE_STATE = {
    "switch.living_room_floor_lamp": {"state": "off", "attributes": {"friendly_name": "Living Room Floor Lamp"}},
    "switch.bedroom_floor_lamp": {"state": "on", "attributes": {"friendly_name": "Bedroom Floor Lamp"}},
    "humidifier.bedroom_humidifier": {"state": "on", "attributes": {
        "friendly_name": "Bedroom Humidifier", "humidity": 50, "mode": "auto",
        "available_modes": ["normal", "auto"], "min_humidity": 40, "max_humidity": 80}},
    "sensor.bedroom_humidifier_humidity": {"state": "47", "attributes": {
        "friendly_name": "Bedroom Humidifier Humidity", "unit_of_measurement": "%"}},
    "number.bedroom_humidifier_mist_level": {"state": "5", "attributes": {
        "friendly_name": "Bedroom Humidifier Mist Level", "min": 1, "max": 9, "step": 1}},
    "light.bedroom_humidifier_night_light": {"state": "on", "attributes": {
        "friendly_name": "Bedroom Humidifier Night Light", "brightness": 180}},
}


def _fake_toggle(entity_id):
    st = _FAKE_STATE.get(entity_id)
    if st is not None:
        st["state"] = "off" if is_on(st) else "on"


def _fake_set(entity_id, attr, value):
    st = _FAKE_STATE.get(entity_id)
    if st is None:
        return
    if attr == "state":
        st["state"] = str(value)
    else:
        st["attributes"][attr] = value


# ---------------------------------------------------------------- public API
def is_on(state):
    """True if a state dict reads as 'on' for a toggleable entity."""
    return (state or {}).get("state", "").lower() in ON_STATES


def short_name(item):
    """Display name without the leading area name that Home Assistant adds
    ('Bedroom Humidifier Mist Level' in area 'Bedroom' -> 'Humidifier Mist Level')."""
    name = item.get("name") or item.get("friendly_name") or item.get("entity_id", "")
    area = item.get("area") or ""
    if area and name.lower().startswith(area.lower() + " "):
        name = name[len(area) + 1:]
    return name or item.get("entity_id", "?")


def fetch():
    """Read the manifest and all states. Returns:
        {"ok": bool, "error": str|None, "areas": [(area, [item,...]), ...]}
    where each item is the manifest entry plus a live "state" dict. Areas are
    ordered; items keep manifest order within an area."""
    if FAKE:
        items = [dict(i) for i in _FAKE_ITEMS]
        for i in items:
            i["state"] = _FAKE_STATE.get(i["entity_id"], {"state": "unknown", "attributes": {}})
        return {"ok": True, "error": None, "areas": _group(items)}
    if not HOSTS:
        return {"ok": False, "error": NEED_URL, "areas": []}
    try:
        man = _request("/api/states/" + MANIFEST)
        items = list((man.get("attributes") or {}).get("items") or [])
        if not items:
            return {"ok": True, "error": None, "areas": []}
        allst = _request("/api/states")
        by_id = {s["entity_id"]: s for s in allst if isinstance(s, dict)}
        for i in items:
            i["state"] = by_id.get(i["entity_id"], {"state": "unknown", "attributes": {}})
        return {"ok": True, "error": None, "areas": _group(items)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": _friendly(e), "areas": []}


def _group(items):
    order = []
    buckets = {}
    for i in items:
        a = i.get("area") or "Other"
        if a not in buckets:
            buckets[a] = []
            order.append(a)
    for i in items:
        buckets[i.get("area") or "Other"].append(i)
    return [(a, buckets[a]) for a in order]


def _friendly(e):
    if isinstance(e, urllib.error.HTTPError):
        if e.code in (401, 403):
            return "token rejected (%d)" % e.code
        return "HA error %s" % e.code
    return "no response from the server"


def toggle(entity_id):
    """Flip a toggleable entity. Returns True on success."""
    if FAKE:
        _fake_toggle(entity_id)
        return True
    domain = entity_id.split(".", 1)[0]
    try:
        _request("/api/services/%s/toggle" % domain, method="POST",
                 payload={"entity_id": entity_id})
        return True
    except Exception:  # noqa: BLE001
        return False


def set_number(entity_id, value):
    if FAKE:
        _fake_set(entity_id, "state", value)
        return True
    try:
        _request("/api/services/number/set_value", method="POST",
                 payload={"entity_id": entity_id, "value": value})
        return True
    except Exception:  # noqa: BLE001
        return False


def set_humidity(entity_id, value):
    if FAKE:
        _fake_set(entity_id, "humidity", value)
        return True
    try:
        _request("/api/services/humidifier/set_humidity", method="POST",
                 payload={"entity_id": entity_id, "humidity": value})
        return True
    except Exception:  # noqa: BLE001
        return False


def set_mode(entity_id, mode):
    if FAKE:
        _fake_set(entity_id, "mode", mode)
        return True
    try:
        _request("/api/services/humidifier/set_mode", method="POST",
                 payload={"entity_id": entity_id, "mode": mode})
        return True
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- talk
# HA's own conversation agent answers simple, local intents (turn on/off, "what
# is the X", "is the X on"); its response_type is "error" when it didn't get it.
def _fake_converse(text):
    """Demo answers from the sample entities (preview only)."""
    words = set(text.lower().replace("?", "").split())
    best = max(_FAKE_ITEMS, key=lambda i: len(words & set(short_name(i).lower().split())))
    if not words & set(short_name(best).lower().split()):
        return {"speech": "Sorry, I couldn't understand that", "ok": False}
    st = _FAKE_STATE.get(best["entity_id"], {})
    if best["domain"] in TOGGLE_DOMAINS and ("on" in words or "off" in words):
        _fake_set(best["entity_id"], "state", "on" if "on" in words else "off")
        return {"speech": "Turned %s the %s" % ("on" if "on" in words else "off", best["name"].lower()), "ok": True}
    unit = (st.get("attributes") or {}).get("unit_of_measurement", "")
    return {"speech": "%s is %s %s" % (best["name"], st.get("state", "unknown"), unit), "ok": True}


def converse(text, conversation_id=None):
    """Hand a sentence to Home Assistant's conversation agent. Returns
    {"speech": str, "ok": bool (understood and done), "conversation_id": str|None}."""
    if FAKE:
        time.sleep(0.4)
        out = _fake_converse(text)
        out["conversation_id"] = "fake"
        return out
    body = {"text": text, "language": "en"}
    if conversation_id:
        body["conversation_id"] = conversation_id
    try:
        r = _request("/api/conversation/process", method="POST", payload=body, timeout=20)
    except Exception as e:  # noqa: BLE001
        return {"speech": "can't reach Home Assistant (%s)" % _friendly(e), "ok": False,
                "conversation_id": conversation_id, "offline": True}
    resp = r.get("response") or {}
    speech = ((resp.get("speech") or {}).get("plain") or {}).get("speech") or ""
    # HA says "Turned on the switch"; name what it actually switched.
    done = [t.get("name") for t in ((resp.get("data") or {}).get("success") or [])
            if isinstance(t, dict) and t.get("type") == "entity" and t.get("name")]
    m = re.match(r"(Turned (?:on|off)|Opened|Closed|Locked|Unlocked)\b", speech)
    if m and done and len(done) <= 3:
        speech = "%s %s" % (m.group(1), " and ".join(done))
    return {"speech": speech.strip() or "(no answer)", "ok": resp.get("response_type") != "error",
            "conversation_id": r.get("conversation_id")}
