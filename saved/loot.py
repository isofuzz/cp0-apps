"""loot: UI-free logic. Finds what the other apps saved and describes it.

Read-only except delete_item(), which only ever removes one file the user picked,
only inside the app result folders, and never in sample mode. Nothing here runs
a tool or touches the network. main.py and cli.py both import this module.

Where results live (apps drop them here, loot discovers the folders itself):
  ~/.local/share/<app>/     one app's saved results
  ~/apps/<app>/data/        captures kept next to an app (handshake, ...)
Only app names in LOOT_APPS are read, so unrelated app data is never listed.

Sample gate (same pattern as scan): headless with no CP0_REAL, or CP0_FAKE=1,
serves a built-in sample set and never reads the disk.
"""
import os
import time

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


FAKE = _fake()

MAX_ITEMS = 500          # a full card should not stall the list
MAX_DEPTH = 2            # folders below an app's results dir that we look into
VIEW_LIMIT = 8000        # characters of a text file shown on the small screen

# Apps whose saved results count as loot. Only these folder names are read, under
# ~/.local/share/<name>/ and ~/apps/<name>/data/. To add a new app, add one line.
LOOT_APPS = {
    "catch", "handshake", "mitm", "eviltwin", "lanwatch", "apwatch", "trackers",
    "shell", "implant", "scan", "webscan", "wardrive", "recon", "sniff", "deauth",
    "probe", "sentry", "nfc", "subghz", "sdr",
}

TEXT_EXT = {".log", ".txt", ".json", ".csv"}
CAPTURE_EXT = {".pcap", ".pcapng", ".cap"}
HASH_EXT = {".22000", ".hc22000", ".hccapx"}
KNOWN_EXT = TEXT_EXT | CAPTURE_EXT | HASH_EXT


def mode():
    return "sample" if FAKE else "real"


# ---------------------------------------------------------------- formatting
def human_size(n):
    n = float(n)
    for unit in ("B", "K", "M", "G"):
        if n < 1024 or unit == "G":
            return ("%d%s" % (n, unit)) if unit == "B" else (
                ("%.1f%s" % (n, unit)).replace(".0", ""))
        n /= 1024.0
    return "%dB" % n


def human_time(ts):
    return time.strftime("%d %b %H:%M", time.localtime(ts))


# ---------------------------------------------------------------- classify
def classify(name):
    """-> (type, viewable_as_text). Type is one of capture / hashes / log /
    baseline / scan / text."""
    low = name.lower()
    ext = os.path.splitext(low)[1]
    if ext in CAPTURE_EXT:
        return "capture", False
    if ext in HASH_EXT:
        return "hashes", False
    if ext not in TEXT_EXT:
        return "text", False
    if "baseline" in low:
        return "baseline", True
    if "ntlm" in low or "hash" in low:
        return "hashes", True
    if ext == ".log":
        return "log", True
    if ext in (".json", ".csv"):
        return "scan", True
    return "text", True


def note_for(item):
    """One line on what opens a file that the screen cannot show."""
    name = item["name"].lower()
    ext = os.path.splitext(name)[1]
    if ext in (".22000", ".hc22000"):
        return "crack on a computer with hashcat -m 22000"
    if ext == ".hccapx":
        return "old hashcat format, convert it or use hashcat"
    if ext in CAPTURE_EXT:
        return "open with Wireshark, hashcat, or the handshake app"
    if item["type"] == "hashes":
        return "read with hashcat or john on a computer"
    return "binary file, open it on a computer"


# ---------------------------------------------------------------- sample data
_SAMPLE_LOG = """\
[*] Responder sample session
[*] Listening on 192.168.1.5
[SMB] NTLMv2 request from 192.168.1.23
[SMB] User: LAPTOP\\demo
[SMB] Hash saved to the hashes file
[HTTP] WPAD request from 192.168.1.23
[*] 2 events, session ended
"""

_SAMPLE_SCAN = """\
{
  "subnet": "192.168.1.0/24",
  "hosts": [
    {"ip": "192.168.1.1", "vendor": "Netgear", "open": [80, 443]},
    {"ip": "192.168.1.20", "vendor": "Synology", "open": [22, 80, 445]},
    {"ip": "192.168.1.31", "vendor": "unknown", "open": []}
  ]
}
"""

_SAMPLE_BASE = """\
{
  "known": [
    "home-net  aa:bb:cc:00:11:22  ch 6",
    "guest     aa:bb:cc:00:11:23  ch 11"
  ],
  "saved": "sample"
}
"""


def sample_items(now=None):
    now = now or time.time()
    rows = [
        ("catch", "responder-0412.log", len(_SAMPLE_LOG), 1800, _SAMPLE_LOG),
        ("handshake", "home-ap.pcapng", 184320, 7200, None),
        ("handshake", "home-ap.22000", 412, 7000, None),
        ("scan", "scan-192.168.1.json", len(_SAMPLE_SCAN), 86400, _SAMPLE_SCAN),
        ("apwatch", "baseline.json", len(_SAMPLE_BASE), 172800, _SAMPLE_BASE),
        ("lanwatch", "baseline.json", len(_SAMPLE_BASE), 259200, _SAMPLE_BASE),
    ]
    out = []
    for app, name, size, ago, text in rows:
        typ, viewable = classify(name)
        out.append({"app": app, "name": name, "type": typ, "size": size,
                    "mtime": now - ago, "path": "sample/%s/%s" % (app, name),
                    "text": viewable, "sample": True, "sample_text": text})
    return sort_items(out)


# ---------------------------------------------------------------- discover
def sort_items(items):
    """Grouped by app, newest first inside each app."""
    return sorted(items, key=lambda i: (i["app"].lower(), -i["mtime"]))


def _walk(root, app, out, depth=0):
    try:
        entries = list(os.scandir(root))
    except OSError:                       # missing or permission denied
        return
    for e in entries:
        if len(out) >= MAX_ITEMS:
            return
        if e.name.startswith("."):
            continue
        try:
            if e.is_symlink():
                continue
            if e.is_dir(follow_symlinks=False):
                if depth < MAX_DEPTH:
                    _walk(e.path, app, out, depth + 1)
                continue
            ext = os.path.splitext(e.name.lower())[1]
            if ext not in KNOWN_EXT:
                continue
            st = e.stat(follow_symlinks=False)
        except OSError:
            continue
        typ, viewable = classify(e.name)
        out.append({"app": app, "name": e.name, "type": typ, "size": st.st_size,
                    "mtime": st.st_mtime, "path": e.path, "text": viewable,
                    "sample": False, "sample_text": None})


def _home(home=None):
    return home or os.path.expanduser("~")


def discover(home=None):
    """Scan the LOOT_APPS result folders under `home`. Never raises."""
    home = _home(home)
    out = []
    share = os.path.join(home, ".local", "share")
    try:
        names = sorted(os.listdir(share))
    except OSError:
        names = []
    for n in names:
        p = os.path.join(share, n)
        if n.lower() not in LOOT_APPS or not os.path.isdir(p):
            continue
        _walk(p, n, out)
    apps = os.path.join(home, "apps")
    try:
        names = sorted(os.listdir(apps))
    except OSError:
        names = []
    for n in names:
        if n.lower() not in LOOT_APPS:
            continue
        d = os.path.join(apps, n, "data")
        if os.path.isdir(d):
            _walk(d, n, out)
    return sort_items(out)


def load(home=None):
    """The item list the UI shows. Sample in headless preview."""
    if FAKE:
        if os.environ.get("CP0_LOOT_EMPTY") == "1":    # preview hook for the empty state
            return []
        return sample_items()
    return discover(home)


# ---------------------------------------------------------------- summarize
def apps_of(items):
    seen = []
    for i in items:
        if i["app"] not in seen:
            seen.append(i["app"])
    return seen


def summarize(items):
    """-> ([(app, count, bytes)], total_count, total_bytes), apps alphabetical."""
    per = {}
    for i in items:
        c, s = per.get(i["app"], (0, 0))
        per[i["app"]] = (c + 1, s + i["size"])
    rows = [(a, c, s) for a, (c, s) in sorted(per.items(), key=lambda kv: kv[0].lower())]
    return rows, len(items), sum(i["size"] for i in items)


def filter_items(items, app=None):
    return [i for i in items if app is None or i["app"] == app]


def next_filter(items, cur):
    """Tab order: all -> each app -> all."""
    apps = apps_of(items)
    if not apps:
        return None
    if cur is None:
        return apps[0]
    if cur in apps and apps.index(cur) + 1 < len(apps):
        return apps[apps.index(cur) + 1]
    return None


# ---------------------------------------------------------------- read / delete
def read_text(item, limit=VIEW_LIMIT):
    """Contents of a text item, capped. Sample items return their sample text.
    A file that cannot be read gives a short message, never an exception."""
    if item.get("sample"):
        return (item.get("sample_text") or "")[:limit]
    if not item.get("text"):
        return ""
    try:
        with open(item["path"], "rb") as f:
            raw = f.read(limit + 1)
    except OSError as e:
        return "cannot read this file (%s)" % (e.strerror or "error")
    s = raw[:limit].decode("utf-8", "replace")
    if len(raw) > limit:
        s += "\n... (truncated, file is %s)" % human_size(item["size"])
    return s


def preview_lines(item, n=6, width=42):
    """First few non-empty lines of a text item for the detail screen."""
    out = []
    for ln in read_text(item, 1500).splitlines():
        ln = ln.rstrip()
        if ln:
            out.append(ln[:width])
        if len(out) >= n:
            break
    return out


def delete_item(item, home=None):
    """Delete one picked file. Refuses sample items, headless sample mode, links,
    and anything outside ~/.local/share and ~/apps. -> (ok, message)."""
    if item.get("sample") or FAKE:
        return False, "preview mode, nothing is deleted"
    home = os.path.realpath(_home(home))
    path = item.get("path", "")
    try:
        if os.path.islink(path) or not os.path.isfile(path):
            return False, "not a plain file"
        real = os.path.realpath(path)
        ok_roots = (os.path.join(home, ".local", "share") + os.sep,
                    os.path.join(home, "apps") + os.sep)
        if not real.startswith(ok_roots):
            return False, "outside the result folders"
        os.remove(real)
    except OSError as e:
        return False, "could not delete (%s)" % (e.strerror or "error")
    return True, "deleted %s" % item["name"]


# ---------------------------------------------------------------- flow
_FLOW = {
    ("idle", "browse"): "list",
    ("list", "open"): "detail",
    ("list", "back"): "idle",
    ("detail", "back"): "list",
}


def next_screen(screen, event):
    return _FLOW.get((screen, event), screen)
