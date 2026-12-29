#!/usr/bin/env python3
"""btscan.py: a passive Bluetooth/BLE scanner over the BlueZ D-Bus API.

It reports what the Bluetooth adapter hears during discovery: every nearby
device that advertises (BLE) or answers an inquiry (classic). It never
connects, pairs, reads a characteristic or removes a device. It turns
discovery on, polls the object tree BlueZ maintains, and reads the properties
BlueZ has already collected (Address, RSSI, Name, manufacturer data,
advertised UUIDs).

How it uses BlueZ (written for this app, not copied from another project):
  * dbus.SystemBus(); the service is org.bluez.
  * org.freedesktop.DBus.ObjectManager at '/': GetManagedObjects() returns
    every object and its interfaces. Each remote device is an object with the
    org.bluez.Device1 interface, under /org/bluez/hci0/dev_XX_....
  * The adapter '/org/bluez/hci0' has org.bluez.Adapter1. Through
    org.freedesktop.DBus.Properties it is powered on and set not
    discoverable/pairable (listen only), then SetDiscoveryFilter and
    StartDiscovery. stop() calls StopDiscovery and restores Powered.

dbus is imported lazily. Where python3-dbus or BlueZ is missing (a desktop,
say) the import fails, the reason goes in .error, and a fake sample is served
so the radar, list and detail screens still preview. The fake gate matches the
other radio apps (apps/chat/gps.py, apps/nfc/st25r.py): headless without
CP0_REAL, or CP0_FAKE=1.

Nothing here draws. main.py polls .snapshot() every frame.

    sc = btscan.Scanner(); sc.start()
    ... sc.snapshot() -> [ {address, rssi, name, dist, angle, mfg, uuids, ...} ]
    sc.stop()
"""
import math
import os
import sys
import threading
import time

# Optional nRF52840 USB-dongle BLE source (Sniffle), the shared SDK driver. When
# the dongle is plugged in AND flashed to 'ble', btradar uses it as the BLE
# source instead of BlueZ; otherwise nothing here changes. Path-insert the SDK
# dir the way subghz finds cc1101.
_SDK = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "..", "sdk", "python"))
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)
try:
    import nrf52840 as _dongle
except Exception:  # noqa: BLE001 - shared module missing -> no dongle source
    _dongle = None

try:
    import cp0
    _HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001 - importable standalone
    _HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

ADAPTER_PATH = os.environ.get("CP0_BT_ADAPTER", "/org/bluez/hci0")
POLL = 0.6          # seconds between GetManagedObjects() polls
STALE = 12.0        # drop a device not heard for this long
MEDIAN_N = 5        # window for the per-device RSSI median
EMA_ALPHA = 0.4     # EMA weight on the fresh (median-filtered) sample
N_FACTOR = 2.5      # path-loss exponent for the distance estimate
REF_RSSI = -59      # 1 m reference RSSI when no TxPower is advertised


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return _HEADLESS and os.environ.get("CP0_REAL") != "1"


FAKE = _fake()


# ---------------------------------------------------------------- vendor table
# A small subset of the Bluetooth SIG "Company Identifiers" list, covering the
# manufacturers you are most likely to see. Unknown ids show as hex.
COMPANY_IDS = {
    0x0000: "Ericsson", 0x0001: "Nokia", 0x0006: "Microsoft", 0x000F: "Broadcom",
    0x004C: "Apple", 0x004F: "Aptiv", 0x0059: "Nordic Semi", 0x0075: "Samsung",
    0x0087: "Garmin", 0x00D7: "Qualcomm", 0x00E0: "Google", 0x0117: "Logitech",
    0x0131: "Cypress", 0x0157: "Anhui Huami", 0x0171: "Amazon", 0x018E: "Fitbit",
    0x01D7: "Qualcomm", 0x0201: "Tile", 0x0275: "Jaguar Land Rover",
    0x02E5: "Espressif", 0x038F: "Xiaomi", 0x0499: "Ruuvi", 0x05A7: "Sonos",
    0x0969: "Bose", 0x0A12: "Tesla",
}


def company_name(cid):
    """Company id -> a readable vendor name (or an empty string if unknown)."""
    return COMPANY_IDS.get(int(cid), "")


def vendor_of(dev):
    """A device dict -> 'Apple (0x004C)' from its ManufacturerData, or None."""
    mfg = dev.get("mfg") or {}
    if not mfg:
        return None
    cid = sorted(mfg)[0]
    name = company_name(cid)
    return "%s (0x%04X)" % (name or "unknown", cid)


# ---------------------------------------------------------------- estimates
def dist_m(rssi, txpower=None):
    """Log-distance path-loss estimate in metres. ref is the RSSI expected at
    1 m: the device's advertised TxPower when it looks like a 1 m reference (a
    negative dBm figure), otherwise -59 dBm. Many devices advertise radiated
    power (near 0 or positive) instead, which is not a 1 m reference, so those
    values are ignored. Indoor RF is noisy; this only separates near from far."""
    if rssi is None:
        return None
    ref = txpower if (txpower is not None and -100 <= txpower <= -20) else REF_RSSI
    return 10 ** ((ref - rssi) / (10.0 * N_FACTOR))


def hashed_angle(addr):
    """A display angle in degrees, derived from the address so a blip stays
    on the same spoke from frame to frame. It is not a real bearing."""
    h = 2166136261
    for ch in str(addr):
        h = ((h ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    return (h % 3600) / 10.0


# ---------------------------------------------------------------- fake sample
# A phone up close, earbuds a room away, a wearable and a beacon further out,
# and one classic device that answered an inquiry with no RSSI (outer ring).
_FAKE_DEVICES = [
    {"address": "3C:5C:C4:A1:22:0B", "name": "Pixel 7", "alias": "Pixel 7",
     "addr_type": "public", "rssi_raw": -55, "txpower": 8, "cls": None,
     "mfg": {0x00E0: b"\x01\x0a\x00"}, "appearance": 0x0040,
     "uuids": ["0000fe9f-0000-1000-8000-00805f9b34fb",
               "0000fef3-0000-1000-8000-00805f9b34fb"]},
    {"address": "6B:11:9F:3A:7C:D4", "name": None, "alias": "6B-11-9F-3A-7C-D4",
     "addr_type": "random", "rssi_raw": -70, "txpower": None, "cls": None,
     "mfg": {0x004C: b"\x07\x19\x01\x14\x20\x75\xaa\x30"}, "appearance": 0x0941,
     "uuids": []},
    {"address": "C8:0F:10:55:9E:12", "name": "Mi Smart Band", "alias": "Mi Smart Band",
     "addr_type": "random", "rssi_raw": -78, "txpower": None, "cls": None,
     "mfg": {0x0157: b"\x21\x03\x9e\x55\x10"}, "appearance": 0x0340,
     "uuids": ["0000fee0-0000-1000-8000-00805f9b34fb"]},
    {"address": "F4:2A:7D:19:C0:5E", "name": None, "alias": "RuuviTag",
     "addr_type": "random", "rssi_raw": -85, "txpower": -72, "cls": None,
     "mfg": {0x0499: b"\x05\x12\x34\x56\x78\x9a\xbc\xde"}, "appearance": None,
     "uuids": []},
    {"address": "00:1B:66:3A:9F:2C", "name": "JBL Flip 5", "alias": "JBL Flip 5",
     "addr_type": "public", "rssi_raw": None, "txpower": None, "cls": 0x240414,
     "mfg": {}, "appearance": None,
     "uuids": ["0000110b-0000-1000-8000-00805f9b34fb",
               "0000110e-0000-1000-8000-00805f9b34fb"]},
]


# ---------------------------------------------------------------- scanner
class Scanner:
    """Background BlueZ discovery poller. Start it once; read .snapshot() every
    frame; .stop() on the way out (restores the adapter and stops discovery)."""

    def __init__(self):
        self.error = None
        self.fake = FAKE
        self.source_label = "BlueZ"      # what the UI shows as the active source
        self.running = False
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._raw = {}          # address -> {hist, ema, first}
        self._devices = {}      # address -> device dict (the snapshot source)
        self._new = []          # addresses first seen since the last take_new()
        self._started_at = 0.0
        # dbus handles (device only)
        self._dbus = None
        self._adapter = None
        self._props = None
        self._mgr = None
        self._prev_powered = None

    # ---- lifecycle
    def start(self):
        if self._thread is not None or (self.fake and self.running):
            return
        self._started_at = time.time()
        if self.fake:
            self._seed_fake()
            self.running = True
            return
        if not self._connect():                 # sets self.error
            self.fake = True
            self._seed_fake()
            self.running = True
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self.running = True

    def _connect(self):
        try:
            import dbus                          # python3-dbus; device only
        except Exception as e:                   # noqa: BLE001
            self.error = "python3-dbus not installed (%s)" % e
            return False
        self._dbus = dbus
        try:
            bus = dbus.SystemBus()
            adapter_obj = bus.get_object("org.bluez", ADAPTER_PATH)
            self._adapter = dbus.Interface(adapter_obj, "org.bluez.Adapter1")
            self._props = dbus.Interface(adapter_obj, "org.freedesktop.DBus.Properties")
            root = bus.get_object("org.bluez", "/")
            self._mgr = dbus.Interface(root, "org.freedesktop.DBus.ObjectManager")
        except Exception as e:                   # noqa: BLE001
            self.error = "no BlueZ adapter at %s (%s)" % (ADAPTER_PATH, e)
            return False
        # power on (remembering the prior state) and keep this adapter invisible
        try:
            self._prev_powered = bool(self._props.Get("org.bluez.Adapter1", "Powered"))
            if not self._prev_powered:
                self._props.Set("org.bluez.Adapter1", "Powered", dbus.Boolean(True))
            self._props.Set("org.bluez.Adapter1", "Discoverable", dbus.Boolean(False))
            self._props.Set("org.bluez.Adapter1", "Pairable", dbus.Boolean(False))
        except Exception as e:                   # noqa: BLE001
            self.error = "adapter setup failed (%s)" % e
            return False
        # listen on every transport; InProgress means discovery is already on
        try:
            self._adapter.SetDiscoveryFilter({"Transport": dbus.String("auto")})
        except Exception:                        # noqa: BLE001 - filter is best-effort
            pass
        try:
            self._adapter.StartDiscovery()
        except Exception as e:                   # noqa: BLE001
            if "InProgress" not in self._dbus_name(e):
                self.error = "StartDiscovery failed (%s)" % e
                return False
        return True

    @staticmethod
    def _dbus_name(e):
        getn = getattr(e, "get_dbus_name", None)
        try:
            return getn() if getn else str(e)
        except Exception:                        # noqa: BLE001
            return str(e)

    def _run(self):
        while not self._stop.is_set():
            try:
                objs = self._mgr.GetManagedObjects()
            except Exception as e:               # noqa: BLE001
                self.error = "poll failed (%s)" % e
                self._stop.wait(POLL)
                continue
            self.error = None
            found = {}
            for _path, ifaces in objs.items():
                dev = ifaces.get("org.bluez.Device1")
                if dev is None:
                    continue
                parsed = self._parse(dev)
                if parsed["address"]:
                    found[parsed["address"]] = parsed
            self._merge(found)
            self._stop.wait(POLL)

    def stop(self):
        self._stop.set()
        t = self._thread
        self._thread = None
        if t is not None:
            t.join(timeout=1.0)
        self.running = False
        if self.fake or self._adapter is None:
            return
        try:
            self._adapter.StopDiscovery()
        except Exception:                        # noqa: BLE001
            pass
        try:                                     # leave the radio as we found it
            if self._prev_powered is False:
                self._props.Set("org.bluez.Adapter1", "Powered", self._dbus.Boolean(False))
        except Exception:                        # noqa: BLE001
            pass

    # ---- data
    @staticmethod
    def _parse(d):
        """A raw org.bluez.Device1 property dict -> plain python types."""
        def gi(k):
            v = d.get(k)
            return int(v) if v is not None else None

        def gs(k):
            v = d.get(k)
            return str(v) if v is not None else None

        mfg = {}
        md = d.get("ManufacturerData")
        if md:
            for cid, val in md.items():
                try:
                    mfg[int(cid)] = bytes(bytearray(val))
                except Exception:                # noqa: BLE001
                    pass
        return {
            "address": gs("Address") or "",
            "rssi_raw": gi("RSSI"),
            "name": gs("Name"),
            "alias": gs("Alias"),
            "addr_type": gs("AddressType"),
            "cls": gi("Class"),
            "mfg": mfg,
            "uuids": [str(u) for u in (d.get("UUIDs") or [])],
            "txpower": gi("TxPower"),
            "appearance": gi("Appearance"),
        }

    def _merge(self, found):
        now = time.time()
        with self._lock:
            for addr, dv in found.items():
                st = self._raw.get(addr)
                if st is None:
                    st = {"hist": [], "ema": None, "first": now}
                    self._raw[addr] = st
                    self._new.append(addr)
                raw = dv["rssi_raw"]
                if raw is not None:
                    st["hist"].append(raw)
                    if len(st["hist"]) > MEDIAN_N:
                        st["hist"] = st["hist"][-MEDIAN_N:]
                    med = sorted(st["hist"])[len(st["hist"]) // 2]
                    st["ema"] = med if st["ema"] is None else \
                        EMA_ALPHA * med + (1 - EMA_ALPHA) * st["ema"]
                dv["rssi"] = st["ema"]
                dv["first_seen"] = st["first"]
                dv["last_seen"] = now
                dv["dist"] = dist_m(dv["rssi"], dv["txpower"])
                dv["angle"] = hashed_angle(addr)
                self._devices[addr] = dv
            for addr in list(self._devices):     # forget what wandered off
                if now - self._devices[addr]["last_seen"] > STALE:
                    del self._devices[addr]
                    self._raw.pop(addr, None)

    def _seed_fake(self):
        now = time.time()
        with self._lock:
            for s in _FAKE_DEVICES:
                dv = dict(s)
                dv["rssi"] = None if dv["rssi_raw"] is None else float(dv["rssi_raw"])
                dv["first_seen"] = now
                dv["last_seen"] = now
                dv["dist"] = dist_m(dv["rssi"], dv["txpower"])
                dv["angle"] = hashed_angle(dv["address"])
                self._devices[dv["address"]] = dv
                self._new.append(dv["address"])

    # ---- read side (thread-safe)
    def snapshot(self):
        with self._lock:
            return [dict(v) for v in self._devices.values()]

    def get(self, addr):
        with self._lock:
            d = self._devices.get(addr)
            return dict(d) if d else None

    def take_new(self):
        """Addresses first seen since the last call (for a 'new device' chirp)."""
        with self._lock:
            n = self._new
            self._new = []
            return n


# ---------------------------------------------------------------- dongle source
# A standard 16-bit Bluetooth SIG UUID expands to this base; btradar's detail
# card shows the full form, matching what BlueZ reports.
_UUID_BASE = "0000%s-0000-1000-8000-00805f9b34fb"


def _parse_ad(hexstr):
    """Parse a Sniffle AdvData hex string ('02 01 06 03 03 0f 18') into the
    fields btradar reads: (name, mfg{cid:bytes}, uuids[], txpower, appearance).
    Standard BLE AD-structure TLVs; unknown types are skipped."""
    name = None
    mfg = {}
    uuids = []
    txpower = None
    appearance = None
    try:
        raw = bytes.fromhex((hexstr or "").replace(" ", ""))
    except ValueError:
        return name, mfg, uuids, txpower, appearance
    i = 0
    while i < len(raw):
        ln = raw[i]
        if ln == 0 or i + ln >= len(raw) + 1 or i + 1 + ln > len(raw):
            break
        ad_type = raw[i + 1]
        body = raw[i + 2:i + 1 + ln]
        if ad_type in (0x08, 0x09):                      # shortened / complete name
            name = body.decode("utf-8", "replace") or name
        elif ad_type == 0xFF and len(body) >= 2:         # manufacturer specific
            cid = body[0] | (body[1] << 8)               # little-endian company id
            mfg[cid] = bytes(body[2:])
        elif ad_type in (0x02, 0x03):                    # 16-bit service UUIDs
            for k in range(0, len(body) - 1, 2):
                uuids.append(_UUID_BASE % ("%04x" % (body[k] | (body[k + 1] << 8))))
        elif ad_type in (0x06, 0x07) and len(body) >= 16:  # 128-bit service UUID
            u = body[:16][::-1].hex()
            uuids.append("%s-%s-%s-%s-%s" % (u[0:8], u[8:12], u[12:16], u[16:20], u[20:32]))
        elif ad_type == 0x0A and body:                   # TX power level (signed)
            txpower = body[0] - 256 if body[0] >= 128 else body[0]
        elif ad_type == 0x19 and len(body) >= 2:         # appearance
            appearance = body[0] | (body[1] << 8)
        i += 1 + ln
    return name, mfg, uuids, txpower, appearance


def _ble_adv_to_device(adv):
    """A Sniffle BleAdv -> btradar's device dict (same shape as _parse()), so the
    radar/list/detail screens render it identically to a BlueZ device."""
    name, mfg, uuids, txpower, appearance = _parse_ad(adv.data)
    name = adv.name or name
    addr = (adv.addr or "").upper()
    return {
        "address": addr,
        "rssi_raw": adv.rssi,
        "name": name,
        "alias": name or addr,
        "addr_type": adv.addr_type,
        "cls": None,
        "mfg": mfg,
        "uuids": uuids,
        "txpower": txpower,
        "appearance": appearance,
    }


class DongleScanner:
    """A BLE source backed by the nRF52840 USB dongle (Sniffle). Exposes the SAME
    read API as Scanner (start/snapshot/get/take_new/stop + .fake/.error/
    ._started_at/.running/.source_label), so btradar uses it interchangeably.
    Chosen only when the dongle is present + flashed 'ble'; else btradar uses the
    BlueZ Scanner. A dongle hiccup is swallowed and left in .error."""

    def __init__(self):
        self.error = None
        self.fake = FAKE
        self.source_label = "dongle"
        self.running = False
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._raw = {}
        self._devices = {}
        self._new = []
        self._started_at = 0.0

    def start(self):
        if self._thread is not None:
            return
        self._started_at = time.time()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self.running = True

    def _run(self):
        try:
            while not self._stop.is_set():
                for adv in _dongle.capture_ble(cancel=self._stop):
                    self._merge(_ble_adv_to_device(adv))
                    if self._stop.is_set():
                        return
        except Exception as e:  # noqa: BLE001
            self.error = "dongle BLE source failed (%s)" % e

    def _merge(self, dv):
        now = time.time()
        addr = dv["address"]
        if not addr:
            return
        with self._lock:
            st = self._raw.get(addr)
            if st is None:
                st = {"hist": [], "ema": None, "first": now}
                self._raw[addr] = st
                self._new.append(addr)
            raw = dv["rssi_raw"]
            if raw is not None:                          # same median+EMA as Scanner
                st["hist"].append(raw)
                if len(st["hist"]) > MEDIAN_N:
                    st["hist"] = st["hist"][-MEDIAN_N:]
                med = sorted(st["hist"])[len(st["hist"]) // 2]
                st["ema"] = med if st["ema"] is None else \
                    EMA_ALPHA * med + (1 - EMA_ALPHA) * st["ema"]
            dv["rssi"] = st["ema"]
            dv["first_seen"] = st["first"]
            dv["last_seen"] = now
            dv["dist"] = dist_m(dv["rssi"], dv["txpower"])
            dv["angle"] = hashed_angle(addr)
            self._devices[addr] = dv
            for a in list(self._devices):                # forget what wandered off
                if now - self._devices[a]["last_seen"] > STALE:
                    del self._devices[a]
                    self._raw.pop(a, None)

    def stop(self):
        self._stop.set()
        t = self._thread
        self._thread = None
        if t is not None:
            t.join(timeout=1.0)
        self.running = False

    def snapshot(self):
        with self._lock:
            return [dict(v) for v in self._devices.values()]

    def get(self, addr):
        with self._lock:
            d = self._devices.get(addr)
            return dict(d) if d else None

    def take_new(self):
        with self._lock:
            n = self._new
            self._new = []
            return n


def dongle_ble_available():
    """True if the nRF52840 dongle is plugged in AND flashed to BLE (Sniffle)."""
    if _dongle is None:
        return False
    try:
        return bool(_dongle.present()) and _dongle.mode() == "ble"
    except Exception:  # noqa: BLE001
        return False


def make_scanner():
    """The source btradar should use: the USB dongle's BLE capture when it is
    present + flashed 'ble' (the extra source), otherwise the BlueZ Scanner (the
    default, unchanged)."""
    if dongle_ble_available():
        return DongleScanner()
    return Scanner()


# Self-test: `python3 btscan.py` prints a snapshot and exits.
if __name__ == "__main__":
    sc = Scanner()
    sc.start()
    time.sleep(0.2 if sc.fake else 2.0)
    print("fake=%s error=%s" % (sc.fake, sc.error))
    for d in sorted(sc.snapshot(), key=lambda x: (x["dist"] is None, x["dist"] or 0)):
        print("  %-17s rssi=%-5s dist=%-6s %s" % (
            d["address"], d["rssi"],
            "%.1fm" % d["dist"] if d["dist"] is not None else "-",
            d.get("name") or vendor_of(d) or ""))
    sc.stop()
