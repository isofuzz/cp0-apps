#!/usr/bin/env python3
"""compass: a magnetic compass that also shows GPS when one is attached.

Replaces the stock Compass app. Both sources are optional; the app runs
without either.

  * Magnetometer (built in): the BMM150 over Linux IIO (mag.py). A compass rose
    on the left has 30-degree ticks, N/E/S/W labels and a north arrow. The rose
    turns under a fixed index so the direction you face is always at the top.
    mag.py smooths the heading with a circular moving average to stop jitter.
    The heading in degrees and an 8-point direction (e.g. "142 deg  SE") are on
    the right.
  * GPS (optional): the SDK gps.py, a threaded reader: gpsd, else a USB GPS
    puck, else the Cap LoRa-1262's GPS on /dev/ttyS0.
    With a fix, latitude/longitude (5 decimals), altitude and satellite count
    appear under the heading; otherwise "no gps / USB GPS or LoRa cap".

A soft tick sounds when the heading crosses north. 'd' sets the magnetic
declination (degrees east, "12w" or "-12" for west), saved in
~/.config/cp0/compass.json; with one set the heading is true, not magnetic.
CP0_DECLINATION overrides it for a run. '?' shows help, esc quits.

Headless preview (fake rotating heading and a sample GPS fix):
    tools/cp0-preview apps/compass
    tools/cp0-preview apps/compass "wait:2 ? esc wait:1 esc"
"""
import json
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(1, _SDK)          # the SDK gps.py (gpsd, USB GPS, LoRa cap); local mag.py wins

import cp0
import cp0widgets as w
import gps as gpsmod
import mag as magmod

W, H = cp0.W, cp0.H

# dial geometry (left half); the right half holds the readout
CX, CY, R = 82, 90, 44
LABEL_R = R + 12


# ---------------------------------------------------------------- geometry
def _pt(radius, bearing, heading):
    """Screen (x, y) of a point at `bearing` (degrees clockwise from north) on a
    rose rotated so `heading` is at the top."""
    th = math.radians(bearing - heading)
    return CX + radius * math.sin(th), CY - radius * math.cos(th)


def cardinal(deg):
    return w.CARDINALS[int((deg + 22.5) % 360 // 45)]


# ---------------------------------------------------------------- dial
def _draw_dial(app, heading):
    d = app.draw
    d.ellipse([CX - R, CY - R, CX + R, CY + R], outline=cp0.MID)
    # fixed index at the top: a small triangle pointing down at the ring
    d.polygon([(CX - 5, CY - R - 9), (CX + 5, CY - R - 9), (CX, CY - R - 1)],
              fill=cp0.WHITE)
    # ticks every 30 deg; the four cardinals get a longer, brighter tick
    for b in range(0, 360, 30):
        major = (b % 90) == 0
        x0, y0 = _pt(R, b, heading)
        x1, y1 = _pt(R - (10 if major else 5), b, heading)
        d.line([x0, y0, x1, y1], fill=cp0.WHITE if major else cp0.DIM)
    for lab, b in (("N", 0), ("E", 90), ("S", 180), ("W", 270)):
        lx, ly = _pt(LABEL_R, b, heading)
        w.ctext(app, lx, ly, lab, size=11,
                color=cp0.WHITE if lab == "N" else cp0.MID, bold=lab == "N")
    # north arrow in the accent colour, dim tail to the south
    sx, sy = _pt(R * 0.74, 180, heading)
    d.line([sx, sy, CX, CY], fill=cp0.DIM, width=2)
    tip = _pt(R * 0.82, 0, heading)
    b1 = _pt(R * 0.46, -11, heading)
    b2 = _pt(R * 0.46, 11, heading)
    d.polygon([tip, b1, b2], fill=cp0.ACCENT)
    d.ellipse([CX - 3, CY - 3, CX + 3, CY + 3], fill=cp0.WHITE)


# ---------------------------------------------------------------- declination
CONFIG = os.path.expanduser("~/.config/cp0/compass.json")


def load_declination():
    """Degrees east: CP0_DECLINATION if set, else the saved value, else 0."""
    env = os.environ.get("CP0_DECLINATION")
    if env:
        v = parse_declination(env)
        if v is not None:
            return v
    try:
        with open(CONFIG) as f:
            return float(json.load(f).get("declination", 0.0))
    except (OSError, ValueError, TypeError, AttributeError):
        return 0.0


def save_declination(v):
    if cp0.HEADLESS and os.environ.get("CP0_REAL") != "1":
        return                                  # previews never write config
    try:
        os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
        with open(CONFIG, "w") as f:
            json.dump({"declination": v}, f)
    except OSError:
        pass


def parse_declination(s):
    """'12.5', '12.5e', '-14', '14w' -> degrees east (west negative), or None."""
    m = re.fullmatch(r"\s*([+-]?\d+(?:\.\d+)?)\s*°?\s*([ewEW]?)\s*", s or "")
    if not m:
        return None
    v = float(m.group(1))
    if m.group(2).lower() == "w":
        v = -abs(v)
    return v if -180 <= v <= 180 else None


def fmt_declination(v):
    return "%.1f°%s" % (abs(v), "E" if v >= 0 else "W")


# ---------------------------------------------------------------- readout
def _draw_readout(app, heading, have_mag):
    x = 170
    if have_mag:
        num = "%d" % (int(round(heading)) % 360)
        app.text(x, 34, num, size=40, bold=True)
        nw = app.text_width(num, 40, bold=True)
        app.text(x + nw + 4, 56, "deg", size=13, color=cp0.MID)
        app.text(x, 82, cardinal(heading), size=20, bold=True, color=cp0.ACCENT)
    else:
        app.text(x, 40, "--", size=40, bold=True, color=cp0.DIM)
        app.text(x, 84, "no compass", size=13, color=cp0.MID)
        app.text(x, 100, "(BMM150 not found)", size=11, color=cp0.DIM)


def _draw_gps(app, gps):
    x = 170
    if gps.fresh():
        f = gps.fix
        app.text(x, 112, "%.5f" % f["lat"], size=13)
        app.text(x, 128, "%.5f" % f["lon"], size=13)
        alt = "" if f.get("alt") is None else "%dm" % round(f["alt"])
        sats = "" if not f.get("sats") else "%d sat" % f["sats"]
        tail = "  ".join(s for s in (alt, sats) if s)
        if tail:
            app.text(x, 144, tail, size=11, color=cp0.MID)
    else:
        app.text(x, 118, "no gps", size=13, color=cp0.MID)
        app.text(x, 134, "USB GPS or LoRa cap", size=11, color=cp0.DIM)


# ---------------------------------------------------------------- about
_ABOUT = (
    "compass shows the magnetic heading from the built-in BMM150, plus GPS "
    "when a GPS is attached.\n\n"
    "The rose turns under the top marker, so the way you face is always at the "
    "top. The yellow arrow points to north: magnetic, or true once a declination "
    "is set. The heading is smoothed.\n\n"
    "GPS (lat/lon/alt/sats) appears with gpsd, a USB GPS puck or the Cap "
    "LoRa-1262.\n\n"
    "Declination is the angle between magnetic and true north where you are "
    "(NOAA's magnetic field calculator gives it). Type it in degrees: east "
    "positive, west as 14w or -14. With one set, the heading and the arrow show "
    "true north and the title shows the value; 0 goes back to magnetic. It is "
    "saved for next time."
)
KEYS = [("d", "set the magnetic declination")]


# ---------------------------------------------------------------- main
_RAIL = "/sys/class/leds/ext_5v_out/brightness"


def _rail_read():
    try:
        with open(_RAIL) as f:
            return f.read().strip()
    except OSError:
        return None


def _rail_write(v):
    if magmod.FAKE:                     # preview/headless: never touch real sysfs
        return
    try:
        with open(_RAIL, "w") as f:
            f.write(str(v))
    except OSError:
        pass


def _rail_restore(prior):
    """Turn the rail back off, but only if it was off before we lit it."""
    if (prior or "0") == "0":
        _rail_write(0)


def ask_declination(app, mag):
    cur = mag.declination
    q = app.input("declination, degrees (e.g. 11.5e, 14w, 0)",
                  fmt_declination(cur).replace("°", "").lower() if cur else "0")
    if q is None:
        return
    v = parse_declination(q)
    if v is None:
        app.message("couldn't read '%s'. type a number of degrees, with e or w "
                    "(or - for west)." % q.strip(), title="declination")
        return
    mag.declination = v
    save_declination(v)


def main():
    app = cp0.App("compass", fps=15)
    mag = magmod.Mag(declination=load_declination())
    mag.start()
    # The LoRa-1262 cap's GPS runs off the ext 5V rail, which is off at boot.
    # Power it so GPS can get a fix; restore it only if we were the one to light it.
    prior_rail = None if magmod.FAKE else _rail_read()
    gps = None
    last_heading = None
    try:
        _rail_write(1)
        gps = gpsmod.Gps()
        gps.start()
        while app.running:
            for k in app.keys(0.07):
                if k.name == "?":
                    app.message(_ABOUT, title="compass", keys=KEYS)
                elif k.name == "d":
                    ask_declination(app, mag)
            if not app.running:
                break
            h = mag.read()
            have = h is not None
            heading = h if have else (last_heading or 0.0)
            # soft tick when the heading crosses due north
            if have and last_heading is not None:
                if (last_heading < 10 and heading > 350) or (last_heading > 350 and heading < 10):
                    cp0.tone(1320, ms=40, volume=0.2)
            if have:
                last_heading = heading
            app.clear()
            right = "no mag" if not mag.present else (
                "true · decl " + fmt_declination(mag.declination) if mag.declination else "")
            app.title("compass", right=right)
            _draw_dial(app, heading)
            _draw_readout(app, heading, have)
            _draw_gps(app, gps)
            app.hint("d declination · ? about · esc quit")
            app.show()
    finally:
        try:
            if gps is not None:
                gps.stop()
        finally:
            _rail_restore(prior_rail)


if __name__ == "__main__":
    main()
