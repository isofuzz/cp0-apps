#!/usr/bin/env python3
"""mitm: sit between a device and your router, and watch what passes through.

No command to type: hit space and mitm finds every device on your network.
Pick one (or the whole network), confirm, and it ARP-spoofs that target
through bettercap so its traffic flows through this box on the way to the
router. `?` explains, anywhere, what a man-in-the-middle is and the ethics
line. The raw bettercap output is one keystroke away (`v`) but never the main
view, and esc always stops the spoof and hands the network back.

  idle      what a MITM is, the ethics line, "space to scan this network"
  scanning  plain status and a progress bar while bettercap finds hosts
  results   the ranked device list, plus "the whole network"; enter picks one
  confirm   names exactly what is about to start; this is the only step that
            transmits; space starts, esc cancels
  running   a tidy live summary (hosts seen, requests, any credentials caught),
            not raw bettercap spew; esc stops the spoof cleanly
  ? help    a short, plain teaching overlay with the ethics line; esc backs out

Only point this at your own devices and network, or ones you are authorised
to test. With no bettercap or LAN (headless or a desktop preview), a sample
household of 6 devices and a canned traffic feed render every screen and
nothing is ever transmitted.

Preview with no device, bettercap or network:
    tools/cp0-preview apps/mitm "space wait:1 enter ? esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import mitm as M

W, H = cp0.W, cp0.H

ABOUT = (
    "mitm puts this box between a target device and your router, the way an "
    "attacker could on open or weak wifi.\n\n"
    "A man-in-the-middle sits in the traffic path: the target's packets go to "
    "it first, then on to the router, and the replies come back the same way. "
    "Whoever sits there can see where the target goes, and on anything that "
    "isn't encrypted, what it sends.\n\n"
    "On a LAN this works by ARP spoofing: telling the target 'I am the "
    "router' and telling the router 'I am the target'. Classic ARP has no "
    "authentication, so both sides believe it and route through this box "
    "instead. Pick a device, confirm, and mitm does exactly that through "
    "bettercap, then shows a tidy summary of what it sees: sites visited, "
    "https connections, and any plaintext logins bettercap catches. You can "
    "pick a device or 'the whole network'; esc backs out and always stops "
    "the spoof.\n\n"
    "Ethics: only point this at your own devices and network, or ones you are "
    "authorised to test. Doing this to someone else's traffic is illegal in "
    "most places.\n\n"
    "The defender's side is lanwatch, which spots the ARP spoofing this relies "
    "on, the moment two devices start claiming the same address.\n\n"
    "Without bettercap or a real network, a sample household of 6 devices "
    "and a canned traffic feed stand in and nothing is ever transmitted."
)

RUNNING_HELP = (
    "what the running screen shows, read from bettercap's own event stream:\n\n"
    "hosts     devices the spoof actually saw traffic from\n"
    "requests  http/https connections seen so far\n"
    "creds     any plaintext login bettercap reports, if it catches one\n\n"
    "The feed below is the last few events in plain words, with the raw "
    "bettercap lines behind them. esc stops the spoof and restores the "
    "network before this screen closes.\n\n"
    "Only run this against your own devices and network, or ones you are "
    "authorised to test."
)


def target_desc(host):
    """One-line description of a results-screen pick, for the confirm screen."""
    if host is None:
        return "the whole network"
    return "%s (%s)" % (host["ip"], M.label(host))


# ---------------------------------------------------------------- screens
def draw_idle(app):
    app.title("mitm", right="ready")
    app.text(0, 40, "sit in the middle", size=17, bold=True,
             align="center", width=W)
    for i, ln in enumerate(("You sit between a device and your",
                            "router. Both send their traffic",
                            "through you on the way through.")):
        app.text(0, 66 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
    app.text(0, H - 54, "only your own devices and network", size=11,
             color=cp0.DIM, align="center", width=W)
    app.text(0, H - 38, "space to scan this network", size=12,
             align="center", width=W)
    app.hint("space scan · ? help · esc quit")


def draw_scanning(app, prog, tick):
    app.title("mitm", right="scanning")
    spin = "|/-\\"[(tick // 2) % 4]
    app.text(0, 52, "%s finding devices" % spin, size=16, bold=True,
             align="center", width=W)
    total = prog["total"]
    if total:
        w.meter(app, 44, 100, W - 88, prog["done"] / max(1, total))
        app.text(0, 114, "%d of %d devices" % (prog["done"], total), size=11,
                 color=cp0.DIM, align="center", width=W)
    else:
        app.text(0, 100, "probing the network...", size=12, color=cp0.DIM,
                 align="center", width=W)
    app.hint("esc cancel")


def draw_results(app, hosts, gateway_ip, sel):
    app.title("mitm", right=("gw %s" % gateway_ip) if gateway_ip else "no gw")
    rows = [("the whole network", "target")]
    for h in hosts:
        if h.get("gateway"):
            continue
        rows.append(("%s · %s" % (h["ip"], M.label(h)[:14]), ""))
    if len(rows) == 1:
        app.text(0, 70, "no other devices found", size=14, color=cp0.MID,
                 align="center", width=W)
        app.hint("space rescan · ? help · esc")
    app.list(rows, sel, y=30)
    app.hint("enter pick · space rescan · ? · esc")


def draw_confirm(app, desc, gateway_ip, dns_on):
    app.title("mitm", right="confirm")
    app.text(0, 32, "about to start", size=14, bold=True, align="center", width=W)
    for i, ln in enumerate(app.wrap("relay %s <-> gateway %s, and watch its "
                                    "traffic." % (desc, gateway_ip or "?"),
                                    width=W - 32, size=13)):
        app.text(16, 56 + i * 16, ln, size=13)
    app.text(0, 108, "this is active and intrusive", size=12, bold=True,
             color=cp0.WARN, align="center", width=W)
    app.text(0, 126, "dns spoof: %s (d to toggle)" % ("on" if dns_on else "off"),
             size=11, color=cp0.DIM, align="center", width=W)
    app.hint("space start · d dns · ? help · esc cancel")


def draw_running(app, desc, elapsed, summary, tick):
    app.title("mitm · " + desc[:22], right="%ds" % int(elapsed))
    app.text(8, 28, "hosts", size=11, color=cp0.DIM)
    app.text(8, 28, str(summary["hosts"]), size=13, align="right", width=60)
    app.text(74, 28, "reqs", size=11, color=cp0.DIM)
    app.text(74, 28, str(summary["requests"]), size=13, align="right", width=60)
    app.text(140, 28, "creds", size=11, color=cp0.DIM)
    ncred = len(summary["creds"])
    app.text(140, 28, str(ncred), size=13, color=cp0.BAD if ncred else cp0.WHITE,
             align="right", width=60)
    spin = "|/-\\"[(tick // 2) % 4]
    app.text(0, 28, spin, size=13, color=cp0.MID, align="right", width=W - 16)
    app.line(8, 44, W - 8, 44, cp0.DIM)
    events = summary["events"]
    if not events:
        app.text(0, 90, "waiting for traffic...", size=13, color=cp0.MID,
                 align="center", width=W)
    else:
        rows = [(e["text"], cp0.BAD) if e.get("cred") else (e["text"], cp0.WHITE)
               for e in events]
        w.log_view(app, [(t, c) for t, c in rows], x=8, y0=48, y1=H - 18)
    app.hint("esc stop · v raw · ? help")


# ---------------------------------------------------------------- overlays
KEYS = {
    "idle": [("space", "scan this network")],
    "scanning": [],
    "results": [("enter", "pick the highlighted device"), ("space/r", "rescan"),
                ("up/down", "move through devices"), ("v", "show bettercap's raw output")],
    "confirm": [("space", "start the spoof"), ("d", "dns spoof on / off")],
    "running": [("v", "show bettercap's raw output")],
}


def show_help(app, screen):
    keys = KEYS.get(screen) or None
    if screen == "running":
        app.message(RUNNING_HELP, title="mitm  running", keys=keys)
    else:
        app.message(ABOUT, title="mitm  about", keys=keys)


def show_raw(app, raw):
    app.message("\n".join(raw) if raw else "no raw output yet, run a scan first.",
                title="raw output")


# ---------------------------------------------------------------- main
def _progress(prog):
    def cb(done, total, ip):
        prog["done"], prog["total"], prog["ip"] = done, total, ip
    return cb


def main():
    app = cp0.App("mitm", fps=10)
    iface = cp0.setting("MITM_IFACE", M.default_iface() or "wlan0")

    screen = "idle"
    hosts = []
    gateway_ip = M.default_gateway()
    sel = 0
    target = None             # host dict, or None meaning "whole network"
    dns_on = False
    job = None
    raw = []
    prog = {"done": 0, "total": 0, "ip": None}
    session = None
    tick = 0

    def start_scan():
        nonlocal job, raw, prog
        raw = []
        prog = {"done": 0, "total": 0, "ip": None}
        job = app.background(M.discover_hosts, iface, _progress(prog), raw)

    def pick(idx):
        """Selected results row -> a target host dict, or None for whole-network."""
        others = [h for h in hosts if not h.get("gateway")]
        return None if idx == 0 else others[idx - 1]

    def start_session():
        nonlocal session, raw
        raw = []
        t = target["ip"] if target else None
        session = M.track(M.Session(iface, t, dns=dns_on, raw=raw))
        session.start()

    def stop_session():
        nonlocal session
        if session:
            session.stop()
        session = None

    while app.running:
        app.esc_quits = (screen == "idle")

        if screen == "scanning" and job is not None and job.get("done"):
            hosts = job.get("result") or []
            sel = 0
            job = None
            screen = M.next_screen("scanning", "done")      # -> results
        if screen == "running" and session is not None:
            session.poll()

        for k in app.keys(0.08):
            n = k.name
            if n in ("?", "help"):
                show_help(app, screen)
                continue
            if n == "v" and screen in ("results", "running"):
                show_raw(app, raw)
                continue

            if screen == "idle":
                if n == "space":
                    start_scan()
                    screen = M.next_screen("idle", "scan")   # -> scanning
            elif screen == "scanning":
                if n in ("esc", "del"):
                    job = None
                    screen = M.next_screen("scanning", "back")   # -> idle
            elif screen == "results":
                nrows = 1 + len([h for h in hosts if not h.get("gateway")])
                if n in ("down", "j"):
                    sel = min(nrows - 1, sel + 1)
                elif n in ("up", "k"):
                    sel = max(0, sel - 1)
                elif n == "enter" and hosts:
                    target = pick(sel)
                    dns_on = False
                    screen = M.next_screen("results", "pick")    # -> confirm
                elif n in ("space", "r"):
                    start_scan()
                    screen = M.next_screen("results", "scan")    # -> scanning
                elif n in ("esc", "del"):
                    screen = M.next_screen("results", "back")    # -> idle
            elif screen == "confirm":
                if n == "d":
                    dns_on = not dns_on
                elif n == "space":
                    start_session()
                    screen = M.next_screen("confirm", "start")   # -> running
                elif n in ("esc", "del"):
                    screen = M.next_screen("confirm", "cancel")  # -> results
            elif screen == "running":
                if n in ("esc", "del"):
                    stop_session()
                    screen = M.next_screen("running", "stop")    # -> results

        if not app.running:
            break
        tick += 1

        app.clear()
        if screen == "idle":
            draw_idle(app)
        elif screen == "scanning":
            draw_scanning(app, prog, tick)
        elif screen == "results":
            draw_results(app, hosts, gateway_ip, sel)
        elif screen == "confirm":
            draw_confirm(app, target_desc(target), gateway_ip, dns_on)
        elif screen == "running":
            elapsed = time.time() - (session.started_at if session else 0)
            draw_running(app, target_desc(target), elapsed,
                        session.summary() if session else
                        {"hosts": 0, "requests": 0, "creds": [], "events": []}, tick)
        app.show()

    stop_session()          # belt and braces: nothing keeps running on exit


if __name__ == "__main__":
    main()
