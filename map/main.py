#!/usr/bin/env python3
"""map: your position, your recent track and your heading, offline.

There is no basemap yet. You are the fixed dot in the centre of the screen,
your recent track trails behind you, a small rose shows your heading, and a
scale bar and lat/lon readout give distances. It works as soon as there is a
GPS fix and needs nothing downloaded. Positions are projected to Web Mercator
(slippy-map) pixels, so cached OSM raster tiles could later be drawn underneath
with the same transform.

GPS comes from the LoRa-1262 cap (SDK gps.py) and the heading from the
magnetometer (SDK mag.py, as in the compass app).

Aircraft layer ('p'): with an RTL-SDR dongle plugged in, planes heard on
1090 MHz (ADS-B, SDK rtlsdr.Planes) are plotted around you with callsign and
altitude. Without a GPS fix they are shown as a plain list instead. The layer
is optional: no dongle, or a busy one, leaves the map as it was.
UNTESTED on hardware (built on FAKE data): real aircraft positions, and the
dongle hand-back when the layer is turned off.

APRS layer ('a'): ham-radio stations heard on 144.390 MHz (aprs.py: rtl_fm
into multimon-ng) are plotted at the position they report, with callsign;
enter lists them and opens a station's last packet. One dongle, so the two
layers take turns: turning one on turns the other off.

Keys:  +/- (or up/down) zoom   t track on/off   n north-up / heading-up
       e erase track   s save track (GPX)   p planes on/off   a aprs on/off
       enter stations (aprs on)   ? about   esc quit

Headless preview (a sample fix in New York and a rotating heading):
    tools/cp0-preview apps/map
"""
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

import cp0
import gps as gpsmod
import mag as magmod

try:                                  # optional: the RTL-SDR aircraft layer
    import rtlsdr
except Exception:  # noqa: BLE001
    rtlsdr = None
try:                                  # optional: the APRS layer (same dongle)
    import aprs
except Exception:  # noqa: BLE001
    aprs = None

W, H = cp0.W, cp0.H
CX, CY = W // 2, H // 2
CARD = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
Z_MIN, Z_MAX = 3, 19
MOVE_M = 5.0            # min metres between recorded track points
AIR_Z = 8               # zoom the aircraft layer opens at (about 25 km up/down, 70 km sideways)
AIR_KEEP_S = 60.0       # drop aircraft (and positions) not heard for this long
APRS_STORE = os.path.join(DATA_DIR, "aprs-kept.json")   # stations the user kept


# ---------------------------------------------------------------- projection
def latlon_to_px(lat, lon, z):
    """Web Mercator global pixel coordinates for 256 px tiles: tile (x, y) is
    px // 256 and the pixel within the tile is px % 256."""
    n = 2.0 ** z
    x = (lon + 180.0) / 360.0 * n * 256.0
    phi = math.radians(max(-85.05, min(85.05, lat)))
    y = (1.0 - math.asinh(math.tan(phi)) / math.pi) / 2.0 * n * 256.0
    return x, y


def metres_per_px(lat, z):
    return 156543.03392 * math.cos(math.radians(lat)) / (2.0 ** z)


def cardinal(deg):
    return CARD[int((deg % 360) / 45.0 + 0.5) % 8]


def _rot(dx, dy, deg):
    """Rotate a screen offset (x right, y down) clockwise by `deg`."""
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return dx * c - dy * s, dx * s + dy * c


def _dist_m(a, b):
    """Approximate metres between two (lat, lon) points (equirectangular)."""
    dlat = math.radians(b[0] - a[0])
    dlon = math.radians(b[1] - a[1])
    m = math.cos(math.radians((a[0] + b[0]) / 2))
    return 6371000.0 * math.hypot(dlat, dlon * m)


def save_gpx(track):
    if not track:
        return None
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, "track-%s.gpx" % time.strftime("%Y%m%d-%H%M%S"))
    with open(path, "w") as f:
        f.write('<?xml version="1.0"?>\n<gpx version="1.1" creator="cp0-map"><trk><trkseg>\n')
        for lat, lon in track:
            f.write('<trkpt lat="%.6f" lon="%.6f"></trkpt>\n' % (lat, lon))
        f.write("</trkseg></trk></gpx>\n")
    return path


# ---------------------------------------------------------------- aircraft
def air_start(near):
    """Turn the aircraft layer on: (Planes, "") or (None, why not). Takes the
    dongle only when it is free; `near` just places the FAKE sample planes."""
    if rtlsdr is None:
        return None, "no sdr support on this system"
    st = rtlsdr.status()
    if not st["usable"]:
        return None, st["hint"] or "rtl-sdr unavailable"
    who = rtlsdr.claim("map")
    if who:
        return None, "dongle busy: %s is using it." % who
    planes = rtlsdr.Planes(near=near)
    planes.start()
    return planes, ""


def air_stop(planes):
    """Stop rtl_adsb and give the dongle back."""
    if planes is None or rtlsdr is None:
        return
    try:
        planes.stop()
    finally:
        rtlsdr.kill_all()
        rtlsdr.release()


def air_heard(planes):
    """Aircraft heard recently, busiest first; a stale position counts as none."""
    items = planes.aircraft()
    if rtlsdr.FAKE:
        return items
    now = time.time()
    out = []
    for a in items:
        if now - a.get("last", 0) > AIR_KEEP_S:
            continue
        if a.get("lat") is not None and now - (a.get("pos_at") or 0) > AIR_KEEP_S:
            a["lat"] = a["lon"] = None
        out.append(a)
    return out


def _air_name(a):
    return a["call"] or a["icao"].upper()


def _hits(box, used):
    return any(box[0] < u[2] and u[0] < box[2] and box[1] < u[3] and u[1] < box[3] for u in used)


def _label(app, sx, sy, label, color, used):
    """Put a marker's label in the first free spot around it, or leave it out."""
    tw = app.text_width(label, 10)
    for lx, ly in ((sx + 6, sy - 6), (sx - 6 - tw, sy - 6),
                   (sx - tw // 2, sy + 5), (sx - tw // 2, sy - 17),
                   (sx - tw // 2, sy + 19), (sx - tw // 2, sy - 31)):
        box = (lx - 2, ly, lx + tw + 2, ly + 13)
        if lx < 2 or lx + tw > W - 2 or ly < 27 or ly + 14 > H - 30 or _hits(box, used):
            continue
        app.text(lx, ly, label, size=10, color=color)
        used.append(box)
        return


def draw_air(app, air, pxf, pyf, z, rot, used):
    """Plot aircraft that have a position; returns how many have none. `used`
    holds the (x0, y0, x1, y1) boxes of text already placed: a label goes in
    the first free spot around its marker, or is left out."""
    nopos = 0
    for a in air:
        if a.get("lat") is None:
            nopos += 1
            continue
        px, py = latlon_to_px(a["lat"], a["lon"], z)
        dx, dy = px - pxf, py - pyf
        if rot:
            dx, dy = _rot(dx, dy, rot)
        sx, sy = int(CX + dx), int(CY + dy)
        if not (6 <= sx <= W - 6 and 30 <= sy <= H - 34):
            # off the map: a dim tick on the edge, in its direction
            ex, ey = max(6, min(W - 6, sx)), max(30, min(H - 34, sy))
            app.rect(ex - 1, ey - 1, 3, 3, color=cp0.MID, fill=cp0.MID)
            continue
        app.line(sx - 3, sy, sx + 3, sy, color=cp0.ACCENT)
        app.line(sx, sy - 3, sx, sy + 3, color=cp0.ACCENT)
        label = _air_name(a)
        if a.get("alt_ft") is not None:
            label += " %dft" % a["alt_ft"]
        _label(app, sx, sy, label, cp0.ACCENT, used)
    return nopos


def draw_air_list(app, air):
    """No GPS fix: the aircraft as a plain list, busiest first."""
    if not air:
        app.text(8, 28, "no GPS fix · listening for aircraft...", size=11, color=cp0.MID)
        return
    app.text(8, 28, "no GPS fix · %d aircraft heard" % len(air), size=11, color=cp0.MID)
    rows = air[:7] if len(air) <= 7 else air[:6]
    y = 44
    for a in rows:
        app.text(8, y, _air_name(a), size=12, color=cp0.WHITE)
        if a.get("alt_ft") is not None:
            app.text(100, y, "%d ft" % a["alt_ft"], size=12, color=cp0.MID)
        app.text(8, y, "%d msgs" % a["count"], size=12, color=cp0.MID,
                 align="right", width=W - 16)
        y += 14
    if len(air) > len(rows):
        app.text(8, y, "+%d more" % (len(air) - len(rows)), size=11, color=cp0.DIM)


# ---------------------------------------------------------------- aprs
def aprs_start(stations):
    """Turn the APRS layer on: (Stations, "") or (None, why not). `stations`
    is the store from an earlier turn (what was heard stays), or None."""
    if rtlsdr is None or aprs is None:
        return None, "no sdr support on this system"
    st = rtlsdr.status(tools=aprs.TOOLS)
    if not st["usable"]:
        return None, st["hint"] or "rtl-sdr unavailable"
    who = rtlsdr.claim("map")
    if who:
        return None, "dongle busy: %s is using it." % who
    stations.start()
    return stations, ""


def aprs_stop(rx):
    """Stop rtl_fm + multimon-ng and give the dongle back."""
    if rx is None or rtlsdr is None:
        return
    try:
        rx.stop()
    finally:
        rtlsdr.kill_all()
        rtlsdr.release()


def _bearing(a, b):
    """Degrees from north, from (lat, lon) a to b."""
    dlon = math.radians(b[1] - a[1])
    la, lb = math.radians(a[0]), math.radians(b[0])
    y = math.sin(dlon) * math.cos(lb)
    x = math.cos(la) * math.sin(lb) - math.sin(la) * math.cos(lb) * math.cos(dlon)
    return math.degrees(math.atan2(y, x)) % 360.0


def _away(fix, st):
    """'12 km NE' from the GPS fix to a station, or '' when either is unknown."""
    if not fix or st.get("lat") is None:
        return ""
    here, there = (fix["lat"], fix["lon"]), (st["lat"], st["lon"])
    d = _dist_m(here, there)
    dist = "%d m" % d if d < 1000 else ("%.1f km" % (d / 1000.0) if d < 10000 else "%d km" % (d / 1000.0))
    return "%s %s" % (dist, cardinal(_bearing(here, there)))


def draw_aprs(app, sts, pxf, pyf, z, rot, used, sel):
    """Plot stations that reported a position: a small square, dim once the
    station has been quiet for half an hour. Returns how many have none."""
    nopos = 0
    for st in sorted(sts, key=lambda s: s["call"] != sel):    # the chosen one gets its label first
        if st.get("lat") is None:
            nopos += 1
            continue
        px, py = latlon_to_px(st["lat"], st["lon"], z)
        dx, dy = px - pxf, py - pyf
        if rot:
            dx, dy = _rot(dx, dy, rot)
        sx, sy = int(CX + dx), int(CY + dy)
        if not (6 <= sx <= W - 6 and 30 <= sy <= H - 34):
            ex, ey = max(6, min(W - 6, sx)), max(30, min(H - 34, sy))
            app.rect(ex - 1, ey - 1, 3, 3, color=cp0.MID, fill=cp0.MID)
            continue
        col = cp0.ACCENT if st["call"] == sel else (cp0.MID if st["stale"] else cp0.WHITE)
        app.rect(sx - 2, sy - 2, 5, 5, color=col, fill=col if st["call"] == sel else None)
        _label(app, sx, sy, st["call"], col, used)
    return nopos


def _aprs_row(st, fix, now):
    left = st["call"]
    word = aprs.symbol_word(st)
    if word:
        left += "  " + word
    right = [b for b in ("kept" if st.get("keep") else "",
                         _away(fix, st) if st.get("lat") is not None else "no position",
                         aprs.age_text(now - st["last"])) if b]
    return (left, " · ".join(right), cp0.DIM if st["stale"] else cp0.MID)


def draw_aprs_list(app, sts, fix):
    """No GPS fix: the stations as a plain list, newest first."""
    if not sts:
        app.text(8, 28, "no GPS fix · listening on %.3f MHz..." % aprs.MHZ, size=11, color=cp0.MID)
        return
    app.text(8, 28, "no GPS fix · %d station%s heard" % (len(sts), "" if len(sts) == 1 else "s"),
             size=11, color=cp0.MID)
    now = time.time()
    rows = sts[:7] if len(sts) <= 7 else sts[:6]
    y = 44
    for st in rows:
        left, right, col = _aprs_row(st, None, now)
        app.text(8, y, left, size=12, color=cp0.MID if st["stale"] else cp0.WHITE)
        app.text(8, y, right, size=12, color=col, align="right", width=W - 16)
        y += 14
    if len(sts) > len(rows):
        app.text(8, y, "+%d more" % (len(sts) - len(rows)), size=11, color=cp0.DIM)


def aprs_detail(app, rx, call, fix):
    """One station's last packet, live. 'k' keeps it past the 2-hour drop."""
    top, rows = 0, 7
    while app.running:
        st = next((s for s in rx.stations() if s["call"] == call), None)
        if st is None:
            return
        body = aprs.describe(st)
        if _away(fix, st):
            body.insert(2, "%s from you" % _away(fix, st))
        lines, raw_at = [], 0
        for para in body:
            raw_at = len(lines)
            lines += app.wrap(para, W - 16, 13) or [""]
        top = max(0, min(top, len(lines) - rows))
        app.clear()
        app.title(call, right=aprs.symbol_word(st) or st.get("kind") or "")
        for i, ln in enumerate(lines[top:top + rows]):
            app.text(8, 30 + i * 17, ln, size=13,
                     color=cp0.MID if top + i >= raw_at else cp0.WHITE)    # the raw packet, grey
        app.hint("k %s · up/down scroll · esc back" % ("unkeep" if st.get("keep") else "keep"))
        app.show()
        for k in app.keys(0.5):
            if k.name == "up":
                top = max(0, top - 1)
            elif k.name in ("down", "space"):
                top += 1
            elif k.name == "k":
                rx.keep(call)
            elif k.name in ("esc", "enter", "del"):
                return


def aprs_browse(app, rx, fix, sel):
    """The station list (newest first, with and without position). Enter opens
    one. Returns the callsign last chosen, which the map then highlights."""
    old, app.esc_quits = app.esc_quits, False
    idx = None
    try:
        while app.running:
            sts = rx.stations()
            calls = [s["call"] for s in sts]
            if idx is None:
                idx = calls.index(sel) if sel in calls else 0
            idx = max(0, min(idx, len(sts) - 1))
            now = time.time()
            app.clear()
            app.title("aprs stations", right="%d/%d" % (idx + 1, len(sts)) if sts else "")
            if sts:
                app.list([_aprs_row(s, fix, now) for s in sts], idx, size=13)
                app.hint("enter last packet · k keep · esc map")
            else:
                app.text(0, 70, "no stations heard yet", size=15, color=cp0.MID, align="center", width=W)
                app.text(0, 92, "listening on %.3f MHz" % rx.mhz, size=11, color=cp0.DIM,
                         align="center", width=W)
                app.hint("esc map")
            app.show()
            for k in app.keys(0.5):
                if k.name in ("esc", "del"):
                    return sel
                if not sts:
                    continue
                if k.name == "up":
                    idx = (idx - 1) % len(sts)
                elif k.name == "down":
                    idx = (idx + 1) % len(sts)
                elif k.name == "k":
                    rx.keep(calls[idx])
                elif k.name == "enter":
                    sel = calls[idx]
                    aprs_detail(app, rx, sel, fix)
                break                                   # the list may have changed: redraw first
    finally:
        app.esc_quits = old
    return sel


def _flash(app, y, flash):
    """The transient message, wrapped to at most two centred lines. Returns
    the box it covers."""
    lines = app.wrap(flash, W - 24, 11)[:2]
    for i, ln in enumerate(lines):
        app.text(0, y + 13 * i, ln, size=11, color=cp0.GOOD, align="center", width=W)
    return (0, y - 1, W, y + 13 * len(lines) + 2)


# ---------------------------------------------------------------- draw
def draw(app, fix, heading, track, z, head_up, recording, flash, air=None, sts=None, sel=None):
    """air = None while the aircraft layer is off, else the aircraft heard;
    sts = None while the APRS layer is off, else the stations (sel = chosen)."""
    app.clear()
    right = "z%d" % z + (" REC" if recording else "")
    app.title("map", right=right)

    if not fix:
        if air is not None:
            draw_air_list(app, air)
            app.hint("p planes off · ? help · esc quit")
            return
        if sts is not None:
            draw_aprs_list(app, sts, None)
            app.hint("enter stations · a aprs off · ? help")
            return
        app.text(0, 76, "no GPS fix", size=16, color=cp0.MID, align="center", width=W)
        app.text(0, 96, "needs the LoRa cap / a GPS unit", size=11, color=cp0.DIM,
                 align="center", width=W)
        if flash:
            _flash(app, 116, flash)
        app.hint("p planes · a aprs · ? help · esc quit")
        return

    lat, lon = fix["lat"], fix["lon"]
    pxf, pyf = latlon_to_px(lat, lon, z)
    rot = -heading if (head_up and heading is not None) else 0.0
    used = [(0, 26, 200, 58), (W - 46, 26, W, 76)]      # readout, compass rose

    # breadcrumb track
    pts = []
    for tlat, tlon in track:
        px, py = latlon_to_px(tlat, tlon, z)
        dx, dy = px - pxf, py - pyf
        if rot:
            dx, dy = _rot(dx, dy, rot)
        sx, sy = CX + dx, CY + dy
        if -40 <= sx <= W + 40 and -40 <= sy <= H + 40:
            pts.append((int(sx), int(sy)))
    for i in range(1, len(pts)):
        app.line(pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1], color=cp0.DIM)
    for p in pts[-60:]:
        app.rect(p[0], p[1], 1, 1, color=cp0.MID)

    # you, at center + heading arrow
    app.rect(CX - 2, CY - 2, 4, 4, color=cp0.GOOD, fill=cp0.GOOD)
    if heading is not None:
        hdir = 0.0 if head_up else heading
        ax, ay = math.sin(math.radians(hdir)), -math.cos(math.radians(hdir))
        app.line(CX, CY, int(CX + 16 * ax), int(CY + 16 * ay), color=cp0.GOOD)

    # compass rose (top right): in north-up the N marker turns with -heading
    rcx, rcy, rr = W - 24, 52, 13
    napp = (-(heading or 0.0)) if not head_up else 0.0
    nx, ny = math.sin(math.radians(napp)), -math.cos(math.radians(napp))
    app.line(rcx, rcy, int(rcx + rr * nx), int(rcy + rr * ny), color=cp0.WHITE)
    app.text(int(rcx + (rr + 6) * nx) - 3, int(rcy + (rr + 6) * ny) - 6, "N",
             size=11, color=cp0.WHITE)

    # scale bar (bottom-left): 64 px wide
    mpp = metres_per_px(lat, z)
    span = 64 * mpp
    unit = "%dm" % round(span) if span < 1000 else "%.1fkm" % (span / 1000.0)
    app.line(8, H - 26, 72, H - 26, color=cp0.WHITE)
    app.text(8, H - 24, unit, size=10, color=cp0.DIM)

    # readout
    app.text(8, 28, "%.5f, %.5f" % (lat, lon), size=12, color=cp0.WHITE)
    sats = fix.get("sats")
    sub = "%s sats" % sats if sats else "fix"
    if heading is not None:
        sub += "   %d deg %s" % (int(heading), cardinal(heading))
    sub += "   %s-up" % ("head" if head_up else "north")
    app.text(8, 44, sub, size=11, color=cp0.MID)
    if flash:
        used.append(_flash(app, 60, flash))

    # aircraft (drawn last so their labels can avoid the text above)
    if air is not None:
        nopos = draw_air(app, air, pxf, pyf, z, rot, used)
        shown = len(air) - nopos
        if not air:
            note = "listening for aircraft..."
        elif nopos and shown:
            note = "%d planes · %d more without position" % (shown, nopos)
        elif nopos:
            note = "%d planes without position" % nopos
        else:
            note = "%d planes" % shown
        app.text(80, H - 30, note, size=10, color=cp0.MID, align="right", width=W - 88)
    if sts is not None:
        nopos = draw_aprs(app, sts, pxf, pyf, z, rot, used, sel)
        shown = len(sts) - nopos
        if not sts:
            note = "listening on %.3f MHz..." % aprs.MHZ
        elif nopos:
            note = "%d stations · %d without position" % (shown, nopos)
        else:
            note = "%d station%s" % (shown, "" if shown == 1 else "s")
        app.text(80, H - 30, note, size=10, color=cp0.MID, align="right", width=W - 88)
        app.hint("enter stations · a aprs off · p planes ?")
        return
    app.hint("t rec n flip s save p planes a aprs ?")


KEYS = [("up/down", "zoom in / out (+ and - too)"), ("t", "start or stop recording the track"),
        ("n", "north-up or heading-up"), ("s", "save the track as GPX"),
        ("p", "aircraft layer on / off"), ("a", "APRS layer on / off"),
        ("enter", "list APRS stations (layer on)"), ("e", "clear the track")]

ABOUT = (
    "map shows where you are, where you've walked and which way you face. It "
    "works offline and doesn't use map data yet.\n\n"
    "You are the dot in the centre. As you move, your track trails behind you. "
    "The green arrow and the N marker show your heading from the compass. The "
    "scale bar (bottom left) shows the ground distance of 64 pixels. Saved "
    "tracks are GPX files in the app's data/ folder. Heading-up means the way "
    "you face is up.\n\n"
    "The aircraft layer needs the RTL-SDR dongle: "
    "planes broadcast their position on 1090 MHz (ADS-B) and the ones heard "
    "are drawn as yellow crosses with callsign and altitude. The map zooms "
    "out so they fit; a grey dot on the edge is a plane beyond the screen. "
    "Planes heard but not yet located are counted bottom right. Without a "
    "GPS fix you get a plain list, busiest first. Receive only; the dongle "
    "is released when the layer is turned off or you leave.\n\n"
    "The APRS layer shows ham-radio stations (cars, weather "
    "stations, relays) that broadcast where they are on 144.390 MHz. Each "
    "one heard is a small square with its callsign at the position it "
    "reported. The station list holds every station heard, also those that "
    "sent no position; a station's page shows its last packet (comment, "
    "speed and heading, weather, the raw text). A station goes dim "
    "after 30 minutes of silence and is forgotten after 2 hours unless "
    "kept. It uses the same dongle as the planes, so turning one layer on "
    "turns the other off. Packets are short and can be minutes apart.\n\n"
    "GPS comes from the LoRa-1262 cap or a GPS unit; without a fix the screen "
    "says so. Map tiles may be added later.\n\n"
    "Without a GPS (e.g. in the headless preview), a sample fix in New York "
    "and a rotating heading are used."
)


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


def main():
    app = cp0.App("map", fps=8)
    # The LoRa-1262 cap's GPS runs off the ext 5V rail, off at boot. Power it so
    # GPS can get a fix; restore it only if we were the one to light it.
    prior_rail = None if magmod.FAKE else _rail_read()
    g = m = None
    try:
        _rail_write(1)
        g = gpsmod.Gps()
        g.start()
        m = magmod.Mag()
        m.start()
    except BaseException:               # a failed start must not leave the rail lit
        for dev in (g, m):
            try:
                if dev is not None:
                    dev.stop()
            except Exception:  # noqa: BLE001
                pass
        _rail_restore(prior_rail)
        raise

    track = []
    z = 16
    head_up = False
    recording = True
    flash = ""
    flash_until = 0.0
    planes = None           # rtlsdr.Planes while the aircraft layer is on
    z_before = None         # zoom to go back to when the layer is turned off
    stations = None         # aprs.Stations once the APRS layer was used (they stay)
    rx = None               # = stations while the APRS layer is on
    sel = None              # callsign last opened in the station list

    try:
        while app.running:
            app.esc_quits = True
            fix = g.fix if g.fresh() else None
            try:
                heading = m.read()
            except Exception:  # noqa: BLE001
                heading = None

            if fix and recording:
                pt = (fix["lat"], fix["lon"])
                if not track or _dist_m(track[-1], pt) >= MOVE_M:
                    track.append(pt)
                    if len(track) > 2000:
                        track.pop(0)

            for k in app.keys(0.12):
                if k.name in ("?", "help"):
                    app.esc_quits = False
                    app.message(ABOUT, title="map  about", keys=KEYS)
                    app.esc_quits = True
                elif k.name in ("up", "+", "="):
                    z = min(Z_MAX, z + 1)
                elif k.name in ("down", "-", "_"):
                    z = max(Z_MIN, z - 1)
                elif k.name == "t":
                    recording = not recording
                    flash, flash_until = ("recording" if recording else "paused"), time.time() + 1.2
                elif k.name == "n":
                    head_up = not head_up
                elif k.name == "e":
                    track = []
                    flash, flash_until = "track cleared", time.time() + 1.2
                elif k.name == "s":
                    p = save_gpx(track)
                    flash = ("saved %s" % os.path.basename(p)) if p else "nothing to save"
                    flash_until = time.time() + 1.5
                elif k.name == "p":
                    if planes is None:
                        near = (fix["lat"], fix["lon"]) if fix else None
                        if rx is not None:               # one dongle: APRS off first
                            aprs_stop(rx)
                            rx = None
                        planes, why = air_start(near)
                        if planes is None:
                            flash, flash_until = why, time.time() + 3.0
                        else:
                            if z_before is None:
                                z_before = z
                            z = min(z, AIR_Z)
                            flash, flash_until = "planes on", time.time() + 1.2
                    else:
                        air_stop(planes)
                        planes = None
                        flash, flash_until = "planes off", time.time() + 1.2
                elif k.name == "a":
                    if rx is None:
                        if planes is not None:           # one dongle: planes off first
                            air_stop(planes)
                            planes = None
                        if stations is None and aprs is not None:
                            try:                         # 144.800 in Europe
                                mhz = float(cp0.setting("APRS_MHZ", aprs.MHZ))
                            except ValueError:
                                mhz = aprs.MHZ
                            stations = aprs.Stations(near=(fix["lat"], fix["lon"]) if fix else None,
                                                     store=APRS_STORE, mhz=mhz)
                        rx, why = aprs_start(stations)
                        if rx is None:
                            flash, flash_until = why, time.time() + 3.0
                        else:
                            if z_before is None:
                                z_before = z
                            z = min(z, AIR_Z)
                            flash, flash_until = "aprs on · %.3f MHz" % rx.mhz, time.time() + 1.5
                    else:
                        aprs_stop(rx)
                        rx = None
                        flash, flash_until = "aprs off", time.time() + 1.2
                elif k.name == "enter" and rx is not None:
                    sel = aprs_browse(app, rx, fix, sel)

            if planes is not None and planes.error:      # rtl_adsb died
                flash = "planes stopped: %s" % planes.error
                flash_until = time.time() + 3.0
                air_stop(planes)
                planes = None
            if rx is not None and rx.error:              # rtl_fm or multimon-ng died
                flash = "aprs stopped: %s" % rx.error
                flash_until = time.time() + 3.0
                aprs_stop(rx)
                rx = None
            if planes is None and rx is None and z_before is not None:  # layer just went off
                if z == AIR_Z:                           # zoom untouched: put it back
                    z = z_before
                z_before = None

            if flash and time.time() > flash_until:
                flash = ""
            air = air_heard(planes) if planes is not None else None
            sts = rx.stations() if rx is not None else None
            draw(app, fix, heading, track, z, head_up, recording, flash, air, sts, sel)
            app.show()
    finally:
        air_stop(planes)
        aprs_stop(rx)
        for dev in (g, m):
            try:
                dev.stop()
            except Exception:  # noqa: BLE001
                pass
        _rail_restore(prior_rail)


if __name__ == "__main__":
    main()
