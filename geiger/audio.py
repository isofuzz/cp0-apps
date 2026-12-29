"""audio.py: a genuinely good Geiger "click", paced to live count events.

A real rate-meter clicks once per detected particle, so the clicking RATE is the
reading: sparse ticks = low, a dense crackle = hot. The companion MTools app
(github.com/Kasiin/Cardputer-Zero-Geiger-Counter) ships no sound at all, so this
is synthesised from scratch: a short filtered-noise impulse with a little
resonant body and a fast decay -- the crisp "tick" of a GM-tube speaker -- with
slight per-click variation so a burst doesn't sound like a machine gun.

Design mirrors the house audio pattern in apps/sonify/engine.py: ONE persistent
`pw-cat --playback --format f32` stream, fed by a daemon thread that writes
real-time mono audio and mixes in a click whenever one is triggered. Exactly one
subprocess regardless of click rate; click() never blocks the UI; close() tears
it all down. Best effort: headless (cp0-app test / cp0-preview) or CP0_NO_AUDIO=1
-> silent no-op, but click() still counts so logic stays testable.

The waveform maths (make_click) is pure and unit-testable without any audio
device:  python3 audio.py selftest
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_SDK = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "..", "sdk", "python"))
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

import cp0

RATE = 22050                 # mono playback rate
CHUNK = 256                  # ~11.6 ms per feeder write (keeps latency low)
CLICK_MS = 14                # click length
PALETTE = 6                  # number of pre-rendered click variants


def make_click(rate=RATE, freq=2100.0, decay_ms=4.0, length_ms=CLICK_MS, seed=0):
    """Synthesise one GM-tube click as a float32 array in [-1, 1].

    A fast-attack, fast-decay transient: a noise 'spark' plus a damped resonant
    body (fundamental + a brighter partial), peak-normalised to ~0.8. Pure maths
    (numpy), no audio device, so it unit-tests headlessly."""
    import numpy as np
    n = max(1, int(rate * length_ms / 1000.0))
    t = np.arange(n) / rate
    dk = decay_ms / 1000.0
    rng = np.random.RandomState(seed & 0x7fffffff)
    body = (np.sin(2 * np.pi * freq * t) * np.exp(-t / (dk * 1.3))
            + 0.4 * np.sin(2 * np.pi * freq * 2.1 * t) * np.exp(-t / (dk * 0.6)))
    spark = (rng.rand(n) * 2 - 1) * np.exp(-t / (dk * 0.3))   # the sharp onset
    w = 0.55 * body + 0.5 * spark
    a = max(1, int(rate * 0.0003))                            # 0.3 ms attack ramp
    w[:a] *= np.linspace(0.0, 1.0, a)
    peak = float(np.max(np.abs(w))) or 1.0
    return (w / peak * 0.8).astype(np.float32)


def write_wav(path, rate=RATE, **kw):
    """Save one representative click as a 16-bit WAV (an auditionable asset)."""
    import wave
    import numpy as np
    w = make_click(rate=rate, **kw)
    pcm = (np.clip(w, -1, 1) * 32767).astype("<i2").tobytes()
    with wave.open(path, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(pcm)
    return path


class Clicker:
    """Plays a click per call, paced to whenever you call click(). One persistent
    PipeWire stream fed by a background thread; silent + non-blocking when there's
    no audio device."""

    def __init__(self, rate=RATE):
        self.rate = rate
        self.count = 0                       # clicks requested (for headless tests)
        self._want = (not cp0.HEADLESS) and os.environ.get("CP0_NO_AUDIO") != "1"
        self._proc = None
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._tail = None                    # numpy float32 ring of queued audio
        self._palette = []

    def open(self):
        self.count = 0
        if not self._want:
            return
        try:
            import numpy as np
            import subprocess
            self._palette = [make_click(self.rate,
                                        freq=1700 + i * 170,
                                        decay_ms=3.2 + 0.5 * (i % 3),
                                        seed=i + 1) for i in range(PALETTE)]
            self._tail = np.zeros(CHUNK + len(self._palette[0]) + 4, dtype=np.float32)
            self._proc = subprocess.Popen(
                ["pw-cat", "--playback", "--format", "f32",
                 "--rate", str(self.rate), "--channels", "1", "-"],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
        except Exception:  # noqa: BLE001 - no PipeWire/numpy -> stay silent
            self._proc = None
            return
        self._thread = threading.Thread(target=self._feed, daemon=True)
        self._thread.start()

    def _feed(self):
        import numpy as np
        next_t = time.monotonic()
        step = CHUNK / self.rate
        while not self._stop.is_set():
            with self._lock:
                out = self._tail[:CHUNK].copy()
                self._tail[:-CHUNK] = self._tail[CHUNK:]
                self._tail[-CHUNK:] = 0.0
            np.clip(out, -1.0, 1.0, out=out)
            try:
                self._proc.stdin.write(out.tobytes())
            except (BrokenPipeError, ValueError, OSError):
                break
            next_t += step                   # pace to real time, keep latency low
            dt = next_t - time.monotonic()
            if dt > 0:
                time.sleep(dt)
            else:
                next_t = time.monotonic()

    def click(self):
        """Queue one click to sound as soon as possible (within ~1 chunk)."""
        self.count += 1
        if self._proc is None or self._tail is None:
            return
        import numpy as np
        w = self._palette[np.random.randint(len(self._palette))]
        with self._lock:
            self._tail[:len(w)] += w

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=0.5)
        if self._proc is not None:
            for fn in (lambda: self._proc.stdin.close(), self._proc.terminate):
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass
            self._proc = None


# ---------------------------------------------------------------- selftest
def selftest():
    import numpy as np
    w = make_click(seed=1)
    assert w.dtype == np.float32 and 0.5 < float(np.max(np.abs(w))) <= 0.8001, float(np.max(np.abs(w)))
    assert abs(w[0]) < 0.05, "click should start near zero (soft attack)"
    assert abs(w[-1]) < 0.1, "click should decay to near-silence"
    # different seeds give different waveforms (natural per-click variation)
    assert not np.array_equal(make_click(seed=1), make_click(seed=2))
    # headless Clicker is a silent no-op that still counts
    c = Clicker()
    c.open()
    c.click(); c.click()
    assert c.count == 2 and c._proc is None
    c.close()
    print("audio selftest OK")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        selftest()
    elif len(sys.argv) > 2 and sys.argv[1] == "wav":
        print(write_wav(sys.argv[2]))
