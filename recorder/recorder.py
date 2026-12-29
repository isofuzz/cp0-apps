#!/usr/bin/env python3
"""recorder.py: UI-free wrapper around the CardputerZero's microphone.

Records 48 kHz WAV to apps/recorder/data, plays clips back and reports the
input level. main.py (the record and list screens) imports this; nothing here
draws. By default it is exactly as before: mono 16-bit from the default input.
Recorder.source / .channels / .bits pick another input (a USB interface or mic)
and stereo or 24-bit; list_sources() finds the inputs: PipeWire through
`pactl list short sources`, else `wpctl status`, else ALSA `arecord -l`.
The picker and the stereo/24-bit paths are untested on hardware.

Audio tools, picked at runtime:
  * record:  pw-record (PipeWire), else arecord (ALSA), else none.
  * play:    pw-play (PipeWire), else aplay (ALSA), else none.
The device runs Debian ARM64 with PipeWire (card 0 = ES8389-Audio), so pw-* is
normally used. The ALSA tools cover the case where PipeWire isn't running.

Real vs. fake (same pattern as camera.py and chat/gps.py):
  * On the device (not headless, or CP0_REAL=1) it runs the real tools.
  * Headless without CP0_REAL (a computer, cp0-preview, selftest) it fakes
    audio: the record screen shows a synthetic level, stopping a "recording"
    writes a generated tone WAV, and the list is seeded with two sample clips
    so every screen renders. CP0_FAKE=1 forces fake mode anywhere.
Importing or previewing never needs a microphone.

Radio as a second source (class Radio, opt-in): the RTL-SDR dongle through the
SDK's rtlsdr.Player. The demodulated audio that plays on the speaker is also
handed to us (Player.tap) and written to the same data/ folder as a WAV at the
radio's own sample rate (32 kHz FM broadcast, 16 kHz narrow FM, 12 kHz AM/SSB),
named rec-<date>-<time>-<band>-<MHz>.wav. No dongle, or rtlsdr missing: the
mic recorder is unaffected.
"""
import array
import collections
import math
import os
import shutil
import subprocess
import threading
import time
import wave

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

try:                               # optional: the RTL-SDR as a second source
    import rtlsdr
except Exception:  # noqa: BLE001
    rtlsdr = None

# Clips are stored in the app's data/ folder (gitignored).
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
RATE = 48000
CHANNELS = 1                       # the default take: mono
SAMPWIDTH = 2                      # 16-bit signed little-endian (the default)
# Formats a take can use: bits -> (pw-record --format, arecord -f, bytes/sample).
# 24-bit is packed 3-byte little-endian in the WAV either way.
FORMATS = {16: ("s16", "S16_LE", 2), 24: ("s24", "S24_3LE", 3)}
# PulseAudio/PipeWire sample formats deeper than 16 bits (pactl's sample spec).
DEEP_FORMATS = ("s24", "s32", "float32", "f32")
PREFIX = "rec-"
FAKE_MAX_SECS = 20                 # cap a faked clip's written length
RADIO_MAX_CHUNKS = 3000            # radio audio waiting for the card (~5 min at 10/s); past it, stop


# ---------------------------------------------------------------- fake gate
def _fake():
    """Fake audio when CP0_FAKE=1, or when headless without CP0_REAL."""
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


# ---------------------------------------------------------------- inputs
# A source is a dict: {"kind": "pw"|"alsa", "id": what the tool targets
# (PipeWire node name or id, ALSA device), "name": what the screen shows,
# "ch": channels it delivers or None (unknown), "deep": True if it delivers
# more than 16 bits, False if not, None (unknown)}. None = the default input.
_TREE = " │├└─|`-"          # wpctl's tree-drawing characters


def parse_pactl_sources(text):
    """Sources from `pactl list short sources` (tab separated: index, name,
    driver, sample spec, state). Monitors of outputs are left out."""
    out = []
    for line in (text or "").splitlines():
        cols = line.split("\t")
        if len(cols) < 4 or cols[1].endswith(".monitor"):
            continue
        spec = cols[3].lower().split()              # "s24le 2ch 48000hz"
        ch = next((int(x[:-2]) for x in spec if x.endswith("ch") and x[:-2].isdigit()), None)
        deep = any(spec[0].startswith(f) for f in DEEP_FORMATS) if spec else None
        name = cols[1]
        for pre in ("alsa_input.", "bluez_input."):
            if name.startswith(pre):
                name = name[len(pre):]
        out.append({"kind": "pw", "id": cols[1], "name": name, "ch": ch, "deep": deep})
    return out


def parse_wpctl_sources(text):
    """Sources from `wpctl status`: the numbered lines of the Audio section's
    Sources block (' |  *   50. USB Audio Analog Stereo   [vol: 1.00]')."""
    out, section, in_audio = [], None, False
    for line in (text or "").splitlines():
        s = line.strip(_TREE)
        if not s:
            continue
        if line[0] not in _TREE:                    # top level: Audio / Video / Settings
            in_audio = s.lower().startswith("audio")
            section = None
            continue
        if s.endswith(":"):
            section = s[:-1].strip().lower()
            continue
        if not in_audio or section != "sources":
            continue
        num, _, rest = s.lstrip("* ").partition(".")
        if not num.strip().isdigit():
            continue
        name = rest.split("[", 1)[0].strip()
        low = name.lower()
        out.append({"kind": "pw", "id": num.strip(), "name": name,
                    "ch": 2 if "stereo" in low else (1 if "mono" in low else None),
                    "deep": None})
    return out


def parse_arecord_list(text):
    """Capture devices from `arecord -l`:
    'card 1: USB [Scarlett Solo USB], device 0: USB Audio [USB Audio]'."""
    out = []
    for line in (text or "").splitlines():
        if not line.startswith("card ") or ", device " not in line:
            continue
        try:
            card_part, dev_part = line.split(", device ", 1)
            cid = card_part.split(":", 1)[1].strip().split(" ", 1)[0]
            cname = card_part.split("[", 1)[1].split("]", 1)[0] if "[" in card_part else cid
            dev = dev_part.split(":", 1)[0].strip()
        except IndexError:
            continue
        out.append({"kind": "alsa", "id": "plughw:CARD=%s,DEV=%s" % (cid, dev),
                    "name": cname if dev == "0" else "%s #%s" % (cname, dev),
                    "ch": None, "deep": None})
    return out


FAKE_SOURCES = [
    {"kind": "pw", "id": "alsa_input.platform-es8389.mono", "name": "built-in mic",
     "ch": 1, "deep": False},
    {"kind": "pw", "id": "alsa_input.usb-Generic_USB_Audio.analog-stereo",
     "name": "usb audio (sample)", "ch": 2, "deep": True},
]

# (tool, argv, parser), tried in order; the first that lists anything wins.
SOURCE_LISTERS = [
    ("pactl", ["pactl", "list", "short", "sources"], parse_pactl_sources),
    ("wpctl", ["wpctl", "status"], parse_wpctl_sources),
    ("arecord", ["arecord", "-l"], parse_arecord_list),
]


def list_sources():
    """The inputs this device can record from (see the source dict above)."""
    if _fake():
        return [dict(x) for x in FAKE_SOURCES]
    for tool, argv, parse in SOURCE_LISTERS:
        if not shutil.which(tool):
            continue
        try:
            r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, timeout=4)
        except (OSError, subprocess.SubprocessError):
            continue
        found = parse(r.stdout)
        if found:
            return found
    return []


def can_stereo(src):
    """Stereo is offered unless the source is known to be mono."""
    return src is None or src.get("ch") is None or src["ch"] >= 2


def can_deep(src):
    """24-bit is offered unless the source is known to deliver 16 bits."""
    return src is None or src.get("deep") is not False


# ---------------------------------------------------------------- tool choice
def _record_cmd(path, source=None, channels=CHANNELS, bits=16):
    """The argv to capture 48 kHz WAV to `path` from `source` (None = the
    default input), or None if no tool. With the defaults it is exactly the
    old mono 16-bit command."""
    pwfmt, alsafmt, _w = FORMATS[bits]
    alsa = source is not None and source.get("kind") == "alsa"
    if shutil.which("pw-record") and not alsa:
        cmd = ["pw-record", "--rate", str(RATE), "--channels", str(channels), "--format", pwfmt]
        if source is not None:
            cmd += ["--target", str(source["id"])]
        return cmd + [path]
    if shutil.which("arecord"):
        cmd = ["arecord", "-q", "-f", alsafmt, "-r", str(RATE), "-c", str(channels)]
        if alsa:
            cmd += ["-D", source["id"]]
        return cmd + [path]
    return None


def _play_cmd(path):
    """The argv to play `path`, or None if no tool."""
    if shutil.which("pw-play"):
        return ["pw-play", path]
    if shutil.which("aplay"):
        return ["aplay", "-q", path]
    return None


def backend_name():
    """Name of the capture tool for status and help: 'fake', 'pw-record',
    'arecord' or 'none'."""
    if _fake():
        return "fake"
    if shutil.which("pw-record"):
        return "pw-record"
    if shutil.which("arecord"):
        return "arecord"
    return "none"


# ---------------------------------------------------------------- helpers
def _stamp_path(ts=None, tag=""):
    """apps/recorder/data/rec-YYYYMMDD-HHMMSS.wav, with -2, -3... appended if
    a clip from the same second exists. `tag` (radio takes: '-fm-100.3') goes
    after the time."""
    name = time.strftime(PREFIX + "%Y%m%d-%H%M%S", time.localtime(ts)) + tag
    path = os.path.join(DATA_DIR, name + ".wav")
    n = 2
    while os.path.exists(path):
        path = os.path.join(DATA_DIR, "%s-%d.wav" % (name, n))
        n += 1
    return path


def wav_duration(path):
    """Length in seconds from the WAV header, or from the file size if the
    header is missing or incomplete (e.g. a clip cut off mid-write)."""
    try:
        with wave.open(path, "rb") as wf:
            fr = wf.getframerate()
            if fr:
                return wf.getnframes() / float(fr)
    except Exception:  # noqa: BLE001
        pass
    try:
        return max(0.0, (os.path.getsize(path) - 44) / float(RATE * CHANNELS * SAMPWIDTH))
    except OSError:
        return 0.0


def wav_frames(path):
    """Audio frames in a WAV whose header was finalised, else 0 (missing,
    unreadable, or a capture cut off before it patched the header)."""
    try:
        with wave.open(path, "rb") as wf:
            return wf.getnframes()
    except Exception:  # noqa: BLE001
        return 0


def human_size(n):
    for unit in ("B", "K", "M"):
        if n < 1024 or unit == "M":
            return ("%d%s" % (int(n), unit)) if unit == "B" else ("%.1f%s" % (n, unit))
        n /= 1024.0
    return "%.1fM" % n


def _write_tone(path, secs, freq=440.0):
    """Write a mono tone WAV (fake mode only)."""
    secs = max(0.2, min(FAKE_MAX_SECS, secs))
    n = int(RATE * secs)
    env = lambda i: min(1.0, i / 2400.0, (n - i) / 2400.0)
    a = array.array("h", (int(9000 * env(i) * math.sin(2 * math.pi * freq * i / RATE))
                          for i in range(n)))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPWIDTH)
        wf.setframerate(RATE)
        wf.writeframes(a.tobytes())


def _pcm_rms(data, width=SAMPWIDTH):
    """0..1 RMS of little-endian PCM (2- or 3-byte samples) on the VU scale.
    24-bit samples are read by their top two bytes, which is all a bar needs."""
    if width == 3:
        n = len(data) // 3 * 3
        hi = bytearray(n // 3 * 2)
        hi[0::2], hi[1::2] = data[1:n:3], data[2:n:3]
        data, width = bytes(hi), 2
    a = array.array("h")
    a.frombytes(data[: len(data) // width * width])
    if not a:
        return 0.0
    rms = (sum(v * v for v in a) / len(a)) ** 0.5
    return max(0.0, min(1.0, rms / 9000.0))


def _file_level(path, width=SAMPWIDTH):
    """Input level 0..1: RMS of the last 8 KB of the WAV being written. Works
    while the header is still a placeholder."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            sz = f.tell()
            n = min(8192, sz)
            if n < 128:
                return 0.0
            start = sz - n
            start -= (start - 44) % width if start > 44 else 0   # land on a sample boundary
            f.seek(start)
            data = f.read(n)
    except OSError:
        return 0.0
    return _pcm_rms(data, width)


# ---------------------------------------------------------------- recordings
def ensure_samples():
    """In fake mode, put two sample clips in an empty data/ so the list and
    playback screens have something to show."""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        if any(f.endswith(".wav") for f in os.listdir(DATA_DIR)):
            return
    except OSError:
        return
    base = time.time() - 3600
    _write_tone(os.path.join(DATA_DIR, time.strftime(PREFIX + "%Y%m%d-%H%M%S",
                time.localtime(base)) + ".wav"), 3.0, 330)
    _write_tone(os.path.join(DATA_DIR, time.strftime(PREFIX + "%Y%m%d-%H%M%S",
                time.localtime(base + 90)) + ".wav"), 6.0, 523)


def recordings():
    """Every saved clip, newest first: dicts of name/path/dur/size."""
    try:
        files = [f for f in os.listdir(DATA_DIR) if f.endswith(".wav")]
    except OSError:
        return []
    out = []
    for f in files:
        path = os.path.join(DATA_DIR, f)
        try:
            size = os.path.getsize(path)
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        out.append({"name": f[:-4], "path": path, "dur": wav_duration(path),
                    "size": size, "mtime": mtime})
    out.sort(key=lambda r: r["mtime"], reverse=True)
    return out


def delete(path):
    try:
        os.remove(path)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- recorder
class Recorder:
    """Start and stop microphone capture to a timestamped WAV. Uses fake audio
    in fake mode, so it works without hardware."""

    def __init__(self):
        self.fake = _fake()
        self.proc = None
        self.path = None
        self._t0 = None
        self.error = None
        self.source = None             # a list_sources() dict, None = default input
        self.channels = CHANNELS       # 1 or 2
        self.bits = 16                 # 16 or 24

    def set_source(self, src):
        """Pick an input (None = default); drops stereo/24-bit it can't do."""
        self.source = src
        if not can_stereo(src):
            self.channels = 1
        if not can_deep(src):
            self.bits = 16

    def describe_input(self):
        """'' for the default take, else e.g. 'usb audio · stereo · 24-bit'."""
        parts = [self.source["name"]] if self.source else []
        if self.channels == 2:
            parts.append("stereo")
        if self.bits == 24:
            parts.append("24-bit")
        return " · ".join(parts)

    @property
    def recording(self):
        return self._t0 is not None

    @property
    def elapsed(self):
        return (time.time() - self._t0) if self._t0 is not None else 0.0

    def check(self):
        """Call every frame while recording: if the capture tool exited on its
        own (no mic, PipeWire gone), end the take and return the error text
        (also in .error). None while all is well."""
        if self._t0 is None or self.fake or self.proc is None:
            return None
        rc = self.proc.poll()
        if rc is None:
            return None
        path = self.path
        self.proc, self.path, self._t0 = None, None, None
        kept = path and os.path.exists(path) and wav_frames(path) > 0
        self.error = "capture stopped (exit %s)%s" % (
            rc, ": kept " + os.path.basename(path) if kept else "")
        if path and not kept:
            delete(path)
        return self.error

    def start(self):
        """Begin recording to a fresh data/rec-<timestamp>.wav. Returns True on
        success; sets .error and stays idle on failure."""
        if self.recording:
            return True
        self.error = None
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
        except OSError as e:
            self.error = "cannot create data dir: %s" % e
            return False
        self.path = _stamp_path()
        if self.fake:
            self._t0 = time.time()
            return True
        cmd = _record_cmd(self.path, self.source, self.channels, self.bits)
        if cmd is None:
            self.error = "no pw-record or arecord on this device"
            self.path = None
            return False
        try:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
        except OSError as e:
            self.error = "%s: %s" % (type(e).__name__, e)
            self.path = None
            return False
        self._t0 = time.time()
        return True

    def stop(self):
        """Finish recording and return the saved path, or None (with .error
        set when the capture failed). The capture tool gets SIGTERM first so
        it can finalise the WAV header; the clip only counts as saved when
        the WAV reads back with audio frames in it."""
        if not self.recording:
            return None
        secs = self.elapsed
        path = self.path
        self._t0 = None
        if self.fake:
            try:                                   # tone as long as the "recording"
                _write_tone(path, secs, freq=392.0)
            except Exception:  # noqa: BLE001
                path = None
            self.path = None
            return path
        killed = False
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                killed = True
                try:
                    self.proc.kill()
                    self.proc.wait(timeout=2)      # reap it
                except Exception:  # noqa: BLE001
                    pass
            self.proc = None
        self.path = None
        if path and os.path.exists(path) and wav_frames(path) > 0:
            return path
        if path and os.path.exists(path) and os.path.getsize(path) > 44:
            # audio on the card but no finalised header: keep it, say so
            self.error = "capture %s: header not finalised, kept %s" % (
                "killed" if killed else "failed", os.path.basename(path))
            return None
        if path:
            delete(path)
        self.error = "no audio captured"
        return None

    def level(self):
        """Current input level, 0..1, for a VU bar."""
        if not self.recording:
            return 0.0
        if self.fake:                              # synthetic level
            t = self.elapsed
            return 0.25 + 0.35 * (0.5 + 0.5 * math.sin(t * 5.0)) \
                + 0.15 * (0.5 + 0.5 * math.sin(t * 17.0))
        return _file_level(self.path, FORMATS[self.bits][2])

    def cancel(self):
        """Stop and discard the in-progress clip (used on quit)."""
        path = self.stop()
        if path:
            delete(path)


# ---------------------------------------------------------------- radio source
def _pcm_level(data):
    """0..1 RMS of a chunk of s16 mono bytes, on the VU bar's scale."""
    return _pcm_rms(data, SAMPWIDTH)


class Radio:
    """The RTL-SDR as a source: listen through rtlsdr.Player, record what plays.

    open() claims the dongle and starts playing; close() stops it and gives the
    dongle back. start()/stop()/level()/cancel() mirror Recorder, so the record
    screen drives either one. The Player's tap runs on its relay thread and only
    appends to a queue; a writer thread here puts the bytes on the card.

    Fake mode: the Player makes no audio, so a feeder thread pushes a wobbling
    tone through the same tap -> queue -> WAV path.

    UNTESTED ON HARDWARE: the real tap path (rtl_fm audio levels, a take while
    the speaker plays) has only run against the fake feeder."""

    def __init__(self):
        self.fake = _fake() or bool(rtlsdr and rtlsdr.FAKE)
        self.on = False                # radio is the selected source and playing
        self.error = None
        self.player = None
        self.path = None
        self._t0 = None
        self._q = collections.deque()
        self._last = b""               # newest chunk, for the level bar
        self._last_at = 0.0
        self._writer = None
        self._wf = None
        self._taking = False
        self._werr = None              # the writer thread's failure, if any

    # -- availability / ownership
    def hint(self):
        """'' if the dongle can be used right now, else a short reason."""
        if rtlsdr is None:
            return "no sdr support installed"
        st = rtlsdr.status()
        return "" if st["usable"] else (st["hint"] or "dongle unavailable").lower()

    def open(self):
        """Take the dongle and start listening. False (and .error) if not."""
        if self.on:
            return True
        self.error = self.hint() or None
        if self.error:
            return False
        who = rtlsdr.claim("recorder")
        if who:
            self.error = "dongle busy: %s is using it" % who
            return False
        if self.player is None:
            self.player = rtlsdr.Player()
        self.player.tap = self._tap
        self.on = True
        self._last, self._last_at = b"", time.time()
        self.player.play()
        if self.fake:
            threading.Thread(target=self._fake_feed, daemon=True).start()
        return True

    def close(self):
        """Stop listening (discarding a take in progress) and free the dongle."""
        self.cancel()
        self.on = False
        if self.player is not None:
            self.player.stop()
        if rtlsdr is not None:
            rtlsdr.kill_all()
            rtlsdr.release()

    # -- what is tuned
    @property
    def rate(self):
        """Sample rate of the audio the tap delivers for the current band."""
        return rtlsdr.fm_cmd(self.player.band, self.player.freq)[1]

    def describe(self):
        b = self.player.band
        return "%s · %s %s" % (b["label"], self.player.label(), b["unit"])

    def silent(self):
        """True if the radio should be playing but no audio has arrived for a
        while (rtl_fm died: unplugged, wrong driver...)."""
        return self.on and not self.fake and time.time() - self._last_at > 3.0

    # -- audio in
    def _tap(self, data):              # relay thread: quick, never raises
        self._last, self._last_at = data, time.time()
        if self._taking:
            if len(self._q) >= RADIO_MAX_CHUNKS:   # the card can't keep up: stop the take
                self._taking = False
                self._werr = self._werr or "card too slow, take stopped"
                return
            self._q.append(data)

    def _fake_feed(self):
        rate, n = 0, 0
        while self.on:
            if rate != self.rate:
                rate, n = self.rate, 0
            m = rate // 10
            self._tap(array.array("h", (
                int(5000 * (0.6 + 0.4 * math.sin(i / rate * 9.0)) * math.sin(2 * math.pi * 440 * i / rate))
                for i in range(n, n + m))).tobytes())
            n += m
            time.sleep(0.1)

    def _write(self, wf):
        """Writer thread: drain the queue to the WAV, then close (finalise) it
        itself, so the file is never closed under a pending write. A write
        error stops the take and is reported by check()/stop()."""
        try:
            while self._taking or self._q:
                while self._q:
                    wf.writeframesraw(self._q.popleft())
                time.sleep(0.2)
        except Exception as e:  # noqa: BLE001 - full card, card gone
            self._werr = "write failed: %s" % e
            self._taking = False
            self._q.clear()
        finally:
            try:
                wf.close()                     # patches the WAV header lengths
            except Exception as e:  # noqa: BLE001
                self._werr = self._werr or "finalise failed: %s" % e

    # -- the Recorder surface
    @property
    def recording(self):
        return self._t0 is not None

    @property
    def elapsed(self):
        return (time.time() - self._t0) if self._t0 is not None else 0.0

    def start(self):
        if self.recording:
            return True
        self.error = None
        if not self.on:
            self.error = "radio is off"
            return False
        p = self.player
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            self.path = _stamp_path(tag="-%s-%g" % (p.band["key"], p.freq))
            wf = wave.open(self.path, "wb")
            wf.setnchannels(CHANNELS)
            wf.setsampwidth(SAMPWIDTH)
            wf.setframerate(self.rate)         # the radio's rate, no resampling
        except (OSError, wave.Error) as e:
            self.error = "cannot write: %s" % e
            self.path = None
            return False
        self._wf = wf
        self._q.clear()
        self._werr = None
        self._taking = True
        self._writer = threading.Thread(target=self._write, args=(wf,), daemon=True)
        self._writer.start()
        self._t0 = time.time()
        return True

    def check(self):
        """Call every frame while recording: if the writer failed, end the
        take and return the error text (also in .error). None while fine."""
        if self._t0 is None or not self._werr:
            return None
        self.stop()
        return self.error

    def stop(self):
        """Finish the take; returns the saved path, or None (with .error set)
        if no audio came or the write failed. The writer finalises the file."""
        if not self.recording:
            return None
        path, self.path, self._t0 = self.path, None, None
        self._taking = False
        self._writer.join(timeout=10)
        if self._writer.is_alive():            # card stalled: the writer still owns the file
            self.error = "still saving %s (card slow)" % os.path.basename(path or "")
            return None
        self._wf = None
        if self._werr:
            kept = path and os.path.exists(path) and wav_frames(path) > 0
            self.error = "%s%s" % (self._werr, ", incomplete: kept " + os.path.basename(path)
                                   if kept else "")
            if path and not kept:
                delete(path)
            return None
        if path and os.path.exists(path) and wav_frames(path) > 0:
            return path
        if path:
            delete(path)
        self.error = "no audio came"
        return None

    def level(self):
        if not self.on or time.time() - self._last_at > 0.5:
            return 0.0
        return _pcm_level(self._last[-4096:])

    def cancel(self):
        path = self.stop()
        if path:
            delete(path)


# ---------------------------------------------------------------- playback
def play(path):
    """Start playing `path` without blocking. Returns the Popen, or None in fake
    mode or without a player; the caller then times playback by clip length."""
    if _fake():
        return None
    cmd = _play_cmd(path)
    if cmd is None:
        return None
    try:
        return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None


def stop_play(proc):
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=2)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- selftest
_FIX_PACTL = (
    "55\talsa_output.platform-es8389.stereo-fallback.monitor\tPipeWire\ts16le 2ch 48000Hz\tIDLE\n"
    "56\talsa_input.platform-es8389.mono-fallback\tPipeWire\ts16le 1ch 48000Hz\tSUSPENDED\n"
    "71\talsa_input.usb-Focusrite_Scarlett_Solo_USB-00.analog-stereo\tPipeWire\ts32le 2ch 48000Hz\tRUNNING\n")
_FIX_WPCTL = (
    "PipeWire 'pipewire-0' [1.4.2, pi@cp0, cookie:1]\n"
    " └─ Clients:\n"
    "        33. WirePlumber                         [1.4.2, pi@cp0, pid:612]\n"
    "\n"
    "Audio\n"
    " ├─ Devices:\n"
    " │      42. ES8389-Audio                        [alsa]\n"
    " │  \n"
    " ├─ Sinks:\n"
    " │  *   49. ES8389-Audio Stereo                 [vol: 0.40]\n"
    " │  \n"
    " ├─ Sources:\n"
    " │  *   50. ES8389-Audio Mono                   [vol: 1.00]\n"
    " │      61. Scarlett Solo USB Analog Stereo     [vol: 1.00]\n"
    " │  \n"
    " ├─ Filters:\n"
    " └─ Streams:\n"
    "\n"
    "Video\n"
    " ├─ Sources:\n"
    " │      70. uvc camera                          [V4L2]\n")
_FIX_ARECORD = (
    "**** List of CAPTURE Hardware Devices ****\n"
    "card 0: ES8389 [ES8389-Audio], device 0: simple-card es8389-hifi-0 [es8389-hifi-0]\n"
    "  Subdevices: 1/1\n"
    "  Subdevice #0: subdevice #0\n"
    "card 2: USB [Scarlett Solo USB], device 0: USB Audio [USB Audio]\n"
    "  Subdevices: 1/1\n")


def selftest():
    """Source-list parsing on fixture strings, the record command, the level
    maths. No hardware: python3 recorder.py selftest"""
    src = parse_pactl_sources(_FIX_PACTL)
    assert [x["id"] for x in src] == [
        "alsa_input.platform-es8389.mono-fallback",
        "alsa_input.usb-Focusrite_Scarlett_Solo_USB-00.analog-stereo"], src
    assert src[0]["ch"] == 1 and src[0]["deep"] is False, src[0]
    assert src[0]["name"] == "platform-es8389.mono-fallback", src[0]
    assert src[1]["ch"] == 2 and src[1]["deep"] is True, src[1]
    assert not can_stereo(src[0]) and not can_deep(src[0]) and can_stereo(src[1]) and can_deep(src[1])
    src = parse_wpctl_sources(_FIX_WPCTL)
    assert [(x["id"], x["name"], x["ch"]) for x in src] == [
        ("50", "ES8389-Audio Mono", 1), ("61", "Scarlett Solo USB Analog Stereo", 2)], src
    src = parse_arecord_list(_FIX_ARECORD)
    assert [(x["id"], x["name"], x["kind"]) for x in src] == [
        ("plughw:CARD=ES8389,DEV=0", "ES8389-Audio", "alsa"),
        ("plughw:CARD=USB,DEV=0", "Scarlett Solo USB", "alsa")], src
    assert parse_pactl_sources("") == parse_wpctl_sources("") == parse_arecord_list("") == []
    if shutil.which("pw-record"):                  # the default take: the exact old command
        assert _record_cmd("x.wav") == ["pw-record", "--rate", "48000", "--channels", "1",
                                        "--format", "s16", "x.wav"], _record_cmd("x.wav")
        cmd = _record_cmd("x.wav", FAKE_SOURCES[1], 2, 24)
        assert cmd[-3:] == ["--target", FAKE_SOURCES[1]["id"], "x.wav"] and "s24" in cmd, cmd
    elif shutil.which("arecord"):
        assert _record_cmd("x.wav") == ["arecord", "-q", "-f", "S16_LE", "-r", "48000",
                                        "-c", "1", "x.wav"], _record_cmd("x.wav")
    r = Recorder()
    assert r.describe_input() == ""
    r.set_source(FAKE_SOURCES[1])
    r.channels, r.bits = 2, 24
    assert r.describe_input() == "usb audio (sample) · stereo · 24-bit", r.describe_input()
    r.set_source(FAKE_SOURCES[0])
    assert (r.channels, r.bits) == (1, 16), "a mono 16-bit source drops the options"
    loud = array.array("h", [9000, -9000] * 64).tobytes()
    s24 = b"".join(b"\x00" + v.to_bytes(2, "little", signed=True) for v in (9000, -9000) * 64)
    assert abs(_pcm_rms(loud, 2) - 1.0) < 1e-6 and abs(_pcm_rms(s24, 3) - 1.0) < 1e-6
    print("recorder selftest OK")


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["selftest"]:
        selftest()
    else:
        print("usage: recorder.py selftest")
        sys.exit(2)
