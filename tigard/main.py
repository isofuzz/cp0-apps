#!/usr/bin/env python3
"""tigard: hardware-hacking front panel for the Tigard (FT2232H).

    uart     serial console on the UART header, with baud auto-detect + a log
    spi      identify and dump an SPI flash (read twice, verify, sha256, look inside)
    i2c      scan the bus, dump a 24Cxx EEPROM
    jtag     autoprobe the scan chain (IDCODEs, maker)
    swd      read the DPIDR + DAP info of an ARM target
    wiring   which switch, which header, which pins, per job
    watch    with a Bitmagic on Tigard's LA header, record every probe/scan;
             the capture opens in the logic app

All hardware I/O is in tigard.py (UI-free, FAKE data when headless). Nothing
here writes to a chip. Preview on the device:
    cp0-app test tigard wait:1 enter enter wait:2 esc esc
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import tigard as tg

W, H = cp0.W, cp0.H

ABOUT = (
    "tigard drives the Tigard, an FT2232H board with level shifters and "
    "headers for UART, SPI, I2C, JTAG and SWD.\n\n"
    "Two switches matter. Mode: JTAG/SPI for SPI flash and JTAG, SWD/I2C for "
    "I2C and SWD (UART works in either). Voltage: the target's logic level, "
    "or VTGT to take it from the target. Start with VTGT and nothing powered, "
    "wire up, then power the target. 'wiring' has the pins for each job.\n\n"
    "uart: auto-detect listens at each baud while the target boots (power-cycle "
    "it), then opens a console. Typed lines go out with a CR. ctrl+c sends ^C. "
    "Everything received is logged to data/uart-*.log.\n\n"
    "spi: identifies the chip with flashrom, then dumps it. 'verified' reads "
    "it twice and compares. Dumps, a .txt with the sha256, and a quick binwalk "
    "+ strings look are in data/dumps/.\n\n"
    "watch: plug a Bitmagic into the 2x7 LA header and turn watch on. Each "
    "spi probe, i2c scan, jtag or swd scan is then recorded; open it in the "
    "logic app with pins set to the matching tigard profile.\n\n"
    "Read-only for now: no flash writes, no EEPROM writes. Your own hardware "
    "only.")


KEYS = [("up/down", "pick a row"), ("enter", "open it"),
        ("w", "turn watch on or off")]


# ================================================================ helpers
def _msg(app, text, title, keys=None):
    old, app.esc_quits = app.esc_quits, False
    try:
        app.message(text, title=title, keys=keys)
    finally:
        app.esc_quits = old


def _menu(app, items, title, selected=0):
    old, app.esc_quits = app.esc_quits, False
    try:
        return app.menu(items, title=title, selected=selected)
    finally:
        app.esc_quits = old


def _lines(app, title, entries):
    """Scrollable list of (text, color) entries."""
    scroll = 0
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title(title, right="%d" % len(entries))
            scroll = min(scroll, w.log_view(app, entries, scroll))
            app.hint("up/down scroll  esc back")
            app.show()
            for k in app.keys(0.5):
                if k.name == "up":
                    scroll += 3
                elif k.name == "down":
                    scroll = max(0, scroll - 3)
                elif k.name in ("esc", "del", "enter"):
                    return
    finally:
        app.esc_quits = old


def run_job(app, title, fn, cancellable=True):
    """Run fn(progress, cancel) in the background with a progress screen.
    Returns its result, or {"ok": False, "error": ...}."""
    state = {"pct": None, "text": "starting..."}
    cancel = threading.Event()

    def progress(pct, text=""):
        state["pct"], state["text"] = pct, text

    job = app.background(fn, progress, cancel)
    t0 = time.time()
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running and not job["done"]:
            app.clear()
            app.title("tigard", right="%ds" % (time.time() - t0))
            w.ctext(app, W // 2, 52, title, size=15, bold=True)
            if state["pct"] is not None:
                w.meter(app, 30, 82, W - 92, state["pct"] / 100.0,
                        value="%d%%" % state["pct"])
            w.ctext(app, W // 2, 108, (state["text"] or "")[:44], size=11, color=cp0.MID)
            app.hint("esc stop" if cancellable else "working...")
            app.show()
            for k in app.keys(0.3):
                if cancellable and k.name in ("esc", "del"):
                    cancel.set()
    finally:
        app.esc_quits = old
    if not app.running:
        cancel.set()
    if job.get("error"):
        return {"ok": False, "error": job["error"]}
    return job.get("result")


def watched(s, tag, fn):
    """Wrap a no-arg operation so it's recorded when watch is on.
    Returns a run_job-style fn. The result gets a "_watch" note."""
    def job(progress, cancel):
        if not s["watch"]:
            return fn(cancel)
        progress(None, "bitmagic recording")
        res, path, err = tg.watch(tag, lambda: fn(cancel))
        if isinstance(res, dict):
            res["_watch"] = ("recorded: logic/%s" % os.path.basename(path)) if path \
                else ("watch: %s" % err)
        return res
    return job


def _watch_note(res):
    return ("\n\n" + res["_watch"]) if isinstance(res, dict) and res.get("_watch") else ""


def need_tigard(app):
    st = tg.detect()
    if not st.present:
        _msg(app, "No Tigard found.\n\nPlug it into a USB port (the USB-A, or the "
             "USB-C OTG port). lsusb should list 0403:6010.", "tigard")
        return None
    return st


# ================================================================ home
ROWS = ["uart console", "spi flash", "i2c", "jtag scan", "swd scan",
        "dumps", "wiring", "about"]


def screen_home(app, s):
    app.esc_quits = True
    sel = s.get("sel", 0)
    while app.running:
        st = tg.detect()
        bm = tg.bitmagic()
        app.clear()
        app.title("tigard", right=st.summary())
        chips = [("tigard", st.present),
                 (os.path.basename(st.uart) if st.uart else "uart", bool(st.uart)),
                 ("bitmagic", bm)]
        chips.append(("watch on" if s["watch"] else "watch off", s["watch"] and bm, s["watch"]))
        w.chips(app, chips)
        rights = {0: str(s["baud"]) if s["baud"] else "", 5: str(len(tg.dumps()))}
        rows = [(r, rights.get(i, "")) for i, r in enumerate(ROWS)]
        app.list(rows, sel, y=46, row_h=15, size=13, bottom=H - 18)
        app.hint("enter open  w watch  ? help  esc quit")
        app.show()
        for k in app.keys(1.0):
            if k.name == "down":
                sel = (sel + 1) % len(ROWS)
            elif k.name == "up":
                sel = (sel - 1) % len(ROWS)
            elif k.name == "w":
                s["watch"] = not s["watch"]
            elif k.name in ("?", "help"):
                s["sel"] = sel
                return "about"
            elif k.name == "enter":
                s["sel"] = sel
                return ROWS[sel].split()[0]
    return "quit"


# ================================================================ uart
def screen_uart(app, s):
    st = need_tigard(app)
    if not st:
        return
    if not st.uart:
        _msg(app, "The Tigard is plugged in but its UART (port A) has no "
             "/dev/ttyUSB. Replug it; the ftdi_sio driver should claim it.", "uart")
        return
    choices = ["auto-detect baud"] + [str(b) for b in tg.BAUDS]
    start = choices.index(str(s["baud"])) if str(s["baud"]) in choices else 0
    i = _menu(app, choices, "uart baud", selected=start)
    if i is None:
        return
    baud = tg.BAUDS[i - 1] if i else None
    if baud is None:
        baud = screen_autobaud(app, st.uart)
        if not baud:
            return
    s["baud"] = baud
    console(app, st.uart, baud)


def screen_autobaud(app, port):
    res_box = {}

    def fn(progress, cancel):
        best, res = tg.autobaud(port, progress=lambda b: progress(None, "listening at %d" % b),
                                cancel=cancel)
        res_box["res"] = res
        return {"ok": best is not None, "best": best, "res": res}
    _msg(app, "Power-cycle (or reset) the target now so it prints its boot log. "
         "Then press esc/enter to start listening.", "auto-detect")
    r = run_job(app, "auto-detect baud", fn)
    if not r or not r.get("res"):
        return None
    rows = sorted(r["res"], key=lambda t: (-t[1], -t[2]))
    best = r.get("best")
    if not best:
        _msg(app, "Nothing came in at any baud.\n\nCheck GND, that Tigard RX goes "
             "to the target's TX, the voltage switch, and that the target was "
             "reset while listening.", "auto-detect")
        return None
    items = ["%d  %d%% text  %dB%s" % (b, round(100 * sc), n, "  best" if b == best else "")
             for b, sc, n in rows]
    j = _menu(app, items, "pick baud")
    return rows[j][0] if j is not None else None


def console(app, port, baud):
    con = tg.Console(port, baud)
    if not con.open():
        _msg(app, "Can't open %s:\n\n%s" % (port, con.error), "uart")
        con.close()
        return
    lines, buf, scroll = [], "", 0
    partial = ""
    old, app.esc_quits = app.esc_quits, False
    need = True
    try:
        while app.running:
            new, partial2 = con.poll()
            if new or partial2 != partial:
                lines.extend(new)
                del lines[:-600]
                partial = partial2
                need = True
            if need:
                app.clear()
                app.title("uart", right="%d  rx %s%s" % (baud, _k(con.rx),
                                                         "  nolog" if con.log_error else ""))
                shown = lines + ([partial] if partial else [])
                scroll = min(scroll, w.log_view(app, shown, scroll, y1=H - 34, gap=0))
                app.line(8, H - 33, W - 8, H - 33, cp0.DIM)
                app.text(8, H - 31, ("> " + buf + "_")[-46:], size=12, color=cp0.ACCENT)
                app.hint("enter send  ctrl+c ^C  fn+f/x scroll  esc back")
                app.show()
                need = False
            for k in app.keys(0.08, raw=True):
                need = True
                if k.name == "esc":
                    return
                if k.ctrl and k.name in ("c", "d", "z"):
                    con.send_raw(bytes([ord(k.name) - 96]))
                elif k.name == "enter":
                    con.send(buf)
                    buf, scroll = "", 0
                elif k.name == "del":
                    buf = buf[:-1]
                elif k.name == "up":
                    scroll += 3
                elif k.name == "down":
                    scroll = max(0, scroll - 3)
                elif k.name == "tab":
                    con.send_raw(b"\t")
                elif k.ch:
                    buf += k.ch
            if con.error:
                _msg(app, "Serial error:\n\n%s\n\nlog: %s" % (
                    con.error, con.log_path if not con.log_error else con.log_error), "uart")
                return
    finally:
        app.esc_quits = old
        con.close()


def _k(n):
    return "%dB" % n if n < 1024 else "%.1fk" % (n / 1024.0)


# ================================================================ spi
def screen_spi(app, s):
    if not need_tigard(app):
        return
    r = run_job(app, "identifying flash", watched(s, "spi", lambda c: tg.flash_probe(c)))
    if not r or not r.get("ok"):
        _msg(app, "No flash identified.\n\n%s%s" % (
            (r or {}).get("hint") or (r or {}).get("error") or "flashrom found nothing",
            _watch_note(r)), "spi flash")
        return
    if _watch_note(r):
        _msg(app, _watch_note(r).strip(), "spi flash")
    chips = r["chips"]
    chip = chips[0]
    if len(chips) > 1:
        i = _menu(app, ["%s %s  %dk" % (c["vendor"], c["name"], c["kb"]) for c in chips],
                  "which chip?")
        if i is None:
            return
        chip = chips[i]
    while app.running:
        head = "%s %s  %s" % (chip["vendor"], chip["name"], _kb(chip["kb"]))
        i = _menu(app, ["dump, read twice + verify", "dump, one read", "chip info"],
                  head[:30])
        if i is None:
            return
        if i == 2:
            _msg(app, "%s\n%s\n%s, %s\n\nprogrammer: %s%s" % (
                chip["vendor"], chip["name"], _kb(chip["kb"]), chip["bus"],
                tg._prog(), _watch_note(r)), "chip")
            continue
        d = run_job(app, "dumping %s" % _kb(chip["kb"]),
                    lambda p, c: tg.flash_dump(chip, p, c, verify=(i == 0)))
        if not d or not d.get("ok"):
            _msg(app, "Dump failed:\n\n%s" % (d or {}).get("error", "?"), "spi flash")
            continue
        show_dump(app, d)
        return


def _kb(kb):
    return "%d MB" % (kb // 1024) if kb >= 1024 else "%d kB" % kb


def show_dump(app, d):
    ver = {True: "yes, both reads match", False: "NO, reads differ", None: "not checked"}
    txt = "saved %s\n%d bytes\nverified: %s\nsha256 %s" % (
        os.path.basename(d["path"]), d["size"], ver[d.get("verified")], d["sha256"][:32])
    if d.get("warn"):
        txt += "\n\n! " + d["warn"]
    _msg(app, txt + "\n\nenter: look inside", "dump")
    look(app, d["path"])


def look(app, path):
    r = run_job(app, "looking inside", lambda p, c: {"ok": True, "lines": tg.analyze(path, c)})
    if r and r.get("lines"):
        _lines(app, os.path.basename(path)[:24], [(ln, cp0.WHITE) for ln in r["lines"]])


# ================================================================ i2c
def screen_i2c(app, s):
    if not need_tigard(app):
        return
    r = run_job(app, "scanning i2c", watched(s, "i2c", lambda c: tg.i2c_scan()))
    if not r or not r.get("ok"):
        _msg(app, "Scan failed:\n\n%s\n\nMode switch must be SWD/I2C.%s" % (
            (r or {}).get("error", "?"), _watch_note(r)), "i2c")
        return
    found = r["found"]
    if not found:
        _msg(app, "No device answered.\n\nMode switch on SWD/I2C? Pull-ups on the "
             "bus? GND shared? Voltage switch right?%s" % _watch_note(r), "i2c")
        return
    note = _watch_note(r)
    if note:
        _msg(app, note.strip(), "i2c")
    items = ["0x%02x  %s" % (a, h) for a, h in found]
    while app.running:
        i = _menu(app, items, "i2c  %d found" % len(found))
        if i is None:
            return
        addr = found[i][0]
        names = ["%s  %s" % (n, _kb(sz // 1024) if sz >= 1024 else "%dB" % sz)
                 for n, sz, _ in tg.EEPROMS]
        j = _menu(app, names, "dump 0x%02x as eeprom" % addr,
                  selected=4 if addr == 0x50 else 0)
        if j is None:
            continue
        kind = tg.EEPROMS[j][0]
        d = run_job(app, "reading %s" % kind, lambda p, c: tg.eeprom_dump(addr, kind, p, c))
        if not d or not d.get("ok"):
            _msg(app, "Read failed:\n\n%s" % (d or {}).get("error", "?"), "eeprom")
            continue
        head = d["head"]
        hexl = ["%04x  %s" % (o, " ".join("%02x" % b for b in head[o:o + 8]))
                for o in range(0, len(head), 8)]
        _msg(app, "saved %s\n%d bytes  sha256 %s\n\n%s" % (
            os.path.basename(d["path"]), d["size"], d["sha256"][:16], "\n".join(hexl)),
            "eeprom")


# ================================================================ jtag / swd
def screen_jtag(app, s):
    if not need_tigard(app):
        return
    r = run_job(app, "probing jtag chain", watched(s, "jtag", lambda c: tg.jtag_scan(c)))
    if not r or not r.get("ok"):
        _msg(app, "No JTAG devices.\n\n%s%s" % (
            (r or {}).get("hint") or (r or {}).get("error") or "openocd found nothing",
            _watch_note(r)), "jtag")
        return
    txt = "\n\n".join("tap %d  %s\n%s  part %s  v%s" % (
        n, t["idcode"], t["mfg"], t["part"], t["ver"]) for n, t in enumerate(r["taps"]))
    _msg(app, "%d on the chain\n\n%s%s" % (len(r["taps"]), txt, _watch_note(r)), "jtag")


def screen_swd(app, s):
    if not need_tigard(app):
        return
    r = run_job(app, "reading swd", watched(s, "swd", lambda c: tg.swd_scan(c)))
    if not r or not r.get("ok"):
        _msg(app, "No SWD target.\n\n%s%s" % (
            (r or {}).get("hint") or (r or {}).get("error") or "?", _watch_note(r)), "swd")
        return
    _msg(app, "DPIDR %s  (%s)\n\n%s%s" % (r["dpidr"], r["designer"],
                                         "\n".join(r["info"]) or "no AP info",
                                         _watch_note(r)), "swd")


# ================================================================ dumps / wiring
def screen_dumps(app, s):
    ds = tg.dumps()
    if not ds:
        _msg(app, "No dumps yet. spi flash and i2c save theirs here "
             "(~/apps/tigard/data/dumps).", "dumps")
        return
    items = ["%s  %s" % (os.path.basename(p)[:-4], _size(sz)) for p, sz, _ in ds]
    while app.running:
        i = _menu(app, items, "dumps")
        if i is None:
            return
        path = ds[i][0]
        j = _menu(app, ["look inside", "info"], os.path.basename(path)[:28])
        if j == 0:
            look(app, path)
        elif j == 1:
            txt = path[:-4] + ".txt"
            info = open(txt).read() if os.path.exists(txt) else \
                "%d bytes\nsha256 %s" % (ds[i][1], tg._sha(path))
            _msg(app, info, "info")


def _size(n):
    return "%dk" % (n // 1024) if n < 1 << 20 else "%.1fM" % (n / float(1 << 20))


def screen_wiring(app, s):
    keys = list(tg.WIRING)
    sel = 0
    while app.running:
        i = _menu(app, keys, "wiring", selected=sel)
        if i is None:
            return
        sel = i
        _msg(app, tg.WIRING[keys[i]], "wiring  %s" % keys[i])


# ================================================================ main
def main():
    app = cp0.App("tigard")
    s = {"baud": int(cp0.setting("TIGARD_BAUD", 0)) or None, "watch": False, "sel": 0}
    screens = {"uart": screen_uart, "spi": screen_spi, "i2c": screen_i2c,
               "jtag": screen_jtag, "swd": screen_swd, "dumps": screen_dumps,
               "wiring": screen_wiring}
    while app.running:
        nxt = screen_home(app, s)
        if nxt == "quit":
            break
        if nxt == "about":
            _msg(app, ABOUT, "tigard  about", keys=KEYS)
        elif nxt in screens:
            screens[nxt](app, s)
            app.esc_quits = True


if __name__ == "__main__":
    main()
