"""sdr · where you are, for "how far away is it" in the balloons and ships modes.

Reads gpsd (any receiver it manages: a GPS cap, a USB GPS) in the background with
`gpspipe -w`, so nothing ever waits on it. No gpsd, no fix: the modes just show
positions without distances. Also the small bits of spherical maths both modes
use: distance, bearing, compass point, and a point some distance along a bearing.
"""
import json
import math
import shutil
import subprocess
import threading
import time

import rtlsdr

R_EARTH = 6371.0088             # km, mean radius
POINTS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
FAKE_FIX = {"lat": 47.6062, "lon": -122.3321, "alt": 50.0}   # Seattle, for the samples


def distance_km(a_lat, a_lon, b_lat, b_lon):
    """Great-circle distance in km (haversine)."""
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp, dl = p2 - p1, math.radians(b_lon - a_lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_EARTH * math.asin(min(1.0, math.sqrt(h)))


def bearing_deg(a_lat, a_lon, b_lat, b_lon):
    """Initial bearing from a to b, degrees clockwise from true north."""
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dl = math.radians(b_lon - a_lon)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def compass(deg):
    return POINTS[int((deg % 360) / 45.0 + 0.5) % 8]


def travel(lat, lon, bearing, km):
    """The point `km` from (lat, lon) along `bearing` degrees."""
    d = km / R_EARTH
    b = math.radians(bearing)
    p1, l1 = math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1),
                         math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540.0) % 360.0 - 180.0


def away(fix, lat, lon):
    """'12.4 km NE' from `fix` to (lat, lon), or None without a fix."""
    if not fix or lat is None or lon is None:
        return None
    km = distance_km(fix["lat"], fix["lon"], lat, lon)
    if km < 0.05:
        return "here"
    return "%s %s" % (fmt_km(km), compass(bearing_deg(fix["lat"], fix["lon"], lat, lon)))


def fmt_km(km):
    return ("%.1f km" % km) if km < 100 else ("%d km" % round(km))


class Where:
    """The latest gpsd fix, read on a thread. fix() -> {lat, lon, alt} or None."""

    STALE_S = 30.0

    def __init__(self):
        self._fix, self._t = None, 0.0
        self._proc = None
        self._stop = False
        self._lock = threading.Lock()

    def start(self):
        if rtlsdr.FAKE:
            self._fix, self._t = dict(FAKE_FIX), float("inf")
            return
        if not shutil.which("gpspipe"):
            return
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while not self._stop:
            try:
                self._proc = subprocess.Popen(["gpspipe", "-w"], stdout=subprocess.PIPE,
                                              stderr=subprocess.DEVNULL, text=True)
                for line in self._proc.stdout:
                    if self._stop:
                        break
                    if '"TPV"' not in line:
                        continue
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    if o.get("mode", 1) >= 2 and "lat" in o and "lon" in o:
                        with self._lock:
                            self._fix = {"lat": o["lat"], "lon": o["lon"],
                                         "alt": o.get("altMSL", o.get("alt"))}
                            self._t = time.time()
            except Exception:  # noqa: BLE001 - gpsd gone: try again later
                pass
            finally:
                self._kill()
            for _ in range(20):                     # gpsd not running: retry every 10 s
                if self._stop:
                    return
                time.sleep(0.5)

    def fix(self):
        with self._lock:
            if self._fix and time.time() - self._t < self.STALE_S:
                return dict(self._fix)
        return None

    def _kill(self):
        p, self._proc = self._proc, None
        if p is not None and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=2)
            except Exception:  # noqa: BLE001
                pass

    def stop(self):
        self._stop = True
        self._kill()
