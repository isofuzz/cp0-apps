#!/usr/bin/env python3
"""eviltwin: a rogue access point that looks like a real network, to see which
of your own devices join it anyway.

A phone that has joined "home-wifi" before will usually join any network
broadcasting that name again, no password asked. eviltwin stands that network
up: you pick the name (typed, or cloned from one nearby), a band (only asked
when a present adapter can do 5 GHz), a channel, and which adapter broadcasts
it. Once it's live, any device that joins gets handed a generic "sign in to
continue" page instead of whatever site it wanted, and anything typed into
that page shows up here.

  idle     what this does, and "space to set up"
  setup    ssid (typed or cloned), band (if a dual-band adapter is present),
           channel, adapter
  confirm  exact statement of what's about to go live; space starts it,
           and this is the only step that transmits
  running  clients that have joined, and anything the portal has caught;
           v shows the raw hostapd/dnsmasq/portal log
  ? help   the concept and the ethics line, from anywhere; esc backs out

Only run this against your own devices and your own network. Standing up a
network that imitates someone else's, to catch devices that aren't yours, is
illegal in most places.

Headless (no device, no hostapd/dnsmasq, cp0-preview): a sample roster joins
and one sample form submission appears, so every screen renders. Nothing is
ever broadcast or spawned here; that only happens past the confirm screen, on
the device, with CP0_REAL=1.

Preview with no device, radio or tools:
    tools/cp0-preview apps/eviltwin "space wait:1 enter enter enter space wait:2 v esc esc ? esc esc"
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import eviltwin as E

W, H = cp0.W, cp0.H

ABOUT = (
    "eviltwin broadcasts an open wifi network, no password, with a name "
    "like \"Free WiFi\". When a phone joins an open network, it checks "
    "whether that network can actually reach the internet, and if the "
    "check looks wrong it opens a sign-in page for you automatically, "
    "before you've touched anything. eviltwin is the thing answering that "
    "check: it runs its own dhcp and dns, so whatever address the phone "
    "asks for comes back pointing at one page here, a generic \"sign in to "
    "continue\" screen.\n\n"
    "Whoever controls the network controls that page. It can ask for "
    "anything and look however they want, because the phone has no way to "
    "tell it apart from a real captive portal. If you type a password into "
    "it, that password goes straight to whoever is running the network, "
    "not to the service you think you're signing in to.\n\n"
    "Two things to take from this: an open network asking you to sign in "
    "before you can browse is never where a real password belongs. And a "
    "real account is signed into from its own app or your browser's own "
    "address bar, not a page a wifi network put in front of you.\n\n"
    "Keys: space moves through setup (ssid, channel, adapter). The confirm "
    "screen names exactly what's about to go live, and space there is the "
    "only step that transmits. Once running, v shows the raw hostapd / "
    "dnsmasq / portal log. Esc tears the whole thing down, hostapd, "
    "dnsmasq, and the portal, every time, on the way out too.\n\n"
    "Ethics: run this only against your own devices and your own network. "
    "Standing up a network that imitates someone else's, to catch devices "
    "that aren't yours, is illegal in most places.\n\n"
    "The defender's side: clonewatch and pinewatch watch for exactly this, an access "
    "point imitating a network or beaconing names it has no business "
    "beaconing. Run one of them to see the twin from the outside.\n\n"
    "With no hostapd/dnsmasq or radio, a sample roster and one sample "
    "submission stand in and every screen still renders."
)


# ---------------------------------------------------------------- setup wizard
def pick_ssid(app):
    """Step 1: a believable open-network preset, a typed name, or one cloned
    from a nearby network. Returns the ssid string, or None if cancelled."""
    items = list(E.SSID_PRESETS) + ["type a different name", "clone a nearby network"]
    c = app.menu(items, title="ssid", hint="enter choose  esc cancel")
    if c is None:
        return None
    if c < len(E.SSID_PRESETS):
        return E.SSID_PRESETS[c]
    if c == len(E.SSID_PRESETS):
        default = cp0.setting("EVILTWIN_SSID", E.SSID_PRESETS[0])
        ssid = app.input("ssid to broadcast", default=default)
        if ssid and E.valid_ssid(ssid):
            return ssid
        return None
    nets = E.nearby_networks()
    if not nets:
        app.message("no nearby networks seen.\n\ntype a name instead.", title="clone")
        return None
    labels = ["%s  ch%s %s" % (n["ssid"][:20], n["chan"], n["sec"]) for n in nets]
    i = app.menu(labels, title="clone which", hint="enter pick  esc cancel")
    return nets[i]["ssid"] if i is not None else None


def pick_band(app):
    """Step 2 (only shown when at least one present adapter is dual-band): 2.4
    GHz reaches further and every device speaks it; 5 GHz is quieter and
    needs a dual-band adapter to broadcast on."""
    items = ["2.4 GHz (more range)", "5 GHz (less crowded)"]
    i = app.menu(items, title="band", hint="enter pick  esc cancel")
    if i is None:
        return None
    return "5" if i == 1 else "2.4"


def pick_channel(app, band, suggested=None):
    """A channel for the broadcast, from the chosen band's own list, with the
    cloned network's own channel moved to the top when it's on that band."""
    items = list(E.channels_for_band(band))
    if suggested in items:
        items.remove(suggested)
        items.insert(0, suggested)
    labels = ["channel %s" % c for c in items]
    title = "channel %s" % ("2.4G" if band == "2.4" else "5G")
    i = app.menu(labels, title=title, hint="enter pick  esc cancel")
    return items[i] if i is not None else None


def pick_adapter(app, adapters):
    """Which Wi-Fi adapter broadcasts it, from the candidates that support
    the chosen band. Skipped silently when there's only one, but warns if
    that one is your own uplink."""
    if len(adapters) == 1:
        a = adapters[0]
        if a["default_route"]:
            app.message(
                "the only matching wifi adapter is %s, your own network "
                "connection.\n\nbroadcasting from it will drop your "
                "connection while this runs.\n\nplug in a second adapter "
                "to avoid that." % a["ifname"], title="uplink only")
        return a
    labels = []
    for a in adapters:
        tag = "uplink" if a["default_route"] else "external"
        labels.append("%s  %s  %s" % (a["ifname"], tag, a["driver"] or "?"))
    i = app.menu(labels, title="adapter", hint="enter pick  esc cancel")
    return adapters[i] if i is not None else None


def run_setup(app):
    """The full wizard: ssid, then band (only when a present adapter can do 5
    GHz), then channel, then adapter. Any esc aborts the whole thing.
    cp0.setting('EVILTWIN_IFACE') names one interface to use without asking;
    left on 'auto' it asks here instead."""
    ssid = pick_ssid(app)
    if not ssid:
        return None

    adapters = E.list_adapters()
    if E.supports_5ghz(adapters):
        band = pick_band(app)
        if not band:
            return None
    else:
        band = "2.4"

    nets = E.nearby_networks()
    suggested = next((n["chan"] for n in nets if n["ssid"] == ssid), None)
    channel = pick_channel(app, band, suggested)
    if not channel:
        return None

    want = cp0.setting("EVILTWIN_IFACE", "auto")
    if want != "auto":
        adapter = next((a for a in adapters if a["ifname"] == want), None)
        if adapter is None:
            app.message(
                "EVILTWIN_IFACE is set to '%s' but no such interface is "
                "present.\n\nset EVILTWIN_IFACE to a real interface name, "
                "or leave it on 'auto' to pick here." % want, title="adapter")
            return None
        if band not in adapter["bands"]:
            app.message(
                "EVILTWIN_IFACE '%s' doesn't support %s GHz.\n\npick the "
                "other band, or point EVILTWIN_IFACE at a dual-band "
                "adapter." % (want, band), title="adapter")
            return None
    else:
        candidates = [a for a in adapters if band in a["bands"]]
        adapter = pick_adapter(app, candidates)
    if not adapter:
        return None
    return {"ssid": ssid, "band": band, "channel": channel, "iface": adapter["ifname"],
            "uplink": adapter["default_route"]}


# ---------------------------------------------------------------- screens
def draw_idle(app):
    app.title("eviltwin", right="ready")
    app.text(0, 30, "rogue access point", size=17, bold=True, align="center", width=W)
    for i, ln in enumerate(("Stand up a wifi network that looks",
                            "like a real one. Devices that trust",
                            "that name join it, and you see the",
                            "sign-in page they get handed.")):
        app.text(0, 54 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
    app.text(0, H - 44, "own devices and own networks only", size=11,
             color=cp0.WARN, align="center", width=W)
    app.text(0, H - 28, "space to set up", size=12, align="center", width=W)
    app.hint("space setup · ? help · esc quit")


def draw_confirm(app, cfg):
    app.title("eviltwin", right="confirm")
    app.text(0, 28, "about to go live", size=15, bold=True, align="center", width=W)
    band_lab = "2.4 GHz" if cfg["band"] == "2.4" else "5 GHz"
    lines = [
        "broadcast \"%s\"" % cfg["ssid"][:26],
        "%s, channel %s, via %s%s" % (band_lab, cfg["channel"], cfg["iface"],
                                       " (your uplink)" if cfg["uplink"] else ""),
        "",
        "runs dhcp + dns + a sign-in page.",
        "any device that joins sees it.",
    ]
    y = 50
    for ln in lines:
        if ln:
            app.text(0, y, ln, size=12, color=cp0.MID, align="center", width=W)
        y += 15
    app.text(0, H - 28, "this is the only step that transmits", size=11,
             color=cp0.WARN, align="center", width=W)
    app.hint("space start · ? help · esc cancel")


def draw_running(app, sess):
    band_tag = "2.4G" if sess.band == "2.4" else "5G"
    app.title(sess.ssid[:16], right="%s ch%s live" % (band_tag, sess.channel))
    if sess.error:
        app.text(0, 60, sess.error, size=13, color=cp0.BAD, align="center", width=W)
        app.hint("esc stop")
        return
    app.text(8, 28, "clients", size=11, color=cp0.DIM)
    app.text(70, 26, "%d joined" % len(sess.clients), size=12)
    if not sess.clients:
        app.text(8, 44, "none yet", size=12, color=cp0.MID)
    else:
        y = 44
        for c in sess.clients[:3]:
            app.text(8, y, E.client_line(c)[:38], size=12)
            y += 17
    app.line(8, 100, W - 8, 100, cp0.DIM)
    app.text(8, 108, "captured", size=11, color=cp0.DIM)
    app.text(70, 106, "%d" % len(sess.captures), size=12)
    if not sess.captures:
        app.text(8, 126, "nothing submitted yet", size=12, color=cp0.MID)
    else:
        app.text(8, 126, E.capture_line(sess.captures[-1])[:38], size=12)
    app.hint("v raw · ? help · esc stop")


# ---------------------------------------------------------------- overlays
def show_help(app, screen, cfg):
    """`?` teaching overlay, reachable from everywhere. While running it leads
    with what's live right now, then the same concept + ethics text."""
    if screen == "running" and cfg:
        lead = (
            "right now: broadcasting \"%s\" on channel %s via %s.\n\n"
            "every device that joins gets the generic sign-in page instead "
            "of whatever site it tried to reach. esc tears all of it down."
            % (cfg["ssid"][:22], cfg["channel"], cfg["iface"])
        )
        app.message(lead + "\n\n" + ABOUT, title="eviltwin  about")
    else:
        app.message(ABOUT, title="eviltwin  about")


def show_raw(app, lines):
    app.message("\n".join(lines), title="raw log")


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("eviltwin", fps=12)
    screen = "idle"
    cfg = None
    sess = None

    try:
        while app.running:
            app.esc_quits = (screen == "idle")

            for k in app.keys(0.08):
                n = k.name
                if n in ("?", "help"):
                    show_help(app, screen, cfg)
                    continue
                if n == "v" and screen == "running" and sess:
                    show_raw(app, sess.raw())
                    continue

                if screen == "idle":
                    if n == "space":
                        new_cfg = run_setup(app)
                        if new_cfg:
                            cfg = new_cfg
                            screen = E.next_screen("idle", "setup_done")
                elif screen == "confirm":
                    if n == "space":
                        sess = E.Session(cfg["ssid"], cfg["channel"], cfg["iface"], cfg["band"])
                        screen = E.next_screen("confirm", "start")
                    elif n in ("esc", "del"):
                        cfg = None
                        screen = E.next_screen("confirm", "cancel")
                elif screen == "running":
                    if n in ("esc", "del"):
                        if sess:
                            sess.stop()
                        sess = None
                        cfg = None
                        screen = E.next_screen("running", "stop")

            if not app.running:
                break

            if screen == "running" and sess:
                sess.poll()

            app.clear()
            if screen == "idle":
                draw_idle(app)
            elif screen == "confirm":
                draw_confirm(app, cfg)
            elif screen == "running":
                draw_running(app, sess)
            app.show()
    finally:
        if sess:
            sess.stop()


if __name__ == "__main__":
    main()
