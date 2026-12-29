"""sdr · orbit: where a satellite is, and when it passes over you.

TLEs (two-line orbital elements) come from Celestrak, one small request per
satellite, cached in ~/.cache/cp0/sats-tle.txt and refreshed once a day. With
no network the cache is used however old it is (a week-old TLE still puts a
pass within a minute or so); with no cache there is nothing to predict from.

Propagation is SGP4 (the `sgp4` Python package: Debian python3-sgp4, see
system/sdr/install-meteor.sh), then the usual chain: TEME -> Earth-fixed by
the Greenwich sidereal angle (polar motion and nutation ignored: well under a
tenth of a degree at the horizon), then azimuth / elevation from the observer.
Checked against heavens-above (see sats.py's docstring for the numbers).
"""
import calendar
import math
import os
import time
import urllib.request

try:
    import numpy as np
    from sgp4.api import Satrec
except Exception:  # noqa: BLE001 - no sgp4: the mode says so instead of crashing
    Satrec = None

CACHE = os.path.expanduser("~/.cache/cp0/sats-tle.txt")
MAX_AGE_S = 24 * 3600.0
URL = "https://celestrak.org/NORAD/elements/gp.php?CATNR=%d&FORMAT=tle"

WGS_A = 6378.137                    # km
WGS_F = 1 / 298.257223563
STEP_S = 30.0                       # coarse search step: shorter than any useful pass


def have_sgp4():
    return Satrec is not None


# ---------------------------------------------------------------- TLEs
def _parse(text):
    """{norad: (name, line1, line2)} from 3-line TLE text."""
    out, lines = {}, [s.rstrip() for s in text.splitlines() if s.strip()]
    for i in range(len(lines) - 2):
        a, b, c = lines[i], lines[i + 1], lines[i + 2]
        if b.startswith("1 ") and c.startswith("2 ") and not a.startswith(("1 ", "2 ")):
            try:
                out[int(b[2:7])] = (a.strip(), b, c)
            except ValueError:
                continue
    return out


def cache_age():
    """Seconds since the TLE cache was written, or None without one."""
    try:
        return time.time() - os.path.getmtime(CACHE)
    except OSError:
        return None


def load_tles(norads, refresh=True, timeout=8):
    """{norad: (name, l1, l2)} for the satellites asked for. Fetches from
    Celestrak when the cache is missing, older than a day, or lacks one of
    them; any failure falls back to whatever the cache holds."""
    try:
        with open(CACHE) as f:
            have = _parse(f.read())
    except OSError:
        have = {}
    age = cache_age()
    stale = age is None or age > MAX_AGE_S or any(n not in have for n in norads)
    if refresh and stale:
        got = {}
        for n in norads:
            try:
                req = urllib.request.Request(URL % n, headers={"User-Agent": "cp0-sdr"})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    got.update(_parse(r.read().decode("ascii", "replace")))
            except Exception:  # noqa: BLE001 - offline: keep the cache
                continue
        if got:
            have.update(got)
            try:
                os.makedirs(os.path.dirname(CACHE), exist_ok=True)
                tmp = CACHE + ".part"
                with open(tmp, "w") as f:
                    for name, l1, l2 in have.values():
                        f.write("%s\n%s\n%s\n" % (name, l1, l2))
                os.replace(tmp, CACHE)
            except OSError:
                pass
    return {n: have[n] for n in norads if n in have}


def tle_epoch(l1):
    """Unix time of a TLE's epoch."""
    yy, doy = int(l1[18:20]), float(l1[20:32])
    year = 2000 + yy if yy < 57 else 1900 + yy
    jan1 = calendar.timegm((year, 1, 1, 0, 0, 0, 0, 0, 0))
    return jan1 + (doy - 1) * 86400.0


# ---------------------------------------------------------------- geometry
def _jd(t):
    """Unix time(s) -> (jd, fraction) as sgp4 wants them."""
    return 2440587.5 + np.floor(t / 86400.0), (t % 86400.0) / 86400.0


def _gmst(jd):
    """Greenwich mean sidereal angle in radians (IAU 1982), jd = UT1 ~ UTC."""
    tu = (jd - 2451545.0) / 36525.0
    s = (67310.54841 + (876600.0 * 3600 + 8640184.812866) * tu
         + 0.093104 * tu ** 2 - 6.2e-6 * tu ** 3)
    return np.radians((s % 86400.0) / 240.0)


def _observer(lat, lon, alt_m):
    p, l = math.radians(lat), math.radians(lon)
    e2 = WGS_F * (2 - WGS_F)
    n = WGS_A / math.sqrt(1 - e2 * math.sin(p) ** 2)
    h = (alt_m or 0.0) / 1000.0
    return np.array([(n + h) * math.cos(p) * math.cos(l), (n + h) * math.cos(p) * math.sin(l),
                     (n * (1 - e2) + h) * math.sin(p)]), p, l


class Sat:
    """One satellite from its TLE. look(times, lat, lon, alt) -> (el, az) in
    degrees, numpy arrays, NaN where SGP4 failed."""

    def __init__(self, name, l1, l2):
        self.name, self.l1, self.l2 = name, l1, l2
        self.rec = Satrec.twoline2rv(l1, l2)
        self.epoch = tle_epoch(l1)

    def look(self, times, lat, lon, alt_m=0.0):
        t = np.atleast_1d(np.asarray(times, dtype=float))
        jd, fr = _jd(t)
        err, r, _v = self.rec.sgp4_array(jd, fr)
        r = np.asarray(r)
        g = _gmst(jd + fr)
        c, s = np.cos(g), np.sin(g)
        x = c * r[:, 0] + s * r[:, 1]            # TEME -> Earth-fixed
        y = -s * r[:, 0] + c * r[:, 1]
        z = r[:, 2]
        o, p, l = _observer(lat, lon, alt_m)
        dx, dy, dz = x - o[0], y - o[1], z - o[2]
        sp, cp, sl, cl = math.sin(p), math.cos(p), math.sin(l), math.cos(l)
        south = sp * cl * dx + sp * sl * dy - cp * dz
        east = -sl * dx + cl * dy
        up = cp * cl * dx + cp * sl * dy + sp * dz
        el = np.degrees(np.arctan2(up, np.hypot(south, east)))
        az = (np.degrees(np.arctan2(east, -south)) + 360.0) % 360.0
        bad = np.asarray(err) != 0
        el[bad] = np.nan
        az[bad] = np.nan
        return el, az

    def el_at(self, t, lat, lon, alt_m=0.0):
        el, az = self.look([t], lat, lon, alt_m)
        return float(el[0]), float(az[0])


def passes(sat, lat, lon, alt_m=0.0, start=None, hours=24.0, min_el=0.0):
    """Passes of `sat` over (lat, lon) from `start` for `hours`:
    [{aos, los, tmax, max_el, az_aos, az_los, az_max}] (unix times, degrees),
    soonest first. A pass already in progress at `start` is included with its
    real AOS (searched backwards). Only passes reaching min_el are kept."""
    t0 = time.time() if start is None else start
    t = np.arange(t0 - 20 * 60, t0 + hours * 3600.0 + STEP_S, STEP_S)
    el, _az = sat.look(t, lat, lon, alt_m)
    el = np.nan_to_num(el, nan=-90.0)
    up = el > 0
    out = []
    i = 0
    n = len(t)
    while i < n:
        if not up[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and up[j + 1]:
            j += 1
        if i == 0 or j == n - 1:                 # cut off by the window: skip it
            i = j + 1
            continue
        aos = _edge(sat, lat, lon, alt_m, t[i - 1], t[i])
        los = _edge(sat, lat, lon, alt_m, t[j + 1], t[j])
        tm, em = _peak(sat, lat, lon, alt_m, aos, los)
        if los >= t0 and em >= min_el:
            out.append({"aos": aos, "los": los, "tmax": tm, "max_el": em,
                        "az_aos": sat.el_at(aos, lat, lon, alt_m)[1],
                        "az_los": sat.el_at(los, lat, lon, alt_m)[1],
                        "az_max": sat.el_at(tm, lat, lon, alt_m)[1]})
        i = j + 1
    return out


def _edge(sat, lat, lon, alt_m, below, above):
    """Time the satellite crosses the horizon between t=below (el<0) and
    t=above (el>0), to a second."""
    a, b = float(below), float(above)
    while abs(b - a) > 1.0:
        m = (a + b) / 2
        if sat.el_at(m, lat, lon, alt_m)[0] > 0:
            b = m
        else:
            a = m
    return (a + b) / 2


def _peak(sat, lat, lon, alt_m, a, b):
    """(time, elevation) of the highest point between a and b (golden section)."""
    g = (math.sqrt(5) - 1) / 2
    c, d = b - g * (b - a), a + g * (b - a)
    fc, fd = sat.el_at(c, lat, lon, alt_m)[0], sat.el_at(d, lat, lon, alt_m)[0]
    while b - a > 2.0:
        if fc > fd:
            b, d, fd = d, c, fc
            c = b - g * (b - a)
            fc = sat.el_at(c, lat, lon, alt_m)[0]
        else:
            a, c, fc = c, d, fd
            d = a + g * (b - a)
            fd = sat.el_at(d, lat, lon, alt_m)[0]
    m = (a + b) / 2
    return m, sat.el_at(m, lat, lon, alt_m)[0]
