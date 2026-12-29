#!/usr/bin/env python3
"""scanner.py -- the radio's scan-and-stop scanner for narrow two-way bands
(public safety VHF / UHF / 800 / low band, airband, 2m, 70cm). No UI of its
own: sdr/main.py's radio draws it and routes its keys here.

What it does, anywhere in the world, with no frequency list:

  find   hop the whole band for a while and keep, per 1.9 kHz bin, the
         loudest level seen and how often it was busy. Peaks that stand out
         are the band's channels; peaks on the device's own interference comb
         (rtlsdr.split_comb) are not. A channel busy nearly all the time is a
         control/data channel or a carrier, never a conversation.
  scan   hop only the windows that hold channels; stop on one that is
         transmitting, play it, go on after HANG_S of quiet. Every round also
         looks at one more piece of the band, so new channels keep turning up.
  tell   while stopped: analog (played), digital (P25 / DMR / ...: named
         by dsd-fme when it is installed, which also says encrypted or plays
         clear voice), data / control (skipped), or a bare carrier.

One process holds the dongle the whole time: rtl_tcp, streaming I/Q at FS.
Retuning is a 5-byte command on its socket, so hopping never reopens the
dongle (rapid reopening is what wedged the V4L twice, see rtlsdr.py). After a
retune the bytes already queued are old, so the bytes waiting in the socket
plus SETTLE_BYTES are thrown away before measuring.

    I/Q 1.92 Msps -> psd (squelch, discovery)
                  -> mix to the channel -> /8 boxcar 240 k
                  -> 80-tap channel filter /5 48 k -> fm discriminator
                       -> s16 48 kHz -> dsd-fme -i - -o - -fa   (digital)
                       -> 300-3400 Hz /3 16 kHz -> audio out     (analog)

dsd-fme's stderr lines this reads are from its source (lwvmobile/dsd-fme,
2026-12): "Sync: +P25p1 ...", "Sync: +DMR ...", "Sync: NXDN48 ..."
(printFrameSync), " ENC" after a P25 "LDU2 ALG ID: 0x84 ..." / "HDU ALG ID",
"ALG ID: 0x80" = clear P25, "Encrypted" in DMR / NXDN lines. Its audio out
(-o -) is decoded voice only: it mutes encrypted calls itself.

Measured on the device, 2026-12-22 (kit dipole, no speaker:
audio went to files and was judged by numbers only):
  * retune: the first 64 ms block after a tune command is the old frequency,
    the second is mixed, the third is clean -> SETTLE_BYTES = 2 blocks.
  * CPU: ~40 % of one core while stopped (demod + squelch spectrum), dsd-fme
    another ~23 % (8.3 s of P25 in 1.9 s); finding/scanning less.
  * dsd-fme on sigidwiki P25 recordings (demodulated here from their I/Q):
    voice -> 30 P25 syncs, "ALG ID: 0x80" (clear), 4.3 s of decoded audio;
    control channel -> 725 TSBK lines, no audio.
  * 800 MHz (the county P25 system), 110 s of scanning: 21 channels; 3
    control channels told apart (1 P25, 2 DMR), P25 calls named on 10
    channels: 6 encrypted (silent, moved on in 1.2 s), 3 clear, 1 unsure.
    Two clear ones gave 24 s of decoded voice, speech-like (2-8 Hz syllable
    rhythm 0.63, most energy below 1 kHz). One encrypted call let 0.16 s of
    garble out before its ALG ID: decoded voice now waits for "clear"
    (not re-run on the radio since).
  * VHF 150-174, 130 s: 8 channels (23 comb peaks dropped). NOAA 162.500
    told "always on"; the rest were short tone/noise bursts, no speech.
  * UHF 450-470, 110 s: 26 channels, mostly always-on links; no speech.
  * low band 37-46, 95 s + 50 s each on CHP's 42.560 / 42.720: impulse
    noise only (now "noise / too weak"); the kit dipole is ~5x too short.

    python3 scanner.py find psvhf 60          # JSON channel list (real dongle)
    python3 scanner.py scan psvhf 120 DIR 40  # look 40 s, scan; each stop's audio to DIR/*.raw
"""
import collections
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

import numpy as np

_SDK = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "..", "sdk", "python"))
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.append(_SDK)

import rtlsdr  # noqa: E402

FS = 1_920_000                  # rtl_tcp sample rate: /8 = 240 k, /40 = 48 k, /120 = 16 k
BLOCK = 122_880                 # samples per read (64 ms); a multiple of 120
NFFT = 1024                     # psd: 1875 Hz bins
STEP = FS / NFFT
USABLE = 0.8 * FS               # Hz of each window trusted (the edges roll off)
DC_GUARD = 12e3                 # Hz either side of the tuned centre left out
SETTLE_BYTES = 2 * 2 * BLOCK    # thrown away after each retune (~128 ms), plus the backlog
OPEN_DB = 10.0                  # dB over the window's floor that stops the scan
CLOSE_DB = 6.0                  # ... and that keeps it stopped (hysteresis)
HANG_S = 2.5                    # quiet this long before moving on
FIND_S = 40                     # first look over the band before going idle
FAKE_FIND_S = 3
CONST_DUTY = 0.9                # busy this often = control / data / carrier
CONST_LOOKS = 6                 # ... once looked at this many times
COMB_TOL = 0.0125               # MHz either side of a comb tooth that is the comb
SYNCS = 3                       # dsd-fme frame syncs of one kind before we believe it
UNKNOWN_LEAVE_S = 4.0           # digital that dsd-fme can't name: nothing to play, move on
ALWAYS_ON_S = 30.0              # on the air this long without a break: a broadcast or a
                                # carrier (NOAA weather did it), never scanned again
LONG_STOP_S = 60.0              # a stop this long moves on anyway; if the channel was up
                                # 80 % of it, it is always on too (a flickering UHF link did it)
ENC_LEAVE_S = 1.2               # how long an encrypted call stays on screen
AUDIO_RATE = 16000              # what out() gets: s16 mono

DSD = "dsd-fme"
STATE_NAMES, STATE_SKIP = "scan_names", "scan_skip"

PROTOS = (("P25p1", "p25"), ("P25p2", "p25 ph2"), ("NXDN", "nxdn"), ("IDAS", "nxdn"),
          ("dPMR", "dpmr"), ("DMR", "dmr"), ("DSTAR", "d-star"), ("YSF", "ysf"),
          ("X2-TDMA", "x2-tdma"), ("EDACS", "edacs"), ("PV", "provoice"), ("M17", "m17"))
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _key(mhz):
    return "%.4f" % mhz


def _tool(name):
    return shutil.which(name) or next(
        (p for p in ("/usr/local/bin/" + name, "/usr/bin/" + name) if os.path.exists(p)), None)


def raster(b):
    """Channel grid (MHz) found channels snap to."""
    return b.get("raster") or b["fine"]


def peaks(dbs, lo, step, grid, min_above, sep):
    """rtlsdr.find_peaks for long arrays (a whole band in 1.9 kHz bins is
    ~13000 of them; its per-bin Python loop cost ~20 ms a call here). Same
    rules: a local maximum min_above dB over the median, its frequency the
    power-weighted centre of the bins around it, snapped to grid, at least
    sep MHz from a stronger one. [(mhz, dB above)] strongest first."""
    dbs = np.asarray(dbs, np.float32)
    if len(dbs) < 3:
        return []
    floor = float(np.median(dbs))
    mid = dbs[1:-1]
    idx = np.nonzero((mid >= floor + min_above) & (mid > dbs[:-2]) & (mid >= dbs[2:]))[0] + 1
    idx = idx[np.argsort(-dbs[idx])][:300]
    out = []
    for i in idx:
        a, z = max(0, i - 2), min(len(dbs), i + 3)
        w = 10 ** ((dbs[a:z] - floor) / 10.0)
        f = lo + float((np.arange(a, z) * w).sum() / w.sum()) * step
        f = round(round(f / grid) * grid, 4)
        if all(abs(f - g) >= sep for g, _ in out):
            out.append((f, round(float(dbs[i]) - floor, 1)))
    return out


def list_text(ch):
    """Shorter kind_text for the channel list: 'p25 enc', 'analog', 'data'."""
    k = ch.get("kind")
    if k == "digital":
        return " ".join(x for x in (ch.get("proto") or "digital",
                                    {True: "enc", False: "clear"}.get(ch.get("enc"), "")) if x)
    return {"data": "data", "carrier": "carrier"}.get(k, k or "")


def kind_text(ch):
    """'analog', 'digital · p25 · encrypted', 'data / control', ... for one channel."""
    if ch is None or not ch.get("kind"):
        return ""
    k = ch["kind"]
    if k == "digital":
        bits = ["digital"]
        if ch.get("proto"):
            bits.append(ch["proto"])
        if ch.get("enc") is True:
            bits.append("encrypted")
        elif ch.get("enc") is False:
            bits.append("clear")
        return " · ".join(bits)
    if k == "analog" and ch.get("const"):
        return "analog · always on"
    return {"data": "data / control", "carrier": "carrier only", "noise": "noise / too weak"}.get(k, k)


# ---------------------------------------------------------------- dsp
class Decim:
    """FIR + keep every D-th sample, block by block with state. Polyphase:
    the input is viewed as rows of D, so the work is P = taps/D small matrix
    products instead of a full-rate filter (which the A53 can't afford at
    1.92 Msps). Block lengths must be multiples of D."""

    def __init__(self, taps, d):
        taps = np.asarray(taps, np.float32)
        assert len(taps) % d == 0
        self.d, self.p = d, len(taps) // d
        self.h = [taps[k * d:(k + 1) * d].copy() for k in range(self.p)]
        self.carry = None

    def __call__(self, x):
        rows = x.reshape(-1, self.d)
        if self.carry is None:
            self.carry = np.zeros((self.p - 1, self.d), x.dtype)
        r = np.concatenate([self.carry, rows]) if self.p > 1 else rows
        n = len(r) - self.p + 1
        y = r[0:n] @ self.h[0]
        for k in range(1, self.p):
            y += r[k:k + n] @ self.h[k]
        self.carry = r[n:].copy() if self.p > 1 else None
        return y


def _lowpass(n, cutoff, fs):
    """Windowed-sinc low-pass taps (numpy only)."""
    t = np.arange(n) - (n - 1) / 2.0
    h = np.sinc(2 * cutoff / fs * t) * np.hamming(n)
    return h / h.sum()


def _bandpass(n, lo, hi, fs):
    return _lowpass(n, hi, fs) - _lowpass(n, lo, fs)


class Demod:
    """One channel out of the 1.92 Msps stream: discriminator audio at 48 kHz
    for dsd-fme, and listenable 16 kHz audio (fm or am).

    Costs per 64 ms block, measured on the device: mix 1.6 ms, /8 boxcar
    2.7, 80-tap /5 channel filter 6.6, discriminator 0.6, voice band /3 2.3
    (plus 4.5 to unpack the bytes). An 80-tap first stage at full rate cost
    12 ms on its own, so the first step is a plain boxcar (what rtl_fm's own
    decimator is); anything aliasing through it is 240 kHz off the channel
    and down ~30 dB."""

    def __init__(self, offset_hz, am=False, cutoff=7500.0):
        self.am = am
        n = np.arange(BLOCK)
        self.ph = np.exp(-2j * np.pi * offset_hz / FS * n).astype(np.complex64)
        self.rot = np.exp(-2j * np.pi * offset_hz / FS * BLOCK)
        self.cur = 1.0 + 0j
        self.box = np.full(8, 1 / 8.0, np.complex64)                 # -> 240 k
        self.d2 = Decim(_lowpass(80, cutoff, 240e3), 5)             # -> 48 k channel
        self.d3 = Decim(_bandpass(96, 300.0, 3400.0, 48e3), 3)     # -> 16 k voice
        self.prev = np.complex64(0)
        self.dc = None

    def __call__(self, x):
        """x: complex64 block -> (disc48 float32 radians/sample, audio16 bytes)."""
        y = x * (self.ph * np.complex64(self.cur))
        self.cur *= self.rot
        self.cur /= abs(self.cur)
        y = self.d2(y.reshape(-1, 8) @ self.box)
        z = np.concatenate([[self.prev], y])
        self.prev = y[-1]
        disc = np.angle(z[1:] * np.conj(z[:-1])).astype(np.float32)
        if self.am:
            env = np.abs(y)
            m = float(env.mean()) or 1e-9
            self.dc = m if self.dc is None else 0.9 * self.dc + 0.1 * m
            src = (env - self.dc) / self.dc * 0.6
        else:
            src = disc * 3.0                       # radians per 16 k sample, as rtl_fm -s 16000
        a = self.d3(src.astype(np.float32))
        pcm = np.clip(a * (16384.0 / np.pi), -32767, 32767).astype("<i2").tobytes()
        return disc, pcm


def disc_s16(disc):
    """Discriminator radians -> s16 the way rtl_fm -M fm scales it (pi = 16384),
    which is what dsd-fme expects on stdin."""
    return np.clip(disc * (16384.0 / np.pi), -32767, 32767).astype("<i2").tobytes()


def psd_db(x):
    """Averaged power spectrum of one block, dB per bin, centre bin at NFFT/2."""
    seg = x[:(len(x) // NFFT) * NFFT].reshape(-1, NFFT) * _WIN
    p = (np.abs(np.fft.fft(seg, axis=1)) ** 2).mean(axis=0)
    return 10 * np.log10(np.fft.fftshift(p) + 1e-20)


_WIN = np.hanning(NFFT).astype(np.float32)
_HANN = np.hanning(1024).astype(np.float32)


class Voice:
    """Analog voice, digital or bare carrier, from discriminator audio alone
    (no decoder). Per 21 ms frame at 48 kHz: energy at 300-1000 Hz (A) and
    1000-2600 Hz (B). Speech comes in syllables and pauses (the frame energy
    swings a lot) and leans low; 4-level digital (P25 C4FM, DMR, NXDN) is a
    steady wall of symbols, flat to ~2.4 kHz; a dead carrier hardly moves the
    discriminator at all. Thresholds: see verdict()."""

    def __init__(self):
        self.a, self.b, self.tot = [], [], []

    def feed(self, disc):
        n = len(disc) // 1024
        if not n:
            return
        f = np.abs(np.fft.rfft(disc[:n * 1024].reshape(n, 1024) * _HANN, axis=1)) ** 2
        hz = 48000.0 / 1024
        a = f[:, int(300 / hz):int(1000 / hz)].sum(axis=1)
        b = f[:, int(1000 / hz):int(2600 / hz)].sum(axis=1)
        self.a += list(a)
        self.b += list(b)
        self.tot += list((disc[:n * 1024].reshape(n, 1024) ** 2).mean(axis=1))

    def frames(self):
        return len(self.a)

    def features(self):
        a, b = np.array(self.a), np.array(self.b)
        e = a + b
        return {"rms": float(np.sqrt(np.mean(self.tot))) if self.tot else 0.0,
                "cv": float(e.std() / (e.mean() + 1e-12)),
                "tilt": float(b.sum() / (a.sum() + 1e-12))}

    def verdict(self):
        """'analog' | 'digital' | 'carrier' | 'noise' | None (not enough heard yet).
        'analog' is anything an FM radio would play: speech, but also tone
        bursts (a railroad channel here sends short ones). The screen does
        not call it speech: this can't tell the two apart reliably."""
        if len(self.a) < 25:                 # ~0.5 s of signal
            return None
        f = self.features()
        if f["rms"] < CARRIER_RMS:
            return "carrier"
        if f["rms"] > NOISE_RMS:
            return "noise"
        if f["cv"] < DIGITAL_CV and f["tilt"] > DIGITAL_TILT:
            return "digital"
        return "analog"


# Voice.verdict thresholds; see the notes in the module docstring of where
# they were measured.
CARRIER_RMS = 0.03              # radians/sample at 48 k: < ~230 Hz of deviation
NOISE_RMS = 0.6                 # no FM quieting: noise, or too weak to hear (low band bursts
                                # indoors read 0.9; P25 0.29-0.33, analog 0.15-0.37)
DIGITAL_CV = 0.6
DIGITAL_TILT = 1.5


# ---------------------------------------------------------------- dsd-fme
def dsd_event(line):
    """One dsd-fme stderr line -> dict of what it says ({} if nothing):
    proto ('p25', 'dmr', ...), enc (True/False), data (True: control/data
    frames). Strings from the dsd-fme source, see the module docstring."""
    s = _ANSI.sub("", line)
    out = {}
    m = re.search(r"Sync: *[+-]?(\S+)", s)
    if m:
        tag = m.group(1)
        for k, name in PROTOS:
            if tag.startswith(k):
                out["proto"] = name
                break
    if re.search(r"\bENC\b|Encrypted|Encryption", s) and not re.search(r"No Enc", s):
        out["enc"] = True
    elif re.search(r"ALG ID: 0x80\b", s):
        out["enc"] = False
    if re.search(r"\bTSBK\b|\bMBT\b|\bCSBK\b|\bPDU\b|Control Channel", s) and "VOICE" not in s.upper():
        out["data"] = True
    return out


class Dsd:
    """A dsd-fme reading 48 kHz discriminator audio on stdin. Never touches
    the dongle (built without its rtl input). events: deque of (time, dict);
    audio(bytes) gets its decoded voice, already 16 kHz mono."""

    def __init__(self, audio=None):
        self.audio = audio
        self.events = collections.deque(maxlen=200)
        self.proc = None
        self.voice_at = 0.0             # last time it put out decoded voice

    def start(self):
        exe = _tool(DSD)
        if not exe:
            return False
        try:
            self.proc = rtlsdr.spawn([exe, "-i", "-", "-o", "-", "-fa"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            os.set_blocking(self.proc.stdin.fileno(), False)
            threading.Thread(target=self._err, args=(self.proc,), daemon=True).start()
            threading.Thread(target=self._out, args=(self.proc,), daemon=True).start()
            return True
        except Exception:  # noqa: BLE001
            self.proc = None
            return False

    def feed(self, b):
        if self.proc is None:
            return
        try:
            self.proc.stdin.write(b)
        except (BlockingIOError, BrokenPipeError, OSError, ValueError):
            pass                        # behind or gone: drop, never block the radio

    def _err(self, p):
        for raw in iter(p.stderr.readline, b""):
            ev = dsd_event(raw.decode("utf-8", "replace"))
            if ev:
                self.events.append((time.time(), ev))

    def _out(self, p):
        """-fa output: s16 stereo (two DMR slots) at 8 kHz, checked on the
        device with a P25 sample: 8 kHz frames, left == right. Mixed to
        mono, doubled to 16 kHz."""
        fd = p.stdout.fileno()
        while True:
            try:
                b = os.read(fd, 4096)
            except OSError:
                return
            if not b:
                return
            b = b[:len(b) // 4 * 4]
            s = np.frombuffer(b, "<i2").astype(np.int32).reshape(-1, 2)
            # P25 puts the same voice on both; DMR one slot on each
            mono = np.where(s[:, 0] == s[:, 1], s[:, 0], s[:, 0] + s[:, 1])
            mono = np.clip(mono, -32767, 32767).astype("<i2")
            if np.abs(mono).max(initial=0) > 64:
                self.voice_at = time.time()
                if self.audio:
                    self.audio(np.repeat(mono, 2).tobytes())

    def since(self, t):
        """[(time, event)] newer than t."""
        return [(ts, e) for ts, e in list(self.events) if ts > t]

    def stop(self):
        if self.proc is not None:
            try:
                self.proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass
            rtlsdr.kill(self.proc)
            self.proc = None


# ---------------------------------------------------------------- speaker
class Speaker:
    """The radio's usual audio path, fed from here instead of rtl_fm: a pipe
    -> rtlsdr.relay (half a second of cushion) -> rtlsdr.sink_cmd (pw-cat).
    write() never blocks: if the sink falls behind, audio is dropped, the
    radio keeps going."""

    def __init__(self, rate=AUDIO_RATE):
        self.rate = rate
        self.proc = None
        self.w = None

    def start(self):
        r, w = os.pipe()
        try:
            self.proc = rtlsdr.spawn(rtlsdr.sink_cmd(self.rate), stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:  # noqa: BLE001
            os.close(r)
            os.close(w)
            return False
        os.set_blocking(w, False)
        self.w = w
        threading.Thread(target=rtlsdr.relay, args=(os.fdopen(r, "rb"), self.proc.stdin, self.rate),
                         daemon=True).start()
        return True

    def write(self, b):
        if self.w is None:
            return
        try:
            os.write(self.w, b)
        except (BlockingIOError, OSError):
            pass

    def stop(self):
        if self.w is not None:
            try:
                os.close(self.w)                 # relay sees the end and closes the sink's stdin
            except OSError:
                pass
            self.w = None
        rtlsdr.kill(self.proc)
        self.proc = None


# ---------------------------------------------------------------- rtl_tcp
def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class IQ:
    """rtl_tcp on localhost, and us as its only client."""

    def __init__(self, gain):
        self.gain = gain
        self.proc = None
        self.sock = None
        self.tail = collections.deque(maxlen=30)    # rtl_tcp's last output lines
        self._skip = 0
        self._buf = bytearray(BLOCK * 2)
        self._junk = bytearray(1 << 16)

    def open(self, hz):
        """None when streaming, else a short reason."""
        port = _free_port()
        self.proc = rtlsdr.spawn(["rtl_tcp", "-a", "127.0.0.1", "-p", str(port), "-s", str(FS),
                                  "-g", str(self.gain), "-f", str(int(hz))],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        threading.Thread(target=self._drain, args=(self.proc,), daemon=True).start()
        t_end = time.time() + 8
        while time.time() < t_end:
            if self.proc.poll() is not None:
                return self.why() or "rtl_tcp exited"
            try:
                self.sock = socket.create_connection(("127.0.0.1", port), timeout=0.3)
                break
            except OSError:
                time.sleep(0.15)
        if self.sock is None:
            return "rtl_tcp did not answer"
        self.sock.settimeout(3.0)
        hdr = self._read(12)
        if hdr is None or hdr[:4] != b"RTL0":
            return "rtl_tcp: no header"
        self._skip = SETTLE_BYTES
        return None

    def why(self):
        kind = rtlsdr.classify_error("\n".join(self.tail))
        return {"busy": "dongle busy", "absent": "no dongle", "permission": "dongle locked",
                "driver": "wrong driver"}.get(kind)

    def _drain(self, p):
        try:
            for line in p.stdout:
                self.tail.append(line.rstrip())
        except (OSError, ValueError):
            pass

    def _read(self, n):
        out = bytearray()
        while len(out) < n:
            b = self.sock.recv(n - len(out))
            if not b:
                return None
            out += b
        return bytes(out)

    def tune(self, hz):
        self.sock.sendall(struct.pack(">BI", 1, int(hz)))
        try:
            import fcntl
            import termios
            queued = struct.unpack("i", fcntl.ioctl(self.sock.fileno(), termios.FIONREAD, b"\0" * 4))[0]
        except OSError:
            queued = 0
        self._skip = (queued + SETTLE_BYTES) & ~1

    def block(self):
        """The next BLOCK samples (complex64), or None if the stream ended.
        Anything left over from before the last tune() is skipped first."""
        try:
            while self._skip > 0:
                n = self.sock.recv_into(self._junk, min(len(self._junk), self._skip))
                if not n:
                    return None
                self._skip -= n
            mv, got = memoryview(self._buf), 0
            while got < len(self._buf):
                n = self.sock.recv_into(mv[got:])
                if not n:
                    return None
                got += n
        except OSError:
            return None
        u = np.frombuffer(self._buf, np.uint8).astype(np.float32)
        u -= 127.4
        u *= 1 / 128.0
        return u.view(np.complex64)

    def close(self):
        try:
            if self.sock is not None:
                self.sock.close()
        except OSError:
            pass
        self.sock = None
        rtlsdr.kill(self.proc)
        self.proc = None


# ---------------------------------------------------------------- scanner
class Scanner:
    """The engine. One worker thread; the UI only reads attributes and calls
    the small methods below. Attributes draw_band_map() also reads (it takes
    any object with these): band, band_map, found, spurs, freq.

    state: off | finding | scanning | stopped (on a channel) | error
    cur:   the channel dict stopped on (f, kind, proto, enc, calls, last, name...)
    """

    def __init__(self, load=None, save=None, out=None, speaker=False, fake=None):
        self.fake = rtlsdr.FAKE if fake is None else fake
        self.load = load or (lambda: {})
        # previews keep their skips and names to themselves
        self.save = (lambda d: None) if self.fake else (save or (lambda d: None))
        self.out = out                     # out(bytes): 16 kHz s16 audio (tests: to a file)
        self.speaker = speaker             # True: play it (Speaker) while scanning
        self._spk = None
        self._dsd_q = collections.deque(maxlen=200)   # decoded voice not yet known to be clear
        self._dsd_first = 0.0
        self.band = None
        self.state = "off"
        self.error = ""
        self.listen = False                # scan (play) vs only find
        self.held = False
        self.cur = None
        self.freq = 0.0
        self.band_map = None
        self.found, self.spurs = [], []
        self.chans = {}                    # key -> channel dict
        self.find_until = 0.0
        self.version = 0
        self.decoder = bool(_tool(DSD)) or self.fake
        self._thread = None
        self._quit = False
        self._goto = None                  # (mhz) the user asked to hold on
        self._skip_now = False
        self._lock = threading.Lock()
        st = self.load()
        st = st if isinstance(st, dict) else {}
        names, skips = st.get(STATE_NAMES), st.get(STATE_SKIP)
        # a hand-edited / damaged settings file must not stop the app
        self.names = ({str(k): str(v) for k, v in names.items()
                       if isinstance(k, str) and isinstance(v, str)}
                      if isinstance(names, dict) else {})
        self.skips = ({k for k in skips if isinstance(k, str)}
                      if isinstance(skips, list) else set())

    # ---- what the UI calls
    def active(self):
        """True while the engine runs (holds the dongle)."""
        return self._thread is not None and self._thread.is_alive()

    def scanning(self):
        return self.active() and self.listen

    def find(self, band):
        """Look over the band (FIND_S), silently; then free the dongle."""
        self._begin(band, listen=False, fresh=True)

    def scan(self, band):
        """Scan and stop, playing what it stops on; keeps looking for new
        channels. Keeps what find() learnt if the band is the same."""
        if self.active() and self.band is band:
            self.listen, self.held = True, False
            self._bump()
            return
        self._begin(band, listen=True, fresh=self.band is not band)

    def stop(self):
        self._quit = True
        t = self._thread
        if t is not None:
            t.join(timeout=10)
        self._thread = None
        if self.state != "error":
            self.state = "off"
        self.held = False
        self._bump()

    def hold(self):
        """Stay on the channel (or let go). Between stops it goes back to the
        last one and stays there. Returns the new hold state."""
        if self.cur is None:
            return False
        if self.held:
            self.held = False
        elif self.state == "stopped":
            self.held = True
        else:
            self.goto(self.cur["f"])
        self._bump()
        return self.held

    def goto(self, mhz):
        """Hold on this frequency (up/down / list pick while scanning)."""
        self._goto = mhz
        self.held = True
        self._bump()

    def skip(self, mhz):
        """Toggle skip for a channel (remembered). True if now skipped."""
        k = self._match(mhz, self.skips) or _key(mhz)
        if k in self.skips:
            self.skips.discard(k)
            now = False
        else:
            self.skips.add(k)
            now = True
            if self.cur is not None and abs(self.cur["f"] - mhz) < 1e-4:
                self._skip_now = True
                self.held = False
        self.save({STATE_SKIP: sorted(self.skips)})
        self._bump()
        return now

    def name(self, mhz, text):
        k = self._match(mhz, self.names) or _key(mhz)
        if text:
            self.names[k] = text[:24]
        else:
            self.names.pop(k, None)
        self.save({STATE_NAMES: self.names})
        self._bump()

    def label(self, mhz):
        k = self._match(mhz, self.names)
        return self.names.get(k, "") if k else ""

    def skipped(self, mhz):
        return self._match(mhz, self.skips) is not None

    def channel(self, mhz):
        k = self._match(mhz, self.chans)
        return self.chans.get(k) if k else None

    def channels(self):
        """Found channels, busiest first: [channel dict]."""
        with self._lock:
            cs = [dict(c) for c in self.chans.values() if c.get("found")]
        cs.sort(key=lambda c: (-c["calls"], -c["db"]))
        return cs

    def find_left(self):
        return max(0, int(self.find_until - time.time())) if self.state == "finding" else 0

    # ---- internals
    def _bump(self):
        self.version += 1

    def _match(self, mhz, keys):
        """The stored key for a frequency: exact, or within half a channel
        (a rescan can land a hair to the side)."""
        tol = max(0.003, raster(self.band) * 0.6) if self.band else 0.003
        best = None
        for k in keys:
            try:
                d = abs(float(k) - mhz)
            except ValueError:
                continue
            if d <= tol and (best is None or d < best[0]):
                best = (d, k)
        return best[1] if best else None

    def _begin(self, band, listen, fresh):
        if self.active():
            self.stop()
        self.band = band
        self.listen, self.held, self.cur = listen, False, None
        self.error = ""
        self._quit = False
        self._goto, self._skip_now = None, False
        if fresh:
            n = int((band["hi"] - band["lo"]) * 1e6 / STEP) + 1
            self._max = np.zeros(n, np.float32)      # dB over the window floor; 0 = not seen yet
            self._looks = np.zeros(n, np.int32)
            self._hits = np.zeros(n, np.int32)
            self.band_map, self.found, self.spurs = None, [], []
            with self._lock:
                self.chans = {}
        self.find_until = time.time() + (FAKE_FIND_S if self.fake else FIND_S)
        self.state = "finding" if not listen else "scanning"
        self._thread = threading.Thread(target=self._run_fake if self.fake else self._run,
                                        daemon=True)
        self._thread.start()
        self._bump()

    # discovery bookkeeping (both real and fake paths)
    def _windows(self, shift):
        b = self.band
        lo, hi = b["lo"] * 1e6, b["hi"] * 1e6
        out, c = [], lo + USABLE / 2 - shift
        while c - USABLE / 2 < hi:
            out.append(c)
            c += USABLE
        return out

    def _absorb(self, center, db):
        """One measured window into the band arrays. Returns the window floor."""
        b = self.band
        lo = b["lo"] * 1e6
        f = center + (np.arange(NFFT) - NFFT // 2) * STEP
        use = (np.abs(f - center) <= USABLE / 2 * 1.03) & (np.abs(f - center) > DC_GUARD)
        floor = float(np.median(db[use]))
        idx = np.round((f[use] - lo) / STEP).astype(int)
        ok = (idx >= 0) & (idx < len(self._max))
        idx, rel = idx[ok], (db[use] - floor)[ok]
        np.maximum.at(self._max, idx, rel)
        np.add.at(self._looks, idx, 1)
        np.add.at(self._hits, idx, (rel >= OPEN_DB).astype(np.int32))
        return floor

    def _refresh(self):
        """Band arrays -> band_map, found, spurs, chans."""
        b = self.band
        dbs = self._max
        lo, step = b["lo"], STEP / 1e6
        grid = raster(b)
        found = peaks(dbs, lo, step, grid, OPEN_DB, max(grid, 0.006))
        found = [x for x in found if b["lo"] <= x[0] <= b["hi"]]
        # The comb's teeth wobble: a minute of peak-hold smears each one over
        # +-10 kHz and its shoulders show up as extra peaks 7.5-10 kHz to the
        # side (seen on VHF, 2026-12-22). So the tolerance is wider here than
        # the band map's.
        found, spurs = rtlsdr.split_comb(found, max(1.5 * max(step, grid), COMB_TOL))
        # the strip draws ~300 columns: hand it a max-decimated copy
        k = max(1, len(dbs) // 600)
        m = len(dbs) // k * k
        small = np.max(dbs[:m].reshape(-1, k), axis=1)
        with self._lock:
            for c in self.chans.values():
                c["found"] = False
            for f, above in found:
                key = self._match(f, self.chans) or _key(f)
                c = self.chans.setdefault(key, {"f": f, "kind": None, "proto": None, "enc": None,
                                                "calls": 0, "last": 0.0, "db": above})
                i = int(round((f - lo) / step))
                a, z = max(0, i - 1), min(len(dbs), i + 2)
                looks = int(self._looks[a:z].max())
                c.update(found=True, db=above, looks=looks,
                         duty=float((self._hits[a:z] / np.maximum(1, self._looks[a:z])).max()))
                c["const"] = bool(c.get("always_on")) or self._constant(c)
        self.band_map = (lo, step * k, [float(v) for v in small])
        self.found, self.spurs = found, spurs
        self._bump()

    def _constant(self, c):
        return c.get("looks", 0) >= CONST_LOOKS and c.get("duty", 0) >= CONST_DUTY

    def _scan_list(self):
        with self._lock:
            cs = [c for c in self.chans.values() if c.get("found")]
        return sorted([c for c in cs
                       if not self.skipped(c["f"]) and c.get("kind") not in ("data", "carrier")
                       and not c.get("const") and c.get("noise_n", 0) < 3], key=lambda c: c["f"])

    def _probe_list(self):
        with self._lock:
            cs = [c for c in self.chans.values()
                  if c.get("found") and c.get("const") and not c.get("kind")]
        return [c for c in cs if not self.skipped(c["f"])]

    def _plan(self, cs):
        """Channels -> [(centre Hz, [channels])], each group inside one window,
        none sitting on the centre (DC)."""
        out, i = [], 0
        span = USABLE * 0.9 / 1e6
        while i < len(cs):
            grp = [cs[i]]
            while i + 1 < len(cs) and cs[i + 1]["f"] - grp[0]["f"] <= span:
                i += 1
                grp.append(cs[i])
            i += 1
            c = (grp[0]["f"] + grp[-1]["f"]) / 2 * 1e6
            if any(abs(g["f"] * 1e6 - c) < DC_GUARD * 1.5 for g in grp):
                c += 3 * DC_GUARD if grp[-1]["f"] * 1e6 - c < USABLE / 2 - 3 * DC_GUARD else -3 * DC_GUARD
            out.append((c, grp))
        return out

    @staticmethod
    def _level(db, center, mhz, floor):
        f0 = mhz * 1e6 - center
        a = int(round(f0 / STEP)) + NFFT // 2
        return float(db[max(0, a - 2):a + 3].max()) - floor

    # ---- the real engine
    def _run(self):
        b = self.band
        iq = IQ(b["gain"])
        dsd = None
        try:
            err = iq.open(b["lo"] * 1e6 + USABLE / 2)
            if err:
                self.state, self.error = "error", err
                return
            disc_pass, wi = 0, 0
            while not self._quit:
                if self.listen and self.speaker and self._spk is None:
                    self._spk = Speaker()
                    if not self._spk.start():
                        self._spk = None
                if self.listen and dsd is None and self.decoder:
                    dsd = Dsd(audio=self._dsd_audio)
                    if not dsd.start():
                        dsd = None
                        self.decoder = False
                if not self.listen:
                    # find: whole passes, alternating the tiling by half a window
                    # so the blind spot at each centre moves.
                    for c in self._windows(USABLE / 2 if disc_pass % 2 else 0):
                        if self._quit or self.listen:
                            break
                        if not self._measure_window(iq, c):
                            return
                    disc_pass += 1
                    self._refresh()
                    if time.time() > self.find_until and not self.listen:
                        break                 # done looking: give the dongle back
                    continue
                self.state = "scanning" if self.cur is None or not self.held else self.state
                if self._goto is not None:
                    f, self._goto = self._goto, None
                    if not self._stop_on(iq, dsd, self._chan_for(f), None):
                        return
                    continue
                plan = self._plan(self._scan_list())
                for c, grp in plan:
                    if self._quit or not self.listen or self._goto is not None:
                        break
                    iq.tune(c)
                    x = iq.block()
                    if x is None:
                        self._lost(iq)
                        return
                    db = psd_db(x)
                    floor = self._absorb(c, db)
                    lv = sorted(((self._level(db, c, g["f"], floor), g) for g in grp),
                                key=lambda t: -t[0])
                    if lv and lv[0][0] >= OPEN_DB:
                        if not self._stop_on(iq, dsd, lv[0][1], c):
                            return
                # an always-on channel is never scanned: look once at what it is
                for ch in self._probe_list()[:1]:
                    if not self._stop_on(iq, dsd, ch, None, probe=True):
                        return
                # and one more piece of the band, to keep finding channels
                wins = self._windows(USABLE / 2 if (wi // 64) % 2 else 0)
                c = wins[wi % len(wins)]
                wi += 1
                if not self._measure_window(iq, c):
                    return
                if wi % 4 == 0 or not plan:
                    self._refresh()
                if not plan:
                    self.state = "scanning"
        except Exception as e:  # noqa: BLE001
            self.state, self.error = "error", ("scanner: %s" % e)[:60]
        finally:
            if dsd is not None:
                dsd.stop()
            iq.close()
            if self._spk is not None:
                self._spk.stop()
                self._spk = None
            self.cur = None if not self.held else self.cur
            if self.state != "error":
                self.state = "off"
            self._bump()

    def _lost(self, iq):
        self.state = "error"
        self.error = iq.why() or ("dongle unplugged" if not rtlsdr.present() else "rtl_tcp stopped")

    def _measure_window(self, iq, c):
        iq.tune(c)
        x = iq.block()
        if x is None:
            self._lost(iq)
            return False
        self._absorb(c, psd_db(x))
        return True

    def _chan_for(self, mhz):
        k = self._match(mhz, self.chans)
        if k:
            return self.chans[k]
        with self._lock:
            return self.chans.setdefault(_key(mhz), {"f": mhz, "kind": None, "proto": None,
                                                     "enc": None, "calls": 0, "last": 0.0,
                                                     "db": 0.0, "found": False})

    def _dsd_audio(self, b):
        """dsd-fme's decoded voice. Held in _dsd_q until the call is known to
        be clear: dsd-fme mutes encrypted calls, but can let a moment of
        garble out before it has read the call's ALG ID (it did, once)."""
        c = self.cur
        if c is not None and c.get("kind") == "digital" and self.state == "stopped":
            if not self._dsd_q:
                self._dsd_first = time.time()
            self._dsd_q.append(b)

    def _stop_on(self, iq, dsd, ch, center, probe=False):
        """Stay on one channel while it transmits (or while held). False if
        the stream died. probe: a silent look at an always-on channel, only
        to tell what it is (it is never scanned)."""
        f = ch["f"] * 1e6
        if center is None or abs(f - center) < DC_GUARD * 1.5 or abs(f - center) > USABLE / 2:
            center = f - 200e3                      # put it well off the centre
            iq.tune(center)
        am = self.band["mode"] == "am"
        dm = Demod(f - center, am=am, cutoff=float(self.band.get("bw", 7500)))
        if not probe:
            self.cur, self.freq = ch, ch["f"]
            self.state = "stopped"
            ch["calls"] += 1
            ch["last"] = time.time()
        t0 = last_open = seen = open_since = time.time()
        syncs = {}
        up = n_blocks = 0
        clear_seen = False
        self._dsd_q.clear()
        voice = Voice()
        pending = []                               # audio held until we know it is voice
        enc_at = None
        self._bump()
        while not self._quit and self.listen:
            if self._skip_now:
                self._skip_now = False
                break
            if self._goto is not None:
                break
            x = iq.block()
            if x is None:
                self._lost(iq)
                return False
            db = psd_db(x[:30 * NFFT])           # a quarter of the block: 5.6 ms, not 28
            fl = float(np.median(db))
            lvl = self._level(db, center, ch["f"], fl)
            now = time.time()
            is_open = lvl >= CLOSE_DB
            disc, pcm = dm(x)
            if not is_open:
                open_since = now
            if is_open:
                last_open = now
                if voice.frames() < 150:          # ~3 s is plenty to tell
                    voice.feed(disc)
                if dsd is not None:
                    dsd.feed(disc_s16(disc))
            # what is it? the decoder's word wins over the guess
            evs = dsd.since(seen) if dsd is not None else []
            if evs:
                seen = evs[-1][0]
            for _ts, ev in evs:
                if "proto" in ev:
                    # dsd-fme now and then "syncs" on analog voice (it called
                    # NOAA weather YSF once, 2026-12-22); real digital voice
                    # syncs several times a second, so ask for SYNCS in a row.
                    syncs[ev["proto"]] = syncs.get(ev["proto"], 0) + 1
                    if syncs[ev["proto"]] >= SYNCS:
                        ch["kind"], ch["proto"] = "digital", ev["proto"]
                if "enc" in ev and ch.get("proto"):
                    ch["enc"] = ev["enc"]
                    clear_seen = ev["enc"] is False
                if ev.get("data") and ch.get("kind") != "analog":
                    ch["data_frames"] = ch.get("data_frames", 0) + 1
            # decoded voice plays once the call is known clear: ALG ID 0x80
            # (P25), or 0.6 s of voice with no sign of encryption (DMR says
            # nothing when clear)
            if ch.get("enc") is True:
                self._dsd_q.clear()
            elif self._dsd_q and (clear_seen or now - self._dsd_first > 0.6):
                ch["enc"] = False
                while self._dsd_q:
                    self._play(self._dsd_q.popleft())
            if not ch.get("proto"):
                v = voice.verdict() if not am else "analog"
                if v and (ch.get("kind") in (None, "analog", "digital", "carrier", "noise")):
                    if v == "noise" and ch.get("kind") != "noise":
                        ch["noise_n"] = ch.get("noise_n", 0) + 1
                    ch["kind"] = v
            if ch.get("kind") == "digital" and (ch.get("data_frames", 0) >= 3 or probe) \
                    and not (dsd is not None and dsd.voice_at > t0):
                ch["kind"] = "data"               # control channel, or data only
            self._bump()
            if probe:
                if now - t0 > 2.5 or (ch.get("kind") and now - t0 > 1.2):
                    break
                continue
            # audio: analog voice is played; digital only as dsd-fme decodes it
            if is_open or now - last_open < 0.3:
                if ch.get("kind") == "analog":
                    if pending:
                        self._play(b"".join(pending))
                        pending = []
                    self._play(pcm)
                elif ch.get("kind") is None:
                    pending.append(pcm)
            if self.held:
                continue
            if ch.get("kind") in ("data", "carrier", "noise"):
                break
            if ch.get("enc") is True:
                enc_at = enc_at or now
                if now - enc_at > ENC_LEAVE_S:
                    break
            if not is_open and now - last_open > HANG_S:
                break
            if ch.get("kind") == "digital" and not ch.get("proto") and dsd is not None \
                    and now - t0 > UNKNOWN_LEAVE_S:
                break
            if is_open:
                up += 1
            n_blocks += 1
            long_stop = now - t0 > LONG_STOP_S and up > 0.8 * n_blocks
            # (not digital: a busy trunked voice channel carries call after
            # call for minutes; a digital control channel is caught by its frames)
            if (now - open_since > ALWAYS_ON_S or long_stop) and not probe \
                    and ch.get("kind") != "digital":
                ch["always_on"] = ch["const"] = True
            if now - t0 > LONG_STOP_S and not self.held:
                break
            if ch.get("always_on") and not self.held:
                break
        if voice.frames():
            ch["feat"] = {k: round(v, 3) for k, v in voice.features().items()}
        if not self.held:
            self.cur = ch                            # stays on screen until the next stop
        self.state = "scanning"
        self._bump()
        return True

    def _play(self, b):
        try:
            if self._spk is not None:
                self._spk.write(b)
            if self.out:
                self.out(b)
        except Exception:  # noqa: BLE001
            pass

    # ---- FAKE (previews): believable, made up, spawns nothing
    FAKE_CHANNELS = [(-0.62, "analog", None, None), (-0.31, "digital", "p25", True),
                     (0.04, "analog", None, None), (0.18, "data", "p25", None),
                     (0.37, "digital", "dmr", False), (0.55, "analog", None, None)]

    def _run_fake(self):
        b = self.band
        mid = (b["lo"] + b["hi"]) / 2
        span = (b["hi"] - b["lo"]) / 2
        grid = raster(b)
        rng = np.random.RandomState(7)
        n = len(self._max)
        fake = [(round((mid + p * span) / grid) * grid, k, pr, e) for p, k, pr, e in self.FAKE_CHANNELS]
        try:
            t_end = time.time() + FAKE_FIND_S
            while not self._quit and (time.time() < t_end or self.listen):
                self._max[:] = np.maximum(self._max, rng.normal(0, 1.2, n).astype(np.float32))
                for f, _k, _p, _e in fake:
                    i = int((f - b["lo"]) * 1e6 / STEP)
                    if 0 <= i < n:
                        self._max[max(0, i - 1):i + 2] = 22.0 - 4 * (i % 3)
                        self._looks[i] += 1
                        self._hits[i] += 1 if _k == "data" else 0
                self._refresh()
                if not self.listen:
                    time.sleep(0.5)
                    continue
                for f, k, pr, e in fake:
                    if self._quit or not self.listen:
                        break
                    ch = self._chan_for(f)
                    f = ch["f"]
                    if self.skipped(f) or k == "data":
                        ch.update(kind=k, proto=pr)
                        continue
                    ch.update(kind=k, proto=pr, enc=e)
                    ch["calls"] += 1
                    ch["last"] = time.time()
                    self.cur, self.freq, self.state = ch, f, "stopped"
                    self._bump()
                    t1 = time.time() + 2.5
                    while time.time() < t1 or self.held:
                        if self._quit or not self.listen or self._skip_now:
                            break
                        time.sleep(0.1)
                    self._skip_now = False
                    self.state = "scanning"
                    self._bump()
                    time.sleep(0.6)
        finally:
            if self.state != "error":
                self.state = "off"
            self._bump()


# ---------------------------------------------------------------- CLI (device tests)
def _cli(argv):
    """find BAND SECS | scan BAND SECS DIR [FIND_SECS] | hold BAND SECS DIR MHZ -- real
    dongle, never the speaker (audio goes to DIR/<mhz>-<n>.raw, 16 kHz s16)."""
    if len(argv) < 3:
        print(__doc__)
        return 2
    cmd, key, secs = argv[0], argv[1], float(argv[2])
    b = rtlsdr.band(key)
    st = rtlsdr.status(tools=("rtl_tcp",))
    if not st["usable"] and not rtlsdr.FAKE:
        print(json.dumps({"error": st["hint"]}))
        return 1
    who = rtlsdr.claim("scanner-cli")
    if who:
        print(json.dumps({"error": "busy: " + who}))
        return 1
    outdir = argv[3] if len(argv) > 3 else None
    files = {}

    def out(b_):
        if outdir is None:
            return
        c = sc.cur
        k = _key(c["f"]) + "-%d" % c["calls"] if c else "none"
        if k not in files:
            files[k] = open(os.path.join(outdir, k + ".raw"), "ab")
        files[k].write(b_)

    sc = Scanner(out=out)
    global FIND_S
    FIND_S = secs
    t0 = time.time()
    try:
        if cmd == "find":
            sc.find(b)
        else:
            os.makedirs(outdir, exist_ok=True)
            if cmd == "scan" and len(argv) > 4:      # look first, like opening the band does
                FIND_S = float(argv[4]) + 5
                sc.find(b)
                time.sleep(float(argv[4]))
            sc.scan(b)
            if cmd == "hold":
                sc.goto(float(argv[4]))
        log = []
        last = None
        while time.time() - t0 < secs and sc.active():
            time.sleep(0.2)
            c = sc.cur
            now = (sc.state, _key(c["f"]) if c else None, kind_text(c))
            if now != last:
                log.append([round(time.time() - t0, 1)] + list(now))
                last = now
    finally:
        sc.stop()
        for f in files.values():
            f.close()
        rtlsdr.kill_all()
        rtlsdr.release()
    chans = sorted(sc.chans.values(), key=lambda c: -c["calls"])
    print(json.dumps({"state": sc.state, "error": sc.error, "secs": round(time.time() - t0, 1),
                      "cpu_s": round(time.process_time(), 1), "decoder": sc.decoder,
                      "channels": [{"f": c["f"], "db": c["db"], "duty": round(c.get("duty", 0), 2),
                                    "looks": c.get("looks"), "kind": c.get("kind"),
                                    "proto": c.get("proto"), "enc": c.get("enc"),
                                    "calls": c["calls"], "feat": c.get("feat")}
                                   for c in chans if c["calls"] or c.get("const")],
                      "found": len(sc.found),
                      "n_channels": len(chans),
                      "spurs": [f for f, _ in sc.spurs], "log": log}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
