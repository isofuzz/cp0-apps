#!/usr/bin/env python3
"""channels: a Wi-Fi channel and congestion scanner for the CardputerZero.

It scans with NetworkManager's nmcli (no root or monitor mode needed, see
wifiscan.py) and shows which channels are busy. Tab cycles three screens:

  1. chart   a bar per channel (height = AP count) with the band's best
             channel marked; `b` switches between 2.4 and 5 GHz.
  2. list    every network on the band with SSID, channel, signal and
             security; up/down selects, enter opens the detail.
  3. detail  the selected AP: BSSID, band, frequency, signal in dBm,
             security, and whether you are connected to it.

`r` rescans (with a short beep), `?` shows the about page, Esc quits. If nmcli
is missing or the scan comes back empty, the app shows sample data and says so
on screen.
"""
import os
import sys

# The SDK has its own wifiscan.py; radar's local one (with BAND_24/BAND_5) must win,
# so the app dir goes in front of the sdk path.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "sdk", "python"))
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

import cp0
import wifiscan

CHART, LIST, DETAIL = 0, 1, 2
VIEW_NAMES = {CHART: "chart", LIST: "networks", DETAIL: "detail"}

ABOUT_TEXT = (
    "channels scans nearby Wi-Fi with NetworkManager (nmcli), without root or "
    "monitor mode, and shows how crowded each channel is.\n\n"
    "There are three views: the channel chart, the network list and the "
    "per-network detail.\n\n"
    "Chart: one bar per channel, taller where more access points sit. The "
    "band's least congested channel is marked 'best'. On 2.4 GHz it is picked "
    "from 1, 6 and 11 by signal-weighted overlap; on 5 GHz it is the quietest "
    "80 MHz group.\n\n"
    "nmcli reports signal as 0-100% quality. The detail page converts it to an "
    "approximate dBm (-40 dBm = 100%, -100 dBm = 0%), so treat it as a guide.\n\n"
    "Security comes from the beacon: WPA2/3 is current, WPA1 and WEP are weak, "
    "and Open has no encryption. No passwords are read or stored.\n\n"
    "Ported from the official CardputerZero wifi tools (Rob Prouse, MIT)."
)

KEYS = [("tab", "next view: chart, networks, detail"), ("b", "switch 2.4 / 5 GHz"),
        ("r", "rescan"), ("up/down", "pick a network"),
        ("enter", "open its detail (on the list)")]


def band_label(band):
    return band + "GHz"


def sec_color(level):
    return {"open": cp0.BAD, "weak": cp0.WARN}.get(level, cp0.GOOD)


# ---------------------------------------------------------------- chart screen
def draw_chart(app, state):
    band = state["band"]
    aps = state["result"].aps
    stats = wifiscan.channel_stats(band, aps)
    best = wifiscan.recommend_channel(band, aps)
    n_band = sum(1 for ap in aps if ap.band == band)

    right = "%s  best ch%d" % (band_label(band), best) if n_band else band_label(band)
    app.title("channels", right=right)

    if state["result"].faked:
        app.text(8, 26, state["result"].note, size=10, color=cp0.WARN)
        top = 40
    else:
        app.text(8, 26, "%d networks" % n_band, size=10, color=cp0.MID)
        top = 40

    base = 136
    maxh = base - top
    maxcount = max([s.count for s in stats] + [1])

    left, right_x = 10, cp0.W - 10
    nbars = max(1, len(stats))
    slot = (right_x - left) / nbars
    bw = max(3, int(slot * 0.7))

    for i, st in enumerate(stats):
        x = int(left + i * slot)
        if st.count > 0:
            h = max(6, int(st.count / maxcount * maxh))
            if st.channel == best:
                col = cp0.GOOD
            elif st.crowd >= 4:
                col = cp0.BAD
            elif st.crowd >= 2:
                col = cp0.WARN
            else:
                col = cp0.MID
            app.draw.rectangle((x, base - h, x + bw - 1, base), fill=col)
            # Count goes inside tall bars (keeping the top row clear for the
            # note) and above short ones; the channel number sits under the baseline.
            if h >= 14:
                app.text(x + 1, base - h + 1, str(st.count), size=10, color=cp0.BLACK)
            else:
                app.text(x + 1, base - h - 12, str(st.count), size=10, color=cp0.WHITE)
            app.text(x, base + 2, str(st.channel), size=9,
                     color=cp0.ACCENT if st.channel == best else cp0.MID)
        else:
            # dim tick so an empty channel still shows as a slot
            app.draw.rectangle((x, base - 2, x + bw - 1, base), fill=cp0.DIM)

    app.line(left, base, right_x, base, cp0.DIM)
    app.hint("tab view  b band  r scan  ? about")


# ---------------------------------------------------------------- list screen
def draw_list(app, state):
    band = state["band"]
    nets = state["nets"]
    app.title("channels", right="%s  %d nets" % (band_label(band), len(nets)))
    if not nets:
        app.text(0, 80, "no networks on %s" % band_label(band),
                 size=14, color=cp0.MID, align="center", width=cp0.W)
        app.hint("tab view  b band  r scan  ? about")
        return

    rows = []
    for ap in nets:
        name = ap.ssid or "<hidden>"
        _, level = wifiscan.describe_security(ap.security)
        right = "ch%d  %d%%" % (ap.chan, ap.signal)
        rows.append((("* " if ap.in_use else "") + name, right, sec_color(level)))
    app.list(rows, state["sel"], y=30, bottom=cp0.H - 18, row_h=19, size=14)
    app.hint("up/dn pick  enter detail  tab  b  r")


# ---------------------------------------------------------------- detail screen
def draw_detail(app, state):
    nets = state["nets"]
    app.title("channels", right="detail")
    if not nets:
        app.text(0, 80, "nothing to show", size=14, color=cp0.MID, align="center", width=cp0.W)
        app.hint("tab view  b band  esc quit")
        return
    ap = nets[min(state["sel"], len(nets) - 1)]
    label, level = wifiscan.describe_security(ap.security)

    app.text(8, 30, (ap.ssid or "<hidden>")[:30], size=16, bold=True)
    if ap.in_use:
        app.text(8, 30, "connected", size=11, color=cp0.GOOD, align="right", width=cp0.W - 16)

    rows = [
        ("BSSID", ap.bssid or "--", cp0.WHITE),
        ("Band", band_label(ap.band), cp0.WHITE),
        ("Channel", "%d  (%d MHz)" % (ap.chan, ap.freq), cp0.WHITE),
        ("Signal", "%d%%  (~%d dBm)" % (ap.signal, ap.dbm), cp0.WHITE),
        ("Security", label or "Open", sec_color(level)),
    ]
    y = 54
    for name, val, col in rows:
        app.text(10, y, name, size=13, color=cp0.MID)
        app.text(90, y, val, size=13, color=col)
        y += 19
    app.hint("up/dn pick  tab view  b band  r scan")


# ---------------------------------------------------------------- state
def rebuild(state):
    state["nets"] = wifiscan.networks_in_band(state["result"].aps, state["band"])
    if state["nets"]:
        state["sel"] = max(0, min(state["sel"], len(state["nets"]) - 1))
    else:
        state["sel"] = 0


def do_scan(app, state, beep=False):
    if not cp0.HEADLESS:
        app.busy("scanning...")
    state["result"] = wifiscan.scan()
    rebuild(state)
    if beep:
        cp0.tone(1200, 60)


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("channels", fps=20)
    state = {"band": wifiscan.BAND_24, "view": CHART, "sel": 0,
             "result": wifiscan.ScanResult()}
    do_scan(app, state)

    while app.running:
        app.clear()
        view = state["view"]
        if view == CHART:
            draw_chart(app, state)
        elif view == LIST:
            draw_list(app, state)
        else:
            draw_detail(app, state)
        app.show()

        for k in app.keys(0.5):
            name = k.name
            if name == "tab":
                state["view"] = (state["view"] + 1) % 3     # per press, not per batch
            elif name == "b":
                state["band"] = wifiscan.BAND_5 if state["band"] == wifiscan.BAND_24 else wifiscan.BAND_24
                state["sel"] = 0
                rebuild(state)
            elif name == "r":
                do_scan(app, state, beep=True)
            elif name == "?":
                app.esc_quits = False
                app.message(ABOUT_TEXT, title="channels · about", keys=KEYS)
                app.esc_quits = True
            elif name in ("up", "f", "k"):
                if state["nets"]:
                    state["sel"] = (state["sel"] - 1) % len(state["nets"])
            elif name in ("down", "x", "j"):
                if state["nets"]:
                    state["sel"] = (state["sel"] + 1) % len(state["nets"])
            elif name == "enter" and state["view"] == LIST:
                state["view"] = DETAIL


if __name__ == "__main__":
    main()
