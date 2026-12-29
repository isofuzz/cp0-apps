"""mag.py -- the CardputerZero's built-in BMM150 magnetometer, as a tiny
importable, headless-testable heading reader. Nothing here draws.

The compass is a BMM150 on the IMU aux bus, exposed over Linux IIO (hardware.md,
authoritative: iio:deviceN, name 'bmm150'). We FIND it by scanning
/sys/bus/iio/devices/*/name for 'bmm150' rather than hardcoding device2, so a
kernel reorder can't break us. Each read is the three raw magn channels times
in_magn_scale (if present):

    heading = (degrees(atan2(y, x)) + declination + 360) % 360

The heading is smoothed with a short CIRCULAR moving average (averaging the unit
vectors, so it wraps correctly across 0/360) to keep the needle from jittering.
An optional magnetic declination (degrees east, default 0.0, or the env
CP0_DECLINATION) rotates true vs magnetic north.

FAKE gate (same as the radios / gps.py): headless with no CP0_REAL synthesizes a
slowly rotating heading so the dial + readout fully preview on the Mac with no
magnetometer.

    m = Mag(); m.start()
    ... m.read() -> smoothed heading 0..360 (or None if no sensor) ...
    m.raw -> (x, y, z) of the last sample
"""
import math
import os
import sys

# The shared IMU reader (apps/sdk/python/imu_read.py) owns IIO discovery, the
# raw*scale channel reads and the heading math -- the single source of truth,
# also used by the sensors app. It ships to the device's site-packages with the
# cp0 SDK; add the repo SDK dir too so this resolves on the Mac (repo SDK) and
# on-device (site-packages). Same shim style as the WiFi apps.
_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)
import imu_read

try:
    import cp0
    _HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001 - importable standalone
    _HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return _HEADLESS and os.environ.get("CP0_REAL") != "1"


FAKE = _fake()

try:
    DECLINATION = float(os.environ.get("CP0_DECLINATION", "0.0"))
except ValueError:
    DECLINATION = 0.0


# ---------------------------------------------------------------- heading math
# IIO discovery (find the bmm150), the raw*scale magn read and the x/y->heading
# math all come from imu_read, the single source of truth. heading_from is
# re-exported so the selftest and any importer of mag.heading_from keep working.
heading_from = imu_read.heading_from


def circular_mean(angles):
    """Mean of headings (degrees), wrapping correctly across 0/360. Averages the
    unit vectors; returns None for an empty list."""
    if not angles:
        return None
    sx = sum(math.cos(math.radians(a)) for a in angles)
    sy = sum(math.sin(math.radians(a)) for a in angles)
    if sx == 0.0 and sy == 0.0:
        return angles[-1]
    return (math.degrees(math.atan2(sy, sx)) + 360.0) % 360.0


# ---------------------------------------------------------------- reader
class Mag:
    """Importable BMM150 reader. read() returns a smoothed heading (or None).
    No thread: the UI polls it each frame (a read is three tiny sysfs reads)."""

    def __init__(self, declination=DECLINATION, smooth=6):
        self.declination = declination
        self.smooth = max(1, int(smooth))
        self.path = None
        self.scale = 1.0
        self.raw = (0.0, 0.0, 0.0)
        self.error = None
        self._win = []
        self._fake_deg = 0.0

    @property
    def present(self):
        return FAKE or self.path is not None

    def start(self):
        """Locate the sensor (and its scale). True if usable. Safe to call again."""
        if FAKE:
            return True
        self.path = imu_read.find_iio("bmm150", channel_prefix="in_magn_")
        if not self.path:
            self.error = "bmm150 not found"
            return False
        try:
            self.scale = float(open(os.path.join(self.path, "in_magn_scale")).read().strip())
        except (OSError, ValueError):
            self.scale = 1.0
        return True

    def _raw_heading(self):
        if FAKE:
            self._fake_deg = (self._fake_deg + 1.7) % 360.0
            a = math.radians(self._fake_deg)
            self.raw = (math.cos(a) * 28.0, math.sin(a) * 28.0, -12.0)
            return heading_from(self.raw[0], self.raw[1], self.declination)
        if not self.path and not self.start():
            return None
        try:
            x, y, z = imu_read.read_channel(self.path, "magn")
        except (OSError, ValueError) as e:
            self.error = "%s: %s" % (type(e).__name__, e)
            self.path = None                       # force a re-probe next read
            return None
        self.raw = (x, y, z)
        return heading_from(x, y, self.declination)

    def read(self):
        """One smoothed heading in degrees [0, 360), or None if no sensor."""
        h = self._raw_heading()
        if h is None:
            return None
        self._win.append(h)
        del self._win[:-self.smooth]
        return circular_mean(self._win)


# ---------------------------------------------------------------- self-test
def _selftest():
    """CP0_HEADLESS=1 python3 mag.py selftest -- pure heading/mean math."""
    assert round(heading_from(1, 0)) == 0           # +x = north
    assert round(heading_from(0, 1)) == 90          # +y = east (CW)
    assert round(heading_from(-1, 0)) == 180
    assert round(heading_from(0, -1)) == 270
    assert round(heading_from(1, 0, 10)) == 10      # declination offset
    # circular mean wraps across 0/360: mean(350, 10) == 0, not 180
    assert abs(((circular_mean([350.0, 10.0]) + 180) % 360) - 180) < 1e-6
    assert abs(circular_mean([10.0, 20.0, 30.0]) - 20.0) < 1e-6
    assert circular_mean([]) is None
    # a Mag in FAKE mode always reads a rotating, in-range heading
    m = Mag()
    hs = [m.read() for _ in range(5)]
    assert all(h is not None and 0.0 <= h < 360.0 for h in hs), hs
    assert m.present
    print("mag selftest OK")


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        _selftest()
    else:
        m = Mag()
        m.start()
        print("bmm150:", m.path or "(fake/none)", "scale", m.scale)
        print("heading:", m.read())
