#!/usr/bin/env python3
"""orient.py: turn the CardputerZero's accelerometer into a screen orientation,
so photos come out upright however the device is held, even upside down.

The IMU reads gravity. When the device is held up to shoot, the in-plane part of
that reading points toward the sky; which screen edge that is tells us how far
the device is turned from its native landscape. Four orientations, as the number
of degrees the DEVICE is turned clockwise from native (home row down):

    0    native landscape (home row down)   -> save as is
    90   turned 90 clockwise (a portrait)    -> rotate the still back 90
    180  upside-down landscape               -> rotate 180
    270  turned 90 counter-clockwise         -> rotate the other way

Near flat (screen up or down) the in-plane gravity is tiny and the orientation
is undefined, so the last decision holds. A hysteresis band around the 45-degree
boundaries keeps it from flickering when held near a diagonal.

The accel-axis -> screen mapping is a fixed property of how the BMI270 is
mounted, the same on every CardputerZero, so it lives in the two constants below
(measured with `cp0-camera orient --watch`, holding the device each way). Nothing
here reads hardware or draws; it is pure math so it unit-tests headless.

    from orient import Tracker, rotate_upright, down_edge
    t = Tracker()
    ori = t.update(ax, ay, az)      # 0/90/180/270, or None until first defined
    img = rotate_upright(still, ori)
    edge = down_edge(ori)           # "bottom"/"right"/"top"/"left": where down is
"""
from __future__ import annotations

import math

try:
    from PIL import Image
except Exception:  # noqa: BLE001  (pure-math use / tests still import)
    Image = None

# --- device mapping (CardputerZero BMI270; see `cp0-camera orient --watch`) ----
# NATIVE_DEG: atan2(ay, ax) in degrees of the in-plane accel vector when the
#   device is held upright in native landscape (home row down). Measured on the
#   device: in a normal landscape framing hold the in-plane gravity points along
#   -x (~180 deg).
# CW_SIGN:    +1 if turning the device clockwise raises that angle, else -1.
#   The accelerometer reads +z with the screen face-up and the BMI270 is a
#   right-handed sensor, so looking at the screen a clockwise turn makes atan2
#   climb: +1. (Flip only if a portrait grip ever rotates the wrong way.)
NATIVE_DEG = 180.0
CW_SIGN = 1

MIN_INPLANE = 3.5          # m/s^2; below this the device is too flat to tell (hold last)
HYSTERESIS = 18.0          # deg past a 45 boundary before the orientation switches

# orientation (device clockwise turn) -> screen edge that now faces the ground
_DOWN_EDGE = {0: "bottom", 90: "right", 180: "top", 270: "left"}


def _pil_rotate():
    """orientation -> the PIL transpose that rotates a still back upright. Built
    lazily so the module imports without Pillow (the math and tests don't need
    it)."""
    if Image is None:
        return {}
    # A device turned clockwise by t shows the world turned counter-clockwise in
    # the frame, so the still is rotated clockwise by t to put it back.
    return {90: Image.ROTATE_270,    # 90 clockwise
            180: Image.ROTATE_180,
            270: Image.ROTATE_90}    # 90 counter-clockwise


def device_cw(ax, ay):
    """How far the device is turned clockwise from native, in degrees [0, 360),
    as a continuous value (not yet snapped to a quarter turn)."""
    ang = math.degrees(math.atan2(ay, ax))
    return (CW_SIGN * (ang - NATIVE_DEG)) % 360.0


def _snap(cw):
    """Nearest quarter turn (0/90/180/270)."""
    return int(round(cw / 90.0)) % 4 * 90


def orientation_from(ax, ay, az, prev=None, min_inplane=MIN_INPLANE, hyst=HYSTERESIS):
    """The screen orientation (0/90/180/270) for one accel sample, or `prev`
    (which may be None) while the device is too flat to tell. `prev` also feeds
    the hysteresis: once settled, the reading must swing more than 45+hyst past
    that orientation's centre before it flips, so a near-diagonal hold is steady.
    Pure function."""
    if math.hypot(ax, ay) < min_inplane:
        return prev
    cw = device_cw(ax, ay)
    if prev is None:
        return _snap(cw)
    diff = abs((cw - prev + 180.0) % 360.0 - 180.0)   # 0..180 from prev's centre
    if diff <= 45.0 + hyst:
        return prev
    return _snap(cw)


def down_edge(orientation):
    """Which screen edge faces the ground for an orientation: 'bottom' (native),
    'right', 'top' or 'left'. Defaults to 'bottom' for None/unknown."""
    return _DOWN_EDGE.get(orientation, "bottom")


def rotate_upright(img, orientation):
    """A still rotated so it comes out upright for the given orientation. 0 or
    None leaves it untouched; 90/180/270 rotate it back. Returns a new image."""
    if not orientation:
        return img
    tr = _pil_rotate().get(orientation)
    return img.transpose(tr) if tr is not None else img


class Tracker:
    """Keeps the last settled orientation so flat holds and the hysteresis band
    have something to fall back on. update() per frame; .orientation is the
    current value (defaults to 0, native, until the IMU first decides)."""

    def __init__(self, min_inplane=MIN_INPLANE, hyst=HYSTERESIS):
        self.orientation = 0            # shown/used value: never None once in use
        self._settled = None            # None until the first non-flat sample
        self.min_inplane = min_inplane
        self.hyst = hyst

    def update(self, ax, ay, az):
        o = orientation_from(ax, ay, az, self._settled, self.min_inplane, self.hyst)
        if o is not None:
            self._settled = o
            self.orientation = o
        return self.orientation


def _selftest():
    # A clean unit frame pointing straight "up" in each held pose, built from the
    # mapping itself, must snap to that pose and no other.
    def accel_for(cw):
        # inverse of device_cw: the accel angle that yields this clockwise turn
        ang = math.radians(NATIVE_DEG + CW_SIGN * cw)
        return (9.0 * math.cos(ang), 9.0 * math.sin(ang), 1.5)

    for cw in (0, 90, 180, 270):
        ax, ay, az = accel_for(cw)
        assert orientation_from(ax, ay, az) == cw, (cw, device_cw(ax, ay))

    # flat: in-plane gravity below the floor -> undefined, holds prev
    assert orientation_from(0.1, 0.1, 9.8) is None
    assert orientation_from(0.1, 0.1, 9.8, prev=90) == 90

    # hysteresis: just past a diagonal from a settled 0 still reads 0
    near = accel_for(45 + 10)          # 10 deg into the next sector
    assert orientation_from(near[0], near[1], near[2], prev=0) == 0
    far = accel_for(45 + HYSTERESIS + 10)
    assert orientation_from(far[0], far[1], far[2], prev=0) == 90

    # Tracker: starts native, settles, then holds through a flat patch
    t = Tracker()
    assert t.orientation == 0
    ax, ay, az = accel_for(90)
    assert t.update(ax, ay, az) == 90
    assert t.update(0.0, 0.0, 9.8) == 90      # went flat: keep 90

    # the down edge walks the four screen sides
    assert [down_edge(o) for o in (0, 90, 180, 270)] == ["bottom", "right", "top", "left"]

    if Image is not None:
        im = Image.new("RGB", (40, 30))
        assert rotate_upright(im, 0).size == (40, 30)
        assert rotate_upright(im, 90).size == (30, 40)      # portrait
        assert rotate_upright(im, 180).size == (40, 30)
        assert rotate_upright(im, 270).size == (30, 40)
    print("orient selftest OK")


if __name__ == "__main__":
    _selftest()
