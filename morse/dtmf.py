#!/usr/bin/env python3
"""dtmf: touch-tone (DTMF) decoding for the morse app -- the keypad digits
0-9 * # A-D, heard on the microphone or on whatever the RTL-SDR is tuned to.

A touch tone is two sine waves at once, one from a "row" group and one from a
"column" group:

              1209  1336  1477  1633 Hz
     697 Hz     1     2     3     A
     770 Hz     4     5     6     B
     852 Hz     7     8     9     C
     941 Hz     *     0     #     D

Detector (pure numpy, any sample rate) looks at 16 ms windows every 4 ms. Each
window is correlated with the eight tones (a single-bin DFT per tone: what a
Goertzel filter computes, done as one matrix product). A window is a "hit" for
a digit only if all of these hold:

  * one row tone and one column tone, each well clear of the rest of its group
  * twist: the two are within TWIST_HI / TWIST_LO dB of each other
  * energy ratio: the pair holds RATIO of the 300-3600 Hz energy (this is what
    turns away speech, music and noise: they spread their energy out)
  * second harmonic: the column tone has no strong partner at twice its
    frequency (a voice or an instrument does; a keypad's sine does not). The
    row tone's is not tested: twice a row frequency lands beside a column tone
  * frequency: each tone's phase advances from window to window as it must for
    a tone within FREQ_TOL of nominal (a note that is merely near a DTMF
    frequency, or noise that happens to peak there, does not)
  * level: not more than 6 dB under the strongest window of the same digit, so
    the faint tail of a tone does not eat the gap before the next one

A digit is reported once after MIN_ON_MS of hits and ends after MIN_GAP_MS
without one; the same digit after that is a new press.

Measured 2026-12-21 (synthetic keypad audio unless it says real):
  * 720 random digits each at 12/16/32 kHz: all right at 80/80, 50/50 and
    40/40 ms on/off, hand-dialling timing, amplitude 60 to 15000, twist +9 to
    -8 dB, frequency +-1.5%. All rejected, as they should be: 20 ms blips,
    +-3.5% off frequency.
  * white noise (SNR = both tones over the noise in the whole sampled band):
    all right down to 6 dB; at 3 dB 2 of 720 missed at 80/80 ms and 54 of 720
    at 50/50 ms. Never a wrong digit, only missed ones.
  * through a simulated narrow-FM link: all right down to 9 dB carrier to
    noise, 9 errors in 400 at 6 dB (50/50 ms).
  * false digits: 0 in 90 min of white / FM-hiss / room-rumble noise; 2 in 67
    min of synthetic speech (21 voices); synthetic music 0.2 to 2.2 per minute
    (two pure notes at F5 + F#6 ARE the digit 3: no detector can tell).
  * against multimon-ng -a DTMF on the device, same files at 22050 Hz: equal
    on clean, fast and noisy digits down to 3 dB and on speech (2 false each
    in 67 min) and music; this one also reads twisted and off-frequency
    tones multimon-ng drops; multimon-ng is better at 0 dB SNR with 50 ms
    digits (64 of 64 against 45 of 64).
  * real radio (rtl_fm audio fed to RadioTones through the tap, speaker off):
    124 s of open-squelch noise on 146.520 MHz, 79 s on 162.550 and 79 s of
    NOAA weather speech on 162.500 MHz: no digits (multimon-ng agrees).
  * real microphone, quiet room, 62 s: no digits.
  * cost on the device: about 10% of one core while listening.

MicTones / RadioTones put that detector behind the morse app's two existing
capture paths (MicDecoder's pw-record loop, RadioDecoder's rtlsdr.Player tap),
so there is one audio stack. Only one of them runs at a time and the mic one
never plays anything, so the microphone cannot hear the radio's speaker audio
coming back at it. Nothing decoded is written to disk.

NOT verified: an actual digit from real hardware. No keypad was played to the
microphone (silent testing only) and no DTMF transmission was on the air, so
every decoded digit so far came from synthetic audio; the real-world runs
only show that the capture paths work and stay quiet.
"""
import collections
import time

import morse as M

try:
    import numpy as np
except Exception:  # noqa: BLE001 - the app says so instead of crashing
    np = None

ROWS = (697.0, 770.0, 852.0, 941.0)
COLS = (1209.0, 1336.0, 1477.0, 1633.0)
KEYS = ("123A", "456B", "789C", "*0#D")
TONES = {KEYS[r][c]: (ROWS[r], COLS[c]) for r in range(4) for c in range(4)}

WIN_MS = 16.0              # analysis window
HOP_MS = 4.0               # step between windows
MIN_ON_MS = 30.0           # hits needed before a digit counts (standard: 40 ms must pass)
MIN_GAP_MS = 28.0          # no hit for this long ends the digit (standard: 40 ms must pass)
DOMINANCE = 4.0            # best tone of a group vs the others (power; 6 dB)
TWIST_HI = 10.0            # dB the column tone may exceed the row tone
TWIST_LO = 9.0             # dB the row tone may exceed the column tone
RATIO = 0.75               # (row + column) / all energy from BAND_LO to BAND_HI
HARMONIC = 0.12            # second harmonic vs its tone (power; -9 dB)
FREQ_TOL = 0.02            # a tone may be this far off nominal (fraction)
PHASE_MS = 8.0             # baseline the frequency is measured over
PHASE_SLACK = 0.15         # rad added to the frequency test for noise
DROP = 0.25                # a hit must reach this fraction of the digit's peak power
MIN_AMP = 25.0             # s16 amplitude below which a tone is not looked at
BAND_LO, BAND_HI = 300.0, 3600.0
SEQ_PAUSE = 2.0            # s of no digits that ends a sequence

# What the FAKE sources "hear": sequences with pauses, looped.
SAMPLE = ("*73", "5550199", "A1#")


class Detector:
    """Samples in, digits out. feed(float array at `rate`) returns the digits
    that completed their minimum duration in that chunk as [(digit, seconds
    since the first sample)]. Keeps its state between calls, so chunks may be
    any length."""

    def __init__(self, rate):
        self.rate = float(rate)
        self.n = n = max(32, int(round(rate * WIN_MS / 1000.0)))
        self.hop = hop = max(1, int(round(rate * HOP_MS / 1000.0)))
        f = np.array(ROWS + COLS)
        f2 = 2.0 * f
        self._has2 = f2 < 0.47 * rate                # harmonics that fit under Nyquist
        allf = np.concatenate((f, np.where(self._has2, f2, f)))
        t = np.arange(n)[:, None]
        self._basis = np.exp(-2j * np.pi * allf[None, :] * t / rate)
        # frequency test: compare each window with the one PHASE_MS earlier
        self._lag = lag = max(1, int(round(rate * PHASE_MS / 1000.0 / hop)))
        self._rot = np.exp(-2j * np.pi * f * lag * hop / rate)
        self._tol = 2 * np.pi * f * FREQ_TOL * lag * hop / rate + PHASE_SLACK
        self._bins_per_rad = n / (2 * np.pi * lag * hop)
        self._max_off = f * 0.016 * n / rate         # no credit beyond 1.6% off
        k = np.fft.rfftfreq(n, 1.0 / rate)
        self._band = (k >= BAND_LO) & (k <= min(BAND_HI, 0.47 * rate))
        self._min_p = (MIN_AMP * n / 2.0) ** 2
        self._hop_ms = 1000.0 * hop / rate
        self.min_hits = max(2, int(round((MIN_ON_MS - WIN_MS) / self._hop_ms)) + 3)
        self.end_miss = max(2, int(round(MIN_GAP_MS / self._hop_ms)))
        self._buf = np.zeros(0)
        self._prev = None                            # tone bins of the last window
        self._frames = 0                             # windows seen so far
        self._cand, self._hits, self._miss, self._peak = None, 0, 0, 0.0
        self._emitted = False
        self._alt, self._alt_hits = None, 0
        self.active = False                          # a reported digit is still sounding

    def feed(self, x):
        out = []
        buf = np.concatenate((self._buf, np.asarray(x, dtype=np.float64)))
        n, hop = self.n, self.hop
        if len(buf) < n:
            self._buf = buf
            return out
        nf = (len(buf) - n) // hop + 1
        fr = np.lib.stride_tricks.sliding_window_view(buf, n)[::hop][:nf]
        fr = fr - fr.mean(axis=1, keepdims=True)
        self._buf = buf[nf * hop:]
        z = fr @ self._basis                         # (nf, 16) complex
        x8 = z[:, :8]
        p = x8.real ** 2 + x8.imag ** 2
        p2 = z[:, 8:].real ** 2 + z[:, 8:].imag ** 2
        spec = np.fft.rfft(fr, axis=1)
        tot = (spec.real ** 2 + spec.imag ** 2)[:, self._band].sum(axis=1)
        lag = self._lag
        hist = x8 if self._prev is None else np.vstack((self._prev, x8))
        if len(hist) < nf + lag:
            hist = np.vstack((np.zeros((nf + lag - len(hist), 8)), hist))
        prev = hist[-nf - lag:-lag]
        self._prev = hist[-lag:].copy()
        ang = np.angle(x8 * np.conj(prev) * self._rot)
        dph = np.abs(ang)
        # how far off nominal each tone is, in DFT bins, and the share of its
        # power the nominal-frequency correlation therefore still catches
        off = np.clip(ang * self._bins_per_rad, -self._max_off, self._max_off)
        caught = np.sinc(off) ** 2
        r = np.argmax(p[:, :4], axis=1)
        c = np.argmax(p[:, 4:], axis=1)
        idx = np.arange(nf)
        pr, pc = p[idx, r], p[idx, 4 + c]
        rows, cols = p[:, :4].copy(), p[:, 4:].copy()
        rows[idx, r] = 0.0
        cols[idx, c] = 0.0
        ok = (pr >= self._min_p) & (pc >= self._min_p)
        ok &= (pr >= DOMINANCE * rows.max(axis=1)) & (pc >= DOMINANCE * cols.max(axis=1))
        ok &= (pc <= pr * 10 ** (TWIST_HI / 10.0)) & (pr <= pc * 10 ** (TWIST_LO / 10.0))
        pair = pr / caught[idx, r] + pc / caught[idx, 4 + c]
        ok &= pair >= RATIO * np.maximum(tot, 1e-9)
        ok &= (dph[idx, r] <= self._tol[r]) & (dph[idx, 4 + c] <= self._tol[4 + c])
        ok &= ~(self._has2[4 + c] & (p2[idx, 4 + c] > HARMONIC * pc))
        if ok.any() or self._cand is not None:
            for i in range(nf):
                hit = KEYS[r[i]][c[i]] if ok[i] else None
                ev = self._step(hit, pr[i] + pc[i], self._frames + i)
                if ev:
                    out.append(ev)
        self._frames += nf
        return out

    def _step(self, hit, power, frame):
        """One window through the on/off state machine. Returns (digit, t) on
        the window where a digit reaches its minimum duration."""
        t = frame * self.hop / self.rate
        if hit is not None and hit == self._cand:
            if power < DROP * self._peak:
                hit = None                           # the tail of a tone, not the tone
            else:
                self._hits += 1
                self._miss = 0
                self._alt = None
                self._peak = max(self._peak, power)
                if not self._emitted and self._hits >= self.min_hits:
                    self._emitted = self.active = True
                    return (hit, t - (self._hits - 1) * self.hop / self.rate)
                return None
        if self._cand is not None:
            self._miss += 1
            if self._miss >= self.end_miss:
                self._cand, self._emitted, self.active = None, False, False
        if hit is None:
            return None
        if self._cand is None:
            self._cand, self._hits, self._miss, self._peak = hit, 1, 0, power
            self._alt = None
        elif hit == self._alt:                       # another digit is taking over
            self._alt_hits += 1
            if self._alt_hits >= 3:
                self._cand, self._hits, self._miss, self._peak = hit, self._alt_hits, 0, power
                self._emitted, self.active, self._alt = False, False, None
        else:
            self._alt, self._alt_hits = hit, 1
        return None


def decode(pcm, rate):
    """s16 little-endian mono bytes -> the digits in them, as one string."""
    d = Detector(rate)
    x = np.frombuffer(pcm[:len(pcm) & ~1], dtype="<i2")
    return "".join(k for k, _ in d.feed(x) + d.feed(np.zeros(d.n * 4)))


def synth(digits, rate=16000, on_ms=80.0, off_ms=80.0, amp=4000.0, twist_db=0.0,
          noise=0.0, freq_err=0.0, lead_ms=300.0, seed=1):
    """Touch tones as s16 mono bytes at `rate`. amp = each tone's amplitude
    (the column tone is twist_db louder), noise = rms of added white noise,
    freq_err = fractional frequency error on both tones, ' ' in `digits` = a
    SEQ_PAUSE-long silence. Used by FAKE mode and the tests."""
    parts = [np.zeros(int(rate * lead_ms / 1000.0))]
    for ch in digits:
        if ch == " ":
            parts.append(np.zeros(int(rate * (SEQ_PAUSE + 0.5))))
            continue
        lo, hi = TONES[ch]
        t = np.arange(int(rate * on_ms / 1000.0)) / float(rate)
        tone = amp * np.sin(2 * np.pi * lo * (1 + freq_err) * t) \
            + amp * 10 ** (twist_db / 20.0) * np.sin(2 * np.pi * hi * (1 + freq_err) * t)
        ramp = min(len(t) // 4, max(1, int(rate * 0.002)))      # 2 ms edges, as a keypad has
        env = np.ones(len(t))
        env[:ramp] = np.linspace(0, 1, ramp)
        env[-ramp:] = np.linspace(1, 0, ramp)
        parts += [tone * env, np.zeros(int(rate * off_ms / 1000.0))]
    parts.append(np.zeros(int(rate * lead_ms / 1000.0)))
    x = np.concatenate(parts)
    if noise:
        x = x + np.random.default_rng(seed).normal(0.0, noise, len(x))
    return np.clip(x, -32768, 32767).astype("<i2").tobytes()


class _Tones:
    """The digit log shared by both sources: feed() takes the source's s16
    audio at self.in_rate, runs the Detector, and keeps

        digits    the sequence being dialled right now (a growing string)
        history   [(clock "HH:MM:SS" when it began, digits)] of finished ones

    A sequence is finished by SEQ_PAUSE seconds without a digit."""

    def _tones_init(self):
        self.digits = ""
        self.history = collections.deque(maxlen=50)
        self.tone_on = False
        self._det = None
        self._tbuf = bytearray()
        self._began = ""               # clock time the open sequence started
        self._last_digit = 0.0         # time.time() of the open sequence's last tone
        self._heard = 0.0              # seconds of audio fed so far
        self._last_heard = 0.0         # ._heard at the open sequence's last tone
        if np is None:
            self.err = "touch tones need numpy"

    def feed(self, pcm):
        self._tbuf += pcm
        if len(self._tbuf) < int(self.in_rate * 0.1) * 2:       # work in >= 0.1 s pieces
            return
        data, self._tbuf = bytes(self._tbuf[:len(self._tbuf) & ~1]), bytearray()
        x = np.frombuffer(data, dtype="<i2").astype(np.float64)
        if self._det is None or self._det.rate != self.in_rate:
            self._det = Detector(self.in_rate)
        got = self._det.feed(x)
        rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
        with self._lock:
            self.level = rms
            self.on = self.tone_on = self._det.active
            if self.digits and not got and self._heard - self._last_heard >= SEQ_PAUSE:
                self._close()                       # the pause, measured in audio
            self._heard += len(x) / float(self.in_rate)
            for k, _ in got:
                if not self.digits:
                    self._began = time.strftime("%H:%M:%S")
                self.digits += k
            if got or self._det.active:
                self._last_digit, self._last_heard = time.time(), self._heard

    def finish(self):
        with self._lock:
            self._close()

    def _close(self):
        if self.digits:
            self.history.append((self._began, self.digits))
            self.digits = ""

    def clear(self):
        with self._lock:
            self.digits = ""
            self.history.clear()

    def tone_status(self):
        with self._lock:
            if self.digits and time.time() - self._last_digit >= SEQ_PAUSE + 1.0:
                self._close()                       # the audio stopped coming
            return {"digits": self.digits, "history": list(self.history),
                    "level": self.level, "on": self.tone_on, "err": self.err}

    def _fake_tones(self, rate):
        """FAKE sources: SAMPLE as real audio, in real time, through feed()."""
        pcm = synth(" ".join(SAMPLE) + " ", rate, noise=150.0)
        step = rate // 10 * 2
        i = 0
        while not self._stop:
            self.feed(pcm[i:i + step])
            i = i + step if i + step < len(pcm) else 0
            time.sleep(0.1)


class MicTones(_Tones, M.MicDecoder):
    """Touch tones from the microphone: MicDecoder's capture (pw-record or
    arecord, 16 kHz mono), this module's feed()."""

    def __init__(self):
        M.MicDecoder.__init__(self)
        self.in_rate = M.RATE
        self.source = "mic"
        self.player = None
        self._tones_init()

    def start(self):
        if self.err:
            return
        if self.fake:
            import threading
            threading.Thread(target=self._fake_tones, args=(self.in_rate,), daemon=True).start()
            return
        M.MicDecoder.start(self)

    def status(self):
        if self._proc and self._proc.poll() is not None and not self.err:
            self.err = "the microphone stopped"
        st = self.tone_status()
        st["silent"] = False
        return st


class RadioTones(_Tones, M.RadioDecoder):
    """Touch tones from the RTL-SDR: RadioDecoder's dongle handling (status,
    claim, Player + tap, worker thread), tuned to narrow FM instead of CW, and
    the audio goes to this module's feed() untouched."""

    START_MHZ = 146.52                 # 2m FM calling frequency
    BAND_KEYS = ("2m", "70cm")

    def __init__(self):
        M.RadioDecoder.__init__(self)
        self.source = "radio"
        self._tones_init()

    def start(self):
        if self.err:
            return
        M.RadioDecoder.start(self)

    def tune_to(self, mhz):
        """Any frequency the dongle reaches: the band that holds it decides the
        demodulator (narrow FM on the ham bands and in free tune)."""
        p = self.player
        if p.set_freq(mhz):
            self.in_rate = p.rate

    def next_band(self):
        keys = list(self.BAND_KEYS)
        cur = self.player.band["key"]
        key = keys[(keys.index(cur) + 1) % len(keys)] if cur in keys else keys[0]
        self.player.set_band(M.rtlsdr.BANDS.index(M.rtlsdr.band(key)))
        self.in_rate = self.player.rate

    def adapt(self, data, rate):       # the detector takes the radio's audio as it is
        return data

    def _fake_pcm(self):
        return synth(" ".join(SAMPLE) + " ", self.in_rate, noise=150.0)

    def status(self):
        st = self.tone_status()
        st["silent"] = self.silent()
        return st
