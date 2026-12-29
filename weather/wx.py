"""weather · where you are, and the forecast + alerts for it from the US National
Weather Service (api.weather.gov: free, no key, US only), cached for offline.

    data = wx.fetch(lat, lon)     # network; also writes the cache
    data = wx.cached()            # the last fetch, or None
    wx.geocode("topeka ks")       # -> (lat, lon); "39.0 -95.7" works without network

data: {name, lat, lon, t (fetched, unix), off (place's UTC offset, s),
       hours: [{t, off, temp, short, wind, pop, rh}], temps in F, newest first hour
              (off: that hour's own UTC offset; DST can change it mid-forecast)
       days:  [{name, t, day, temp, short, detail, wind, pop}],
       alerts: [{event, level, until, headline, text, src}], alerts_ok,
       stations: [nearest observation station ids, e.g. KTOP, KFOE]}

NWS calls (all with a generic User-Agent, as their docs ask; nothing personal):
/points/{lat},{lon} -> grid + forecast URLs + town (cached per place, 30 days),
.../stations?limit=8 (once per place: lets a radio METAR be matched to here),
then forecast, forecast/hourly and /alerts/active?point= on every update.
Shapes checked against live responses, 2026-12-21.
"""
import datetime as dt
import json
import os
import re
import time

import cp0

FAKE = (os.environ.get("CP0_FAKE") == "1"
        or (cp0.HEADLESS and os.environ.get("CP0_REAL") != "1"))

API = cp0.setting("WEATHER_API", "https://api.weather.gov").rstrip("/")
GEOCODER = "https://nominatim.openstreetmap.org/search"
HEADERS = {"User-Agent": "cp0-weather (cardputer app)", "Accept": "application/geo+json"}
CACHE = os.path.expanduser("~/.cache/cp0/weather")
PLACE_FILE = os.path.expanduser("~/.local/state/cp0/weather-place.json")
SAMPLE_AT = (39.05, -95.68)        # previews only: a neutral sample place
HOURS, DAYS = 48, 14               # periods kept


# ---------------------------------------------------------------- location
def home():
    """(lat, lon) from the LOCATION setting (WEATHER_HOME still works), else None."""
    h = cp0.location("WEATHER_HOME")
    return (h["lat"], h["lon"]) if h else None


def _latlon(s):
    """'39.0 -95.7' / '39.0,-95.7' -> (lat, lon), else None."""
    m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*", s)
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def saved_place():
    """The place typed with `l` ({lat, lon, q}), or None (= gps, else home)."""
    try:
        with open(PLACE_FILE) as f:
            p = json.load(f)
        return p if isinstance(p.get("lat"), (int, float)) else None
    except (OSError, ValueError, AttributeError):
        return None


def save_place(p):
    if FAKE:
        return
    try:
        if p is None:
            os.remove(PLACE_FILE)
        else:
            _write(PLACE_FILE, p)
    except OSError:
        pass


def geocode(q):
    """A typed place -> (lat, lon). Coordinates parse locally; a town or zip
    is looked up on OpenStreetMap (US only, the NWS covers nothing else)."""
    ll = _latlon(q)
    if ll:
        return ll
    if FAKE:
        return SAMPLE_AT                                # previews
    r = cp0.fetch(GEOCODER + "?format=jsonv2&limit=1&countrycodes=us&q="
                  + _quote(q), headers={"User-Agent": HEADERS["User-Agent"]}, timeout=10)
    r.raise_for_status()
    hits = r.json()
    if not hits:
        raise LookupError("no place called '%s'" % q)
    return (float(hits[0]["lat"]), float(hits[0]["lon"]))


def _quote(s):
    from urllib.parse import quote
    return quote(s.strip())


# ---------------------------------------------------------------- fetching
def _get(url):
    last = None
    for _ in range(2):                  # the NWS answers 500 now and then: once more
        r = cp0.fetch(url, headers=HEADERS, timeout=12)
        if r.status_code < 500:
            r.raise_for_status()
            return r.json()
        last = r
        time.sleep(1)
    last.raise_for_status()


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


def _read(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def point(lat, lon):
    """Grid lookup for a place, cached 30 days (NWS grids rarely change)."""
    path = os.path.join(CACHE, "point-%.2f_%.2f.json" % (lat, lon))
    p = _read(path)
    if p and time.time() - p.get("t", 0) < 30 * 86400:
        return p
    pr = _get("%s/points/%.4f,%.4f" % (API, lat, lon))["properties"]
    rel = (pr.get("relativeLocation") or {}).get("properties") or {}
    p = {"t": time.time(), "forecast": pr["forecast"], "hourly": pr["forecastHourly"],
         "name": " ".join(x for x in (rel.get("city"), rel.get("state")) if x) or "here",
         "stations": []}
    try:
        st = _get(pr["observationStations"] + "?limit=8")
        p["stations"] = [f["properties"]["stationIdentifier"] for f in st["features"]][:8]
    except Exception:  # noqa: BLE001 - only used to match radio METARs
        pass
    _write(path, p)
    return p


def fetch(lat, lon):
    """Forecast + hourly + alerts for a place, cached in CACHE/last.json."""
    if FAKE:
        return sample()
    lat, lon = round(lat, 4), round(lon, 4)
    p = point(lat, lon)
    days = _get(p["forecast"])["properties"]["periods"]
    hours = _get(p["hourly"])["properties"]["periods"]
    try:
        alerts, ok = _get("%s/alerts/active?point=%.4f,%.4f" % (API, lat, lon))["features"], True
    except Exception:  # noqa: BLE001 - a forecast without alerts beats none
        alerts, ok = [], False
    data = build(p["name"], lat, lon, hours, days, alerts, ok, p.get("stations", []))
    prev = cached()
    if not ok and prev and (prev["lat"], prev["lon"]) == (lat, lon):
        data["alerts"] = live_alerts(prev)          # keep the last known alerts, not none
    _write(os.path.join(CACHE, "last.json"), data)
    return data


def cached():
    if FAKE:
        return None
    return _read(os.path.join(CACHE, "last.json"))


# ---------------------------------------------------------------- parsing
def _ts(iso):
    return dt.datetime.fromisoformat(iso).timestamp() if iso else None


def _wind(direction, speed):
    s = (speed or "").replace(" to ", "-").strip()
    if not s or s.startswith("0 "):
        return "calm"
    return ("%s %s" % ((direction or "").lower(), s)).strip()


def _pop(p):
    return ((p.get("probabilityOfPrecipitation") or {}).get("value")) or 0


def _off(iso, default):
    """The UTC offset (s) an NWS time carries: each period has its own, so a
    forecast across a DST change shows the right local hour on both sides."""
    try:
        return int(dt.datetime.fromisoformat(iso).utcoffset().total_seconds())
    except (TypeError, ValueError, AttributeError):
        return default


def build(name, lat, lon, hours, days, alerts, alerts_ok=True, stations=()):
    """Raw NWS periods / alert features -> the compact dict the app keeps."""
    off = 0
    if hours:
        off = int(dt.datetime.fromisoformat(hours[0]["startTime"]).utcoffset().total_seconds())
    hs = [{"t": _ts(h["startTime"]), "off": _off(h["startTime"], off), "temp": h.get("temperature"),
           "short": (h.get("shortForecast") or "").lower(),
           "wind": _wind(h.get("windDirection"), h.get("windSpeed")), "pop": _pop(h),
           "rh": (h.get("relativeHumidity") or {}).get("value")} for h in hours[:HOURS]]
    ds = [{"name": (d.get("name") or "").lower(), "t": _ts(d["startTime"]),
           "end": _ts(d.get("endTime")), "day": bool(d.get("isDaytime")),
           "temp": d.get("temperature"), "short": (d.get("shortForecast") or "").lower(),
           "detail": d.get("detailedForecast") or "",
           "wind": _wind(d.get("windDirection"), d.get("windSpeed")), "pop": _pop(d)}
          for d in days[:DAYS]]
    al = []
    for f in alerts:
        pr = f.get("properties", f)
        if pr.get("status", "Actual") != "Actual":
            continue
        sev = pr.get("severity") or ""
        text = "\n\n".join(re.sub(r"(?<!\n)\n(?!\n)", " ", x.strip())     # unwrap NWS's 70 cols
                           for x in (pr.get("description"), pr.get("instruction")) if x)
        al.append({"event": (pr.get("event") or "alert").lower(),
                   "level": "warning" if sev in ("Extreme", "Severe") else "notice",
                   "until": _ts(pr.get("ends") or pr.get("expires")),
                   "headline": pr.get("headline") or "", "text": text,
                   "sender": pr.get("senderName") or "", "src": "wifi"})
    al.sort(key=lambda a: a["level"] != "warning")
    return {"name": name, "lat": lat, "lon": lon, "t": time.time(), "off": off, "hours": hs,
            "days": ds, "alerts": al, "alerts_ok": alerts_ok, "stations": list(stations)}


def upcoming(data, now=None):
    """(hours, days) not yet over."""
    now = time.time() if now is None else now
    hs = [h for h in data.get("hours", []) if h["t"] and h["t"] + 3600 > now]
    ds = [d for d in data.get("days", []) if (d.get("end") or d["t"] + 43200) > now]
    return hs, ds


def live_alerts(data, now=None):
    now = time.time() if now is None else now
    return [a for a in data.get("alerts", []) if not a["until"] or a["until"] > now]


# ---------------------------------------------------------------- time words
def local(ts, off):
    return dt.datetime.fromtimestamp(ts, dt.timezone(dt.timedelta(seconds=off)))


def hour(ts, off):
    """'8p', '12a': an hour at the place, short."""
    h = local(ts, off).hour
    return "%d%s" % (h % 12 or 12, "a" if h < 12 else "p")


def clock(ts, off, now=None):
    """'9 am', '4:30 pm', 'tue 9 am' (another day, 18 h+ away), at the place."""
    t = local(ts, off)
    s = "%d%s %s" % (t.hour % 12 or 12, (":%02d" % t.minute) if t.minute else "",
                     "am" if t.hour < 12 else "pm")
    now = time.time() if now is None else now
    if t.date() != local(now, off).date() and abs(ts - now) > 18 * 3600:
        s = t.strftime("%a").lower() + " " + s      # "until 9 am" at 6 pm needs no day
    return s


def ago(ts, now=None):
    s = max(0, (time.time() if now is None else now) - ts)
    if s < 90:
        return "just now"
    if s < 3600:
        return "%d min ago" % (s // 60)
    if s < 2 * 86400:
        return "%d h ago" % (s // 3600)
    return "%d days ago" % (s // 86400)


# ---------------------------------------------------------------- sample
# Previews only. Values are a real NWS answer from
# 2026-12-21 (hourly from 6 pm, daily from "tonight"), moved to start now.
_H = [(42, "Mostly Cloudy", "W", 15, 10, 61), (40, "Mostly Clear", "W", 15, 10, 67),
      (38, "Mostly Clear", "W", 15, 10, 72), (36, "Mostly Clear", "W", 10, 10, 79),
      (34, "Partly Cloudy", "W", 15, 4, 81), (33, "Partly Cloudy", "W", 15, 4, 81),
      (32, "Partly Cloudy", "W", 15, 4, 81), (31, "Mostly Clear", "W", 15, 4, 84),
      (29, "Mostly Clear", "W", 10, 4, 89), (28, "Mostly Clear", "NW", 5, 4, 93),
      (28, "Clear", "NW", 5, 0, 94), (27, "Clear", "NW", 5, 0, 94),
      (26, "Sunny", "NW", 5, 0, 93), (26, "Sunny", "N", 5, 0, 93), (29, "Sunny", "N", 5, 0, 86),
      (34, "Sunny", "NW", 10, 0, 69), (40, "Sunny", "NW", 10, 0, 49), (42, "Sunny", "NW", 10, 0, 39),
      (45, "Sunny", "NW", 10, 0, 33), (46, "Sunny", "NW", 10, 0, 30), (47, "Sunny", "NW", 10, 0, 27),
      (48, "Sunny", "NW", 10, 0, 24), (47, "Sunny", "NW", 10, 0, 23), (44, "Sunny", "N", 5, 0, 24)]
_D = [("Tonight", 24, "Partly Cloudy", "W", "5 to 15 mph", 10,
       "Partly cloudy, with a low around 24. West wind 5 to 15 mph, with gusts as high as 25 mph."),
      ("Tuesday", 48, "Sunny", "NW", "5 to 10 mph", 0,
       "Sunny, with a high near 48. Northwest wind 5 to 10 mph, with gusts as high as 20 mph."),
      ("Tuesday Night", 21, "Clear", "NE", "0 to 5 mph", 0,
       "Clear, with a low around 21. Northeast wind 0 to 5 mph."),
      ("Wednesday", 50, "Sunny", "NE", "5 to 10 mph", 0,
       "Sunny, with a high near 50. Northeast wind 5 to 10 mph."),
      ("Wednesday Night", 22, "Partly Cloudy", "SE", "0 to 5 mph", 0,
       "Partly cloudy, with a low around 22. Southeast wind 0 to 5 mph."),
      ("Thursday", 55, "Mostly Sunny", "", "0 mph", 0, "Mostly sunny, with a high near 55."),
      ("Thursday Night", 28, "Partly Cloudy", "", "0 mph", 0, "Partly cloudy, with a low around 28."),
      ("Christmas Day", 61, "Sunny", "", "0 mph", 0, "Sunny, with a high near 61.")]
_A = [("Extreme Cold Warning", "Severe", 15,
       "* WHAT...Dangerously cold wind chills as low as 19 expected.\n\n"
       "* WHERE...Sample County.", "Dress in layers if you must go outside."),
      ("Wind Advisory", "Moderate", 10,
       "* WHAT...West winds 20 to 30 mph with gusts to 50 mph.\n\n"
       "* WHERE...Sample County.", "Use extra caution driving.")]


def sample():
    tz = dt.timezone(dt.timedelta(hours=-8))
    t0 = dt.datetime.now(tz).replace(minute=0, second=0, microsecond=0)
    iso = lambda d: d.isoformat()                              # noqa: E731
    hours = [{"startTime": iso(t0 + dt.timedelta(hours=i)), "temperature": t,
              "shortForecast": s, "windDirection": wd, "windSpeed": "%d mph" % ws,
              "probabilityOfPrecipitation": {"value": pop}, "relativeHumidity": {"value": rh}}
             for i, (t, s, wd, ws, pop, rh) in enumerate(_H)]
    d0 = t0.replace(hour=18) - dt.timedelta(days=1 if t0.hour < 6 else 0)
    days = [{"name": n, "startTime": iso(d0 + dt.timedelta(hours=12 * i)),
             "endTime": iso(d0 + dt.timedelta(hours=12 * i + 12)), "isDaytime": i % 2 == 1,
             "temperature": t, "shortForecast": s, "windDirection": wd, "windSpeed": ws,
             "probabilityOfPrecipitation": {"value": pop}, "detailedForecast": det}
            for i, (n, t, s, wd, ws, pop, det) in enumerate(_D)]
    alerts = [{"event": e, "severity": sev, "ends": iso(t0 + dt.timedelta(hours=h)),
               "headline": e + " (sample)", "description": d, "instruction": ins,
               "senderName": "NWS (sample)", "status": "Actual"}
              for e, sev, h, d, ins in _A]
    data = build("Sample Town", SAMPLE_AT[0], SAMPLE_AT[1], hours, days, alerts,
                 stations=["KTOP", "KFOE"])
    data["sample"] = True
    return data


if __name__ == "__main__":          # python3 wx.py [lat lon]: one real fetch, in words
    import sys
    la, lo = (float(sys.argv[1]), float(sys.argv[2])) if len(sys.argv) == 3 else (home() or (None, None))
    if la is None:
        sys.exit("no location: python3 wx.py LAT LON, or set LOCATION=lat,lon in ~/.config/cp0/settings")
    try:
        d = fetch(la, lo)
        src = "fetched"
    except Exception as e:  # noqa: BLE001
        d, src = cached(), "offline (%s), cache" % type(e).__name__
    if not d:
        sys.exit("no forecast and no cache")
    hs, ds = upcoming(d)
    print("%s · %s %s · %d hours, %d periods, %d alerts, stations %s" % (
        d["name"], src, ago(d["t"]), len(hs), len(ds), len(live_alerts(d)), ",".join(d["stations"][:3])))
    if hs:
        print("now %s°F %s, wind %s" % (hs[0]["temp"], hs[0]["short"], hs[0]["wind"]))
    for a in live_alerts(d):
        print("alert: %s until %s" % (a["event"], clock(a["until"], d["off"]) if a["until"] else "?"))
