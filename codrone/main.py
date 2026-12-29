#!/usr/bin/env python3
"""drone: a live BLE remote for the CoDrone Pro / Byrobot PETRONE.

A guided flight controller, not a run-once CLI. It scans for the drone, connects,
and shows telemetry (link, battery, flight state) with the live roll/pitch/yaw/
throttle as bars. Two control modes (Tab toggles):

  keys  two virtual sticks on the keyboard (the Cardputer has no joysticks):
            left  cluster  W Z X C  = throttle (W up / X down) + yaw (Z left / C right)
            right cluster  K B N M  = pitch   (K fwd / N back) + roll (B left / M right)
            Each press nudges that axis; it auto-recenters (step + decay) when idle.
  tilt  tilt the Cardputer to steer: tilt fwd/back = pitch, tilt left/right = roll
            (from the built-in IMU). Throttle and yaw stay on the left cluster keys,
            since they don't map to tilt. Recenters at level. The drone has no
            compass, so there is no heading lock; tilt is relative to level only.

Safety (flight is physically dangerous):
  * Arm and takeoff are each gated behind a y/n confirm. Throttle defaults to 0.
  * Space is the emergency stop (motors cut): always visible, reachable, instant.
  * Quitting while airborne sends land, then closes the BLE link cleanly.

FAKE vs REAL: drone.py keeps them apart. Headless with no CP0_REAL, a drone is
simulated so every screen previews; real BLE runs only on the device. Real BLE
paths are marked "NEEDS ON-DEVICE VERIFICATION" in drone.py.

Preview (no device):
    tools/cp0-preview apps/drone
    tools/cp0-preview apps/drone "wait:1 a y wait:1 t y wait:1 tab wait:1 l space esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import drone

W, H = cp0.W, cp0.H

STEP = 30.0          # how far one key press nudges an axis (taps accumulate)
DECAY = 8.0          # how fast an axis eases back to 0 each frame when idle

MODE_KEYS, MODE_TILT = 0, 1


# ---------------------------------------------------------------- control math
def _decay(v):
    if v > 0:
        return max(0.0, v - DECAY)
    if v < 0:
        return min(0.0, v + DECAY)
    return 0.0


def _nudge(v, d):
    return max(-100.0, min(100.0, v + d))


# ---------------------------------------------------------------- bars
def _bar(app, y, label, val):
    """A bidirectional bar for a -100..100 axis: label left, centred fill, value right."""
    x0, bw, h = 28, 240, 9
    cx = x0 + bw // 2
    app.text(8, y - 1, label, size=13, bold=True, color=cp0.MID)
    app.rect(x0, y, bw, h, color=cp0.DIM)
    app.line(cx, y, cx, y + h - 1, cp0.DIM)
    frac = max(-1.0, min(1.0, val / 100.0))
    half = (bw - 2) // 2
    length = int(abs(frac) * half)
    if length > 0:
        if frac > 0:
            app.rect(cx + 1, y + 1, length, h - 2, fill=cp0.WHITE)
        else:
            app.rect(cx - length, y + 1, length, h - 2, fill=cp0.WHITE)
    app.text(x0 + bw + 6, y - 1, "%+d" % int(round(val)), size=11, color=cp0.MID)


# ---------------------------------------------------------------- screens
def draw_fly(app, t, ctl, armed, flying, mode, imu, notice=None):
    batt = t["battery"]
    right = ("%d%%" % batt) if (t["connected"] and batt is not None) else "no link"
    app.title("codrone", right=right)

    # status chips
    w.chips(app, [("LINK", t["connected"]),
                  ("ARMED", armed),
                  ("FLY", flying),
                  ("TILT", mode == MODE_TILT and imu.ok)], y=27)

    # flight state (left) + always-visible emergency stop (right)
    app.text(8, 45, "state: %s" % t["flight_name"], size=13)
    app.rect(206, 42, 106, 20, color=cp0.WHITE)
    app.text(206, 46, "SPACE=STOP", size=12, bold=True, align="center", width=106)

    # battery bar
    frac = (batt or 0) / 100.0 if batt is not None else 0.0
    w.meter(app, 8, 66, 150, frac, value=("batt %d%%" % batt) if batt is not None else "batt --")

    # live control bars
    _bar(app, 84, "T", ctl["t"])
    _bar(app, 102, "Y", ctl["y"])
    _bar(app, 120, "P", ctl["p"])
    _bar(app, 138, "R", ctl["r"])

    if notice:
        app.hint(notice)
    elif flying:
        app.hint("l land · space stop · tab mode")
    else:
        app.hint("a arm · t takeoff · l land · tab mode · ? keys")


def draw_wait(app, t):
    app.title("codrone", right="link")
    msg = {"scanning": "scanning for drone...",
           "connecting": "connecting..."}.get(t["status"], t["status"])
    w.ctext(app, W // 2, 72, msg, size=15)
    if t["name"]:
        w.ctext(app, W // 2, 96, t["name"], size=12, color=cp0.MID)
    app.hint("esc cancel")


def draw_error(app, t):
    app.title("codrone", right="offline")
    w.ctext(app, W // 2, 60, "not connected", size=17)
    for i, ln in enumerate(app.wrap(t["error"] or "drone not found", size=12)[:2]):
        w.ctext(app, W // 2, 86 + i * 16, ln, size=12, color=cp0.MID)
    app.hint("r retry · ? help · esc")


def draw_setup(app):
    app.title("codrone", right="setup")
    w.ctext(app, W // 2, 54, "bluetooth is off", size=17)
    for i, ln in enumerate([
            "enable it on the device:",
            "sudo rfkill unblock bluetooth",
            "sudo systemctl enable --now bluetooth"]):
        w.ctext(app, W // 2, 84 + i * 16, ln, size=12, color=cp0.MID)
    app.hint("r retry · ? help · esc")


def confirm(app, right, question, detail, on_stop=None):
    """A y/n gate (arm / takeoff). Returns True only on y. Only ever shown on
    the ground; space still fires the emergency stop (on_stop) and cancels."""
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("codrone", right=right)
            app.text(8, 46, question, size=17, bold=True)
            for i, ln in enumerate(app.wrap(detail, size=13)[:3]):
                app.text(8, 78 + i * 17, ln, size=13, color=cp0.MID)
            app.hint("y yes · n cancel")
            app.show()
            for k in app.keys(0.5):
                if k.name == "y":
                    return True
                if k.name == "space" and on_stop:
                    on_stop()
                    return False
                if k.name in ("n", "esc", "del"):
                    return False
    finally:
        app.esc_quits = old
    return False


KEYS_FLY = [
    ("a", "arm / disarm (confirm; disarm only on the ground)"),
    ("t", "takeoff (confirm, needs armed)"),
    ("l", "land"),
    ("tab", "switch keys / tilt mode"),
    ("space", "emergency stop, cuts motors"),
    ("d/g", "throttle up/down"),
    ("q/e", "yaw left/right"),
    ("up/down", "pitch forward/back (keys mode)"),
    ("left/right", "roll left/right (keys mode)"),
]
KEYS_ERROR = [("r", "retry connecting")]


def help_screen(app, connected=True):
    app.message(
        "codrone flies the CoDrone Pro / PETRONE over Bluetooth, with two "
        "virtual sticks on the keyboard (the Cardputer has no joysticks). "
        "Each press nudges an axis; it recenters to 0 (hover) when you let go.\n\n"
        "tilt mode: tilt the Cardputer to steer pitch/roll instead. Throttle "
        "and yaw stay on the keys. Recenters when held level. The drone has "
        "no compass, so tilt is relative to level only; there is no heading "
        "lock.\n\n"
        "Throttle 0 = hover; the drone self-stabilises.\n\n"
        "safety: the emergency stop cuts the motors instantly and is always "
        "reachable. Quitting mid-air lands first. Fly only in a safe, open "
        "space with props clear.",
        title="codrone  keys", keys=KEYS_FLY if connected else KEYS_ERROR)


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("codrone", fps=20)

    if not drone.bt_ready():
        # device has no usable Bluetooth adapter: show setup help, r retries
        while app.running:
            app.clear()
            draw_setup(app)
            app.show()
            retry = False
            for k in app.keys(0.5):
                if k.name == "r":
                    retry = True
                elif k.name in ("?", "help"):
                    app.message("bluetooth is off; turn it on and retry.",
                                title="codrone  keys", keys=[("r", "retry detecting bluetooth")])
                elif k.name in ("esc", "del"):
                    app.quit()
            if retry and drone.bt_ready():
                break
        if not app.running:
            return

    d = drone.Drone()
    d.start()
    imu = drone.Imu()

    ctl = {"r": 0.0, "p": 0.0, "y": 0.0, "t": 0.0}
    armed = False
    flying = False
    mode = MODE_KEYS
    notice = [None, 0.0]         # (text, until): a non-blocking hint-line message
    last_mode = None             # last flight_mode seen in telemetry

    def say(text, secs=3.0):
        notice[0], notice[1] = text, time.monotonic() + secs

    def fail_text(what):
        err = d.telem().get("cmd_error") or "no reply"
        return "%s FAILED: %s" % (what, err)

    try:
        while app.running:
            app.esc_quits = True
            t = d.telem()
            st = t["status"]

            # -- not-flying screens -------------------------------------
            if st in ("scanning", "connecting", "idle"):
                app.clear()
                draw_wait(app, t)
                app.show()
                for k in app.keys(0.3):
                    if k.name in ("esc", "del"):
                        app.quit()
                continue
            if st in ("error", "disconnected"):
                flying = False
                armed = False
                last_mode = None
                app.clear()
                draw_error(app, t)
                app.show()
                for k in app.keys(0.4):
                    if k.name == "r":
                        # never start a second BLE worker while the old one lives
                        if d.close():
                            d = drone.Drone()
                            d.start()
                            last_mode = None
                    elif k.name in ("?", "help"):
                        help_screen(app, connected=False)
                    elif k.name in ("esc", "del"):
                        app.quit()
                continue

            # -- connected: the live fly screen -------------------------
            imu.poll()
            app.esc_quits = False      # Esc handled below so we can land first

            # telemetry confirms airborne: if the drone reports it entered an
            # airborne mode, keep streaming and land on exit even if our own
            # takeoff write looked like it failed. Only a transition counts, so
            # a stale "flight" report right after landing doesn't re-arm us.
            fm = t.get("flight_mode")
            if fm in drone.AIRBORNE_MODES and last_mode not in drone.AIRBORNE_MODES:
                flying = True
                armed = True
            last_mode = fm

            # a failing sensor drops tilt mode (sticks were already zeroed)
            if mode == MODE_TILT and not imu.ok:
                mode = MODE_KEYS
                ctl["p"] = ctl["r"] = 0.0
                say("TILT OFF: no IMU reading", 4.0)
                cp0.tone(400, 80)
            if flying and d.control_failing():
                say("LINK: control not reaching drone · space stop", 1.0)

            def estop():
                nonlocal flying, armed, ctl
                ctl = {"r": 0.0, "p": 0.0, "y": 0.0, "t": 0.0}
                if d.cmd_estop():
                    flying = False
                    armed = False
                    say("STOPPED", 2.0)
                else:
                    say(fail_text("STOP") + " · press space again", 6.0)
                cp0.tone(300, 120)

            for k in app.keys():
                n = k.name
                if n == "space":                         # emergency stop
                    estop()
                elif n == "tab":
                    if mode == MODE_KEYS and not imu.present:
                        say("tilt unavailable: no IMU")
                    else:
                        mode = MODE_TILT if mode == MODE_KEYS else MODE_KEYS
                        if mode == MODE_KEYS:
                            ctl["p"] = ctl["r"] = 0.0
                    cp0.tone(900, 30)
                elif n == "a":                           # arm / disarm
                    if flying:
                        # disarm sends nothing to the drone: refuse mid-air so we
                        # keep streaming controls and still land on exit
                        say("airborne: land (l) first, space = stop")
                        cp0.tone(400, 60)
                    elif armed:
                        if d.cmd_disarm():
                            armed = False
                            cp0.tone(600, 40)
                        else:
                            say(fail_text("disarm"))
                    elif confirm(app, "arm", "Arm the drone?",
                                 "Enters flight mode. Motors stay off until takeoff. "
                                 "Props clear, safe open space.", on_stop=estop):
                        if d.cmd_arm():
                            armed = True
                            cp0.tone(1200, 40)
                        else:
                            say(fail_text("arm"), 5.0)
                            cp0.tone(400, 80)
                elif n == "t":                           # takeoff
                    if flying:
                        say("already flying")
                    elif not armed:
                        say("arm first (press a), then takeoff")
                    elif confirm(app, "takeoff", "Take off now?",
                                 "The props will spin and the drone will climb. "
                                 "Keep clear. Space cuts the motors.", on_stop=estop):
                        ctl = {"r": 0.0, "p": 0.0, "y": 0.0, "t": 0.0}
                        if d.cmd_takeoff():
                            flying = True
                            cp0.tone(1400, 60)
                        else:
                            say(fail_text("takeoff"), 5.0)
                            cp0.tone(400, 80)
                elif n == "l":                           # land
                    if d.cmd_land():
                        flying = False
                        cp0.tone(700, 60)
                    else:
                        # still flying as far as we know: keep streaming
                        say(fail_text("LAND") + " · l retry, space stop", 6.0)
                        cp0.tone(400, 80)
                elif n in ("?", "help"):
                    if flying:
                        # help blocks this loop (controls + e-stop): ground only
                        say("help is grounded-only · l land, space stop")
                    else:
                        help_screen(app)
                elif n in ("esc", "del"):
                    app.quit()
                # ---- virtual sticks ----
                elif n == "d":
                    ctl["t"] = _nudge(ctl["t"], STEP)
                elif n == "g":
                    ctl["t"] = _nudge(ctl["t"], -STEP)
                elif n == "q":
                    ctl["y"] = _nudge(ctl["y"], -STEP)
                elif n == "e":
                    ctl["y"] = _nudge(ctl["y"], STEP)
                elif mode == MODE_KEYS and n == "up":
                    ctl["p"] = _nudge(ctl["p"], STEP)
                elif mode == MODE_KEYS and n == "down":
                    ctl["p"] = _nudge(ctl["p"], -STEP)
                elif mode == MODE_KEYS and n == "left":
                    ctl["r"] = _nudge(ctl["r"], -STEP)
                elif mode == MODE_KEYS and n == "right":
                    ctl["r"] = _nudge(ctl["r"], STEP)

            if not app.running:
                break

            # recenter idle axes; in tilt mode pitch/roll track the device tilt
            ctl["t"] = _decay(ctl["t"])
            ctl["y"] = _decay(ctl["y"])
            if mode == MODE_TILT and imu.ok:
                ctl["p"] = drone.tilt_to_axis(imu.pitch)
                ctl["r"] = drone.tilt_to_axis(imu.roll)
            else:
                ctl["p"] = _decay(ctl["p"])
                ctl["r"] = _decay(ctl["r"])

            # stream control only while airborne (throttle 0 default otherwise)
            if flying and t["connected"]:
                d.control(ctl["r"], ctl["p"], ctl["y"], ctl["t"])

            if notice[0] and time.monotonic() > notice[1]:
                notice[0] = None
            app.clear()
            draw_fly(app, t, ctl, armed, flying, mode, imu, notice[0])
            app.show()
    finally:
        try:
            airborne = d.telem().get("flight_mode") in drone.AIRBORNE_MODES
            if flying or airborne:
                # safer than cutting motors on an accidental quit; retry once
                if not d.cmd_land():
                    time.sleep(0.2)
                    d.cmd_land()
                time.sleep(0.3)
        except Exception:  # noqa: BLE001
            pass
        d.close()


if __name__ == "__main__":
    main()
