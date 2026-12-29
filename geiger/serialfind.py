"""serialfind.py: find USB devices and USB-serial ports by VID:PID, from sysfs.

Tiny local helper for the geiger app (GQ GMC over a CH340, RadiaCode on USB).
It belongs in the SDK's serialdev.py; move it there once that module settles.
Never opens a device: it only reads sysfs.
"""
import glob
import os

SYS_TTY = "/sys/class/tty"
SYS_USB = "/sys/bus/usb/devices"


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip().lower()
    except OSError:
        return ""


def usb_ids(root=SYS_USB):
    """{(vid, pid)} of every USB device on the bus, lower-case hex."""
    out = set()
    for d in glob.glob(os.path.join(root, "*")):
        vid, pid = _read(d + "/idVendor"), _read(d + "/idProduct")
        if vid and pid:
            out.add((vid, pid))
    return out


def usb_present(ids, root=SYS_USB):
    """True if any (vid, pid) in `ids` is on the bus."""
    return bool(usb_ids(root) & set(ids))


def tty_ports(ids, root=SYS_TTY):
    """['/dev/ttyUSB0', ...] whose USB parent device is one of `ids`, sorted."""
    out = []
    for tty in sorted(glob.glob(os.path.join(root, "ttyUSB*")) +
                      glob.glob(os.path.join(root, "ttyACM*"))):
        d = os.path.realpath(os.path.join(tty, "device"))
        for _ in range(5):                       # interface -> device: a few levels up
            vid = _read(os.path.join(d, "idVendor"))
            if vid:
                if (vid, _read(os.path.join(d, "idProduct"))) in ids:
                    out.append("/dev/" + os.path.basename(tty))
                break
            d = os.path.dirname(d)
    return out
