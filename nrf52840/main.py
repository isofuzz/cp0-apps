#!/usr/bin/env python3
"""nrf52840: host-side control panel for the nRF52840 USB dongle.

The dongle is a flashable multi-tool: it runs ONE firmware at a time. This app
is: pick a mode -> flash the firmware for it -> then the screen becomes a
frontend for whatever that firmware does, by parsing its USB-serial output.

    ESB / MouseJack   -> LOGITacker       (kbd/mouse sniff + keystroke inject)
    BLE sniff         -> Sniffle          (BLE adverts + connections)
    Zigbee / 802.15.4 -> nRF Sniffer       (capture -> pcap for Wireshark)
    BLE hijack / Zigbee coordinator        (future / stub)

All dongle I/O lives in the shared driver apps/sdk/python/nrf52840.py (a clean,
UI-free, importable module, promoted so wardrive/btradar/jacker can consume it)
and the flash mechanics in firmware.py. Both serve FAKE data when no dongle is
present, so every screen previews off-device. See README for the one-firmware
constraint and the consumer pattern (wardrive / btradar / jacker).

Preview without a device:
    tools/cp0-preview apps/nrf52840
    tools/cp0-preview apps/nrf52840 "wait:1 down enter wait:1 esc"

HARDWARE/FIRMWARE-dependent (needs the dongle to verify): detection, flashing,
and each tool's real serial parsing. Those paths are flagged in the backends.
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# The UI-free dongle driver was promoted to the shared SDK dir (beside cc1101.py)
# so wardrive/btradar/jacker can consume it; import it the way subghz imports
# cc1101. Flashing stays local (firmware.py).
_SDK = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "..", "sdk", "python"))
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

import cp0
import cp0widgets as w
import nrf52840 as backend
import firmware as fw

W, H = cp0.W, cp0.H

ABOUT = (
    "nrf52840 is a control panel for the nRF52840 USB dongle, a flashable "
    "multi-tool that runs one firmware at a time.\n\n"
    "Pick a mode on the home screen. If the dongle isn't already on that mode, "
    "it offers to flash the matching firmware (LOGITacker for ESB/MouseJack, "
    "Sniffle for BLE, nRF Sniffer for Zigbee/802.15.4). After flashing, the "
    "mode's viewer reads the tool's USB-serial output.\n\n"
    "Flashing: the dongle must be in bootloader mode first (tap RESET). The "
    "flash uses nrfutil (DFU) or a UF2 file copy, chosen by the board target. "
    "Set the board with NRF52840_BOARD and the method with NRF52840_FLASH in "
    "~/.config/cp0/settings (pca10059 / makerdiary / april; dfu / uf2).\n\n"
    "Firmware images download to ~/apps/nrf52840/data/firmware. Captures (pcap) "
    "are written to ~/apps/nrf52840/data for Wireshark.\n\n"
    "With no dongle, every screen shows faithful FAKE data so the whole flow "
    "previews. Detection, flashing and the real serial parsing still need the "
    "dongle to verify.\n\n"
    "Own devices and networks only. Keystroke injection and active sniffing of "
    "others' devices are illegal in most places.\n\n"
    "The defender's side is usbcheck, which flags the rogue HID device that "
    "keystroke injection pretends to be.")

LEGAL = "own devices only"


# ================================================================ confirm
def confirm(app, title, body, yhint="y confirm  n cancel"):
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("nrf52840", right="confirm")
            app.text(0, 32, title, size=15, bold=True, align="center", width=W)
            y = 56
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


# ================================================================ home
def screen_home(app, state):
    app.esc_quits = True
    sel = state.get("home_sel", 0)
    rows_n = len(backend.MODES) + 1            # modes + "settings / about"
    while app.running:
        st = backend.detect()
        cur = st.mode
        app.clear()
        app.title("nrf52840", right=st.summary())
        # status chips: dongle present, in-DFU, and the flashed mode
        chips = [("dongle", st.present), ("dfu", st.in_dfu)]
        if cur:
            chips.append((backend.mode_info(cur)["tool"][:10], True, True))
        else:
            chips.append(("unflashed", False))
        w.chips(app, chips)
        rows = []
        for m in backend.MODES:
            on = (m["key"] == cur)
            tag = "on" if on else ("" if m["ready"] else "soon")
            rows.append((m["label"], tag, cp0.GOOD if on else cp0.MID))
        rows.append(("settings / about", "", cp0.MID))
        app.list(rows, sel, y=46, row_h=18, bottom=H - 16)
        app.hint("enter select  r redetect  ? help  esc quit")
        app.show()
        for k in app.keys(0.5):
            if k.name in ("down", "x", "j"):
                sel = (sel + 1) % rows_n
            elif k.name in ("up", "f", "k"):
                sel = (sel - 1) % rows_n
            elif k.name == "r":
                pass                            # redetect: next loop re-reads
            elif k.name in ("?", "help"):
                show_about(app)
            elif k.name == "enter":
                state["home_sel"] = sel
                if sel == len(backend.MODES):
                    return "settings"
                return ("mode", backend.MODES[sel]["key"])
    return "quit"


def show_help(app, text, title, keys):
    """The ? page of a viewer screen."""
    old, app.esc_quits = app.esc_quits, False
    try:
        app.message(text, title=title, keys=keys)
    finally:
        app.esc_quits = old


ESB_HELP = ("devices the dongle heard talking on the 2.4 GHz ESB band (wireless "
            "keyboards and mice). Injecting types keystrokes into one, and asks "
            "first. Only a device you own.")
BLE_HELP = ("Bluetooth LE adverts heard by Sniffle, strongest first. Listen only.")
ZIGBEE_HELP = ("captures Zigbee / 802.15.4 packets on one channel (11-26) with "
               "the nRF Sniffer and writes a pcap for Wireshark. The channel can "
               "only change while a capture is stopped.")


def show_about(app):
    old, app.esc_quits = app.esc_quits, False
    try:
        app.message(ABOUT, title="nrf52840  about",
                    keys=[("up/down", "pick a mode"), ("enter", "open it"),
                          ("r", "redetect the dongle")])
    finally:
        app.esc_quits = old


# ================================================================ mode / flash
def screen_mode(app, state, key):
    """Chosen a mode. If already flashed, go straight to its viewer; otherwise
    describe it and offer to flash."""
    m = backend.mode_info(key)
    cur = backend.mode()
    if cur == key:
        return ("view", key)
    if not m["ready"]:
        old, app.esc_quits = app.esc_quits, False
        try:
            app.message("%s mode maps to %s.\n\nThis is a planned/stretch mode and "
                        "has no viewer yet. Flashing it is possible but the frontend "
                        "is a stub.\n\nrepo: %s" % (m["label"], m["tool"], m["repo"]),
                        title=m["label"])
        finally:
            app.esc_quits = old
        return "home"
    body = ("%s needs the %s firmware flashed.\n\nFlash it now? The dongle must be "
            "in bootloader mode (tap RESET). board=%s method=%s." %
            (m["label"], m["tool"], fw.board(), fw.flash_method()))
    if confirm(app, "flash %s?" % m["tool"], body, yhint="y flash  n cancel"):
        if do_flash(app, key):
            return ("view", key)
    return "home"


def do_flash(app, key):
    """Fetch (if needed) then flash, with a live progress screen. Returns True
    on success. Runs the work on a background thread so Esc stays responsive."""
    m = backend.mode_info(key)
    method = fw.flash_method()
    st = backend.detect()
    state = {"pct": 0, "msg": "preparing...", "title": "flashing %s" % m["tool"][:16]}

    def progress(pct, msg):
        state["pct"], state["msg"] = pct, msg

    def work():
        img = fw.local_image(key, method)
        if not img or not (backend.FAKE or os.path.isfile(img)):
            fr = fw.fetch_firmware(key, method=method, progress=progress)
            if not fr["ok"]:
                return {"ok": False, "error": fr.get("error") or "fetch failed",
                        "doc": fr.get("doc")}
            img = fr["path"]
        res = fw.flash(key, img, method=method, dfu_port=st.port,
                       dfu_volume=st.dfu_volume, progress=progress)
        return res

    job = app.background(work)
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running and not job["done"]:
            app.clear()
            app.title("nrf52840", right="%d%%" % state["pct"])
            app.text(0, 34, state["title"], size=16, bold=True, align="center", width=W)
            w.meter(app, 30, 86, W - 60, state["pct"] / 100.0)
            app.text(0, 104, "%d%%" % state["pct"], size=13, color=cp0.MID,
                     align="center", width=W)
            app.text(0, 126, (state["msg"] or "")[:46], size=11, color=cp0.DIM,
                     align="center", width=W)
            app.hint("flashing  do not unplug")
            app.show()
            app.keys(0.1)
    finally:
        app.esc_quits = old
    if not app.running:
        return False
    res = job.get("result") or {"ok": False, "error": job.get("error", "flash failed")}
    if res.get("ok"):
        backend.set_mode(key, {"board": fw.board(), "method": method})
    show_flash_result(app, m, res)
    return bool(res.get("ok"))


def show_flash_result(app, m, res):
    ok = res.get("ok")
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("nrf52840", right="done" if ok else "failed")
            app.rect(8, 40, W - 16, 50, color=cp0.WHITE if ok else cp0.DIM)
            app.text(0, 48, "FLASHED" if ok else "FAILED", size=20, bold=True,
                     align="center", width=W)
            sub = m["tool"] if ok else (res.get("error") or "flash failed")
            for i, ln in enumerate(app.wrap(sub, width=W - 36, size=11)[:3]):
                app.text(0, 72 + i * 13, ln, size=11,
                         color=cp0.MID if ok else cp0.WHITE, align="center", width=W)
            if ok:
                app.text(0, 118, "open %s viewer" % m["viewer"], size=11,
                         color=cp0.DIM, align="center", width=W)
            app.hint("enter continue  esc back")
            app.show()
            for k in app.keys(0.5):
                if k.name in ("enter", "esc", "del"):
                    return
    finally:
        app.esc_quits = old


# ================================================================ viewer: ESB
def screen_view_esb(app, state):
    """LOGITacker: list discovered ESB devices; enter to inject (confirm-gated)."""
    app.esc_quits = False
    sel = 0
    cancel = threading.Event()
    lock = threading.Lock()
    live = {}

    def run():
        for d in backend.capture_esb(cancel=cancel):
            with lock:
                live[d.address] = d

    job = app.background(run)
    try:
        while app.running:
            with lock:
                devs = list(live.values())
            running = not job["done"]
            app.clear()
            app.title("nrf52840 esb", right="LOGITacker" + ("  listening" if running else ""))
            if not devs:
                msg = "pair sniffing..." if running else "no devices found"
                app.text(0, 60, msg, size=14, color=cp0.MID, align="center", width=W)
                app.text(0, 84, "wake a wireless kbd/mouse near the dongle", size=11,
                         color=cp0.DIM, align="center", width=W)
                app.hint("r rescan  esc back")
            else:
                sel = min(sel, len(devs) - 1)
                app.list([d.to_row() for d in devs], sel, y=28, row_h=18, bottom=H - 16)
                app.hint("enter inject  e enum  r rescan  ?  esc")
            app.show()
            for k in app.keys(0.2):
                if k.name in ("down", "x", "j"):
                    sel += 1
                elif k.name in ("up", "f", "k"):
                    sel = max(0, sel - 1)
                elif k.name == "r":
                    cancel.set()
                    with lock:
                        live.clear()
                    cancel = threading.Event()
                    job = app.background(run)
                elif k.name in ("?", "help"):
                    show_help(app, ESB_HELP, "nrf52840 esb",
                              [("up/down", "pick a device"), ("enter", "inject keystrokes"),
                               ("e", "enumerate it"), ("r", "rescan")])
                elif k.name == "enter" and devs:
                    target = devs[min(sel, len(devs) - 1)]
                    do_inject(app, target)
                elif k.name == "e" and devs:
                    target = devs[min(sel, len(devs) - 1)]
                    do_enum(app, target)
                elif k.name in ("esc", "del"):
                    cancel.set()
                    return "home"
    finally:
        cancel.set()
    return "quit"


def do_inject(app, target):
    if not target.vulnerable:
        old, app.esc_quits = app.esc_quits, False
        try:
            app.message("%s looks encrypted (no recovered key), so MouseJack "
                        "keystroke injection probably won't take.\n\nLOGITacker can "
                        "still try; run it from the dongle CLI." % target.address,
                        title="esb  inject")
        finally:
            app.esc_quits = old
        return
    body = ("send a canned keystroke payload to %s via LOGITacker. own devices "
            "only; injecting into others' dongles is illegal." % target.address)
    if not confirm(app, "inject keystrokes?", body, yhint="y send  n cancel"):
        return
    # Route through the SHARED driver's inject() (LOGITacker `inject target` +
    # `inject execute`), not a local re-impl -- jacker and this app share one
    # injector. REAL send needs the dongle; FAKE simulates it.
    res = backend.inject(target.address, text="hi")   # canned demo string
    _show_esb_result(app, "esb  inject", res)


def do_enum(app, target):
    """LOGITacker active enumeration of the selected device: transmits probe
    frames to test for plain injection + discover other addresses -- an active op,
    so confirm-gated like inject. Routes through the shared driver's EsbTool."""
    body = ("actively enumerate %s via LOGITacker? this TRANSMITS probe frames to "
            "the device. own devices only." % target.address)
    if not confirm(app, "active enum?", body, yhint="y enum  n cancel"):
        return
    with backend.esb_tool() as tool:
        res = tool.enumerate(target.address, active=True)
    _show_esb_result(app, "esb  enum", res)


def _show_esb_result(app, title, res):
    """Show an EsbResult: the CLI line(s) that ran (or would), and the outcome.
    FAKE simulates the reply; real execution/parsing needs the dongle."""
    old, app.esc_quits = app.esc_quits, False
    try:
        lines = "\n".join("  " + c for c in res.commands)
        tail = "simulated (no dongle)" if backend.FAKE else "ran on dongle (unverified)"
        app.message("%s\n\nLOGITacker CLI:\n%s\n\n(%s)" % (
            res.detail or ("ok" if res.ok else "failed"), lines, tail), title=title)
    finally:
        app.esc_quits = old


# ================================================================ viewer: BLE
def screen_view_ble(app, state):
    """Sniffle: live list of BLE adverts (addr, name, RSSI, channel)."""
    app.esc_quits = False
    sel = 0
    cancel = threading.Event()
    lock = threading.Lock()
    live = {}

    def run():
        for a in backend.capture_ble(cancel=cancel):
            with lock:
                live[a.addr] = a

    job = app.background(run)
    try:
        while app.running:
            with lock:
                advs = sorted(live.values(), key=lambda a: -(a.rssi or -999))
            running = not job["done"]
            app.clear()
            app.title("nrf52840 ble", right="Sniffle  %d seen" % len(advs))
            if not advs:
                app.text(0, 64, "sniffing adverts..." if running else "nothing heard",
                         size=14, color=cp0.MID, align="center", width=W)
                app.hint("r rescan  esc back")
            else:
                sel = min(sel, len(advs) - 1)
                app.list([a.to_row() for a in advs], sel, y=28, row_h=18, bottom=H - 28)
                a = advs[min(sel, len(advs) - 1)]
                detail = "%s  %s  ch%s  %s" % (a.addr, a.addr_type,
                         a.channel if a.channel is not None else "-", a.adv_type)
                app.text(8, H - 26, detail[:52], size=11, color=cp0.DIM)
                app.hint("up/dn pick  r rescan  ? help  esc back")
            app.show()
            for k in app.keys(0.2):
                if k.name in ("down", "x", "j"):
                    sel += 1
                elif k.name in ("up", "f", "k"):
                    sel = max(0, sel - 1)
                elif k.name == "r":
                    cancel.set()
                    with lock:
                        live.clear()
                    cancel = threading.Event()
                    job = app.background(run)
                elif k.name in ("?", "help"):
                    show_help(app, BLE_HELP, "nrf52840 ble",
                              [("up/down", "pick an advert"), ("r", "rescan")])
                elif k.name in ("esc", "del"):
                    cancel.set()
                    return "home"
    finally:
        cancel.set()
    return "quit"


# ================================================================ viewer: Zigbee
def screen_view_zigbee(app, state):
    """nRF Sniffer: pick a channel, show live packet count + a scrolling capture
    summary, and write a pcap for Wireshark."""
    app.esc_quits = False
    channel = state.get("zch", 11)
    cancel = threading.Event()
    lock = threading.Lock()
    capture = {"on": False, "count": 0, "recent": [], "pcap": None, "writer": None}

    def run(ch):
        pw = None
        if not backend.FAKE:
            try:
                pw = backend.PcapWriter(backend.new_pcap_path("zigbee"))
                capture["pcap"] = pw.path
                capture["writer"] = pw
            except OSError:
                pw = None
        for p in backend.capture_dot15(channel=ch, cancel=cancel):
            with lock:
                capture["count"] += 1
                capture["recent"].append(p)
                del capture["recent"][:-40]
            if pw:
                try:
                    pw.write(p.data)
                except OSError:
                    pass
        if pw:
            pw.close()

    job = None
    try:
        while app.running:
            with lock:
                count = capture["count"]
                recent = list(capture["recent"])[-6:]
            running = capture["on"] and job is not None and not job["done"]
            app.clear()
            right = "ch %d / %d MHz" % (channel, backend.dot15_mhz(channel))
            app.title("nrf52840 zigbee", right=right)
            w.big_number(app, 10, 30, str(count), unit="pkts",
                         label="captured" + (" (live)" if running else ""))
            if capture["pcap"]:
                app.text(8, 78, "-> " + os.path.basename(capture["pcap"]), size=11,
                         color=cp0.DIM)
            entries = [("%s %dB  %s dBm" % (p.frame_type, len(p.data),
                        p.rssi if p.rssi is not None else "?")) for p in recent]
            w.log_view(app, entries, y0=94, y1=H - 18)
            if running:
                app.hint("o stop+save  </> channel  ?  esc")
            else:
                app.hint("o capture  </> channel  r reset  ?  esc")
            app.show()
            for k in app.keys(0.2):
                if k.name in ("right", "c"):
                    if not running:
                        channel = min(26, channel + 1)
                elif k.name in ("left", "z"):
                    if not running:
                        channel = max(11, channel - 1)
                elif k.name == "o":
                    if running:
                        cancel.set()
                        capture["on"] = False
                    else:
                        cancel = threading.Event()
                        with lock:
                            capture["count"] = 0
                            capture["recent"] = []
                            capture["pcap"] = None
                        capture["on"] = True
                        job = app.background(run, channel)
                elif k.name in ("?", "help"):
                    show_help(app, ZIGBEE_HELP, "nrf52840 zigbee",
                              [("o", "start / stop and save the capture"),
                               ("left/right", "channel (when stopped)"),
                               ("r", "reset the count (when stopped)")])
                elif k.name == "r" and not running:
                    with lock:
                        capture["count"] = 0
                        capture["recent"] = []
                        capture["pcap"] = None
                elif k.name in ("esc", "del"):
                    cancel.set()
                    state["zch"] = channel
                    return "home"
    finally:
        cancel.set()
    return "quit"


# ================================================================ viewer: stub
def screen_view_stub(app, state, key):
    m = backend.mode_info(key)
    old, app.esc_quits = app.esc_quits, False
    try:
        app.message("%s (%s) is a planned mode.\n\nThe firmware can be flashed but "
                    "this frontend is not built yet.\n\nrepo: %s" %
                    (m["label"], m["tool"], m["repo"]), title=m["label"])
    finally:
        app.esc_quits = old
    return "home"


# ================================================================ settings
def screen_settings(app, state):
    old, app.esc_quits = app.esc_quits, False
    try:
        st = backend.detect()
        cur = st.mode
        lines = [
            "board    %s" % fw.board(),
            "method   %s" % fw.flash_method(),
            "mode     %s" % (backend.mode_info(cur)["tool"] if cur else "unflashed"),
            "port     %s" % (st.port or "-"),
            "nrfutil  %s" % (fw.nrfutil_cmd() or "not found"),
            "data     %s" % backend.DATA_DIR,
            "",
            "set NRF52840_BOARD (pca10059/makerdiary/april)",
            "and NRF52840_FLASH (dfu/uf2) in",
            "~/.config/cp0/settings",
        ]
        app.message("\n".join(lines), title="nrf52840  settings")
    finally:
        app.esc_quits = old
    return "home"


# ================================================================ main
def main():
    app = cp0.App("nrf52840", fps=15)
    state = {"home_sel": 0, "zch": 11}
    screen = "home"
    try:
        while app.running:
            if screen == "home":
                screen = screen_home(app, state)
            elif isinstance(screen, tuple) and screen[0] == "mode":
                screen = screen_mode(app, state, screen[1])
            elif isinstance(screen, tuple) and screen[0] == "view":
                key = screen[1]
                viewer = backend.mode_info(key)["viewer"]
                if viewer == "esb":
                    screen = screen_view_esb(app, state)
                elif viewer == "ble":
                    screen = screen_view_ble(app, state)
                elif viewer == "zigbee":
                    screen = screen_view_zigbee(app, state)
                else:
                    screen = screen_view_stub(app, state, key)
            elif screen == "settings":
                screen = screen_settings(app, state)
            elif screen == "quit":
                break
            else:
                screen = "home"
    finally:
        pass


if __name__ == "__main__":
    main()
