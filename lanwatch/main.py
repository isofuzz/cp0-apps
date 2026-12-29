#!/usr/bin/env python3
"""lanwatch: is someone new on your network, or spying on it?

Hit space and lanwatch scans your own /24 every so often, compares it to a
baseline of devices you know, and shows a level:

  CLEAR  nothing unexpected
  NEW    a device it has not seen before joined, worth a glance
  ALERT  the gateway's address is answered by a different device, or one device
         claims several addresses. That is what ARP spoofing (a man-in-the-middle)
         looks like from your side. It beeps.

It only does ordinary ARP requests, the same ones every device sends. It never
spoofs or attacks. With no LAN (headless or a desktop preview) a sample network
plays a new device, then a spoofed gateway, so every screen renders.

  idle      what this does, and "space to watch this network"
  watching  level plus the live device list, flagged rows first
  detail    one device: mark it known, or see the trusted vs impostor mac
  ?         what ARP spoofing is, plain words, ethics
  v         raw arp-scan output

Preview with no device, tools or network:
    tools/cp0-preview apps/lanwatch "space wait:1 enter esc r wait:1 enter esc ? esc v esc esc esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import lanwatch as L

W, H = cp0.W, cp0.H

ABOUT = (
    "lanwatch watches your own network and tells you when something changes.\n\n"
    "Every device on a network has a hardware address (its mac) and a network "
    "address (its ip). Devices keep a small table of which mac goes with which "
    "ip, and they fill it by asking the network 'who has this ip?'. Nobody "
    "checks the answers.\n\n"
    "ARP spoofing abuses that. An attacker answers 'that ip is me' for your "
    "router's ip. Your phone then sends its traffic to the attacker, who passes "
    "it on to the router and reads it on the way. That is a man-in-the-middle.\n\n"
    "lanwatch keeps a list of the devices you know and the mac your router "
    "normally has. NEW means a device that is not on the list. ALERT means the "
    "router's ip is now answered by another mac, or one mac claims the router "
    "and other ips as well. If you see ALERT, stop doing anything sensitive, "
    "leave the network, and look at your router's device list.\n\n"
    "The first scan on a new network is trusted and saved as the baseline, so "
    "run it when you know the network is clean. A device with two ips can also "
    "show as multi-ip without being an attack.\n\n"
    "lanwatch only listens and asks the usual questions. Use it on a network you "
    "own or are allowed to monitor."
)

ALERT_HELP = (
    "The router's ip is being answered by a mac that is not the one lanwatch "
    "saved for it.\n\n"
    "Two causes are possible. Someone on this network is running ARP spoofing "
    "to sit between you and the router, or you replaced your router and it has "
    "a new mac.\n\n"
    "If you did not change the router, treat it as a man-in-the-middle. Stop "
    "logging in to anything, disconnect from this network, and open your "
    "router's admin page from a wired or other connection to see which devices "
    "it lists. Use https sites and a VPN until it is sorted.\n\n"
    "If you did replace the router, trust the new mac."
)

KEYS = {
    "idle": [("space", "scan now and start watching")],
    "watching": [("enter", "open the highlighted device"), ("space/r", "scan now"),
                 ("up/down", "move through devices"), ("m", "mute the alert beep"),
                 ("v", "show the raw scan")],
    "detail": [("k", "mark the device known (NEW only)"), ("m", "mute the alert beep"),
               ("v", "show the raw scan")],
    "alert": [("t", "trust the new router mac"), ("m", "mute the alert beep"),
              ("v", "show the raw scan")],
}

LVL_COL = {L.CLEAR: cp0.GOOD, L.NEW: cp0.WARN, L.ALERT: cp0.BAD}


def row_color(flags):
    if "gwchg" in flags or "gwdup" in flags:
        return cp0.BAD
    return cp0.WARN if flags else cp0.DIM


# ---------------------------------------------------------------- screens
def draw_idle(app):
    app.title("lanwatch", right="ready")
    app.text(0, 40, "watch your network", size=17, bold=True, align="center", width=W)
    for i, ln in enumerate(("Get told when a new device joins",
                            "or when someone spoofs your",
                            "router to read your traffic.")):
        app.text(0, 68 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
    app.text(0, H - 40, "space to watch this network", size=12, align="center", width=W)
    app.hint("space watch · ? help · esc quit")


def draw_watching(app, res, sel, scanning, nxt, muted):
    lvl = res["level"] if res else None
    app.title("lanwatch", right="scanning" if scanning else "next %ds" % max(0, nxt))
    if res is None:
        app.text(0, 70, "first scan...", size=16, bold=True, align="center", width=W)
        app.hint("esc stop")
        return
    app.text(8, 22, lvl, size=20, bold=True, color=LVL_COL[lvl])
    app.text(8, 28, "%d devices%s" % (len(res["rows"]), " · muted" if muted else ""),
             size=11, color=cp0.DIM, align="right", width=W - 16)
    app.line(8, 50, W - 8, 50, cp0.DIM)
    rows = [("%s %s" % (r["ip"], r["vendor"][:10]),
             L.flag_label(r["flags"]), row_color(r["flags"])) for r in res["rows"]]
    app.list(rows, sel, y=54, row_h=19, size=14)
    app.hint("enter open · r scan · m mute · ? · esc")


def draw_detail(app, r, level_row):
    flags = r["flags"]
    spoof = "gwchg" in flags
    app.title(r["ip"], right=L.flag_label(flags) or "known")
    if spoof:
        app.text(8, 26, "trusted", size=11, color=cp0.DIM)
        app.text(8, 26, r["trusted_mac"] or "--", size=12, align="right", width=W - 16)
        app.text(8, 41, "now", size=11, color=cp0.DIM)
        app.text(8, 41, r["mac"], size=12, color=cp0.BAD, align="right", width=W - 16)
        app.line(8, 58, W - 8, 58, cp0.DIM)
        msg = ("The gateway ip is answered by another device. You may be under a "
               "MITM. Disconnect, then check your router's device list.")
        for i, ln in enumerate(app.wrap(msg, width=W - 16, size=11)[:5]):
            app.text(8, 64 + i * 14, ln, size=11)
        app.hint("t trust new · v raw · ? · esc back")
        return
    rows = (("vendor", r["vendor"][:20]), ("mac", r["mac"]),
            ("first seen", r["first_seen"]), ("last seen", r["last_seen"]))
    for i, (k, v) in enumerate(rows):
        app.text(8, 26 + i * 15, k, size=11, color=cp0.DIM)
        app.text(8, 26 + i * 15, v, size=12, align="right", width=W - 16)
    app.line(8, 90, W - 8, 90, cp0.DIM)
    if "gwdup" in flags or "dup" in flags:
        msg = ("This mac answers for %d ips%s." % (r["n_ips"],
               ", including the gateway: likely the spoofing device" if "gwdup" in flags
               else ". Some devices do that, check it"))
        for i, ln in enumerate(app.wrap(msg, width=W - 16, size=11)[:2]):
            app.text(8, 96 + i * 14, ln, size=11, color=row_color(flags))
    if "new" in flags:
        app.text(8, 126, "not in your known devices", size=11, color=cp0.WARN)
        app.hint("k mark known · v raw · ? · esc back")
    else:
        app.text(8, 126, "known device", size=11, color=cp0.GOOD)
        app.hint("v raw · ? · esc back")


# ---------------------------------------------------------------- overlays
def show_raw(app, raw):
    app.message("\n".join(raw) if raw else "no scan yet, press space first.",
                title="raw output")


def confirm_gateway(app, ip, mac):
    """Trusting a new gateway mac silences the alert, so ask first."""
    i = app.menu(["no, keep the alert", "yes, I replaced my router"],
                 title="trust %s?" % mac[-8:], hint="enter choose · esc cancel")
    return i == 1


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("lanwatch", fps=12)
    # The session is bound to one network: its baseline, gateway and every
    # save use net_id. A scan from another network reloads that network's
    # baseline instead of overwriting this one.
    net_id = L.current_net_id()
    base = L.load_baseline(net_id)
    gw_ip = L.default_gateway()
    screen, res, sel = "idle", None, 0
    job, step, nxt_at, last_beep = None, 0, 0.0, 0.0
    raw, muted, picked = [], False, None

    def start_scan():
        nonlocal job, step
        if job is None:
            job = app.background(L.scan_bound, step, raw)
            step += 1

    def save():
        """Persist this network's baseline; tell the user if it failed."""
        if L.FAKE or L.save_baseline(base, net_id):
            return True
        app.message("Could not save the baseline to %s (disk full or not "
                    "writable). The change is kept only until lanwatch exits."
                    % L.baseline_path(), title="not saved")
        return False

    def selected():
        return res["rows"][sel] if res and 0 <= sel < len(res["rows"]) else None

    def reanalyze(hosts):
        nonlocal res, sel, base
        if L.adopt_first_run(base, hosts, gw_ip):
            save()
        elif not base["gateway"]["mac"] and gw_ip:
            for h in hosts:
                if h["ip"] == gw_ip:
                    L.trust_gateway(base, gw_ip, h["mac"])
                    save()
                    break
        res = L.analyze(base, hosts, gw_ip)
        keep = [i for i, r in enumerate(res["rows"]) if picked and (r["mac"], r["ip"]) == picked]
        sel = keep[0] if keep else min(sel, max(0, len(res["rows"]) - 1))

    last_hosts = []
    while app.running:
        app.esc_quits = (screen == "idle")

        if job is not None and job.get("done"):
            nid, gw_now, last_hosts = job.get("result") or (net_id, gw_ip, [])
            job = None
            nxt_at = time.time() + L.interval()
            if nid is None:                     # network changed mid-scan
                nxt_at = time.time() + 1.0
            elif nid != net_id:                 # moved: switch to that network
                net_id, gw_ip = nid, gw_now
                base = L.load_baseline(net_id)
                sel, picked = 0, None
                if screen == "detail":
                    screen = "watching"
            if nid is not None:
                reanalyze(last_hosts)
            if screen == "detail" and picked and not any(
                    (r["mac"], r["ip"]) == picked for r in res["rows"]):
                screen = "watching"
        if screen in ("watching", "detail") and job is None and time.time() >= nxt_at:
            start_scan()

        for k in app.keys(0.08):
            n = k.name
            if n in ("?", "help"):
                r = selected()
                alert_detail = screen == "detail" and r and "gwchg" in r["flags"]
                app.message(ALERT_HELP if alert_detail else ABOUT,
                            title="what to do" if alert_detail else "lanwatch  about",
                            keys=KEYS["alert" if alert_detail else screen])
                continue
            if n == "v" and screen in ("watching", "detail"):
                show_raw(app, raw)
                continue
            if n == "m" and screen in ("watching", "detail"):
                muted = not muted
                continue
            if screen == "idle":
                if n == "space":
                    screen, nxt_at = "watching", 0.0
            elif screen == "watching":
                if n in ("down", "j") and res:
                    sel = min(len(res["rows"]) - 1, sel + 1)
                elif n in ("up", "k"):
                    sel = max(0, sel - 1)
                elif n == "enter" and selected():
                    r = selected()
                    picked = (r["mac"], r["ip"])
                    screen = "detail"
                elif n in ("space", "r"):
                    nxt_at = 0.0
                elif n in ("esc", "del"):
                    job, res, screen, step = None, None, "idle", 0
            elif screen == "detail":
                r = selected()
                if n in ("esc", "del", "left"):
                    screen = "watching"
                elif n == "k" and r and "new" in r["flags"]:
                    L.mark_known(base, r)
                    save()
                    reanalyze(last_hosts)
                    screen = "watching"
                elif n == "t" and r and "gwchg" in r["flags"]:
                    if confirm_gateway(app, r["ip"], r["mac"]):
                        L.trust_gateway(base, r["ip"], r["mac"])
                        L.mark_known(base, r)
                        save()
                        reanalyze(last_hosts)
                        screen = "watching"

        if not app.running:
            break

        if res and res["level"] == L.ALERT and not muted and screen != "idle":
            now = time.time()
            if now - last_beep > 1.5:
                cp0.tone(freq=1040, ms=90, volume=0.4)
                last_beep = now

        app.clear()
        if screen == "idle":
            draw_idle(app)
        elif screen == "watching":
            draw_watching(app, res, sel, job is not None, int(nxt_at - time.time()), muted)
        elif screen == "detail":
            r = selected()
            if r:
                draw_detail(app, r, res)
            else:
                screen = "watching"
        app.show()


if __name__ == "__main__":
    main()
