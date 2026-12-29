#!/usr/bin/env python3
"""weather: what the weather is doing here, at a glance.

Pages (left/right): now · hours · days · radio.
  now     active alerts on top (red = warning, yellow = advisory/watch), the
          temperature, sky and wind this hour, the next 12 hours, what's next.
  hours   the next 48 hours, one per row.
  days    the NWS 7-day forecast; enter reads a period in full.
  radio   r listens for ~2.5 min (radio.py): NOAA Weather Radio alerts,
          neighbours' weather stations, airport METARs. p plays the NOAA voice.

Local barometer: with the ENV Pro Unit on the Grove port, the now page adds
the pressure here and its 3-hour trend (baro.py).

Where: a place typed with l, else the gpsd fix, else home (LOCATION=lat,lon in
~/.config/cp0/settings), else it says "no location". Forecasts come over wi-fi
from api.weather.gov (wx.py) and are cached, so the last one shows offline
with its age. The radio is only ever used on request (shared dongle).

Preview (FAKE sample data, no network, no dongle):
    CP0_HEADLESS=1 python3 main.py
"""
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
for _sub in ("sdk/python", "sdr"):          # sdk fallback + the sdr app's decoders
    _p = os.path.normpath(os.path.join(_HERE, "..", _sub))
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.append(_p)

import cp0
import cp0widgets as w
import same
import where as WH

import baro
import radio
import wx

W, H = cp0.W, cp0.H
PAGES = ("now", "hours", "days", "radio")
REFRESH_S = 15 * 60             # an update this old is refreshed when seen
RETRY_S = 120                   # offline: try again this often
MOVED_KM = 5.0                  # gps moved this far: fetch for the new place
COLORS = {"warning": cp0.BAD, "notice": cp0.WARN, "test": cp0.MID}

HELP = """what the weather is doing here, on four pages: now, hours, days, radio.

offline, the last forecast shows with its age. the forecast comes from api.weather.gov.

with the ENV Pro unit on the grove port, the now page also shows the pressure here and how it changed over 3 hours (falling = weather usually worsening, rising = clearing).

a place can be a town, zip or "lat lon" (sym for punctuation). empty = here: the gps fix if there is one, else home (LOCATION=lat,lon in ~/.config/cp0/settings).

alerts: red = warning, yellow = advisory or watch. alerts the radio decoded show too.

the radio listen takes about 2.5 min: noaa weather radio alerts (162 mhz), neighbours' weather stations (433/915 mhz), airport reports (978 mhz, rarely heard indoors). it borrows the sdr dongle, then gives it back. the voice plays once a listen has found the station."""

KEYS = [("left/right", "change page"),
        ("up/down", "scroll"),
        ("enter", "details (now: alerts; listening: skip a step)"),
        ("u", "update over wi-fi"),
        ("l", "set the place"),
        ("a", "alerts"),
        ("r", "listen on the radio"),
        ("p", "play or stop the noaa voice")]


def fit(app, s, width, size=13, bold=False):
    """s cut to fit `width` px, with an ellipsis."""
    if app.text_width(s, size, bold) <= width:
        return s
    while s and app.text_width(s + "…", size, bold) > width:
        s = s[:-1]
    return s.rstrip() + "…"


def short_name(name):
    """'tuesday night' -> 'tue night', 'tonight' stays."""
    days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    for d in days:
        if name.startswith(d):
            return d[:3] + name[len(d):]
    return name


def radio_alerts():
    """NOAA alerts decoded from the radio (here or by the sdr app) still in force."""
    now = time.time()
    out = []
    for a in same.Alerts(fake=wx.FAKE).history:
        lvl = same.severity(a)
        if lvl != "test" and a["until"] > now:
            out.append({"event": a["event"], "level": lvl, "until": a["until"],
                        "headline": "heard on noaa weather radio", "src": "radio",
                        "text": "\n".join(same.describe(a))})
    return out


class Weather:
    def __init__(self, app):
        self.app = app
        self.data = wx.sample() if wx.FAKE else wx.cached()
        self.src = "sample" if wx.FAKE else "cache"
        self.err = None
        self.job = None
        self.tried = 0.0
        self.how = "home"
        self.page, self.sel = 0, [0, 0, 0, 0]
        self.check = radio.Check()
        self.where = WH.Where()
        if not wx.FAKE:
            self.where.start()
        self.ralerts = radio_alerts()
        self._checked = self.check.running
        self.baro = baro.Baro()
        self.baro.start()

    # ---------------------------------------------------------- location + data
    def want(self):
        """(lat, lon, how) to show: typed place, else gps, else home."""
        p = wx.saved_place()
        if p:
            return p["lat"], p["lon"], "place"
        fix = self.where.fix() if not wx.FAKE else None
        if fix:
            return round(fix["lat"], 2), round(fix["lon"], 2), "gps"
        h = wx.home()
        return (h[0], h[1], "home") if h else None

    def update(self, force=False):
        if self.job is not None or wx.FAKE:
            return
        w = self.want()
        if w is None:
            self.err = "no location"
            return
        lat, lon, how = w
        d = self.data
        far = d is None or WH.distance_km(d["lat"], d["lon"], lat, lon) > MOVED_KM
        stale = d is None or time.time() - d["t"] > REFRESH_S
        if force or ((far or stale) and time.time() - self.tried > RETRY_S):
            self.tried = time.time()
            self.how = how
            self.job = self.app.background(wx.fetch, lat, lon)

    def poll(self):
        j = self.job
        if j is not None and j["done"]:
            self.job = None
            if j.get("error"):
                e = j["error"]
                self.err = "offline" if ("Connection" in e or "Timeout" in e or "resolve" in e) \
                    else e.split(":")[0].lower()
            else:
                self.data, self.src, self.err = j["result"], "wifi", None
                self.data["how"] = getattr(self, "how", "home")
        self.check.poll_play()
        if self._checked and not self.check.running:     # a listen just finished
            self.ralerts = radio_alerts()
        self._checked = self.check.running

    def alerts(self):
        now = time.time()
        al = wx.live_alerts(self.data, now) if self.data else []
        # radio alerts were filtered when loaded; drop any that ran out since
        return al + [a for a in self.ralerts if a["until"] > now]

    def label(self):
        """The discreet source line, top right."""
        if self.job is not None:
            return "updating..."
        d = self.data
        if d is None:
            return "via radio" if self.radio_now() else ""
        how = "gps · " if d.get("how") == "gps" else ""
        if d.get("sample"):
            return how + "sample"
        if self.src == "wifi" and time.time() - d["t"] < REFRESH_S:
            return how + "via wifi"
        return how + ("offline · " if self.err else "cached ") + wx.ago(d["t"])

    def radio_now(self):
        """(temp, words, from) out of the last listen, or None: the nearest
        airport's METAR, else the neighbour station heard most."""
        r = self.check.result
        if not r:
            return None
        near = (self.data or {}).get("stations") or []
        ms = sorted(r.get("metars", []), key=lambda m: near.index(m["where"]) if m["where"] in near else 99)
        for m in ms:
            v = radio.metar(m["text"])
            if v["temp"] is not None:
                return v["temp"], " · ".join(x for x in (v["wx"] or v["sky"], v["wind"]) if x), \
                    m["where"].lower() + " metar"
        sts = sorted((s for s in r.get("stations", []) if s["temp"] is not None),
                     key=lambda s: -s["count"])
        if sts:
            s = sts[0]
            return round(s["temp"]), ("%d%% humid" % s["rh"]) if s["rh"] is not None else "", \
                "nearby station"
        return None

    # ---------------------------------------------------------- drawing
    def draw(self):
        app = self.app
        app.clear()
        d = self.data
        name = (d["name"] if d else "weather").lower()
        if self.page:
            name += " · " + PAGES[self.page]
        right = self.label()
        room = W - 28 - (app.text_width(right, 12) if right else 0)
        app.title(fit(app, name, room, 15, True), right=right)
        getattr(self, "draw_" + PAGES[self.page])()
        app.show()

    def draw_now(self):
        app, d = self.app, self.data
        al = self.alerts()
        y = 30
        if al:
            a = al[0]
            when = (" · until " + wx.clock(a["until"], d["off"] if d else 0)) if a["until"] else ""
            more = "+%d" % (len(al) - 1) if len(al) > 1 else ""
            app.text(8, y, fit(app, a["event"] + when, W - 44, 13, True), size=13, bold=True,
                     color=COLORS[a["level"]])
            if more:
                app.text(8, y + 1, more, size=12, color=cp0.MID, align="right", width=W - 16)
        y = 48
        hs, ds = wx.upcoming(d) if d else ([], [])
        if not hs:
            rn = self.radio_now()
            if rn:
                self.big(y, rn[0], rn[1], rn[2], self.baro.line() or "")
            else:
                why = "no forecast yet (%s)." % self.err if self.err else "no forecast yet."
                how = "on wi-fi press u," if self.err != "no location" else "press l to type a place,"
                for i, ln in enumerate((why, how, "or r to listen on the radio.")):
                    app.text(0, 64 + i * 18, ln, size=13, color=cp0.MID, align="center", width=W)
                if self.baro.line():
                    app.text(0, 126, "here: " + self.baro.line(), size=12, color=cp0.MID,
                             align="center", width=W)
            app.hint("r radio · u update · l place · ? help")
            return
        now = hs[0]
        parts = []
        if now["pop"] >= 20:
            parts.append("rain %d%%" % now["pop"])
        if self.baro.line():                       # the ENV Pro's barometer, here
            parts.append(self.baro.line())
        if now["rh"] is not None:
            parts.append("%d%% humid" % now["rh"])
        extra = " · ".join(parts)
        self.big(y, now["temp"], now["short"], now["wind"], extra)
        # the next 12 hours, every 2
        cells = hs[2:14:2]
        cw = (W - 16) // max(1, len(cells))
        for i, h in enumerate(cells):
            x = 8 + i * cw
            app.text(x, 104, wx.hour(h["t"], h.get("off", d["off"])), size=11, color=cp0.MID, align="center", width=cw)
            app.text(x, 117, "%s°" % h["temp"], size=13, align="center", width=cw)
        # what's next: the coming forecast periods
        if ds:
            nxt = ["%s %s°" % (short_name(ds[0]["name"]), ds[0]["temp"])]
            if len(ds) > 1:
                nxt.append("%s %s° %s" % (short_name(ds[1]["name"]), ds[1]["temp"], ds[1]["short"]))
            app.text(8, 137, fit(app, "  ·  ".join(nxt), W - 16, 12), size=12, color=cp0.MID)
        app.hint(("enter alerts · " if al else "") + "‹› more · r radio · u update")

    def big(self, y, temp, line1, line2="", line3=""):
        app = self.app
        t = "%s°" % temp
        app.text(8, y - 4, t, size=34, bold=True)
        x = 8 + app.text_width(t, 34, True) + 12
        app.text(x, y, fit(app, line1, W - 8 - x, 15), size=15)
        if line2:
            app.text(x, y + 20, fit(app, line2, W - 8 - x, 13), size=13, color=cp0.MID)
        if line3:
            app.text(x, y + 36, fit(app, line3, W - 8 - x, 12), size=12, color=cp0.MID)

    def draw_hours(self):
        app, d = self.app, self.data
        hs = wx.upcoming(d)[0] if d else []
        if not hs:
            app.text(0, 75, "no hourly forecast yet", size=13, color=cp0.MID, align="center", width=W)
        else:
            self.sel[1] = min(self.sel[1], len(hs) - 1)
            rows = []
            for h in hs:
                left = "%4s  %3s°  %s" % (wx.hour(h["t"], h.get("off", d["off"])), h["temp"], h["short"])
                right = h["wind"] + (" · %d%%" % h["pop"] if h["pop"] >= 20 else "")
                rows.append((fit(app, left, W - 36 - app.text_width(right, 11), 13), right))
            app.list(rows, self.sel[1], y=30, bottom=150, row_h=20, size=13)
        app.hint("‹› pages · up/down scroll · u update")

    def draw_days(self):
        app, d = self.app, self.data
        ds = wx.upcoming(d)[1] if d else []
        if not ds:
            app.text(0, 75, "no forecast yet", size=13, color=cp0.MID, align="center", width=W)
        else:
            self.sel[2] = min(self.sel[2], len(ds) - 1)
            rows = []
            for p in ds:
                left = "%-9s %3s°" % (short_name(p["name"])[:9], p["temp"])
                rows.append((left, fit(app, p["short"] + (" · %d%%" % p["pop"] if p["pop"] >= 20 else ""),
                                       150, 11)))
            app.list(rows, self.sel[2], y=30, bottom=150, row_h=20, size=13)
        app.hint("enter details · ‹› pages · ? help")

    def draw_radio(self):
        app, c = self.app, self.check
        top = 30
        if c.playing:
            app.text(8, top, "playing noaa %.3f · p stops" % c.player.freq, size=13, color=cp0.ACCENT)
            top += 20
        if c.running:
            step = next((s for s in radio.STEPS if s[0] == c.step), None)
            label = step[1] if step else "starting..."
            n = [s[0] for s in radio.STEPS].index(c.step) + 1 if step else 0
            app.text(8, top + 4, "%d/%d  %s" % (n, len(radio.STEPS), label), size=15, bold=True)
            w.meter(app, 8, top + 30, W - 16, c.frac)
            app.text(8, top + 52, fit(app, c.live, W - 16, 13), size=13, color=cp0.MID)
            app.hint("enter skip step · esc quit")
            return
        if c.note:
            for i, ln in enumerate(app.wrap(c.note, W - 16, 13)[:2]):
                app.text(8, top + i * 17, ln, size=13, color=cp0.WARN)
            top += 38
        rows = self.radio_rows()
        if rows:
            self.sel[3] = min(self.sel[3], len(rows) - 1)
            app.list([(r[0], r[1]) for r in rows], self.sel[3], y=top, bottom=150, row_h=20, size=13)
        elif not c.note:
            for i, ln in enumerate(("listen for the weather on the radio:",
                                    "noaa alerts · neighbours' stations",
                                    "· airport reports. about 2½ min.")):
                app.text(8, top + 4 + i * 18, ln, size=13, color=cp0.MID if i else cp0.WHITE)
        p = "p noaa voice · " if self.noaa_mhz() else ""
        app.hint(("p stop · " if c.playing else p) + "r listen · ‹› pages")

    def noaa_mhz(self):
        r = self.check.result
        return ((r or {}).get("noaa") or {}).get("mhz")

    def radio_rows(self):
        """[(left, right, detail text)] for the last listen."""
        r = self.check.result
        if not r:
            return []
        when = wx.ago(r["t"])
        rows = []
        n = r.get("noaa")
        if n and n["mhz"]:
            al = n["alerts"]
            rows.append(("noaa %.3f" % n["mhz"], ", ".join(a["event"] for a in al) or "no alert",
                         "noaa weather radio on %.3f mhz, %.0f db over the noise.\n\n" % (n["mhz"], n["above"])
                         + ("\n\n".join("\n".join(same.describe(a)) for a in al) if al
                            else "no alert header was sent while listening (%s)." % when)))
        elif n:
            rows.append(("noaa radio", "no station heard",
                         "no noaa weather radio channel (162.400-162.550 mhz) stood out of the noise. "
                         "a longer antenna, or a window, helps."))
        for s in r.get("stations", []):
            rows.append((s["name"].lower()[:18], radio.station_words(s),
                         "%s (id %s)\n%s\nheard %d times, last %s." % (
                             s["name"], s["id"], radio.station_words(s), s["count"], wx.ago(s["last"]))))
        for m in r.get("metars", []):
            rows.append((m["where"].lower() + " metar", m["words"] or "report",
                         m["text"] + "\n\nreport time %s (utc day+time)." % m["time"]))
        if not r.get("stations") and "433" not in r.get("notes", {}):
            rows.append(("433/915 mhz", "no station heard", "no weather station was heard. "
                         "most send every 15-60 s, so a longer listen may catch one."))
        if not r.get("metars") and "978" not in r.get("notes", {}):
            rows.append(("978 fis-b", "%d frames" % r.get("uplinks", 0) if r.get("uplinks") else "nothing heard",
                         "faa ground stations send airport weather (metars) on 978 mhz. "
                         "indoors it is rarely heard; outside, with a clear view, more often."))
        for k, why in r.get("notes", {}).items():
            rows.append((k, why, "%s: %s" % (k, why)))
        if r.get("sample"):
            rows = [(a, b, c + "\n\n(sample data)") for a, b, c in rows]
        return rows

    # ---------------------------------------------------------- keys
    def key(self, k):
        app, n = self.app, k.name
        if n in ("?", "help"):
            app.message(HELP, title="weather", keys=KEYS)
        elif n == "left":
            self.page = (self.page - 1) % len(PAGES)
        elif n == "right":
            self.page = (self.page + 1) % len(PAGES)
        elif n in ("up", "down"):
            self.sel[self.page] = max(0, self.sel[self.page] + (1 if n == "down" else -1))
        elif n == "u":
            self.err = None
            self.update(force=True)
        elif n == "l":
            self.place()
        elif n == "a" or (n == "enter" and self.page == 0):
            self.show_alerts()
        elif n == "enter" and self.page == 2 and self.data:
            ds = wx.upcoming(self.data)[1]
            if ds:
                p = ds[min(self.sel[2], len(ds) - 1)]
                app.message(p["detail"] or p["short"], title=p["name"])
        elif n == "enter" and self.page == 3:
            if self.check.running:
                self.check.skip()
            else:
                rows = self.radio_rows()
                if rows:
                    r = rows[min(self.sel[3], len(rows) - 1)]
                    app.message(r[2], title=r[0])
        elif n == "r":
            self.page = 3
            self.check.start()
        elif n == "p" and not self.check.running:
            if self.check.playing:
                self.check.stop_play()
            elif self.noaa_mhz():
                why = self.check.play(self.noaa_mhz())
                if why:
                    app.message(why, title="noaa voice")
            self.page = 3

    def show_alerts(self):
        app, d = self.app, self.data
        al = self.alerts()
        off = d["off"] if d else 0
        if not al:
            # only say "no alerts" when an alert check actually worked
            if not d:
                msg = ("alert status unknown: no forecast has loaded yet, so the alert feed "
                       "hasn't been checked. u updates, r listens on the radio.")
            elif not d.get("alerts_ok", True):
                msg = ("alerts unavailable for %s: the alert feed did not answer (%s). "
                       "u tries again." % (d.get("name", "here").lower(), wx.ago(d["t"])))
            else:
                msg = "no active alerts for %s (checked %s)." % (d.get("name", "here").lower(),
                                                                wx.ago(d["t"]))
            app.message(msg, title="alerts")
            return
        sel = 0
        while app.running:
            rows = ["%s%s" % (a["event"], " · until " + wx.clock(a["until"], off) if a["until"] else "")
                    for a in al]
            c = app.menu(rows, title="alerts", selected=sel)
            if c is None:
                return
            sel, a = c, al[c]
            app.message("%s\n\n%s\n\n%s" % (a["headline"], a["text"],
                                            "via " + a["src"] + (" · " + a.get("sender", "") if a.get("sender") else "")),
                        title=a["event"])

    def place(self):
        app = self.app
        q = app.input("place: town, zip or lat lon. empty = here (gps, else home)")
        if q is None:
            return
        if not q.strip():
            wx.save_place(None)
        else:
            app.busy("finding %s..." % q.strip()[:24])
            job = app.background(wx.geocode, q)
            while app.running and not job["done"]:
                app.keys(0.1)
            if not job["done"]:                     # quit while it was looking
                return
            if job.get("error"):
                app.message("could not find that place.\n\n" + job["error"].split(":", 1)[-1].strip(),
                            title="place")
                return
            lat, lon = job["result"]
            wx.save_place({"lat": lat, "lon": lon, "q": q.strip()})
        self.err = None
        self.update(force=True)

    # ---------------------------------------------------------- loop
    def run(self):
        app = self.app
        last = None
        try:
            while app.running:
                for k in app.keys(0.25):
                    self.key(k)
                if not app.running:
                    break
                self.update()
                self.poll()
                self.baro.poll()
                c = self.check
                sig = (self.page, tuple(self.sel), id(self.data), self.src, self.err,
                       self.job is None, c.version, c.playing, int(time.time() // 30),
                       self.baro.line())
                if sig != last:
                    last = sig
                    self.draw()
        finally:
            self.check.stop()
            t = time.time() + 10                    # let it close the dongle cleanly
            while self.check.running and time.time() < t:
                time.sleep(0.1)
            self.where.stop()
            self.baro.stop()


def main():
    app = cp0.App("weather", fps=10)
    Weather(app).run()


if __name__ == "__main__":
    main()
