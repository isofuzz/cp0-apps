#!/usr/bin/env python3
"""scan: which devices are on your network and what ports are open.

No command to type: hit space and scan your own network. It discovers every device,
reads what each one has open, and reports it in plain language as a ranked list
of `ip · vendor · N open`. Select a device to see its open ports and services.
`?` explains, anywhere, what a scan is and what "open" means. The raw tool output
is one keystroke away (`v`) but never the main view.

  idle      what this does, and "space to scan your network"
  scanning  plain status and a progress bar, not tool spew
  results   the ranked device list; arrows select, enter opens one
  detail    that device's open ports and services; ? explains them
  ? help    a short, plain teaching overlay with the ethics line; esc backs out
  v         toggle the raw tool output (arp-scan / nmap)

Only scan a network you own or are allowed to test. With no LAN (headless or a
desktop preview), a sample census of ~7 devices renders every screen.

Preview with no device, tools or network:
    tools/cp0-preview apps/scan "space wait:1 enter ? esc"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import scan as S
import audit as A

W, H = cp0.W, cp0.H

ABOUT = (
    "scan finds every device on your own network and shows what each one has "
    "open.\n\n"
    "A scan is a roll-call. First it asks the network 'who's here?' (every "
    "device that answers), then it asks each one which ports are open. An open "
    "port is a service that device offers to the network: a web page, file "
    "sharing, a camera stream, remote login. Open isn't bad by itself. It means "
    "something is reachable there, and an unexpected open port is the one worth "
    "a look.\n\n"
    "Report card: after a scan, tab flips to a security grade (A to F) for your "
    "network, with the few things worth fixing in plain words, each with what to "
    "do. '!!' means fix now, '!' means check, '.' means minor. It only judges "
    "what the scan already saw and changes nothing.\n\n"
    "A scan covers your local network: the range your interface is on, at most "
    "4096 addresses. Ports are checked with a SYN scan when this app may run "
    "nmap through sudo (half-open: the handshake is never finished), else with "
    "a TCP connect scan (full handshakes, which the devices' services may log). "
    "The scanning screen says which. For free typing, drop to the Kali terminal.\n\n"
    "Ethics: only scan a network you own or are allowed to test. Scanning other "
    "people's networks can be illegal.\n\n"
    "With no LAN to probe, a sample census of ~7 devices stands in and every "
    "screen still renders."
)

KEYS_IDLE = [("space", "scan your network")]
KEYS_RESULTS = [("enter", "open a device to see its ports"), ("up/down", "pick a device"),
                ("tab", "report card"), ("space/r", "scan again"),
                ("v", "raw arp-scan / nmap output")]
KEYS_REPORT = [("enter", "jump to that device"), ("up/down", "pick a finding"),
               ("tab", "back to the device list")]
KEYS_DETAIL = [("v", "raw arp-scan / nmap output")]


# ---------------------------------------------------------------- screens
def draw_idle(app, subnet):
    app.title("lanscan", right="ready")
    app.text(0, 44, "who's on your network", size=17, bold=True,
             align="center", width=W)
    for i, ln in enumerate(("Find every device on your own",
                            "network, and see what each one",
                            "has open to the world.")):
        app.text(0, 72 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
    app.text(0, H - 38, "space to scan %s" % subnet, size=12,
             align="center", width=W)
    app.hint("space scan · ? help · esc quit")


def draw_scanning(app, subnet, prog, tick):
    app.title("lanscan", right="scanning")
    spin = "|/-\\"[(tick // 2) % 4]
    app.text(0, 52, "%s scanning" % spin, size=17, bold=True,
             align="center", width=W)
    app.text(0, 80, "%s · %s" % (subnet, S.scan_label()), size=13, color=cp0.MID,
             align="center", width=W)
    total = prog["total"]
    if total:
        w.meter(app, 44, 116, W - 88, prog["done"] / max(1, total))
        sub = "%d of %d devices" % (prog["done"], total)
        if prog["ip"]:
            sub += " · %s" % prog["ip"]
        app.text(0, 130, sub, size=11, color=cp0.DIM, align="center", width=W)
    else:
        app.text(0, 116, "finding devices...", size=12, color=cp0.DIM,
                 align="center", width=W)
    app.hint("esc cancel")


def draw_results(app, hosts, sel):
    app.title("lanscan", right="%d found" % len(hosts))
    if not hosts:
        app.text(0, 78, "no devices found", size=15, color=cp0.MID,
                 align="center", width=W)
        app.hint("space rescan · ? help · esc")
        return
    rows = []
    for h in hosts:
        n = len(h["open"])
        vendor = (h.get("vendor") or "unknown")[:10]
        rows.append(("%s · %s" % (h["ip"], vendor),
                     ("%d open" % n) if n else "quiet"))
    app.list(rows, sel, y=30)
    app.hint("enter open · tab report · space rescan · ?")


def draw_report(app, report, sel):
    """The security report card: a grade for the network + the few things worth
    fixing, each in one plain line. Reads only what the scan already found."""
    g = report["grade"]
    gcol = cp0.GOOD if g in ("A", "B") else cp0.WARN if g == "C" else cp0.BAD
    app.title("lanscan · report", right="grade %s" % g)
    app.text(8, 24, g, size=34, bold=True, color=gcol)
    app.text(46, 30, "%d/100" % report["score"], size=13, color=cp0.MID)
    for i, ln in enumerate(app.wrap(report["summary"], width=W - 54, size=11)[:2]):
        app.text(46, 46 + i * 13, ln, size=11, color=cp0.DIM)
    app.line(8, 73, W - 8, 73, cp0.DIM)
    findings = report["findings"]
    if not findings:
        app.text(0, 104, "clean, nothing to fix", size=15, bold=True,
                 color=cp0.GOOD, align="center", width=W)
        app.hint("tab devices · ? help · esc")
        return
    rows = [(A.sev_mark(f["sev"]) + f["title"], f.get("ip") or "") for f in findings]
    app.list(rows, sel, y=80)
    app.hint("enter device · tab list · ? · esc")


def draw_detail(app, h):
    opens = h["open"]
    app.title(h["ip"], right=("%d open" % len(opens)) if opens else "quiet")
    app.text(8, 28, "vendor", size=11, color=cp0.DIM)
    app.text(8, 28, (h.get("vendor") or "unknown")[:20], size=12,
             align="right", width=W - 16)
    app.text(8, 42, "mac", size=11, color=cp0.DIM)
    app.text(8, 42, h.get("mac") or "--", size=12, align="right", width=W - 16)
    app.line(8, 58, W - 8, 58, cp0.DIM)
    if not opens:
        app.text(0, 84, "nothing open", size=16, bold=True, align="center", width=W)
        app.text(0, 110, "this device offers no services", size=11, color=cp0.DIM,
                 align="center", width=W)
        app.text(0, 124, "to the network, a good sign", size=11, color=cp0.DIM,
                 align="center", width=W)
        app.hint("? what this means · esc back")
        return
    app.text(14, 62, "PORT", size=11, color=cp0.DIM)
    app.text(78, 62, "SERVICE", size=11, color=cp0.DIM)
    y = 78
    for p in opens[:5]:
        app.text(14, y, "%d" % p["port"], size=15)
        app.text(78, y, (p["service"] or "?")[:20], size=15)
        y += 18
    if len(opens) > 5:
        app.text(14, y, "+%d more" % (len(opens) - 5), size=11, color=cp0.DIM)
    app.hint("? what's open · v raw · esc back")


# ---------------------------------------------------------------- overlays
def show_help(app, screen, host):
    """`?` teaching overlay. In the detail view it explains this device's ports.
    Everywhere else it's the what-is-a-scan and ethics primer. esc backs out."""
    if screen == "detail" and host is not None:
        lines = ["%s: what's open here, in plain words." % host["ip"], ""]
        if not host["open"]:
            lines.append("Nothing is open: this device isn't offering any service "
                         "to the network. That's usually the safest state.")
        else:
            lines.append("Each open port is a door with a service behind it:")
            lines.append("")
            for p in host["open"]:
                lines.append("%d / %s: %s"
                             % (p["port"], p["service"], S.service_help(p["service"])))
        lines += ["", "A port is a numbered door, and 'open' means something is "
                  "listening behind it. Reachable isn't the same as unsafe, but an "
                  "open port you didn't expect is worth a look."]
        app.message("\n".join(lines), title="open ports", keys=KEYS_DETAIL)
    else:
        app.message(ABOUT, title="scan  about",
                    keys=KEYS_RESULTS if screen == "results" else KEYS_IDLE)


def show_report_help(app, report, sel):
    """`?` on the report card: explain the selected finding (what it is and what
    to do), then the grade and marker legend."""
    findings = report["findings"]
    lines = []
    if findings:
        f = findings[min(sel, len(findings) - 1)]
        where = (" on %s" % f["ip"]) if f.get("ip") else ""
        lines += ["%s%s" % (f["title"], where), "", f["detail"], ""]
    lines += [
        "The grade (A to F) is a quick read on how exposed your network looks, "
        "from what the scan saw. It is guidance, not a verdict: 'open' isn't "
        "always 'unsafe'.",
        "",
        "!!  fix now    !  worth checking    ·  minor",
        "",
        "This only reads the scan you already ran. It sends nothing and changes "
        "nothing. Only audit a network you own or may test.",
    ]
    app.message("\n".join(lines), title="report card", keys=KEYS_REPORT)


def show_raw(app, raw):
    """Escape hatch: the actual arp-scan / nmap output behind the pretty screens."""
    app.message("\n".join(raw) if raw else "no raw output yet, run a scan first.",
                title="raw output")


# ---------------------------------------------------------------- main
def _progress(prog):
    def cb(done, total, ip):
        prog["done"], prog["total"], prog["ip"] = done, total, ip
    return cb


def main():
    app = cp0.App("lanscan", fps=12)
    subnet = S.local_subnet() or "this network"
    screen = "idle"
    hosts = []
    sel = 0
    rsel = 0                       # selection within the report-card findings
    report = None
    job = None
    raw = []
    prog = {"done": 0, "total": 0, "ip": None}
    tick = 0

    def start_scan():
        nonlocal job, raw, prog
        raw = []
        prog = {"done": 0, "total": 0, "ip": None}
        job = app.background(S.scan_network, _progress(prog), raw)

    while app.running:
        app.esc_quits = (screen == "idle")

        if screen == "scanning" and job is not None and job.get("done"):
            hosts = job.get("result") or []
            sel = 0
            rsel = 0
            report = A.assess(hosts)                        # grade what we found
            job = None
            screen = S.next_screen("scanning", "done")     # -> results

        for k in app.keys(0.08):
            n = k.name
            if n in ("?", "help"):
                if screen == "report" and report:
                    show_report_help(app, report, rsel)
                else:
                    show_help(app, screen, hosts[sel] if (screen == "detail" and hosts)
                              else None)
                continue
            if n == "v" and screen in ("results", "detail"):
                show_raw(app, raw)
                continue

            if screen == "idle":
                if n == "space":
                    start_scan()
                    screen = S.next_screen("idle", "scan")      # -> scanning
            elif screen == "scanning":
                if n in ("esc", "del"):
                    job = None                                   # drop the result
                    screen = S.next_screen("scanning", "back")  # -> idle
            elif screen == "results":
                if n in ("down", "j") and hosts:
                    sel = min(len(hosts) - 1, sel + 1)
                elif n in ("up", "k"):
                    sel = max(0, sel - 1)
                elif n == "enter" and hosts:
                    screen = S.next_screen("results", "open")   # -> detail
                elif n == "tab" and report:
                    screen = "report"                           # device list <-> grade
                elif n in ("space", "r"):
                    start_scan()
                    screen = S.next_screen("results", "scan")   # -> scanning
                elif n in ("esc", "del"):
                    screen = S.next_screen("results", "back")   # -> idle
            elif screen == "report":
                findings = report["findings"] if report else []
                if n in ("down", "j") and findings:
                    rsel = min(len(findings) - 1, rsel + 1)
                elif n in ("up", "k"):
                    rsel = max(0, rsel - 1)
                elif n == "tab":
                    screen = "results"                          # back to the device list
                elif n == "enter" and findings:
                    ip = findings[rsel].get("ip")
                    for idx, h in enumerate(hosts):             # jump to that device
                        if h.get("ip") == ip:
                            sel = idx
                            screen = "detail"
                            break
                elif n in ("esc", "del"):
                    screen = "idle"
            elif screen == "detail":
                if n in ("esc", "del", "left"):
                    screen = S.next_screen("detail", "back")    # -> results

        if not app.running:
            break
        tick += 1

        app.clear()
        if screen == "idle":
            draw_idle(app, subnet)
        elif screen == "scanning":
            draw_scanning(app, subnet, prog, tick)
        elif screen == "results":
            draw_results(app, hosts, sel)
        elif screen == "report":
            draw_report(app, report, rsel)
        elif screen == "detail":
            draw_detail(app, hosts[sel])
        app.show()


if __name__ == "__main__":
    main()
