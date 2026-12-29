#!/usr/bin/env python3
"""USB HID keyboard transport for badusb: present the CardputerZero as a wired
USB keyboard to a host computer, via the Linux USB gadget framework
(configfs + libcomposite) on the CM0's dwc2 controller.

This is the wired counterpart to blehid.py (the BLE transport). Both consume
the same 8-byte boot-keyboard reports from the shared core (hidkeys.py).

HARDWARE PREREQUISITE — the physical switch:
  The Zero has a physical Host/Slave slide switch ("USB-SW", left edge). It is
  NOT software-readable. Keystroke injection only works with:
    * USB-SW set to SLAVE (left), which disconnects the internal USB hub and
      routes the CM0's USB to the RIGHT-side USB-C port, and
    * that right-side USB-C plugged into the target computer.
  In Host mode (default) the controller drives the internal hub instead, the
  gadget still binds, but the UDC never sees a host session.

HONEST READINESS — the UDC state file:
  /sys/class/udc/<udc>/state reads "not attached" until a host actually
  enumerates us (i.e. Slave + cable + target powered). It reads "configured"
  once the host has set our configuration — that, not "a UDC exists", is the
  real "ready to type" signal. host_attached() reports it truthfully; the app
  can't claim to know the switch position, only whether a host showed up.

No sudo here; like the other cp0 apps this assumes it runs with whatever
privilege configfs needs on this device (passwordless on the Zero).
Only use this against computers you own or are authorised to test.
"""
import os
import time

GADGET_ROOT = "/sys/kernel/config/usb_gadget"
GADGET_NAME = "cp0badusb"

# The standard USB HID boot-keyboard report descriptor (8-byte report: 1
# modifier byte, 1 reserved, 6 keycodes). Verbatim from the kernel's
# configfs-gadget HID keyboard example; identical to the report the core
# produces and to blehid's Report Map.
BOOT_KEYBOARD_REPORT_DESC = bytes([
    0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x05, 0x07,
    0x19, 0xE0, 0x29, 0xE7, 0x15, 0x00, 0x25, 0x01,
    0x75, 0x01, 0x95, 0x08, 0x81, 0x02, 0x95, 0x01,
    0x75, 0x08, 0x81, 0x01, 0x95, 0x05, 0x75, 0x01,
    0x05, 0x08, 0x19, 0x01, 0x29, 0x05, 0x91, 0x02,
    0x95, 0x01, 0x75, 0x03, 0x91, 0x01, 0x95, 0x06,
    0x75, 0x08, 0x15, 0x00, 0x25, 0x65, 0x05, 0x07,
    0x19, 0x00, 0x29, 0x65, 0x81, 0x00, 0xC0,
])


def udc_name():
    """The bind-able USB device controller (the dwc2 one), or None. Read-only."""
    try:
        names = sorted(n for n in os.listdir("/sys/class/udc") if not n.startswith("."))
        return names[0] if names else None
    except OSError:
        return None


def udc_state():
    """The UDC's link state string: 'not attached', 'addressed', 'configured'…
    or None if no UDC. 'configured' means a host has enumerated us."""
    u = udc_name()
    if not u:
        return None
    try:
        with open(os.path.join("/sys/class/udc", u, "state")) as f:
            return f.read().strip()
    except OSError:
        return None


def gadget_available():
    """True if the gadget stack is usable at all (a UDC exists). This does NOT
    mean a host is attached — see host_attached()."""
    return udc_name() is not None


def host_attached():
    """True once a host computer has actually enumerated and configured us:
    the real 'ready to type' signal (needs USB-SW in Slave + the right-side
    USB-C plugged into the target). 'not attached' -> False."""
    return udc_state() == "configured"


def _w(path, data):
    with open(path, "w") as f:
        f.write(data)


def gadget_setup():
    """Create the HID-keyboard USB gadget via configfs and bind it to the UDC.
    Returns {"dir","hidg","udc"} on success; raises on failure. Idempotent-ish:
    reuses an existing gadget dir. Binding does not require a host to be
    present; it only means /dev/hidgN exists and writes block until a host
    reads them."""
    import subprocess
    subprocess.run(["modprobe", "libcomposite"], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    gdir = os.path.join(GADGET_ROOT, GADGET_NAME)
    os.makedirs(gdir, exist_ok=True)
    _w(os.path.join(gdir, "idVendor"), "0x1d6b\n")      # Linux Foundation
    _w(os.path.join(gdir, "idProduct"), "0x0104\n")     # Multifunction Composite
    _w(os.path.join(gdir, "bcdDevice"), "0x0100\n")
    _w(os.path.join(gdir, "bcdUSB"), "0x0200\n")
    os.makedirs(os.path.join(gdir, "strings", "0x409"), exist_ok=True)
    _w(os.path.join(gdir, "strings", "0x409", "serialnumber"), "cp0badusb\n")
    _w(os.path.join(gdir, "strings", "0x409", "manufacturer"), "CardputerZero\n")
    _w(os.path.join(gdir, "strings", "0x409", "product"), "cp0 badusb keyboard\n")
    cdir = os.path.join(gdir, "configs", "c.1")
    os.makedirs(os.path.join(cdir, "strings", "0x409"), exist_ok=True)
    _w(os.path.join(cdir, "strings", "0x409", "configuration"), "hid\n")
    _w(os.path.join(cdir, "MaxPower"), "250\n")
    fdir = os.path.join(gdir, "functions", "hid.usb0")
    os.makedirs(fdir, exist_ok=True)
    _w(os.path.join(fdir, "protocol"), "1\n")           # boot protocol
    _w(os.path.join(fdir, "subclass"), "1\n")           # boot interface
    _w(os.path.join(fdir, "report_length"), "8\n")
    with open(os.path.join(fdir, "report_desc"), "wb") as f:
        f.write(BOOT_KEYBOARD_REPORT_DESC)
    link = os.path.join(cdir, "hid.usb0")
    if not os.path.islink(link):
        os.symlink(fdir, link)
    udc = udc_name()
    if not udc:
        raise RuntimeError("no UDC found — the gadget stack isn't available")
    # bind only if not already bound
    try:
        with open(os.path.join(gdir, "UDC")) as f:
            bound = f.read().strip()
    except OSError:
        bound = ""
    if not bound:
        _w(os.path.join(gdir, "UDC"), udc + "\n")
    hidg = None
    for _ in range(50):
        for n in sorted(os.listdir("/dev")):
            if n.startswith("hidg"):
                hidg = "/dev/" + n
                break
        if hidg:
            break
        time.sleep(0.1)
    if not hidg:
        raise RuntimeError("gadget bound but /dev/hidg* never appeared")
    return {"dir": gdir, "hidg": hidg, "udc": udc}


def gadget_teardown(gadget):
    """Unbind and remove the gadget. Best-effort: never raises."""
    if not gadget:
        return
    gdir = gadget.get("dir")
    if not gdir:
        return
    try:
        _w(os.path.join(gdir, "UDC"), "\n")
    except OSError:
        pass
    link = os.path.join(gdir, "configs", "c.1", "hid.usb0")
    for path in (link, os.path.join(gdir, "functions", "hid.usb0")):
        try:
            if os.path.islink(path):
                os.unlink(path)
            elif os.path.isdir(path):
                os.rmdir(path)
        except OSError:
            pass
    for path in (os.path.join(gdir, "configs", "c.1", "strings", "0x409"),
                 os.path.join(gdir, "configs", "c.1"),
                 os.path.join(gdir, "strings", "0x409"),
                 gdir):
        try:
            os.rmdir(path)
        except OSError:
            pass
