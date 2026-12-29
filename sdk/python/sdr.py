"""sdr.py: the real spectrum engine -- raw RTL I/Q into numpy, turned into sound.

This is the heart of sonify: not a tone driven by a number, but the actual radio
spectrum shifted into hearing. rtl_sdr streams raw 8-bit I/Q; we read it, and per
frame produce BOTH a magnitude spectrum (for the on-screen waterfall) and audio,
in one of two modes:

  * slice  -- tune an offset inside the captured band, mix it down to baseband,
              low-pass + decimate to audio, and FM/AM demodulate it. You hear
              that one station, like a receiver; the waterfall shows the whole
              band with the slice marked.
  * whole  -- compress the entire captured band into the audio range at once:
              the band's magnitude spectrum is squeezed onto 0..8 kHz and
              resynthesised, so a carrier anywhere in the band becomes a pitch
              and you hear all the RF of the place together. "Field recording,
              but for electromagnetic waves."

The CM0 can do it: numpy FFT benchmarks at ~3x the rate a 1.024 MS/s stream needs.
Everything imports on a computer too (numpy/scipy are there), and a FAKE I/Q
generator (a couple of carriers + noise) lets the waterfall and both modes run
with no dongle, so the DSP is testable off-device.

The dongle itself is handled through the shared rtlsdr module: presence, the
one-owner claim, spawning and reaping rtl_sdr. `Sdr.error` is a short screen
string ("busy: sdr", "no dongle", "wrong driver", ...) whenever there is no
stream, or None while there is one.
"""
import atexit
import collections
import os
import shutil
import subprocess
import threading
import time

import numpy as np
from scipy import signal

RATE = 1_024_000           # I/Q sample rate: 1 MHz of spectrum, /64 -> 16 kHz audio
AUDIO_RATE = 16000
DECIM = RATE // AUDIO_RATE  # 64
FFT_N = 256                # waterfall bins (screen is ~300 px wide)

BANDS = [
    ("fm bcast", 98_000_000), ("airband", 124_000_000), ("2m", 145_000_000),
    ("wx", 162_400_000), ("70cm", 433_000_000), ("433 ism", 433_920_000),
    ("868 ism", 868_000_000), ("915 ism", 915_000_000),
]

import rtlsdr               # the shared front door to the dongle (same SDK dir)

OWNER = "sonify"            # the name other apps see while we hold the dongle
RETRY = 2.0                 # s between re-checks while the dongle is busy/absent
# rtlsdr.classify_error() kinds -> what the screen says
ERRORS = {"busy": "busy", "absent": "unplugged", "permission": "no access",
          "driver": "wrong driver"}


class Sdr:
    def __init__(self, fake=None):
        self.fake = rtlsdr.FAKE if fake is None else fake
        self.error = None              # short state for the screen; None = streaming
        self.center = 98_000_000
        self.band_i = 0
        self.mode = "slice"            # or "whole"
        self.demod = "fm"              # or "am"
        self.offset = 0.0              # slice offset within the band (Hz)
        self.step = 100_000            # tune step (Hz)
        self.spectrum = np.full(FFT_N, -120.0)   # dB, latest, for the waterfall
        self.history = collections.deque(maxlen=200)   # recent spectra for a snapshot
        self.peak_hz = 0.0             # strongest offset in the band (Hz)
        self._proc = None
        self._thr = None
        self._ethr = None              # stderr drain thread
        self._err = bytearray()        # tail of rtl_sdr's stderr
        self._stop = False
        self._dead = False             # rtl_sdr died on its own: no respawn until start()
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._retune_at = 0.0
        self._retry_at = 0.0
        atexit.register(self.close)
        # dsp state carried across blocks (continuity -> no clicks)
        self._nco = 0.0
        self._lpf = signal.firwin(65, 0.9 * (AUDIO_RATE / 2), fs=RATE).astype(np.float32)
        self._zi = np.zeros(len(self._lpf) - 1, dtype=np.complex64)
        self._fm_last = 0j
        self._fake_phase = 0.0

    # -- lifecycle ---------------------------------------------------------
    # All of it runs on the caller's (UI) thread; the two threads below only
    # move bytes. NOT verified against the real dongle yet (built on FAKE and a
    # stand-in rtl_sdr); the stderr strings are the ones rtlsdr.classify_error
    # already knows.
    def present(self):
        return self.fake or rtlsdr.present()

    def busy_by(self):
        """Name of whoever else has the dongle, or "". Never opens it."""
        if self.fake:
            return ""
        st = rtlsdr.status()
        return (st["busy_by"] or "another app") if st["busy"] else ""

    def start(self):
        if self.fake:
            return True
        self._dead = False
        self._spawn()
        return True

    def _take(self):
        """Claim the dongle. False (and self.error set) if it is not ours to open."""
        who = rtlsdr.claim(OWNER)
        if who:
            self.error = "busy: %s" % who
        else:
            st = rtlsdr.status()       # also sees stray rtl_* tools outside the claim
            if not st["present"]:
                self.error = "no dongle"
            elif st["busy"]:
                self.error = "busy: %s" % (st["busy_by"] or "another app")
            elif not shutil.which("rtl_sdr"):
                self.error = "no rtl_sdr tool"
            else:
                return True
            rtlsdr.release()
        self._retry_at = time.monotonic() + RETRY
        return False

    def _spawn(self):
        self._retry_at = 0.0
        if not self._kill():           # the old one must be gone before we reopen
            self.error = "radio stuck"
            return
        self.error = None
        if not self._take():
            return
        argv = ["rtl_sdr", "-f", str(int(self.center)), "-s", str(RATE), "-g", "40", "-"]
        with self._lock:
            self._buf = bytearray()
        self._stop = False
        self._err = bytearray()
        try:
            p = rtlsdr.spawn(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        except Exception:  # noqa: BLE001
            rtlsdr.release()
            self.error = "no rtl_sdr tool"
            return
        self._proc = p
        self._thr = threading.Thread(target=self._reader, args=(p,), daemon=True)
        self._ethr = threading.Thread(target=self._drain, args=(p, self._err), daemon=True)
        self._thr.start()
        self._ethr.start()

    def _reader(self, p):
        try:
            while True:
                data = p.stdout.read(65536)
                if not data:
                    break
                if self._stop:
                    continue               # keep draining so rtl_sdr can exit
                with self._lock:
                    self._buf += data
                    if len(self._buf) > RATE * 2:          # cap ~0.5 s of I/Q
                        del self._buf[:len(self._buf) - RATE * 2]
        except (OSError, ValueError):
            pass

    @staticmethod
    def _drain(p, err):
        """Collect stderr on its own thread so it can never block the I/Q reader."""
        try:
            while True:
                data = p.stderr.read(4096)
                if not data:
                    break
                err += data
                if len(err) > 8192:
                    del err[:len(err) - 8192]
        except (OSError, ValueError):
            pass

    def _kill(self):
        """Stop rtl_sdr and wait until it is really gone (reaped), so the dongle
        is free before anything reopens it. False if it refuses to die."""
        self._stop = True
        p = self._proc
        if p is None:
            return True
        rtlsdr.kill(p)                 # terminate -> wait -> kill -> wait
        if p.poll() is None:
            try:
                p.wait(timeout=2.0)
            except Exception:  # noqa: BLE001
                return False           # still holds the dongle: keep it, keep the claim
        self._proc = None
        for t in (self._thr, self._ethr):
            if t is not None:
                t.join(timeout=0.5)
        self._thr = self._ethr = None
        for f in (p.stdout, p.stderr):
            try:
                f.close()
            except Exception:  # noqa: BLE001
                pass
        return True

    def _watch(self):
        """rtl_sdr exited on its own: say why instead of going silent."""
        p = self._proc
        if p is None or p.poll() is None:
            return
        self._kill()                   # reap, and let the stderr drain finish
        kind = rtlsdr.classify_error(self._err.decode(errors="replace"))
        if kind is None and not rtlsdr.present():
            kind = "absent"
        self.error = ERRORS.get(kind, "radio stopped")
        if kind == "busy":
            by = rtlsdr.status()["busy_by"]
            if by:
                self.error = "busy: %s" % by
        # Do not reopen by ourselves or on a tune key: a second open of a dongle
        # somebody else holds is what wedges it. Leaving and re-entering retries.
        self._dead = True
        self._retune_at = 0.0
        rtlsdr.release()

    def close(self):
        self._retune_at = self._retry_at = 0.0
        if self._kill():
            rtlsdr.release()

    # -- controls ----------------------------------------------------------
    def on_key(self, name):
        if name == "left":
            self.center = max(1_000_000, self.center - self.step)
        elif name == "right":
            self.center = min(1_700_000_000, self.center + self.step)
        elif name == "up":
            if self.mode == "slice":
                self.offset = min(RATE / 2 * 0.9, self.offset + 25_000)
            else:
                self.step = min(5_000_000, self.step * 2)
        elif name == "down":
            if self.mode == "slice":
                self.offset = max(-RATE / 2 * 0.9, self.offset - 25_000)
            else:
                self.step = max(25_000, self.step // 2)
        elif name == "m":
            self.mode = "whole" if self.mode == "slice" else "slice"
        elif name == "a":
            self.demod = "am" if self.demod == "fm" else "fm"
        elif name == "b":
            self.band_i = (self.band_i + 1) % len(BANDS)
            self.center = BANDS[self.band_i][1]
            self.offset = 0.0
        else:
            return False
        if not self.fake and name in ("left", "right", "b"):
            self._retune_at = time.monotonic() + 0.2
        return True

    def _maybe_retune(self):
        self._watch()
        if self._dead:
            self._retune_at = 0.0
            return
        now = time.monotonic()
        if self._retune_at and now >= self._retune_at:
            self._retune_at = 0.0
            self._spawn()
        elif self._retry_at and now >= self._retry_at:   # was busy/absent: look again
            self._spawn()

    # -- the DSP -----------------------------------------------------------
    def _read_iq(self, n):
        """Up to n complex samples from the stream (or the fake generator)."""
        if self.fake:
            return self._fake_iq(n)
        self._maybe_retune()
        need = n * 2
        with self._lock:
            if len(self._buf) < need:
                return None
            raw = bytes(self._buf[:need])
            del self._buf[:need]
        u = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
        return ((u[0::2] - 127.5) + 1j * (u[1::2] - 127.5)) / 127.5

    def _fake_iq(self, n):
        # two carriers in the band + noise, so the waterfall and audio do something
        t = (self._fake_phase + np.arange(n)) / RATE
        self._fake_phase += n
        sig = 0.5 * np.exp(2j * np.pi * 150_000 * t)                      # tone at +150 kHz
        sig += 0.3 * np.exp(2j * np.pi * (-320_000 * t +                   # FM-ish at -320 kHz
                                          0.6 * np.sin(2 * np.pi * 400 * t)))
        sig += 0.08 * (np.random.randn(n) + 1j * np.random.randn(n))
        return sig.astype(np.complex64)

    def process(self, nframes_audio):
        """Produce (audio_bytes_s16, ok). Also refreshes self.spectrum / peak_hz.
        nframes_audio is how much audio to make this frame; it sets the I/Q count."""
        n_iq = max(DECIM * 4, nframes_audio * DECIM)
        x = self._read_iq(n_iq)
        if x is None or len(x) < DECIM * 4:
            return b"", False
        self._update_spectrum(x)
        if self.mode == "whole":
            audio = self._whole(x)
        else:
            audio = self._slice(x)
        audio = np.clip(audio, -1.0, 1.0)
        pcm = (audio * 32767.0).astype("<i2").tobytes()
        return pcm, True

    def _update_spectrum(self, x):
        m = min(len(x), 4096)
        win = x[:m] * np.hanning(m)
        sp = np.fft.fftshift(np.abs(np.fft.fft(win, m)))
        # fold to FFT_N bins
        sp = sp[: (m // FFT_N) * FFT_N].reshape(FFT_N, -1).mean(axis=1)
        db = 20 * np.log10(sp + 1e-6)
        self.spectrum = db
        self.history.append(db.copy())
        k = int(np.argmax(db))
        self.peak_hz = (k / FFT_N - 0.5) * RATE

    def _slice(self, x):
        n = len(x)
        ph = self._nco + 2 * np.pi * self.offset * np.arange(n) / RATE
        self._nco = (ph[-1] + 2 * np.pi * self.offset / RATE) % (2 * np.pi)
        bb = x * np.exp(-1j * ph)                       # mix slice to baseband
        y, self._zi = signal.lfilter(self._lpf, 1.0, bb, zi=self._zi)
        y = y[::DECIM]                                  # decimate to audio rate
        if self.demod == "am":
            a = np.abs(y)
            return (a - a.mean()).astype(np.float32) * 3.0
        d = np.r_[self._fm_last, y]                     # FM: phase difference
        self._fm_last = y[-1] if len(y) else self._fm_last
        out = np.angle(d[1:] * np.conj(d[:-1])) / np.pi
        return out.astype(np.float32)

    def _whole(self, x):
        """Compress the whole band's magnitude onto the audio range and resynth."""
        m = min(len(x), 8192)
        win = x[:m] * np.hanning(m)
        mag = np.fft.fftshift(np.abs(np.fft.fft(win, m)))
        L = max(2, len(x) // DECIM)                     # audio samples this block
        half = L // 2
        # squeeze `mag` (whole band) down to `half` audio bins
        idx = (np.linspace(0, len(mag) - 1, half)).astype(int)
        amp = mag[idx]
        amp = amp / (amp.max() + 1e-6)
        phase = np.random.uniform(-np.pi, np.pi, half)
        spec = amp * np.exp(1j * phase)
        audio = np.fft.irfft(spec, n=L)
        mx = np.abs(audio).max() + 1e-9
        return (audio / mx).astype(np.float32)

    # -- display helpers ---------------------------------------------------
    def label(self):
        return "%.3f MHz" % (self.center / 1e6)

    def peak_label(self):
        return "%.3f MHz" % ((self.center + self.peak_hz) / 1e6)

    # -- snapshot ----------------------------------------------------------
    def snapshot(self, path):
        """Render the recent spectrum history as a labelled waterfall PNG -- a
        'photo' of this band's RF right now. Returns the path, or None if empty.
        Lands wherever the caller points it (e.g. ~/Pictures, which syncs to the
        homelab's Immich); this function knows nothing about that."""
        from PIL import Image, ImageDraw
        hist = list(self.history) or [self.spectrum]
        arr = np.asarray(hist, dtype=np.float32)          # (T, FFT_N)
        lo, hi = float(arr.min()), float(arr.max())
        norm = np.clip((arr - lo) / ((hi - lo) or 1.0), 0.0, 1.0)
        wf = Image.fromarray(_colormap(norm), "RGB").resize((W_IMG, WF_H), Image.NEAREST)
        img = Image.new("RGB", (W_IMG, IMG_H), (12, 12, 16))
        img.paste(wf, (0, HEAD_H))
        d = ImageDraw.Draw(img)
        d.text((8, 8), "RF  %.3f MHz   %s" % (self.center / 1e6,
               time.strftime("%Y-%m-%d %H:%M:%S")), fill=(235, 235, 235))
        pk = (self.center + self.peak_hz) / 1e6
        d.text((8, HEAD_H - 14), "band %s   peak %.3f MHz   span %.1f MHz"
               % (self.mode, pk, RATE / 1e6), fill=(150, 150, 150))
        y = HEAD_H + WF_H + 2
        for frac, hz in ((0.0, self.center - RATE / 2), (0.5, self.center),
                         (1.0, self.center + RATE / 2)):
            x = int(frac * (W_IMG - 1))
            anchor = "la" if frac == 0 else ("ra" if frac == 1 else "ma")
            d.text((min(max(x, 2), W_IMG - 2), y), "%.3f" % (hz / 1e6),
                   fill=(150, 150, 150), anchor=anchor)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        img.save(path)
        return path


# snapshot image geometry
W_IMG, IMG_H, HEAD_H, WF_H = 512, 300, 30, 250


def _colormap(v):
    """0..1 magnitude -> RGB (black -> green -> yellow -> white), vectorised."""
    r = np.clip(1.6 * v - 0.4, 0, 1)
    g = np.clip(1.6 * v, 0, 1)
    b = np.clip(2.2 * v - 1.2, 0, 1)
    return (np.stack([r, g, b], axis=-1) * 255).astype(np.uint8)
