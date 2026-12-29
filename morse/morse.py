#!/usr/bin/env python3
"""morse: International Morse code -- play it, key it, and decode it from the mic.

Three ways to use it (the GUI picks one; this module is the engine):
  PLAY    type text, hear it as tones, watch the dits and dahs
  KEY     tap it in on the keyboard (see the note on timing below)
  DECODE  listen on the microphone and read the code back as text

Timing is standard PARIS timing, set by words-per-minute: one "unit" is
1200/wpm milliseconds. A dit is 1 unit on, a dah 3; the gap inside a letter is
1 unit, between letters 3, between words 7. Default 20 WPM (MORSE_WPM).

The decoder is pure and lives here (decode_from_durations): give it a list of
signed millisecond runs -- positive = tone on, negative = silence -- and it
returns text, classifying each run against the unit time. PLAY's timeline and
the mic's envelope both feed the SAME decoder, so the selftest can prove it
with a canned pattern and no microphone.

Honest limitations (see the GUI's help too):
  * The cp0 keyboard reports key-DOWN only, never key-up, so a real straight
    key (hold = tone) is impossible. KEY mode is therefore a paddle: one key
    is a dit, another a dah, and the gap since your last tap decides when a
    letter or word ends. It is documented as such, not faked as a straight key.
  * DECODE needs a working microphone (pw-record or arecord). Headless / FAKE
    there is no mic; the engine still runs on canned durations.

RADIO (RadioDecoder) is DECODE with the RTL-SDR dongle as the ear instead of
the mic: rtlsdr.Player on the 40m/20m ham bands in LSB/USB turns a CW carrier
into an audio beep, and that audio goes through the same envelope decoder the
mic uses (MicDecoder.feed). Optional: no dongle, nothing changes.
"""
import collections
import os
import shutil
import subprocess
import sys
import threading
import time

_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

try:                               # optional: the RTL-SDR as a second ear
    import rtlsdr
except Exception:  # noqa: BLE001
    rtlsdr = None

DEFAULT_WPM = 20
TONE_FREQ = 700            # a comfortable CW sidetone

# International Morse. Letters, digits, and the common punctuation/prosigns.
MORSE = {
    "A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.",
    "G": "--.", "H": "....", "I": "..", "J": ".---", "K": "-.-", "L": ".-..",
    "M": "--", "N": "-.", "O": "---", "P": ".--.", "Q": "--.-", "R": ".-.",
    "S": "...", "T": "-", "U": "..-", "V": "...-", "W": ".--", "X": "-..-",
    "Y": "-.--", "Z": "--..",
    "0": "-----", "1": ".----", "2": "..---", "3": "...--", "4": "....-",
    "5": ".....", "6": "-....", "7": "--...", "8": "---..", "9": "----.",
    ".": ".-.-.-", ",": "--..--", "?": "..--..", "'": ".----.", "!": "-.-.--",
    "/": "-..-.", "(": "-.--.", ")": "-.--.-", "&": ".-...", ":": "---...",
    ";": "-.-.-.", "=": "-...-", "+": ".-.-.", "-": "-....-", "_": "..--.-",
    '"': ".-..-.", "@": ".--.-.",
}
FROM_CODE = {v: k for k, v in MORSE.items()}


def unit_ms(wpm):
    """PARIS timing: one unit in milliseconds for a given words-per-minute."""
    return 1200.0 / max(1, wpm)


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def mode():
    return "sample" if _fake() else "real"


def setting_wpm():
    raw = cp0.setting("MORSE_WPM", DEFAULT_WPM) if cp0 is not None \
        else os.environ.get("CP0_MORSE_WPM", DEFAULT_WPM)
    try:
        return max(5, min(60, int(raw)))
    except (TypeError, ValueError):
        return DEFAULT_WPM


# ---------------------------------------------------------------- encode
def encode_char(c):
    """The dot/dash code for one character, or '' if unsupported."""
    return MORSE.get(c.upper(), "")


def encode_text(text):
    """Text -> a spaced code string, e.g. 'SOS' -> '... --- ...'. Words are
    separated by ' / '. Unsupported characters are dropped."""
    words = []
    for word in text.strip().upper().split():
        codes = [MORSE[c] for c in word if c in MORSE]
        if codes:
            words.append(" ".join(codes))
    return " / ".join(words)


def timeline(text, unit=1.0):
    """Text -> a list of signed durations in units: +on for a dit(1)/dah(3),
    -off for the gaps (1 within a letter, 3 between letters, 7 between words).
    Multiply by unit_ms(wpm) for milliseconds. This is exactly what PLAY emits
    and what, fed back through decode_from_durations, must reproduce the text."""
    out = []
    words = [w for w in text.strip().upper().split() if any(c in MORSE for c in w)]
    for wi, word in enumerate(words):
        if wi:
            out.append(-7 * unit)                      # word gap
        letters = [c for c in word if c in MORSE]
        for li, c in enumerate(letters):
            if li:
                out.append(-3 * unit)                  # letter gap
            code = MORSE[c]
            for ei, el in enumerate(code):
                if ei:
                    out.append(-1 * unit)              # intra-letter gap
                out.append((3 if el == "-" else 1) * unit)
    return out


# ---------------------------------------------------------------- decode
def decode_from_durations(durations, unit, dot_dash=2.0, letter_gap=2.0, word_gap=5.0):
    """Signed millisecond runs (+on, -off) -> text. `unit` is the unit length in
    the SAME ms; a tone shorter than dot_dash units is a dit, longer a dah; an
    off gap of letter_gap..word_gap units ends a letter, >= word_gap a word.
    Robust to leading/trailing silence. Unknown codes decode to '?'."""
    out, code = [], ""

    def flush_letter():
        nonlocal code
        if code:
            out.append(FROM_CODE.get(code, "?"))
            code = ""

    for d in durations:
        if d == 0:
            continue
        units = abs(d) / unit if unit else 0
        if d > 0:                                       # tone on
            code += "-" if units >= dot_dash else "."
        else:                                           # silence
            if units >= word_gap:
                flush_letter()
                if out and out[-1] != " ":
                    out.append(" ")
            elif units >= letter_gap:
                flush_letter()
            # else: gap within a letter, keep accumulating
    flush_letter()
    return "".join(out).strip()


def decode_code_string(spaced):
    """A spaced code string ('... --- ...' or with ' / ' words) -> text. The
    inverse of encode_text; handy for KEY mode, where we build codes directly."""
    out = []
    for word in spaced.strip().split(" / "):
        chars = [FROM_CODE.get(tok, "?") for tok in word.split() if tok]
        if chars:
            out.append("".join(chars))
    return " ".join(out)


def estimate_unit(durations):
    """Guess the unit length (ms) from signed runs: the shortest tone-on run is
    about one dit. Falls back to 0 if there are no tones."""
    ons = [abs(d) for d in durations if d > 0]
    return float(min(ons)) if ons else 0.0


# ---------------------------------------------------------------- audio out
def play_text(text, wpm=DEFAULT_WPM, freq=TONE_FREQ):
    """Play `text` as Morse tones, blocking for its duration. In FAKE/headless
    mode it makes no sound and just returns the timeline length in seconds.
    Returns the total duration in seconds."""
    u = unit_ms(wpm)
    tl = timeline(text, unit=1.0)
    total_ms = sum(abs(d) for d in tl) * u
    if _fake() or cp0 is None or getattr(cp0, "HEADLESS", False):
        return total_ms / 1000.0
    rate = 48000
    import math
    import struct
    buf = bytearray()
    for d in tl:
        n = int(rate * abs(d) * u / 1000.0)
        if d > 0:
            for i in range(n):
                env = min(1.0, i / 120.0, (n - i) / 120.0)   # click-free edges
                buf += struct.pack("<f", 0.4 * env * math.sin(2 * math.pi * freq * i / rate))
        else:
            buf += b"\x00\x00\x00\x00" * n
    try:
        p = subprocess.Popen(
            ["pw-cat", "--playback", "--raw", "--format", "f32", "--rate", str(rate),
             "--channels", "1", "-"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        p.stdin.write(bytes(buf))
        p.stdin.close()
        p.wait(timeout=total_ms / 1000.0 + 2)
    except Exception:  # noqa: BLE001
        pass
    return total_ms / 1000.0


# ---------------------------------------------------------------- mic decode
RATE = 16000
FRAME = 160                # 10 ms frames


def _record_cmd(rate=RATE):
    if shutil.which("pw-record"):
        # --raw matters: to stdout, pw-record otherwise writes an AU file
        # (header + big-endian samples), which feed() would read as noise.
        return ["pw-record", "--raw", "--format", "s16", "--rate", str(rate),
                "--channels", "1", "-"]
    if shutil.which("arecord"):
        return ["arecord", "-q", "-f", "S16_LE", "-r", str(rate), "-c", "1", "-t", "raw", "-"]
    return None


class MicDecoder:
    """Real microphone CW decoder: capture PCM, make a crude energy envelope,
    threshold it adaptively, measure on/off run lengths and feed them to
    decode_from_durations as they complete. FAKE/headless: inert (no mic); the
    selftest exercises the pure decoder with canned durations instead."""

    def __init__(self, wpm=DEFAULT_WPM):
        self.fake = _fake()
        self.wpm = wpm
        self.text = ""
        self.level = 0.0
        self.on = False
        self.err = ""
        self._runs = []            # signed ms runs since the last letter flush
        self._proc = None
        self._lock = threading.Lock()
        self._stop = False
        self._pcm = bytearray()    # input not yet cut into frames
        self._noise = 200.0        # running noise floor estimate
        self._cur, self._run_ms = None, 0.0

    def start(self):
        if self.fake:
            self.err = "no microphone (headless)"
            return
        cmd = _record_cmd()
        if not cmd:
            self.err = "no pw-record or arecord on this device"
            return
        try:
            self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL)
        except Exception as e:  # noqa: BLE001
            self.err = "mic start failed: %s" % e
            return
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while not self._stop and self._proc:
            raw = self._proc.stdout.read(FRAME * 2)
            if not raw or len(raw) < FRAME * 2:
                break
            self.feed(raw)
        self.finish()

    def feed(self, pcm):
        """The decoder's one input: s16 little-endian mono at RATE, any length.
        Cuts it into 10 ms frames, thresholds each frame's level against a
        running noise floor, and turns the on/off runs into text. The mic loop
        and the radio both call this."""
        import struct
        frame_ms = 1000.0 * FRAME / RATE
        u = unit_ms(self.wpm)
        self._pcm += pcm
        while len(self._pcm) >= FRAME * 2:
            raw, self._pcm = bytes(self._pcm[:FRAME * 2]), self._pcm[FRAME * 2:]
            vals = struct.unpack("<%dh" % FRAME, raw)
            rms = (sum(v * v for v in vals) / len(vals)) ** 0.5
            noise = self._noise = 0.99 * self._noise + 0.01 * min(rms, self._noise * 1.5)
            on = rms > max(noise * 3.0, 400.0)
            with self._lock:
                self.level = rms
                self.on = on
            state = "on" if on else "off"
            if self._cur is None:
                self._cur, self._run_ms = state, frame_ms
            elif state == self._cur:
                self._run_ms += frame_ms
            else:
                self._commit_run(self._cur, self._run_ms, u)
                self._cur, self._run_ms = state, frame_ms

    def finish(self):
        """End of input: close the run in progress and decode what is left."""
        u = unit_ms(self.wpm)
        if self._cur:
            self._commit_run(self._cur, self._run_ms, u)
            self._cur = None
        self._flush(u, final=True)

    def _commit_run(self, state, ms, u):
        with self._lock:
            self._runs.append(ms if state == "on" else -ms)
            # a long silence ends the word -> decode what we have
            if state == "off" and ms >= 5 * u:
                self._flush(u)

    def _flush(self, u, final=False):
        if not self._runs:
            return
        txt = decode_from_durations(self._runs, u)
        if txt:
            self.text = (self.text + " " + txt).strip() if self.text else txt
        self._runs = []

    def status(self):
        with self._lock:
            return {"text": self.text, "level": self.level, "on": self.on,
                    "err": self.err, "mode": mode()}

    def stop(self):
        self._stop = True
        if self._proc:
            try:
                self._proc.terminate()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------- radio decode
CW_BANDS = (("40m", 7.03), ("20m", 14.06))     # band key, where CW lives (MHz)
RADIO_SAMPLE = "CQ CQ DE CP0 K"                # what the FAKE radio sends
PITCH_LO, PITCH_HI = 300.0, 2800.0             # where a CW beep can sit in the SSB audio


def synth_cw(text, wpm=DEFAULT_WPM, rate=12000, freq=650.0, noise=600.0):
    """`text` as keyed-tone audio the way the radio would deliver it: s16 mono
    bytes at `rate`, a `freq` Hz beep over receiver hiss, with a word gap on
    each end. FAKE mode and the selftest push this through the radio's tap."""
    import numpy as np
    u = unit_ms(wpm) / 1000.0
    key = [np.zeros(int(rate * 8 * u))]
    for d in timeline(text):
        key.append(np.full(int(rate * abs(d) * u), 1.0 if d > 0 else 0.0))
    key.append(np.zeros(int(rate * 8 * u)))
    key = np.concatenate(key)
    t = np.arange(len(key)) / float(rate)
    x = 5000.0 * key * np.sin(2 * np.pi * freq * t) \
        + np.random.default_rng(1).normal(0.0, noise, len(key))
    return np.clip(x, -32768, 32767).astype("<i2").tobytes()


class RadioDecoder(MicDecoder):
    """CW from the RTL-SDR: Player audio -> the same decoder as the mic.

    The Player's tap (relay thread) only queues bytes. A worker thread adapts
    them to what MicDecoder.feed expects and nothing more:
      1. finds the beep's pitch (FFT peak between 300 and 2800 Hz) -> .pitch
         (to the nearest 3 Hz; None after 2 s without a clear tone)
      2. band-passes ~+-60 Hz around it, because SSB audio is several kHz of
         hiss and the decoder's level detector is broadband
      3. resamples the radio's rate (12 kHz) to the decoder's 16 kHz
      4. scales it so the hiss sits just under the decoder's fixed threshold
    Tone timing and text come from the existing decoder.

    FAKE: the Player makes no audio, so a thread plays synth_cw() into the same
    tap in real time. Needs numpy (on the device; without it .err says so).

    UNTESTED ON HARDWARE: real rtl_fm SSB audio (levels, drift, how close the
    1 kHz tuning step lands a station) has only been simulated."""

    START_MHZ = CW_BANDS[0][1]     # where start() tunes first

    def __init__(self, wpm=DEFAULT_WPM):
        super().__init__(wpm)
        self.fake = _fake() or bool(rtlsdr and rtlsdr.FAKE)
        self.player = None
        self.pitch = None              # Hz of the beep being followed, or None
        self.in_rate = 12000
        self._q = collections.deque()
        self._last_at = 0.0
        self._claimed = False
        self._reset_dsp()

    def _reset_dsp(self):
        self._odd = b""                # half a sample left over from the last chunk
        self._hist = None              # recent audio for the pitch FFT
        self._since_fft = 0
        self._pitch_age = 0
        self._f0 = 700.0               # band-pass centre: last clear pitch
        self._ph = 0.0
        self._ztail = None
        self._rs_pos, self._rs_last = 0.0, 0.0
        self._floor = collections.deque(maxlen=500)    # 5 s of 10 ms frame levels
        self._flo_rem = None

    # -- dongle
    def start(self):
        if rtlsdr is None:
            self.err = "no sdr support installed"
            return
        try:
            import numpy  # noqa: F401
        except Exception:  # noqa: BLE001
            self.err = "radio decode needs numpy"
            return
        st = rtlsdr.status()
        if not st["usable"]:
            self.err = (st["hint"] or "dongle unavailable").lower()
            return
        who = rtlsdr.claim("morse")
        if who:
            self.err = "dongle busy: %s is using it" % who
            return
        self._claimed = True
        self.player = rtlsdr.Player()
        self.player.tap = self._tap
        self.tune_to(self.START_MHZ)
        self._last_at = time.time()
        threading.Thread(target=self._work, daemon=True).start()
        self.player.play()
        if self.fake:
            threading.Thread(target=self._fake_feed, daemon=True).start()

    def stop(self):
        self._stop = True
        if self.player is not None:
            self.player.stop()
        if self._claimed:
            rtlsdr.kill_all()
            rtlsdr.release()
            self._claimed = False

    # -- tuning
    def tune_to(self, mhz):
        """Go to a frequency: the 40m or 20m band if it is inside one, else
        free tune switched to USB with a 1 kHz step (any HF CW segment)."""
        p = self.player
        for key, _ in CW_BANDS:
            b = rtlsdr.band(key)
            if b["lo"] <= mhz <= b["hi"]:
                p.set_band(rtlsdr.BANDS.index(b))
                p.freq = round(mhz, 4)
                break
        else:
            p.set_band(rtlsdr.BANDS.index(rtlsdr.band("free")))
            for _ in rtlsdr.FREE_MODES:
                if p.band["mode"] != "usb":
                    p.cycle_mode()
            for _ in rtlsdr.FREE_STEPS:
                if p.band["fine"] != 0.001:
                    p.cycle_step()
            p.freq = round(max(p.band["lo"], min(p.band["hi"], mhz)), 4)
        self.in_rate = rtlsdr.fm_cmd(p.band, p.freq)[1]

    def next_band(self):
        keys = [k for k, _ in CW_BANDS]
        cur = self.player.band["key"]
        i = (keys.index(cur) + 1) % len(keys) if cur in keys else 0
        b = rtlsdr.band(keys[i])
        self.player.set_band(rtlsdr.BANDS.index(b))
        if self.player.freq == b["start"]:          # first visit: go to the CW end
            self.player.freq = CW_BANDS[i][1]
        self.in_rate = rtlsdr.fm_cmd(b, self.player.freq)[1]

    def silent(self):
        """Radio should be playing but no audio has come for a while."""
        return bool(self.player) and not self.fake and time.time() - self._last_at > 3.0

    # -- audio in
    def _tap(self, data):              # relay thread: quick, never raises
        self._last_at = time.time()
        self._q.append(data)

    def _fake_pcm(self):
        return synth_cw(RADIO_SAMPLE, self.wpm, self.in_rate)

    def _fake_feed(self):
        pcm = self._fake_pcm()
        step = self.in_rate // 10 * 2              # 0.1 s of s16
        i = 0
        while not self._stop:
            self._tap(pcm[i:i + step])
            i = i + step if i + step < len(pcm) else 0
            time.sleep(0.1)

    def _work(self):
        while not self._stop:
            try:
                self.drain()
            except Exception as e:  # noqa: BLE001 - say so instead of dying silently
                self.err = "radio decode failed: %s" % e
                return
            time.sleep(0.05)

    def drain(self):
        """Run everything the tap has queued through adapt() into feed()."""
        while self._q:
            data = self._odd + self._q.popleft()
            cut = len(data) & ~1
            data, self._odd = data[:cut], data[cut:]
            self.feed(self.adapt(data, self.in_rate))

    def adapt(self, data, rate):
        """Radio audio (s16 mono at `rate`) -> what feed() takes (s16 at RATE)."""
        import numpy as np
        x = np.frombuffer(data, dtype="<i2").astype(np.float64)
        if not len(x):
            return b""
        # 1. pitch: strongest narrow peak in the last third of a second
        nfft = 4096
        self._hist = x[-nfft:] if self._hist is None else np.concatenate((self._hist, x))[-nfft:]
        self._since_fft += len(x)
        self._pitch_age += len(x)
        if self._pitch_age > 2 * rate:
            self.pitch = None                       # nothing clear for 2 s
        if len(self._hist) == nfft and self._since_fft >= rate // 10:
            self._since_fft = 0
            spec = np.abs(np.fft.rfft(self._hist * np.hanning(nfft)))
            lo, hi = int(PITCH_LO * nfft / rate), int(PITCH_HI * nfft / rate)
            k = lo + int(np.argmax(spec[lo:hi]))
            if spec[k] > 8.0 * np.median(spec[lo:hi]):
                self._f0 = self.pitch = k * rate / float(nfft)
                self._pitch_age = 0                 # (hiss only: keep the old centre)
        # 2. band-pass at _f0: mix down, 8 ms boxcar, mix back up
        w = 2 * np.pi * self._f0 / rate
        ph = self._ph + w * np.arange(len(x))
        self._ph = float((ph[-1] + w) % (2 * np.pi))
        box = max(1, int(rate * 0.008))
        if self._ztail is None or len(self._ztail) != box:
            self._ztail = np.zeros(box, dtype=complex)
        z = np.concatenate((self._ztail, x * np.exp(-1j * ph)))
        self._ztail = z[-box:]
        c = np.cumsum(z)
        y = 2.0 * np.real((c[box:] - c[:-box]) / box * np.exp(1j * ph))
        # 3. resample rate -> RATE, linear, continuous across chunks
        buf = np.concatenate(([self._rs_last], y))
        pos = np.arange(self._rs_pos, len(buf) - 1, rate / float(RATE))
        out = np.interp(pos, np.arange(len(buf)), buf)
        self._rs_pos = (pos[-1] + rate / float(RATE) - (len(buf) - 1)) if len(pos) else \
            self._rs_pos - (len(buf) - 1)
        self._rs_last = float(y[-1])
        # 4. level: put the hiss (20th percentile frame level) at 120, so the
        #    decoder's "3x noise, at least 400" threshold is about 3.5x the hiss
        fr = out if self._flo_rem is None else np.concatenate((self._flo_rem, out))
        n = len(fr) // FRAME
        self._flo_rem = fr[n * FRAME:]
        if n:
            self._floor.extend(np.sqrt(np.mean(fr[:n * FRAME].reshape(n, FRAME) ** 2, axis=1)))
        floor = float(np.percentile(self._floor, 20)) if self._floor else 0.0
        gain = min(200.0, 120.0 / floor) if floor > 0 else 1.0
        return np.clip(out * gain, -32768, 32767).astype("<i2").tobytes()

    def status(self):
        st = super().status()
        st["pitch"] = self.pitch
        st["silent"] = self.silent()
        return st


# ---------------------------------------------------------------- sample
SAMPLE_TEXT = "SOS HELLO"


def sample_durations(wpm=DEFAULT_WPM):
    """The canned on/off pattern for SAMPLE_TEXT in milliseconds, as a mic would
    (roughly) see it. Drives DECODE in FAKE mode and the selftest."""
    u = unit_ms(wpm)
    return [round(d * u) for d in timeline(SAMPLE_TEXT, unit=1.0)]


if __name__ == "__main__":
    print("encode:", encode_text(SAMPLE_TEXT))
    durs = sample_durations()
    print("decode:", decode_from_durations(durs, unit_ms(DEFAULT_WPM)))
