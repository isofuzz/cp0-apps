"""reactive: what makes the visuals move.

A Reactive produces, each frame, a `level` (0..1 loudness/energy) and a `tilt`
(tx, ty in -1..1). Patterns read these from ctx, so the same visual can pulse to
a built-in beat, to the mic, or to how you tip the Cardputer.

Modes (what drives `level`):
  beat   a smooth synthetic pulse -- always works, needs no hardware
  audio  the microphone's loudness (RMS), so visuals react to sound/music
  tilt   level follows how far the device is tipped

Tilt itself always comes from the IMU when present (and in headless/FAKE the
IMU helper returns a gentle wobble), so grid/rings lean as you move the device.
Nothing here writes to disk.
"""
import math
import os
import subprocess
import time

try:
    import numpy as np
except Exception:  # noqa: BLE001
    np = None

try:
    import imu_read
except Exception:  # noqa: BLE001
    imu_read = None

MODES = ["beat", "audio", "tilt"]
_HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

# mic capture: low rate mono, enough for a loudness meter
_MIC_RATE = 8000
_MIC_CMD = ["arecord", "-q", "-f", "S16_LE", "-r", str(_MIC_RATE), "-c", "1", "-t", "raw"]


class Reactive:
    def __init__(self, mode="beat"):
        self.mode = mode if mode in MODES else "beat"
        self._proc = None
        self._imu = None
        self._level = 0.0        # smoothed
        self._t0 = time.time()

    def start(self):
        if imu_read is not None:
            try:
                self._imu = imu_read.Imu()
                self._imu.start()
            except Exception:  # noqa: BLE001
                self._imu = None
        if self.mode == "audio":
            self._open_mic()
        return self

    def set_mode(self, mode):
        if mode == self.mode:
            return
        if self.mode == "audio":
            self._close_mic()
        self.mode = mode if mode in MODES else "beat"
        if self.mode == "audio":
            self._open_mic()

    # ------- mic --------------------------------------------------------
    def _open_mic(self):
        if _HEADLESS or np is None:
            return
        try:
            self._proc = subprocess.Popen(_MIC_CMD, stdout=subprocess.PIPE,
                                           stderr=subprocess.DEVNULL, bufsize=0)
            os.set_blocking(self._proc.stdout.fileno(), False)
        except Exception:  # noqa: BLE001
            self._proc = None

    def _close_mic(self):
        if self._proc:
            try:
                self._proc.terminate()
            except Exception:  # noqa: BLE001
                pass
            self._proc = None

    def _mic_level(self):
        if not self._proc:
            return 0.0
        try:
            raw = self._proc.stdout.read(4096)
        except Exception:  # noqa: BLE001
            raw = None
        if not raw or len(raw) < 2:
            return self._level
        if len(raw) % 2:
            raw = raw[:-1]
        samples = np.frombuffer(raw, dtype="<i2").astype("float32")
        rms = float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0
        # ~0..32768 -> 0..1 with a gentle curve so normal speech reads mid-range
        return min(1.0, (rms / 6000.0) ** 0.6)

    # ------- tilt -------------------------------------------------------
    def _tilt(self):
        if not self._imu:
            return (0.0, 0.0)
        s = self._imu.read()
        if not s:
            return (0.0, 0.0)
        # pitch/roll in degrees -> -1..1 over +-45 deg
        tx = max(-1.0, min(1.0, s.get("roll", 0.0) / 45.0))
        ty = max(-1.0, min(1.0, s.get("pitch", 0.0) / 45.0))
        return (tx, ty)

    # ------- per-frame --------------------------------------------------
    def sample(self):
        """(level 0..1, (tx,ty))."""
        tilt = self._tilt()
        t = time.time() - self._t0
        if self.mode == "audio":
            target = self._mic_level() if self._proc else (0.5 + 0.5 * math.sin(t * 4))
        elif self.mode == "tilt":
            target = min(1.0, math.hypot(*tilt))
        else:  # beat
            # two offset sines -> a pulse with some groove
            target = 0.5 + 0.35 * math.sin(t * 5.0) + 0.15 * math.sin(t * 1.7)
            target = max(0.0, min(1.0, target))
        # smooth so nothing strobes jarringly
        self._level += (target - self._level) * 0.25
        return self._level, tilt

    def close(self):
        self._close_mic()
