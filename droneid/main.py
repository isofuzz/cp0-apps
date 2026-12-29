#!/usr/bin/env python3
"""droneid: what drones are flying near you?

Most consumer drones broadcast an open "Remote ID" beacon -- their ID, usually
their position and altitude, sometimes the operator's ID. droneid listens for
those beacons over Bluetooth and lists what it hears. It only listens: unlike the
`drone` app (which flies one), droneid never transmits or connects.

  idle      what this does, and "space to watch"
  watching  how many drones are in range, each with its ID and signal
  detail    enter on a drone: ID, type, operator, position/altitude, operator
            position, area and class (System message); up/down = next drone
  ? help    the idea in plain words, with the ethics line
  v         the raw beacon: each message as hex, then the decoded fields

Bluetooth path only; Wi-Fi Remote ID needs a monitor-mode adapter and is a TODO.

Preview:
    tools/cp0-preview apps/droneid "space wait:2 enter esc ? esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import droneid as D

W, H = cp0.W, cp0.H

ABOUT = (
    "droneid lists drones that are broadcasting their Remote ID near you.\n\n"
    "Most consumer drones are required to transmit an open, unencrypted beacon "
    "called Remote ID (OpenDroneID / ASTM F3411). Anyone with a receiver can read "
    "it. It carries the drone's ID, usually its GPS position and altitude, and "
    "sometimes the operator's registration ID.\n\n"
    "droneid listens for those beacons over Bluetooth and shows what it finds. It "
    "accumulates each drone's details as more beacons arrive, since a drone sends "
    "its ID, its location and its operator ID in separate packets. The System "
    "message adds where the operator stands (or the take-off point), the area "
    "the flight covers and, in the EU, the drone's category and class.\n\n"
    "It only LISTENS. This is the opposite of the codrone app, which controls a "
    "drone -- droneid never transmits, connects, pairs, or commands anything. The "
    "beacons it reads are the ones every compliant drone is already shouting.\n\n"
    "Coverage: Remote ID can also travel over Wi-Fi (in beacon tags or NAN "
    "frames), but receiving that needs a monitor-mode Wi-Fi adapter and is not "
    "wired up yet. This version reads the Bluetooth path, which the Zero's "
    "built-in radio can hear.\n\n"
    "Ethics: this is public safety information, meant for awareness. Respect "
    "operators' privacy; don't use it to interfere with anyone's flight."
)

KEYS_IDLE = [("space", "start watching")]
KEYS_WATCHING = [
    ("enter", "drone detail"),
    ("v", "raw beacon of the selected drone"),
    ("up/down", "select drone"),
]
KEYS_DETAIL = [
    ("up/down", "previous/next drone"),
    ("v", "raw beacon"),
]
FIELDS = (("id", "uas id"), ("ua_type", "type"), ("lat", "lat"), ("lon", "lon"),
          ("alt", "alt m"), ("speed", "speed m/s"), ("heading", "heading"),
          ("self_id", "self id"), ("operator_id", "operator id"),
          ("op_loc_type", "operator at"), ("op_lat", "operator lat"),
          ("op_lon", "operator lon"), ("op_alt", "operator alt m"),
          ("area_count", "aircraft in area"), ("area_radius", "area radius m"),
          ("area_floor", "area floor m"), ("area_ceiling", "area ceiling m"),
          ("eu_class", "eu class"), ("sys_time", "system time"))


def raw_text(dr):
    """The v view: every ODID message heard from this drone as hex, then each
    decoded field by name."""
    out = ["%s · %s dBm" % (dr["address"], dr["rssi"] if dr.get("rssi") is not None else "?"), ""]
    for name, hx in sorted((dr.get("msgs") or {}).items()):
        out += ["%s:" % name, hx, ""]
    for k, label in FIELDS:
        if k in dr:
            v = dr[k]
            if k == "sys_time":
                v = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(v))
            out.append("%s: %s" % (label, v))
    return "\n".join(out)


def trunc(s, n):
    return s if len(s) <= n else s[:n - 1] + "…"


def draw_idle(app):
    app.clear()
    app.title("droneid", right="remote id")
    app.text(0, 34, "drone spotter", size=18, bold=True, align="center", width=W)
    app.text(0, 62, "listens for the Remote ID beacons", size=13,
             color=cp0.MID, align="center", width=W)
    app.text(0, 80, "that nearby drones broadcast", size=13,
             color=cp0.MID, align="center", width=W)
    app.text(0, 98, "bluetooth · listen only, never flies", size=12,
             color=cp0.DIM, align="center", width=W)
    app.text(0, 126, "space to watch", size=15, bold=True, color=cp0.ACCENT,
             align="center", width=W)
    app.hint("space watch · ? help · esc quit")
    app.show()


def draw_watch(app, st, sel):
    app.clear()
    drones = st["drones"]
    app.title("droneid", right="%d drone%s" % (len(drones), "" if len(drones) == 1 else "s"))
    if st["err"]:
        app.text(0, 40, "no bluetooth", size=20, bold=True, color=cp0.WARN,
                 align="center", width=W)
        y = 76
        for ln in app.wrap(st["err"], W - 24, 13)[:4]:
            app.text(0, y, ln, size=13, color=cp0.MID, align="center", width=W)
            y += 16
        app.hint("? help · esc back")
        app.show()
        return []
    if st["scans"] == 0:
        app.text(0, 70, "listening…", size=18, color=cp0.MID, align="center", width=W)
        app.hint("? help · esc back")
        app.show()
        return []
    if not drones:
        app.text(0, 54, "no drones heard", size=18, color=cp0.GOOD,
                 align="center", width=W)
        app.text(0, 80, "Remote ID beacons will appear here", size=12,
                 color=cp0.DIM, align="center", width=W)
        app.hint("? help · esc back")
        app.show()
        return []
    app.text(10, 26, "%d drone%s" % (len(drones), "" if len(drones) == 1 else "s"),
             size=22, bold=True, color=cp0.ACCENT)
    lines = []
    for dr in drones:
        name = dr.get("id") or dr["address"]
        rssi = dr.get("rssi")
        tag = "fix" if "lat" in dr else (dr.get("ua_type", "?")[:6])
        right = "%s %s" % ("%d" % rssi if rssi is not None else "–", tag)
        lines.append((trunc(name, 17), right, cp0.WHITE))
    app.list(lines, min(sel, max(0, len(lines) - 1)), y=58, row_h=18, size=14)
    app.hint("enter detail · v raw · ? · esc")
    app.show()
    return drones


def draw_detail(app, dr):
    app.clear()
    app.title("droneid", right=dr.get("ua_type", "drone"))
    app.text(8, 24, trunc(dr.get("id") or "(no id)", 24), size=16, bold=True)
    app.text(8, 44, "%s · %s dBm" % (dr["address"],
             "%d" % dr["rssi"] if dr.get("rssi") is not None else "—"),
             size=12, color=cp0.MID)
    y = 64
    if "lat" in dr and "lon" in dr:
        app.text(8, y, "pos  %.5f, %.5f" % (dr["lat"], dr["lon"]), size=12,
                 color=cp0.GOOD)
        y += 16
    bits = []
    if "alt" in dr:
        bits.append("alt %.0fm" % dr["alt"])
    if "speed" in dr:
        bits.append("%.0f m/s" % dr["speed"])
    if "heading" in dr:
        bits.append("hdg %d°" % dr["heading"])
    if bits:
        app.text(8, y, " · ".join(bits), size=12, color=cp0.MID)
        y += 16
    if dr.get("operator_id"):
        app.text(8, y, "operator  " + trunc(dr["operator_id"], 22), size=12,
                 color=cp0.WHITE)
        y += 16
    if "op_lat" in dr:
        where = "op " if dr.get("op_loc_type") != "take-off point" else "takeoff "
        app.text(8, y, "%s %.5f, %.5f" % (where, dr["op_lat"], dr["op_lon"]), size=12,
                 color=cp0.WHITE)
        y += 16
    sysbits = []
    if dr.get("area_radius"):
        sysbits.append("area %dm" % dr["area_radius"])
    if "area_ceiling" in dr:
        sysbits.append("ceil %.0fm" % dr["area_ceiling"])
    if dr.get("eu_class"):
        sysbits.append("eu " + dr["eu_class"])
    if sysbits:
        app.text(8, y, " · ".join(sysbits), size=12, color=cp0.MID)
        y += 16
    if dr.get("self_id") and y <= 128:
        app.text(8, y, trunc(dr["self_id"], 34), size=12, color=cp0.MID)
        y += 16
    if "lat" not in dr and y <= 128:
        app.text(8, max(y, 128), "(no position in its beacons yet)", size=11,
                 color=cp0.DIM)
    app.hint("up/down drone · v raw · ? · esc")
    app.show()


def main():
    app = cp0.App("droneid", fps=8)
    watch = None
    screen, sel, detail = "idle", 0, None
    order = []
    try:
        while app.running:
            app.esc_quits = (screen == "idle")
            for k in app.keys(0.1):
                if k.name in ("?", "help"):
                    app.esc_quits = False
                    keys = {"watching": KEYS_WATCHING, "idle": KEYS_IDLE,
                            "detail": KEYS_DETAIL}.get(screen)
                    app.message(ABOUT, title="droneid  about", keys=keys)
                elif screen == "idle":
                    if k.name == "space":
                        watch = D.Watcher()
                        watch.start()
                        screen, sel = "watching", 0
                elif screen == "watching":
                    if k.name == "up":
                        sel = max(0, sel - 1)
                    elif k.name == "down":
                        sel = min(max(0, len(order) - 1), sel + 1)
                    elif k.name == "v":
                        dr = order[min(sel, len(order) - 1)] if order else None
                        app.message(raw_text(dr) if dr else "(no drones)",
                                    title="raw beacon  (%s)" % D.mode())
                    elif k.name == "enter" and order:
                        detail = order[min(sel, len(order) - 1)]
                        screen = "detail"
                    elif k.name == "esc":
                        watch.stop()
                        watch, screen = None, "idle"
                elif screen == "detail":
                    if k.name == "esc":
                        screen = "watching"
                    elif k.name in ("up", "down"):
                        drones = watch.status()["drones"]
                        if drones:
                            i = next((j for j, dr in enumerate(drones)
                                      if dr["address"] == detail["address"]), 0)
                            i = (i + (1 if k.name == "down" else -1)) % len(drones)
                            detail, sel = drones[i], i
                    elif k.name == "v":
                        cur = next((dr for dr in watch.status()["drones"]
                                    if dr["address"] == detail["address"]), detail)
                        app.message(raw_text(cur), title="raw beacon  (%s)" % D.mode())
            if not app.running:
                break

            if screen == "idle":
                draw_idle(app)
                continue
            st = watch.status()
            if screen == "watching":
                order = draw_watch(app, st, sel) or []
            else:
                cur = next((dr for dr in st["drones"]
                            if dr["address"] == detail["address"]), detail)
                draw_detail(app, cur)
    finally:
        if watch:
            watch.stop()


if __name__ == "__main__":
    main()
