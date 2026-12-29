#!/usr/bin/env python3
"""sniff: watch your network's live traffic, who's talking and what protocols.

No command to type: hit space and it listens on your interface, then reports in
plain language the top talkers (which devices move the most data) and the
protocol mix (web / dns / ssh / ...), with a live packets-per-second line. Select
a talker to see which protocols it's using. `?` explains, anywhere, what a sniff
is and what the protocols mean. The raw tcpdump output is one key away (`v`) but
never the main view.

  idle    what this does, and "space to listen on your network"
  live    the top talkers, protocol mix and a live packets/sec sparkline
  detail  one device: its traffic and the protocols it's using, ? explains them
  ? help  a short, plain teaching overlay with the ethics line; esc backs out
  v       toggle the raw tcpdump output

Only sniff a network you own or are allowed to test. With no NIC (headless or a
desktop preview), a sample stream animates every screen.

Preview with no device, tcpdump or network:
    tools/cp0-preview apps/sniff "space wait:2 enter ? esc esc"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import sniff as S

W, H = cp0.W, cp0.H

ABOUT = (
    "sniff watches the traffic on your own network and shows who is talking and "
    "what they're saying, without the wall of packets.\n\n"
    "Every device on a network sends packets. A sniff reads the ones it can see "
    "and tallies two things: top talkers (which devices are moving the most data "
    "right now) and the protocol mix (what kind of traffic it is, such as a web "
    "page, a name lookup or a file copy). The number by each talker is how much "
    "data it moved; the bars are the share of each protocol.\n\n"
    "On a switched network you mostly see your own device's traffic plus the "
    "broadcasts everyone hears (mDNS, ARP, SSDP). Seeing other devices' traffic "
    "needs a span port or monitor mode, and permission.\n\n"
    "For free typing, drop to the Kali terminal (gh0st kali).\n\n"
    "Ethics: only sniff a network you own or are allowed to test. Capturing "
    "other people's traffic can be illegal.\n\n"
    "With no interface to listen on, a sample stream of home traffic stands in "
    "and every screen still animates."
)

KEYS_IDLE = [("space", "start listening")]
KEYS_LIVE = [("enter", "open a talker to see its protocols"), ("up/down", "pick a talker"),
             ("v", "raw tcpdump output"), ("space", "stop listening")]
KEYS_DETAIL = [("v", "raw tcpdump output")]


# ---------------------------------------------------------------- screens
def draw_idle(app, dev):
    app.title("traffic", right="ready")
    app.text(0, 44, "watch your traffic", size=17, bold=True, align="center", width=W)
    for i, ln in enumerate(("See who on your network is",
                            "talking, and what kind of",
                            "traffic it is, live.")):
        app.text(0, 72 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
    app.text(0, H - 38, "space to listen on %s" % (dev or "this network"),
             size=12, align="center", width=W)
    app.hint("space listen · ? help · esc quit")


def draw_live(app, snif, sel, tick):
    agg = snif.agg
    talkers = agg.top_talkers(limit=4)
    tot = agg.totals()
    app.title("traffic", right="%d pkts" % tot["packets"])

    # A thin live packets/sec sparkline under the title (the pulse of the net).
    series = agg.rate_series(seconds=40)
    if any(series):
        w.sparkline(app, series, 8, 26, W - 16, 12, color=cp0.MID)
    app.line(8, 40, W - 8, 40, cp0.DIM)

    if snif.error:
        app.text(0, 70, snif.error, size=12, color=cp0.MID, align="center", width=W)
        app.hint("esc back")
        return
    if not talkers:
        spin = "|/-\\"[(tick // 3) % 4]
        app.text(0, 80, "%s listening..." % spin, size=15, color=cp0.MID,
                 align="center", width=W)
        if snif.elapsed > 8:
            app.text(0, 108, "no traffic seen yet", size=12, color=cp0.DIM,
                     align="center", width=W)
        app.hint("esc stop")
        return

    # Top talkers (left), each with a bar by share of the busiest.
    top_bytes = max(t["bytes"] for t in talkers) or 1
    y = 44
    app.text(8, y, "top talkers", size=11, color=cp0.DIM)
    app.text(8, y, "bytes", size=11, color=cp0.DIM, align="right", width=160 - 8)
    y += 14
    for i, t in enumerate(talkers):
        on = i == sel
        app.text(8, y, t["ip"][:17], size=13, color=cp0.WHITE, bold=on)
        app.text(8, y, S.human_bytes(t["bytes"]), size=11, color=cp0.MID,
                 align="right", width=160 - 8)
        w.meter(app, 8, y + 13, 150, t["bytes"] / top_bytes, h=3)
        y += 20

    # Protocol mix (right column): the top few categories as share bars.
    mix = agg.proto_mix()[:4]
    top_n = max((n for _, n in mix), default=1)
    x = 172
    app.line(x - 6, 42, x - 6, H - 22, cp0.DIM)
    app.text(x, 44, "protocols", size=11, color=cp0.DIM)
    yy = 58
    for cat, n in mix:
        app.text(x, yy, cat[:9], size=12, color=cp0.WHITE)
        app.text(x, yy, "%d" % n, size=11, color=cp0.MID, align="right", width=W - x - 6)
        w.meter(app, x, yy + 12, W - x - 6, n / top_n, h=3)
        yy += 19
    app.hint("enter open · v raw · ? · esc stop")


def draw_detail(app, snif, host):
    agg = snif.agg
    rec = agg.hosts.get(host, {"packets": 0, "bytes": 0, "cats": set()})
    app.title(host, right=S.human_bytes(rec["bytes"]))
    app.text(8, 30, "packets", size=11, color=cp0.DIM)
    app.text(8, 30, "%d" % rec["packets"], size=12, align="right", width=W - 16)
    app.text(8, 46, "data", size=11, color=cp0.DIM)
    app.text(8, 46, S.human_bytes(rec["bytes"]), size=12, align="right", width=W - 16)
    app.line(8, 62, W - 8, 62, cp0.DIM)
    cats = sorted(rec["cats"])
    if not cats:
        app.text(0, 92, "no protocols seen yet", size=13, color=cp0.MID,
                 align="center", width=W)
        app.hint("? what this means · esc back")
        return
    app.text(8, 66, "talking", size=11, color=cp0.DIM)
    y = 82
    for cat in cats[:5]:
        app.text(14, y, cat[:10], size=14)
        app.text(92, y, S.proto_help(cat)[:28], size=11, color=cp0.MID)
        y += 17
    if len(cats) > 5:
        app.text(14, y, "+%d more" % (len(cats) - 5), size=11, color=cp0.DIM)
    app.hint("? what these mean · esc back")


# ---------------------------------------------------------------- overlays
def show_help(app, screen, host, snif):
    """`?` teaching overlay. In detail it explains this host's protocols.
    Everywhere else it's the what-is-a-sniff and ethics primer."""
    if screen == "detail" and host is not None:
        rec = snif.agg.hosts.get(host, {"cats": set()})
        lines = ["%s: what it's doing, in plain words." % host, ""]
        cats = sorted(rec["cats"])
        if not cats:
            lines.append("Nothing captured from this device yet.")
        else:
            lines.append("Each line is a kind of traffic this device sent or "
                         "received:")
            lines.append("")
            for cat in cats:
                lines.append("%s: %s" % (cat, S.proto_help(cat)))
        lines += ["", "A protocol is the language two devices use. Seeing one "
                  "isn't bad. Unexpected traffic (telnet, a device phoning "
                  "somewhere odd) is what's worth a look."]
        app.message("\n".join(lines), title="protocols", keys=KEYS_DETAIL)
    else:
        app.message(ABOUT, title="sniff  about",
                    keys=KEYS_LIVE if screen == "live" else KEYS_IDLE)


def show_raw(app, raw):
    """Escape hatch: the actual tcpdump lines behind the pretty screens."""
    app.message("\n".join(raw[-60:]) if raw else "no raw output yet, start a sniff.",
                title="raw tcpdump")


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("traffic", fps=12)
    dev = S.iface()
    screen = "idle"
    snif = None
    sel = 0
    tick = 0

    def talkers():
        return snif.agg.top_talkers(limit=4) if snif else []

    try:
        while app.running:
            app.esc_quits = (screen == "idle")

            for k in app.keys(0.08):
                n = k.name
                if n in ("?", "help"):
                    host = talkers()[sel]["ip"] if (screen == "detail" and talkers()) else None
                    show_help(app, screen, host, snif)
                    continue
                if n == "v" and screen in ("live", "detail"):
                    show_raw(app, snif.raw if snif else [])
                    continue

                if screen == "idle":
                    if n == "space":
                        snif = S.Sniffer()
                        snif.start()
                        sel = 0
                        screen = S.next_screen("idle", "start")      # -> live
                elif screen == "live":
                    ts = talkers()
                    if n in ("down", "j") and ts:
                        sel = min(len(ts) - 1, sel + 1)
                    elif n in ("up", "k"):
                        sel = max(0, sel - 1)
                    elif n == "enter" and ts:
                        screen = S.next_screen("live", "open")       # -> detail
                    elif n in ("space",):
                        snif.stop()
                        screen = S.next_screen("live", "stop")       # -> idle
                    elif n in ("esc", "del"):
                        snif.stop()
                        screen = S.next_screen("live", "back")       # -> idle
                elif screen == "detail":
                    if n in ("esc", "del", "left"):
                        screen = S.next_screen("detail", "back")     # -> live

            if not app.running:
                break
            tick += 1

            app.clear()
            if screen == "idle":
                draw_idle(app, dev)
            elif screen == "live":
                ts = talkers()
                if ts:
                    sel = min(sel, len(ts) - 1)
                draw_live(app, snif, sel, tick)
            elif screen == "detail":
                ts = talkers()
                host = ts[sel]["ip"] if ts else "--"
                draw_detail(app, snif, host)
            app.show()
    finally:
        if snif:
            snif.stop()


if __name__ == "__main__":
    main()
