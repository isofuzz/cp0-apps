#!/usr/bin/env python3
"""Passive rogue-AP / evil-twin detector.

An evil twin is an access point that advertises the name (SSID) of a network you
trust, so your devices join it instead of the real one. apwatch keeps a baseline
of which BSSIDs (the AP's hardware address) it has seen for each SSID, then flags
a scan result that doesn't fit:

  TWIN        a known SSID is now also on a BSSID you have never seen with it,
              while the trusted BSSID is still around
  IMPOSTOR    a known SSID answers from a new BSSID and the trusted one is gone
  OPEN-CLONE  an open network that uses the name of one you normally see secured

Levels, like sentry: CLEAR, SUSPECT (a new BSSID for a known SSID), ALERT (a
strong open clone of a secured network).

It only listens: a normal Wi-Fi scan through NetworkManager (`nmcli device wifi
list`, no root) sends the usual probe requests every phone sends and nothing
else, on the built-in adapter. It never deauths, never
associates, never creates an AP. Mesh and multi-AP networks look like twins until
you trust their extra BSSIDs (t on the detail screen).

Nothing here draws; main.py and cli.py import it. Headless without CP0_REAL, a
sample scan with one clean network and one evil twin stands in, and no tool runs.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time

_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

SCAN_EVERY = 6.0            # seconds between scans (a scan itself takes ~2-4 s)
STRONG = -65                # dBm: an impostor this loud is close enough to win
LOUDER = 10                 # dB an impostor beats the trusted AP by to count as strong
LEVELS = ("CLEAR", "SUSPECT", "ALERT")


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def mode():
    return "sample" if _fake() else "real"


# ---------------------------------------------------------------- settings
def setting_iface():
    """APWATCH_IFACE: an interface name, or 'auto' to find the Wi-Fi adapter."""
    if cp0 is not None:
        return cp0.setting("APWATCH_IFACE", "auto")
    return os.environ.get("CP0_APWATCH_IFACE") or "auto"


def find_iface():
    want = setting_iface()
    if want and want != "auto":
        return want
    # The NetworkManager-managed Wi-Fi device (usually the built-in wlan0).
    # apwatch scans passively through nmcli, so it needs no monitor adapter.
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "DEVICE,TYPE", "device"],
                             capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            dev, _, typ = line.partition(":")
            if typ == "wifi" and dev:
                return dev
    except Exception:  # noqa: BLE001
        pass
    return None


def data_dir():
    return os.environ.get("APWATCH_DIR") or os.path.expanduser("~/.local/share/apwatch")


# ---------------------------------------------------------------- parsing
def freq_to_channel(f):
    if f == 2484:
        return 14
    if 2412 <= f < 2484:
        return (f - 2407) // 5
    if 5000 <= f < 5900:
        return (f - 5000) // 5
    if 5955 <= f <= 7115:
        return (f - 5950) // 5
    return 0


def parse_iw(text):
    """Parse `iw dev X scan` output into [{bssid, ssid, signal, freq, channel,
    secure}]. secure is True when the AP advertises RSN/WPA, or sets the Privacy
    bit (WEP). Hidden SSIDs come back as ''."""
    aps, cur = [], None
    for line in text.splitlines():
        m = re.match(r"BSS ([0-9a-fA-F:]{17})", line)
        if m:
            cur = {"bssid": m.group(1).lower(), "ssid": "", "signal": -100.0,
                   "freq": 0, "channel": 0, "secure": False}
            aps.append(cur)
            continue
        if cur is None:
            continue
        s = line.strip()
        if s.startswith("freq:"):
            try:
                cur["freq"] = int(float(s.split(":", 1)[1]))
                cur["channel"] = freq_to_channel(cur["freq"])
            except ValueError:
                pass
        elif s.startswith("signal:"):
            m = re.search(r"-?\d+(\.\d+)?", s)
            if m:
                cur["signal"] = float(m.group(0))
        elif s.startswith("SSID:"):
            # iw escapes odd bytes as \xNN; show them as ?
            cur["ssid"] = re.sub(r"\\x[0-9a-fA-F]{2}", "?", s[5:].strip())
        elif s.startswith("RSN:") or s.startswith("WPA:"):
            cur["secure"] = True
        elif s.startswith("capability:") and "Privacy" in s:
            cur["secure"] = True
    return aps


# ---------------------------------------------------------------- baseline
def load_baseline(path=None):
    path = path or os.path.join(data_dir(), "baseline.json")
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_baseline(base, path=None):
    path = path or os.path.join(data_dir(), "baseline.json")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(base, f, indent=1, sort_keys=True)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def learn(base, aps, now=None):
    """Add SSIDs never seen before to the baseline (first sight is trusted: you
    can't tell a twin from the original with no history). Returns the SSIDs added.
    A known SSID on a new BSSID is NOT learned here; that is the detection."""
    now = int(now or time.time())
    added = []
    for ap in aps:
        ssid = ap["ssid"]
        if not ssid:
            continue
        ent = base.get(ssid)
        if ent is None:
            base[ssid] = {"secure": bool(ap["secure"]), "first": now,
                          "bssids": {ap["bssid"]: {"secure": bool(ap["secure"]),
                                                   "channel": ap["channel"],
                                                   "last": now}}}
            added.append(ssid)
        elif ap["bssid"] in ent["bssids"]:
            ent["bssids"][ap["bssid"]]["last"] = now
    return added


def trust(base, ssid, bssid, secure, channel=0, now=None):
    """Accept a BSSID as part of a network (a second mesh node, a new router)."""
    ent = base.setdefault(ssid, {"secure": bool(secure), "first": int(now or time.time()),
                                 "bssids": {}})
    ent["bssids"][bssid] = {"secure": bool(secure), "channel": channel,
                            "last": int(now or time.time())}
    if secure:
        ent["secure"] = True


# ---------------------------------------------------------------- detection
def analyze(base, aps):
    """Compare one scan with the baseline. Returns (level, rows): rows are the APs
    strongest first, each with flag ('' | TWIN | IMPOSTOR | OPEN-CLONE), level,
    trusted (the BSSID it imitates, or ''), trusted_signal and why. Pure: no I/O."""
    by_bssid = {a["bssid"]: a for a in aps}
    rows, worst = [], 0
    for ap in sorted(aps, key=lambda a: -a["signal"]):
        r = dict(ap, flag="", level="CLEAR", trusted="", trusted_signal=None,
                 trusted_channel=0, why="")
        ent = base.get(ap["ssid"]) if ap["ssid"] else None
        if ent and ap["bssid"] not in ent["bssids"]:
            known = sorted(ent["bssids"], key=lambda b: -ent["bssids"][b]["last"])
            visible = [b for b in known if b in by_bssid]
            ref = visible[0] if visible else (known[0] if known else "")
            r["trusted"] = ref
            r["trusted_channel"] = ent["bssids"].get(ref, {}).get("channel", 0)
            if ref in by_bssid:
                r["trusted_signal"] = by_bssid[ref]["signal"]
                r["trusted_channel"] = by_bssid[ref]["channel"]
            opened = ent.get("secure") and not ap["secure"]
            louder = (r["trusted_signal"] is not None
                      and ap["signal"] >= r["trusted_signal"] + LOUDER)
            strong = ap["signal"] >= STRONG or louder
            if opened:
                r["flag"] = "OPEN-CLONE"
                r["why"] = "open, but %s is normally secured" % ap["ssid"]
                r["level"] = "ALERT" if strong else "SUSPECT"
            else:
                r["flag"] = "TWIN" if visible else "IMPOSTOR"
                r["why"] = ("new BSSID for %s, trusted one is %s"
                            % (ap["ssid"], "also in range" if visible else "not in range"))
                r["level"] = "SUSPECT"
            if louder:
                r["why"] += ", and much louder"
            worst = max(worst, LEVELS.index(r["level"]))
        rows.append(r)
    return LEVELS[worst], rows


# ---------------------------------------------------------------- scanning
def _nmcli_split(line):
    r"""Split one `nmcli -t -e yes` line on ':' honouring the \: and \\ escapes."""
    out, cur, i = [], [], 0
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur.append(line[i + 1]); i += 2; continue
        if c == ":":
            out.append("".join(cur)); cur = []; i += 1; continue
        cur.append(c); i += 1
    out.append("".join(cur))
    return out


def parse_nmcli(text):
    """Parse `nmcli -t -f BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY device wifi list`
    into the same shape as parse_iw. SIGNAL is 0-100 quality; convert to an
    approximate dBm. An empty SECURITY column means an open network."""
    aps = []
    for line in text.splitlines():
        if not line.strip():
            continue
        f = _nmcli_split(line)
        if len(f) < 6:
            continue
        bssid, ssid, chan, freq, signal, security = f[0], f[1], f[2], f[3], f[4], f[5]
        try:
            quality = int(signal)
        except ValueError:
            quality = 0
        try:
            freq_mhz = int(freq.split()[0])
        except (ValueError, IndexError):
            freq_mhz = 0
        try:
            channel = int(chan)
        except ValueError:
            channel = freq_to_channel(freq_mhz)
        aps.append({"bssid": bssid.lower(), "ssid": ssid,
                    "signal": quality / 2.0 - 100.0, "freq": freq_mhz,
                    "channel": channel, "secure": bool(security.strip())})
    return aps


def _run_scan(iface, raw):
    """One passive Wi-Fi scan through NetworkManager (nmcli). No root, no monitor
    mode, no interface reconfiguration. Returns (aps, error)."""
    cmd = ["nmcli", "-t", "-e", "yes", "-f",
           "BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY",
           "device", "wifi", "list", "--rescan", "yes"]
    if iface:
        cmd += ["ifname", iface]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except Exception as e:  # noqa: BLE001
        return [], "%s: %s" % (type(e).__name__, e)
    if p.returncode != 0:
        err = (p.stderr or p.stdout).strip().splitlines()[-1:] or ["scan failed"]
        return [], err[0]
    raw[:] = p.stdout.splitlines()[-400:]
    return parse_nmcli(p.stdout), ""


# ---------------------------------------------------------------- sample data
SAMPLE_IW = """\
BSS a4:2b:b0:11:22:33(on wlan1) -- associated
\tfreq: 5180
\tsignal: -52.00 dBm
\tSSID: HomeNet
\tRSN:\t * Version: 1
BSS a4:2b:b0:11:22:34(on wlan1)
\tfreq: 2437
\tsignal: -48.00 dBm
\tSSID: HomeNet
\tRSN:\t * Version: 1
BSS 02:9a:3c:5e:71:08(on wlan1)
\tfreq: 2437
\tcapability: ESS (0x0421)
\tsignal: -34.00 dBm
\tSSID: HomeNet
BSS 10:da:43:b6:ee:70(on wlan1)
\tfreq: 2412
\tsignal: -71.00 dBm
\tSSID: Neighbor-2G
\tRSN:\t * Version: 1
BSS 3c:37:86:db:17:fc(on wlan1)
\tfreq: 2462
\tcapability: ESS Privacy (0x0411)
\tsignal: -80.00 dBm
\tSSID: CornerCafe
\tWPA:\t * Version: 1
"""

# What the owner has seen before: HomeNet on its two radios, secured.
SAMPLE_BASE = {
    "HomeNet": {"secure": True, "first": 1700000000, "bssids": {
        "a4:2b:b0:11:22:33": {"secure": True, "channel": 36, "last": 1700000500},
        "a4:2b:b0:11:22:34": {"secure": True, "channel": 6, "last": 1700000500}}},
}


def sample_scan(jitter=0):
    aps = parse_iw(SAMPLE_IW)
    for a in aps:
        a["signal"] += jitter
    return aps


# ---------------------------------------------------------------- watcher
class Watcher:
    """Scans on a thread, keeps the baseline, exposes status() to the GUI."""

    def __init__(self):
        self.fake = _fake()
        self.iface = None if self.fake else find_iface()
        self.base = json.loads(json.dumps(SAMPLE_BASE)) if self.fake else load_baseline()
        self.learning = not self.base
        self.rows, self.level, self.err = [], "CLEAR", ""
        self.save_err = ""       # the baseline couldn't be written (kept in memory only)
        self.raw, self.scans, self.last = [], 0, 0.0
        self._lock = threading.Lock()
        self._stop = False
        self._wake = threading.Event()

    def start(self):
        self._stop = False
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        n = 0
        while not self._stop:
            if self.fake:
                aps, err = sample_scan((-1, 0, 1, 0)[n % 4]), ""
                self.raw = SAMPLE_IW.splitlines()
            elif not self.iface:
                aps, err = [], "no wi-fi adapter (set APWATCH_IFACE)"
            else:
                aps, err = _run_scan(self.iface, self.raw)
            n += 1
            with self._lock:
                if not err:
                    # judge against the baseline as it stood, then learn new SSIDs
                    self.level, self.rows = analyze(self.base, aps)
                    if not self.fake and learn(self.base, aps):
                        self._saved(save_baseline(self.base))
                    self.learning = False
                self.err = err
                self.scans += 1
                self.last = time.time()
            self._wake.wait(SCAN_EVERY if not err else 10)
            self._wake.clear()

    def status(self):
        with self._lock:
            return {"level": self.level, "rows": list(self.rows), "err": self.err,
                    "scans": self.scans, "learning": self.learning,
                    "iface": self.iface, "mode": mode(), "save_err": self.save_err}

    def _saved(self, ok):
        self.save_err = "" if ok else \
            "baseline not saved (%s not writable); kept until exit" % data_dir()
        return ok

    def trust(self, row):
        """Trust one BSSID. Returns False (and keeps the previous baseline) if
        it can't be saved."""
        with self._lock:
            before = json.loads(json.dumps(self.base))
            trust(self.base, row["ssid"], row["bssid"], row["secure"], row["channel"])
            if not self.fake and not self._saved(save_baseline(self.base)):
                self.base = before
                return False
            self.level, self.rows = analyze(self.base, [r for r in self.rows])
            return True

    def stop(self):
        self._stop = True
        self._wake.set()


if __name__ == "__main__":
    lvl, rows = analyze(SAMPLE_BASE, sample_scan())
    print(lvl)
    for r in rows:
        print(r["bssid"], r["ssid"], r["signal"], r["flag"])
