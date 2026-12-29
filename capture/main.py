#!/usr/bin/env python3
"""capture: an adapter-aware Wi-Fi recon and capture tool for the CardputerZero.

The app adapts to what's plugged in. It enumerates the Wi-Fi interfaces and
shows, chips-style, what each one can do:
  * the built-in wlan0 is managed-only and carries the default route, so it scans
    only. It is never put into monitor mode; it stays your uplink.
  * a monitor-capable USB adapter (any chipset: MT7612U, RTL8812AU, AR9271...)
    lights up the recon features:
    monitor mode, associated-client discovery, WPA handshake capture, PMKID
    capture, and targeted deauth.
With no monitor adapter the app says so and offers scan only.

Screens (a clean B/W flow, not raw tool dumps):
  * scan    the networks as a radar and a ranked list (signal/SSID/security/chan);
            in monitor mode each AP also shows its associated clients.
  * detail  one AP: signal/security/channel/BSSID and its clients, with actions.
  * capture a live status screen: airodump targets the AP's channel/BSSID,
            optional deauth to force a handshake, then detect and save the .pcap.
  * pmkid   clientless PMKID grab via hcxdumptool (if installed).
  * crack   pick a wordlist from ~/wordlists and run hashcat/aircrack on-device
            (fast.txt is quick; rockyou/mega warn first), or show the offline
            command for running the full list on a real machine.

For your own networks and isolated field testing only: monitor, capture, PMKID
and deauth. The active features sit behind both a monitor-capable adapter and an
explicit on-screen "this is my network" confirm.

The hardware plumbing (iw / airmon-ng / airodump-ng / aireplay-ng / hcxdumptool
/ sudo) is in backend.py, gated on cp0.HEADLESS. Under the preview (and
`cp0-app test`) it serves FAKE data so every screen renders; every real path is
marked NEEDS ON-DEVICE VERIFICATION there.

Preview (no device):
    tools/cp0-preview apps/recon
    tools/cp0-preview apps/recon wait:1 enter wait:1 c enter wait:4 h esc esc esc
"""
import hashlib
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import backend as be

W, H = cp0.W, cp0.H


# ---------------------------------------------------------------- helpers
def _bearing(bssid):
    return int(hashlib.md5(bssid.encode()).hexdigest(), 16) % 360


def adapter_chips(app, adapters, monif):
    """The chips row: one pill per Wi-Fi interface + its capability."""
    items = []
    for a in adapters:
        if a["default_route"]:
            items.append(("%s scan" % a["ifname"], True))
        elif a["capable"]:
            lab = "%s mon" % (monif or a["ifname"])
            items.append((lab, True, bool(monif)))
    if not any(a["capable"] for a in adapters):
        items.append(("no monitor adapter", False))
    w.chips(app, items, y=27)


def confirm(app, ssid):
    """Own-network gate before any active (monitor) feature. Returns True on yes."""
    c = app.menu(["yes - this is my network", "cancel"],
                 title="own gear only", hint="enter choose  esc cancel")
    return c == 0


def net_sig(n):
    return n.get("sig", 0)


# ---------------------------------------------------------------- teaching (?)
SECURITY_HELP = {
    "open": "no password, anyone can join and traffic is in the clear",
    "wep": "ancient and broken, crackable in minutes, treat as open",
    "wpa": "old wpa1, weak, prefer wpa2/3",
    "wpa2": "the common modern lock (a handshake protects the password)",
    "wpa3": "the newest lock, no offline handshake crack (uses SAE)",
    "wpa2ent": "enterprise login (a username and a radius server, not one key)",
    "wpa3ent": "enterprise, newest",
}


def security_help(sec):
    return SECURITY_HELP.get((sec or "open").lower(), "an unknown lock type")


ABOUT = (
    "capture finds the Wi-Fi networks around you and shows each one's signal, "
    "channel and security, a radar for the air.\n\n"
    "Each blip is an access point (a network). Signal is how strong it is here "
    "(closer is stronger). Channel is the slice of the band it uses. Security is "
    "how it's locked: open (none), wep (broken), wpa2/wpa3 (modern). With a "
    "monitor-capable USB adapter you also see the clients on each network, and "
    "can capture a handshake.\n\n"
    "A handshake is the short exchange a device and the router do when the "
    "device joins. Capturing it lets you test the password offline, on a real "
    "computer. Nothing is ever sent over the air at the network.\n\n"
    "The menu holds monitor mode, pmkid, adapters and legal. For free typing, "
    "drop to the Kali terminal (gh0st kali).\n\n"
    "Ethics: only capture or deauth on networks you own or are allowed to test, "
    "such as a lab or your own AP. Touching others' networks is illegal in most "
    "places. The built-in wlan0 stays your uplink and is never put into monitor "
    "mode.\n\n"
    "The defender's side is attackwatch, which hears the deauth that forces a device "
    "to reconnect and leak its handshake, and WPA3/PMF, which stops that trick "
    "working at all.\n\n"
    "With no radio, a sample of nearby networks stands in and every screen still "
    "renders."
)


KEYS = {
    "scan": [("tab", "switch radar / list"), ("up/down", "pick a network"),
             ("enter", "open it"), ("r", "rescan"), ("m", "menu")],
    "capture": [("d", "deauth, to force a handshake"), ("h", "crack it, once captured")],
    "pmkid": [("h", "crack, once a pmkid is captured")],
}


def show_help(app, mode, cur, monif, has_mon, nclients=0):
    """`?` teaching overlay. In an AP's detail it explains that network's
    security and what capturing its handshake means. Everywhere else it's the
    what-is-recon and ethics primer."""
    if mode == "detail" and cur is not None:
        lines = ["%s: what you're looking at." % cur["ssid"][:28], ""]
        lines.append("signal %d%%: how strong it is from here." % net_sig(cur))
        lines.append("channel %s: the band slice it's on." % cur.get("chan", "?"))
        lines.append("security %s:" % cur.get("sec", "open"))
        lines.append("  %s" % security_help(cur.get("sec")))
        lines.append("")
        if monif:
            lines.append("On your network: capturing listens for a handshake; "
                         "deauth nudges a device to reconnect so the handshake "
                         "happens. Then crack it offline. Own gear only.")
        elif has_mon:
            lines.append("The adapter is plugged in. Turn on monitor mode "
                         "(menu, monitor mode) to see this network's clients and "
                         "capture its handshake. Own gear only.")
        else:
            lines.append("Plug in a monitor-capable adapter to see this network's "
                         "clients and capture its handshake.")
        keys = []
        if monif:
            if nclients:
                keys.append(("up/down", "pick a client to deauth"))
            keys += [("g", "grab its handshake"), ("d", "deauth the picked client")]
        app.message("\n".join(lines), title="this network", keys=keys)
    else:
        app.message(ABOUT, title="capture  about", keys=KEYS.get(mode))


# ---------------------------------------------------------------- scan view
def draw_scan(app, nets, sweep, sel, adapters, monif, scanning):
    mode = "monitor" if monif else "scan"
    app.title("capture", right="%d nets / %s" % (len(nets), mode))
    adapter_chips(app, adapters, monif)
    if scanning and not nets:
        app.text(0, 92, "scanning...", size=15, color=cp0.MID, align="center", width=W)
        app.hint("esc quit")
        return
    if not nets:
        app.text(0, 92, "no networks found", size=15, color=cp0.MID, align="center", width=W)
        app.hint("r rescan · m menu · esc quit")
        return
    pts = [{"strength": net_sig(n) / 100.0, "bearing": _bearing(n["bssid"]),
            "filled": n["sec"] != "open"} for n in nets]
    w.radar(app, pts, cx=66, cy=100, r=48, sweep=sweep, sel=sel)
    x, y = 126, 44
    app.text(x, y, "strongest", size=11, color=cp0.MID)
    y += 15
    for i, n in enumerate(nets[:6]):
        on = i == sel
        name = n["ssid"][:13]
        app.text(x, y, name, size=13, color=cp0.WHITE, bold=on)
        app.text(x, y, "%d" % net_sig(n), size=11, color=cp0.MID, align="right", width=W - x - 6)
        y += 17
    app.hint("tab list · enter · r scan · m · ?")


def draw_list(app, nets, sel, adapters, monif):
    mode = "monitor" if monif else "scan"
    app.title("capture", right="%d nets / %s" % (len(nets), mode))
    rows = []
    for n in nets:
        nc = len(n.get("clients", []))
        right = "%3d %s" % (net_sig(n), n["sec"])
        if monif and nc:
            right = "%s %dc" % (right, nc)
        rows.append(("ch%-3s %s" % (n["chan"], n["ssid"][:16]), right))
    app.list(rows, sel, y=44)
    app.hint("tab radar · enter · r scan · m · ?")


# ---------------------------------------------------------------- AP detail
def draw_detail(app, n, sel, monif, has_mon):
    app.title(n["ssid"][:22], right="ch %s" % n["chan"])
    bars = "".join("|" if net_sig(n) >= th else "." for th in (15, 30, 45, 60, 75, 90))
    app.text(8, 30, "signal", size=11, color=cp0.DIM)
    app.text(70, 28, "%d%%  %s" % (net_sig(n), bars), size=13)
    app.text(8, 48, "security", size=11, color=cp0.DIM)
    app.text(70, 46, n["sec"], size=13)
    app.text(8, 66, "bssid", size=11, color=cp0.DIM)
    app.text(70, 64, n["bssid"], size=13)
    clients = n.get("clients", [])
    app.text(8, 86, "clients", size=11, color=cp0.DIM)
    if not monif:
        app.text(70, 84, "monitor mode off (m)" if has_mon else "need monitor adapter",
                 size=12, color=cp0.MID)
    elif not clients:
        app.text(70, 84, "none seen", size=12, color=cp0.MID)
    else:
        y = 84
        for i, c in enumerate(clients[:3]):
            on = i == sel
            app.text(70, y, c["mac"], size=12, color=cp0.WHITE, bold=on)
            app.text(70, y, "%d" % c["sig"], size=11, color=cp0.MID, align="right", width=W - 76)
            y += 16
        if len(clients) > 3:
            app.text(70, y, "+%d more" % (len(clients) - 3), size=11, color=cp0.DIM)
    if monif:
        app.hint("g grab · d deauth · ? · esc")
    else:
        app.hint("? what this is · esc back")


# ---------------------------------------------------------------- capture
def draw_capture(app, cap):
    app.title("capture", right=cap.ssid[:16])
    if cap.error:
        app.text(0, 70, cap.error, size=13, color=cp0.MID, align="center", width=W)
        app.hint("esc back")
        return
    app.text(8, 30, "target", size=11, color=cp0.DIM)
    app.text(70, 28, "%s  ch %s" % (cap.bssid, cap.chan), size=12)
    app.text(8, 50, "elapsed", size=11, color=cp0.DIM)
    app.text(70, 48, "%ds" % int(cap.elapsed), size=13)
    app.text(8, 68, "clients", size=11, color=cp0.DIM)
    app.text(70, 66, "%d seen" % len(cap.clients), size=13)
    if cap.got:
        app.rect(8, 92, W - 16, 30, color=cp0.WHITE)
        app.text(0, 99, "handshake captured", size=15, bold=True, align="center", width=W)
        app.text(0, 128, os.path.basename(cap.cap_path)[:40], size=11, color=cp0.MID,
                 align="center", width=W)
        app.hint("h crack · esc back")
    else:
        w.meter(app, 8, 100, W - 70, (int(cap.elapsed) % 6) / 5.0, label="listening for handshake")
        app.text(8, 124, "waiting for a client to (re)connect...", size=11, color=cp0.DIM)
        app.hint("d deauth to force it · esc stop")


def draw_pmkid(app, pm):
    app.title("pmkid", right="clientless")
    if pm.error:
        app.text(0, 60, "", size=11)
        for i, ln in enumerate(app.wrap(pm.error, width=W - 16, size=13)):
            app.text(8, 56 + i * 18, ln, size=13, color=cp0.MID)
        app.hint("esc back")
        return
    app.text(8, 34, "scanning all nearby APs for PMKIDs", size=12, color=cp0.DIM)
    app.text(8, 56, "elapsed", size=11, color=cp0.DIM)
    app.text(90, 54, "%ds" % int(pm.elapsed), size=13)
    app.text(8, 76, "captured", size=11, color=cp0.DIM)
    app.text(90, 74, "%d pmkid" % pm.count, size=13, bold=pm.count > 0)
    if pm.count:
        app.text(8, 98, "saved " + os.path.basename(pm.out_path)[:34], size=11, color=cp0.MID)
        app.hint("h crack · esc back")
    else:
        app.hint("esc stop")


# ---------------------------------------------------------------- crack
def draw_crack(app, cr, tick):
    app.title("crack", right=cr.wl_name[:16])
    app.text(8, 30, "target", size=11, color=cp0.DIM)
    app.text(70, 28, (cr.ssid or "nearby APs")[:28], size=12)
    app.text(8, 50, "wordlist", size=11, color=cp0.DIM)
    app.text(70, 48, cr.wl_name[:28], size=12)
    app.text(8, 70, "tool", size=11, color=cp0.DIM)
    app.text(70, 68, cr.tool or "-", size=12)
    if cr.error:
        for i, ln in enumerate(app.wrap(cr.error, width=W - 16, size=13)[:2]):
            app.text(8, 92 + i * 16, ln, size=13, color=cp0.MID)
        app.hint("esc back")
    elif cr.done and cr.found:
        app.rect(8, 90, W - 16, 36, color=cp0.WHITE)
        app.text(0, 95, "passphrase found", size=11, color=cp0.MID, align="center", width=W)
        app.text(0, 108, cr.found[:30], size=15, bold=True, align="center", width=W)
        app.hint("esc back")
    elif cr.done:
        app.text(8, 94, "not found in %s" % cr.wl_name[:18], size=13)
        app.text(8, 114, "try a bigger list, or crack offline", size=11, color=cp0.DIM)
        app.hint("esc back")
    else:
        spin = "|/-\\"[(tick // 3) % 4]
        app.text(8, 94, "%s cracking...  %ds" % (spin, int(cr.elapsed)), size=13)
        for i, ln in enumerate(app.wrap(cr.status, width=W - 16, size=11)[:2]):
            app.text(8, 116 + i * 14, ln, size=11, color=cp0.DIM)
        app.hint("esc stop")


def pick_and_crack(app, cap_path, bssid, ssid, pmkid=False):
    """Wordlist picker -> a be.Crack to run on-device, or None (cancelled, or the
    offline hint was shown). Falls back to the offline hint if ~/wordlists is empty."""
    wls = be.list_wordlists()
    if not wls:
        app.message("\n".join(be.crack_hint(cap_path, bssid, ssid, pmkid=pmkid)),
                    title="no wordlists")
        return None
    labels = ["%s: %s" % (wl["name"], wl["size"]) for wl in wls]
    labels.append("show offline command")
    c = app.menu(labels, title="crack with", hint="enter pick  esc back")
    if c is None:
        return None
    if c == len(wls):                               # the offline-command entry
        app.message("\n".join(be.crack_hint(cap_path, bssid, ssid, pmkid=pmkid)),
                    title="offline crack")
        return None
    wl = wls[c]
    if wl.get("slow"):                              # rockyou/mega: warn, fast.txt is free
        ok = app.menu(["yes, run it on-device", "no, fast.txt / offline first"],
                      title="slow on this cpu",
                      hint="%s: minutes to hours here" % wl["name"])
        if ok != 0:
            return None
    return be.Crack(cap_path, bssid, ssid, wl["path"], pmkid=pmkid)


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("capture", fps=12)
    adapters = be.list_adapters()
    mon = be.monitor_adapter(adapters)
    monif = None                          # set once monitor mode is on

    mode = "scan"
    view = "radar"
    nets = []
    sel = 0
    csel = 0                              # client selection in detail
    sweep = 0
    cur = None                            # current AP dict (detail/capture)
    cap = None
    pm = None
    cr = None                             # current on-device crack job
    crack_back = "scan"                   # mode to return to when crack ends
    tick = 0                              # frame counter (crack spinner)

    scan_job = app.background(be.scan_managed)

    def rescan():
        nonlocal scan_job
        if scan_job is None:
            scan_job = app.background(be.scan_monitor, monif) if monif \
                else app.background(be.scan_managed)

    def toggle_monitor():
        nonlocal monif, nets, scan_job
        if monif:
            be.stop_monitor()
            monif = None
        else:
            if not mon:
                app.message("No monitor-capable adapter found.\n\nPlug in a "
                            "monitor-capable USB Wi-Fi adapter (MT7612U, MT7610U, "
                            "RTL8812AU, AR9271, RT5572...) for monitor mode, client "
                            "discovery, handshake / PMKID capture and deauth.",
                            title="scan only")
                return
            if not confirm(app, None):
                return
            app.busy("enabling monitor...")
            monif = be.start_monitor(mon)
        nets = []
        rescan()

    def open_menu():
        items = ["monitor mode: %s" % ("on" if monif else "off"),
                 "pmkid capture",
                 "adapters",
                 "legal / about"]
        c = app.menu(items, title="capture menu")
        return c

    def show_adapters():
        lines = []
        for a in adapters:
            role = "built-in / default route, scan only" if a["default_route"] else (
                "monitor-capable" if a["capable"] else "managed only")
            lines.append("%s  [%s]" % (a["ifname"], a.get("driver", "") or "?"))
            lines.append("   %s" % role)
        lines.append("")
        lines.append("monitor now: %s" % (monif or "off"))
        lines.append("hcxdumptool: %s" % ("yes" if be.have("hcxdumptool") else "no (no PMKID)"))
        app.message("\n".join(lines), title="adapters")

    try:
        while app.running:
            app.esc_quits = (mode == "scan")

            # ---- finish a scan
            if scan_job is not None and scan_job["done"]:
                nets = scan_job.get("result") or []
                sel = min(sel, max(0, len(nets) - 1))
                scan_job = None

            for k in app.keys(0.08):
                if k.name in ("?", "help"):
                    show_help(app, mode, cur if mode in ("detail", "capture") else None, monif, mon is not None,
                              len(cur.get("clients", [])) if mode == "detail" else 0)
                    continue
                if mode == "scan":
                    if k.name == "tab":
                        view = "list" if view == "radar" else "radar"
                    elif k.name == "r":
                        rescan()
                    elif k.name == "m":
                        c = open_menu()
                        if c == 0:
                            toggle_monitor()
                        elif c == 1:                 # pmkid
                            if not monif:
                                toggle_monitor()
                            if monif and confirm(app, None):
                                pm = be.PmkidCapture(monif)
                                mode = "pmkid"
                        elif c == 2:
                            show_adapters()
                        elif c == 3:
                            app.message(
                                "Own gear only. Use monitor mode, capture, PMKID and "
                                "deauth only on networks you own or are allowed to "
                                "test, such as a lab or your own AP. Deauth and "
                                "capture against others' networks are illegal in most "
                                "places.\n\nThe built-in wlan0 stays your uplink and is "
                                "never touched. Captures are saved under data/ and never "
                                "committed; crack them offline on a real computer.",
                                title="legal")
                    elif k.name in ("down", "x", "j") and nets:
                        sel = min(len(nets) - 1, sel + 1)
                    elif k.name in ("up", "f", "k"):
                        sel = max(0, sel - 1)
                    elif k.name == "enter" and nets:
                        cur = nets[sel]
                        csel = 0
                        mode = "detail"

                elif mode == "detail":
                    clients = cur.get("clients", [])
                    if k.name in ("esc", "del"):
                        mode = "scan"
                    elif k.name in ("down", "x", "j") and clients:
                        csel = min(len(clients) - 1, csel + 1)
                    elif k.name in ("up", "f", "k"):
                        csel = max(0, csel - 1)
                    elif k.name == "g" and monif:
                        if confirm(app, cur["ssid"]):
                            cap = be.Capture(monif, cur)
                            mode = "capture"
                    elif k.name == "d" and monif:
                        client = clients[csel]["mac"] if clients else None
                        if confirm(app, cur["ssid"]):
                            ok, msg = be.deauth(monif, cur["bssid"], client)
                            app.message(msg, title="deauth")

                elif mode == "capture":
                    if k.name == "d" and not cap.got and not cap.error:
                        clients = sorted(cap.clients)
                        client = None
                        if clients:
                            labels = ["broadcast (all)"] + clients
                            c = app.menu(labels, title="deauth target")
                            if c is None:
                                continue
                            client = None if c == 0 else clients[c - 1]
                        ok, msg = be.deauth(cap.monif, cap.bssid, client)
                        app.message(msg, title="deauth")
                    elif k.name == "h" and cap.got:
                        cr = pick_and_crack(app, cap.cap_path, cap.bssid, cap.ssid)
                        if cr:
                            crack_back = "capture"
                            mode = "crack"
                    elif k.name in ("esc", "del"):
                        cap.stop()
                        cap = None
                        mode = "detail"

                elif mode == "pmkid":
                    if k.name == "h" and pm.count:
                        cr = pick_and_crack(app, pm.out_path, "", "nearby APs", pmkid=True)
                        if cr:
                            crack_back = "pmkid"
                            mode = "crack"
                    elif k.name in ("esc", "del"):
                        pm.stop()
                        pm = None
                        mode = "scan"

                elif mode == "crack":
                    if k.name in ("esc", "del"):
                        cr.stop()
                        cr = None
                        mode = crack_back

            if not app.running:
                break

            if mode == "capture" and cap:
                cap.poll()
            if mode == "pmkid" and pm:
                pm.poll()
            sweep = (sweep + 10) % 360
            tick += 1

            app.clear()
            if mode == "scan":
                if view == "radar":
                    draw_scan(app, nets, sweep, sel, adapters, monif, scan_job is not None)
                else:
                    draw_list(app, nets, sel, adapters, monif)
            elif mode == "detail":
                draw_detail(app, cur, csel, monif, mon is not None)
            elif mode == "capture":
                draw_capture(app, cap)
            elif mode == "pmkid":
                draw_pmkid(app, pm)
            elif mode == "crack":
                draw_crack(app, cr, tick)
            app.show()
    finally:
        if cr:
            cr.stop()
        if cap:
            cap.stop()
        if pm:
            pm.stop()
        be.restore_all()


if __name__ == "__main__":
    main()
