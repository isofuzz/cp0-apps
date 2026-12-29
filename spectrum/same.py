"""same.py -- NOAA Weather Radio alerts (SAME headers): decoder, tables,
parser. No UI and no radio code, so any app can use it: the sdr radio shows
a banner on the noaa weather band (sdr/main.py); a weather app can reuse it.

API
    a = same.Alerts(rate=16000, on_alert=fn)   # fn(alert) runs on a reader thread
    a.start()                  # spawns multimon-ng (a.state: listening / missing)
    a.feed(pcm_bytes)          # s16 mono audio at `rate`; never blocks, never raises
    a.ingest(line)             # OR a line of your own multimon-ng -a EAS output
    a.history                  # last KEEP alerts, newest first (read back from LOG)
    a.pending                  # newest alert not yet dismiss()ed, else None
    a.version                  # changes whenever history / pending / state does
    a.stop()
    same.parse(header) -> alert dict or None      same.parse_line(line) -> header or None
    same.sample() -> the SAMPLE alert, marked sample=True (previews only)
    same.describe(alert) -> [plain-words lines]   same.area_short(alert)
    same.severity(alert) -> "test" | "warning" | "notice"

An alert dict: raw (the header), org, code (e.g. "TOR"), event ("tornado
warning"), who ("weather service"), areas (["Maricopa AZ", ...]),
issued / until / received (unix time), sender ("KPSR/NWS"), sample (bool).
Alerts(fake=True) spawns nothing and raises one SAMPLE alert 2.5 s after
start(), for headless previews.

How the sdr radio feeds it:

    rtl_fm (16 kHz audio) -> relay -> speaker            (rtlsdr.Player, as before)
                              `-> Player.tap -> resample 16000 -> 22050 Hz
                                   -> multimon-ng -q -c -a EAS -t raw -

Before every alert (and in the Required Weekly Test, Wednesdays around noon)
the station sends a SAME header three times as 520.83 baud AFSK (mark
2083.3 Hz, space 1562.5 Hz):

    ZCZC-ORG-EEE-PSSCCC-PSSCCC+TTTT-JJJHHMM-LLLLLLLL-

  ORG who (WXR = the weather service), EEE the event (TOR, SVR, RWT...),
  PSSCCC areas (P part of the county, SS state FIPS, CCC county FIPS),
  TTTT how long it is valid (hhmm), JJJHHMM when it was issued (day of the
  year + UTC time), LLLLLLLL the sender (e.g. KPSR/NWS).

The output line parse() reads comes from the multimon-ng 1.3.1 source
(demod_eas.c), not from memory: it prints

    EAS: ZCZC-WXR-RWT-004013+0030-3551705-KPSR/NWS-

only once two of the three bursts agree, and never the same header twice in
a row; "EAS: NNNN" ends a message and is ignored here. Its "(part)" lines are
verbosity 1 and so never appear. Each header must then match HEADER exactly,
so noise cannot raise an alert.

multimon-ng is a second process that never touches the dongle, so the audio
the user hears is not changed; if it falls behind, chunks are dropped rather
than delaying the speaker.

Verified 2026-12-21, on the Mac and on the device, through Alerts.feed in
odd-sized chunks: synthetic headers (synth() below, built from the spec) in
200 s of real 162.500 MHz audio decode every time down to +3 dB SNR (white
noise over the 8 kHz audio band) and not at 0 dB; never a wrong header. The
linear Resampler decodes as well as scipy's polyphase one. 200 s of the live
feed raised nothing (multimon-ng: 1.2% of a core). No real alert has been
decoded yet: the Wednesday weekly test will be the first.

Alerts are logged one per line to ~/.local/state/cp0/sdr-alerts.log (tab
separated: received, event, area, until, sender, raw header); the last few are
read back from there, so history survives a restart.

    python3 same.py selftest            # synthesise a header, decode it (needs multimon-ng)
    python3 same.py ZCZC-WXR-...-       # parse one header into plain words
"""
import datetime as dt
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time

import numpy as np

LOG = os.path.expanduser("~/.local/state/cp0/sdr-alerts.log")
KEEP = 8                        # alerts kept in Alerts.history
MM_RATE = 22050                 # what multimon-ng's EAS demodulator wants
CMD = ["multimon-ng", "-q", "-c", "-a", "EAS", "-t", "raw", "-"]

HEADER = re.compile(r"ZCZC-([A-Z]{3})-([A-Z0-9]{3})((?:-\d{6}){1,31})\+(\d{4})"
                    r"-(\d{3})(\d{2})(\d{2})-([^-]{1,8})-$")

ORGS = {"WXR": "weather service", "EAS": "broadcast station", "CIV": "civil authorities",
        "PEP": "national (pep)"}

# 47 CFR 11.31 event codes plus the NWS ones that go out on weather radio.
EVENTS = {
    "EAN": "national emergency", "NIC": "national info center", "NPT": "national test",
    "RMT": "monthly test", "RWT": "weekly test", "DMO": "practice / demo",
    "ADR": "administrative message", "NMN": "network message",
    "TOR": "tornado warning", "TOA": "tornado watch",
    "SVR": "severe thunderstorm warning", "SVA": "severe thunderstorm watch",
    "SVS": "severe weather statement", "SPS": "special weather statement",
    "FFW": "flash flood warning", "FFA": "flash flood watch", "FFS": "flash flood statement",
    "FLW": "flood warning", "FLA": "flood watch", "FLS": "flood statement",
    "HWW": "high wind warning", "HWA": "high wind watch", "EWW": "extreme wind warning",
    "DSW": "dust storm warning", "BZW": "blizzard warning", "WSW": "winter storm warning",
    "WSA": "winter storm watch", "FRW": "fire warning", "FSW": "flash freeze warning",
    "FZW": "freeze warning", "HUW": "hurricane warning", "HUA": "hurricane watch",
    "HLS": "hurricane statement", "TRW": "tropical storm warning", "TRA": "tropical storm watch",
    "SSW": "storm surge warning", "SSA": "storm surge watch", "TSW": "tsunami warning",
    "TSA": "tsunami watch", "EQW": "earthquake warning", "VOW": "volcano warning",
    "AVW": "avalanche warning", "AVA": "avalanche watch", "CFW": "coastal flood warning",
    "CFA": "coastal flood watch", "SMW": "special marine warning",
    "CAE": "child abduction emergency", "BLU": "blue alert", "CDW": "civil danger warning",
    "CEM": "civil emergency", "EVI": "evacuate now", "SPW": "shelter in place",
    "LAE": "local area emergency", "LEW": "law enforcement warning",
    "HMW": "hazardous materials warning", "RHW": "radiological hazard warning",
    "NUW": "nuclear plant warning", "TOE": "911 outage", "FRA": "fire watch"}
TESTS = ("RWT", "RMT", "NPT", "DMO", "ADR", "NMN", "NIC")

STATES = {"04": "AZ", "06": "CA", "32": "NV"}
_CA = ("Alameda,Alpine,Amador,Butte,Calaveras,Colusa,Contra Costa,Del Norte,El Dorado,"
       "Fresno,Glenn,Humboldt,Imperial,Inyo,Kern,Kings,Lake,Lassen,Los Angeles,Madera,"
       "Marin,Mariposa,Mendocino,Merced,Modoc,Mono,Monterey,Napa,Nevada,Orange,Placer,"
       "Plumas,Riverside,Sacramento,San Benito,San Bernardino,San Diego,San Francisco,"
       "San Joaquin,San Luis Obispo,San Mateo,Santa Barbara,Santa Clara,Santa Cruz,Shasta,"
       "Sierra,Siskiyou,Solano,Sonoma,Stanislaus,Sutter,Tehama,Trinity,Tulare,Tuolumne,"
       "Ventura,Yolo,Yuba").split(",")
# FIPS county codes: California's 58 are 001-115 in alphabetical order, odd only.
COUNTIES = {"06%03d" % (2 * i + 1): n for i, n in enumerate(_CA)}
COUNTIES.update({"32" + c: n for c, n in (
    ("001", "Churchill"), ("003", "Clark"), ("005", "Douglas"), ("007", "Elko"),
    ("009", "Esmeralda"), ("011", "Eureka"), ("013", "Humboldt"), ("015", "Lander"),
    ("017", "Lincoln"), ("019", "Lyon"), ("021", "Mineral"), ("023", "Nye"),
    ("027", "Pershing"), ("029", "Storey"), ("031", "Washoe"), ("033", "White Pine"),
    ("510", "Carson City"))})
COUNTIES.update({"04" + c: n for c, n in (
    ("001", "Apache"), ("003", "Cochise"), ("005", "Coconino"), ("007", "Gila"),
    ("009", "Graham"), ("011", "Greenlee"), ("012", "La Paz"), ("013", "Maricopa"),
    ("015", "Mohave"), ("017", "Navajo"), ("019", "Pima"), ("021", "Pinal"),
    ("023", "Santa Cruz"), ("025", "Yavapai"), ("027", "Yuma"))})
PARTS = ("", "nw", "n", "ne", "w", "central", "e", "sw", "s", "se")

SAMPLE = "ZCZC-WXR-RWT-004013-004021+0030-3551705-SAMPLE  -"   # preview only, never a decode


# ---------------------------------------------------------------- parsing
def place(code):
    """'004013' -> 'Maricopa AZ'; '704013' -> 'Maricopa AZ (sw)';
    '006000' -> 'all of CA'; unknown -> the code itself."""
    p, ss, ccc = int(code[0]), code[1:3], code[3:]
    if ss == "00":
        return "all of the US"
    st = STATES.get(ss)
    if st is None:
        return code
    name = "all of " + st if ccc == "000" else \
        (COUNTIES[ss + ccc] + " " + st if ss + ccc in COUNTIES else code)
    return name + (" (%s)" % PARTS[p] if 0 < p < len(PARTS) and ccc != "000" else "")


def parse(raw, received=None):
    """A SAME header (as multimon-ng prints it, minus 'EAS: ') -> alert dict,
    or None if it is not exactly the right shape."""
    m = HEADER.match(raw.strip())
    if not m:
        return None
    org, ev, locs, tttt, jjj, hh, mm, sender = m.groups()
    day, hh, mm = int(jjj), int(hh), int(mm)
    if not (1 <= day <= 366 and hh < 24 and mm < 60 and int(tttt[2:]) < 60):
        return None
    received = time.time() if received is None else received
    now = dt.datetime.fromtimestamp(received, dt.timezone.utc)
    issued = None
    for year in (now.year, now.year - 1):     # a header from Dec 31 heard on Jan 1
        t = dt.datetime(year, 1, 1, hh, mm, tzinfo=dt.timezone.utc) + dt.timedelta(days=day - 1)
        if t <= now + dt.timedelta(days=1):
            issued = t
            break
    if issued is None:
        return None
    until = issued + dt.timedelta(hours=int(tttt[:2]), minutes=int(tttt[2:]))
    codes = locs.strip("-").split("-")
    return {"raw": raw.strip(), "org": org, "code": ev, "event": EVENTS.get(ev, "event " + ev),
            "who": ORGS.get(org, org), "areas": [place(c) for c in codes],
            "issued": issued.timestamp(), "until": until.timestamp(),
            "sender": sender.strip(), "received": received, "sample": False}


def parse_line(line):
    """One line of multimon-ng output -> the header in it, or None."""
    line = line.strip()
    if not line.startswith("EAS: ZCZC-"):
        return None
    return line[5:]


def clock(ts):
    return time.strftime("%H:%M %Z", time.localtime(ts))


def area_short(a, n=2):
    s = ", ".join(a["areas"][:n])
    return s + (" +%d" % (len(a["areas"]) - n) if len(a["areas"]) > n else "")


def severity(a):
    """'test', 'warning' (act now) or 'notice' (watches, statements, the rest)."""
    if a["code"] in TESTS:
        return "test"
    return "warning" if a["code"].endswith("W") or a["code"] in ("EAN", "TOR", "SVR", "EVI") \
        else "notice"


def sample():
    """SAMPLE as an alert issued now, marked sample=True. Previews only."""
    a = parse(SAMPLE.replace("3551705", time.strftime("%j%H%M", time.gmtime())))
    a["sample"], a["sender"] = True, "sample data"
    return a


def describe(a):
    """The whole alert in plain words, one fact per line."""
    return [a["event"] + (" (sample data)" if a["sample"] else ""),
            "areas: " + ", ".join(a["areas"]),
            "issued " + clock(a["issued"]),
            ("until " if a["until"] > time.time() else "ended ") + clock(a["until"]),
            "by " + a["who"] + " · " + a["sender"]]


def log_line(a):
    return "\t".join([dt.datetime.fromtimestamp(a["received"]).astimezone().isoformat(timespec="seconds"),
                      a["event"], ", ".join(a["areas"]), "until " + clock(a["until"]),
                      a["sender"], a["raw"]])


# ---------------------------------------------------------------- streaming
class Resampler:
    """s16 mono at one rate -> s16 mono at another, chunk by chunk with no
    seams: linear interpolation that carries its phase and last sample over.
    Plenty for 1.5-2.1 kHz tones at 16 -> 22.05 kHz, and cheap."""

    def __init__(self, src, dst):
        self.step = src / float(dst)
        self.pos = 0.0                      # next output position, in input samples
        self.prev = None                    # last input sample of the previous chunk
        self.odd = b""                      # a dangling byte from an odd-sized read

    def __call__(self, b):
        b = self.odd + b
        self.odd = b[len(b) & ~1:]
        x = np.frombuffer(b[:len(b) & ~1], dtype="<i2").astype(np.float32)
        if self.prev is not None:
            x = np.concatenate(([self.prev], x))
        if len(x) < 2:
            self.prev = x[-1] if len(x) else self.prev
            return b""
        last = len(x) - 1
        t = np.arange(self.pos, last, self.step)
        y = np.interp(t, np.arange(len(x)), x)
        self.pos = (t[-1] + self.step - last) if len(t) else self.pos - last
        self.prev = x[-1]
        return np.clip(np.round(y), -32768, 32767).astype("<i2").tobytes()


class Alerts:
    """A running SAME decoder plus the alerts it has heard. A header heard
    again while it is still valid is not raised twice. Raised alerts are
    appended to `log` (os.devnull to skip) unless they are samples."""

    def __init__(self, rate=16000, log=LOG, fake=False, on_alert=None):
        self.rate = rate
        self.log = log
        self.fake = fake
        self.on_alert = on_alert
        self.history = [] if fake else self._load()
        self.pending = None
        self.version = 0
        self.state = "off"              # off | listening | missing | stopped
        self._proc = None
        self._q = None
        self._fake_at = None

    @property
    def running(self):
        return self.state != "off"

    def sync(self, active, rate=None):
        """Call every loop with whether audio is flowing: starts / stops the
        decoder to match, notices a dead multimon-ng, raises the fake SAMPLE."""
        if rate and rate != self.rate and self.running:
            self.stop()
        self.rate = rate or self.rate
        if active and not self.running:
            self.start()
        elif not active and self.running:
            self.stop()
        if self.running and self._fake_at and time.time() >= self._fake_at:
            self._fake_at = None        # one sample per run, clearly marked
            self._raise(sample(), log=False)
        if self._proc is not None and self._proc.poll() is not None and self.state == "listening":
            self.state = "stopped"
            self.version += 1

    def start(self):
        self.state = "listening"
        self.version += 1
        if self.fake:
            if not any(a["sample"] for a in self.history):
                self._fake_at = time.time() + 2.5
            return
        if not shutil.which(CMD[0]):
            self.state = "missing"
            return
        try:
            self._proc = subprocess.Popen(CMD, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, text=False)
        except OSError:
            self.state = "missing"
            return
        self._q = queue.Queue(maxsize=32)          # ~8 s of audio; past that, drop
        threading.Thread(target=self._write,
                         args=(self._proc, self._q, Resampler(self.rate, MM_RATE)),
                         daemon=True).start()
        threading.Thread(target=self._read, args=(self._proc,), daemon=True).start()

    def stop(self):
        self.state = "off"
        self.version += 1
        self._fake_at = None
        if self._q is not None:
            try:
                self._q.put_nowait(None)
            except queue.Full:
                pass
        self._q = None
        p, self._proc = self._proc, None
        if p is not None:
            try:
                p.kill()
                p.wait(timeout=2)
            except Exception:  # noqa: BLE001
                pass

    # -- audio in (the radio's relay thread: must be quick, must not raise)
    def feed(self, b):
        q = self._q
        if q is not None:
            try:
                q.put_nowait(b)
            except queue.Full:
                pass

    def _write(self, proc, q, rs):
        try:
            while True:
                b = q.get()
                if b is None:
                    break
                proc.stdin.write(rs(b))
                proc.stdin.flush()
        except (OSError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass

    def _read(self, proc):
        try:
            for line in proc.stdout:
                self.ingest(line.decode("ascii", "replace"))
        except (OSError, ValueError):
            pass

    def ingest(self, line):
        """One line of multimon-ng EAS output. Returns the alert it raised, if any."""
        raw = parse_line(line)
        a = parse(raw) if raw else None
        return a if a is not None and self._raise(a) else None

    # -- alerts
    def _raise(self, a, log=True):
        for h in self.history:                  # the same header again while it is valid
            if h["raw"] == a["raw"] and a["received"] < max(h["until"], h["received"] + 900):
                return False
        self.history = ([a] + self.history)[:KEEP]
        self.pending = a
        self.version += 1
        if self.on_alert is not None:
            try:
                self.on_alert(a)
            except Exception:  # noqa: BLE001 - a bad callback must not stop the decoder
                pass
        if log and not a["sample"]:
            try:
                os.makedirs(os.path.dirname(self.log), exist_ok=True)
                with open(self.log, "a") as f:
                    f.write(log_line(a) + "\n")
            except OSError:
                pass
        return True

    def _load(self):
        try:
            with open(self.log) as f:
                lines = f.readlines()[-KEEP:]
        except OSError:
            return []
        out = []
        for ln in reversed(lines):
            cols = ln.rstrip("\n").split("\t")
            try:
                a = parse(cols[-1], dt.datetime.fromisoformat(cols[0]).timestamp())
            except (ValueError, IndexError):
                a = None
            if a:
                out.append(a)
        return out

    def dismiss(self):
        self.pending = None
        self.version += 1

    def note(self):
        """A few quiet words on what the decoder is doing."""
        return {"listening": "alerts: listening", "missing": "alerts: no multimon-ng",
                "stopped": "alerts: decoder stopped"}.get(self.state, "alerts: off")


# ---------------------------------------------------------------- selftest
def synth(header, rate=MM_RATE, amp=8000.0):
    """A SAME burst x3 as s16 audio, built from the spec: 16 x 0xAB preamble
    then the header, bytes LSB first, 520.83 baud, mark 2083.3 Hz (1) and
    space 1562.5 Hz (0), continuous phase, ~1 s gaps."""
    bits = []
    for ch in b"\xab" * 16 + header.encode("ascii"):
        bits += [(ch >> i) & 1 for i in range(8)]
    n = np.arange(len(bits) * rate * 96 // 50000 + 1)            # 520.83 baud = 50000/96
    sym = np.minimum(np.floor(n * 50000 / 96 / rate).astype(int), len(bits) - 1)
    f = np.where(np.array(bits)[sym] == 1, 6250.0 / 3, 1562.5)
    burst = amp * np.sin(2 * np.pi * np.cumsum(f) / rate)
    gap = np.zeros(rate)
    return np.concatenate([gap, burst, gap, burst, gap, burst, gap])


def selftest():
    """Header -> audio at 16 kHz -> the real feed path (resample, multimon-ng)."""
    a = Alerts(rate=16000, log=os.devnull)
    a.start()
    if a.state != "listening":
        print("multimon-ng not found")
        return 1
    hdr = "ZCZC-WXR-TOR-004013+0045-3551705-KPSR/NWS-"
    pcm = synth(hdr, rate=16000).astype("<i2").tobytes()
    for i in range(0, len(pcm), 8192):
        a.feed(pcm[i:i + 8192])
    t = time.time() + 10
    while time.time() < t and not a.history:
        time.sleep(0.1)
    a.stop()
    ok = bool(a.history) and a.history[0]["raw"] == hdr
    print("decoded:", "%s | %s" % (a.history[0]["event"], area_short(a.history[0])) if ok else "nothing")
    return 0 if ok else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["selftest"]:
        sys.exit(selftest())
    if len(sys.argv) == 2 and parse(sys.argv[1]):
        print("\n".join(describe(parse(sys.argv[1]))))
        sys.exit(0)
    print(__doc__)
