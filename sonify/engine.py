"""engine.py: the sonification voice for sonify.

One idea: hear the signal itself, moved by whole octaves into hearing. What a
peripheral senses is almost never in the audible band -- a 2.4 GHz carrier, a
3 Hz wobble of the gyro, a 38 kHz IR remote -- so every frequency in it is
multiplied or divided by the same power of two until it lands where ears
work. Octaves keep every ratio and the timing stays real: harmonics stay
harmonic, two close signals beat, a remote's keying keeps its rhythm. The knob
(left/right) moves it an octave at a time.

  * `Synth` is that sound: keyed partials (frequency, level, a little
    breathing for wide signals) glide as a source updates them, plus one-shot
    keyed bursts (a packet, an IR frame) with their real on/off timing.
  * `octave_shift(lo, hi)` picks the power of two for a source's band.

The older way is still here for the `a` key ("tone"): map a *value* onto a
pitch with `Mapping` and play one steady tone.

Nothing here draws and nothing here knows about any specific sensor; that keeps
the voice testable off-device and lets any source in sources.py drive it.

  * `Mapping` turns a reading (value within lo..hi) into an output Hz, with a
    pitch shift (left/right) and an octave span (up/down) as the knob.
  * `Voice` holds one continuous, phase-accurate oscillator. Each frame you call
    step(dt, freq, amp) and it synthesises exactly dt seconds of audio, writes it
    to PipeWire (best effort) AND, while recording, to a wav -- so the file is
    exactly what you heard. Short `ping`s layer on top for event sources
    (a Geiger click, an NFC read) that have no continuous level.

Recordings land in CP0_REC_DIR (default ~/sounds/field), which is the only path
the device's upload-once sync watches -- so the app never has to know anything
about where they go. Keeping that out of here is deliberate: the app stays clean
to open-source, with no homelab address or key baked in.
"""
import math
import os
import struct
import subprocess
import time
import wave

try:
    import numpy as np
except Exception:  # noqa: BLE001 - the tone path still works without it
    np = None

try:
    import cp0
    _HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001 - importable/testable standalone
    _HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

# 16 kHz is plenty for tones up to a few kHz and a third of the CPU of 48 kHz on
# the CM0 -- the synth is a pure-Python loop, so that headroom matters.
RATE = 16000
_TABLE_N = 2048
_TABLE = [math.sin(2.0 * math.pi * i / _TABLE_N) for i in range(_TABLE_N)]

FMIN = 60.0          # lowest base the knob can reach
FMAX = 5000.0        # ceiling, kept under Nyquist (8 kHz) with margin

# Loudness safety + normalisation. Nothing ever leaves louder than CEILING, so a
# source can't blow your ears out; AGC (for brought-in audio like demod, whose
# level is unpredictable) lifts a faint signal toward TARGET and reins a loud one
# in, never boosting past MAX_BOOST. System Fn-volume still sits on top of this.
CEILING = 0.7
TARGET = 0.3
MAX_BOOST = 12.0

# The octave sound. A source's band is moved by 2^shift so its middle lands near
# OCT_CENTER_HZ; partials outside OCT_LO..OCT_HI aren't played.
OCT_CENTER_HZ = 700.0
OCT_LO_HZ, OCT_HI_HZ = 40.0, 7500.0
OCT_DRIVE = 0.45          # per-partial level into the soft clip
OCT_BURST_MAX_S = 2.0     # longest one-shot burst kept
OCT_EDGE_S = 0.0002       # burst on/off edges are smoothed over this (no clicks, keeps IR marks)

REC_DIR = os.path.expanduser(os.environ.get("CP0_REC_DIR") or "~/sounds/field")


def _slug(s):
    s = "".join(c if (c.isalnum() or c in "-_") else "-" for c in (s or "").strip().lower())
    while "--" in s:
        s = s.replace("--", "-")
    return s.strip("-")


def rec_path(source_key, label=""):
    """A fresh wav path under REC_DIR. The directory isn't in the uploaded name,
    so the source and label are folded into the filename to keep clips distinct."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    parts = ["sonify", _slug(source_key) or "signal"]
    if _slug(label):
        parts.append(_slug(label))
    parts.append(stamp)
    base = os.path.join(REC_DIR, "-".join(parts))
    path, n = base + ".wav", 2
    while os.path.exists(path):          # same source+label within a second: don't truncate
        path = "%s-%d.wav" % (base, n)
        n += 1
    return path


def map_log(value, lo, hi, fmin, fmax):
    """value in [lo, hi] -> frequency in [fmin, fmax], spaced by pitch (log),
    because pitch is perceived logarithmically. Clamped, and safe if lo == hi."""
    if hi <= lo or fmin <= 0.0:
        return fmin
    t = (float(value) - lo) / (hi - lo)
    t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
    return fmin * (fmax / fmin) ** t


def octave_shift(lo_hz, hi_hz, center_hz=OCT_CENTER_HZ):
    """Signed octaves that move a band's (geometric) middle near center_hz:
    negative divides (RF: 2.4 GHz -> -22), positive multiplies (a gyro's
    1.5-50 Hz -> +6)."""
    mid = math.sqrt(max(1e-9, float(lo_hz)) * max(1e-9, float(hi_hz)))
    return int(round(math.log2(center_hz / mid)))


def shift_label(shift):
    """'/2^22' or 'x2^6' (or 'x1')."""
    if shift == 0:
        return "x1"
    return ("/2^%d" if shift < 0 else "x2^%d") % abs(shift)


class Synth:
    """The octave sound. render(n, partials) makes n samples from
    {key: (Hz, amp, width_hz)}: each key is one sine that keeps its phase and
    glides to its new level, fading in when it appears and out when it goes.
    width_hz > 0 makes it breathe (a wide signal squeezed into a few Hz).
    burst() queues a one-shot: a sine keyed by real (on, off) segments. Output
    is soft-clipped to within +-0.9. Never opens audio; Voice plays it."""

    def __init__(self, rate=RATE):
        self.rate = rate
        self._ph, self._pa, self._phz, self._nz = {}, {}, {}, {}
        self._bursts = []                 # [samples, position]
        self._rng = np.random.default_rng() if np is not None else None

    def burst(self, hz, amp, segs, decay=False):
        """Queue a keyed tone: segs = [(on_s, off_s), ...] in real time.
        decay=True fades each segment out (a packet blip, not a beep)."""
        if np is None or hz <= 0 or amp <= 0:
            return
        r = self.rate
        total = min(OCT_BURST_MAX_S, sum(a + b for a, b in segs))
        n = int(total * r) + 1
        env = np.zeros(n, dtype=np.float32)
        t = 0.0
        for on, off in segs:
            a, b = int(t * r), int((t + on) * r)
            if a >= n:
                break
            b = min(n, max(b, a + 1))
            if decay:
                k = np.arange(b - a, dtype=np.float32)
                env[a:b] = np.exp(-k / max(1.0, (b - a) / 3.0))
            else:
                env[a:b] = 1.0
            t += on + off
        k = max(1, int(OCT_EDGE_S * r))
        if k > 1:
            env = np.convolve(env, np.ones(k, dtype=np.float32) / k, mode="same")
        ph = self._rng.random()
        s = np.sin(2 * np.pi * (ph + hz / r * np.arange(n))) * env * amp
        self._bursts.append([s.astype(np.float32), 0])

    def render(self, n, partials, env=None):
        n = int(n)
        if np is None or n <= 0:
            return [] if np is None else np.zeros(0, dtype=np.float32)
        ramp = np.arange(1, n + 1, dtype=np.float32) / n
        steps = np.arange(1, n + 1, dtype=np.float64)
        out = np.zeros(n, dtype=np.float32)
        for k in set(partials) | set(self._pa):
            hz, a1, w = partials.get(k, (self._phz.get(k, 0.0), 0.0, 0.0))
            a0 = self._pa.get(k, 0.0)
            if a0 < 1e-4 and a1 < 1e-4:
                for d in (self._ph, self._pa, self._phz, self._nz):
                    d.pop(k, None)
                continue
            ph0 = self._ph.get(k)
            if ph0 is None:
                ph0 = self._rng.random()
            inc = hz / self.rate
            lvl = a0 + (a1 - a0) * ramp
            if w and w > 0:                      # breathing: a random level walk, deeper when wider
                depth = min(0.8, w / 20.0)
                z0 = self._nz.get(k, 1.0)
                z1 = 1.0 + depth * (self._rng.random() * 2.0 - 1.0)
                lvl = lvl * (z0 + (z1 - z0) * ramp)
                self._nz[k] = z1
            out += (lvl * np.sin(2 * np.pi * (ph0 + inc * steps))).astype(np.float32)
            self._ph[k], self._pa[k], self._phz[k] = (ph0 + inc * n) % 1.0, a1, hz
        if env is not None:
            out *= env
        keep = []
        for b in self._bursts:
            s, pos = b
            m = min(n, len(s) - pos)
            out[:m] += s[pos:pos + m]
            b[1] = pos + m
            if b[1] < len(s):
                keep.append(b)
        self._bursts = keep
        return (np.tanh(out * OCT_DRIVE) * 0.9).astype(np.float32)


class Mapping:
    """The knob. `shift` moves the base pitch in semitones (left/right); `octaves`
    is how wide the signal's range is spread (up/down). freq() maps one reading."""

    def __init__(self, fbase=220.0, octaves=3.0):
        self.fbase = fbase
        self.octaves = octaves
        self.shift = 0

    def _fmin(self):
        f = self.fbase * 2.0 ** (self.shift / 12.0)
        return max(FMIN, min(FMAX / 1.05, f))

    def bounds(self):
        fmin = self._fmin()
        fmax = min(FMAX, fmin * 2.0 ** self.octaves)
        return fmin, fmax

    def freq(self, value, lo, hi):
        fmin, fmax = self.bounds()
        return map_log(value, lo, hi, fmin, fmax)

    def nudge_shift(self, steps):
        self.shift = max(-48, min(60, self.shift + steps))

    def nudge_octaves(self, d):
        self.octaves = max(0.5, min(5.0, round((self.octaves + d) * 4) / 4.0))


def _clip16(v):
    i = int(v * 32767.0)
    return -32768 if i < -32768 else 32767 if i > 32767 else i


class Voice:
    """One continuous oscillator. step() synthesises real-time audio, glides
    smoothly between frames (no clicks on pitch/volume change), mixes in any
    pending event pings, plays it and -- while recording -- writes the same
    samples to a wav. Playback is best effort: if PipeWire isn't reachable
    (headless, or CP0_NO_AUDIO=1) the synth and the recording still work."""

    def __init__(self, rate=RATE, audio=True):
        self.rate = rate
        self._want_audio = audio and os.environ.get("CP0_NO_AUDIO") != "1"
        self._proc = None
        self._idx = 0.0            # position in the wavetable
        self._freq = 0.0           # smoothed, carried across frames
        self._amp = 0.0
        self._pings = []           # [idx, freq, frames_left, total] decaying blips
        self._agc = 1.0            # running normaliser gain (for play_pcm)
        self._wav = None
        self.wav_path = None
        self.rec_seconds = 0.0
        self.rec_error = None      # why the last recording failed / is incomplete
        self.failed_path = None    # the file a write failure left incomplete

    # -- playback ----------------------------------------------------------
    def open(self):
        if self._proc is not None or not self._want_audio:
            return
        try:
            self._proc = subprocess.Popen(
                ["pw-cat", "--playback", "--raw", "--format", "f32",
                 "--rate", str(self.rate), "--channels", "1", "-"],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
        except Exception:  # noqa: BLE001 - no PipeWire -> silent, still records
            self._proc = None

    def close(self):
        self.stop_record()
        if self._proc is not None:
            try:
                self._proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                self._proc.terminate()
            except Exception:  # noqa: BLE001
                pass
            self._proc = None

    # -- events ------------------------------------------------------------
    def ping(self, freq=1200.0, ms=40, amp=1.0):
        """Queue a short decaying click, for event sources (counts, reads). amp
        (0..1) scales the click's loudness, so an event source can carry a level
        -- e.g. a nearer radio hit clicks louder than a far one."""
        frames = max(1, int(self.rate * ms / 1000.0))
        a = 0.0 if amp < 0.0 else 1.0 if amp > 1.0 else amp
        self._pings.append([0.0, float(freq), frames, frames, a])

    # -- recording ---------------------------------------------------------
    def start_record(self, path):
        """Open a wav at `path`. Returns the path, or None (with .rec_error set)
        if the directory or file can't be created; never raises."""
        self.stop_record()
        self.rec_error = None
        w = None
        try:
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            w = wave.open(path, "wb")
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.rate)
        except Exception as e:  # noqa: BLE001 - unwritable dir, full card, ...
            self.rec_error = "%s: %s" % (type(e).__name__, e)
            if w is not None:
                try:
                    w.close()
                except Exception:  # noqa: BLE001
                    pass
            return None
        self._wav = w
        self.wav_path = path
        self.rec_seconds = 0.0
        return path

    def stop_record(self):
        """Close the recording. Returns its path (None if none was running).
        Check .rec_error: when set, the file is incomplete or missing."""
        done = self.wav_path
        if self._wav is not None:
            try:
                self._wav.close()
            except Exception as e:  # noqa: BLE001 - header/flush failed
                self.rec_error = self.rec_error or "%s: %s" % (type(e).__name__, e)
        self._wav = None
        self.wav_path = None
        return done

    def _fail_record(self, e):
        """A write failed: keep the error, stop recording, keep the path so the
        UI can say which file is incomplete."""
        self.rec_error = "%s: %s" % (type(e).__name__, e)
        w, self._wav = self._wav, None
        try:
            w.close()
        except Exception:  # noqa: BLE001
            pass
        self.failed_path, self.wav_path = self.wav_path, None

    def silence(self, n):
        """Play/record n frames of silence (a muted pcm source keeps time)."""
        if n > 0:
            self._finish([0.0] * n)

    @property
    def recording(self):
        return self._wav is not None

    # -- the core ----------------------------------------------------------
    def step(self, dt, target_freq, target_amp):
        """Synthesise dt seconds, glide to the targets, play + record. Returns
        the frame count produced (0 if dt rounds to nothing)."""
        n = int(self.rate * max(0.0, min(dt, 0.1)))   # cap a stall's catch-up
        if n <= 0:
            return 0
        f0, a0 = self._freq, self._amp
        f1 = target_freq if target_freq > 0 else f0
        a1 = max(0.0, target_amp)
        idx, N = self._idx, _TABLE_N
        vals = [0.0] * n
        for i in range(n):
            t = i / n
            f = f0 + (f1 - f0) * t
            a = a0 + (a1 - a0) * t
            idx += f * N / self.rate
            while idx >= N:
                idx -= N
            vals[i] = a * _TABLE[int(idx)]
        self._idx, self._freq, self._amp = idx, f1, a1
        if self._pings:
            self._mix_pings(vals)
        self._finish(vals)
        return n

    def play_pcm(self, data):
        """Forward brought-in audio (signed-16 mono at self.rate) -- demod output
        from a source that makes its own sound rather than a synth tone. It's
        normalised (faint radio comes up, loud radio comes down) and limited."""
        if not data:
            return 0
        n = len(data) // 2
        if n <= 0:
            return 0
        samp = struct.unpack("<%dh" % n, data[:n * 2])
        vals = [s / 32768.0 for s in samp]
        self._finish(vals, agc=True)
        return n

    def play_samples(self, vals, agc=False):
        """Forward float samples (-1..1, at self.rate) a source synthesised
        itself. No AGC by default, so loudness can carry meaning (nearer =
        louder); still limited to CEILING."""
        vals = vals.tolist() if hasattr(vals, "tolist") else list(vals)
        if not vals:
            return 0
        self._finish(vals, agc=agc)
        return len(vals)

    def _mix_pings(self, vals):
        n, N = len(vals), _TABLE_N
        keep = []
        for p in self._pings:
            pidx, pf, left, total, amp = p
            step = pf * N / self.rate
            for i in range(n):
                if left <= 0:
                    break
                env = (left / total) ** 2 * 0.6 * amp   # quick exponential-ish decay
                pidx += step
                while pidx >= N:
                    pidx -= N
                vals[i] += env * _TABLE[int(pidx)]
                left -= 1
            if left > 0:
                keep.append([pidx, pf, left, total, amp])
        self._pings = keep

    def _finish(self, vals, agc=False):
        """Normalise (optional), hard-limit to CEILING, then play + record."""
        n = len(vals)
        if agc:
            peak = max((abs(v) for v in vals), default=0.0)
            want = MAX_BOOST if peak < 1e-5 else min(MAX_BOOST, TARGET / peak)
            # fast to pull a loud signal down, slower to lift a quiet one up
            k = 0.5 if want < self._agc else 0.05
            self._agc += (want - self._agc) * k
            g = self._agc
            vals = [v * g for v in vals]
        c = CEILING
        vals = [c if v > c else -c if v < -c else v for v in vals]
        if self._proc is not None:
            try:
                self._proc.stdin.write(struct.pack("<%df" % n, *vals))
            except Exception:  # noqa: BLE001 - pipe died; go silent, keep recording
                self._proc = None
        if self._wav is not None:
            try:
                self._wav.writeframes(struct.pack("<%dh" % n, *[_clip16(v) for v in vals]))
                self.rec_seconds += n / float(self.rate)
            except Exception as e:  # noqa: BLE001 - full card, card gone
                self._fail_record(e)
