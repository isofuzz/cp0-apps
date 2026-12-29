#!/usr/bin/env python3
"""nrf24: 2.4 GHz nRF24L01+ toolkit for the CardputerZero's combo RF cap.

Drives the nRF24 side of a CC1101+nRF24 "dual RF" cap so the Zero handles 2.4
GHz work on its own, with no Cardputer ADV / Bruce needed. Five screens,
menu-driven:

  * scanner  sweep all 126 nRF24 channels (2400-2525 MHz) and show per-channel
    activity as a B/W spectrum. Find where the 2.4 GHz devices are.
  * sniff    nRF24 pseudo-promiscuous mode (Goodspeed/Bastille: 2-byte address,
    preamble-as-address, CRC off) to discover nearby wireless keyboard/mouse
    dongles (Logitech Unifying etc.); lists the addresses + guessed vendor.
  * inject   MouseJack keystroke injection into a chosen vulnerable dongle;
    sends a canned payload after an on-screen confirm. Your own devices only.
  * pins     the (derived, env-overridable) nRF24 pinout + live link status,
    for bringing the cap up on hardware. See nrf.py's header for the derivation.

For your own devices and isolated testing only, far from other people. Injecting
into other people's dongles is illegal in most places.

The radio lives in nrf.py behind one object with a FakeNrf for headless use, so
every screen previews with no hardware. Every real nRF24 path and the whole
pinout are marked as needing on-device verification; see nrf.py.

Preview without a device:
    tools/cp0-preview apps/jacker
    tools/cp0-preview apps/jacker wait:1 enter wait:2 esc down enter wait:2 esc esc
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import nrf

W, H = cp0.W, cp0.H

LEGAL_LINE = "own gear only · isolated use only"
ABOUT_TEXT = (
    "nrf24 drives the 2.4 GHz nRF24L01+ side of a CC1101+nRF24 combo cap, so "
    "the Zero does 2.4 GHz on its own (no ADV / Bruce).\n\n"
    "scanner sweeps all 126 nRF24 channels (2400-2525 MHz) and shows a B/W "
    "activity spectrum. The busy channels stand out (Wi-Fi 1/6/11 are marked).\n\n"
    "sniff runs the nRF24 pseudo-promiscuous hack (Goodspeed/Bastille: 2-byte "
    "address = preamble, auto-ack + CRC off) to discover nearby keyboard/mouse "
    "dongles and list their addresses + guessed vendor. '!' = known-injectable.\n\n"
    "inject is MouseJack: it transmits canned keystrokes to a chosen dongle that "
    "accepts unencrypted frames. It always confirms first.\n\n"
    "This is for your own devices and isolated testing only, far from other "
    "people and their radios. Keystroke injection into others' dongles is "
    "illegal in most places.\n\n"
    "The defender's side is usbcheck: it flags a rogue HID device (the kind "
    "MouseJack impersonates) as it appears, so you can watch the attack from "
    "both ends.\n\n"
    "Hardware: the cap's nRF24 pinout is derived (Bruce + the M5 Cap-Bus + the "
    "on-device probe) and defaults to CSN=G22 CE=G23 (spidev0.1, SPI_NO_CS). "
    "Confirm it by probing: the 'pins' screen shows the live link status and "
    "every pin is env-overridable (JACKER_NRF_CSN etc.). See nrf.py.")

HOME_KEYS = [("enter", "open the highlighted screen"), ("r", "rescan for the nRF24 cap")]
SCAN_KEYS = [("left/right", "pick a channel"), ("r", "reset the spectrum")]
SNIFF_KEYS = [("enter", "pick a dongle and go to inject"), ("up/down", "move through dongles"),
              ("r", "rescan")]


# ---------------------------------------------------------------- confirm
def confirm(app, title, body, yhint="y confirm · n cancel"):
    """Blocking yes/no with a warning body. Returns True only on 'y'."""
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("nrf24", right="confirm")
            app.text(0, 34, title, size=15, bold=True, align="center", width=W)
            y = 58
            for ln in app.wrap(body, width=W - 24, size=12)[:4]:
                app.text(12, y, ln, size=12, color=cp0.MID)
                y += 16
            app.hint(yhint)
            app.show()
            for k in app.keys(0.4):
                if k.name == "y":
                    return True
                if k.name in ("n", "esc", "del"):
                    return False
    finally:
        app.esc_quits = old
    return False


# ---------------------------------------------------------------- disclaimer
def disclaimer(app):
    """Full-screen authorised-use notice shown once at launch. Enter to go on,
    Esc to quit. jacker injects keystrokes into wireless dongles, so it leads
    with the plain warning before anything else."""
    body = ("nrf24 injects keystrokes into wireless keyboard and mouse dongles "
            "(MouseJack).\n\n"
            + cp0.AUTHORIZED_USE + "\n\n"
            "Use it only on your own dongles, in isolation and away from other "
            "people and their radios. The defender's side is usbcheck, which "
            "flags a rogue HID device as it appears.")
    lines = app.wrap(body, size=12)
    top, rows = 0, 8
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("nrf24", right="read first")
            for i, ln in enumerate(lines[top:top + rows]):
                app.text(10, 26 + i * 15, ln, size=12, color=cp0.MID)
            more = "down more · " if top < len(lines) - rows else ""
            app.hint(more + "enter I understand · esc quit")
            app.show()
            for k in app.keys(0.4):
                if k.name in ("down", "x", "space"):
                    top = min(max(0, len(lines) - rows), top + 1)
                elif k.name in ("up", "f"):
                    top = max(0, top - 1)
                elif k.name == "enter":
                    return True
                elif k.name in ("esc", "del"):
                    return False
    finally:
        app.esc_quits = old
    return False


# ---------------------------------------------------------------- home
def screen_home(app, radio, state):
    app.esc_quits = True
    items = ["channel scanner", "mousejack sniff", "keystroke inject",
             "pins + link", "about + legal"]
    keys = ["scanner", "sniff", "inject", "pins", "about"]
    sel = state.get("home_sel", 0)
    while app.running:
        app.clear()
        status = "fake" if nrf.FAKE else ("linked" if getattr(radio, "linked", False)
                                          else ("no cap" if not getattr(radio, "ok", False)
                                                else "no answer"))
        app.title("nrf24", right="2.4GHz  " + status)
        # surface the dongle ESB source on the sniff row when it's the active one
        sniff_tag = ("dongle · %d" % len(state["dongles"])) if nrf.dongle_esb_available() \
            else ("%d seen" % len(state["dongles"]))
        rows = [(items[0],), (items[1], sniff_tag),
                (items[2],), (items[3],), (items[4],)]
        app.list(rows, sel, y=28, row_h=18, bottom=130)
        app.text(0, 132, LEGAL_LINE, size=11, color=cp0.DIM, align="center", width=W)
        app.hint("enter open · r rescan · ? help · esc quit")
        app.show()
        for k in app.keys(0.4):
            if k.name in ("down", "x", "j"):
                sel = (sel + 1) % len(items)
            elif k.name in ("up", "f", "k"):
                sel = (sel - 1) % len(items)
            elif k.name == "r":
                reopen_radio(radio)             # rescan for the nRF24 cap
            elif k.name in ("?", "help"):
                app.message(ABOUT_TEXT, title="nrf24 · about", keys=HOME_KEYS)
            elif k.name == "enter":
                state["home_sel"] = sel
                return keys[sel]
    return "quit"


# ---------------------------------------------------------------- scanner
def screen_scanner(app, radio, state):
    app.esc_quits = False
    avg = [0.0] * nrf.CHANNELS           # smoothed activity fed to the waterfall
    sel = 0
    # hero panel: the shared RF waterfall over all 126 nRF24 channels
    wf = w.Waterfall(10, 42, W - 20, 106, spec_h=24, axis_h=11)
    while app.running:
        try:
            acts = radio.scan_channels()
        except Exception as e:  # noqa: BLE001
            radio.error = "%s" % e
            acts = [0.0] * nrf.CHANNELS
        for i, v in enumerate(acts):
            avg[i] = avg[i] * 0.7 + v * 0.3
        wf.push(avg)
        busiest = max(range(nrf.CHANNELS), key=lambda i: avg[i])
        app.clear()
        app.title("nrf24 · scanner", right="2400-2525 MHz")
        app.text(10, 28, "ch %d  %d MHz" % (sel, nrf.ch_to_mhz(sel)), size=12, color=cp0.WHITE)
        app.text(10, 28, "busiest ch %d" % busiest, size=12, color=cp0.MID,
                 align="right", width=W - 20)
        wf.draw(app, axis=("2400", "2525"), peak="ch %d" % busiest)
        # overlays on top of the pasted waterfall: Wi-Fi markers + channel cursor
        wtop, wh = wf.wf_rect[1], wf.wf_rect[3]
        for _wch, nch in nrf.WIFI_CENTERS.items():
            mx = wf.col_x(nch, nrf.CHANNELS)
            app.line(mx, wtop, mx, wtop + wh - 1, color=cp0.DIM)
        cx = wf.col_x(sel, nrf.CHANNELS)
        app.line(cx, wf.spec_rect[1], cx, wtop + wh - 1, color=cp0.WHITE)
        if radio.error:
            app.text(0, wtop + wh // 2, radio.error[:40], size=11, color=cp0.WHITE,
                     align="center", width=W)
        app.hint("left/right channel · r reset · ? help")
        app.show()
        for k in app.keys(0.1):
            if k.name in ("right", "c"):
                sel = min(nrf.CHANNELS - 1, sel + 1)
            elif k.name in ("left", "z"):
                sel = max(0, sel - 1)
            elif k.name == "r":
                avg = [0.0] * nrf.CHANNELS
                wf.clear()
            elif k.name in ("?", "help"):
                app.message("sweeps all 126 nRF24 channels and shows the activity.",
                            title="nrf24 · scanner", keys=SCAN_KEYS)
            elif k.name in ("esc", "del"):
                return "home"
    return "quit"


# ---------------------------------------------------------------- sniff
def screen_sniff(app, radio, state):
    app.esc_quits = False
    sel = 0
    cancel = threading.Event()
    lock = threading.Lock()
    live = {}                            # address -> Dongle
    # dual source: prefer the USB dongle (LOGITacker ESB) when present+flashed,
    # else the nRF24 cap's promiscuous sniff. Both yield jacker Dongle objects.
    use_dongle = nrf.dongle_esb_available()
    src = "dongle" if use_dongle else "nrf24"

    def on_find(d):
        with lock:
            live[d.address] = d

    def run():
        if use_dongle:
            nrf.sniff_dongle(seconds=12.0, cancel=cancel, on_find=on_find)
        else:
            radio.sniff(seconds=12.0, cancel=cancel, on_find=on_find)

    job = app.background(run)
    try:
        while app.running:
            with lock:
                dongles = list(live.values())
            running = not job["done"]
            app.clear()
            app.title("nrf24 · sniff",
                      right="%s·%s" % (src, "listening" if running else "done"))
            if not dongles:
                if running:
                    app.text(0, 64, "promiscuous sniffing...", size=14, color=cp0.MID,
                             align="center", width=W)
                    app.text(0, 86, "hold a wireless kbd/mouse near the cap", size=11,
                             color=cp0.DIM, align="center", width=W)
                else:
                    app.text(0, 64, "no dongles found", size=14, color=cp0.MID,
                             align="center", width=W)
                    app.text(0, 86, "wake the kbd/mouse (type / move it), then r to rescan",
                             size=11, color=cp0.DIM, align="center", width=W)
                app.hint("r rescan · esc back")
            else:
                sel = min(sel, len(dongles) - 1)
                rows = [d.to_row() for d in dongles]
                app.list(rows, sel, y=28, row_h=18, bottom=H - 18)
                app.hint("enter inject · f/x pick · r rescan · esc")
            app.show()
            for k in app.keys(0.2):
                if k.name in ("down", "x", "j"):
                    sel += 1
                elif k.name in ("up", "f", "k"):
                    sel = max(0, sel - 1)
                elif k.name in ("?", "help"):
                    app.message("listens for keyboard/mouse dongles; ! marks injectable ones.",
                                title="nrf24 · sniff", keys=SNIFF_KEYS)
                elif k.name == "r":
                    cancel.set()
                    with lock:
                        live.clear()
                    cancel = threading.Event()
                    job = app.background(run)
                elif k.name == "enter" and dongles:
                    state["target"] = dongles[min(sel, len(dongles) - 1)]
                    cancel.set()
                    with lock:
                        state["dongles"] = list(live.values())
                    return "inject"
                elif k.name in ("esc", "del"):
                    cancel.set()
                    with lock:
                        state["dongles"] = list(live.values())
                    return "home"
    finally:
        cancel.set()
    return "quit"


# ---------------------------------------------------------------- inject
def screen_inject(app, radio, state):
    app.esc_quits = False
    dongles = state.get("dongles") or []
    target = state.get("target")
    if target is None and dongles:
        target = dongles[0]
    if target is None:
        app.message("no dongle picked yet.\n\nrun sniff first, then press enter on a "
                    "discovered dongle to bring it here.", title="nrf24 ·inject")
        return "home"
    payload_keys = list(nrf.PAYLOADS.keys())
    psel = state.get("psel", 0)
    while app.running:
        injector = nrf.active_injector()       # dongle (LOGITacker) or nrf24 cap
        app.clear()
        app.title("nrf24 · inject", right=target.vendor)
        app.text(10, 28, "target " + target.addr_str, size=13, color=cp0.WHITE)
        app.text(10, 44, "ch %d   %s" % (target.channel,
                 "injectable" if target.vulnerable else "maybe encrypted"),
                 size=11, color=cp0.MID)
        via = "dongle (LOGITacker)" if injector == "dongle" else "nRF24 cap"
        app.text(10, 44, "via " + via, size=11, color=cp0.DIM,
                 align="right", width=W - 20)
        app.text(10, 62, "payload:", size=11, color=cp0.DIM)
        app.list([(k,) for k in payload_keys], psel, y=76, row_h=16, bottom=H - 18)
        app.hint("enter send · up/down payload · esc back")
        app.show()
        for k in app.keys(0.3):
            if k.name in ("down", "x", "j"):
                psel = (psel + 1) % len(payload_keys)
            elif k.name in ("up", "f", "k"):
                psel = (psel - 1) % len(payload_keys)
            elif k.name in ("esc", "del"):
                return "home"
            elif k.name == "enter":
                state["psel"] = psel
                name = payload_keys[psel]
                if confirm(app, "inject keystrokes?",
                           "send '%s' to %s (ch %d). own devices only. injecting "
                           "into others' dongles is illegal." % (name, target.addr_str,
                                                                 target.channel)):
                    _do_inject(app, radio, target, nrf.PAYLOADS[name], name)
    return "quit"


def _do_inject(app, radio, target, payload, name):
    app.esc_quits = False
    cancel = threading.Event()
    prog = {"sent": 0, "total": 1}
    # prefer the USB dongle's LOGITacker injector when present + ESB; else the
    # nRF24 cap's own TX path (unchanged). Both return (ok, frames_sent).
    use_dongle = nrf.dongle_esb_available()
    injector = "dongle" if use_dongle else "nrf24"

    def on_frame(sent, total):
        prog["sent"], prog["total"] = sent, total

    def run():
        if use_dongle:
            return nrf.inject_dongle(target, payload, cancel=cancel, on_frame=on_frame)
        return radio.inject(target, payload, cancel=cancel, on_frame=on_frame)

    job = app.background(run)
    via = "LOGITacker" if use_dongle else "nRF24"
    while app.running and not job["done"]:
        app.clear()
        app.title("nrf24 · inject", right="%s send" % via)
        app.text(0, 40, "injecting '%s'" % name, size=14, align="center", width=W)
        app.text(0, 60, "-> " + target.addr_str, size=12, color=cp0.MID,
                 align="center", width=W)
        w.meter(app, 40, 92, W - 80, prog["sent"] / float(max(1, prog["total"])),
                value="%d/%d" % (prog["sent"], prog["total"]))
        app.hint("esc stop")
        app.show()
        for k in app.keys(0.1):
            if k.name in ("esc", "del"):
                cancel.set()
    ok = False
    if job.get("result"):
        ok = job["result"][0]
    if job.get("error"):
        app.message("inject failed:\n" + job["error"], title="nrf24 ·inject")
    elif use_dongle:
        app.message("LOGITacker injection %s\n\n-> %s\n\n(via the nRF52840 dongle)" % (
            "delivered." if ok else "stopped / partial.", target.addr_str),
            title="nrf24 ·inject")
    else:
        app.message("sent %d frames to %s via the nRF24 cap.\n\n%s" % (
            prog["sent"], target.addr_str,
            "delivered." if ok else "stopped / partial."),
            title="nrf24 ·inject")


# ---------------------------------------------------------------- pins
def screen_pins(app, radio, state):
    app.esc_quits = False
    linked = getattr(radio, "linked", False)
    while app.running:
        app.clear()
        status = "fake (preview)" if nrf.FAKE else ("linked" if linked else "no answer")
        app.title("nrf24 · pins", right=status)
        y = 30
        for label, val in nrf.config_lines():
            app.text(12, y, label, size=12, color=cp0.DIM)
            app.text(90, y, val, size=12, color=cp0.WHITE)
            y += 16
        y += 2
        if not nrf.FAKE and not linked and radio.error:
            for ln in app.wrap(radio.error, width=W - 24, size=11)[:2]:
                app.text(12, y, ln, size=11, color=cp0.MID)
                y += 13
        app.text(12, H - 30, "env: JACKER_NRF_CSN / _CE / _IRQ / _PWR",
                 size=11, color=cp0.DIM)
        app.hint("esc back · derived pins, confirm on cap")
        app.show()
        for k in app.keys(0.5):
            if k.name in ("esc", "del", "enter"):
                return "home"
    return "quit"


# ---------------------------------------------------------------- main
def reopen_radio(radio):
    """Close and re-open the nRF24 radio for a hotplug re-probe and the manual
    'r' rescan, so re-seating the cap takes effect without relaunching. Safe to
    call on the fake radio."""
    try:
        radio.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        radio.open()
    except Exception as e:  # noqa: BLE001
        radio.ok = False
        radio.error = "%s" % e
    return radio


def main():
    app = cp0.App("nrf24", fps=20)
    radio = nrf.make_radio()
    try:
        radio.open()
    except Exception as e:  # noqa: BLE001
        radio.error = "%s" % e
    state = {"dongles": [], "target": None, "home_sel": 0}
    screen = "home"
    last_probe = time.time()
    try:
        if not disclaimer(app):
            return
        while app.running:
            # hotplug: while the radio isn't up, retry opening it periodically
            if not getattr(radio, "ok", False) and time.time() - last_probe > 3.0:
                reopen_radio(radio)
                last_probe = time.time()
            if screen == "home":
                screen = screen_home(app, radio, state)
            elif screen == "scanner":
                screen = screen_scanner(app, radio, state)
            elif screen == "sniff":
                screen = screen_sniff(app, radio, state)
            elif screen == "inject":
                screen = screen_inject(app, radio, state)
            elif screen == "pins":
                screen = screen_pins(app, radio, state)
            elif screen == "about":
                app.esc_quits = False
                app.message(ABOUT_TEXT, title="nrf24 ·about")
                screen = "home"
            elif screen == "quit":
                break
            else:
                screen = "home"
    finally:
        try:
            radio.close()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    main()
