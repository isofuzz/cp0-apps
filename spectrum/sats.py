"""sdr · satellites: weather pictures from Meteor-M, and the ISS's APRS.

Pass list: the next 36 hours of passes over you (gpsd position via where.py,
else the LOCATION setting, cp0.location(); with neither it says "no location")
for the two Meteor-M satellites that send LRPT
pictures today and for the ISS. Orbits come from Celestrak TLEs, cached for
offline use (orbit.py). Checked against heavens-above on 2026-12-22 for
the device's position: the next 6 passes each of Meteor-M2-3 and the ISS, every time
of highest point within 1 s and every maximum elevation within 0.5 degree
(e.g. M2-3 04:42:55 UTC 68.8 deg here, 04:42:55 69 deg there).

Meteor-M N2-3 and N2-4 (NOAA-15/18/19 APT ended in 2025, so these are the
only 137 MHz picture senders left): LRPT, OQPSK, 72k symbols/s, differential
coding, 137.9 MHz (137.1 MHz is their backup). Sources: SatDump's
pipelines/Meteor-M.json "meteor_m2-x_lrpt" (oqpsk, 72e3, nrzm, primary
137.9e6) and usradioguy.com's Meteor status table (both on 137.900, 72k,
APIDs 64/65/67 on, latest change Sept 2025). If they move to 137.1, change
MHZ below.

    rtl_sdr -f 137900000 -s 230000 -g 49.6 -
      | meteor_demod -m oqpsk -r 72000 --bps 8 -s 230000 --stdout -
      | meteor_decode -B -d -s -o <work>/pass.bmp -

Nothing big touches the card: I/Q and soft symbols stay in pipes and
meteor_decode keeps the picture in RAM until the end of the pass, then writes
one small BMP per channel; those become one PNG in ~/Pictures/satellites/
(synced to Immich by cp0-sync, which walks subfolders) and are deleted.
meteor_decode's line shapes, from its main.c (dbdexter-dev/meteor_decode
e7ca456):

    "(%5.1f%%) vit(avg): %-4d  rs(sum): %-2d"                   (every frame)
    "... \tAPID:  %-2d seq: %d  %s"                             (a picture packet)
    "MPDUs received: %d (%d lines)"                             (at the end)

ISS: during a pass, rtl_fm + multimon-ng AFSK1200 on 145.825 MHz (the ARISS
APRS digipeater), parsed with the map app's APRS parser (map/aprs.py).

Gh0st freezes an app you switch away from, so a capture only runs while this
screen stays open; every armed screen says so.

FAKE (preview): sample passes, sample packets and a made-up cloud picture,
each labelled as a sample.
"""
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time

import cp0
import rtlsdr

import orbit
import where as WH

NAME = "satellites"
DESC = "meteor pictures · iss"

W, H = cp0.W, cp0.H

SLOT_S = 2.0                        # pass timeline resolution for the picture %
GOOD_EL = 25.0                  # 'a' arms the next Meteor pass at least this high
HOURS = 36.0
SATS = (
    {"key": "m2-3", "name": "meteor m2-3", "norad": 57166, "kind": "meteor", "mhz": 137.9,
     "min_el": 15.0},
    {"key": "m2-4", "name": "meteor m2-4", "norad": 59051, "kind": "meteor", "mhz": 137.9,
     "min_el": 15.0},
    {"key": "iss", "name": "iss", "norad": 25544, "kind": "iss", "mhz": 145.825, "min_el": 10.0},
)
SR = 230000                     # rtl_sdr rate for LRPT (meteor_demod's own example)
# Full gain. At 137.9 MHz on the device (2026-12-22, kit dipole indoors) gain 40
# left the 8-bit samples at rms 2.7 of 127 (two bits of noise: too coarse for a
# weak signal); 49.6 gave rms 24.5 with 0.01 % of samples clipped.
GAIN = 49.6
APRS_RATE = 22050
APRS_GAIN = 49.6                # as pagers: weak signals decode better at full gain
PIC_DIR = os.path.expanduser("~/Pictures/satellites")
WORK_DIR = os.path.expanduser("~/tmp/sdr-sats")
WF_DIR = os.path.expanduser("~/.local/state/cp0/sats")   # pass waterfalls (debug, not synced)
WF_BINS, WF_EVERY = 256, 2.0
TOOLS_METEOR = ("rtl_sdr", "meteor_demod", "meteor_decode")
TOOLS_ISS = ("rtl_fm", "multimon-ng")

HELP = (
    "Satellites that pass over you and send something a dongle can pick up.\n\n"
    "Meteor-M2-3 and M2-4 are Russian weather satellites. Each sends a "
    "picture of the ground below it as it flies over (LRPT, 137.9 MHz), "
    "about a 2800 km wide strip. The ISS has a packet radio digipeater "
    "(APRS, 145.825 MHz) that hams bounce short messages off.\n\n"
    "The list shows the next passes: when, how high (90 is straight up) and "
    "which way it crosses. Good means 25 degrees or more. At the start of an armed pass the receiver starts "
    "by itself and stops when it sets; a Meteor pass then becomes a picture in "
    "~/Pictures/satellites (it syncs to Immich).\n\n"
    "Keep this screen open during the pass. Switching to another app freezes "
    "this one and the capture stops.\n\n"
    "Antenna (the RTL-SDR Blog dipole kit): the long telescopic arms out to "
    "53 cm each (about 2.5 sections), spread into a V about 120 degrees "
    "apart, lying flat (horizontal), one arm pointing north and one south. "
    "Outdoors with open sky is far better than indoors: through a roof you "
    "may get part of a picture or none. Passes under 25 degrees rarely give "
    "much.\n\n"
    "Positions use the GPS fix if there is one, else LOCATION=lat,lon in "
    "~/.config/cp0/settings; with neither the list says no location. Orbit data "
    "comes from Celestrak once a day and works offline after that. Times are "
    "the device's clock.")

KEYS = [
    ("up/down", "choose a pass"),
    ("enter", "arm that pass"),
    ("a", "arm the next good meteor pass"),
    ("g", "saved pictures"),
    ("enter", "zoom in/out (picture)"),
    ("arrows", "scroll / pan (picture)"),
    ("w", "after a pass: what the band looked like"),
    ("esc", "disarm, or stop a pass early"),
]

RAW = (
    "meteor:\n"
    "rtl_sdr -f 137900000 -s 230000 -g 49.6 -\n"
    "  | meteor_demod -m oqpsk -r 72000\n"
    "    --bps 8 -s 230000 --stdout -\n"
    "  | meteor_decode -B -d -s -o pass.bmp -\n\n"
    "meteor_decode prints one line per frame:\n"
    "(  0.0%) vit(avg): 160  rs(sum): 0  APID: 64 ...\n\n"
    "iss:\n"
    "rtl_fm -M fm -f 145825000 -g 49.6 -s 22050 -\n"
    "  | multimon-ng -q -a AFSK1200 -A -t raw -\n\n"
    "orbits: celestrak.org gp.php?CATNR=57166,59051,25544 "
    "(~/.cache/cp0/sats-tle.txt), sgp4.")

# Made-up ISS packets for the preview, in multimon-ng's -A shape.
SAMPLE_APRS = (
    "APRS: N0CALL-7>APRS,RS0ISS*,WIDE2-1:=3432.10N/11720.50W-sample packet via the iss",
    "APRS: N0CALL>CQ,RS0ISS*:sample greetings from the desert",
    "APRS: N0CALL-9>APRS,RS0ISS*:>sample status text",
)

# ---------------------------------------------------------------- the APRS parser
_aprs = None


def aprs_parser():
    """map/aprs.py's parse(), or None if the map app is not next to us."""
    global _aprs
    if _aprs is None:
        here = os.path.dirname(os.path.abspath(__file__))
        mp = os.path.normpath(os.path.join(here, "..", "map"))
        _aprs = False
        if os.path.isfile(os.path.join(mp, "aprs.py")):
            if mp not in sys.path:
                sys.path.append(mp)
            try:
                import aprs
                _aprs = aprs.parse
            except Exception:  # noqa: BLE001
                _aprs = False
    return _aprs or None


def packet_row(line):
    """(sender, short text) from one multimon-ng -A line, or None."""
    s = line.strip()
    if not s.startswith("APRS: "):
        return None
    parse = aprs_parser()
    if parse is not None:
        p = parse(s)
        if not p:
            return None
        txt = (p.get("text") or p.get("status") or p.get("comment") or
               ("position" if p.get("lat") is not None else "") or p.get("info", ""))
        return p["src"], " ".join(str(txt).split())
    head, _, info = s[6:].partition(":")
    src = head.partition(">")[0]
    return (src, " ".join(info.split())) if src else None


# ---------------------------------------------------------------- small helpers
_METEOR_LINE = re.compile(r"vit\(avg\):\s*(\d+)\s+rs\(sum\):\s*(-?\d+)(?:\s+APID:\s*(\d+))?")
_METEOR_END = re.compile(r"MPDUs received:\s*(\d+)\s*\((\d+) lines\)")


def spectrum_row(raw, n=WF_BINS):
    """One waterfall row: power per bin (dB) across the whole SR, low to high
    frequency, from rtl_sdr's 8-bit I/Q."""
    import numpy as np
    a = np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 127.5
    iq = (a[0::2] + 1j * a[1::2])
    iq = iq[:len(iq) // n * n].reshape(-1, n) * np.hanning(n)
    spec = np.mean(np.abs(np.fft.fftshift(np.fft.fft(iq, axis=1), axes=1)) ** 2, 0)
    return 10 * np.log10(np.maximum(spec, 1e-9))


def waterfall_image(rows):
    """Rows (time down) -> greyscale PIL image. Each frequency's median over
    the pass is taken off first: the tuner's filter makes a bright hump in the
    middle of the band even with nothing there, which would pass for a
    signal. What is left is what changed during the pass."""
    import numpy as np
    from PIL import Image
    a = np.array(rows)
    a = a - np.median(a, axis=0)
    # the whole band also breathes from row to row: level each row on the bins
    # 80-110 kHz out, outside an LRPT signal (same reference as band_db)
    fr = np.abs((np.arange(a.shape[1]) - a.shape[1] / 2) * SR / a.shape[1])
    a = a - a[:, (fr > 80000) & (fr < 110000)].mean(axis=1, keepdims=True)
    lo, hi = np.percentile(a, 5), np.percentile(a, 99.7)
    g = np.clip((a - lo) / max(hi - lo, 1e-6) * 255, 0, 255).astype(np.uint8)
    return Image.fromarray(g, "L")


def band_db(raw):
    """Power within +-50 kHz of the tuned frequency over the power 80-110 kHz
    out, in dB, from rtl_sdr's 8-bit I/Q at SR. With no satellite it sits
    near +4 (the tuner's filter shape; measured on the device 2026-12-22), so
    the screen shows it relative to its value at AOS: an LRPT signal is
    ~120 kHz wide and lifts it by several dB when strong enough to decode."""
    import numpy as np
    a = np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 127.5
    iq = (a[0::2] + 1j * a[1::2])
    n = 1024
    iq = iq[:len(iq) // n * n].reshape(-1, n)
    spec = np.mean(np.abs(np.fft.fftshift(np.fft.fft(iq, axis=1), axes=1)) ** 2, 0)
    fr = np.abs((np.arange(n) - n / 2) * SR / n)
    inband = spec[(fr < 50000) & (fr > 1000)].mean()
    edge = spec[(fr > 80000) & (fr < 110000)].mean()
    return 10 * math.log10(max(inband, 1e-9) / max(edge, 1e-9))


def until(sec):
    """'2h05' / '12m' / 'now'."""
    if sec <= 0:
        return "now"
    m = int(sec // 60)
    return "%dh%02d" % (m // 60, m % 60) if m >= 60 else "%dm" % max(1, m)


def clock(sec):
    sec = max(0, int(sec))
    return "%d:%02d:%02d" % (sec // 3600, sec // 60 % 60, sec % 60) if sec >= 3600 else \
        "%d:%02d" % (sec // 60, sec % 60)


def pass_row(p, now=None):
    now = time.time() if now is None else now
    left = "%-5s %s %2d° %s>%s" % (p["sat"]["key"], time.strftime("%H:%M", time.localtime(p["aos"])),
                                   round(p["max_el"]), WH.compass(p["az_aos"]).lower(),
                                   WH.compass(p["az_los"]).lower())
    return (left, until(p["aos"] - now))


def fake_passes(now):
    """Sample passes for the preview (not a prediction)."""
    out = []
    for sat, mins, el, a0, a1, dur in ((SATS[0], 0.25, 69.0, 172, 345, 15),
                                       (SATS[2], 95, 54.0, 236, 44, 11),
                                       (SATS[1], 190, 64.2, 157, 351, 15),
                                       (SATS[0], 870, 63.6, 16, 186, 15),
                                       (SATS[2], 905, 32.5, 320, 114, 10),
                                       (SATS[1], 1150, 33.6, 24, 171, 15)):
        aos = now + mins * 60
        out.append({"sat": sat, "aos": aos, "los": aos + dur * 60, "tmax": aos + dur * 30,
                    "max_el": el, "az_aos": a0, "az_los": a1, "az_max": (a0 + a1) / 2})
    return out


def fake_picture():
    """A made-up cloud field, so the viewer has something to show offline."""
    import numpy as np
    from PIL import Image
    rng = np.random.default_rng(7)
    h, w = 420, 784
    acc = np.zeros((h, w))
    for k, amp in ((6, 1.0), (14, 0.5), (40, 0.25), (110, 0.12)):
        g = rng.random((k * h // w + 2, k + 2))
        acc += amp * np.asarray(Image.fromarray((g * 255).astype("uint8")).resize(
            (w, h), Image.BICUBIC), dtype=float) / 255
    acc = np.clip((acc - acc.mean()) * 2.2 + 0.35, 0, 1)
    land = np.clip(np.linspace(0.15, 0.35, w)[None, :] + 0 * acc, 0, 1)
    rgb = np.stack([np.maximum(acc, land * 0.9), np.maximum(acc, land), np.maximum(acc, land * 0.6)], -1)
    return Image.fromarray((rgb * 255).astype("uint8"))


def compose(paths, northbound):
    """The picture to keep from meteor_decode's per-channel BMPs ({apid: path}):
    a false-colour composite (65, 65, 64) when both daylight channels carry
    light, else the brightest daylight channel, else the infrared one (night).
    Northbound passes are turned the right way up. -> (PIL image, label)."""
    from PIL import Image, ImageStat
    chans = {}
    for apid, path in paths.items():
        try:
            chans[apid] = Image.open(path).convert("L")
        except Exception:  # noqa: BLE001
            continue
    if not chans:
        return None, ""
    lit = {a: im for a, im in chans.items() if a in (64, 65, 66) and ImageStat.Stat(im).mean[0] > 12}
    if 64 in lit and 65 in lit and lit[64].size == lit[65].size:
        im, label = Image.merge("RGB", (lit[65], lit[65], lit[64])), "colour"
    elif lit:
        a = max(lit, key=lambda k: ImageStat.Stat(lit[k]).mean[0])
        im, label = lit[a], "visible"
    else:
        a = next((k for k in (68, 67, 69, 66, 65, 64) if k in chans), next(iter(chans)))
        im, label = chans[a], "infrared"
    if northbound:
        im = im.rotate(180)
    return im, label


def pictures():
    """Saved pictures, newest first: [(path, label)]."""
    try:
        names = [n for n in os.listdir(PIC_DIR) if n.lower().endswith(".png")]
    except OSError:
        return []
    names.sort(key=lambda n: -os.path.getmtime(os.path.join(PIC_DIR, n)))
    out = []
    for n in names:
        m = re.match(r"meteor-(m2-\d+)-\d{4}(\d\d)(\d\d)-(\d\d)(\d\d)", n)
        out.append((os.path.join(PIC_DIR, n),
                    "%s %s-%s %s:%s" % m.groups() if m else n[:-4]))
    return out


def draw_off(app, why):
    app.title("spectrum · satellites")
    app.text(0, 74, why, size=15, color=cp0.MID, align="center", width=W)
    app.text(0, 98, "plug in the dongle to receive satellites", size=11, color=cp0.DIM,
             align="center", width=W)
    app.hint("? help · esc back")


# ---------------------------------------------------------------- the mode
class Mode:
    """States: list -> armed -> rx -> saving -> view (meteor) / heard (iss)."""

    def __init__(self, app):
        self.app = app
        self.state = "list"
        self.sel = 0
        self.passes = []
        self.sats = {}                  # norad -> orbit.Sat
        self.note = "working out passes..."
        self.src = ""
        self.home = None                # cp0.location(), read in _compute
        self.armed = None               # the pass dict
        self.where = WH.Where()
        self._job = None
        self._job_t = 0.0
        self._procs = []
        self._lock = threading.Lock()
        # receiving
        self.frames = 0                 # picture packets so far (meteor)
        self.vit = None
        self.packets = []               # [(t, src, text)] newest first (iss)
        self.rx_error = None
        self.result = None              # why there is no picture, or ''
        self.end_line = None            # (packets, lines) meteor_decode reported
        self.level = None               # dB of the 137.9 band over its level at AOS
        self.best = None                # highest level this pass
        self.syncs = 0                  # status lines from meteor_decode (it found frame sync)
        self.floor = None
        self.sync_t = 0.0               # last time meteor_decode reported a frame
        self._auto = False              # launch("arm"): arm the next good pass when known
        # viewer
        self.pic = None                 # PIL image
        self.pic_name = ""
        self.zoom = False
        self.px = self.py = 0
        self._fit = None

    # ---- lifecycle
    def start(self):
        self.where.start()
        self._refresh()

    def stop(self):
        self._stop_rx(wait_decoder=False)
        self.where.stop()

    def _refresh(self):
        if self._job is None:
            self._job_t = time.time()
            self._job = threading.Thread(target=self._compute, daemon=True)
            self._job.start()

    def _compute(self):
        now = time.time()
        if rtlsdr.FAKE:
            self.passes, self.note, self.src = fake_passes(now), "", "sample passes"
            return
        if not orbit.have_sgp4():
            self.passes, self.note = [], "no sgp4: run system/sdr/install-meteor.sh"
            return
        fix = self.where.fix()
        self.home = cp0.location()
        pos, self.src = (fix, "gps") if fix else (self.home, "home") if self.home else (None, "")
        if pos is None:
            self.passes = []
            self.note = "no location: no gps fix, no LOCATION setting"
            self._job_t = now - 3600 + 30   # look again in 30 s (a fix may come)
            return
        tles = orbit.load_tles([s["norad"] for s in SATS])
        if not tles:
            self.passes, self.note = [], "no orbit data yet: needs internet once"
            return
        out = []
        for s in SATS:
            if s["norad"] not in tles:
                continue
            try:
                sat = self.sats[s["norad"]] = orbit.Sat(*tles[s["norad"]])
                for p in orbit.passes(sat, pos["lat"], pos["lon"], pos.get("alt") or 0.0,
                                      start=now, hours=HOURS, min_el=s["min_el"]):
                    p["sat"] = s
                    out.append(p)
            except Exception:  # noqa: BLE001 - one bad TLE must not hide the others
                continue
        out.sort(key=lambda p: p["aos"])
        age = orbit.cache_age()
        self.note = "orbit data %d days old" % (age // 86400) if age and age > 3 * 86400 else ""
        self.passes = out

    def launch(self, arg):
        """Opened from outside (CP0_SDR_OPEN=satellites:arm): arm the next good
        Meteor pass once the list is worked out."""
        self._auto = arg == "arm"

    def _auto_arm(self):
        good = [p for p in self.passes if p["sat"]["kind"] == "meteor"
                and p["max_el"] >= GOOD_EL and p["los"] > time.time() + 120]
        if good:
            self._arm(good[0])
        else:
            self.app.message("no meteor pass above %d° in the next %d hours."
                             % (GOOD_EL, HOURS), title="satellites")

    def poll(self):
        now = time.time()
        if self._auto and self._job is None and self.state == "list":
            self._auto = False
            self._auto_arm()
        if self._job is not None and not self._job.is_alive():
            self._job = None
        if self._job is None and now - self._job_t > 3600:
            self._refresh()
        if self.state == "list":
            self.passes = [p for p in self.passes if p["los"] > now]
        if self.state == "armed" and now >= self.armed["aos"]:
            self._start_rx()
        if self.state == "rx":
            if now >= self.armed["los"]:
                self._finish()
            elif not rtlsdr.FAKE and self._procs and self._procs[0].poll() is not None:
                self.rx_error = self.rx_error or "the receiver stopped"
                self._finish()

    # ---- receiving
    def _arm(self, p):
        kind = p["sat"]["kind"]
        need = TOOLS_METEOR if kind == "meteor" else TOOLS_ISS
        miss = [t for t in need if not (rtlsdr.FAKE or rtlsdr._tool(t))]
        if miss:
            self.app.message("missing: %s\n\nrun system/sdr/install-meteor.sh\non the device."
                             % ", ".join(miss), title="satellites")
            return
        self.armed, self.state = p, "armed"
        self.frames, self.vit, self.packets, self.rx_error, self.result = 0, None, [], None, None
        self.level = self.floor = self.best = None
        self.sync_t, self.syncs = 0.0, 0
        self.got_slots = set()          # SLOT_S slices of the pass that brought picture packets
        self.wf, self.wf_path = [], None  # waterfall rows of this pass, and where it was saved
        if time.time() >= p["aos"]:
            self._start_rx()

    def _start_rx(self):
        self.state = "rx"
        p = self.armed
        if rtlsdr.FAKE:
            self.frames, self.vit, self.level, self.sync_t = 812, 142, 6.2, float("inf")
            n = self._slots()
            self.got_slots = set(range(n // 5, n // 2)) - set(range(n // 3, n // 3 + 6))
            if p["sat"]["kind"] == "iss":
                for i, line in enumerate(SAMPLE_APRS):
                    r = packet_row(line)
                    if r:
                        self.packets.insert(0, (time.time() - 60 * (3 - i),) + r)
            return
        st = rtlsdr.status(tools=TOOLS_METEOR if p["sat"]["kind"] == "meteor" else TOOLS_ISS)
        if not st["usable"]:
            self.rx_error = st["hint"] or "the dongle is not free"
            self._finish()
            return
        hz = str(int(round(p["sat"]["mhz"] * 1e6)))
        try:
            if p["sat"]["kind"] == "meteor":
                os.makedirs(WORK_DIR, exist_ok=True)
                for n in os.listdir(WORK_DIR):          # leftovers of an interrupted pass
                    os.remove(os.path.join(WORK_DIR, n))
                rtl = rtlsdr.spawn([rtlsdr._tool("rtl_sdr"), "-f", hz, "-s", str(SR), "-g", str(GAIN), "-"],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                dem = rtlsdr.spawn([rtlsdr._tool("meteor_demod"), "-m", "oqpsk", "-r", "72000",
                                    "--bps", "8", "-s", str(SR), "--stdout", "-"],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                threading.Thread(target=self._pump, args=(rtl.stdout, dem.stdin), daemon=True).start()
                dec = rtlsdr.spawn([rtlsdr._tool("meteor_decode"), "-B", "-d", "-s", "-o",
                                    os.path.join(WORK_DIR, "pass.bmp"), "-"],
                                   stdin=dem.stdout, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, errors="replace")
                dem.stdout.close()
                self._procs = [rtl, dem, dec]
                threading.Thread(target=self._read_meteor, args=(dec,), daemon=True).start()
            else:
                cmd, _r = rtlsdr.fm_cmd({"mode": "fm", "gain": APRS_GAIN, "rate": APRS_RATE},
                                        p["sat"]["mhz"])
                fm = rtlsdr.spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                mm = rtlsdr.spawn(["multimon-ng", "-q", "-a", "AFSK1200", "-A", "-t", "raw", "-"],
                                  stdin=fm.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, errors="replace")
                fm.stdout.close()
                self._procs = [fm, mm]
                threading.Thread(target=self._read_aprs, args=(mm,), daemon=True).start()
            threading.Thread(target=self._read_err, args=(self._procs[0],), daemon=True).start()
        except Exception:  # noqa: BLE001
            self.rx_error = "could not start the receiver"
            self._stop_rx(wait_decoder=False)
            self._finish()

    def _pump(self, src, dst):
        """rtl_sdr -> meteor_demod, every byte, measuring the signal on the way
        once a second (band_db)."""
        last = last_wf = 0.0
        try:
            while True:
                b = os.read(src.fileno(), 65536)
                if not b:
                    break
                mv = memoryview(b)
                while mv:
                    mv = mv[os.write(dst.fileno(), mv):]
                if time.time() - last >= 1.0 and len(b) >= 16384:
                    last = time.time()
                    db = band_db(b[:16384])
                    if self.floor is None:
                        self.floor = db               # at the horizon: no signal yet
                    self.level = db - self.floor
                    self.best = self.level if self.best is None else max(self.best, self.level)
                if time.time() - last_wf >= WF_EVERY and len(b) >= 16384:
                    last_wf = time.time()
                    self.wf.append(spectrum_row(b[:16384]))
        except (OSError, ValueError):
            pass
        finally:
            for f in (src, dst):
                try:
                    f.close()
                except OSError:
                    pass

    def _read_meteor(self, p):
        try:
            for line in p.stdout:
                m = _METEOR_LINE.search(line)
                if m:
                    self.vit, self.sync_t = int(m.group(1)), time.time()
                    self.syncs += 1
                    if m.group(3):
                        self.frames += 1
                        self.got_slots.add(int((time.time() - self.armed["aos"]) // SLOT_S))
                    continue
                m = _METEOR_END.search(line)
                if m:
                    self.end_line = (int(m.group(1)), int(m.group(2)))
        except (OSError, ValueError):
            pass

    def _read_aprs(self, p):
        try:
            for line in p.stdout:
                r = packet_row(line)
                if r:
                    with self._lock:
                        self.packets.insert(0, (time.time(),) + r)
                        del self.packets[200:]
        except (OSError, ValueError):
            pass

    def _read_err(self, p):
        tail = []
        try:
            for line in p.stderr:
                tail = (tail + [line.decode(errors="replace")])[-20:]
        except (OSError, ValueError):
            pass
        kind = rtlsdr.classify_error("".join(tail))
        if kind and self.state == "rx":
            self.rx_error = {"busy": "the dongle is busy", "absent": "the dongle is gone",
                             "permission": "can't open the dongle",
                             "driver": "wrong dongle driver loaded"}.get(kind)

    def _stop_rx(self, wait_decoder=True):
        """Dongle first (cleanly); for Meteor the decoder then sees the end of
        its input and writes the picture: wait for that instead of killing it."""
        procs, self._procs = self._procs, []
        if not procs:
            return
        rtlsdr.kill(procs[0])
        if wait_decoder:
            for q in procs[1:]:
                try:
                    q.wait(timeout=60)
                except Exception:  # noqa: BLE001 - still busy: ctrl-c makes
                    try:                      # meteor_decode write what it has
                        q.send_signal(signal.SIGINT)
                        q.wait(timeout=30)
                    except Exception:  # noqa: BLE001
                        pass
        for q in procs[1:]:
            rtlsdr.kill(q)

    def _finish(self):
        """End of the pass (or the receiver died): stop, then make the picture."""
        p = self.armed
        if p["sat"]["kind"] == "iss":
            self._stop_rx(wait_decoder=False)
            self.state = "heard"
            return
        self.state = "saving"
        threading.Thread(target=self._save, daemon=True).start()

    def _save(self):
        p = self.armed
        if rtlsdr.FAKE:
            self.pic, self.pic_name = fake_picture(), "sample, not a capture"
            self._show_pic()
            return
        self._stop_rx(wait_decoder=True)
        self._save_waterfall()
        paths = {}
        try:
            for n in os.listdir(WORK_DIR):
                m = re.match(r"pass_(\d+)\.bmp$", n)
                if m:
                    paths[int(m.group(1))] = os.path.join(WORK_DIR, n)
        except OSError:
            pass
        northbound = 90.0 < p["az_aos"] < 270.0      # rises in the south: first lines are south
        im, label = compose(paths, northbound) if paths else (None, "")
        why = ""
        if im is not None:
            name = "%s-%s.png" % (p["sat"]["name"].replace(" ", "-"),
                                  time.strftime("%Y%m%d-%H%M", time.localtime(p["aos"])))
            try:
                os.makedirs(PIC_DIR, exist_ok=True)
                im.save(os.path.join(PIC_DIR, name))
                self.pic, self.pic_name = im, "%s %s · %s" % (
                    p["sat"]["key"], time.strftime("%H:%M", time.localtime(p["aos"])), label)
            except OSError:
                why = "could not save the picture"
        else:
            why = self.rx_error or "the signal was too weak to decode"
        try:
            for n in os.listdir(WORK_DIR):           # the per-channel BMPs: the PNG is kept
                os.remove(os.path.join(WORK_DIR, n))
            os.rmdir(WORK_DIR)
        except OSError:
            pass
        self.result = why
        if self.pic is not None and not why:
            self._show_pic()
        else:
            self.state = "heard"

    def _save_waterfall(self):
        """Keep what the band looked like during the pass (frequency across,
        time down), so a pass with no picture shows whether anything was there."""
        if len(self.wf) < 5:
            return
        p = self.armed
        try:
            os.makedirs(WF_DIR, exist_ok=True)
            path = os.path.join(WF_DIR, "%s-%s-waterfall.png" % (
                p["sat"]["key"], time.strftime("%Y%m%d-%H%M", time.localtime(p["aos"]))))
            waterfall_image(self.wf).save(path)
            self.wf_path = path
        except Exception:  # noqa: BLE001 - a debug extra must never cost the picture
            self.wf_path = None

    # ---- viewer
    def _show_pic(self):
        self._fit, self.zoom, self.px, self.py = None, False, 0, 0
        self.state = "view"

    def _open(self, path, label):
        try:
            from PIL import Image
            self.pic = Image.open(path)
            self.pic.load()
            self.pic_name = label
            self._show_pic()
        except Exception:  # noqa: BLE001
            self.app.message("could not open\n" + path, title="satellites")

    def _view_box(self):
        return 0, 24, W, H - 24 - 20          # x, y, w, h of the picture area

    def _frame(self):
        """The part of the picture to paste, sized for the picture area."""
        _x, _y, bw, bh = self._view_box()
        if not self.zoom:
            if self._fit is None:
                s = bw / self.pic.width
                self._fit = self.pic.convert("RGB").resize((bw, max(1, int(self.pic.height * s))))
            im = self._fit
            self.py = max(0, min(self.py, im.height - bh))
            return im.crop((0, self.py, bw, self.py + bh))
        self.px = max(0, min(self.px, self.pic.width - bw))
        self.py = max(0, min(self.py, self.pic.height - bh))
        return self.pic.convert("RGB").crop((self.px, self.py, self.px + bw, self.py + bh))

    # ---- keys
    def key(self, k):
        """True = leave the mode."""
        back = k.name in ("esc", "del")
        if self.state == "list":
            if back:
                return True
            n = len(self.passes)
            if k.name in ("down", "j") and n:
                self.sel = (self.sel + 1) % n
            elif k.name in ("up", "k") and n:
                self.sel = (self.sel - 1) % n
            elif k.name == "enter" and n:
                self._arm(self.passes[min(self.sel, n - 1)])
            elif k.name == "a":
                self._auto_arm()
            elif k.name == "g":
                pics = pictures()
                if not pics:
                    self.app.message("no pictures yet.\nthey go to ~/Pictures/satellites.",
                                     title="pictures")
                else:
                    c = self.app.menu([lb for _p, lb in pics], title="pictures")
                    if c is not None:
                        self._open(*pics[c])
            return False
        if self.state == "armed":
            if back:
                self.armed, self.state = None, "list"
            return False
        if self.state == "rx":
            if back and self.app.menu(["keep receiving", "stop now"], title="stop the pass?") == 1:
                self.rx_error = None
                self._finish()
            return False
        if self.state == "saving":
            return False
        if self.state == "heard":
            if back:
                self.armed, self.state, self.sel = None, "list", 0
            elif k.name == "w" and self.wf_path:
                self._open(self.wf_path, "band during the pass · 230 khz across, time down")
            elif k.name in ("down", "j"):
                self.sel += 1
            elif k.name in ("up", "k"):
                self.sel = max(0, self.sel - 1)
            return False
        if self.state == "view":
            step = 80 if self.zoom else 60
            if back:
                self.pic, self.armed, self.state = None, None, "list"
            elif k.name == "enter":
                _x, _y, bw, bh = self._view_box()
                if self.zoom:
                    self.py = int(self.py * bw / self.pic.width)
                else:                        # zoom into the middle of what is on screen
                    s = self.pic.width / bw
                    self.px = int(self.pic.width / 2 - bw / 2)
                    self.py = int((self.py + bh / 2) * s - bh / 2)
                self.zoom = not self.zoom
            elif k.name in ("down", "j"):
                self.py += step
            elif k.name in ("up", "k"):
                self.py -= step
            elif k.name in ("right", "l") and self.zoom:
                self.px += step
            elif k.name in ("left", "h") and self.zoom:
                self.px -= step
        return False

    # ---- drawing
    def draw(self):
        getattr(self, "_draw_" + self.state)()

    def _draw_list(self):
        app = self.app
        app.title("spectrum · satellites", right=self.src)
        if not self.passes:
            app.text(0, 70, self.note or "no passes in the next %d hours" % HOURS, size=13,
                     color=cp0.MID, align="center", width=W)
            app.hint("g pictures · ? help · esc back")
            return
        now = time.time()
        rows = [pass_row(p, now=now) for p in self.passes]
        app.list(rows, min(self.sel, len(rows) - 1), size=13, bottom=H - 20 - (14 if self.note else 0))
        if self.note:
            app.text(0, H - 34, self.note, size=11, color=cp0.DIM, align="center", width=W)
        app.hint("enter arm · a next good · g pictures")

    def _head(self, right):
        app, p = self.app, self.armed
        app.title("spectrum · satellites", right=right)
        s = p["sat"]
        app.text(0, 30, s["name"], size=17, bold=True, align="center", width=W)
        app.text(0, 52, "%s  max %d°  %s to %s  %.3f MHz" % (
            time.strftime("%H:%M", time.localtime(p["aos"])), round(p["max_el"]),
            WH.compass(p["az_aos"]).lower(), WH.compass(p["az_los"]).lower(), s["mhz"]),
            size=11, color=cp0.MID, align="center", width=W)

    def _draw_armed(self):
        app, p = self.app, self.armed
        self._head("armed")
        app.text(0, 76, "starts in " + clock(p["aos"] - time.time()), size=19, align="center", width=W)
        app.text(0, 106, "keep this screen open during the pass", size=12, color=cp0.WHITE,
                 align="center", width=W)
        app.text(0, 124, "antenna: v-dipole, 53 cm arms, 120°, flat, n-s"
                 if p["sat"]["kind"] == "meteor" else "antenna: dipole upright, outdoors if you can",
                 size=11, color=cp0.DIM, align="center", width=W)
        app.hint("esc disarm · ? help")

    def _now_line(self):
        p = self.armed
        sat = self.sats.get(p["sat"]["norad"])
        if sat is None:
            return ""
        el, az = sat.el_at(time.time(), *self._pos())
        return "now %d° %s" % (round(el), WH.compass(az).lower()) if el == el else ""

    def _pos(self):
        fix = self.where.fix() if self.src == "gps" else None
        pos = fix or self.home or {"lat": 0.0, "lon": 0.0}
        return pos["lat"], pos["lon"], pos.get("alt") or 0.0

    def _slots(self):
        p = self.armed
        return max(1, int((p["los"] - p["aos"]) // SLOT_S))

    def picture_pct(self):
        """How much of the whole pass's picture strip has come in: the share
        of SLOT_S slices of the pass in which picture packets arrived."""
        return 100.0 * len(self.got_slots) / self._slots()

    def _draw_pass_bar(self, y):
        """The pass as a strip, left = rise, right = set: grey up to now,
        green where picture packets came in."""
        app, p = self.app, self.armed
        x0, w, h = 16, W - 32, 8
        n = self._slots()
        done = min(1.0, max(0.0, (time.time() - p["aos"]) / max(1.0, p["los"] - p["aos"])))
        app.rect(x0, y, w, h, color=cp0.DIM)
        if done > 0:
            app.rect(x0 + 1, y + 1, max(1, int((w - 2) * done)), h - 2, color=cp0.DIM, fill=cp0.DIM)
        for i in self.got_slots:
            if 0 <= i < n:
                a = x0 + 1 + int((w - 2) * i / n)
                b = x0 + 1 + int((w - 2) * (i + 1) / n)
                app.rect(a, y + 1, max(1, b - a), h - 2, color=cp0.GOOD, fill=cp0.GOOD)

    def _draw_rx(self):
        app, p = self.app, self.armed
        now = time.time()
        self._head("receiving")
        app.text(0, 72, "%s · %s left" % (clock(now - p["aos"]), clock(p["los"] - now)), size=15,
                 align="center", width=W)
        if self.rx_error:
            got = self.rx_error
        elif p["sat"]["kind"] == "meteor":
            got = ("picture %d%% · %d packets" % (self.picture_pct(), self.frames)) \
                if self.frames else "no picture yet"
        else:
            got = "%d packet%s heard" % (len(self.packets), "" if len(self.packets) == 1 else "s")
        now_at = self._now_line()
        line = got + ("  ·  " + now_at if now_at else "")
        app.text(0, 94, line, size=12, color=cp0.MID, align="center", width=W)
        if p["sat"]["kind"] == "meteor" and not self.rx_error:
            sig = "signal --" if self.level is None else "signal %+.1f dB" % self.level
            lock = ("locked · vit %d" % self.vit) if now - self.sync_t < 3 and self.vit is not None \
                else "searching"
            app.text(0, 114, sig + "  ·  " + lock, size=12,
                     color=cp0.WHITE if lock != "searching" else cp0.MID, align="center", width=W)
        if p["sat"]["kind"] == "iss" and self.packets:
            with self._lock:
                last = self.packets[0]
            app.text(8, 116, "%s %s" % (last[1], last[2])[:48], size=11, color=cp0.WHITE)
        if p["sat"]["kind"] == "meteor":
            self._draw_pass_bar(134)
            app.hint("keep this open · esc stop · ? help")
        else:
            app.text(0, 134, "keep this screen open during the pass", size=11, color=cp0.DIM,
                     align="center", width=W)
            app.hint("esc stop · ? help")

    def _draw_saving(self):
        self._head("saving")
        self.app.text(0, 84, "making the picture...", size=15, color=cp0.MID, align="center", width=W)
        self.app.hint("? help")

    def _draw_heard(self):
        app, p = self.app, self.armed
        if p["sat"]["kind"] == "meteor":
            self._head("pass over")
            app.text(0, 74, "no picture", size=15, align="center", width=W)
            app.text(0, 96, self.result or "", size=11, color=cp0.MID, align="center", width=W)
            best = "" if self.best is None else "best signal %+.1f dB · " % self.best
            app.text(0, 112, best + ("decoder locked %d times" % self.syncs if self.syncs
                                     else "decoder never locked"),
                     size=11, color=cp0.MID, align="center", width=W)
            app.text(0, 130, "check the antenna, try a higher pass", size=11, color=cp0.DIM,
                     align="center", width=W)
            app.hint(("w waterfall · " if self.wf_path else "") + "esc back · ? help")
            return
        with self._lock:
            pk = list(self.packets)
        app.title("spectrum · iss", right="%d packet%s" % (len(pk), "" if len(pk) == 1 else "s"))
        if self.rx_error:
            app.text(0, 74, self.rx_error, size=13, color=cp0.MID, align="center", width=W)
        elif not pk:
            app.text(0, 74, "nothing heard this pass", size=15, color=cp0.MID, align="center", width=W)
            app.text(0, 98, "the iss digipeater is not always on", size=11, color=cp0.DIM,
                     align="center", width=W)
        else:
            rows = [("%s %s" % (time.strftime("%H:%M", time.localtime(t)), src), txt[:22])
                    for t, src, txt in pk]
            self.sel = min(self.sel, len(rows) - 1)
            app.list(rows, self.sel, size=13)
        app.hint("esc back · ? help")

    def _draw_view(self):
        app = self.app
        x, y, _bw, _bh = self._view_box()
        app.title("spectrum · satellites", right=self.pic_name)
        app.image(self._frame(), x, y)
        app.hint("arrows pan · enter zoom · esc back" if self.zoom else "up/down scroll · enter zoom · esc")
