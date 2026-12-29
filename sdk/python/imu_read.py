#!/usr/bin/env python3
"""imu_read.py: a small, dependency-free reader for the CardputerZero's built-in
BMI270 + BMM150 IMU. Importable and testable headless. Nothing here draws.

The IMU is a Bosch BMI270 (accel + gyro, I2C 0x68) with a BMM150 magnetometer on
its aux/secondary bus. Both are brought up by `dtoverlay=bmi270_bmm150_overlay`
and exposed through the Linux IIO subsystem, not raw I2C. The IIO devices:

    iio:deviceN name 'bmi270'  -> in_accel_{x,y,z}_raw  + in_accel_scale  (m/s^2)
                                  in_anglvel_{x,y,z}_raw + in_anglvel_scale (rad/s)
                                  in_temp_raw/_scale/_offset               (millidegC)
    iio:deviceM name 'bmm150'  -> in_magn_{x,y,z}_raw    + in_magn_scale   (Gauss)

Each device is found by scanning /sys/bus/iio/devices/*/name rather than
hardcoding iio:device0/2, so a kernel reorder doesn't break it. A reading is a
handful of sysfs reads:

    value = raw * scale                              (accel m/s^2, gyro rad/s, mag Gauss)
    temp_C = (raw + offset) * scale / 1000.0         (BMI270 die temp, reads warm)
    pitch  = atan2(ax, hypot(ay, az))                (degrees, from gravity)
    roll   = atan2(ay, az)
    heading = (degrees(atan2(my, mx)) + declination) % 360   (0 = N, clockwise)

FAKE gate (same convention as the radios / mag.py / gps.py): headless with no
CP0_REAL (or CP0_FAKE=1) synthesizes a plausible still-on-a-desk sample so the
module imports and renders in a preview with no IIO present.

Library:
    from imu_read import Imu
    imu = Imu(); imu.start()
    s = imu.read()      # -> dict: accel/gyro/mag (x,y,z), temp_c, pitch, roll, heading
CLI:
    imu_read.py                 # one JSON sample, exit
    imu_read.py --watch         # stream samples (one JSON per line)
    imu_read.py --declination 13.2   # magnetic declination east, degrees
    imu_read.py selftest        # pure math, no hardware
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time

IIO_BASE = "/sys/bus/iio/devices"

try:
    import cp0  # noqa: F401  (only to detect the headless harness)
    _HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001  (importable standalone, off-device)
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


# ---------------------------------------------------------------- iio discovery
def find_iio(name, base=IIO_BASE, channel_prefix=None):
    """Path of the IIO device whose `name` matches (e.g. 'bmi270', 'bmm150'),
    else the first device exposing `channel_prefix` (e.g. 'in_accel_'), else
    None. `base` is a parameter so this unit-tests against a fake tree."""
    try:
        devs = sorted(os.listdir(base))
    except OSError:
        return None
    fallback = None
    for d in devs:
        if not d.startswith("iio:device"):
            continue
        p = os.path.join(base, d)
        try:
            nm = open(os.path.join(p, "name")).read().strip().lower()
        except OSError:
            nm = ""
        if nm == name:
            return p
        if fallback is None and channel_prefix:
            try:
                chans = os.listdir(p)
            except OSError:
                chans = []
            if any(c.startswith(channel_prefix) for c in chans):
                fallback = p
    return fallback


def _read_float(path):
    return float(open(path).read().strip())


def read_channel(path, chan):
    """(x, y, z) of an IIO channel, already multiplied by in_<chan>_scale.
    e.g. read_channel(bmi270_path, 'accel') or read_channel(bmm150_path, 'magn').
    mag.py uses it too, so IIO discovery and scaling live in one place."""
    try:
        scale = _read_float(os.path.join(path, "in_%s_scale" % chan))
    except OSError:
        scale = 1.0
    return tuple(_read_float(os.path.join(path, "in_%s_%s_raw" % (chan, a))) * scale
                 for a in ("x", "y", "z"))


# ---------------------------------------------------------------- derived math
def pitch_roll(ax, ay, az):
    """Pitch & roll in degrees from an accel (gravity) vector. Pitch is tilt
    about the y-axis (nose up/down), roll about the x-axis."""
    pitch = math.degrees(math.atan2(ax, math.sqrt(ay * ay + az * az) or 1e-9))
    roll = math.degrees(math.atan2(ay, az or 1e-9))
    return pitch, roll


def heading_from(mx, my, declination=0.0):
    """Magn x/y -> compass heading in degrees, 0 = (magnetic+declination) north,
    increasing clockwise, in [0, 360). Not tilt-compensated."""
    return (math.degrees(math.atan2(my, mx)) + declination + 360.0) % 360.0


# ---------------------------------------------------------------- reader
class Imu:
    """Importable BMI270+BMM150 reader. read() returns a dict of scaled values
    (or synthesized ones in FAKE mode). No thread: callers poll each frame; a
    read is a handful of sysfs reads."""

    def __init__(self, declination=DECLINATION):
        self.declination = declination
        self.accel_path = None
        self.mag_path = None
        self.error = None
        self._t0 = time.time()

    @property
    def present(self):
        return FAKE or self.accel_path is not None

    def start(self):
        """Locate the IIO devices. True if the (required) BMI270 is found. Safe
        to call again; a failed read re-probes automatically."""
        if FAKE:
            return True
        self.accel_path = find_iio("bmi270", channel_prefix="in_accel_")
        self.mag_path = find_iio("bmm150", channel_prefix="in_magn_")
        if not self.accel_path:
            self.error = "bmi270 not found"
            return False
        return True

    def _temp_c(self):
        try:
            raw = _read_float(os.path.join(self.accel_path, "in_temp_raw"))
            scale = _read_float(os.path.join(self.accel_path, "in_temp_scale"))
            try:
                off = _read_float(os.path.join(self.accel_path, "in_temp_offset"))
            except OSError:
                off = 0.0
            return (raw + off) * scale / 1000.0
        except (OSError, ValueError):
            return None

    def _fake_sample(self):
        # Gently wobbling, mostly-level device: ~1g on z, a slow heading sweep.
        t = time.time() - self._t0
        hd = (t * 6.0) % 360.0
        wob = math.sin(t)
        accel = (0.4 * wob, 1.1 * math.cos(t * 0.7), 9.78)
        gyro = (0.01 * wob, -0.02 * wob, 0.0)
        a = math.radians(hd)
        mag = (math.cos(a) * 0.30, math.sin(a) * 0.30, -0.12)   # Gauss
        pitch, roll = pitch_roll(*accel)
        return {
            "accel": {"x": accel[0], "y": accel[1], "z": accel[2]},
            "gyro": {"x": gyro[0], "y": gyro[1], "z": gyro[2]},
            "mag": {"x": mag[0], "y": mag[1], "z": mag[2]},
            "temp_c": 31.5,
            "pitch": pitch, "roll": roll,
            "heading": heading_from(mag[0], mag[1], self.declination),
        }

    def read(self):
        """One sample dict, or None if the IMU is absent (and not in FAKE mode).
        Keys: accel/gyro/mag {x,y,z}, temp_c, pitch, roll, heading. Values are
        scaled SI (accel m/s^2, gyro rad/s, mag Gauss, temp degC, angles deg).
        mag/heading are None if the BMM150 isn't present."""
        if FAKE:
            return self._fake_sample()
        if not self.accel_path and not self.start():
            return None
        try:
            ax, ay, az = read_channel(self.accel_path, "accel")
            gx, gy, gz = read_channel(self.accel_path, "anglvel")
        except (OSError, ValueError) as e:
            self.error = "%s: %s" % (type(e).__name__, e)
            self.accel_path = None               # force a re-probe next read
            return None
        pitch, roll = pitch_roll(ax, ay, az)
        mag = {"x": None, "y": None, "z": None}
        heading = None
        if self.mag_path:
            try:
                mx, my, mz = read_channel(self.mag_path, "magn")
                mag = {"x": mx, "y": my, "z": mz}
                heading = heading_from(mx, my, self.declination)
            except (OSError, ValueError):
                self.mag_path = None
        return {
            "accel": {"x": ax, "y": ay, "z": az},
            "gyro": {"x": gx, "y": gy, "z": gz},
            "mag": mag,
            "temp_c": self._temp_c(),
            "pitch": pitch, "roll": roll,
            "heading": heading,
        }


# ---------------------------------------------------------------- self-test
def _selftest():
    assert round(heading_from(1, 0)) == 0            # +x = north
    assert round(heading_from(0, 1)) == 90           # +y = east (CW)
    assert round(heading_from(-1, 0)) == 180
    assert round(heading_from(0, -1)) == 270
    assert round(heading_from(1, 0, 10)) == 10       # declination offset
    p, r = pitch_roll(0.0, 0.0, 9.8)                 # flat -> ~0/0
    assert abs(p) < 1e-6 and abs(r) < 1e-6
    p, _ = pitch_roll(9.8, 0.0, 0.0)                 # nose straight up -> ~90
    assert abs(p - 90.0) < 1e-6
    _, r = pitch_roll(0.0, 9.8, 0.0)                 # on its side -> roll ~90
    assert abs(r - 90.0) < 1e-6
    imu = Imu()
    assert imu.present                               # FAKE is on headless
    s = imu.read()
    assert set(s) >= {"accel", "gyro", "mag", "temp_c", "pitch", "roll", "heading"}
    assert 0.0 <= s["heading"] < 360.0
    print("imu selftest OK")


def main():
    ap = argparse.ArgumentParser(description="Read the BMI270+BMM150 IMU (IIO).")
    ap.add_argument("--watch", action="store_true", help="stream samples forever")
    ap.add_argument("--declination", type=float, default=DECLINATION,
                    help="magnetic declination east, degrees (for heading)")
    ap.add_argument("--hz", type=float, default=5.0, help="--watch sample rate")
    a, extra = ap.parse_known_args()
    if extra and extra[0] == "selftest":
        _selftest()
        return 0
    imu = Imu(declination=a.declination)
    if not imu.start():
        print(json.dumps({"ok": False, "error": imu.error or "no IMU"}))
        return 1
    if a.watch:
        period = 1.0 / max(0.1, a.hz)
        while True:
            s = imu.read()
            if s is not None:
                print(json.dumps(s), flush=True)
            time.sleep(period)
    s = imu.read()
    if s is None:
        print(json.dumps({"ok": False, "error": imu.error or "read failed"}))
        return 1
    print(json.dumps(s))
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        _selftest()
    else:
        raise SystemExit(main())
