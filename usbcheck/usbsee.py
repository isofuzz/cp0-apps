#!/usr/bin/env python3
"""usbsee: what is that USB device, really?

Plug something into the Zero's host port and usbsee reads it back from the
kernel: vendor and product, serial, and -- the part that matters -- every
interface it claims. A plain flash drive is Mass Storage and nothing else. A
"BadUSB" (an O.MG cable, a Rubber Ducky, a booby-trapped stick) also claims a
Keyboard (HID) interface, so that the moment you plug it in it can type commands
at the host. That composite -- storage AND keyboard in one device -- is the
signature usbsee flags.

  CLEAR    only ordinary things (storage, a hub, audio, a webcam...)
  SUSPECT  a lone HID device (a keyboard or mouse -- fine if you meant to plug
           one in, worth a glance if you didn't)
  ALERT    one device is BOTH storage and a keyboard -- the BadUSB signature --
           OR a lone keyboard whose USB id is a known keystroke-injection
           controller (Digispark, Malduino, Ducky-style board); it beeps

This reads the host side: it needs the Zero in Host mode (the left-edge USB-SW
switch in its default position) with the device on the left USB-C or the USB-A
port, the two hub ports (the right USB-C charges; it carries data only in Slave). It is the opposite end from the badusb app, which makes the Zero
pretend to be a keyboard. usbsee only reads /sys; it never writes to the device
and never mounts it.

Nothing here draws; main.py and cli.py import it. Headless without CP0_REAL a
sample bus with a hub, a normal stick and one BadUSB cable stands in.
"""
import os
import subprocess
import sys
import threading
import time

_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

USB_ROOT = "/sys/bus/usb/devices"
AUTOPROBE = "/sys/bus/usb/drivers_autoprobe"   # 1 = drivers auto-bind to new devices
POLL_EVERY = 1.5
LEVELS = ("CLEAR", "SUSPECT", "ALERT")

# USB interface class code (hex string) -> short human name.
CLASS_NAMES = {
    "01": "audio", "02": "comms", "03": "keyboard/HID", "05": "phys",
    "06": "image", "07": "printer", "08": "storage", "09": "hub",
    "0a": "cdc-data", "0b": "smartcard", "0d": "security", "0e": "video",
    "0f": "healthcare", "10": "av", "11": "billboard", "dc": "diagnostic",
    "e0": "wireless", "ef": "misc", "fe": "app-specific", "ff": "vendor",
}

# USB ids (vid, pid) strongly associated with keystroke-injection ("BadUSB")
# tools. The catch these add: an attack stick that is ONLY a keyboard looks just
# like a real keyboard from its interfaces alone -- but its controller gives it
# away. These same chips also appear in harmless DIY HID gadgets, so a hit is a
# reason to look, not proof. (vid, pid) -> what the board usually is.
KNOWN_BAD = {
    ("03eb", "2403"): "Atmel bootloader (Rubber Ducky-style)",
    ("16c0", "27db"): "Digispark / V-USB HID",
    ("16c0", "05df"): "V-USB HID (Digispark-class)",
    ("2341", "8036"): "Arduino Leonardo (Malduino platform)",
    ("2341", "8037"): "Arduino Micro (Malduino platform)",
    ("1b4f", "9205"): "SparkFun Pro Micro (Malduino Elite)",
    ("1b4f", "9206"): "SparkFun Pro Micro (Malduino Elite)",
}


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def mode():
    return "sample" if _fake() else "real"


# ---------------------------------------------------------------- shield
def _sudo(*args, timeout=8):
    """Run a privileged command non-interactively (sudo is passwordless on the
    device, as the recon app relies on). Returns the CompletedProcess."""
    return subprocess.run(["sudo", "-n", *args], capture_output=True, text=True,
                          timeout=timeout)


class Shield:
    """Make it safe to plug an unknown device in while usbsee is open.

    Two flips, both reversible:
      * drivers_autoprobe -> 0, so the kernel enumerates a new device (usbsee can
        still read every descriptor) but binds NO driver -- a BadUSB keyboard
        cannot type, storage cannot mount.
      * pause usbguard, so its always-on policy does not de-authorize the device
        under inspection (a de-authorized device hides its interfaces from us).

    exit() restores both to exactly what they were before enter() (autoprobe
    may already have been 0; usbguard may not have been running). It is a no-op
    when faked/headless or when sudo is not available, and it reports that so
    the UI can say the shield is off. A failed restore leaves active True and
    err set, so the UI shows it and exit() can be retried.
    """

    def __init__(self):
        self.active = False
        self.available = None      # None until enter() tried; then True/False
        self.guard_paused = False
        self.autoprobe_orig = None  # "0"/"1" read before enter() changed it
        self.autoprobe_changed = False
        self.err = ""

    @staticmethod
    def _why(res, fallback):
        txt = ((res.stderr or "") + (res.stdout or "")).strip()
        return txt.splitlines()[-1][:60] if txt else fallback

    @staticmethod
    def _read_autoprobe():
        try:
            with open(AUTOPROBE) as f:
                v = f.read().strip()
        except OSError:
            r = _sudo("cat", AUTOPROBE)
            v = r.stdout.strip() if r.returncode == 0 else ""
        return v if v in ("0", "1") else None

    def _restore(self):
        """Put back what this shield changed; returns a list of failures."""
        errs = []
        if self.autoprobe_changed:
            try:
                w = _sudo("sh", "-c", "printf %s > %s" % (self.autoprobe_orig, AUTOPROBE))
                if w.returncode == 0:
                    self.autoprobe_changed = False
                else:
                    errs.append("autobind: " + self._why(w, "write refused"))
            except Exception as e:  # noqa: BLE001
                errs.append("autobind: %s" % e)
        if self.guard_paused:
            try:
                g = _sudo("systemctl", "start", "usbguard")
                if g.returncode == 0:
                    self.guard_paused = False
                else:
                    errs.append("usbguard: " + self._why(g, "start failed"))
            except Exception as e:  # noqa: BLE001
                errs.append("usbguard: %s" % e)
        return errs

    def enter(self):
        if _fake():
            self.available = False
            self.err = "headless"
            return False
        try:
            orig = self._read_autoprobe()
            if orig is None:
                self.err = "cannot read autobind state"
                self.available = False
                return False
            self.autoprobe_orig = orig
            g = _sudo("systemctl", "is-active", "usbguard")
            if g.stdout.strip() == "active":
                s = _sudo("systemctl", "stop", "usbguard")
                if s.returncode != 0:
                    self.err = "can't pause usbguard: " + self._why(s, "sudo denied")
                    self.available = False
                    return False
                self.guard_paused = True
            if orig != "0":
                w = _sudo("sh", "-c", "printf 0 > %s" % AUTOPROBE)
                if w.returncode != 0:
                    self.err = self._why(w, "cannot disable autobind")
                    left = self._restore()
                    if left:
                        self.err += "; restore failed: " + ", ".join(left)
                    self.available = False
                    self.active = bool(self.guard_paused or self.autoprobe_changed)
                    return False
                self.autoprobe_changed = True
            self.active = True
            self.available = True
            self.err = ""
            return True
        except Exception as e:  # noqa: BLE001
            # roll back whatever already happened (usbguard paused, autobind off)
            self.err = "%s: %s" % (type(e).__name__, e)
            left = self._restore()
            if left:
                self.err += "; restore failed: " + ", ".join(left)
            self.available = False
            self.active = bool(self.guard_paused or self.autoprobe_changed)
            return False

    def exit(self):
        """Restore the original state. True when nothing is left changed."""
        if not self.active and not self.guard_paused and not self.autoprobe_changed:
            return True
        left = self._restore()
        if left:
            self.err = "restore failed: " + ", ".join(left)
            self.active = True
            return False
        self.active = False
        self.err = ""
        return True


# ---------------------------------------------------------------- whitelist
# The always-on usbguard lock blocks any USB keyboard/HID device. usbsee can add
# a device you trust (a real keyboard, a known gadget) to a managed region of the
# policy, so it is allowed from then on. These functions are pure text edits of
# usbguard's rules.conf; the Guard class below applies them with sudo.
RULES_PATH = "/etc/usbguard/rules.conf"
TRUST_BEGIN = "# >>> usbsee trusted devices >>>"
TRUST_END = "# <<< usbsee trusted devices <<<"

# What a fresh policy looks like, used only for headless preview/selftest.
_SAMPLE_RULES = "\n".join([
    "allow id 05e3:0610", "allow id 0fe6:9900",
    TRUST_BEGIN,
    'allow id 046d:c31c serial "5B39"   # usbsee: USB Keyboard',
    TRUST_END,
    "block with-interface one-of { 03:*:* }", "allow", ""])


def _clean_label(s):
    return "".join(c for c in (s or "") if c.isprintable() and c not in '#"')[:28].strip() or "device"


def trusted_rule(vid, pid, serial, label):
    """One usbguard allow rule for a specific device, as a string."""
    core = "allow id %s:%s" % (vid.lower(), pid.lower())
    if serial:
        core += ' serial "%s"' % serial
    return "%s   # usbsee: %s" % (core, _clean_label(label))


def parse_trusted(text):
    """The devices in the managed region -> [{vid, pid, serial, label}]."""
    out, inside = [], False
    for line in (text or "").splitlines():
        s = line.strip()
        if s == TRUST_BEGIN:
            inside = True
            continue
        if s == TRUST_END:
            break
        if not inside or not s.startswith("allow id "):
            continue
        body = s[len("allow id "):]
        ids = body.split()[0]
        vid, _, pid = ids.partition(":")
        serial = ""
        if 'serial "' in body:
            serial = body.split('serial "', 1)[1].split('"', 1)[0]
        label = body.split("# usbsee:", 1)[1].strip() if "# usbsee:" in body else ""
        out.append({"vid": vid, "pid": pid, "serial": serial, "label": label})
    return out


def _same(a, vid, pid, serial):
    return a["vid"].lower() == vid.lower() and a["pid"].lower() == pid.lower() \
        and (a["serial"] or "") == (serial or "")


def insert_trusted(text, vid, pid, serial, label):
    """Add an allow rule for a device into the managed region (idempotent)."""
    if any(_same(a, vid, pid, serial) for a in parse_trusted(text)):
        return text
    rule = trusted_rule(vid, pid, serial, label)
    lines, out, done = (text or "").splitlines(), [], False
    for line in lines:
        if line.strip() == TRUST_END and not done:
            out.append(rule)
            done = True
        out.append(line)
    if not done:                       # markers missing: don't guess, leave as-is
        return text
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def remove_trusted(text, vid, pid, serial):
    """Drop a device's allow rule from the managed region."""
    lines, out, inside = (text or "").splitlines(), [], False
    for line in lines:
        s = line.strip()
        if s == TRUST_BEGIN:
            inside = True
        elif s == TRUST_END:
            inside = False
        elif inside and s.startswith("allow id "):
            a = parse_trusted(TRUST_BEGIN + "\n" + line + "\n" + TRUST_END)
            if a and _same(a[0], vid, pid, serial):
                continue
        out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


class Guard:
    """The live usbguard lock: is it on, what is trusted, trust/forget a device.
    All privileged ops go through sudo -n; headless it works on in-memory sample
    rules so the whitelist screens render in preview."""

    def __init__(self):
        self.fake = _fake()
        self._fake_rules = _SAMPLE_RULES
        self.err = ""

    def active(self):
        if self.fake:
            return True
        r = _sudo("systemctl", "is-active", "usbguard")
        return r.stdout.strip() == "active"

    def read_rules(self):
        if self.fake:
            return self._fake_rules
        r = _sudo("cat", RULES_PATH)
        return r.stdout if r.returncode == 0 else ""

    def _apply(self, text):
        if self.fake:
            self._fake_rules = text
            return True
        try:
            p = subprocess.run(["sudo", "-n", "tee", RULES_PATH], input=text,
                               capture_output=True, text=True, timeout=8)
            if p.returncode != 0:
                self.err = (p.stderr or "write failed").strip()[:60]
                return False
            _sudo("systemctl", "restart", "usbguard")
            self.err = ""
            return True
        except Exception as e:  # noqa: BLE001
            self.err = "%s: %s" % (type(e).__name__, e)
            return False

    def list_trusted(self):
        return parse_trusted(self.read_rules())

    def trust(self, dev):
        label = dev.get("product") if dev.get("product") not in ("", "?") else dev.get("vendor", "")
        return self._apply(insert_trusted(self.read_rules(), dev["vid"], dev["pid"],
                                          dev.get("serial", ""), label))

    def forget(self, vid, pid, serial=""):
        return self._apply(remove_trusted(self.read_rules(), vid, pid, serial))

    def set_lock(self, on):
        if self.fake:
            return True
        _sudo("systemctl", "start" if on else "stop", "usbguard")
        if on:
            _sudo("systemctl", "enable", "usbguard")
        return True


# ---------------------------------------------------------------- sysfs
def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _usb_ids_db(path="/usr/share/misc/usb.ids"):
    """Load the usb.ids vendor/product name map if present (from usbutils).
    Returns {vid: (vendor, {pid: product})}. Empty if the file is missing."""
    db = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            vid = None
            for line in f:
                if line.startswith("#") or not line.strip():
                    continue
                if not line.startswith("\t"):
                    if "  " in line and not line.startswith("\t"):
                        code, _, name = line.partition("  ")
                        code = code.strip()
                        if len(code) == 4 and all(c in "0123456789abcdef" for c in code.lower()):
                            vid = code.lower()
                            db[vid] = (name.strip(), {})
                        else:
                            vid = None
                elif line.startswith("\t") and not line.startswith("\t\t") and vid:
                    code, _, name = line.strip().partition("  ")
                    db[vid][1][code.strip().lower()] = name.strip()
    except OSError:
        return {}
    return db


def classify(ifaces, product, device_class, vid="", pid=""):
    """Judge a device from its interface classes, with its USB id as a
    tie-breaker. Returns (flag, level, why).
    flag: '' | STORAGE | HID | BADUSB | HUB | OTHER."""
    cset = set(ifaces)
    has_hid = "03" in cset
    has_msc = "08" in cset
    known = KNOWN_BAD.get((vid.lower(), pid.lower())) if vid and pid else None
    if has_hid and has_msc:
        return "BADUSB", "ALERT", "one device is BOTH storage and a keyboard"
    if known and has_hid:
        return "BADUSB", "ALERT", "a known keystroke-injection controller (%s)" % known
    if has_hid:
        return "HID", "SUSPECT", "a keyboard/HID device"
    if known:
        return "BADUSB", "SUSPECT", "a known BadUSB controller, idle or in bootloader (%s)" % known
    if cset == {"09"}:
        return "HUB", "CLEAR", "a USB hub"
    if has_msc:
        return "STORAGE", "CLEAR", "mass storage (a drive)"
    return "OTHER", "CLEAR", ""


def enumerate_devices(root=USB_ROOT, db=None):
    """Read every USB device from sysfs. Returns a list of dicts, each
    {vid, pid, vendor, product, serial, ifaces (hex class strings), iface_names,
    flag, level, why, path}. Interfaces (names with ':') and bare root hubs are
    folded into their device. Read-only."""
    db = db if db is not None else _usb_ids_db()
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    out = []
    for name in names:
        if ":" in name:            # an interface, handled with its device
            continue
        p = os.path.join(root, name)
        vid = _read(os.path.join(p, "idVendor")).lower()
        pid = _read(os.path.join(p, "idProduct")).lower()
        if not vid:                # not a real device node
            continue
        ifaces = []
        for iname in names:
            if iname.startswith(name + ":"):
                ic = _read(os.path.join(root, iname, "bInterfaceClass")).lower()
                if ic:
                    ifaces.append(ic)
        vendor = _read(os.path.join(p, "manufacturer"))
        product = _read(os.path.join(p, "product"))
        if db:
            ent = db.get(vid)
            if ent:
                vendor = vendor or ent[0]
                product = product or ent[1].get(pid, "")
        dclass = _read(os.path.join(p, "bDeviceClass")).lower()
        flag, level, why = classify(ifaces, product, dclass, vid, pid)
        out.append({
            "vid": vid, "pid": pid, "vendor": vendor or "?", "product": product or "?",
            "serial": _read(os.path.join(p, "serial")), "ifaces": ifaces,
            "iface_names": sorted({CLASS_NAMES.get(i, i) for i in ifaces}),
            "flag": flag, "level": level, "why": why, "path": name,
            "allowed": _read(os.path.join(p, "authorized")) != "0",
        })
    return out


def overall(devices):
    worst = 0
    for d in devices:
        worst = max(worst, LEVELS.index(d["level"]))
    return LEVELS[worst]


# ---------------------------------------------------------------- sample data
def sample_devices():
    """A hub, an ordinary stick, a real keyboard, a storage+HID BadUSB stick,
    and a lone-HID attack board caught by its controller id."""
    raw = [
        {"vid": "05e3", "pid": "0610", "vendor": "Genesys Logic",
         "product": "USB2.0 Hub", "serial": "", "ifaces": ["09"]},
        {"vid": "0781", "pid": "5581", "vendor": "SanDisk",
         "product": "Ultra", "serial": "4C530001", "ifaces": ["08"]},
        {"vid": "413c", "pid": "2113", "vendor": "Dell",
         "product": "KB216 Keyboard", "serial": "", "ifaces": ["03"]},
        {"vid": "16d0", "pid": "0e2f", "vendor": "MCS",
         "product": "Flash Disk", "serial": "0000", "ifaces": ["08", "03"]},
        {"vid": "16c0", "pid": "27db", "vendor": "Van Ooijen",
         "product": "Digispark", "serial": "", "ifaces": ["03"]},
    ]
    out = []
    for d in raw:
        flag, level, why = classify(d["ifaces"], d["product"], "", d["vid"], d["pid"])
        # a HID-presenting device would be blocked by the usbguard lock
        allowed = "03" not in d["ifaces"]
        out.append(dict(d, flag=flag, level=level, why=why, allowed=allowed,
                        iface_names=sorted({CLASS_NAMES.get(i, i) for i in d["ifaces"]}),
                        path="sample"))
    return out


# ---------------------------------------------------------------- watcher
class Watcher:
    """Polls sysfs for plugged-in devices and exposes status() to the GUI."""

    def __init__(self):
        self.fake = _fake()
        self.db = {} if self.fake else _usb_ids_db()
        self.devices, self.level = [], "CLEAR"
        self.scans, self.last = 0, 0.0
        self.new_flagged = None       # a device that just appeared and is flagged
        self._seen = set()
        self._lock = threading.Lock()
        self._stop = False
        self._wake = threading.Event()

    def start(self):
        self._stop = False
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while not self._stop:
            devs = sample_devices() if self.fake else enumerate_devices(db=self.db)
            keys = {(d["vid"], d["pid"], d["path"]) for d in devs}
            fresh = keys - self._seen
            with self._lock:
                self.devices = devs
                self.level = overall(devs)
                for d in devs:
                    if (d["vid"], d["pid"], d["path"]) in fresh and d["flag"] in ("BADUSB", "HID"):
                        self.new_flagged = d
                self._seen = keys
                self.scans += 1
                self.last = time.time()
            self._wake.wait(POLL_EVERY)
            self._wake.clear()

    def status(self):
        with self._lock:
            return {"level": self.level, "devices": list(self.devices),
                    "scans": self.scans, "mode": mode()}

    def stop(self):
        self._stop = True
        self._wake.set()


if __name__ == "__main__":
    for d in sample_devices():
        print(d["flag"], d["level"], d["vendor"], d["product"], d["iface_names"])
    print("overall:", overall(sample_devices()))
