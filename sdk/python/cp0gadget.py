"""cp0gadget: present the CardputerZero to a host computer as a USB device.

A thin, reusable wrapper over the Linux USB gadget framework (configfs +
libcomposite) on the CM0's dwc2 controller. You build a composite gadget from
one or more functions and bind it:

    g = cp0gadget.Gadget("cp0usb", product="cp0 stick")
    g.add_mass_storage(os.path.expanduser("~/.local/share/cp0-usb/stick.img"), ro=True)
    info = g.bind()           # host now sees a USB drive
    ...
    g.teardown()

Functions supported: mass_storage (a USB drive), ecm / rndis (USB Ethernet),
acm (USB serial), hid (keyboard -- badusb's job, kept here so it can migrate).

HARDWARE PREREQUISITE (same as badusb): the Zero's physical USB-SW switch must
be in SLAVE (left), which routes the CM0's USB to the right-side USB-C; plug
that into the host. In Host mode the gadget still binds but no host ever
enumerates it. The switch is NOT software-readable -- host_attached() is the
honest "a host actually showed up" signal (UDC state == 'configured').

Only one gadget can own the single UDC at a time: bind() raises a clear error if
another gadget (e.g. badusb) already holds it. configfs needs root; on the Zero
sudo is passwordless, and these apps run unsandboxed like badusb.
"""
import os
import subprocess
import time

GADGET_ROOT = "/sys/kernel/config/usb_gadget"
UDC_DIR = "/sys/class/udc"


# ------------------------------------------------------------------ UDC
def udc_name():
    """The bind-able USB device controller (dwc2), or None."""
    try:
        names = sorted(n for n in os.listdir(UDC_DIR) if not n.startswith("."))
        return names[0] if names else None
    except OSError:
        return None


def udc_state():
    """The UDC link state: 'not attached' | 'addressed' | 'configured' | None.
    'configured' == a host has enumerated us."""
    u = udc_name()
    if not u:
        return None
    try:
        with open(os.path.join(UDC_DIR, u, "state")) as f:
            return f.read().strip()
    except OSError:
        return None


def available():
    """True if the gadget stack is usable at all (a UDC exists)."""
    return udc_name() is not None


def host_attached():
    """True once a host has enumerated and configured us (not just 'a UDC exists')."""
    return udc_state() == "configured"


def active_gadgets():
    """Names of gadgets that currently own the UDC (usually 0 or 1)."""
    out = []
    try:
        for n in os.listdir(GADGET_ROOT):
            try:
                with open(os.path.join(GADGET_ROOT, n, "UDC")) as f:
                    if f.read().strip():
                        out.append(n)
            except OSError:
                pass
    except OSError:
        pass
    return out


def _w(path, data):
    with open(path, "w") as f:
        f.write(data)


# ------------------------------------------------------------- the gadget
class Gadget:
    def __init__(self, name, vid=0x1d6b, pid=0x0104, device_bcd=0x0100, usb_bcd=0x0200,
                 manufacturer="CardputerZero", product="cp0 gadget", serial="cp0usb"):
        self.name = name
        self.dir = os.path.join(GADGET_ROOT, name)
        self.vid, self.pid = vid, pid
        self.device_bcd, self.usb_bcd = device_bcd, usb_bcd
        self.manufacturer, self.product, self.serial = manufacturer, product, serial
        self._funcs = []        # list of (function_dir_name, {metadata})
        self._needs_os_desc = False

    # -- base scaffolding (idempotent) ----------------------------------
    def _ensure_base(self):
        subprocess.run(["modprobe", "libcomposite"], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.makedirs(self.dir, exist_ok=True)
        _w(os.path.join(self.dir, "idVendor"), "0x%04x\n" % self.vid)
        _w(os.path.join(self.dir, "idProduct"), "0x%04x\n" % self.pid)
        _w(os.path.join(self.dir, "bcdDevice"), "0x%04x\n" % self.device_bcd)
        _w(os.path.join(self.dir, "bcdUSB"), "0x%04x\n" % self.usb_bcd)
        s = os.path.join(self.dir, "strings", "0x409")
        os.makedirs(s, exist_ok=True)
        _w(os.path.join(s, "serialnumber"), self.serial + "\n")
        _w(os.path.join(s, "manufacturer"), self.manufacturer + "\n")
        _w(os.path.join(s, "product"), self.product + "\n")
        c = os.path.join(self.dir, "configs", "c.1")
        os.makedirs(os.path.join(c, "strings", "0x409"), exist_ok=True)
        _w(os.path.join(c, "strings", "0x409", "configuration"), self.product + "\n")
        _w(os.path.join(c, "MaxPower"), "250\n")

    def _func_dir(self, fname):
        d = os.path.join(self.dir, "functions", fname)
        os.makedirs(d, exist_ok=True)
        return d

    # -- functions (queue before bind) ----------------------------------
    def add_mass_storage(self, backing_file, inst="usb0", removable=True, ro=False, cdrom=False):
        """Expose a file or block device to the host as a USB drive."""
        self._ensure_base()
        fname = "mass_storage.%s" % inst
        d = self._func_dir(fname)
        _w(os.path.join(d, "stall"), "1\n")
        lun = os.path.join(d, "lun.0")
        # attributes must be set BEFORE attaching the backing file -- once the
        # lun has media they lock (EBUSY).
        _w(os.path.join(lun, "removable"), "1\n" if removable else "0\n")
        _w(os.path.join(lun, "cdrom"), "1\n" if cdrom else "0\n")
        _w(os.path.join(lun, "ro"), "1\n" if ro else "0\n")
        _w(os.path.join(lun, "file"), backing_file + "\n")
        self._funcs.append((fname, {"kind": "mass_storage", "file": backing_file, "ro": ro}))
        return self

    def add_ecm(self, inst="usb0", host_mac=None, dev_mac=None):
        """USB Ethernet (CDC-ECM) -- macOS and Linux hosts."""
        self._ensure_base()
        fname = "ecm.%s" % inst
        d = self._func_dir(fname)
        if host_mac:
            _w(os.path.join(d, "host_addr"), host_mac + "\n")
        if dev_mac:
            _w(os.path.join(d, "dev_addr"), dev_mac + "\n")
        self._funcs.append((fname, {"kind": "ecm"}))
        return self

    def add_rndis(self, inst="usb0", host_mac=None, dev_mac=None):
        """USB Ethernet (RNDIS) -- Windows hosts (adds the MS OS descriptor)."""
        self._ensure_base()
        fname = "rndis.%s" % inst
        d = self._func_dir(fname)
        if host_mac:
            _w(os.path.join(d, "host_addr"), host_mac + "\n")
        if dev_mac:
            _w(os.path.join(d, "dev_addr"), dev_mac + "\n")
        # Make Windows load the RNDIS driver automatically.
        try:
            osd = os.path.join(d, "os_desc")
            if os.path.isdir(osd):
                _w(os.path.join(osd, "compatible_id"), "RNDIS\n")
                _w(os.path.join(osd, "sub_compatible_id"), "5162001\n")
        except OSError:
            pass
        self._needs_os_desc = True
        self._funcs.append((fname, {"kind": "rndis"}))
        return self

    def add_acm(self, inst="usb0"):
        """USB serial (CDC-ACM) -> a /dev/ttyGS* on us, a serial port on the host."""
        self._ensure_base()
        fname = "acm.%s" % inst
        self._func_dir(fname)
        self._funcs.append((fname, {"kind": "acm"}))
        return self

    def add_hid(self, report_desc, inst="usb0", protocol=1, subclass=1, report_length=8):
        """USB HID (boot keyboard by default)."""
        self._ensure_base()
        fname = "hid.%s" % inst
        d = self._func_dir(fname)
        _w(os.path.join(d, "protocol"), "%d\n" % protocol)
        _w(os.path.join(d, "subclass"), "%d\n" % subclass)
        _w(os.path.join(d, "report_length"), "%d\n" % report_length)
        with open(os.path.join(d, "report_desc"), "wb") as f:
            f.write(report_desc)
        self._funcs.append((fname, {"kind": "hid"}))
        return self

    # -- bind / teardown -------------------------------------------------
    def bind(self, settle=3.0):
        """Link the queued functions into the config and bind the UDC. Returns
        {"udc", "net", "tty", "functions"}; raises if the UDC is busy."""
        if not self._funcs:
            raise RuntimeError("no functions added to the gadget")
        self._ensure_base()
        others = [g for g in active_gadgets() if g != self.name]
        if others:
            raise RuntimeError("another USB gadget is active (%s) -- stop it first" % ", ".join(others))
        udc = udc_name()
        if not udc:
            raise RuntimeError("no UDC found -- the gadget stack isn't available")
        c = os.path.join(self.dir, "configs", "c.1")
        for fname, _meta in self._funcs:
            link = os.path.join(c, fname)
            if not os.path.islink(link):
                os.symlink(os.path.join(self.dir, "functions", fname), link)
        if self._needs_os_desc:
            self._enable_os_desc()
        try:
            with open(os.path.join(self.dir, "UDC")) as f:
                bound = f.read().strip()
        except OSError:
            bound = ""
        if not bound:
            try:
                _w(os.path.join(self.dir, "UDC"), udc + "\n")
            except OSError as e:
                raise RuntimeError("could not bind the UDC (%s) -- is another gadget active?" % e)
        time.sleep(0.3)
        info = {"udc": udc, "net": self._net_ifaces(), "tty": self._tty_nodes(),
                "functions": [m["kind"] for _f, m in self._funcs]}
        return info

    def _enable_os_desc(self):
        osd = os.path.join(self.dir, "os_desc")
        try:
            _w(os.path.join(osd, "use"), "1\n")
            _w(os.path.join(osd, "b_vendor_code"), "0xcd\n")
            _w(os.path.join(osd, "qw_sign"), "MSFT100\n")
            link = os.path.join(osd, "c.1")
            if not os.path.islink(link):
                os.symlink(os.path.join(self.dir, "configs", "c.1"), link)
        except OSError:
            pass

    def _net_ifaces(self):
        out = []
        for fname, meta in self._funcs:
            if meta["kind"] in ("ecm", "rndis"):
                try:
                    with open(os.path.join(self.dir, "functions", fname, "ifname")) as f:
                        out.append(f.read().strip())
                except OSError:
                    out.append("usb0")
        return out

    def _tty_nodes(self):
        return sorted("/dev/" + n for n in os.listdir("/dev") if n.startswith("ttyGS")) \
            if any(m["kind"] == "acm" for _f, m in self._funcs) else []

    def bound(self):
        try:
            with open(os.path.join(self.dir, "UDC")) as f:
                return bool(f.read().strip())
        except OSError:
            return False

    def teardown(self):
        """Unbind and remove the gadget. Best-effort; never raises."""
        if not os.path.isdir(self.dir):
            return
        try:
            _w(os.path.join(self.dir, "UDC"), "\n")
        except OSError:
            pass
        c = os.path.join(self.dir, "configs", "c.1")
        osd_link = os.path.join(self.dir, "os_desc", "c.1")
        if os.path.islink(osd_link):
            try:
                os.unlink(osd_link)
            except OSError:
                pass
        # unlink function symlinks from the config
        try:
            for n in os.listdir(c):
                p = os.path.join(c, n)
                if os.path.islink(p):
                    os.unlink(p)
        except OSError:
            pass
        # remove functions, then config, then strings, then the gadget
        fdir = os.path.join(self.dir, "functions")
        try:
            for n in os.listdir(fdir):
                try:
                    os.rmdir(os.path.join(fdir, n))
                except OSError:
                    pass
        except OSError:
            pass
        for path in (os.path.join(c, "strings", "0x409"), c,
                     os.path.join(self.dir, "strings", "0x409"), self.dir):
            try:
                os.rmdir(path)
            except OSError:
                pass
