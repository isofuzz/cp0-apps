"""weather · what the radio can hear about the weather here, on request only
(the RTL-SDR dongle is shared, so it is claimed for one check and given back).

One check, about 2.5 minutes, three steps (enter skips one):

  noaa   rtl_power sweeps 162.400-162.550 MHz, the strongest NOAA Weather
         Radio channel is tuned (rtl_fm -> no speaker, a pipe) and SAME alert
         headers are decoded for 40 s by sdr/same.py. Real alerts land in the
         shared ~/.local/state/cp0/sdr-alerts.log, like the sdr app's.
  433    rtl_433 hops 433.92 / 915 MHz for neighbours' weather stations
         (rtlsdr.Sensors): temperature, humidity, wind, rain. Tyre sensors,
         doors and remotes are left out.
  978    rtl_sdr | dump978 | uat2text (rtlsdr.Planes band 978) for FIS-B, the
         METARs FAA ground stations send to aircraft; sdr/fisb.py reads them.
         Often nothing indoors.

Play (p) is the NOAA voice broadcast through rtlsdr.Player, exactly as the
sdr radio plays it, alerts still decoding from its tap.

Results are kept in ~/.cache/cp0/weather/radio.json. Nothing here invents a
reading: every value shown comes from a decode in this check.

On the device 2026-12-22 03:00 UTC, indoors, kit dipole: NOAA
162.500 MHz stood 34 dB over the floor, no alert header in 45 s; one
LaCrosse-TX141THBv2 station heard (41 F, 62 %); no FIS-B frame in 35 s.
Play was checked into a stand-in sink (13.8 s of 16 kHz audio arrived), not
the speaker. The METAR reader is checked against dump978's sample data and
hand-written reports only: no real FIS-B frame has been heard yet.
"""
import os
import re
import select
import subprocess
import threading
import time

import rtlsdr
import fisb
import same
import wx

NOAA = (162.400, 162.425, 162.450, 162.475, 162.500, 162.525, 162.550)
STEPS = (("noaa", "noaa weather radio", 45), ("433", "weather stations 433/915", 75),
         ("978", "airport reports 978", 35))
FAKE_S = {"noaa": 3.5, "433": 2.0, "978": 2.0}          # previews: quick
MIN_ABOVE = 8.0          # dB over the sweep's median for a channel to count as a station
RESULT = os.path.join(wx.CACHE, "radio.json")
WEATHER_KEYS = ("humidity", "wind_avg_km_h", "wind_avg_m_s", "wind_avg_mi_h",
                "rain_mm", "rain_in", "temperature_C", "temperature_F")


# ---------------------------------------------------------------- readings
def station(d):
    """rtlsdr.Sensors device -> a weather reading, or None if it is not one
    (tyres also report a temperature; doors and remotes report nothing)."""
    o = d.get("raw") or {}
    if "TPMS" in d["name"] or not any(k in o for k in WEATHER_KEYS):
        return None
    t = o.get("temperature_F")
    if t is None and "temperature_C" in o:
        t = o["temperature_C"] * 9 / 5 + 32
    wind = o.get("wind_avg_mi_h")
    if wind is None and "wind_avg_km_h" in o:
        wind = o["wind_avg_km_h"] / 1.609
    if wind is None and "wind_avg_m_s" in o:
        wind = o["wind_avg_m_s"] * 2.237
    rain = o.get("rain_in")
    if rain is None and "rain_mm" in o:
        rain = o["rain_mm"] / 25.4
    return {"name": d["name"], "id": d["id"], "count": d["count"], "last": d["last"],
            "temp": None if t is None else round(t, 1), "rh": o.get("humidity"),
            "wind": None if wind is None else round(wind), "rain": rain}


def station_words(s):
    bits = []
    if s["temp"] is not None:
        bits.append("%d°" % round(s["temp"]))
    if s["rh"] is not None:
        bits.append("%d%%" % s["rh"])
    if s["wind"] is not None:
        bits.append("%d mph" % s["wind"])
    if s["rain"] is not None:
        bits.append("rain %.2f in" % s["rain"])
    return " ".join(bits) or "heard"


SKY = {"CLR": "clear", "SKC": "clear", "NCD": "clear", "FEW": "a few clouds",
       "SCT": "partly cloudy", "BKN": "mostly cloudy", "OVC": "overcast", "VV": "sky hidden"}
WXW = {"RA": "rain", "SN": "snow", "DZ": "drizzle", "TS": "thunder", "FG": "fog", "BR": "mist",
       "HZ": "haze", "DU": "dust", "SA": "sand", "FU": "smoke", "SQ": "squalls", "GR": "hail",
       "UP": "precipitation"}


def metar(text):
    """'METAR KVCV 240355Z AUTO 20004KT 10SM CLR 07/M08 A3027 RMK AO2=' ->
    {temp (F), wind ('s 5 mph'), sky ('clear'), wx ('light rain')}; only
    the groups found are filled. Remarks (RMK...) are ignored."""
    out = {"temp": None, "wind": None, "sky": None, "wx": None}
    for t in text.replace("=", " ").split()[2:]:
        if t == "RMK":
            break
        m = re.fullmatch(r"(\d{3}|VRB)(\d{2,3})(?:G(\d{2,3}))?KT", t)
        if m:
            spd = round(int(m.group(2)) * 1.151)
            d = "vrb" if m.group(1) == "VRB" else wx_compass(int(m.group(1)))
            out["wind"] = "calm" if spd == 0 else "%s %d mph" % (d, spd) + \
                (" g%d" % round(int(m.group(3)) * 1.151) if m.group(3) else "")
            continue
        m = re.fullmatch(r"(M?\d{2})/(M?\d{2})?", t)
        if m:
            c = int(m.group(1).replace("M", "-"))
            out["temp"] = round(c * 9 / 5 + 32)
            continue
        m = re.fullmatch(r"(CLR|SKC|NCD|FEW|SCT|BKN|OVC|VV)\d*(?:CB|TCU)?", t)
        if m:
            out["sky"] = SKY[m.group(1)]                    # the last layer: the most cover
            continue
        m = re.fullmatch(r"([-+]|VC)?(MI|BC|PR|DR|BL|SH|TS|FZ)?((?:RA|SN|DZ|TS|FG|BR|HZ|DU|SA|FU|SQ|GR|UP)+)", t)
        if m and out["wx"] is None:
            g = (m.group(2) if m.group(2) == "TS" else "") + m.group(3)
            words = [WXW[g[i:i + 2]] for i in range(0, len(g), 2)]
            out["wx"] = ({"-": "light ", "+": "heavy ", "VC": "nearby "}.get(m.group(1), "")
                         + " ".join(words))
    return out


def metar_words(m):
    bits = []
    if m["temp"] is not None:
        bits.append("%d°" % m["temp"])
    bits += [x for x in (m["wx"] or m["sky"], m["wind"]) if x]
    return " · ".join(bits)


def wx_compass(deg):
    return ("n", "ne", "e", "se", "s", "sw", "w", "nw")[int((deg % 360) / 45.0 + 0.5) % 8]


# ---------------------------------------------------------------- the check
class Check:
    """Runs the three steps on a thread. Read `step`, `frac`, `live` and
    `result` from the UI; bump-only `version` says when to redraw."""

    def __init__(self):
        self.running = False
        self.step = None                # key of the step running
        self.t0 = 0.0
        self.dur = 1.0
        self.live = ""                  # what this step has heard so far, in words
        self.note = ""                  # why the check could not run / stopped
        self.version = 0
        self.result = wx._read(RESULT) if not wx.FAKE else None
        self._skip = self._stop = False
        self.player = None              # rtlsdr.Player while the noaa voice plays
        self.play_alerts = None
        self._claimed = False

    # -- control
    def start(self):
        if self.running:
            return
        self.stop_play()
        self.running, self.note = True, ""
        self._skip = self._stop = False
        threading.Thread(target=self._run, daemon=True).start()

    def skip(self):
        self._skip = True

    def stop(self):
        self._stop = True
        self.stop_play()

    @property
    def frac(self):
        return min(1.0, (time.time() - self.t0) / self.dur) if self.running else 0.0

    def _bump(self, live=None):
        if live is not None:
            self.live = live
        self.version += 1

    def _wait(self, secs, tick=None):
        """Sleep through a step, calling tick() every half second; False if
        skipped or stopped."""
        self.t0, self.dur = time.time(), secs
        end = self.t0 + secs
        while time.time() < end:
            if self._skip or self._stop:
                return False
            if tick is not None and tick() is False:
                return False
            time.sleep(0.5)
            self._bump()
        return True

    def _gone(self):
        if not rtlsdr.present():
            self.note = "the dongle is gone: unplug it and plug it back in"
            return True
        return False

    def _run(self):
        res = {"t": time.time(), "noaa": None, "stations": [], "uplinks": 0, "metars": [],
               "notes": {}}
        try:
            st = rtlsdr.status(tools=("rtl_power", "rtl_fm", "rtl_433"))
            if not st["usable"]:
                self.note = st["hint"]
                return
            who = rtlsdr.claim("weather")
            if who:
                self.note = "dongle busy: %s is using it" % who
                return
            self._claimed = True
            for key, label, secs in STEPS:
                if self._stop or self._gone():
                    break
                self._skip = False
                self.step = key
                self._bump("")
                secs = FAKE_S[key] if rtlsdr.FAKE else secs
                getattr(self, "_" + key)(res, secs)
                rtlsdr.kill_all()
            if not self._stop:
                res["sample"] = rtlsdr.FAKE
                self.result = res
                if not rtlsdr.FAKE:
                    try:
                        wx._write(RESULT, res)
                    except OSError:
                        pass
        finally:
            rtlsdr.kill_all()
            if self._claimed:
                rtlsdr.release()
                self._claimed = False
            self.running, self.step = False, None
            self._bump("")

    # -- noaa: sweep, tune the strongest channel, decode SAME headers
    def _noaa(self, res, secs):
        self._bump("finding the station...")
        self.t0, self.dur = time.time(), secs
        sw = rtlsdr.sweep(162.3, 162.65, 5000, gain=40, timeout=20)
        if sw is None:
            res["notes"]["noaa"] = "sweep failed"
            return
        lo, step, dbs = sw
        floor = sorted(dbs)[len(dbs) // 2]
        best = None
        for ch in NOAA:
            near = [v for i, v in enumerate(dbs) if abs(lo + i * step - ch) <= 0.006]
            if near and (best is None or max(near) > best[1]):
                best = (ch, max(near))
        if best is None or best[1] - floor < MIN_ABOVE:
            res["noaa"] = {"mhz": None, "above": None, "alerts": []}
            self._bump("no station strong enough")
            return
        mhz, above = best[0], round(best[1] - floor, 1)
        res["noaa"] = {"mhz": mhz, "above": above, "alerts": []}
        heard = []
        dec = same.Alerts(rate=16000, fake=rtlsdr.FAKE, on_alert=heard.append)
        self._bump("%.3f mhz · listening for alerts" % mhz)
        if rtlsdr.FAKE:
            dec.start()
            self._wait(secs - (time.time() - self.t0) + 0.0, lambda: dec.sync(True, 16000))
        else:
            cmd, rate = rtlsdr.fm_cmd(rtlsdr.band("wx"), mhz)
            dec.rate = rate
            fm = rtlsdr.spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            dec.start()
            if dec.state == "missing":
                res["notes"]["noaa"] = "no multimon-ng"
            end = self.t0 + secs
            fd = fm.stdout.fileno()
            while time.time() < end and not (self._skip or self._stop):
                r, _, _ = select.select([fd], [], [], 0.5)
                if r:
                    b = os.read(fd, 8192)
                    if not b:
                        res["notes"]["noaa"] = "rtl_fm stopped"
                        break
                    dec.feed(b)
                dec.sync(True, rate)
                self._bump()
            rtlsdr.kill(fm)
        time.sleep(0.3 if not rtlsdr.FAKE else 0)          # let the decoder finish a burst
        dec.stop()
        res["noaa"]["alerts"] = [dict(a) for a in heard]

    # -- 433 / 915: neighbours' weather stations
    def _433(self, res, secs):
        s = rtlsdr.Sensors(extra=["-f", "433.92M", "-f", "915M", "-H", str(secs // 2)])
        s.start()

        def tick():
            got = [x for x in (station(d) for d in s.devices()) if x]
            res["stations"] = got
            self.live = "%d station%s heard" % (len(got), "" if len(got) == 1 else "s")
            if not s.alive():
                res["notes"]["433"] = s.error or "rtl_433 stopped"
                return False
            return None

        self._bump("listening...")
        self._wait(secs, tick)
        tick()
        s.stop()

    # -- 978: FIS-B METARs
    def _978(self, res, secs):
        w = fisb.Weather()
        pl = rtlsdr.Planes(band=978)
        pl.on_uat_line = w.feed
        pl.start()
        if pl.missing:
            res["notes"]["978"] = "no " + pl.missing
            return

        def tick():
            res["uplinks"] = pl.uplinks
            self.live = "%d frames · %d reports" % (pl.uplinks, len(w.latest()))
            if pl.error:
                res["notes"]["978"] = pl.error
                return False
            return None

        self._bump("listening...")
        self._wait(secs, tick)
        pl.stop()
        w.feed("")
        tick()
        res["metars"] = [dict(r, words=metar_words(metar(r["text"]))) for r in w.latest()
                         if r["kind"] == "METAR"]

    # -- listening to the noaa voice
    @property
    def playing(self):
        return self.player is not None

    def play(self, mhz):
        """The NOAA broadcast on the speaker, through rtlsdr.Player like the sdr
        radio. Returns a reason it cannot, or None."""
        if self.running or self.player is not None:
            return "busy"
        st = rtlsdr.status(tools=("rtl_fm",))
        if not st["usable"]:
            return st["hint"]
        who = rtlsdr.claim("weather")
        if who:
            return "dongle busy: %s is using it" % who
        p = rtlsdr.Player()
        p.set_freq(mhz)
        self.play_alerts = same.Alerts(rate=p.rate, fake=rtlsdr.FAKE)
        p.tap = self.play_alerts.feed
        self.player = p
        p.play()
        self._bump()
        return None

    def poll_play(self):
        """Call every loop while playing: keeps the alert decoder in step."""
        if self.player is not None:
            self.play_alerts.sync(self.player.alive(), self.player.rate)

    def stop_play(self):
        p, self.player = self.player, None
        if p is None:
            return
        p.stop()
        if self.play_alerts is not None:
            self.play_alerts.stop()
        rtlsdr.kill_all()
        rtlsdr.release()
        self._bump()
