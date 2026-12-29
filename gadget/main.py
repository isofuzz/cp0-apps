#!/usr/bin/env python3
"""usb: make the CardputerZero a pocket USB device you plug into any computer.

Flip the physical USB-SW switch to SLAVE (left edge) and plug the right-side
USB-C into a computer. Then present the Zero as:
  * a USB drive       -- hand off firmware, drop files (a FAT image)
  * USB Ethernet      -- share the Zero's Wi-Fi/mesh to the computer, or just link
  * a USB serial port -- a COM/tty on the host

Only one at a time (one USB controller). The little screen shows whether a host
has actually connected -- it can't read the switch position, only the result.

The privileged work (configfs gadget, NAT, DHCP) is done by usbctl.py via sudo;
this is just the controller.

Headless preview:  cp0-app test gadget wait:1 down enter wait:1 esc
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0

W, H = cp0.W, cp0.H
CTL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "usbctl.py")
HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

ABOUT = ("Turn the Zero into a USB device you plug into any computer. Set the physical USB-SW "
         "switch to SLAVE (left edge) and plug the RIGHT-side USB-C into the computer. Then pick "
         "a role: a USB drive (hand off firmware / drop files), USB Ethernet (share the Zero's "
         "internet to the computer, or just a link), or a USB serial port. Only one role at a "
         "time. The screen shows whether a host actually connected -- it can't see the switch, "
         "only the result. 'share internet' routes the computer out through the Zero's Wi-Fi.")

SWITCH_HINT = "set USB-SW = SLAVE (left) + right USB-C into the computer"

# label -> usbctl args
ACTIONS = [
    ("USB drive (read/write)", ["stick"]),
    ("USB drive (read-only)", ["stick", "ro"]),
    ("USB Ethernet (link only)", ["eth"]),
    ("USB Ethernet (share internet)", ["eth", "--share"]),
    ("USB serial port", ["serial"]),
]


def ctl(*args):
    """Run the privileged engine via sudo; return its parsed JSON (or an error)."""
    if HEADLESS:
        return _fake_status(args)
    try:
        r = subprocess.run(["sudo", "-n", "python3", CTL, *args],
                           capture_output=True, text=True, timeout=30)
        line = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
        return json.loads(line) if line else {"ok": False, "error": r.stderr.strip()[:120] or "no output"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:120]}


def _fake_status(args):
    if args and args[0] != "status":
        return {"ok": True, "mode": args[0]}
    return {"ok": True, "udc": "3f980000.usb", "udc_state": "not attached", "host_attached": False,
            "mode": None, "active_gadgets": [], "net": {},
            "stick": {"path": "~/.local/share/cp0-usb/stick.img", "exists": False, "size_mb": 0}}


MODE_LABEL = {"stick": "USB drive", "eth": "USB Ethernet", "serial": "USB serial", None: "idle",
              "other": "another gadget"}


def host_line(st):
    if st.get("host_attached"):
        return "host connected", cp0.GOOD
    state = st.get("udc_state") or "no UDC"
    if state == "not attached":
        return "no host yet", cp0.DIM
    return state, cp0.WARN


def draw_status(app, st):
    app.clear()
    mode = st.get("mode")
    app.title("usblink", right=MODE_LABEL.get(mode, mode or "idle"))
    hl, hc = host_line(st)
    app.text(6, 26, "host: ", size=15, color=cp0.MID)
    app.text(48, 26, hl, size=15, color=hc)
    if mode == "eth" and st.get("net"):
        app.text(6, 46, "usb0 %s%s" % (st["net"].get("addr", ""),
                 "  sharing" if st["net"].get("share") else ""), size=13, color=cp0.MID)
    elif mode == "stick":
        s = st.get("stick") or {}
        app.text(6, 46, "drive %d MB %s" % (s.get("size_mb", 0), "read-only" if st.get("ro") else "r/w"),
                 size=13, color=cp0.MID)
    elif mode == "serial":
        app.text(6, 46, "/dev/ttyGS0  (a serial port on the host)", size=13, color=cp0.MID)
    if not st.get("host_attached"):
        app.text(6, H - 40, SWITCH_HINT, size=12, color=cp0.WARN, width=W - 12)


def act(app, args):
    app.busy("working...")
    r = ctl(*args)
    if r.get("ok"):
        if args and args[0] == "eth" and "--share" in args:
            sd = r.get("share_detail") or {}
            how = ("it should get an address automatically." if sd.get("dnsmasq") else
                   "no DHCP server (dnsmasq) here, so give it 10.55.0.2/24, gateway 10.55.0.1.")
            msg = "USB Ethernet is up and sharing out %s.\n\n%s\n\nPlug into the computer; %s" % (
                sd.get("uplink", "the uplink"), SWITCH_HINT, how)
        elif args and args[0] == "eth":
            msg = "USB Ethernet link is up (10.55.0.1).\n\n" + SWITCH_HINT
        elif args and args[0] == "stick":
            msg = "USB drive is live.\n\n%s\n\nIt appears as a removable drive on the computer." % SWITCH_HINT
        elif args and args[0] == "serial":
            msg = "USB serial is live (a COM/tty on the host).\n\n" + SWITCH_HINT
        elif args == ["stop"]:
            msg = "Stopped. The Zero is no longer a USB device."
        else:
            msg = "Done."
        app.message(msg, title="usblink")
    else:
        app.message("Couldn't do that:\n%s" % r.get("error", "unknown error"), title="usblink")


SIZE_MIN, SIZE_MAX = 8, 32768  # MB; usbctl enforces the same range


def reset_drive(app, st):
    """Erase the drive at a new size. usbctl builds the new image first and only then
    swaps it in, so a bad size, a full card or a stuck gadget leaves the old drive."""
    size = app.input("drive size MB (blank=256)", default="256")
    if size is None:
        return
    size = size.strip() or "256"
    if not size.isdigit() or not SIZE_MIN <= int(size) <= SIZE_MAX:
        app.message("Size must be a whole number of MB, %d-%d." % (SIZE_MIN, SIZE_MAX), title="usblink")
        return
    s = st.get("stick") or {}
    if s.get("exists"):
        pick = app.menu(["keep the drive", "ERASE it (%d MB of files)" % s.get("size_mb", 0)],
                        title="erase everything on the drive?", hint="enter select   esc cancel")
        if pick != 1:
            return
    app.busy("formatting...")
    r = ctl("stick-reset", size)
    app.message("drive ready: %d MB" % r.get("size_mb", 0) if r.get("ok")
                else "failed (old drive kept):\n%s" % r.get("error"), title="usblink")


def main():
    app = cp0.App("gadget")
    if "--about" in sys.argv:
        app.message(ABOUT, title="usblink")
        return 0
    app.esc_quits = False
    while app.running:
        st = ctl("status")
        draw_status(app, st)
        app.show()
        items = []
        mode = st.get("mode")
        if mode:
            items.append(("stop (%s)" % MODE_LABEL.get(mode, mode), ["stop"]))
        for label, args in ACTIONS:
            items.append((label, args))
        items.append(("size / reset the drive", ["__resize"]))
        items.append(("help", ["__help"]))
        sel = app.menu([lbl for lbl, _ in items], title="usblink: pick a role",
                       hint="enter select   esc quit")
        if sel is None:
            return 0
        _label, args = items[sel]
        if args == ["__help"]:
            app.message(ABOUT, title="usblink")
        elif args == ["__resize"]:
            reset_drive(app, st)
        else:
            act(app, args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
