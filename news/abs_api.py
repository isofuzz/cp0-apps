#!/usr/bin/env python3
"""Audiobookshelf client for the news app. No UI code.

Finds the news podcast in Audiobookshelf (ABS), lists its editions newest
first, reads and writes the listened position (shared with the phone's ABS
app), and gives mpv a stream URL plus the auth header for it. Calls block;
main.py runs them on background threads.

A small state file keeps the last list and any position the server hasn't
taken yet, so the app opens instantly and works offline:
  ~/.local/state/cp0-news/state.json      (not ~/.config: backups copy that)
Audio is never written to disk: mpv streams it and holds it in RAM.

Configuration:
  NEWS_URL      ABS address, e.g. https://abs.example.com (~/.config/cp0/settings
                or env CP0_NEWS_URL)
  NEWS_PODCAST  the podcast's title in ABS (default "News Brief")
  NEWS_VERIFY_TLS=0  for a server whose CA the device doesn't trust
  The API key goes in ~/.config/cp0/tokens/abs-token (older installs: ~/.config/homelab/abs-token).
  Bearer; never printed.

Sample data is used when CP0_FAKE=1, or headless without CP0_REAL=1.
Preview switches: CP0_DEMO_SETUP=1 (no key), CP0_DEMO_OFFLINE=1, CP0_DEMO_GONE=1.

API used: GET /api/libraries, GET /api/libraries/<id>/items, GET /api/items/<id>,
GET /api/me (mediaProgress), PATCH /api/me/progress/<item>/<episode>,
GET /api/items/<item>/file/<ino> (the MP3, Range-capable).
"""
import datetime
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.request

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = True


def _setting(name, default=None):
    if cp0 is not None and hasattr(cp0, "setting"):
        return cp0.setting(name, default)
    return os.environ.get("CP0_" + name, default)


URL_KEY = "NEWS_URL"
BASE = (_setting(URL_KEY) or "").rstrip("/")
PODCAST = _setting("NEWS_PODCAST", "News Brief")
VERIFY = _setting("NEWS_VERIFY_TLS") != "0"
def _token_path():
    """~/.config/cp0/tokens/abs-token, else the older ~/.config/homelab/abs-token."""
    try:
        import cp0conf
        return cp0conf.secret_file("abs-token")
    except ImportError:
        return os.path.expanduser("~/.config/homelab/abs-token")


TOKEN_PATH = os.path.expanduser(os.environ.get("CP0_NEWS_TOKEN_FILE") or _token_path())
KEEP = 40                         # editions kept in the list

DEMO_SETUP = os.environ.get("CP0_DEMO_SETUP") == "1"
DEMO_OFFLINE = os.environ.get("CP0_DEMO_OFFLINE") == "1"
FAKE = os.environ.get("CP0_FAKE") == "1" or (HEADLESS and os.environ.get("CP0_REAL") != "1")
# Sample runs keep their state in /tmp, so a preview never touches the real one.
STATE_DIR = os.path.expanduser(os.environ.get("CP0_NEWS_STATE") or (
    "/tmp/cp0-news-sample-%d" % os.getuid() if FAKE else "~/.local/state/cp0-news"))
STATE = os.path.join(STATE_DIR, "state.json")

_lock = threading.Lock()


class Setup(Exception):
    """Something the user has to set up (no URL, no key, no podcast)."""


# ---------------------------------------------------------------- key / http
def _key():
    try:
        with open(TOKEN_PATH) as f:
            return f.read().strip() or None
    except OSError:
        return None


def have_key():
    if FAKE:
        return not DEMO_SETUP
    return bool(_key())


def auth_header():
    """'Authorization: Bearer …' for mpv's http-header-fields (sent over its
    IPC socket, so the key is never in argv or a URL)."""
    k = _key()
    return ("Authorization: Bearer " + k) if k else None


def _ctx():
    if BASE.startswith("https://") and not VERIFY:
        c = ssl.create_default_context()
        c.check_hostname = False
        c.verify_mode = ssl.CERT_NONE
        return c
    return None


def _req(path, method="GET", body=None, timeout=8):
    if not BASE:
        raise Setup("set %s in ~/.config/cp0/settings" % URL_KEY)
    key = _key()
    if not key:
        raise Setup("no key at %s" % TOKEN_PATH.replace(os.path.expanduser("~"), "~", 1))
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + key)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout, context=_ctx()) as r:
        raw = r.read()
    if raw[:1] in (b"{", b"["):
        return json.loads(raw)
    return {}


# ---------------------------------------------------------------- state
def _load():
    try:
        with open(STATE) as f:
            s = json.load(f)
            if isinstance(s, dict):
                return s
    except (OSError, ValueError):
        pass
    return {}


def _save(s):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, separators=(",", ":"))
    os.replace(tmp, STATE)


def cached():
    """The last list, instantly, for the first frame: (episodes, item_id)."""
    with _lock:
        s = _load()
    return s.get("episodes") or [], s.get("item")


# ---------------------------------------------------------------- shaping
_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_KIND = ("morning", "evening", "recap")


def label(ep):
    """'fri 26 morning' from the title's date and edition, else the file time."""
    t = ep.get("title") or ""
    m = _DATE.search(t)
    try:
        d = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None
    except ValueError:
        d = None
    if d is None and ep.get("mtime"):
        d = datetime.datetime.fromtimestamp(ep["mtime"] / 1000).date()
    kind = next((k for k in _KIND if k in t.lower()), "")
    if d is None:
        return (t or "edition")[:24].lower()
    return ("%s %d %s" % (d.strftime("%a").lower(), d.day, kind)).strip()


def _shape(ep, item_id):
    af = ep.get("audioFile") or {}
    md = af.get("metadata") or {}
    return {
        "id": ep.get("id"),
        "item": item_id,
        "title": ep.get("title") or "",
        "ino": af.get("ino"),
        "dur": float(af.get("duration") or ep.get("duration") or 0),
        "size": int(md.get("size") or 0),
        "mtime": int(md.get("mtimeMs") or ep.get("addedAt") or 0),
        "pub": int(ep.get("publishedAt") or 0),
    }


def stream_url(ep):
    return "%s/api/items/%s/file/%s" % (BASE, ep["item"], ep["ino"])


# ---------------------------------------------------------------- reading
def _find_item():
    libs = _req("/api/libraries").get("libraries") or []
    want = PODCAST.strip().lower()
    for lib in libs:
        if lib.get("mediaType") != "podcast":
            continue
        res = _req("/api/libraries/%s/items?limit=200" % lib["id"]).get("results") or []
        for it in res:
            if ((it.get("media") or {}).get("metadata") or {}).get("title", "").strip().lower() == want:
                return it["id"]
    raise Setup("no podcast %r in Audiobookshelf" % PODCAST)


def refresh():
    """Episodes + positions from ABS, merged with what's waiting locally.
    Pushes waiting positions first. Returns {"episodes", "item", "pushed"}."""
    if FAKE:
        return _fake_refresh()
    s = cached()
    item = s[1]
    try:
        full = _req("/api/items/%s" % item, timeout=12) if item else None
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        full = None
    if not full:
        item = _find_item()
        full = _req("/api/items/%s" % item, timeout=12)
    eps = [_shape(e, item) for e in (full.get("media") or {}).get("episodes") or []]
    eps = [e for e in eps if e["id"] and e["ino"]]
    eps.sort(key=lambda e: (e["pub"] or e["mtime"]), reverse=True)
    eps = eps[:KEEP]
    pushed = push_pending()
    prog = {}
    for p in _req("/api/me").get("mediaProgress") or []:
        if p.get("libraryItemId") == item and p.get("episodeId"):
            prog[p["episodeId"]] = p
    with _lock:
        st = _load()
        pend = st.get("pending") or {}
        for e in eps:
            p = prog.get(e["id"]) or {}
            e["pos"] = float(p.get("currentTime") or 0)
            e["fin"] = bool(p.get("isFinished"))
            e["ts"] = int(p.get("lastUpdate") or 0)
            w = pend.get(e["id"])              # a local change the server lacks
            if w and w.get("ts", 0) > e["ts"]:
                e["pos"], e["fin"], e["ts"] = w["pos"], w["fin"], w["ts"]
        st.update(episodes=eps, item=item, synced=int(time.time()))
        _save(st)
    return {"episodes": eps, "item": item, "pushed": pushed}


# ---------------------------------------------------------------- writing
def _remember(ep, pos, fin):
    """Record a position locally first, so nothing is lost offline."""
    now = int(time.time() * 1000)
    with _lock:
        st = _load()
        pend = st.setdefault("pending", {})
        pend[ep["id"]] = {"item": ep["item"], "pos": round(pos, 1), "dur": ep.get("dur") or 0,
                          "fin": bool(fin), "ts": now}
        for e in st.get("episodes") or []:
            if e.get("id") == ep["id"]:
                e["pos"], e["fin"], e["ts"] = round(pos, 1), bool(fin), now
        _save(st)


def _patch(eid, w):
    if FAKE:
        if DEMO_OFFLINE:
            raise OSError("offline")
        return
    dur = float(w.get("dur") or 0)
    body = {"currentTime": w["pos"], "isFinished": bool(w["fin"])}
    if dur:
        body["duration"] = dur
        body["progress"] = 1.0 if w["fin"] else min(1.0, w["pos"] / dur)
    _req("/api/me/progress/%s/%s" % (w["item"], eid), method="PATCH", body=body)


def save_position(ep, pos, fin=False):
    """Store locally, then send to ABS. Returns True when ABS has it."""
    _remember(ep, pos, fin)
    return push_pending() >= 0 and not _pending_has(ep["id"])


def _pending_has(eid):
    with _lock:
        return eid in (_load().get("pending") or {})


def push_pending():
    """Send every waiting position. Returns how many went, -1 if offline."""
    with _lock:
        pend = dict(_load().get("pending") or {})
    sent = 0
    for eid, w in pend.items():
        try:
            _patch(eid, w)
        except urllib.error.HTTPError as e:
            if not 400 <= e.code < 500 or e.code in (401, 403, 408, 429):
                return -1                     # server trouble or auth: keep it, try later
            # 404 and friends: the edition is gone (pruned after a week). Drop it.
        except Setup:
            return -1
        except (OSError, urllib.error.URLError, ValueError):
            return -1
        with _lock:
            st = _load()
            cur = (st.get("pending") or {}).get(eid)
            if cur and cur.get("ts") == w.get("ts"):
                del st["pending"][eid]
                _save(st)
        sent += 1
    return sent


# ---------------------------------------------------------------- sample
def _fake_refresh():
    time.sleep(0.4)
    if DEMO_SETUP:
        raise Setup("no key at %s" % TOKEN_PATH.replace(os.path.expanduser("~"), "~", 1))
    if DEMO_OFFLINE:
        raise OSError("network is unreachable")
    base = datetime.datetime(2026, 1, 16, 18, 0)
    eps = []
    for i in range(9):
        t = base - datetime.timedelta(hours=11 * i + (i % 2))
        kind = "evening" if t.hour >= 12 else "morning"
        eps.append({"id": "ep%d" % i, "item": "fake", "title": "%s %s" % (t.strftime("%Y-%m-%d"), kind),
                    "ino": str(i), "dur": 1500 + 37 * i, "size": 11_000_000, "pub": 0,
                    "mtime": int(t.timestamp() * 1000)})
    eps.insert(3, {"id": "recap", "item": "fake", "title": "2026-01-15 recap", "ino": "r",
                   "dur": 6100, "size": 50_000_000, "pub": 0,
                   "mtime": int(datetime.datetime(2026, 1, 15, 12).timestamp() * 1000)})
    if os.environ.get("CP0_DEMO_GONE") == "1":
        eps[0]["ino"] = "gone"                  # preview: the newest was pruned
    with _lock:
        st = _load()
    pend = st.get("pending") or {}
    for i, e in enumerate(eps):
        e["pos"], e["fin"] = [(0, False), (620, False), (0, False)][i] if i < 3 else (e["dur"], True)
        e["ts"] = 0
        w = pend.get(e["id"])
        if w:
            e["pos"], e["fin"], e["ts"] = w["pos"], w["fin"], w["ts"]
    with _lock:
        st.update(episodes=eps, item="fake")
        _save(st)
    return {"episodes": eps, "item": "fake", "pushed": 0}
