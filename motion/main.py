#!/usr/bin/env python3
"""motion: a Wi-Fi motion tracker for the CardputerZero, drawn as an Aliens-style scope.

wraith watches how the signal from one fixed Wi-Fi access point wobbles as
people move through the room and plots that on a sweeping radar. A contact
moves toward the centre as motion gets stronger, and the beep speeds up like
the M314 tracker. The Alfa MT7612U only reports signal strength (no CSI), so
wraith senses motion and presence, not shapes or direction. The adapter's two
antenna chains carry the same signal, so there is no usable bearing: a
contact's distance from centre is the motion strength and its angle is scatter.

wraith is passive. It never connects to a network; it listens in monitor mode
on the Alfa to frames an AP already broadcasts. The adapter is found by its
driver, so no interface name is hardcoded. The onboard Wi-Fi is left alone.

  tab      radar <-> signal graph     a  pick / pin an AP to lock
  up/down  sensitivity                r  re-acquire AP
  m        mute the beeps             ?  help
  esc      quit

Without the adapter (for example on a desktop) it runs a fake signal with
periodic motion so every screen renders.

Preview on a computer:
    tools/cp0-preview apps/wraith wait:3 wait:2 tab wait:2 ? esc esc
"""
import math
import os
import random
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # find sense.py

import cp0
import sense

CX, CY, RADIUS = 80, 100, 62          # radar disc (left)
PX = 160                              # readout panel left edge

ABOUT = (
    "motion uses the Alfa Wi-Fi adapter as a motion tracker. It locks onto one "
    "strong, fixed access point and listens in monitor mode to the frames that "
    "AP already broadcasts. When someone moves through the room, their body "
    "changes how the radio waves bounce (multipath), and the signal strength "
    "wobbles. motion measures that wobble and reports it as motion.\n\n"
    "The scope: you are the dot in the centre. A contact appears when motion is "
    "detected and moves toward the centre as the motion gets stronger. The beep "
    "speeds up with it. This adapter can't tell direction (both antenna chains "
    "carry the same signal), so a contact's angle is random scatter. Only its "
    "distance from the centre means anything. The sweep line is decoration.\n\n"
    "Limits: this is not CSI or imaging. The MT7612U does not expose "
    "per-subcarrier channel data, so motion cannot draw shapes, count people or "
    "see through walls. It tells you that something is moving and roughly how "
    "much. Breathing or pose detection needs CSI-capable hardware (see "
    "docs/wifi-csi.md).\n\n"
    "Calibration: on start, and whenever you recalibrate, motion watches the "
    "room for a few seconds to learn its quiet level, so hold still. Motion is "
    "anything above that level, which lets it adapt to whichever AP it locked. "
    "If a still room shows motion, lower the sensitivity or recalibrate. If "
    "your movement barely registers, raise it. A pinned AP is locked on every "
    "launch (pick again to change it). motion never connects to anything.")

KEYS = [("tab", "radar or graph"),
        ("up/down", "more or less sensitive"),
        ("a", "pick an AP and pin it"),
        ("r", "rescan and lock the best AP"),
        ("b", "recalibrate (hold still)"),
        ("m", "mute the beep")]


PREF = os.path.expanduser("~/.config/wraith/preferred")


def load_pref():
    """The pinned SSID, or None to auto-pick."""
    try:
        with open(PREF) as f:
            return f.read().strip() or None
    except OSError:
        return None


def save_pref(ssid):
    try:
        os.makedirs(os.path.dirname(PREF), exist_ok=True)
        with open(PREF, "w") as f:
            f.write(ssid or "")
    except OSError:
        pass


def help_overlay(app):
    app.esc_quits = False
    try:
        app.message(ABOUT, title="motion · help", keys=KEYS)
    finally:
        app.esc_quits = True


def _fit(app, s, maxw, size=12, bold=False):
    s = str(s)
    if app.text_width(s, size, bold) <= maxw:
        return s
    while s and app.text_width(s + "…", size, bold) > maxw:
        s = s[:-1]
    return s + "…"


def _status(i):
    if i < 0.22:
        return "CLEAR", cp0.GOOD
    if i < 0.55:
        return "MOTION", cp0.WARN
    return "CONTACT", cp0.BAD


def draw_radar(app, st, contacts, sens):
    app.clear()
    right = "FAKE" if st["fake"] else ("acquiring" if not st["ready"] else "sens %.1f" % sens)
    app.title("motion", right=right)

    # rings + crosshair
    for rr in (RADIUS, RADIUS * 2 // 3, RADIUS // 3):
        app.draw.ellipse([CX - rr, CY - rr, CX + rr, CY + rr], outline=cp0.DIM)
    app.line(CX - RADIUS, CY, CX + RADIUS, CY, cp0.DIM)
    app.line(CX, CY - RADIUS, CX, CY + RADIUS, cp0.DIM)

    # rotating sweep (decorative)
    ang = (time.time() * 2.2) % (2 * math.pi)
    app.line(CX, CY, CX + int(RADIUS * math.sin(ang)), CY - int(RADIUS * math.cos(ang)),
             cp0.MID, width=1)

    # fading contacts (newest brightest)
    now = time.time()
    for c in contacts:
        age = now - c["t"]
        if age > c["ttl"]:
            continue
        f = 1.0 - age / c["ttl"]
        r = int(RADIUS * (1.0 - 0.85 * c["i"])) + int(c.get("rj", 0))
        r = max(8, min(RADIUS, r))
        bx = CX + int(r * math.sin(c["a"]))
        by = CY - int(r * math.cos(c["a"]))
        col = c["col"]
        rad = 2 + int(4 * f)
        app.draw.ellipse([bx - rad, by - rad, bx + rad, by + rad], fill=col)
        if f > 0.5:
            app.draw.ellipse([bx - rad - 3, by - rad - 3, bx + rad + 3, by + rad + 3],
                             outline=col)
    # you
    app.draw.ellipse([CX - 2, CY - 2, CX + 2, CY + 2], fill=cp0.WHITE)

    # readout panel
    i = st["i"]
    word, col = _status(i)
    if not st["ready"]:
        word, col = "...", cp0.MID
    app.text(PX, 30, word, size=22, bold=True, color=col)
    # intensity bar
    app.rect(PX, 60, 150, 12, color=cp0.DIM)
    app.rect(PX, 60, max(1, int(150 * i)), 12, fill=col)
    if st["ready"]:
        lvl = "%d dBm" % round(st["level"]) if st["level"] is not None else "--"
        app.text(PX, 80, "signal " + lvl, size=12, color=cp0.MID)
        app.text(PX, 96, "frames %.0f/s" % st["rate"], size=12, color=cp0.MID)
        app.text(PX, 112, "motion %3d%%" % int(round(i * 100)), size=12, color=cp0.MID)
    else:
        app.text(PX, 84, "listening for", size=12, color=cp0.MID)
        app.text(PX, 100, "frames...", size=12, color=cp0.MID)
    ap = st["ssid"] or "--"
    if st["channel"]:
        ap = "%s  c%s" % (ap, st["channel"])
    app.text(PX, 132, _fit(app, ap, 150, 12), size=12, color=cp0.WHITE)

    app.hint("tab graph  up/dn sens  a ap  r scan  ?")
    app.show()


def draw_graph(app, st, hist, sens, muted):
    app.clear()
    right = "FAKE" if st["fake"] else "sens %.1f" % sens
    app.title("motion · signal", right=right)
    x0, x1, y0, y1 = 8, W - 8, 34, 150
    app.rect(x0, y0, x1 - x0, y1 - y0, color=cp0.DIM)
    # motion threshold line (i = 0.22)
    thr_i = 0.22
    ty = int(y1 - (y1 - y0) * thr_i)
    app.line(x0, ty, x1, ty, cp0.WARN)
    n = x1 - x0
    pts = list(hist)[-n:]
    prev = None
    for k, i in enumerate(pts):
        x = x0 + k
        y = int(y1 - (y1 - y0) * max(0.0, min(1.0, i)))
        if prev is not None:
            app.line(prev[0], prev[1], x, y, cp0.GOOD, width=1)
        prev = (x, y)
    word, col = _status(st["i"])
    app.text(x0, y0 + 2, word, size=13, bold=True, color=col)
    if muted:
        app.text(0, y0 + 2, "mute", size=11, color=cp0.DIM, align="right", width=W - 10)
    app.hint("tab radar  up/dn sens  a ap  r scan  ?")
    app.show()


W = cp0.W


def acquire(app, sensor):
    """Scan + lock the strongest AP, showing a progress screen. Returns True on lock."""
    app.busy("waking the Alfa...")
    sensor.monitor_up()
    app.busy("scanning for an AP...")
    box = app.background(sensor.scan_aps)
    while not box["done"] and app.running:
        app.keys(0.1)
    aps = box.get("result") or []
    if not aps:
        app.esc_quits = False
        try:
            app.message("No access points heard on the Alfa.\n\nCheck that it is "
                        "plugged in, then press Esc and 'r' to rescan.",
                        title="motion")
        finally:
            app.esc_quits = True
        return False
    # Use the pinned SSID if it's in range, else the top-ranked AP from scan_aps.
    choice = aps[0]
    pref = load_pref()
    if pref:
        for a in aps:
            if a[1] == pref:
                choice = a
                break
    bssid, ssid, lvl, ch = choice
    sensor.lock_on(bssid, ssid, ch)
    return True


def pick_ap(app, sensor):
    """Scan, let you choose an AP to lock onto, and remember it. Returns True
    if a new AP was locked."""
    if sensor.fake:
        app.message("No adapter, running the demo signal.", title="motion")
        return False
    app.busy("scanning for APs...")
    sensor.monitor_up()
    box = app.background(sensor.scan_aps)
    while not box["done"] and app.running:
        app.keys(0.1)
    aps = box.get("result") or []
    if not aps:
        app.message("No access points heard. Check that the Alfa is plugged in.",
                    title="motion")
        return False
    pref = load_pref()
    labels, sel = [], 0
    for n, a in enumerate(aps):
        name = a[1] or "(hidden)"
        mark = "* " if a[1] and a[1] == pref else "  "
        labels.append("%s%s  %ddBm c%d" % (mark, name[:18], round(a[2]), a[3]))
        if a[1] and a[1] == pref:
            sel = n
    idx = app.menu(labels, title="pick AP", selected=sel)
    if idx is None:
        return False
    a = aps[idx]
    save_pref(a[1])
    sensor.lock_on(a[0], a[1], a[3])
    return True


def calibrate(app, sensor):
    """Learn the quiet-room score so motion is measured as a rise above it,
    whatever the locked AP's noise floor. Expects you to hold still."""
    scores, balances, t0 = [], [], time.time()
    while app.running and time.time() - t0 < 10:
        app.clear()
        app.title("motion", right="calibrating")
        app.text(0, 60, "hold still", size=18, bold=True, color=cp0.MID,
                 align="center", width=W)
        app.text(0, 88, "learning the quiet room...", size=12, color=cp0.DIM,
                 align="center", width=W)
        dots = "." * (1 + (app._frame // 6) % 3)
        app.text(0, 108, dots, size=14, color=cp0.DIM, align="center", width=W)
        app.show()
        app.keys(0.12)
        m = sensor.metrics()
        if m["ready"]:
            scores.append(m["score"])
            balances.append(m["balance"])
        if len(scores) >= 25:
            break
    base = statistics.median(scores) if scores else 0.6
    # The two antennas have a fixed gain offset, so the quiet balance is not
    # zero. Learning it keeps contacts from always leaning to one side.
    base_bal = statistics.median(balances) if balances else 0.0
    return base, base_bal


def main():
    app = cp0.App("motion", fps=20)
    sensor = sense.Sensor()
    if acquire(app, sensor):
        base, base_bal = calibrate(app, sensor)
    else:
        base, base_bal = 0.6, 0.0

    screen = "radar"
    sens = 2.5                 # score units above baseline for full intensity; lower = more sensitive
    i_ema = 0.0
    muted = False
    moving = False             # hysteresis state for the contact/beep decision
    contacts = []
    hist = []
    last_beep = 0.0
    last_contact = 0.0
    last_ok = time.time()      # last time frames were arriving (for auto re-acquire)
    try:
        while app.running:
            for k in app.keys():
                if k.name == "tab":
                    screen = "graph" if screen == "radar" else "radar"
                elif k.name in ("up", "f"):
                    sens = max(0.8, sens * 0.8)
                elif k.name in ("down", "x"):
                    sens = min(8.0, sens / 0.8)
                elif k.name == "m":
                    muted = not muted
                elif k.name in ("r", "b"):
                    if k.name == "r":
                        acquire(app, sensor)
                    base, base_bal = calibrate(app, sensor)
                    contacts, hist, i_ema = [], [], 0.0
                elif k.name == "a":
                    if pick_ap(app, sensor):
                        base, base_bal = calibrate(app, sensor)
                        contacts, hist, i_ema = [], [], 0.0
                elif k.name in ("?", "help"):
                    help_overlay(app)
            if not app.running:
                break

            m = sensor.metrics()
            # If the locked AP goes silent (you moved, or it dropped), rescan
            # and lock onto the best AP where you are now.
            if m["nsamp"] > 0:
                last_ok = time.time()
            elif not sensor.fake and time.time() - last_ok > 7.0:
                if acquire(app, sensor):
                    base, base_bal = calibrate(app, sensor)
                contacts, hist, i_ema = [], [], 0.0
                last_ok = time.time()
                continue

            if m["ready"]:
                dev = max(0.0, m["score"] - base)
                i_raw = min(1.0, dev / sens)
                # Reject single-chain glitches: real motion moves both antennas
                # together. Only near-zero or negative correlation is damped.
                corr = m.get("corr", 1.0)
                i_raw *= 1.0 if corr > 0.15 else max(0.0, corr / 0.15)
                if i_ema < 0.30:          # adapt the quiet baseline only when calm
                    base += (m["score"] - base) * 0.03
                    base_bal += (m["balance"] - base_bal) * 0.03
            else:
                i_raw = 0.0
            i_ema = i_ema * 0.6 + i_raw * 0.4
            # Hysteresis (enter at 0.22, leave below 0.12) so contacts and the
            # beep don't flicker around a single threshold.
            if i_ema >= 0.22:
                moving = True
            elif i_ema < 0.12:
                moving = False
            st = {"i": i_ema, "ready": m["ready"], "fake": sensor.fake,
                  "rate": m["rate"], "level": m.get("level"),
                  "balance": m.get("balance", 0.0), "ssid": sensor.ssid,
                  "channel": sensor.channel}
            hist.append(i_ema)
            if len(hist) > 320:
                hist = hist[-320:]

            now = time.time()
            if m["ready"] and moving:
                # There is no usable bearing (see help), so the angle is a wide
                # scatter around straight ahead. It fills the scope like a real
                # tracker; any lean off the quiet balance nudges it left or right.
                rel = st["balance"] - base_bal
                bias = max(-1.0, min(1.0, rel / 3.0))
                a = bias * math.radians(55) + random.gauss(0, math.radians(50))
                _, col = _status(i_ema)
                if now - last_contact > 0.25:
                    contacts.append({"t": now, "ttl": 1.6, "i": i_ema, "a": a,
                                     "col": col, "rj": random.uniform(-7, 7)})
                    last_contact = now
                # beep interval shortens as motion grows
                interval = max(0.22, 1.2 - i_ema)
                if not muted and now - last_beep > interval:
                    cp0.tone(freq=620 + int(520 * i_ema), ms=55, volume=0.35)
                    last_beep = now
            contacts = [c for c in contacts if now - c["t"] <= c["ttl"]][-12:]

            if screen == "radar":
                draw_radar(app, st, contacts, sens)
            else:
                draw_graph(app, st, hist, sens, muted)
    finally:
        sensor.stop()          # also reaps the tshark capture child


if __name__ == "__main__":
    main()
