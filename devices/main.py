#!/usr/bin/env python3
"""gear: what is plugged into the CardputerZero, live.

The list shows what is attached (USB, Grove Units, caps), the built-ins in one
dim line at the bottom, and the Grove hot-plug switch on top. While it's open
it watches USB through udev (no polling): a device that arrives or leaves
flashes "+ name" / "- name". Grove and the caps are rescanned on r and after
the Grove switch (they have no plug events).

Keys: enter details · g grove live/safe · r rescan · tab everything · esc quit

Headless preview (sample data):
    tools/cp0-preview apps/gear
    tools/cp0-preview apps/gear "g down enter esc tab esc"
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import gear

W, H = cp0.W, cp0.H
ROW_H, Y0 = 17, 26
FLASH_S = 4.0
PIDFILE = os.path.expanduser("~/.cache/cp0/gear-app.pid")

KEYS = [("enter", "details of the selected item"),
        ("g", "grove: live (powered) or safe to plug (off the bus, 5 V off)"),
        ("r", "rescan Grove and the caps"),
        ("tab", "show everything, attached or not"),
        ("t", "plug-in toast on/off (the pop-up over other apps)")]
ABOUT = ("USB devices show up and leave on their own. Grove Units show up within a "
         "few seconds while the port is live. g flips it: safe takes the Grove off "
         "the bus and turns its 5 V off so a Unit can go in or out; live powers it "
         "and puts it back on the bus only if it came up fine. Plug Grove Units only "
         "in safe, unless the port says 'own bus'. Caps go on with the power off; "
         "r rescans them.")
GROVE_LABEL = {"live": "live", "safe": "safe to plug", "uart": "uart (gps / unit ir)", "missing": "no power switch"}
POLL_S = 3.0                                    # cheap Grove look (known addresses) while open


def rows_for(rep, show_all=False):
    """Render rows: ('grove', mode) · ('item', attached) · ('none',) ·
    ('absent', name) · ('builtin', text)."""
    rows = [("grove", rep.get("grove", {}).get("hotplug", "safe")), ("usb", rep.get("usb_switch") or "")]
    att = rep.get("attached") or []
    rows += [("item", a) for a in att]
    if not att:
        rows.append(("none",))
    if show_all:
        rows += [("absent", n.strip()) for n in (rep.get("not_seen") or "").split(",") if n.strip()]
    s = rep.get("summary", "")
    if "Built-in: " in s:
        rows.append(("builtin", s.split("Built-in: ", 1)[1].rstrip(".")))
    return rows


def diff(old, new):
    """[('+', name)] for arrivals and [('-', name)] for departures."""
    return [("+", n) for n in sorted(new - old)] + [("-", n) for n in sorted(old - new)]


def _short_where(w):
    """'USB-A or USB-C, hub port 2, wlan1' -> 'port 2 wlan1'; 'Grove I2C 0x77' -> 'grove 0x77'."""
    import re
    m = re.search(r"hub port (\d+)(?:,\s*(.*))?", w)
    if m:
        return ("port %s %s" % (m.group(1), (m.group(2) or "").replace(",", ""))).strip()
    return w.replace("Grove I2C ", "grove ").replace("EXT header", "cap")


def _fit(app, s, width, size):
    """s cut (with an ellipsis) to fit width pixels."""
    if app.text_width(s, size) <= width:
        return s
    while s and app.text_width(s + "...", size) > width:
        s = s[:-1]
    return s.rstrip(", ") + "..."


def draw(app, rows, sel, top, rep, flash, fresh, busy):
    n_att = len(rep.get("attached") or [])
    app.title("devices", right="scanning" if busy else ("%d attached" % n_att if n_att else "nothing attached"))
    vis = (H - Y0 - 18) // ROW_H
    y = Y0
    for i, r in enumerate(rows[top:top + vis], start=top):
        on = i == sel
        if on:
            app.rect(2, y - 1, W - 4, ROW_H, cp0.MID, fill=cp0.MID)
        kind = r[0]
        if kind == "grove":
            app.text(10, y, "grove", size=13, color=cp0.WHITE)
            lab = GROVE_LABEL.get(r[1], r[1])
            if r[1] == "live" and (rep or {}).get("grove", {}).get("route") == "gpio":
                lab = "live · own bus"
            app.text(0, y, lab, size=13,
                     color=cp0.ACCENT if r[1] == "safe" and not on else cp0.WHITE, align="right", width=W - 10)
        elif kind == "usb":
            app.text(10, y, "usb", size=13, color=cp0.WHITE)
            app.text(0, y, r[1] or "...", size=13,
                     color=cp0.WHITE if on or r[1] in ("hub mode", "") else cp0.ACCENT, align="right", width=W - 10)
        elif kind == "item":
            a = r[1]
            col = cp0.ACCENT if a["name"] in fresh and not on else cp0.WHITE
            app.text(10, y, a["name"][:22], size=13, color=col)
            app.text(0, y, _short_where(a["where"])[:20], size=11, color=cp0.DIM, align="right", width=W - 10)
        elif kind == "none":
            app.text(10, y, "nothing plugged in", size=13, color=cp0.DIM)
        elif kind == "absent":
            app.text(10, y, r[1][:30], size=13, color=cp0.DIM)
            app.text(0, y, "not seen", size=11, color=cp0.DIM, align="right", width=W - 10)
        elif kind == "builtin":
            app.text(10, y + 1, _fit(app, "built-in: " + r[1], W - 20, 11), size=11, color=cp0.DIM)
        y += ROW_H
    if flash and time.time() - flash[2] < FLASH_S:
        app.hint("%s %s" % (flash[0], flash[1]))
    else:
        app.hint("enter info  g grove  r rescan  tab all")
    return vis


def details(app, r):
    kind = r[0]
    if kind == "item":
        a = r[1]
        txt = "%s\n\n%s\n\nwhere: %s" % (a["name"], a["what"], a["where"])
        if a.get("id"):
            txt += "\nusb id: %s" % a["id"]
        if a.get("use"):
            txt += "\n\nuse: %s" % a["use"]
        app.message(txt, title=a["name"][:24])
    elif kind == "builtin":
        app.message("built-in: " + r[1], title="built-in")
    elif kind == "usb":
        app.message("hub mode: the USB-SW switch (left side) is on Host, so the USB-A, the "
                    "left USB-C and Ethernet work.\n\nkeyboard mode: it is on Slave, the right "
                    "USB-C is a device port and no USB gear shows. The switch takes effect "
                    "after a reboot.", title="usb")
    elif kind == "grove":
        app.message({"live": "Grove 5 V and I2C are on. Units are powered and readable.",
                     "safe": "Grove 5 V is off. Plug or unplug a Unit, then press g.",
                     "uart": "Grove 5 V is on with the pins on UART (a GPS or Unit IR)."}
                    .get(r[1], r[1]), title="grove")


class Watch:
    """USB plug events from udev (event-driven; nothing when the bus is quiet)."""

    def __init__(self):
        self.mon = None
        if gear.FAKE:
            return
        try:
            import pyudev
            self.mon = pyudev.Monitor.from_netlink(pyudev.Context())
            self.mon.filter_by("usb", device_type="usb_device")
            self.mon.start()
        except Exception:  # noqa: BLE001
            self.mon = None

    def changed(self):
        if self.mon is None:
            return False
        hit = False
        while True:
            ev = self.mon.poll(timeout=0)
            if ev is None:
                return hit
            hit = True


def merge_usb(rep, usb):
    """The last full report with its USB part swapped for a fresh read."""
    att = [a for a in rep.get("attached", []) if a["kind"] != "usb"]
    new = []
    for u in usb:
        dev = (", " + " ".join(u["dev"])) if u["dev"] else ""
        new.append({"kind": "usb", "name": u["name"], "what": u["what"], "use": u["use"],
                    "where": u["where"] + dev + (" BLOCKED by usbguard" if u["blocked"] else ""),
                    "id": u["id"]})
    out = dict(rep)
    out["attached"] = new + att
    return out


def merge_grove(rep, units):
    """The report with its Grove part replaced by a cheap poll's units (known
    addresses only; an unknown device found by the full scan stays)."""
    old = [a for a in rep.get("attached", []) if a["kind"] == "grove"]
    keep_unknown = [a for a in old if a["name"].startswith("unknown device")]
    new = [{"kind": "grove", "name": u["unit"], "what": u["what"], "use": u["use"],
            "where": "Grove I2C " + u["addr"]} for u in units]
    if [a["name"] for a in new] == [a["name"] for a in old if a not in keep_unknown]:
        return rep
    out = dict(rep)
    out["attached"] = [a for a in rep.get("attached", []) if a["kind"] != "grove"] + new + keep_unknown
    return out


def main():
    app = cp0.App("devices", fps=10)
    try:
        os.makedirs(os.path.dirname(PIDFILE), exist_ok=True)
        with open(PIDFILE, "w") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    rep = {"attached": [], "grove": {"hotplug": gear.grove_mode()}, "summary": ""}
    job = app.background(gear.report)
    watch = Watch()
    sel = top = 0
    show_all = False
    flash, fresh, fresh_t = None, set(), 0.0
    names = None
    dirty = True
    polled = time.time()
    try:
        while app.running:
            first = False
            if job and job.get("done"):
                rep = job.get("result") or rep
                first = names is None             # the first scan: nothing "new" to flash
                job = None
                dirty = True
            if watch.changed() and not job:
                time.sleep(0.3)                     # let the driver bind (tty / wlan)
                usb, _m = gear.usb_now()
                rep = merge_usb(rep, usb)
                dirty = True
            if not job and rep.get("grove", {}).get("hotplug") == "live" and time.time() - polled > POLL_S:
                polled = time.time()
                rep = merge_grove(rep, gear.grove_poll())
            cur = {a["name"] for a in rep.get("attached") or []}
            if names is not None and not first and cur != names:
                d = diff(names, cur)
                flash = (d[0][0], d[0][1], time.time()) if d else flash
                fresh = {n for s, n in d if s == "+"}
                fresh_t = time.time()
            if names is not None or first:
                names = cur
            if fresh and time.time() - fresh_t > FLASH_S:
                fresh, dirty = set(), True
            if flash and time.time() - flash[2] > FLASH_S:
                flash, dirty = None, True
            rows = rows_for(rep, show_all)
            sel = min(sel, len(rows) - 1)
            if dirty or job:
                app.clear()
                vis = draw(app, rows, sel, top, rep, flash, fresh, busy=bool(job))
                app.show()
                dirty = False
            for k in app.keys(0.25):
                dirty = True
                n = k.name
                if n == "down":
                    sel = min(len(rows) - 1, sel + 1)
                elif n == "up":
                    sel = max(0, sel - 1)
                elif n == "enter":
                    details(app, rows[sel])
                elif n == "g" and not job:
                    m, note = gear.grove_toggle()
                    rep = dict(rep, grove=dict(rep.get("grove", {}), hotplug=m))
                    if note:
                        flash = ("grove:", note, time.time())
                    if m == "live":
                        job = app.background(gear.report)
                    else:
                        rep["attached"] = [a for a in rep.get("attached", []) if a["kind"] != "grove"]
                elif n == "r" and not job:
                    job = app.background(gear.report, True, True, True)
                elif n == "tab":
                    show_all = not show_all
                elif n == "t":
                    on = gear.set_plug_toast(not gear.plug_toast()[0])
                    flash = ("plug toast:", "on" if on else "off", time.time())
                elif k.ch == "?" or n == "?":
                    app.message(ABOUT, title="devices", keys=KEYS)
                elif n == "esc":
                    return
            vis = (H - Y0 - 18) // ROW_H
            if sel < top:
                top = sel
            elif sel >= top + vis:
                top = sel - vis + 1
    finally:
        try:
            os.remove(PIDFILE)
        except OSError:
            pass


if __name__ == "__main__":
    main()
