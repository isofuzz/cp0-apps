"""sdr · weather balloons: the radiosondes weather services fly twice a day.

A radiosonde is a small box hung under a weather balloon. It radios down its
GPS position and the air's temperature and humidity once a second while it
climbs to 25-35 km, until the balloon bursts and it falls back on a parachute.
Most of them sit between 400 and 406 MHz; in the US and in most countries
they are released at about 23:00 and 11:00 UTC.

    rtl_fm -M raw -s 48000 -g 40 -f 403.000M -
      | rs41mod --ptu --json --IQ 0.0 --lpIQ --dc - 48000 16
      | lms6Xmod --json --vit --ecc --IQ 0.0 --lpIQ --dc - 48000 16

rtl_fm hands over raw 16-bit I/Q at 48 kHz; this module copies it to both
decoders (rs1729's demod/mod, built by system/sdr/install-sonde.sh), so one
tuning hears a Vaisala RS41 (most sondes) or a Lockheed Martin LMS6-403 (some
US sites). Each decoder prints one JSON object per frame (keys as written by
rs41mod.c / lms6Xmod.c: type, id, frame, datetime, lat, lon, alt, vel_h,
heading, vel_v, sats, batt, and with --ptu temp, humidity, pressure).

Finding it: an rtl_power sweep of 400-406 MHz, peaks at least 12 dB over the
noise that are not on the device's own interference comb (rtlsdr.split_comb),
each tried for a few seconds, strongest first. t tunes one frequency directly.

The 1680 MHz sondes still flown at a few US sites need a different decoder,
an antenna for that band and a preamp; they are not covered here.

SAMPLE / fake_frame() (headless preview only) are invented frames in rs41mod's JSON format
for a flight over Seattle, fed through the same parser.
"""
import collections
import json
import math
import os
import shutil
import subprocess
import threading
import time

import cp0
import rtlsdr
import where as WH

NAME = "balloons"
DESC = "weather radiosondes"

W = cp0.W

BAND = (400.0, 406.0)           # MHz
BIN_HZ = 2000
GAIN = 40
RATE = 48000
MIN_ABOVE = 12.0                # dB over the sweep's noise floor to try a peak
MAX_TRY = 6                     # candidates per sweep
TRY_S = 9.0                     # s per candidate (an RS41 sends a frame a second)
LOST_S = 90.0                   # no frame this long: lost it, sweep again
QUIET_RESCAN_S = 120.0          # nothing found: sweep again this often
SCALE_H = 7.2                   # km, atmosphere scale height for the fall estimate
LAUNCH_UTC = (11, 23)           # usual release hours (UTC)

DECODERS = (
    ("rs41mod", ["--ptu", "--json", "--IQ", "0.0", "--lpIQ", "--dc", "-", str(RATE), "16"]),
    ("lms6Xmod", ["--json", "--vit", "--ecc", "--IQ", "0.0", "--lpIQ", "--dc", "-", str(RATE), "16"]),
)

HELP = (
    "Weather services release balloons twice a day, usually around 23:00 and "
    "11:00 UTC, from a few hundred sites worldwide. Each carries a radiosonde: "
    "a GPS and a thermometer that radio down position, height, temperature and "
    "humidity every second while the balloon climbs to 25-35 km. Then the "
    "balloon bursts and the sonde falls back on a small parachute. People go "
    "and find them.\n\n"
    "On open, the app sweeps 400-406 MHz for a sonde's carrier and tries the "
    "strongest signals until one decodes. Then it tracks it: height, climb or "
    "fall rate, the air it is measuring, and with a GPS fix how far away it is "
    "and in which direction. While it falls it gives a rough landing "
    "estimate (time and place), which drifts as the winds change on the "
    "way down.\n\n"
    "Tune a frequency you already know (from a tracking site, for example) "
    "with t. up/down switch between sondes if more than one is heard.\n\n"
    "Range: a sonde high in the air carries 100-300 km to an outdoor "
    "antenna, less indoors. Near the ground only nearby ones come through.\n\n"
    "Decodes Vaisala RS41 and Lockheed Martin LMS6-403 sondes.")

KEYS = [
    ("up/down", "switch sonde"),
    ("enter", "everything decoded"),
    ("s", "sweep again"),
    ("t", "tune a frequency (400-406 MHz)"),
]

RAW = (
    "rtl_fm -M raw -s 48000 -g 40\n"
    "  -f 403.000M -\n"
    "| rs41mod --ptu --json --IQ 0.0\n"
    "  --lpIQ --dc - 48000 16\n"
    "(the same I/Q also goes to lms6Xmod)\n\n"
    "one JSON object per frame:\n\n"
    '{ "type": "RS41", "id": "S3420571",\n'
    '  "lat": 47.61, "lon": -122.33,\n'
    '  "alt": 18240.2, "vel_v": 5.2,\n'
    '  "temp": -48.2, "humidity": 12.1 }\n\n'
    "run it yourself: gh0st kali")


def fake_frame(i):
    """Invented RS41 frame number i: a sonde climbing at 5 m/s over Seattle,
    drifting east on the wind. Shaped exactly like an rs41mod --json --ptu
    line. Headless preview only."""
    return json.dumps({
        "type": "RS41", "frame": 4100 + i, "id": "S3420571",
        "datetime": "2026-12-21T23:%02d:%06.3fZ" % ((i // 60) % 60, i % 60),
        "lat": 47.68, "lon": round(-122.25 + 0.00018 * i, 5),
        "alt": round(17400.0 + 5.1 * i, 5), "vel_h": 13.8, "heading": 84.0, "vel_v": 5.1,
        "sats": 10, "bt": 65535, "batt": 2.8, "temp": round(-56.3 - 0.003 * i, 2),
        "humidity": 3.1, "pressure": 82.4, "subtype": "RS41-SGP", "freq": 403000})


SAMPLE = [fake_frame(i) for i in range(30)]


def have_tools():
    return all(shutil.which(n) or os.path.exists("/usr/local/bin/" + n) for n, _a in DECODERS)


def fall_minutes(alt_m, ground_m, vel_v):
    """Minutes to the ground for a sonde falling at vel_v (m/s, negative) now.
    A parachute falls faster in thin air: speed goes as 1/sqrt(density), and
    density falls off with height as exp(-h/H), so the speed at height h over
    the ground is v_g * exp(h/2H). Integrating dh/v from the ground up to the
    current height D gives (2H / v_now) * (exp(D/2H) - 1)."""
    if vel_v is None or vel_v >= -1.0 or alt_m is None:
        return None
    dh = max(0.0, (alt_m - (ground_m or 0.0)) / 1000.0)        # km
    v_now = -vel_v / 1000.0                                     # km/s
    return (2 * SCALE_H / v_now) * (math.exp(dh / (2 * SCALE_H)) - 1) / 60.0


def next_launch(now=None):
    """The next usual release time as a local 'HH:MM' string."""
    now = time.time() if now is None else now
    day = now - (now % 86400)
    for d in (0, 1):
        for h in LAUNCH_UTC:
            t = day + d * 86400 + h * 3600
            if t > now:
                return time.strftime("%H:%M", time.localtime(t))
    return ""


def draw_off(app, why):
    app.title("spectrum · weather balloons")
    app.text(0, 74, why, size=15, color=cp0.MID, align="center", width=W)
    app.text(0, 98, "plug in the dongle to track radiosondes", size=11, color=cp0.DIM,
             align="center", width=W)
    app.hint("? help · esc back")


class Mode:
    def __init__(self, app):
        self.app = app
        self.tool = have_tools() or rtlsdr.FAKE
        self.state = "scan"         # scan | try | track | quiet | error | notool
        self.sondes = {}            # id -> latest merged frame + history
        self.order = []             # ids, first heard first
        self.sel = 0
        self.freq = None            # MHz tuned now
        self.cands = []             # [(mhz, dB above floor)] from the last sweep
        self.ci = 0
        self.error = None
        self.where = WH.Where()
        self._lock = threading.Lock()
        self._procs = []            # rtl_fm + the decoders
        self._scan = None
        self._cancel = False
        self._deadline = 0.0
        self._last_frame = 0.0
        self._quiet_since = 0.0
        self._fake_t0, self._fake_i = 0.0, 0
        self._manual = False        # tuned by hand: don't wander off to sweep
        self._errtail = collections.deque(maxlen=20)

    # ---- lifecycle
    def start(self):
        self.stop()
        self.where = WH.Where()
        self.where.start()
        if not self.tool:
            self.state = "notool"
            return
        if rtlsdr.FAKE:
            self.freq, self.state = 403.0, "track"
            self._fake_t0 = time.time() - len(SAMPLE) + 1
            self._fake_i = len(SAMPLE) - 1
            for i, line in enumerate(SAMPLE):
                self._ingest(line, now=self._fake_t0 + i)
            return
        self._start_scan()

    def stop(self):
        self._cancel = True
        q = rtlsdr.sweep.proc
        if q is not None:
            try:
                q.terminate()
            except Exception:  # noqa: BLE001
                pass
        if self._scan is not None:
            self._scan.join(timeout=rtlsdr.CLOSE_GRACE + 3.0)
            self._scan = None
        self._stop_listen()
        self.where.stop()

    def poll(self):
        now = time.time()
        if self.state == "scan" and self._scan is not None and not self._scan.is_alive():
            self._scan = None
            self.ci = 0
            if self.cands:
                self._listen(self.cands[0][0], "try")
            else:
                self.state, self._quiet_since = "quiet", now
        elif self.state == "try":
            if self._dead():
                return
            if now >= self._deadline:
                self.ci += 1
                if self.ci < min(len(self.cands), MAX_TRY):
                    self._listen(self.cands[self.ci][0], "try")
                else:
                    self._stop_listen()
                    self.state, self._quiet_since = "quiet", now
        elif self.state == "track":
            if rtlsdr.FAKE:
                i = int(now - self._fake_t0)
                if i > self._fake_i:
                    self._fake_i = i
                    self._ingest(fake_frame(i), now=now)
                return
            if self._dead():
                return
            if now - self._last_frame > LOST_S and not self._manual:
                self._start_scan()
        elif self.state == "quiet" and now - self._quiet_since > QUIET_RESCAN_S:
            self._start_scan()

    def _dead(self):
        fm = self._procs[0] if self._procs else None
        if fm is not None and fm.poll() is not None:
            self.error = rtlsdr.classify_error("".join(self._errtail)) or "stopped"
            self._stop_listen()
            self.state = "error"
            return True
        return False

    # ---- sweep
    def _start_scan(self):
        self._stop_listen()
        self.state, self._cancel, self.cands, self.error = "scan", False, [], None
        self._manual = False
        self._scan = threading.Thread(target=self._do_scan, daemon=True)
        self._scan.start()

    def _do_scan(self):
        res = rtlsdr.sweep(BAND[0], BAND[1], BIN_HZ, GAIN, timeout=40)
        if self._cancel or res is None:
            return
        lo, step, dbs = res
        peaks = rtlsdr.find_peaks(lo, step, dbs, min_above=MIN_ABOVE, min_sep=0.02, width=0.012)
        sig, _comb = rtlsdr.split_comb(peaks, 1.5 * step)
        self.cands = [(round(f, 3), db) for f, db in sig if BAND[0] <= f <= BAND[1]][:MAX_TRY]

    # ---- listening
    def _listen(self, mhz, state):
        self._stop_listen()
        self.freq, self.state, self.error = mhz, state, None
        self._deadline = time.time() + TRY_S
        self._errtail.clear()
        fm_cmd = ["rtl_fm", "-M", "raw", "-s", str(RATE), "-g", str(GAIN),
                  "-f", "%.4fM" % mhz, "-"]
        try:
            fm = rtlsdr.spawn(fm_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            decs = []
            for name, args in DECODERS:
                d = subprocess.Popen([name] + args, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     text=False)
                decs.append(d)
        except Exception:  # noqa: BLE001
            self.error, self.state = "stopped", "error"
            return
        self._procs = [fm] + decs
        threading.Thread(target=self._pump, args=(fm, decs), daemon=True).start()
        threading.Thread(target=self._read_err, args=(fm,), daemon=True).start()
        for d in decs:
            threading.Thread(target=self._read, args=(d, fm), daemon=True).start()

    def _pump(self, fm, decs):
        """rtl_fm's I/Q to every decoder (a tee, so the dongle is opened once)."""
        live = list(decs)
        try:
            while live:
                buf = fm.stdout.read(8192)
                if not buf:
                    break
                for d in list(live):
                    try:
                        d.stdin.write(buf)
                    except (BrokenPipeError, OSError, ValueError):
                        live.remove(d)
        except (OSError, ValueError):
            pass
        for d in decs:
            try:
                d.stdin.close()
            except Exception:  # noqa: BLE001
                pass

    def _read(self, d, fm):
        try:
            for raw in d.stdout:
                if not self._procs or self._procs[0] is not fm:
                    return
                self._ingest(raw.decode("utf-8", "replace"))
        except (OSError, ValueError):
            pass

    def _read_err(self, fm):
        try:
            for raw in fm.stderr:
                self._errtail.append(raw.decode("utf-8", "replace"))
        except (OSError, ValueError):
            pass

    def _stop_listen(self):
        procs, self._procs = self._procs, []
        if procs:
            rtlsdr.kill(procs[0])                  # the dongle first: it frees it cleanly
            for d in procs[1:]:
                try:
                    d.kill()
                    d.wait(timeout=2)
                except Exception:  # noqa: BLE001
                    pass

    def _ingest(self, line, now=None):
        line = line.strip()
        if not line.startswith("{"):
            return
        try:
            o = json.loads(line)
        except ValueError:
            return
        sid = str(o.get("id") or "")
        if not sid or "lat" not in o or "alt" not in o:
            return
        try:
            lat, lon, alt = float(o["lat"]), float(o["lon"]), float(o["alt"])
        except (TypeError, ValueError):
            return
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
            return
        t = time.time() if now is None else now
        with self._lock:
            s = self.sondes.get(sid)
            if s is None:
                s = self.sondes[sid] = {"id": sid, "first": t, "frames": 0, "max_alt": alt,
                                        "track": collections.deque(maxlen=600)}
                self.order.append(sid)
            s.update({k: o[k] for k in ("type", "subtype", "frame", "vel_h", "heading", "vel_v",
                                        "sats", "batt", "temp", "humidity", "pressure", "datetime")
                      if k in o})
            s.update({"lat": lat, "lon": lon, "alt": alt, "t": t, "freq": self.freq})
            s["frames"] += 1
            s["max_alt"] = max(s["max_alt"], alt)
            s["track"].append((t, lat, lon, alt))
        self._last_frame = t
        if self.state == "try":
            self.state = "track"
            self._manual = False

    # ---- derived
    def view(self, s, fix):
        """Display strings for one sonde (shared by the screen and details)."""
        v = {}
        vv = s.get("vel_v")
        v["climb"] = None if vv is None else ("%s %.1f m/s" % ("rising" if vv >= 0 else "falling", abs(vv)))
        burst = s["max_alt"] - s["alt"] > 300 and (vv or 0) < -1
        v["burst"] = ("burst at %s m" % _thou(s["max_alt"])) if burst else None
        v["away"] = WH.away(fix, s["lat"], s["lon"])
        v["land"] = None
        if burst or (vv is not None and vv < -3):
            ground = fix.get("alt") if fix else None
            mins = fall_minutes(s["alt"], ground, vv)
            if mins is not None:
                drift_km = (s.get("vel_h") or 0.0) * mins * 60 / 1000.0
                llat, llon = WH.travel(s["lat"], s["lon"], s.get("heading") or 0.0, drift_km)
                where = WH.away(fix, llat, llon) or ("%.3f, %.3f" % (llat, llon))
                v["land"] = "lands in ~%d min, ~%s" % (max(1, round(mins)), where)
                v["land_at"] = (llat, llon)
        ptu = []
        if s.get("temp") is not None and s["temp"] > -273:
            ptu.append("%.1f °C" % s["temp"])
        if s.get("humidity") is not None and s["humidity"] >= 0:
            ptu.append("%.0f%% rh" % s["humidity"])
        if s.get("pressure") is not None and s["pressure"] > 0:
            ptu.append("%.0f hPa" % s["pressure"])
        v["ptu"] = " · ".join(ptu)
        return v

    # ---- keys
    def key(self, k):
        if k.name in ("esc", "del"):
            return True
        if not self.tool:
            return False
        n = len(self.order)
        if k.name in ("down", "j") and n:
            self.sel = (self.sel + 1) % n
        elif k.name in ("up", "k") and n:
            self.sel = (self.sel - 1) % n
        elif k.name == "s" and not rtlsdr.FAKE:
            self._start_scan()
        elif k.name == "t":
            self._type()
        elif k.name == "enter" and n:
            self._detail()
        return False

    def _type(self):
        cur = "%.3f" % self.freq if self.freq else "403.000"
        txt = self.app.input("sonde frequency in MHz (400-406)", default=cur)
        if not txt:
            return
        try:
            f = round(float(txt.strip()), 4)
        except ValueError:
            return
        if not BAND[0] <= f <= BAND[1]:
            self.app.message("sondes this app decodes sit between 400 and 406 MHz.",
                             title="weather balloons")
            return
        if rtlsdr.FAKE:
            self.freq = f
            return
        self._cancel = True
        if self._scan is not None:
            q = rtlsdr.sweep.proc
            if q is not None:
                try:
                    q.terminate()
                except Exception:  # noqa: BLE001
                    pass
            self._scan.join(timeout=rtlsdr.CLOSE_GRACE + 3.0)
            self._scan = None
        self._manual = True
        self._listen(f, "track")
        self._last_frame = time.time()

    def _detail(self):
        with self._lock:
            sid = self.order[min(self.sel, len(self.order) - 1)]
            s = dict(self.sondes[sid])
        fix = self.where.fix()
        v = self.view(s, fix)
        lines = ["%s · %s" % (s.get("subtype") or s.get("type") or "sonde",
                              "%.3f MHz" % s["freq"] if s.get("freq") else "")]
        lines.append("%s m · %s" % (_thou(s["alt"]), v["climb"] or "climb unknown"))
        lines.append("highest %s m" % _thou(s["max_alt"]))
        if v["ptu"]:
            lines.append(v["ptu"])
        lines.append("%.5f, %.5f" % (s["lat"], s["lon"]))
        if v["away"]:
            lines.append(v["away"] + " of you")
        if s.get("vel_h") is not None:
            lines.append("drifting %.0f km/h toward %s" % (s["vel_h"] * 3.6,
                                                         WH.compass(s.get("heading") or 0)))
        if v["land"]:
            lines.append(v["land"] + " (rough)")
            lines.append("landing near %.4f, %.4f" % v["land_at"])
        bits = ["frame %s" % s.get("frame", "?")]
        if s.get("sats"):
            bits.append("%s sats" % s["sats"])
        if s.get("batt"):
            bits.append("battery %.1f V" % s["batt"])
        lines.append(" · ".join(bits))
        lines.append("%d frames, first %s" % (s["frames"],
                                              time.strftime("%H:%M", time.localtime(s["first"]))))
        self.app.message("\n".join(lines), title=sid[:22])

    # ---- drawing
    def draw(self):
        app = self.app
        with self._lock:
            order = list(self.order)
            sondes = {k: dict(v) for k, v in self.sondes.items()}
        right = ("%.3f MHz" % self.freq) if self.freq and self.state in ("try", "track") else ""
        app.title("spectrum · weather balloons", right=right)
        if self.state == "notool":
            app.text(0, 74, "the sonde decoders are not installed", size=14, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 98, "run install-sonde.sh", size=11, color=cp0.DIM,
                     align="center", width=W)
            app.hint("? help · esc back")
            return
        if self.state == "error":
            why = {"busy": "the dongle is busy", "absent": "the dongle is gone",
                   "permission": "can't open the dongle",
                   "driver": "wrong dongle driver loaded"}.get(self.error, "the receiver stopped")
            app.text(0, 74, why, size=15, color=cp0.MID, align="center", width=W)
            app.text(0, 98, "s to try again", size=11, color=cp0.DIM, align="center", width=W)
            app.hint("s sweep · t tune · ? help · esc back")
            return
        live = [i for i in order if time.time() - sondes[i]["t"] < LOST_S] if order else []
        if self.state == "track" and order:
            self._draw_sonde(sondes[order[min(self.sel, len(order) - 1)]], len(order))
            return
        if self.state == "scan":
            app.text(0, 60, "looking for balloons", size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 84, "sweeping 400-406 MHz", size=12, color=cp0.DIM,
                     align="center", width=W)
        elif self.state == "try":
            app.text(0, 60, "trying %.3f MHz" % self.freq, size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 84, "signal %d of %d" % (self.ci + 1, min(len(self.cands), MAX_TRY)),
                     size=12, color=cp0.DIM, align="center", width=W)
        elif self.state == "track":
            app.text(0, 60, "listening on %.3f MHz" % self.freq, size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 84, "no frames yet", size=12, color=cp0.DIM, align="center", width=W)
        else:
            app.text(0, 52, "no balloon heard", size=15, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 76, "most are released around %02d:00 and %02d:00 UTC" % (LAUNCH_UTC[1], LAUNCH_UTC[0]),
                     size=11, color=cp0.DIM, align="center", width=W)
            app.text(0, 92, "next one around %s · a flight lasts ~2 h" % next_launch(),
                     size=11, color=cp0.DIM, align="center", width=W)
            app.text(0, 112, "sweeping again every two minutes", size=11, color=cp0.DIM,
                     align="center", width=W)
        if live:
            app.text(0, 130, "%d sonde%s heard earlier · up/down" % (len(live), "" if len(live) == 1 else "s"),
                     size=11, color=cp0.DIM, align="center", width=W)
        app.hint("s sweep · t tune · ? help · esc back")

    def _draw_sonde(self, s, n):
        app = self.app
        fix = self.where.fix()
        v = self.view(s, fix)
        app.text(10, 22, "%s m" % _thou(s["alt"]), size=30, bold=True, color=cp0.ACCENT)
        vv = s.get("vel_v")
        if v["climb"]:
            app.text(10, 30, v["climb"], size=13, color=cp0.GOOD if (vv or 0) >= 0 else cp0.WARN,
                     align="right", width=W - 20)
        typ = s.get("subtype") or s.get("type") or "sonde"
        app.text(10, 46, ("%d of %d · " % (self.sel + 1, n) if n > 1 else "") + "%s %s" % (typ, s["id"]),
                 size=11, color=cp0.DIM, align="right", width=W - 20)
        y = 64
        if v["ptu"]:
            app.text(10, y, v["ptu"], size=13, color=cp0.WHITE)
            y += 18
        pos = (v["away"] + " of you") if v["away"] else "%.5f, %.5f" % (s["lat"], s["lon"])
        app.text(10, y, pos, size=13, color=cp0.WHITE)
        y += 18
        if v["land"]:
            app.text(10, y, v["land"], size=12, color=cp0.WARN)
            y += 16
        elif v["burst"]:
            app.text(10, y, v["burst"], size=12, color=cp0.MID)
            y += 16
        ago = int(time.time() - s["t"])
        tail = ("heard %ds ago" % ago) if ago < 120 else ("last heard %d min ago" % (ago // 60))
        if s.get("sats"):
            tail += " · %s sats" % s["sats"]
        app.text(10, y, tail, size=11, color=cp0.DIM if ago < 20 else cp0.WARN)
        app.hint("enter details · s sweep · t tune · esc")


def _thou(m):
    return "{:,}".format(int(round(m)))
