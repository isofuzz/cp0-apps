#!/usr/bin/env python3
"""Weather radio for the alerts app: an alert source that needs no network.

NOAA Weather Radio transmitters broadcast voice on seven narrow-FM channels
around 162.5 MHz and precede each warning with a SAME digital header. This
module uses the RTL-SDR dongle (through the shared rtlsdr module) to

  * measure the seven channels and say which is strongest      Radio.scan()
  * play one of them on the speaker and decode SAME headers
    from the same audio with multimon-ng                       Radio.listen(mhz)
  * keep the decoded alerts on disk in the inbox's message
    shape, so main.py lists them beside the ntfy ones          stored()

No UI code here; main.py draws. same.py parses the headers.

Nothing touches the dongle until Radio.open() is called, and Radio.close()
stops every process and releases it. Without the dongle (or the rtlsdr module)
open() returns the reason and nothing else happens.

UNTESTED ON HARDWARE (written against FAKE data only):
  * the multimon-ng command line, the 22050 Hz rate it is fed and the
    "EAS: ZCZC-..." output format are from memory of multimon-ng, not seen on
    this device. Everything about it is in MULTIMON_CMD / MULTIMON_RATE, and
    the reader only looks for ZCZC-... and NNNN anywhere in a line.
  * whether a real SAME burst survives rtl_fm at 16 kHz + linear resampling.
  * the channel scan against real transmitters.

Sample data is used when rtlsdr.FAKE is set (headless preview). Preview
switch: CP0_DEMO_NODONGLE=1 shows the no-dongle screen.
"""
import json
import os
import queue
import shutil
import subprocess
import threading
import time

import same

try:
    import numpy as np
except Exception:  # noqa: BLE001
    np = None
try:
    import rtlsdr
except Exception:  # noqa: BLE001 - the app works without the SDR module
    rtlsdr = None

CHANNELS = (162.400, 162.425, 162.450, 162.475, 162.500, 162.525, 162.550)   # MHz

# The SAME decoder: raw s16 mono audio on stdin, decoded text lines on stdout.
MULTIMON_CMD = ("multimon-ng", "-a", "EAS", "-t", "raw", "-")
MULTIMON_RATE = 22050            # Hz, the rate multimon-ng expects for raw input
LINE_BUFFER = ("stdbuf", "-oL")  # prefixed when available so lines arrive at once

FAKE = bool(rtlsdr.FAKE) if rtlsdr is not None else False
DEMO_NODONGLE = os.environ.get("CP0_DEMO_NODONGLE") == "1"

STORE_PATH = os.path.expanduser("~/.config/cp0/alerts-wx.json")
KEEP = 100
SOURCE = "wx"
TAG = "weather-radio"


# ---------------------------------------------------------------- stored alerts
def _when(epoch):
    return time.strftime("%b %-d %-I:%M %p", time.localtime(epoch)) if epoch is not None else "unknown"


def to_msg(a, mhz, heard):
    """A parsed SAME alert as an inbox message (the shape ntfy.fetch returns),
    plus source/same/test so the list can tell where it came from."""
    lines = ["weather radio · %s" % (a["station"] or a["org_name"]),
             "from %s" % a["org_name"],
             "issued %s" % _when(a["issued"]),
             "expires %s" % _when(a["expires"])]
    if a["locations"]:
        lines.append("areas: " + ", ".join(a["locations"]))
    lines += ["heard on %.3f MHz" % mhz, "", a["raw"]]
    return {"id": "wx-" + a["raw"], "time": int(heard), "title": a["name"],
            "message": "\n".join(lines), "priority": a["priority"], "tags": [TAG],
            "source": SOURCE, "same": a["raw"], "test": a["test"]}


def _sample(code, fips, valid_min, age, heard_at):
    hdr = same.build("WXR", code, fips, valid_min, heard_at - age, "KCLE/NWS")
    return to_msg(same.parse(hdr, heard_at), CHANNELS[-1], heard_at)


# FAKE: one decoded alert already in the inbox (the time sits inside ntfy.py's
# sample inbox), and one test message that "arrives" while monitoring.
_mem = [_sample("TOR", ["039173", "039051"], 30, 60, 1796573000 - 900)] if FAKE else []
_lock = threading.Lock()


def stored():
    """Alerts decoded from the radio so far, newest first."""
    if FAKE:
        return [dict(m) for m in _mem]
    try:
        with open(STORE_PATH) as f:
            msgs = json.load(f)
    except (OSError, ValueError):
        return []
    return [m for m in msgs if isinstance(m, dict) and "time" in m and "title" in m] \
        if isinstance(msgs, list) else []


def add(msg):
    """Store one alert. False if this exact header is already stored (the
    burst repeats each header three times)."""
    with _lock:
        msgs = _mem if FAKE else stored()
        if any(m.get("id") == msg["id"] for m in msgs):
            return False
        msgs.insert(0, msg)
        del msgs[KEEP:]
        if not FAKE:
            try:
                os.makedirs(os.path.dirname(STORE_PATH), exist_ok=True)
                tmp = STORE_PATH + ".tmp"
                with open(tmp, "w") as f:
                    json.dump(msgs, f)
                os.replace(tmp, STORE_PATH)
            except OSError:
                pass
        return True


# ---------------------------------------------------------------- audio
class Resampler:
    """s16 mono from one sample rate to another by linear interpolation,
    continuous across chunks (keeps the last sample and the phase)."""

    def __init__(self, src, dst):
        self.step = float(src) / float(dst)
        self.pos = 0.0               # next output position, in input samples from x[0]
        self.prev = None             # last input sample of the previous chunk
        self.odd = b""               # a dangling byte from a chunk of odd length

    def feed(self, data):
        data = self.odd + data
        self.odd = data[len(data) & ~1:]
        x = np.frombuffer(data[:len(data) & ~1], dtype="<i2").astype(np.float32)
        if x.size == 0:
            return b""
        if self.prev is not None:
            x = np.concatenate((self.prev, x))
        last = x.size - 1
        t = np.arange(self.pos, last + 1e-6, self.step)
        self.pos = max(0.0, (t[-1] + self.step if t.size else self.pos) - last)
        self.prev = x[-1:]
        return np.interp(t, np.arange(x.size), x).astype("<i2").tobytes()


# ---------------------------------------------------------------- the radio
def why_not():
    """'' if the dongle can be used right now, else a short reason. Never
    opens the dongle."""
    if DEMO_NODONGLE:
        return "no rtl-sdr dongle. plug it in."
    if rtlsdr is None:
        return "sdr support is not installed."
    st = rtlsdr.status()
    if st["usable"]:
        return ""
    return (st["hint"] or "the dongle is not available.").lower()


class Radio:
    """One weather-radio session: open() -> scan() -> listen(mhz) -> close().

    levels    dB per channel in CHANNELS (None = not measured / no reading)
    scanning  a scan is running; scan_i is the channel being measured
    best      index of the strongest channel once known
    freq      the channel being played, or None
    decoder   "on" | "missing" (no multimon-ng or numpy) | "stopped" | ""
    heard     alerts decoded this session, newest first (inbox messages)
    eom_at    when the last end-of-message (NNNN) was heard
    error     why listening stopped by itself, or ""
    """

    def __init__(self):
        self.weak = False                # scan found no channel clear of the noise
        self.levels = [None] * len(CHANNELS)
        self.scanning = False
        self.scan_i = 0
        self.best = None
        self.freq = None
        self.decoder = ""
        self.heard = []
        self.eom_at = None
        self.error = ""
        self._open = False
        self._scan_t = None
        self._scan_stop = False
        self._player = None
        self._mm = None
        self._sess = None
        self._since = 0.0

    # ---- ownership
    def open(self):
        """Take the dongle. '' when it is ours, else why not."""
        if self._open:
            return ""
        why = why_not()
        if why:
            return why
        who = rtlsdr.claim("alerts")
        if who:
            return "dongle busy: %s is using it. close that first." % who
        self._open = True
        return ""

    def close(self):
        """Stop everything and give the dongle back. Safe to call any time."""
        self.stop_listen()
        self._halt_scan()
        if rtlsdr is not None and self._open:
            rtlsdr.kill_all()
            rtlsdr.release()
        self._open = False

    # ---- find the local transmitter
    def scan(self):
        if not self._open or self.scanning or self.freq is not None:
            return
        self.levels = [None] * len(CHANNELS)
        self.best = None
        self.scanning = True
        self._scan_stop = False
        self._scan_t = threading.Thread(target=self._scan, daemon=True)
        self._scan_t.start()

    def _scan(self):
        for i, mhz in enumerate(CHANNELS):
            if self._scan_stop:
                break
            self.scan_i = i
            db = rtlsdr.level(mhz, span=1e4, gain=40)       # ~2 s each on the device
            if FAKE:
                time.sleep(0.1)
            if self._scan_stop:
                break
            self.levels[i] = db
        got = [(db, i) for i, db in enumerate(self.levels) if db is not None]
        if got and not self._scan_stop:
            self.best = max(got)[1]
            # A real transmitter stands well clear of the empty channels. On
            # the device 2026-12-20 (indoor dipole) all seven sat
            # within 6 dB of each other and the "strongest" was pure noise.
            dbs = sorted(db for db, _ in got)
            self.weak = len(dbs) > 2 and max(dbs) - dbs[len(dbs) // 2] < 8.0
        self.scanning = False

    def _halt_scan(self):
        """Stop a running scan and wait until its rtl_power is gone, so the
        dongle is free before anything else opens it."""
        t = self._scan_t
        self._scan_stop = True
        end = time.time() + 8
        while t is not None and t.is_alive() and time.time() < end:
            p = rtlsdr.level.proc
            if p is not None:
                try:
                    p.kill()
                except Exception:  # noqa: BLE001
                    pass
            t.join(0.1)
        self._scan_t = None
        self.scanning = False

    # ---- listen + decode
    def listen(self, mhz):
        """Play a channel on the speaker and decode SAME headers from it."""
        if not self._open:
            return
        self.stop_listen()
        self._halt_scan()
        self.error = ""
        self.eom_at = None
        self.freq = mhz
        self._since = time.time()
        sess = self._sess = {"stop": False, "fake_sent": False}
        pl = self._player = rtlsdr.Player()
        pl.set_band(rtlsdr.BANDS.index(rtlsdr.band("wx")))
        pl.set_freq(mhz)
        if FAKE:
            self.decoder = "on"
            pl.play()
            return
        self.decoder = "missing"
        if np is not None and shutil.which(MULTIMON_CMD[0]):
            cmd = list(MULTIMON_CMD)
            if shutil.which(LINE_BUFFER[0]):
                cmd = list(LINE_BUFFER) + cmd
            try:
                mm = self._mm = rtlsdr.spawn(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.STDOUT)
            except Exception:  # noqa: BLE001
                mm = self._mm = None
            if mm is not None:
                self.decoder = "on"
                q = queue.Queue(maxsize=64)          # ~16 s of audio; more is dropped
                rate = rtlsdr.fm_cmd(pl.band, pl.freq)[1]

                def tap(b):                          # relay thread: hand off, never block
                    try:
                        q.put_nowait(b)
                    except queue.Full:
                        pass
                pl.tap = tap
                sess["q"] = q
                threading.Thread(target=self._feed, args=(sess, mm, q, rate), daemon=True).start()
                threading.Thread(target=self._read, args=(sess, mm), daemon=True).start()
        pl.play()

    def _feed(self, sess, mm, q, rate):
        """Worker: resample the tapped audio and write it to the decoder."""
        rs = Resampler(rate, MULTIMON_RATE)
        try:
            while not sess["stop"]:
                try:
                    b = q.get(timeout=1.0)
                except queue.Empty:
                    continue
                if b is None:
                    break
                mm.stdin.write(rs.feed(b))
                mm.stdin.flush()
        except Exception:  # noqa: BLE001 - decoder went away
            if not sess["stop"]:
                self.decoder = "stopped"

    def _read(self, sess, mm):
        """Worker: decoder output lines -> alerts."""
        try:
            for raw in mm.stdout:
                if sess["stop"]:
                    return
                self._line(raw.decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            pass
        if not sess["stop"]:
            self.decoder = "stopped"

    def _line(self, line):
        """One line of decoder output. Looks for a header or the end marker
        anywhere in it; anything else (banner, noise) is ignored."""
        for hdr in same.find(line):
            a = same.parse(hdr)
            if a is None:
                continue
            msg = to_msg(a, self.freq or 0.0, time.time() if not FAKE else 1796573000 - 30)
            add(msg)                                 # no-op if already in the inbox
            if not any(h["id"] == msg["id"] for h in self.heard):
                self.heard.insert(0, msg)
        if same.has_eom(line):
            self.eom_at = time.time()

    def poll(self):
        """Call from the UI loop while listening: notices a dead rtl_fm, and
        in FAKE delivers the sample test message after a second."""
        s = self._sess
        if s is None or self.freq is None:
            return
        if FAKE:
            if not s["fake_sent"] and time.time() - self._since > 1.0:
                s["fake_sent"] = True
                hdr = same.build("WXR", "RWT", ["039173"], 15, 1796573000 - 60, "KCLE/NWS")
                self._line("EAS: " + hdr)
                self._line("EAS: NNNN")
            return
        fm = getattr(self._player, "_fm", None)      # Player has no "still alive?" of its own
        if fm is None or fm.poll() is not None:
            self.stop_listen()
            self.error = "radio stopped. is the dongle plugged in?"

    def stop_listen(self):
        s, self._sess = self._sess, None
        if s is not None:
            s["stop"] = True
        if self._player is not None:
            self._player.stop()                      # rtl_fm first: no more audio arrives
            self._player = None
        if s is not None and s.get("q") is not None:
            try:
                s["q"].put_nowait(None)
            except queue.Full:
                pass
        if self._mm is not None:
            rtlsdr.kill(self._mm)                    # ends both workers (EOF / broken pipe)
            for f in (self._mm.stdin, self._mm.stdout):
                try:
                    f.close()
                except Exception:  # noqa: BLE001 - unsent audio for a dead decoder
                    pass
            self._mm = None
        self.freq = None
        self.decoder = ""
