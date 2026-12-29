#!/usr/bin/env python3
"""deauth: send 802.11 deauthentication frames, the active counterpart to attackwatch.

sentry listens for deauth floods; deauth sends them. A deauth frame is a short
management frame that says "you're disconnected now". In classic Wi-Fi these
frames are unauthenticated, so any device in monitor mode can forge one that
claims to be the access point, and clients obey it and drop off. That is the
classic Wi-Fi attack, and the reason 802.11w / PMF (Protected Management
Frames) exists.

The flow it demonstrates: send (this app), detect (attackwatch), then defend (turn
on PMF/WPA3 and watch the deauths stop working).

  targets   the access points around you (managed scan, no monitor needed yet)
  attack    pick an AP (your own network only), enable monitor on the adapter,
            then deauth the whole network (broadcast) or one client; f = continuous.
  ? help    why it works, the PMF defense, and the ethics line.

Sending deauth frames at networks you do not own or are not authorised to test
is illegal in most places. Every active step sits behind a monitor-capable
adapter and an explicit on-screen "this is my network" confirm. The built-in
wlan0 stays your uplink and is never touched.

The radio plumbing (airmon-ng / aireplay-ng / iw / sudo) is the shared
wifi_attack driver, gated on cp0.HEADLESS. Headless (a computer, or `cp0-app
test`) it serves sample data so every screen renders and nothing transmits.

Preview without a device:
    tools/cp0-preview apps/deauth
    tools/cp0-preview apps/deauth "wait:2 enter wait:1 space wait:1 esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# The shared WiFi-offense driver lives in the SDK (site-packages on the device).
# Add the repo SDK dir too so Mac dev/preview finds it.
_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

import cp0
import wifi_attack as wa

W, H = cp0.W, cp0.H

BURST = 10                 # deauth frames per press (aireplay --deauth count)
FLOOD_INTERVAL = 0.8       # seconds between bursts in continuous mode

ABOUT = (
    "deauth is the active twin of attackwatch: attackwatch hears deauth floods, deauth "
    "sends them.\n\n"
    "A deauth frame is a tiny 'you're disconnected' message. In classic Wi-Fi "
    "these management frames are not authenticated, so any adapter in monitor "
    "mode can forge one that claims to be the router, and the client believes "
    "it and drops off. Spam them and devices can't stay connected. Attackers do "
    "this to disrupt a network, or to force a device to reconnect so its "
    "handshake can be grabbed (then cracked offline), or to shove it onto a "
    "look-alike 'evil twin' AP.\n\n"
    "The defense is 802.11w / PMF (Protected Management Frames), on by default "
    "in WPA3. It signs management frames, so forged deauths are ignored. Try "
    "it: deauth your own AP and watch devices drop (and attackwatch light up); turn "
    "on WPA3/PMF and run it again, and the same attack does nothing. That is "
    "the whole point: send, detect (attackwatch), defend (PMF).\n\n"
    "Only send deauth at a network you own or are authorised to test. Touching "
    "others' networks is illegal in most places. deauth needs a monitor-capable "
    "adapter and an on-screen 'my network' confirm; the built-in wlan0 is never "
    "touched.\n\n"
    "Without a radio (headless or a computer) sample networks stand in and "
    "nothing is ever transmitted."
)


def confirm(app):
    """Own-network gate before any transmit. Returns True on an explicit yes.
    Defaults to cancel, so a stray Enter never transmits."""
    c = app.menu(["cancel", "yes · this is my network / lab"],
                 title="own network only · tx",
                 hint="up/down choose  enter ok  esc cancel")
    return c == 1


def sig_bars(sig):
    return "".join("|" if sig >= th else "." for th in (15, 35, 55, 75, 90))


# ---------------------------------------------------------------- targets view
def draw_targets(app, aps, sel, scanning, has_mon):
    app.clear()
    chip = "mon ready" if has_mon else "no monitor adapter"
    app.title("deauth", right=chip)
    if scanning and not aps:
        app.text(0, 92, "scanning...", size=15, color=cp0.MID, align="center", width=W)
        app.hint("esc quit")
        return
    if not aps:
        app.text(0, 84, "no networks found", size=15, color=cp0.MID, align="center", width=W)
        app.text(0, 104, "r rescan", size=12, color=cp0.DIM, align="center", width=W)
        app.hint("r rescan · ? · esc")
        return
    rows = []
    for n in aps:
        left = "ch%-3s %s" % (n["chan"], n["ssid"][:15])
        rows.append((left, "%3d %s" % (n["sig"], n["sec"])))
    app.list(rows, sel, y=30)
    app.hint("enter target · r rescan · ? · esc")


# ---------------------------------------------------------------- attack view
def draw_attack(app, ap, targets, tsel, monif, sent, last, flooding, scanning):
    app.clear()
    app.title(ap["ssid"][:18], right="ch %s" % ap["chan"])
    app.text(8, 28, ap["bssid"], size=12, color=cp0.DIM)
    app.text(8, 46, "target", size=11, color=cp0.DIM)
    y = 44
    for i, t in enumerate(targets[:4]):
        on = i == tsel
        app.text(70, y, t["label"], size=13, color=cp0.WHITE, bold=on)
        y += 17
    if scanning:
        app.text(70, y, "scanning clients...", size=11, color=cp0.DIM)

    status = "flooding" if flooding else ("sent %d" % sent if sent else "ready")
    col = cp0.BAD if flooding else (cp0.WARN if sent else cp0.MID)
    app.text(0, 118, status, size=20, bold=True, color=col, align="center", width=W)
    if last:
        app.text(0, 140, last, size=11, color=cp0.DIM, align="center", width=W)
    if not monif:
        app.hint("monitor off · esc back")
    else:
        app.hint("space burst · t flood · l clients · ? · esc")


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("deauth", fps=10)

    adapters = wa.list_adapters()
    mon = wa.monitor_adapter(adapters)
    monif = None

    mode = "targets"
    aps = []
    sel = 0
    ap = None
    targets = []           # [{label, client}]  client=None -> broadcast
    tsel = 0
    sent = 0
    last = ""
    flooding = False
    next_burst = 0.0

    scan_job = app.background(wa.scan_managed)
    client_job = None

    def rescan():
        nonlocal scan_job
        if scan_job is None:
            scan_job = app.background(wa.scan_managed)

    def build_targets(clients):
        t = [{"label": "broadcast (all devices)", "client": None}]
        for c in clients:
            t.append({"label": c["mac"], "client": c["mac"]})
        return t

    def enter_attack():
        nonlocal mode, ap, monif, targets, tsel, sent, last, flooding
        ap = aps[sel]
        if not mon:
            app.message("No monitor-capable adapter found.\n\nPlug in a "
                        "monitor-capable USB adapter (e.g. MT7612U). deauth has "
                        "to transmit, which the built-in wlan0 can't do (and we "
                        "never touch it anyway).",
                        title="need an adapter")
            return
        if not confirm(app):
            return
        app.busy("enabling monitor...")
        monif = wa.start_monitor(mon)
        if not monif:
            app.message("Could not enable monitor mode on the adapter.", title="monitor failed")
            return
        wa.set_channel(monif, ap["chan"])
        targets = build_targets(ap.get("clients", []))
        tsel = 0
        sent = 0
        last = ""
        flooding = False
        mode = "attack"

    def scan_clients():
        nonlocal client_job
        if client_job is None and monif:
            app.busy("sweeping for clients (8s)...")
            client_job = app.background(wa.scan_monitor, monif)

    def leave_attack():
        nonlocal mode, monif, flooding
        flooding = False
        wa.stop_monitor()
        monif = None
        mode = "targets"

    def fire():
        nonlocal sent, last
        t = targets[tsel] if targets else {"client": None}
        ok, msg = wa.deauth(monif, ap["bssid"], t["client"], count=BURST)
        if ok:
            sent += 1
        last = msg

    try:
        while app.running:
            app.esc_quits = (mode == "targets")

            if scan_job is not None and scan_job["done"]:
                aps = scan_job.get("result") or []
                sel = min(sel, max(0, len(aps) - 1))
                scan_job = None

            if client_job is not None and client_job["done"]:
                nets = client_job.get("result") or []
                for n in nets:
                    if ap and n["bssid"] == ap["bssid"]:
                        targets = build_targets(n.get("clients", []))
                        break
                tsel = min(tsel, max(0, len(targets) - 1))
                wa.set_channel(monif, ap["chan"])   # sweep moved us off-channel
                client_job = None

            # continuous flood
            if flooding and mode == "attack" and monif and time.time() >= next_burst:
                fire()
                next_burst = time.time() + FLOOD_INTERVAL

            for k in app.keys(0.08):
                if k.name in ("?", "help"):
                    was = flooding
                    flooding = False
                    app.message(ABOUT, title="deauth  about")
                    flooding = was
                    continue

                if mode == "targets":
                    if k.name in ("up", "k") and aps:
                        sel = (sel - 1) % len(aps)
                    elif k.name in ("down", "j") and aps:
                        sel = (sel + 1) % len(aps)
                    elif k.name == "enter" and aps:
                        enter_attack()
                    elif k.name == "r":
                        aps = []
                        rescan()

                elif mode == "attack":
                    if k.name == "esc":
                        leave_attack()
                    elif k.name in ("up", "k") and targets:
                        tsel = (tsel - 1) % len(targets)
                    elif k.name in ("down", "j") and targets:
                        tsel = (tsel + 1) % len(targets)
                    elif k.name in ("space", "enter"):
                        fire()
                    elif k.name == "t":
                        flooding = not flooding
                        next_burst = 0.0
                        if not flooding:
                            last = "flood stopped (sent %d bursts)" % sent
                    elif k.name == "l":
                        scan_clients()

            if mode == "targets":
                draw_targets(app, aps, sel, scan_job is not None, mon is not None)
            else:
                draw_attack(app, ap, targets, tsel, monif, sent, last, flooding,
                            client_job is not None)
            app.show()
    finally:
        wa.restore_all()


if __name__ == "__main__":
    main()
