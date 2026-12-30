#!/usr/bin/env python3
"""wardrive backend: radios, GPS, the run log, history, watchlist and exports.

Logs the networks around you as you move, each tagged with where you heard it,
into a WiGLE CSV (https://wigle.net) plus a GPX track and a KML map. It uses
whatever is plugged in, all at once:

  GPS        gpsd (any receiver it manages: a GPS cap, a USB GPS puck...) or a
             USB GPS that serialdev recognises (u-blox, PL2303), read raw at its
             table baud. With no GPS it still counts networks.
  Wi-Fi      every adapter: external ones scan fast (2.4 + 5 GHz), the onboard
             radio scans more slowly so the network link stays up.
  Bluetooth  the onboard radio, listening for BLE advertisements.
  nRF52840   a USB dongle flashed for BLE or 802.15.4 sniffing, if present.

Passive: it only hears what devices already broadcast. It never connects,
deauthenticates or captures handshakes.

Opt-out: a Wi-Fi network whose SSID ends in "_nomap" (the opt-out Google
introduced and WiGLE honours) is not logged at all: not in the CSV, GPX/KML,
note, history or upload. If its name only shows after it was logged hidden,
its rows are taken out again at finish() and it is dropped from the history.

Crash safe: observations are appended to `<run>.csv.part` as they happen and
synced to disk every few seconds, so a power cut costs seconds, not the run. An
unfinished run is offered for resume next time, or finished automatically.

Files (in ~/.local/share/wardrive, WARDRIVE_DATA overrides):
  wardrive-YYYYMMDD-HHMMSS.csv    WiGLE CSV, upload it at wigle.net
  wardrive-YYYYMMDD-HHMMSS.gpx    the route you took
  wardrive-YYYYMMDD-HHMMSS.kml    networks + route, for Google Earth / My Maps
  wardrive-YYYYMMDD-HHMMSS.json   the run's summary
  .history.sqlite                 every network you have ever logged

Settings (cp0.setting, ~/.config/cp0/settings):
  WARDRIVE_UNITS=imperial         miles and mph (default: metric)
  WARDRIVE_EXPORT_DIR=~/notes-outbox/... also write a note + map for each run there
                                  (the notes outbox: cp0-notes ships it to the vault)
  WARDRIVE_BLE=0                  start with Bluetooth off
  WARDRIVE_ALERT_SOUND=0          watchlist hits flash but don't beep
WiGLE upload needs an API name + token: `cp0-secret set wigle` with the value
`APINAME:APITOKEN` (wigle.net, Account, API token). Never automatic.

Nothing here draws; main.py imports it. Under the headless preview (or
CP0_FAKE=1) a simulated drive stands in and nothing touches your real data.
"""
import base64
import calendar
import glob
import html
import json
import math
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import xml.sax.saxutils as sx
from collections import deque

_HERE = os.path.dirname(os.path.abspath(__file__))
_SDK = os.path.join(_HERE, "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.append(_SDK)

import mt7612u as mt  # noqa: E402  shared iw scan + parse

try:
    import nrf52840 as _dongle  # noqa: E402
except Exception:  # noqa: BLE001
    _dongle = None
try:
    import blescan  # noqa: E402
except Exception:  # noqa: BLE001
    blescan = None
try:
    import serialdev  # noqa: E402  USB id table: which tty is a GPS
except Exception:  # noqa: BLE001
    serialdev = None
try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

VERSION = "2.0"
_DN = subprocess.DEVNULL


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


FAKE = _fake()


def setting(name, default=None):
    key = "WARDRIVE_" + name
    if cp0 is not None:
        try:
            v = cp0.setting(key)
            if v not in (None, ""):
                return v
        except Exception:  # noqa: BLE001
            pass
    return os.environ.get("CP0_" + key) or os.environ.get(key) or default


def data_dir():
    d = os.environ.get("WARDRIVE_DATA")
    if not d:
        if FAKE:          # the demo never touches real runs or history
            d = os.path.join(tempfile.gettempdir(), "wardrive-demo-%d" % os.getuid())
        else:
            d = os.path.expanduser("~/.local/share/wardrive")
    os.makedirs(d, exist_ok=True)
    return d


def imperial():
    units = setting("UNITS") or (cp0.setting("UNITS") if cp0 is not None else None) or "metric"
    return units.lower().startswith("imp")


def fmt_dist(m):
    if imperial():
        mi = m / 1609.344
        return ("%.0f ft" % (m * 3.28084)) if mi < 0.1 else ("%.1f mi" % mi)
    return ("%.0f m" % m) if m < 1000 else ("%.1f km" % (m / 1000.0))


def fmt_speed(ms):
    if ms is None:
        return "—"
    return ("%.0f mph" % (ms * 2.23694)) if imperial() else ("%.0f km/h" % (ms * 3.6))


def fmt_dur(s):
    s = int(max(0, s))
    if s < 3600:
        return "%d:%02d" % (s // 60, s % 60)
    return "%d:%02d:%02d" % (s // 3600, (s // 60) % 60, s % 60)


def haversine(a_lat, a_lon, b_lat, b_lon):
    r = 6371008.8
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lon - a_lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


def auth_class(net):
    """'open' | 'wep' | 'wpa' for Wi-Fi, else the radio type in lower case."""
    t = net.get("type", "WIFI")
    if t != "WIFI":
        return "ble" if t == "BLE" else "other"
    a = (net.get("auth") or "").upper()
    if "WPA" in a or "RSN" in a or "SAE" in a or "OWE" in a:
        return "wpa"
    if "WEP" in a:
        return "wep"
    return "open"


def _run(argv, timeout=8):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except Exception:  # noqa: BLE001
        return 1, "", ""


# ================================================================ simulated drive
# A loop through a made-up neighbourhood for previews and self-tests: networks
# sit at fixed spots and are heard when the "car" passes within range.
_CENTER = (37.7710, -122.4310)
_LOOP_R = 0.0045                 # degrees of latitude, ~500 m
_FAKE_SPEED = 26.0               # m/s on the loop
_SSIDS = ["NETGEAR41", "xfinitywifi", "Linksys02471", "SpectrumSetup-91", "ATT8kR3c",
          "TP-Link_5G_7A10", "Verizon_9XKQ4", "HP-Print-3E-LaserJet", "DIRECT-roku-118",
          "Pretty Fly for a WiFi", "Bill Wi the Science Fi", "eero", "Starbucks WiFi",
          "Google Nest", "", "", "CenturyLink5521", "MySpectrumWiFi20-2G", "Tesla Model 3",
          "Bus 22 Free WiFi", "ORBI77", "Galaxy A52 3F1C", "iPhone", "Ring-4c2a",
          "SmartLife-2B41", "Library Guest", "cafe-guest", "BELL123", "UCSF-Guest"]
_AUTHS = ["[WPA2-PSK-CCMP][ESS]"] * 12 + ["[WPA2-PSK-CCMP][WPA3-SAE][ESS]"] * 4 + \
         ["[ESS]"] * 2 + ["[WEP][ESS]"] + ["[WPA2-EAP-CCMP][ESS]"]
_BLE_NAMES = ["", "", "", "JBL Flip 5", "Tile", "WH-1000XM4", "Galaxy Buds2", "", "LE-Bose",
              "Fitbit Charge", "[TV] Samsung", "", "Govee_H6159"]


def _fake_pos(t):
    """Lat, lon, speed (m/s) and heading of the simulated car at time t."""
    circ = 2 * math.pi * _LOOP_R * 111320.0
    th = (t * _FAKE_SPEED / circ) * 2 * math.pi
    lat = _CENTER[0] + _LOOP_R * math.sin(th)
    lon = _CENTER[1] + _LOOP_R * 1.27 * math.cos(th)
    return lat, lon, _FAKE_SPEED, (math.degrees(th) + 90) % 360


class _FakeWorld:
    def __init__(self, seed=7):
        rnd = random.Random(seed)
        self.wifi, self.ble = [], []
        for i in range(170):
            th = rnd.uniform(0, 2 * math.pi)
            rr = _LOOP_R * rnd.uniform(0.75, 1.25)
            lat = _CENTER[0] + rr * math.sin(th)
            lon = _CENTER[1] + rr * 1.27 * math.cos(th)
            mac = "%02x:%02x:%02x:%02x:%02x:%02x" % (
                rnd.choice([0x10, 0x3c, 0x2c, 0x38, 0xec, 0xf4, 0x9c, 0xb0]),
                rnd.randrange(256), rnd.randrange(256), rnd.randrange(256),
                rnd.randrange(256), i)
            ssid = rnd.choice(_SSIDS)
            if ssid and rnd.random() < 0.5:
                ssid = "%s-%02X" % (ssid, rnd.randrange(256)) if len(ssid) < 18 else ssid
            ch = rnd.choice([1, 6, 11, 1, 6, 11, 36, 44, 149, 157])
            self.wifi.append({"mac": mac, "ssid": ssid, "auth": rnd.choice(_AUTHS),
                              "channel": ch, "lat": lat, "lon": lon,
                              "tx": rnd.uniform(-38, -28), "type": "WIFI"})
        for i in range(45):
            th = rnd.uniform(0, 2 * math.pi)
            rr = _LOOP_R * rnd.uniform(0.9, 1.1)
            self.ble.append({"mac": "%02x:%02x:%02x:%02x:%02x:%02x" % (
                rnd.choice([0x4a, 0x7c, 0xd2, 0xe5]), rnd.randrange(256), rnd.randrange(256),
                rnd.randrange(256), rnd.randrange(256), i),
                "ssid": rnd.choice(_BLE_NAMES), "auth": "Misc [LE]", "channel": 0,
                "lat": _CENTER[0] + rr * math.sin(th),
                "lon": _CENTER[1] + rr * 1.27 * math.cos(th),
                "tx": rnd.uniform(-50, -42), "type": "BLE", "addr_type": "random"})
        # Watchlist examples, placed just ahead of the start of the loop.
        a, b = _fake_pos(6.0), _fake_pos(11.0)
        self.wifi.append({"mac": "b4:1e:52:3a:9f:21", "ssid": "Flock-3A9F21",
                          "auth": "[WPA2-PSK-CCMP][ESS]", "channel": 6, "lat": a[0] + 0.0002,
                          "lon": a[1], "tx": -34, "type": "WIFI"})
        self.ble.append({"mac": "c8:3f:21:0a:22:7c", "ssid": "Penguin-4821937560",
                         "auth": "Misc [LE]", "channel": 0, "lat": b[0], "lon": b[1],
                         "tx": -40, "type": "BLE", "addr_type": "public"})

    def hear(self, kind, rng):
        lat, lon, _, _ = _fake_pos(time.time() - _T0)
        out = []
        for n in (self.wifi if kind == "wifi" else self.ble):
            d = haversine(lat, lon, n["lat"], n["lon"])
            if d > rng or rng_drop(d, rng):
                continue
            rssi = int(n["tx"] - 22 * math.log10(max(d, 4.0) / 4.0) + random.randint(-3, 3))
            row = {k: n[k] for k in ("mac", "ssid", "auth", "channel", "type")}
            row["rssi"] = max(-98, rssi)
            if n["type"] == "BLE":
                row["addr_type"] = n.get("addr_type", "random")
                row["name"] = n["ssid"]
            out.append(row)
        return out


def rng_drop(d, rng):
    return random.random() < (d / rng) ** 3 * 0.6


_T0 = time.time()
_WORLD = None


def _world():
    global _WORLD
    if _WORLD is None:
        _WORLD = _FakeWorld()
    return _WORLD


def demo_seed():
    """Simulation only: a throwaway data folder holding one earlier run, so the
    demo has history ("new" counts) and a past run to open. Removed on exit."""
    if not FAKE or os.environ.get("WARDRIVE_DATA"):
        return None
    import atexit
    d = tempfile.mkdtemp(prefix="wardrive-demo-")
    os.environ["WARDRIVE_DATA"] = d
    atexit.register(shutil.rmtree, d, True)
    w = _world()
    t0 = time.time() - 2 * 86400
    h = History()
    run = Run(new_run_id(t0), history=h, gps_label="demo")
    run.open()
    seen = sorted(w.wifi[::3] + w.ble[::4],
                  key=lambda n: math.atan2(n["lat"] - _CENTER[0], n["lon"] - _CENTER[1]))
    for i, n in enumerate(seen):
        fix = {"lat": n["lat"] + 0.0002, "lon": n["lon"], "alt": 20.0, "acc": 5.0,
               "speed": 12.0}
        run.ingest([{"mac": n["mac"], "ssid": n["ssid"], "auth": n["auth"],
                     "channel": n["channel"], "rssi": -71 + (i % 9), "type": n["type"]}],
                   fix, now=t0 + i * 6)
    run.ended = t0 + len(seen) * 6
    run.finish(export_dir="")
    h.close()
    return d


# ================================================================ GPS
_NMEA_RE = re.compile(r"\$G[PNLAB](GGA|RMC),")


def _nmea_latlon(field_lat, hemi_lat, field_lon, hemi_lon):
    def dm(v, deg_len):
        if not v:
            return None
        try:
            return float(v[:deg_len]) + float(v[deg_len:]) / 60.0
        except ValueError:
            return None
    la, lo = dm(field_lat, 2), dm(field_lon, 3)
    if la is None or lo is None:
        return None
    return (-la if hemi_lat == "S" else la, -lo if hemi_lon == "W" else lo)


def _gpsd_active():
    """gpsd answering on its port: started by systemd, by its socket unit, or
    by gpsdctl when a USB GPS was plugged in."""
    import socket
    try:
        with socket.create_connection(("127.0.0.1", 2947), timeout=0.5):
            return True
    except OSError:
        return False


def _serial_candidates():
    """[(port, baud)] of USB serial ports that are a GPS (serialdev's table: u-blox
    pucks, PL2303), best first. Bare CP210x/CH340 bridges are not on it: those
    are mesh nodes as often as GPSes, and opening one resets an ESP32. The Pi's
    own UARTs are left alone too (a GPS wired there goes through gpsd, read first)."""
    if serialdev is None:
        return []
    try:
        return [(p["by_id"] or p["dev"], p.get("baud") or 9600) for p in serialdev.find_all("gps")]
    except Exception:  # noqa: BLE001
        return []


def gps_source():
    """('gpsd'|'serial'|'demo'|'none', port). Never opens a port."""
    if FAKE:
        return ("demo", None)
    if shutil.which("gpspipe") and _gpsd_active():
        return ("gpsd", None)
    c = _serial_candidates()
    return ("serial", c[0][0]) if c else ("none", None)


class Gps:
    """The latest fix, read in the background. fix() -> None or
    {lat, lon, alt, sats, mode (2/3), speed m/s, acc m, t}. A fix older than
    STALE seconds counts as lost."""
    STALE = 8.0

    def __init__(self):
        self.source, self.port = gps_source()
        self.baud = 9600            # serial: the table's baud for self.port
        self.receivers = None       # gpsd: how many receivers it has (None = not told yet)
        self._fix = None
        self._sats = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._proc = None

    def start(self):
        threading.Thread(target=self._supervise, daemon=True).start()

    def _supervise(self):
        """Run the reader for the current source; if there is none, or it
        drops (a receiver unplugged), look again every few seconds."""
        while not self._stop.is_set():
            fn = {"demo": self._fake_loop, "gpsd": self._gpsd_loop,
                  "serial": self._serial_loop}.get(self.source)
            if fn:
                fn()
            if self._stop.wait(3.0):
                break
            self.source, self.port = gps_source()

    def fix(self):
        with self._lock:
            f = self._fix
        if not f or time.time() - f["t"] > self.STALE:
            return None
        return dict(f)

    def sats(self):
        return self._sats

    def _set(self, lat, lon, alt=None, mode=2, speed=None, acc=None):
        with self._lock:
            self._fix = {"lat": lat, "lon": lon, "alt": alt, "sats": self._sats,
                         "mode": mode, "speed": speed, "acc": acc, "t": time.time()}

    def _gpsd_loop(self):
        try:
            self._proc = subprocess.Popen(["gpspipe", "-w"], stdout=subprocess.PIPE,
                                          stderr=_DN, text=True)
        except Exception:  # noqa: BLE001
            return
        for line in self._proc.stdout:
            if self._stop.is_set():
                break
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            cls = obj.get("class")
            if cls == "DEVICES":
                self.receivers = len(obj.get("devices") or [])
            elif cls == "DEVICE":
                if obj.get("activated") == 0 or "deactivated" in str(obj.get("activated", "")):
                    self.receivers = max(0, (self.receivers or 1) - 1)
                else:
                    self.receivers = (self.receivers or 0) + 1
            elif cls == "SKY":
                sats = obj.get("satellites") or []
                used = [s for s in sats if s.get("used")]
                if "uSat" in obj:
                    self._sats = obj["uSat"]
                elif sats:
                    self._sats = len(used)
            elif cls == "TPV":
                if obj.get("mode", 1) >= 2 and "lat" in obj and "lon" in obj:
                    acc = obj.get("eph")
                    if acc is None and "epx" in obj and "epy" in obj:
                        acc = max(obj["epx"], obj["epy"])
                    self._set(obj["lat"], obj["lon"], obj.get("altMSL", obj.get("alt")),
                              obj.get("mode", 2), obj.get("speed"), acc)
                elif obj.get("mode", 1) < 2:
                    with self._lock:
                        self._fix = None

    def _serial_loop(self):
        self.baud = dict(_serial_candidates()).get(self.port, 9600)
        ser = None
        try:
            import serial
            ser = serial.Serial(self.port, self.baud, timeout=1)
            quiet = [0.0]

            def lines():                # stop after 10 s of silence; _supervise re-picks
                while not self._stop.is_set():
                    ln = ser.readline()
                    if ln:
                        quiet[0] = 0.0
                        yield ln.decode("ascii", "replace")
                    else:
                        quiet[0] += 1.0
                        if quiet[0] >= 10.0:
                            return
            reader = lines()
        except Exception:  # noqa: BLE001
            try:
                reader = open(self.port, "r", errors="replace")
            except OSError:
                return
        try:
            self._parse_nmea(reader)
        except Exception:  # noqa: BLE001  unplugged mid-read: _supervise looks again
            pass
        finally:
            for h in (ser, reader):
                try:
                    h.close()
                except Exception:  # noqa: BLE001
                    pass

    def _parse_nmea(self, reader):
        alt, hdop, speed = None, None, None
        for line in reader:
            if self._stop.is_set():
                break
            if not _NMEA_RE.match(line):
                continue
            p = line.strip().split("*")[0].split(",")
            try:
                if p[0].endswith("GGA") and len(p) > 9:
                    self._sats = int(p[7]) if p[7].isdigit() else self._sats
                    hdop = float(p[8]) if p[8] else None
                    alt = float(p[9]) if p[9] else None
                    if p[6] in ("", "0"):
                        with self._lock:
                            self._fix = None
                elif p[0].endswith("RMC") and len(p) > 7 and p[2] == "A":
                    ll = _nmea_latlon(p[3], p[4], p[5], p[6])
                    speed = float(p[7]) * 0.514444 if p[7] else None
                    if ll:
                        self._set(ll[0], ll[1], alt, 3 if alt is not None else 2, speed,
                                  hdop * 5.0 if hdop else None)
            except (ValueError, IndexError):
                continue

    def _fake_loop(self):
        self._sats = 9
        while not self._stop.is_set():
            lat, lon, spd, _ = _fake_pos(time.time() - _T0)
            self._set(lat, lon, 18.0, 3, spd, 4.0)
            self._stop.wait(0.5)

    def stop(self):
        self._stop.set()
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:  # noqa: BLE001
                pass


# ================================================================ radios
def wifi_ifaces():
    """[{iface, driver, kind 'external'|'onboard'}], external adapters first."""
    if FAKE:
        return [{"iface": "wlan1", "driver": "mt76x2u", "kind": "external"},
                {"iface": "wlan0", "driver": "brcmfmac", "kind": "onboard"}]
    out = []
    for path in sorted(glob.glob("/sys/class/net/*")):
        iface = os.path.basename(path)
        if not os.path.isdir(os.path.join(path, "wireless")):
            continue
        try:
            drv = os.path.basename(os.readlink(os.path.join(path, "device", "driver")))
        except OSError:
            continue
        onboard = drv in ("brcmfmac", "brcmsmac") or "sdio" in os.path.realpath(
            os.path.join(path, "device"))
        out.append({"iface": iface, "driver": drv, "kind": "onboard" if onboard else "external"})
    out.sort(key=lambda d: 0 if d["kind"] == "external" else 1)
    return out


_SUDO_OK = None


def _sudo_ok():
    global _SUDO_OK
    if _SUDO_OK is None:
        rc, _, _ = _run(["sudo", "-n", "true"], timeout=4)
        _SUDO_OK = rc == 0
    return _SUDO_OK


def _nmcli_auth(sec):
    sec = (sec or "").strip()
    if not sec or sec == "--":
        return "[ESS]"
    parts = []
    for tok in sec.split():
        tok = tok.upper()
        if tok == "WPA3":
            parts.append("[WPA3-SAE]")
        elif tok in ("WPA1", "WPA"):
            parts.append("[WPA-PSK]")
        elif tok == "WPA2":
            parts.append("[WPA2-PSK-CCMP]")
        elif tok == "802.1X":
            parts.append("[WPA2-EAP]")
        elif tok == "WEP":
            parts.append("[WEP]")
        elif tok == "OWE":
            parts.append("[OWE]")
    return "".join(parts) + "[ESS]"


def nmcli_scan(iface):
    """Scan through NetworkManager (no root). Used when sudo isn't available."""
    cmd = ["nmcli", "-t", "-e", "yes", "-f", "BSSID,SSID,CHAN,SIGNAL,SECURITY",
           "device", "wifi", "list", "--rescan", "yes", "ifname", iface]
    rc, out, _ = _run(cmd, timeout=30)
    if rc != 0:
        return []
    import wifiscan
    nets = []
    for line in out.splitlines():
        f = wifiscan._nmcli_split(line)
        if len(f) < 5 or not f[0]:
            continue
        try:
            q = int(f[3])
        except ValueError:
            q = 0
        try:
            ch = int(f[2])
        except ValueError:
            ch = 0
        nets.append({"bssid": f[0].lower(), "ssid": f[1], "channel": ch,
                     "rssi": int(q / 2 - 100), "auth": _nmcli_auth(f[4])})
    return nets


class _Source:
    """A background scanner thread. Subclasses implement scan_once()."""
    key, label, gap = "src", "source", 2.0

    def __init__(self, sink):
        self.sink = sink
        self.error = None
        self.scans = 0
        self.last = 0
        self.ok = True
        self._stop = threading.Event()
        self._t = None

    def start(self):
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()

    def _loop(self):
        self.setup()
        while not self._stop.is_set():
            t0 = time.time()
            try:
                rows = self.scan_once() or []
                self.error = None
            except Exception as e:  # noqa: BLE001  a radio hiccup never stops the run
                rows, self.error = [], str(e)[:80]
            self.scans += 1
            self.last = len(rows)
            if rows:
                self.sink(self.key, rows)
            self._stop.wait(max(0.2, self.gap - (time.time() - t0)))
        self.teardown()

    def setup(self):
        pass

    def teardown(self):
        pass

    def scan_once(self):
        return []

    def stop(self):
        self._stop.set()


class WifiSource(_Source):
    def __init__(self, sink, iface, kind, gap):
        super().__init__(sink)
        self.iface, self.kind, self.gap = iface, kind, gap
        self.key = "wifi:" + iface
        self.label = ("ext %s" if kind == "external" else "onboard %s") % iface

    def setup(self):
        # it may have been left in monitor mode; but never bounce a USB adapter
        # that is the uplink (default route), that would drop the link and SSH
        if (not FAKE and self.kind == "external" and _sudo_ok()
                and self.iface != mt.default_route_iface()):
            mt.prep_managed(self.iface)

    def scan_once(self):
        if FAKE:
            if self.kind == "onboard" and random.random() < 0.5:
                return []
            raw = _world().hear("wifi", 230 if self.kind == "external" else 150)
            return raw
        nets = mt.scan(self.iface, prep=False) if _sudo_ok() else nmcli_scan(self.iface)
        return [{"mac": n["bssid"].lower(), "ssid": n.get("ssid") or "",
                 "auth": n.get("auth") or "[ESS]", "channel": n.get("channel") or 0,
                 "rssi": int(n.get("rssi", -100)), "type": "WIFI"} for n in nets]


class BleSource(_Source):
    key, label, gap = "ble", "bluetooth", 2.0

    def __init__(self, sink):
        super().__init__(sink)
        self._sc = None

    def setup(self):
        if FAKE:
            return
        self._sc = blescan.Scanner() if blescan else None
        if not self._sc or not self._sc.start():
            self.error = (self._sc.error if self._sc else "no BlueZ") or "BlueZ unavailable"
            self.ok = False
            self._stop.set()

    def teardown(self):
        if self._sc:
            self._sc.stop()

    def scan_once(self):
        if FAKE:
            return _world().hear("ble", 90)
        now = time.time()
        rows = []
        for d in self._sc.snapshot():
            if now - d.get("last_seen", 0) > self.gap + 1.0 or d.get("rssi") is None:
                continue
            name = d.get("name") or ""
            if name.replace("-", ":").lower() == d["address"].lower():
                name = ""           # BlueZ's alias for a nameless device is its address
            rows.append({"mac": d["address"].lower(), "ssid": name,
                         "auth": "Misc [LE]", "channel": 0, "rssi": int(d["rssi"]),
                         "type": "BLE", "addr_type": d.get("addr_type") or "",
                         "name": name, "mfg": d.get("mfg") or {},
                         "uuids": d.get("uuids") or [],
                         "service_data": d.get("service_data") or {}})
        return rows


def dongle_source():
    """('ble'|'zigbee', tool) when an nRF52840 dongle is plugged in and flashed
    to a mode wardrive can map, else (None, None). Never raises."""
    if _dongle is None or FAKE:
        return (None, None)
    try:
        if not _dongle.present():
            return (None, None)
        m = _dongle.mode()
        info = _dongle.mode_info(m) if m else None
    except Exception:  # noqa: BLE001
        return (None, None)
    if m in ("ble", "zigbee") and info:
        return (m, info["tool"])
    return (None, None)


class DongleSource(_Source):
    gap = 0.5

    def __init__(self, sink, mode):
        super().__init__(sink)
        self.mode = mode
        self.key = "dongle"
        self.label = "nRF52840 %s" % ("BLE" if mode == "ble" else "802.15.4")
        self._buf, self._lock = [], threading.Lock()

    def setup(self):
        threading.Thread(target=self._capture, daemon=True).start()

    def _capture(self):
        while not self._stop.is_set():
            try:
                gen = (_dongle.capture_ble(cancel=self._stop) if self.mode == "ble"
                       else _dongle.capture_dot15(cancel=self._stop))
                for p in gen:
                    row = self._row(p)
                    if row:
                        with self._lock:
                            self._buf.append(row)
                    if self._stop.is_set():
                        return
            except Exception as e:  # noqa: BLE001
                self.error = str(e)[:80]
                self._stop.wait(5)

    def _row(self, p):
        if self.mode == "ble":
            if not p.addr:
                return None
            return {"mac": p.addr.lower(), "ssid": p.name or "", "auth": "Misc [LE]",
                    "channel": p.channel or 0, "rssi": p.rssi if p.rssi is not None else -100,
                    "type": "BLE", "name": p.name or ""}
        ch = p.channel or 0
        return {"mac": "15.4:%02d:%s" % (ch, p.frame_type), "ssid": "802.15.4 %s" % p.frame_type,
                "auth": "[802.15.4]", "channel": ch,
                "rssi": p.rssi if p.rssi is not None else -100, "type": "802.15.4"}

    def scan_once(self):
        with self._lock:
            out, self._buf = self._buf, []
        return out


class Radios:
    """Every scanner that can run right now, feeding one queue. drain() hands
    the main loop whatever was heard since the last call."""

    def __init__(self, ble=True):
        self._q = deque()
        self._lock = threading.Lock()
        self.sources = []
        ifs = wifi_ifaces()
        has_ext = any(i["kind"] == "external" for i in ifs)
        for i in ifs:
            if i["kind"] == "external":
                gap = 0.5 if FAKE else 1.0
            else:
                gap = (1.2 if FAKE else (10.0 if has_ext else 4.0))
            self.sources.append(WifiSource(self._sink, i["iface"], i["kind"], gap))
        if ble and (FAKE or blescan is not None):
            self.sources.append(BleSource(self._sink))
        dm, _tool = dongle_source()
        if dm:
            self.sources.append(DongleSource(self._sink, dm))

    def _sink(self, key, rows):
        with self._lock:
            self._q.append((key, rows))

    def start(self):
        for s in self.sources:
            s.start()

    def drain(self):
        with self._lock:
            out = list(self._q)
            self._q.clear()
        rows = []
        for _k, r in out:
            rows.extend(r)
        return rows

    def stop(self):
        for s in self.sources:
            s.stop()

    def status(self):
        return [{"key": s.key, "label": s.label, "ok": s.ok and not s.error,
                 "error": s.error, "scans": s.scans, "last": s.last} for s in self.sources]


def hardware(ble=True):
    """What's plugged in, for the setup screen and `cli.py state`."""
    src, port = gps_source()
    ifs = wifi_ifaces()
    dm, tool = dongle_source()
    return {"gps": src, "gps_port": port, "wifi": ifs,
            "ble": bool(FAKE or (blescan is not None and blescan.available())),
            "ble_on": bool(ble), "dongle": dm, "dongle_tool": tool,
            "root": True if FAKE else _sudo_ok()}


# ================================================================ watchlist
class Watch:
    """Flags devices worth knowing about. Built-in signatures come from the
    findcam app (Flock Safety ALPR cameras, ShotSpotter / Raven gunshot sensors,
    camera setup networks) when it is installed beside this app; your own list
    is ~/.config/wardrive/watchlist.txt, one rule per line:
        ssid <regex>     a Wi-Fi network name
        name <regex>     a Bluetooth device name
        mac  <prefix>    an address or its first bytes, e.g. b4:1e:52
    """

    def __init__(self, path=None):
        self.path = path or os.path.expanduser("~/.config/wardrive/watchlist.txt")
        self.fc = None
        try:
            fc_dir = os.path.join(_HERE, "..", "findcam")
            if os.path.isdir(fc_dir) and fc_dir not in sys.path:
                sys.path.append(fc_dir)
            import findcam as fc
            self.fc = fc
        except Exception:  # noqa: BLE001
            self.fc = None
        self.rules = self._load()

    def _load(self):
        rules = []
        try:
            with open(self.path) as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    kind, _, val = line.partition(" ")
                    val = val.strip()
                    if not val:
                        continue
                    kind = kind.lower()
                    if kind in ("ssid", "name"):
                        try:
                            rules.append((kind, re.compile(val, re.I), line))
                        except re.error:
                            continue
                    elif kind == "mac":
                        rules.append(("mac", val.lower().replace("-", ":"), line))
        except OSError:
            pass
        return rules

    @property
    def builtin(self):
        return self.fc is not None

    def check(self, r):
        """-> None or {'level': 'alert'|'flag', 'label', 'why'}."""
        mac = r["mac"]
        for kind, val, line in self.rules:
            if kind == "mac" and mac.startswith(val):
                return {"level": "alert", "label": "your watchlist", "why": line}
            if kind == "ssid" and r.get("type") == "WIFI" and r.get("ssid") and val.search(r["ssid"]):
                return {"level": "alert", "label": "your watchlist", "why": line}
            if kind == "name" and r.get("type") == "BLE" and r.get("ssid") and val.search(r["ssid"]):
                return {"level": "alert", "label": "your watchlist", "why": line}
        if not self.fc:
            return None
        fc = self.fc
        if r.get("type") == "WIFI":
            dev = {"mac": mac, "kind": "ap", "ssid": r.get("ssid") or ""}
        elif r.get("type") == "BLE":
            dev = {"mac": mac, "kind": "ble", "random": r.get("addr_type") == "random",
                   "ble": {"name": r.get("name") or r.get("ssid") or "",
                           "mfg": r.get("mfg") or {}, "uuids": r.get("uuids") or [],
                           "service_data": r.get("service_data") or {}}}
        else:
            return None
        try:
            ev = fc.flock_evidence(dev)
        except Exception:  # noqa: BLE001
            ev = []
        strong = [e for e in ev if e.get("strong") and e.get("tag") in ("flock", "gunshot")]
        if strong:
            e = max(strong, key=lambda x: x["pts"])
            label = "gunshot sensor" if e["tag"] == "gunshot" or "Raven" in e["text"] \
                else "Flock camera"
            return {"level": "alert", "label": label, "why": e["text"]}
        if r.get("type") == "WIFI":
            try:
                s, lab = fc.ssid_class(r.get("ssid") or "")
            except Exception:  # noqa: BLE001
                s, lab = None, None
            if s == "cam":
                return {"level": "flag", "label": "camera",
                        "why": "network name looks like a camera (%s)" % lab}
        return None


def vendor(mac):
    """Maker of a hardware address from the IEEE list, '' if unknown/random."""
    global _OUI
    if ":" not in mac:
        return ""
    try:
        if _OUI is None:
            fc_dir = os.path.join(_HERE, "..", "findcam")
            if os.path.isdir(fc_dir) and fc_dir not in sys.path:
                sys.path.append(fc_dir)
            import findcam as fc
            _OUI = fc.OuiDB()
        return _OUI.lookup(mac)
    except Exception:  # noqa: BLE001
        return ""


_OUI = None


# ================================================================ history
def nomap(ssid):
    """True for an SSID that opted out of mapping ("..._nomap")."""
    return bool(ssid) and ssid.strip().lower().endswith("_nomap")


class History:
    """Every network ever logged, in SQLite. Location = signal-weighted centre
    of every placed sighting, plus where it was strongest. Writes are batched
    (flush()) to go easy on the SD card."""

    def __init__(self, path=None):
        self.path = path or os.path.join(data_dir(), ".history.sqlite")
        self.db = sqlite3.connect(self.path, timeout=5)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS nets(
              mac TEXT PRIMARY KEY, ssid TEXT, auth TEXT, type TEXT, channel INT,
              first_seen REAL, last_seen REAL, first_run TEXT, last_run TEXT,
              runs INT DEFAULT 0, best_rssi INT, best_lat REAL, best_lon REAL,
              w REAL DEFAULT 0, wlat REAL DEFAULT 0, wlon REAL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS runs(
              id TEXT PRIMARY KEY, started REAL, ended REAL, total INT, new INT,
              located INT, distance_m REAL);
        """)
        self._pending = {}
        self._last_flush = time.time()

    def first_run(self, mac):
        r = self.db.execute("SELECT first_run FROM nets WHERE mac=?", (mac,)).fetchone()
        return r[0] if r else None

    def new_in(self, run_id):
        return {m for (m,) in self.db.execute("SELECT mac FROM nets WHERE first_run=?",
                                              (run_id,))}

    def note(self, run_id, r, fix, now):
        p = self._pending.get(r["mac"])
        if p is None:
            p = self._pending[r["mac"]] = {"run": run_id, "ssid": "", "auth": r["auth"],
                                           "type": r["type"], "channel": r["channel"],
                                           "first": now, "last": now, "rssi": None,
                                           "lat": None, "lon": None, "w": 0.0,
                                           "wlat": 0.0, "wlon": 0.0}
        p["last"] = now
        if r.get("ssid"):
            p["ssid"] = r["ssid"]
        if fix:
            w = 10 ** ((max(-100, min(-20, r["rssi"])) + 100) / 20.0)
            p["w"] += w
            p["wlat"] += w * fix["lat"]
            p["wlon"] += w * fix["lon"]
            if p["rssi"] is None or r["rssi"] > p["rssi"]:
                p["rssi"], p["lat"], p["lon"] = r["rssi"], fix["lat"], fix["lon"]

    def flush(self, force=False):
        if not self._pending or (not force and time.time() - self._last_flush < 15):
            return
        with self.db:
            for mac, p in self._pending.items():
                self.db.execute(
                    "INSERT OR IGNORE INTO nets(mac, ssid, auth, type, channel, first_seen,"
                    " last_seen, first_run) VALUES (?,?,?,?,?,?,?,?)",
                    (mac, p["ssid"], p["auth"], p["type"], p["channel"], p["first"],
                     p["last"], p["run"]))
                self.db.execute(
                    "UPDATE nets SET ssid=COALESCE(NULLIF(?, ''), ssid), auth=?, channel=?,"
                    " last_seen=?, runs=runs + (CASE WHEN last_run IS ? THEN 0 ELSE 1 END),"
                    " last_run=?,"
                    " best_lat=CASE WHEN ? IS NOT NULL AND (best_rssi IS NULL OR ? > best_rssi)"
                    "   THEN ? ELSE best_lat END,"
                    " best_lon=CASE WHEN ? IS NOT NULL AND (best_rssi IS NULL OR ? > best_rssi)"
                    "   THEN ? ELSE best_lon END,"
                    " best_rssi=CASE WHEN ? IS NOT NULL AND (best_rssi IS NULL OR ? > best_rssi)"
                    "   THEN ? ELSE best_rssi END,"
                    " w=w+?, wlat=wlat+?, wlon=wlon+? WHERE mac=?",
                    (p["ssid"], p["auth"], p["channel"], p["last"], p["run"], p["run"],
                     p["rssi"], p["rssi"], p["lat"], p["rssi"], p["rssi"], p["lon"],
                     p["rssi"], p["rssi"], p["rssi"], p["w"], p["wlat"], p["wlon"], mac))
        self._pending = {}
        self._last_flush = time.time()

    def forget(self, mac):
        """Drop a network that turned out to be _nomap."""
        self._pending.pop(mac, None)
        with self.db:
            self.db.execute("DELETE FROM nets WHERE mac=?", (mac,))

    def add_run(self, s):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?)",
                            (s["run"], s["started"], s["ended"], s["counts"]["total"],
                             s["counts"]["new"], s["counts"]["located"], s["distance_m"]))

    def stats(self):
        n, = self.db.execute("SELECT COUNT(*) FROM nets").fetchone()
        placed, = self.db.execute("SELECT COUNT(*) FROM nets WHERE w > 0").fetchone()
        runs, = self.db.execute("SELECT COUNT(*) FROM runs").fetchone()
        return {"networks": n, "placed": placed, "runs": runs}

    def close(self):
        try:
            self.flush(force=True)
            self.db.close()
        except Exception:  # noqa: BLE001
            pass


# ================================================================ the run
_CSV_HEADER = ("MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,"
               "CurrentLongitude,AltitudeMeters,AccuracyMeters,Type")


def _banner():
    model = "CardputerZero"
    try:
        with open("/proc/device-tree/model") as f:
            model = f.read().strip("\x00").strip() or model
    except OSError:
        pass
    model = model.replace(",", " ")
    return ("WigleWifi-1.4,appRelease=wardrive-%s,model=%s,release=%s,device=cardputer,"
            "display=cp0,board=rpi,brand=M5Stack" % (VERSION, model, VERSION))


def _csv_field(s):
    s = (s or "").replace("\n", " ").replace("\r", " ")
    if any(c in s for c in ',"'):
        return '"%s"' % s.replace('"', '""')
    return s


def _csv_split(line):
    out, cur, q, i = [], [], False, 0
    while i < len(line):
        c = line[i]
        if q:
            if c == '"' and i + 1 < len(line) and line[i + 1] == '"':
                cur.append('"'); i += 2; continue
            if c == '"':
                q = False
            else:
                cur.append(c)
        elif c == '"':
            q = True
        elif c == ",":
            out.append("".join(cur)); cur = []
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


def _run_id_taken(rid, d=None):
    return bool(glob.glob(os.path.join(d or data_dir(), glob.escape(rid) + ".*")))


def new_run_id(t=None, d=None):
    """wardrive-YYYYMMDD-HHMMSS, plus -2, -3... if a run with that second
    already has files (two runs in one second must never share files)."""
    base = time.strftime("wardrive-%Y%m%d-%H%M%S", time.localtime(t or time.time()))
    rid, n = base, 1
    while _run_id_taken(rid, d):
        n += 1
        rid = "%s-%d" % (base, n)
    return rid


def run_started(run_id):
    try:
        return time.mktime(time.strptime(run_id[9:24], "%Y%m%d-%H%M%S"))
    except (ValueError, IndexError):
        return 0.0


def _atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class Run:
    """One drive. Live: ingest() each batch the radios heard; the observations
    go to <id>.csv.part and the route to <id>.track.part as they happen. finish()
    turns those into the finished files. Read-only: load() a finished run."""
    SYNC_EVERY = 5.0

    def __init__(self, run_id=None, history=None, watch=None, live=True, gps_label=""):
        self.id = run_id or new_run_id()
        self.dir = data_dir()
        self.history, self.watch, self.live = history, watch, live
        self.started = run_started(self.id) or time.time()
        self.ended = None
        self.nets = {}
        self.order = []           # macs, first heard first
        self.track = []           # [t, lat, lon, alt, speed]
        self.distance = 0.0
        self.hits = []            # macs with a watch match, in order
        self.nomap = set()        # macs whose SSID ends in _nomap: never exported
        self.gps_label = gps_label
        self.summary = None
        self._csv = self._trk = None
        self._last_sync = 0.0
        self._dirty = False

    # ---- paths
    def path(self, ext):
        return os.path.join(self.dir, self.id + ext)

    # ---- live logging
    def open(self, resume=False):
        if resume:
            fresh = not os.path.exists(self.path(".csv.part"))
            self._csv = open(self.path(".csv.part"), "a")
            self._trk = open(self.path(".track.part"), "a")
        else:
            # a fresh run never truncates an existing one: exclusive create,
            # and a taken id (same second) moves to the next free suffix
            fresh = True
            for _ in range(100):
                if _run_id_taken(self.id, self.dir):
                    self.id = new_run_id(self.started, self.dir)
                try:
                    self._csv = open(self.path(".csv.part"), "x")
                except FileExistsError:
                    continue
                try:
                    self._trk = open(self.path(".track.part"), "x")
                except FileExistsError:
                    self._csv.close()
                    os.remove(self.path(".csv.part"))
                    self._csv = None
                    continue
                break
            else:
                raise FileExistsError("no free run id for %s" % self.id)
        if fresh:
            self._csv.write(_banner() + "\n" + _CSV_HEADER + "\n")
        self._sync(force=True)

    def _sync(self, force=False):
        if not self._csv:
            return
        self._csv.flush()
        self._trk.flush()
        if force or (self._dirty and time.time() - self._last_sync >= self.SYNC_EVERY):
            for f in (self._csv, self._trk):
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            self._last_sync = time.time()
            self._dirty = False

    def _log_row(self, n, r, fix, now):
        lat = ("%.7f" % fix["lat"]) if fix else ""
        lon = ("%.7f" % fix["lon"]) if fix else ""
        alt = ("%.1f" % fix["alt"]) if fix and isinstance(fix.get("alt"), (int, float)) else ""
        acc = ("%.1f" % fix["acc"]) if fix and isinstance(fix.get("acc"), (int, float)) else ""
        ts = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now))
        if self._csv:
            self._csv.write(",".join([n["mac"], _csv_field(n["ssid"]), _csv_field(n["auth"]),
                                      ts, str(n["channel"]), str(r["rssi"]), lat, lon, alt,
                                      acc, n["type"]]) + "\n")
            self._dirty = True
        n["logged_rssi"] = max(n.get("logged_rssi", -999), r["rssi"])
        if fix:
            n["log_pos"] = (fix["lat"], fix["lon"], now)

    def track_point(self, fix, now=None):
        """Add the current position to the route (thinned: every 5 m or 15 s)."""
        if not fix:
            return
        now = now or time.time()
        if self.track:
            t0, la0, lo0 = self.track[-1][0], self.track[-1][1], self.track[-1][2]
            d = haversine(la0, lo0, fix["lat"], fix["lon"])
            if d < 5 and now - t0 < 15:
                return
            acc = fix.get("acc")
            # skip GPS glitches and the jump across a pause (a resumed run)
            if now - t0 < 120 and d < 500 * max(1.0, now - t0) and (acc is None or acc < 60):
                self.distance += d
        pt = [round(now, 1), fix["lat"], fix["lon"], fix.get("alt"), fix.get("speed")]
        self.track.append(pt)
        if self._trk:
            self._trk.write("%.1f,%.7f,%.7f,%s,%s\n" % (
                now, fix["lat"], fix["lon"],
                "" if pt[3] is None else "%.1f" % pt[3],
                "" if pt[4] is None else "%.2f" % pt[4]))
            self._dirty = True

    def ingest(self, rows, fix, now=None, log=True):
        """Fold one batch of sightings in. Returns the nets that just matched
        the watchlist for the first time."""
        now = now or time.time()
        hits = []
        for r in rows:
            mac = (r.get("mac") or "").lower()
            if not mac or mac in self.nomap:
                continue
            r["mac"] = mac
            if nomap(r.get("ssid")):              # opted out: forget it everywhere
                self.nomap.add(mac)
                if mac in self.nets:
                    del self.nets[mac]
                    self.order.remove(mac)
                    self.hits = [m for m in self.hits if m != mac]
                if self.history:
                    self.history.forget(mac)
                continue
            n = self.nets.get(mac)
            write = False
            if n is None:
                first = self.history.first_run(mac) if self.history else None
                n = {"mac": mac, "ssid": r.get("ssid") or "", "auth": r.get("auth") or "",
                     "type": r.get("type", "WIFI"), "channel": r.get("channel") or 0,
                     "rssi": r["rssi"], "first_t": now, "last_t": now, "seen": 1,
                     "lat": None, "lon": None, "loc_rssi": None,
                     "new": first is None or first == self.id, "watch": None}
                self.nets[mac] = n
                self.order.append(mac)
                write = True
                if self.watch:
                    n["watch"] = self.watch.check(r)
                    if n["watch"]:
                        self.hits.append(mac)
                        hits.append(n)
            else:
                n["seen"] += 1
                n["last_t"] = now
                if r.get("ssid") and not n["ssid"]:
                    n["ssid"] = r["ssid"]
                    if self.watch and not n["watch"]:
                        n["watch"] = self.watch.check(r)
                        if n["watch"]:
                            self.hits.append(mac)
                            hits.append(n)
                if r["rssi"] > n["rssi"]:
                    n["rssi"] = r["rssi"]
                if fix:
                    lp = n.get("log_pos")
                    if lp is None or r["rssi"] >= n.get("logged_rssi", -999) + 3:
                        write = True
                    elif now - lp[2] > 30 and haversine(lp[0], lp[1], fix["lat"],
                                                        fix["lon"]) > 75:
                        write = True
            if fix and (n["loc_rssi"] is None or r["rssi"] >= n["loc_rssi"]):
                n["lat"], n["lon"], n["loc_rssi"] = fix["lat"], fix["lon"], r["rssi"]
            if log and write:
                self._log_row(n, r, fix, now)
            if self.history and log:
                self.history.note(self.id, r, fix, now)
        if log:
            self.track_point(fix, now)
            self._sync()
            if self.history:
                self.history.flush()
        return hits

    # ---- numbers
    def counts(self):
        c = {"total": len(self.nets), "new": 0, "wifi": 0, "ble": 0, "other": 0,
             "open": 0, "wep": 0, "wpa": 0, "located": 0, "watch": len(self.hits)}
        for n in self.nets.values():
            k = auth_class(n)
            if n["type"] == "WIFI":
                c["wifi"] += 1
                c[k] += 1
            elif n["type"] == "BLE":
                c["ble"] += 1
            else:
                c["other"] += 1
            if n["new"]:
                c["new"] += 1
            if n["lat"] is not None:
                c["located"] += 1
        return c

    def duration(self):
        end = self.ended or (self.track[-1][0] if not self.live and self.track else time.time())
        return max(0.0, end - self.started)

    # ---- finishing
    def close_files(self):
        if self._csv:
            self._sync(force=True)
            self._csv.close()
            self._trk.close()
            self._csv = self._trk = None

    def finish(self, export_dir=None):
        """Seal the run: .csv, .gpx, .kml, .json (+ a note and map in export_dir).
        Returns the summary dict, or None for a run that heard nothing."""
        self.close_files()
        self.ended = self.ended or time.time()
        if self.history:
            self.history.flush(force=True)
        if not self.nets:
            for ext in (".csv.part", ".track.part"):
                try:
                    os.remove(self.path(ext))
                except OSError:
                    pass
            return None
        if self.nomap:                            # rows logged before its name showed
            # streamed line by line: a long run's CSV never sits in memory twice
            src, tmp = self.path(".csv.part"), self.path(".csv.part") + ".tmp"
            with open(src, errors="replace") as f, open(tmp, "w") as out:
                for i, ln in enumerate(f):
                    ln = ln.rstrip("\n")
                    if i < 2 or (_csv_split(ln) or [""])[0].lower() not in self.nomap:
                        out.write(ln + "\n")
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, src)
        _atomic_write(self.path(".gpx"), gpx(self))
        _atomic_write(self.path(".kml"), kml(self))
        self.summary = summarize(self)
        _atomic_write(self.path(".json"), json.dumps(self.summary, indent=1) + "\n")
        os.replace(self.path(".csv.part"), self.path(".csv"))
        try:
            os.remove(self.path(".track.part"))
        except OSError:
            pass
        if self.history:
            self.history.add_run(self.summary)
        if export_dir is None:
            # the demo/preview never writes into the real export folder
            export_dir = "" if FAKE else setting("EXPORT_DIR")
        if export_dir:
            try:
                self.summary["note"] = export_note(self, os.path.expanduser(export_dir))
            except Exception as e:  # noqa: BLE001  a full disk or bad path never loses the run
                self.summary["note_error"] = str(e)[:120]
        return self.summary

    # ---- reading back
    @classmethod
    def load(cls, run_id, history=None, watch=None, unfinished=False):
        """Rebuild a run from its files (finished, or the .part files of an
        unfinished one). Read-only unless you open(resume=True) it after."""
        run = cls(run_id, history=history, watch=watch, live=False)
        csv_path = run.path(".csv.part" if unfinished else ".csv")
        try:
            with open(csv_path, errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            lines = []
        for line in lines[2:]:
            p = _csv_split(line)
            if len(p) < 11 or not p[0]:
                continue
            try:
                rssi = int(float(p[5]))
            except ValueError:
                rssi = -100
            try:
                t = calendar.timegm(time.strptime(p[3], "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                t = run.started
            fix = None
            if p[6] and p[7]:
                try:
                    fix = {"lat": float(p[6]), "lon": float(p[7]),
                           "alt": float(p[8]) if p[8] else None}
                except ValueError:
                    fix = None
            r = {"mac": p[0].lower(), "ssid": p[1], "auth": p[2], "rssi": rssi,
                 "channel": int(p[4]) if p[4].lstrip("-").isdigit() else 0,
                 "type": p[10] or "WIFI"}
            had = r["mac"] in run.nets
            run.ingest([r], fix, now=t, log=False)
            n = run.nets[r["mac"]]
            if not history:
                n["new"] = False
            if not had:
                n["first_t"] = t
            n["logged_rssi"] = max(n.get("logged_rssi", -999), rssi)
            if fix:
                n["log_pos"] = (fix["lat"], fix["lon"], t)
        run.track = load_track(run, unfinished)
        run.distance = _track_distance(run.track)
        js = run.path(".json")
        if not unfinished and os.path.exists(js):
            try:
                with open(js) as f:
                    run.summary = json.load(f)
                run.ended = run.summary.get("ended")
                run.distance = run.summary.get("distance_m", run.distance)
            except (OSError, ValueError):
                pass
        if run.ended is None:
            try:
                run.ended = os.path.getmtime(csv_path)
            except OSError:
                run.ended = run.started
        return run

    @classmethod
    def resume(cls, run_id, history=None, watch=None, gps_label=""):
        run = cls.load(run_id, history=history, watch=watch, unfinished=True)
        run.live, run.ended, run.gps_label = True, None, gps_label
        run.note_history()    # sightings from before the crash may not have reached it
        run.open(resume=True)
        return run

    def note_history(self):
        """Put every network of this run into the history (resume, old runs)."""
        if not self.history:
            return
        for n in self.nets.values():
            fix = {"lat": n["lat"], "lon": n["lon"]} if n["lat"] is not None else None
            self.history.note(self.id, {"mac": n["mac"], "ssid": n["ssid"], "auth": n["auth"],
                                        "type": n["type"], "channel": n["channel"],
                                        "rssi": n["loc_rssi"] if fix else n["rssi"]},
                              fix, n["first_t"])


def load_track(run, unfinished=False):
    pts = []
    if unfinished:
        try:
            with open(run.path(".track.part")) as f:
                for line in f:
                    p = line.strip().split(",")
                    if len(p) >= 3:
                        try:
                            pts.append([float(p[0]), float(p[1]), float(p[2]),
                                        float(p[3]) if len(p) > 3 and p[3] else None,
                                        float(p[4]) if len(p) > 4 and p[4] else None])
                        except ValueError:
                            continue
        except OSError:
            pass
        return pts
    try:
        with open(run.path(".gpx")) as f:
            text = f.read()
    except OSError:
        return pts
    for m in re.finditer(r'<trkpt lat="([-\d.]+)" lon="([-\d.]+)">(.*?)</trkpt>', text, re.S):
        body = m.group(3)
        tm = re.search(r"<time>([^<]+)</time>", body)
        el = re.search(r"<ele>([^<]+)</ele>", body)
        t = 0.0
        if tm:
            try:
                t = calendar.timegm(time.strptime(tm.group(1), "%Y-%m-%dT%H:%M:%SZ"))
            except ValueError:
                pass
        pts.append([t, float(m.group(1)), float(m.group(2)),
                    float(el.group(1)) if el else None, None])
    return pts


def _track_distance(track):
    d = 0.0
    for a, b in zip(track, track[1:]):
        step = haversine(a[1], a[2], b[1], b[2])
        if b[0] - a[0] < 120 and step < 500 * max(1.0, b[0] - a[0]):
            d += step
    return d


def unfinished_runs():
    out = []
    for p in sorted(glob.glob(os.path.join(data_dir(), "wardrive-*.csv.part"))):
        rid = os.path.basename(p)[:-9]
        try:
            with open(p, errors="replace") as f:
                n = len({line.split(",", 1)[0] for line in f.read().splitlines()[2:] if line})
            mt_ = os.path.getmtime(p)
        except OSError:
            continue
        out.append({"id": rid, "networks": n, "updated": mt_})
    return out


def list_runs():
    """Finished runs, newest first: [{id, started, networks, new, located,
    distance_m, duration_s, watch, uploaded}]."""
    up = uploads()
    out = []
    for p in glob.glob(os.path.join(data_dir(), "wardrive-*.csv")):
        rid = os.path.basename(p)[:-4]
        info = {"id": rid, "started": run_started(rid), "networks": None, "new": None,
                "located": None, "distance_m": None, "duration_s": None, "watch": 0,
                "uploaded": rid in up and up[rid].get("ok", False)}
        js = os.path.join(data_dir(), rid + ".json")
        if os.path.exists(js):
            try:
                with open(js) as f:
                    s = json.load(f)
                if not isinstance(s, dict):
                    raise ValueError("summary is not an object")
                c = s.get("counts") if isinstance(s.get("counts"), dict) else {}
                info.update(networks=c.get("total"), new=c.get("new"),
                            located=c.get("located"), distance_m=s.get("distance_m"),
                            duration_s=s.get("duration_s"), watch=len(s.get("watch", [])))
            except (OSError, ValueError):
                pass
        if info["networks"] is None:
            try:
                with open(p, errors="replace") as f:
                    lines = f.read().splitlines()[2:]
                info["networks"] = len({ln.split(",", 1)[0] for ln in lines if ln})
                info["located"] = len({ln.split(",", 1)[0] for ln in lines
                                       if len(_csv_split(ln)) > 7 and _csv_split(ln)[6]})
            except OSError:
                pass
        out.append(info)
    out.sort(key=lambda r: r["id"], reverse=True)
    return out


# ================================================================ exports
def summarize(run):
    c = run.counts()
    watch = []
    for mac in run.hits:
        n = run.nets[mac]
        watch.append({"mac": mac, "ssid": n["ssid"], "type": n["type"],
                      "level": n["watch"]["level"], "label": n["watch"]["label"],
                      "why": n["watch"]["why"], "rssi": n["rssi"],
                      "lat": n["lat"], "lon": n["lon"]})
    return {"app": "wardrive", "version": VERSION, "run": run.id,
            "started": run.started, "ended": run.ended,
            "duration_s": round(run.duration()), "distance_m": round(run.distance, 1),
            "points": len(run.track), "counts": c, "watch": watch, "gps": run.gps_label}


def _desc(n):
    bits = [n["type"] if n["type"] != "WIFI" else (n["auth"] or "open"),
            "ch %s" % n["channel"] if n["channel"] else "", "best %d dBm" % n["rssi"],
            n["mac"]]
    if n.get("watch"):
        bits.append("%s: %s" % (n["watch"]["label"], n["watch"]["why"]))
    return " · ".join(b for b in bits if b)


def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def gpx(run):
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<gpx version="1.1" creator="wardrive %s" xmlns="http://www.topografix.com/GPX/1/1">'
           % VERSION,
           "<metadata><name>%s</name><time>%s</time></metadata>" % (run.id, _iso(run.started)),
           "<trk><name>%s</name><trkseg>" % run.id]
    for t, lat, lon, alt, _spd in run.track:
        out.append('<trkpt lat="%.7f" lon="%.7f">%s<time>%s</time></trkpt>' % (
            lat, lon, ("<ele>%.1f</ele>" % alt) if alt is not None else "", _iso(t)))
    out.append("</trkseg></trk></gpx>")
    return "\n".join(out) + "\n"


_KML_STYLES = {"open": "ff00d4ff", "wep": "ff2890ff", "wpa": "ffb0b0b0", "ble": "ffff9a4a",
               "other": "ff909090", "watch": "ff3c3cff"}


def kml(run):
    e = sx.escape
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
           "<name>%s</name>" % e(run.id)]
    for k, col in _KML_STYLES.items():
        out.append('<Style id="%s"><IconStyle><color>%s</color><scale>0.6</scale><Icon><href>'
                   'http://maps.google.com/mapfiles/kml/shapes/shaded_dot.png</href></Icon>'
                   '</IconStyle></Style>' % (k, col))
    out.append('<Style id="route"><LineStyle><color>ffffffff</color><width>2</width>'
               '</LineStyle></Style>')
    groups = {}
    for n in run.nets.values():
        if n["lat"] is None:
            continue
        k = "watch" if n.get("watch") else auth_class(n)
        groups.setdefault(k, []).append(n)
    titles = {"watch": "watchlist", "open": "open Wi-Fi", "wep": "WEP Wi-Fi",
              "wpa": "WPA Wi-Fi", "ble": "Bluetooth", "other": "other"}
    for k in ("watch", "open", "wep", "wpa", "ble", "other"):
        if k not in groups:
            continue
        out.append("<Folder><name>%s (%d)</name>" % (titles[k], len(groups[k])))
        for n in groups[k]:
            out.append("<Placemark><name>%s</name><description>%s</description>"
                       "<styleUrl>#%s</styleUrl><Point><coordinates>%.7f,%.7f</coordinates>"
                       "</Point></Placemark>" % (e(n["ssid"] or n["mac"]), e(_desc(n)), k,
                                                 n["lon"], n["lat"]))
        out.append("</Folder>")
    if len(run.track) > 1:
        out.append("<Placemark><name>route</name><styleUrl>#route</styleUrl><LineString>"
                   "<tessellate>1</tessellate><coordinates>")
        out.append(" ".join("%.7f,%.7f" % (p[2], p[1]) for p in run.track))
        out.append("</coordinates></LineString></Placemark>")
    out.append("</Document></kml>")
    return "\n".join(out) + "\n"


def map_points(run):
    """Placed nets for drawing: [(lat, lon, cls, n)], watch hits last (on top)."""
    pts = [(n["lat"], n["lon"], "watch" if n.get("watch") else auth_class(n), n)
           for n in run.nets.values() if n["lat"] is not None]
    pts.sort(key=lambda p: p[2] == "watch")
    return pts


class Projection:
    """lat/lon -> pixels inside a box, same scale on both axes, fitted to all
    the points with a margin."""

    def __init__(self, coords, x, y, w, h, pad=6, min_span_m=120.0):
        self.x, self.y, self.w, self.h = x, y, w, h
        if not coords:
            coords = [_CENTER]
        lats = [c[0] for c in coords]
        lons = [c[1] for c in coords]
        lat0 = (min(lats) + max(lats)) / 2.0
        self.k = math.cos(math.radians(lat0))
        span_x = max((max(lons) - min(lons)) * self.k, min_span_m / 111320.0)
        span_y = max(max(lats) - min(lats), min_span_m / 111320.0)
        self.s = min((w - 2 * pad) / span_x, (h - 2 * pad) / span_y)
        self.cx = (min(lons) + max(lons)) / 2.0
        self.cy = lat0
        self.mpp = 111320.0 / self.s           # metres per pixel

    def __call__(self, lat, lon):
        px = self.x + self.w / 2.0 + (lon - self.cx) * self.k * self.s
        py = self.y + self.h / 2.0 - (lat - self.cy) * self.s
        return int(round(px)), int(round(py))


def nice_scale(mpp, max_px=80):
    """A round distance that fits in max_px pixels: (pixels, label)."""
    target = mpp * max_px
    steps = ([30.48 * k for k in (1, 2, 5)] + [160.9344 * k for k in (1, 2, 5, 10, 20, 50)]
             if imperial() else [10 * k for k in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000)])
    best = steps[0]
    for s in steps:
        if s <= target:
            best = s
    return max(8, int(best / mpp)), fmt_dist(best)


_SVG_COL = {"open": "#ffd60a", "wep": "#ff8c28", "wpa": "#9a9a9a", "ble": "#4a9aff",
            "other": "#777777", "watch": "#ff3c3c"}


def svg(run, w=720, h=420):
    pts = map_points(run)
    coords = [(p[0], p[1]) for p in pts] + [(t[1], t[2]) for t in run.track]
    pr = Projection(coords, 0, 0, w, h, pad=18)
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">'
           % (w, h, w, h), '<rect width="100%" height="100%" fill="#111"/>']
    if len(run.track) > 1:
        out.append('<polyline fill="none" stroke="#e8e8e8" stroke-width="1.6" '
                   'stroke-linejoin="round" points="%s"/>' % " ".join(
                       "%d,%d" % pr(t[1], t[2]) for t in run.track))
    for lat, lon, cls, _n in pts:
        x, y = pr(lat, lon)
        r = 5 if cls == "watch" else 2.2
        out.append('<circle cx="%d" cy="%d" r="%s" fill="%s"/>' % (x, y, r, _SVG_COL[cls]))
    px, label = nice_scale(pr.mpp, 120)
    out.append('<line x1="16" y1="%d" x2="%d" y2="%d" stroke="#e8e8e8" stroke-width="2"/>'
               % (h - 16, 16 + px, h - 16))
    out.append('<text x="16" y="%d" fill="#e8e8e8" font-family="sans-serif" font-size="12">'
               '%s</text>' % (h - 22, label))
    legend = (("open", "open"), ("wep", "WEP"), ("wpa", "WPA"), ("ble", "Bluetooth"),
              ("watch", "watchlist"))
    lw = sum(20 + 7 * len(t) for _k, t in legend)
    lx = w - lw - 10
    out.append('<rect x="%d" y="%d" width="%d" height="22" rx="4" fill="#111" opacity="0.85"/>'
               % (lx - 8, h - 31, lw + 12))
    for k, t in legend:
        out.append('<circle cx="%d" cy="%d" r="4" fill="%s"/><text x="%d" y="%d" fill="#ccc" '
                   'font-family="sans-serif" font-size="12">%s</text>' % (
                       lx, h - 20, _SVG_COL[k], lx + 7, h - 16, t))
        lx += 20 + 7 * len(t)
    out.append("</svg>")
    return "\n".join(out) + "\n"


_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>%(title)s</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>html,body,#map{height:100%%;margin:0;font:13px -apple-system,sans-serif}
.box{background:#fff;padding:6px 9px;border-radius:6px;box-shadow:0 1px 4px #0004}</style>
</head><body><div id="map"></div><script>
const D = %(data)s;
const COL = %(cols)s;
const map = L.map('map');
const bounds = D.nets.map(n => [n.lat, n.lon]).concat(D.track);
if (bounds.length) map.fitBounds(bounds, {padding: [20, 20]}); else map.setView([0, 0], 2);
L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',
  {maxZoom: 19, attribution: '&copy; OpenStreetMap contributors'}).addTo(map);
const groups = {}, names = {open:'open Wi-Fi', wep:'WEP', wpa:'WPA', ble:'Bluetooth',
  other:'other', watch:'watchlist', route:'route'};
if (D.track.length > 1)
  groups.route = L.polyline(D.track, {color: '#222', weight: 3, opacity: .7}).addTo(map);
for (const n of D.nets) {
  const g = groups[n.c] || (groups[n.c] = L.layerGroup().addTo(map));
  L.circleMarker([n.lat, n.lon], {radius: n.c == 'watch' ? 8 : 4, weight: 1,
    color: '#000', fillColor: COL[n.c], fillOpacity: .9})
   .bindPopup('<b>' + (n.ssid || '(hidden)').replace(/</g, '&lt;') + '</b><br>' +
     n.d.replace(/</g, '&lt;')).addTo(g);
}
const ov = {};
for (const k in groups) ov[names[k] + ' (' + (k == 'route' ? D.track.length + ' pts' :
  groups[k].getLayers().length) + ')'] = groups[k];
L.control.layers(null, ov, {collapsed: false}).addTo(map);
const info = L.control({position: 'bottomleft'});
info.onAdd = () => { const d = L.DomUtil.create('div', 'box'); d.innerHTML = D.info; return d; };
info.addTo(map);
</script></body></html>
"""


def html_map(run):
    nets = [{"lat": round(p[0], 6), "lon": round(p[1], 6), "c": p[2], "ssid": p[3]["ssid"],
             "d": _desc(p[3])} for p in map_points(run)]
    c = run.counts()
    info = "<b>%s</b><br>%d networks · %d new · %s · %s" % (
        html.escape(time.strftime("%Y-%m-%d %H:%M", time.localtime(run.started))), c["total"],
        c["new"], fmt_dist(run.distance), fmt_dur(run.duration()))
    data = {"nets": nets, "track": [[round(t[1], 6), round(t[2], 6)] for t in run.track],
            "info": info}
    return _HTML % {"title": html.escape(run.id),
                    "data": json.dumps(data, separators=(",", ":")).replace("</", "<\\/"),
                    "cols": json.dumps(_SVG_COL)}


def note_title(run):
    return "Wardrive %s" % time.strftime("%Y-%m-%d %H%M", time.localtime(run.started))


def note_md(run):
    c = run.counts()
    s = time.localtime(run.started)
    lines = ["---", "origin: cardputer", "app: wardrive", "run: %s" % run.id,
             "date: %s" % time.strftime("%Y-%m-%d", s), "networks: %d" % c["total"],
             "new: %d" % c["new"], "distance_km: %.2f" % (run.distance / 1000.0),
             "tags: [wardrive]", "---", "", "# %s" % note_title(run), ""]
    has_map = bool(c["located"] or len(run.track) > 1)
    if has_map:
        lines += ["![[%s.svg]]" % run.id, ""]
    lines += ["**%d networks** (%d new to you), %d placed on the map. %s in %s." % (
                  c["total"], c["new"], c["located"], fmt_dist(run.distance),
                  fmt_dur(run.duration())),
              "Wi-Fi %d (open %d · WEP %d · WPA %d) · Bluetooth %d%s" % (
                  c["wifi"], c["open"], c["wep"], c["wpa"], c["ble"],
                  (" · other %d" % c["other"]) if c["other"] else ""),
              "",
              ("[Open the interactive map](%s.html) · " % run.id if has_map else
               "No GPS fix on this run, so nothing is on the map. ") +
              "Files on the device: `%s.*`" % run.id,
              ""]
    if run.hits:
        lines += ["## Watchlist", ""]
        for mac in run.hits:
            n = run.nets[mac]
            where = (" · %.5f, %.5f" % (n["lat"], n["lon"])) if n["lat"] is not None else ""
            lines.append("- **%s** %s `%s`: %s%s" % (n["watch"]["label"], n["ssid"] or "",
                                                     mac, n["watch"]["why"], where))
        lines.append("")
    top = sorted((n for n in run.nets.values() if n["new"] and n["type"] == "WIFI"),
                 key=lambda n: -n["rssi"])[:15]
    if top:
        lines += ["## Strongest new Wi-Fi", "", "| network | security | ch | best |",
                  "|---|---|---|---|"]
        for n in top:
            lines.append("| %s | %s | %s | %d dBm |" % (
                (n["ssid"] or "(hidden)").replace("|", "/"), auth_class(n), n["channel"],
                n["rssi"]))
        lines.append("")
    return "\n".join(lines)


def export_note(run, out_dir):
    """Write <title>.md + <id>.svg + <id>.html into out_dir (e.g. a notes vault
    folder that syncs elsewhere). Returns the note's path."""
    os.makedirs(out_dir, exist_ok=True)
    if run.counts()["located"] or len(run.track) > 1:
        _atomic_write(os.path.join(out_dir, run.id + ".svg"), svg(run))
        _atomic_write(os.path.join(out_dir, run.id + ".html"), html_map(run))
    path = os.path.join(out_dir, note_title(run) + ".md")
    _atomic_write(path, note_md(run))
    return path


# ================================================================ WiGLE upload
WIGLE_URL = "https://api.wigle.net/api/v2/file/upload"


def _wigle_secret():
    if cp0 is None:
        return None
    try:
        return cp0.secret("wigle")
    except Exception:  # noqa: BLE001
        return None


def wigle_ready():
    s = _wigle_secret()
    return bool(s and ":" in s)


def uploads():
    try:
        with open(os.path.join(data_dir(), ".uploads.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _mark_upload(run_id, ok, msg):
    u = uploads()
    u[run_id] = {"t": time.time(), "ok": ok, "msg": msg}
    _atomic_write(os.path.join(data_dir(), ".uploads.json"), json.dumps(u, indent=1))


def home_radius():
    """How far around home (and a run's start and end) an upload leaves out, in m."""
    try:
        return max(100.0, min(5000.0, float(setting("HOME_M", "400"))))
    except ValueError:
        return 400.0


def _zone(lat, lon, radius):
    """The circle that hides a place, as (lat, lon) of its centre. A hole in the
    map centred on your house points straight at it, so the centre is moved a
    random way once and then remembered: a new random hole on every upload would
    average out to the house again. Kept next to the runs, never uploaded."""
    path = os.path.join(data_dir(), ".home-zones.json")
    try:
        with open(path) as f:
            zones = [z for z in json.load(f) if len(z) == 4]
    except (OSError, ValueError, TypeError):
        zones = []
    z = next((z for z in zones if haversine(lat, lon, z[0], z[1]) <= 0.3 * radius), None)
    if z is None:
        rng = random.SystemRandom()
        z = [lat, lon, rng.uniform(0, 2 * math.pi), rng.uniform(0.15, 0.4)]
        _atomic_write(path, json.dumps(zones + [z]))
        os.chmod(path, 0o600)
    off = z[3] * radius / 111320.0
    return (z[0] + off * math.cos(z[2]),
            z[1] + off * math.sin(z[2]) / max(0.05, math.cos(math.radians(z[0]))))


def home_split(run_id):
    """A run's CSV without the area around home, its first and its last point:
    {"lines" (header kept), "kept", "hidden", "home" (is LOCATION set)}. A
    network heard anywhere inside goes completely, and so does a row with no
    position: neither may hint at where the hole is."""
    with open(os.path.join(data_dir(), run_id + ".csv"), errors="replace") as f:
        lines = f.read().splitlines()
    rows = []
    for ln in lines[2:]:
        c = _csv_split(ln)
        try:
            pos = (float(c[6]), float(c[7]))
        except (IndexError, ValueError):
            pos = None
        rows.append((c[0].lower(), pos if pos and pos != (0.0, 0.0) else None, ln))
    home = cp0.location() if cp0 is not None else None
    pts = [p for _, p, _ in rows if p]
    places = ([(home["lat"], home["lon"])] if home else []) + pts[:1] + pts[-1:]
    r = home_radius()
    zones = [_zone(la, lo, r) for la, lo in places]
    inside = {m for m, p, _ in rows if p and any(haversine(p[0], p[1], *z) <= r for z in zones)}
    keep = [ln for m, p, ln in rows if p and m not in inside]
    return {"lines": lines[:2] + keep, "kept": len(keep), "hidden": len(rows) - len(keep),
            "home": home is not None}


def wigle_upload(run_id, hide_home=True):
    """Upload a finished run's CSV to WiGLE. Only ever called on a keypress.
    hide_home leaves out the area around home, the start and the end.
    Returns (ok, message)."""
    path = os.path.join(data_dir(), run_id + ".csv")
    if not os.path.exists(path):
        return False, "no file for that run"
    try:
        split = home_split(run_id) if hide_home else None
    except OSError as e:                  # never fall back to sending everything
        return False, "couldn't work out the home area: %s" % (e.strerror or e)
    if split and not split["kept"]:
        return False, "nothing left to upload: the whole run is near home"
    if FAKE:
        _mark_upload(run_id, True, "demo")
        return True, "uploaded (demo, nothing sent)"
    sec = _wigle_secret()
    if not sec or ":" not in sec:
        return False, "no WiGLE token"
    try:
        import requests
        auth = "Basic " + base64.b64encode(sec.encode()).decode()
        if split:
            lines = split["lines"]
        else:
            with open(path, errors="replace") as f:
                lines = f.read().splitlines()      # nomap again: runs from before that rule
        body = "\n".join(lines[:2] + [ln for ln in lines[2:]
                                      if not nomap((_csv_split(ln) + ["", ""])[1])]) + "\n"
        r = requests.post(WIGLE_URL, headers={"Authorization": auth},
                          files={"file": (os.path.basename(path), body.encode(), "text/csv")},
                          data={"donate": "off"}, timeout=120)
        del auth
        try:
            j = r.json()
        except ValueError:
            j = {}
        ok = r.status_code == 200 and j.get("success", False)
        msg = "uploaded" if ok else (j.get("message") or "WiGLE said %d" % r.status_code)
    except Exception as e:  # noqa: BLE001
        ok, msg = False, "upload failed: %s" % type(e).__name__
    _mark_upload(run_id, ok, msg[:120])
    return ok, msg


if __name__ == "__main__":
    print(json.dumps(hardware(), indent=1))
