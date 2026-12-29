#!/usr/bin/env python3
"""handshake: capture a WPA handshake or PMKID from your own Wi-Fi network,
then crack it, in one guided flow.

No command to type: pick your network, confirm, watch the capture, then crack
it with hashcat against rockyou. It joins what `recon` (capture) and `recover`
(crack) do separately into one walk-through, for someone who just wants to
test one network's password.

  idle       what a handshake is, in plain words, and "space to find networks"
  networks   nearby APs (monitor mode): ssid, channel, signal, client count
  confirm    names exactly what happens next before anything transmits;
             space capture, esc cancel; deauth is a toggle here, default off
  capturing  live progress; "handshake captured" / "pmkid captured" when one
             lands, with the saved file
  crack      hashcat + rockyou (mode 22000): progress, speed, the result
  ? help     the concept + ethics, reachable anywhere; esc backs out
  v          the raw tool output, where there is any

Only capture or crack handshakes on networks you own, or are explicitly
allowed to test. With no monitor-capable adapter (or headless/preview), a
sample network list, a sample capture and a sample crack stand in so every
screen renders; nothing is ever transmitted, deauthed, or hashcat'd there.

Preview with no device, radio or tools:
    tools/cp0-preview apps/handshake \
        "space wait:1 enter space wait:3 enter wait:3 ? esc v esc esc"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import handshake as H
import wifi_attack as wa      # path is set up by handshake.py's own import of it

W, H_ = cp0.W, cp0.H

ABOUT = (
    "handshake captures a Wi-Fi handshake (or a PMKID) from a network, then "
    "tries to crack it offline.\n\n"
    "Every time a phone or laptop joins a Wi-Fi network, it does a short "
    "exchange with the router called a handshake. Capturing that exchange "
    "lets you test, offline, whether the password behind it is weak. A PMKID "
    "is a shortcut some routers leak without waiting for a device to join.\n\n"
    "Nothing transmits on its own. Picking a network just lists what's "
    "already in the air. The confirm screen is the only step that turns the "
    "radio loose to listen, and only if you opt into deauth there does it "
    "also send a few frames to nudge a connected device into reconnecting.\n\n"
    "Once something is captured, crack runs hashcat against it with rockyou, "
    "14 million real passwords leaked in an old breach. If your password is "
    "in there, anyone with a laptop could find it the same way.\n\n"
    "Keys: space moves forward at each step, enter picks a network, esc "
    "cancels or backs out, v shows the raw tool output.\n\n"
    "Only use this on networks you own. Capturing or deauthing a network "
    "that isn't yours is illegal in most places.\n\n"
    "The defender's side is attackwatch: the optional deauth step emits the same "
    "flood attackwatch listens for, and WPA3/PMF stops the handshake being forced "
    "loose in the first place."
)

SEC_HELP = {
    "open": "no password: anyone can join, nothing to crack here",
    "wep": "ancient and broken already, no handshake needed",
    "wpa": "old wpa1, weak",
    "wpa2": "the common lock: a handshake protects the password",
    "wpa3": "the newest lock: no offline handshake crack",
    "wpa2ent": "enterprise login, not a single shared key",
    "wpa3ent": "enterprise, newest",
}


def sec_help(sec):
    return SEC_HELP.get((sec or "open").lower(), "an unknown lock type")


# ---------------------------------------------------------------- idle
def draw_idle(app):
    app.title("handshake", right=H.mode())
    app.text(0, 40, "capture a handshake", size=17, bold=True,
              align="center", width=W)
    lines = ("Every time a device joins a Wi-Fi",
             "network it does a short handshake.",
             "Capture it and test the password",
             "offline, on a network you own.")
    for i, ln in enumerate(lines):
        app.text(0, 64 + i * 13, ln, size=12, color=cp0.MID, align="center", width=W)
    app.text(0, H_ - 40, "only networks you own", size=11, color=cp0.DIM,
              align="center", width=W)
    app.text(0, H_ - 26, "space to find networks", size=12, align="center", width=W)
    app.hint("space start · ? help · esc quit")


# ---------------------------------------------------------------- networks
def draw_networks(app, nets, sel, monif, scanning):
    mode_lbl = "monitor" if monif else "scan only"
    app.title("handshake", right="%d nets / %s" % (len(nets), mode_lbl))
    if scanning and not nets:
        app.text(0, 84, "scanning...", size=14, color=cp0.MID, align="center", width=W)
        app.hint("esc cancel")
        return
    if not nets:
        app.text(0, 84, "no networks found", size=14, color=cp0.MID, align="center", width=W)
        app.hint("space rescan · ? help · esc")
        return
    rows = []
    for n in nets:
        nc = len(n.get("clients", []))
        left = "ch%-3s %s" % (n.get("chan", "?"), n["ssid"][:17])
        right = "%3d%% %s" % (n.get("sig", 0), ("%dc" % nc) if monif else "")
        rows.append((left, right))
    app.list(rows, sel, y=30)
    if not monif:
        app.text(0, H_ - 20, "no monitor adapter: client counts hidden", size=10,
                  color=cp0.DIM, align="center", width=W)
    app.hint("enter pick · space rescan · ? · esc")


# ---------------------------------------------------------------- confirm
def draw_confirm(app, n, deauth_on):
    app.title("confirm", right=n["ssid"][:14])
    app.text(8, 26, "target", size=11, color=cp0.DIM)
    app.text(8, 26, "%s  ch %s" % (n["bssid"], n.get("chan", "?")), size=12,
              align="right", width=W - 16)
    lines = ["listen on channel %s for a handshake" % n.get("chan", "?"),
              "from \"%s\"." % n["ssid"][:28]]
    y = 46
    for ln in lines:
        app.text(0, y, ln, size=12, align="center", width=W)
        y += 15
    y += 4
    note = H.deauth_note(deauth_on)
    for ln in app.wrap(note, width=W - 20, size=11):
        app.text(10, y, ln, size=11, color=cp0.MID)
        y += 13
    app.rect(8, H_ - 48, W - 16, 22, color=cp0.WHITE if deauth_on else cp0.DIM)
    app.text(0, H_ - 42, "deauth: %s" % ("on" if deauth_on else "off"), size=12,
              bold=deauth_on, align="center", width=W)
    app.hint("space capture · d deauth · ? · esc cancel")


# ---------------------------------------------------------------- capturing
def draw_capturing(app, cap, tick):
    app.title("capturing", right=cap.ssid[:16])
    if cap.error:
        app.text(0, 70, cap.error, size=13, color=cp0.MID, align="center", width=W)
        app.hint("esc back")
        return
    app.text(8, 28, "target", size=11, color=cp0.DIM)
    app.text(8, 28, "%s ch%s" % (cap.bssid, cap.chan), size=11, align="right", width=W - 16)
    app.text(8, 44, "deauth", size=11, color=cp0.DIM)
    app.text(8, 44, "on" if cap.deauth else "off", size=11, align="right", width=W - 16)
    if cap.got:
        app.rect(8, 70, W - 16, 42, color=cp0.WHITE)
        label = "handshake captured" if cap.kind == "handshake" else "pmkid captured"
        app.text(0, 78, label, size=15, bold=True, align="center", width=W)
        app.text(0, 98, os.path.basename(cap.out_path)[:38], size=10, color=cp0.MID,
                  align="center", width=W)
        app.hint("enter crack · v raw · esc back")
    else:
        spin = "|/-\\"[(tick // 2) % 4]
        app.text(0, 76, "%s listening  %ds" % (spin, int(cap.elapsed)), size=14,
                  align="center", width=W)
        w.meter(app, 44, 104, W - 88, (int(cap.elapsed) % 6) / 5.0)
        app.text(0, 118, "waiting for a client to (re)connect..." if cap.ap.get("clients")
                  else "listening for a clientless pmkid...", size=10, color=cp0.DIM,
                  align="center", width=W)
        app.hint("v raw · ? help · esc stop")


# ---------------------------------------------------------------- crack
def draw_crack(app, cr, tick):
    app.title("crack", right="rockyou")
    app.text(8, 26, "tool", size=11, color=cp0.DIM)
    app.text(8, 26, "hashcat -m 22000", size=12, align="right", width=W - 16)
    if cr.error:
        for i, ln in enumerate(app.wrap(cr.error, width=W - 16, size=13)[:3]):
            app.text(8, 56 + i * 16, ln, size=13, color=cp0.MID)
        app.hint("esc back")
        return
    if cr.done and cr.found:
        app.rect(8, 60, W - 16, 48, color=cp0.WHITE)
        app.text(0, 68, "password found", size=11, color=cp0.MID, align="center", width=W)
        app.text(0, 82, cr.found[:26], size=18, bold=True, align="center", width=W)
        app.text(0, 112, "this is your own network, change it if it's weak",
                  size=10, color=cp0.DIM, align="center", width=W)
        app.hint("v raw · esc back")
        return
    if cr.done:
        app.text(0, 70, "not in rockyou", size=16, bold=True, align="center", width=W)
        app.text(0, 92, "that password held against 14M leaked ones.",
                  size=11, color=cp0.DIM, align="center", width=W)
        app.text(0, 106, "still only as safe as its weakest link.",
                  size=11, color=cp0.DIM, align="center", width=W)
        app.hint("v raw · esc back")
        return
    spin = "|/-\\"[(tick // 3) % 4]
    app.text(0, 58, "%s cracking...  %ds" % (spin, int(cr.elapsed)), size=14,
              align="center", width=W)
    w.meter(app, 20, 92, W - 60, cr.pct / 100.0)
    app.text(0, 100, "%.1f%%" % cr.pct, size=11, color=cp0.DIM, align="right", width=W - 12)
    app.text(0, 116, cr.speed or "measuring speed...", size=11, color=cp0.DIM,
              align="center", width=W)
    app.hint("v raw · ? help · esc stop")


# ---------------------------------------------------------------- overlays
def show_help(app, screen, n, deauth_on):
    if screen == "confirm" and n is not None:
        lines = ["%s: %s" % (n["ssid"][:26], sec_help(n.get("sec"))), "",
                  "Deauth, if you turn it on, sends a handful of frames "
                  "telling a connected device to disconnect. Most phones and "
                  "laptops reconnect in a second or two, redoing the "
                  "handshake right in front of the capture. It only touches "
                  "the one network you picked.", "",
                  H.deauth_note(deauth_on), "", "Own gear only."]
        app.message("\n".join(lines), title="this network")
    else:
        app.message(ABOUT, title="handshake  about")


def show_raw(app, lines):
    app.message("\n".join(lines) if lines else "no raw output yet.",
                 title="raw output")


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("handshake", fps=12)
    ads = H.adapters()
    mon = H.monitor_adapter(ads)
    monif = None

    screen = "idle"
    nets = []
    sel = 0
    scan_job = None
    cur = None
    deauth_on = False
    cap = None
    cr = None
    raw = []
    tick = 0

    def enable_monitor():
        nonlocal monif
        if monif or not mon:
            return
        monif = wa.start_monitor(mon)

    def rescan():
        nonlocal scan_job
        if scan_job is None:
            scan_job = app.background(H.scan_networks, monif)

    try:
        while app.running:
            app.esc_quits = (screen == "idle")

            if scan_job is not None and scan_job.get("done"):
                nets = scan_job.get("result") or []
                sel = min(sel, max(0, len(nets) - 1))
                scan_job = None

            if screen == "capturing" and cap:
                cap.poll()

            for k in app.keys(0.08):
                n = k.name
                if n in ("?", "help"):
                    show_help(app, screen, cur if screen in ("confirm",) else None, deauth_on)
                    continue
                if n == "v" and screen in ("capturing", "crack"):
                    lines = (cap.log if screen == "capturing" and cap else
                              cr.log if screen == "crack" and cr else [])
                    show_raw(app, lines)
                    continue

                if screen == "idle":
                    if n == "space":
                        enable_monitor()
                        rescan()
                        screen = H.next_screen("idle", "start")   # -> networks

                elif screen == "networks":
                    if n in ("down", "j") and nets:
                        sel = min(len(nets) - 1, sel + 1)
                    elif n in ("up", "k"):
                        sel = max(0, sel - 1)
                    elif n == "enter" and nets:
                        cur = nets[sel]
                        deauth_on = False
                        screen = H.next_screen("networks", "pick")  # -> confirm
                    elif n == "space":
                        rescan()
                    elif n in ("esc", "del"):
                        screen = H.next_screen("networks", "back")  # -> idle

                elif screen == "confirm":
                    if n == "d":
                        deauth_on = not deauth_on
                    elif n == "space":
                        raw = []
                        cap = H.Capture(monif, cur, deauth=deauth_on)
                        screen = H.next_screen("confirm", "go")     # -> capturing
                    elif n in ("esc", "del"):
                        screen = H.next_screen("confirm", "back")   # -> networks

                elif screen == "capturing":
                    if n == "enter" and cap and cap.got:
                        hc = cap.hc_path
                        if hc:
                            cr = H.Crack(hc)
                            screen = H.next_screen("capturing", "crack")  # -> crack
                    elif n in ("esc", "del"):
                        if cap:
                            cap.stop()
                        screen = H.next_screen("capturing", "back")  # -> confirm

                elif screen == "crack":
                    if n in ("esc", "del"):
                        if cr:
                            cr.stop()
                        cr = None
                        screen = H.next_screen("crack", "back")      # -> capturing

            if not app.running:
                break
            tick += 1

            app.clear()
            if screen == "idle":
                draw_idle(app)
            elif screen == "networks":
                draw_networks(app, nets, sel, monif, scan_job is not None)
            elif screen == "confirm":
                draw_confirm(app, cur, deauth_on)
            elif screen == "capturing":
                draw_capturing(app, cap, tick)
            elif screen == "crack":
                draw_crack(app, cr, tick)
            app.show()
    finally:
        if cr:
            cr.stop()
        if cap:
            cap.stop()
        if monif:
            wa.stop_monitor()
        wa.kill_all()


if __name__ == "__main__":
    main()
