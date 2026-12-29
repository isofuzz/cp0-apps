#!/usr/bin/env python3
"""ntfy reader for the alerts app. No UI code.

Reads recent notifications from an ntfy server, newest first, and marks the
ones that arrived since you last looked (a last-seen timestamp stored locally).
Read-only; it never publishes.

main.py (GUI) and cli.py (JSON) import this. The token never reaches the UI.

ntfy serves a topic's cached messages as newline-delimited JSON at
`/<topic>/json?poll=1&since=<window>`; only `message` events are kept.

Configuration (~/.config/cp0/settings, or env CP0_<NAME>):
  ALERTS_URL    the ntfy server, e.g. https://ntfy.example.com
  ALERTS_TOPIC  the topic to read (default "alerts")
The access token goes in ~/.config/cp0/tokens/ntfy-token (sent as a Bearer token).

Sample data is used when CP0_FAKE=1 or when headless without CP0_REAL=1.
Preview switches: CP0_DEMO_SETUP=1, CP0_DEMO_ERROR=1.
"""
import json
import os
import ssl
import urllib.error
import urllib.request

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = True


def _setting(name):
    if cp0 is not None and hasattr(cp0, "setting"):
        return cp0.setting(name)
    return os.environ.get("CP0_" + name)


# New installs keep tokens in ~/.config/cp0/tokens/; ~/.config/homelab/ is the older spot.
TOKEN_PATH = next((p for p in map(os.path.expanduser, ("~/.config/cp0/tokens/ntfy-token", "~/.config/homelab/ntfy-token"))
                   if os.path.exists(p)), os.path.expanduser("~/.config/cp0/tokens/ntfy-token"))
URL_KEY = "ALERTS_URL"
BASE = (_setting(URL_KEY) or "").rstrip("/")
NEED_URL = "set %s in ~/.config/cp0/settings" % URL_KEY
TOPIC = _setting("ALERTS_TOPIC") or "alerts"

_CFG = os.path.expanduser("~/.config/cp0")
SEEN_PATH = os.path.join(_CFG, "alerts-seen.json")

DEMO_SETUP = os.environ.get("CP0_DEMO_SETUP") == "1"
DEMO_ERROR = os.environ.get("CP0_DEMO_ERROR") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()


# ---------------------------------------------------------------- token / http
def url_set():
    return bool(BASE)


def token_present():
    return os.path.exists(TOKEN_PATH)


def _token():
    try:
        with open(TOKEN_PATH) as f:
            return f.read().strip()
    except OSError:
        return None


def _request_lines(path, timeout=8):
    if not BASE:
        raise RuntimeError(NEED_URL)
    tok = _token()
    if not tok:
        raise RuntimeError("no ntfy token at %s" % TOKEN_PATH)
    req = urllib.request.Request(BASE + path, method="GET")
    req.add_header("Authorization", "Bearer " + tok)
    # Certificates are checked (private CA: system store or TLS_CA_FILE; see cp0.tls_context).
    ctx = cp0.tls_context(BASE) if cp0 else (ssl.create_default_context() if BASE.startswith("https://") else None)
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        return r.read().decode("utf-8", "replace").splitlines()


# ---------------------------------------------------------------- seen state
def _load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save(path, obj):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(obj, f)
    except OSError:
        pass


# Read state is kept per server + topic (switching ALERTS_URL/ALERTS_TOPIC must
# not mark another feed's messages read). Each entry is {"t": newest time seen,
# "ids": ids of the messages seen AT that time}, so a second message arriving in
# the same second still counts as new. The old single {"last_seen": t} is read as
# the current feed's state.
def _feed_key():
    return "%s|%s" % (BASE, TOPIC)


def _state_file():
    d = _load(SEEN_PATH, {})
    return d if isinstance(d, dict) else {}


def _seen():
    """This feed's read state: {"t": int, "ids": [..]} (never raises on junk)."""
    d = _state_file()
    feeds = d.get("feeds") if isinstance(d.get("feeds"), dict) else {}
    st = feeds.get(_feed_key())
    if not isinstance(st, dict):
        st = {"t": d.get("last_seen", 0), "ids": []}     # pre-per-feed file
    try:
        t = int(st.get("t") or 0)
    except (TypeError, ValueError):
        t = 0
    ids = st.get("ids") if isinstance(st.get("ids"), list) else []
    return {"t": t, "ids": [i for i in ids if isinstance(i, str)]}


def is_new(m, seen):
    """True if message m is newer than the read state `seen` (from _seen())."""
    t = m.get("time") or 0
    return t > seen["t"] or (t == seen["t"] and m.get("id") is not None
                             and m.get("id") not in seen["ids"])


def mark_seen(msgs):
    """Mark everything currently shown as seen: the newest time, plus the ids
    of every message at exactly that time."""
    mx = max([m["time"] for m in msgs], default=0)
    cur = _seen()
    if mx < cur["t"] or not msgs:
        return cur["t"]
    ids = sorted({m["id"] for m in msgs if m["time"] == mx and isinstance(m.get("id"), str)}
                 | (set(cur["ids"]) if mx == cur["t"] else set()))
    d = _state_file()
    feeds = d.get("feeds") if isinstance(d.get("feeds"), dict) else {}
    feeds[_feed_key()] = {"t": mx, "ids": ids}
    _save(SEEN_PATH, {"feeds": feeds})
    return mx


# ---------------------------------------------------------------- public API
def _friendly(e):
    if isinstance(e, urllib.error.HTTPError):
        if e.code in (401, 403):
            return "token rejected (%d)" % e.code
        return "ntfy error %s" % e.code
    return "can't reach the server"


def fetch(window="all"):
    """Recent notifications, newest first:
        {"ok","setup","error","topic","msgs":[{id,time,title,message,priority,
         tags,new}], "new": count}
    """
    if not FAKE and not url_set():
        return {"ok": False, "setup": "url", "error": NEED_URL, "topic": TOPIC,
                "msgs": [], "new": 0}
    if DEMO_SETUP or (not FAKE and not token_present()):
        return {"ok": True, "setup": True, "topic": TOPIC, "msgs": [], "new": 0}
    if DEMO_ERROR:
        return {"ok": False, "setup": False, "error": "connection timed out",
                "topic": TOPIC, "msgs": [], "new": 0}
    if FAKE:
        return _fake_fetch()
    try:
        lines = _request_lines("/%s/json?poll=1&since=%s" % (TOPIC, window))
        msgs = []
        for ln in lines:
            ln = ln.strip()
            if not ln:
                continue
            try:
                m = json.loads(ln)
            except ValueError:
                continue
            if m.get("event") != "message":
                continue
            msgs.append({"id": m.get("id"), "time": int(m.get("time") or 0),
                         "title": m.get("title") or "", "message": m.get("message") or "",
                         "priority": int(m.get("priority") or 3),
                         "tags": m.get("tags") or []})
        msgs.sort(key=lambda x: x["time"], reverse=True)
        seen = _seen()
        for m in msgs:
            m["new"] = is_new(m, seen)
        return {"ok": True, "setup": False, "error": None, "topic": TOPIC,
                "msgs": msgs, "new": sum(1 for m in msgs if m["new"])}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "setup": False, "error": _friendly(e),
                "topic": TOPIC, "msgs": [], "new": 0}


# ---------------------------------------------------------------- sample data
def _fake_fetch():
    now = 1796573000
    raw = [
        (now - 120, "2 tasks overdue",
         "• Submit the expense report\n• Renew the car registration", 3, ["pushpin"]),
        (now - 3600, "DNS sync failed",
         "could not copy blocklists to the second DNS server (timeout)", 4, ["warning"]),
        (now - 7200, "Backup complete",
         "restic snapshot of /srv/data finished: 2.1 GB, 48s", 2, ["white_check_mark"]),
        (now - 90000, "Desktop is online",
         "the desktop woke up and joined the network", 3, ["desktop_computer"]),
        (now - 180000, "Certificate renewed",
         "caddy renewed the internal certificate, valid 90 days", 2, ["lock"]),
    ]
    seen = _seen()
    msgs = [{"id": "fake-%d" % i, "time": t, "title": ti, "message": msg,
             "priority": p, "tags": tg}
            for i, (t, ti, msg, p, tg) in enumerate(raw)]
    for m in msgs:
        m["new"] = is_new(m, seen)
    return {"ok": True, "setup": False, "error": None, "topic": TOPIC,
            "msgs": msgs, "new": sum(1 for m in msgs if m["new"])}
