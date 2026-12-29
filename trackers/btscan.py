#!/usr/bin/env python3
"""btscan.py: a passive Bluetooth/BLE scanner over the BlueZ D-Bus API.

(trackers' own copy of the btradar scanner. Changes: no built-in fake devices,
since trackers.py owns the sample data, and each device carries a "heard" flag
so a device BlueZ remembers but no longer hears does not look present.)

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
say) the import fails, the reason goes in .error, and .fake is set
so the screens still preview (trackers.py supplies the sample). The gate matches the
other radio apps (apps/chat/gps.py, apps/nfc/st25r.py): headless without
CP0_REAL, or CP0_FAKE=1.

Nothing here draws. main.py polls .snapshot() every frame.

    sc = btscan.Scanner(); sc.start()
    ... sc.snapshot() -> [ {address, rssi, name, dist, angle, mfg, service_data, uuids, ...} ]
    sc.stop()
"""
import math
import os
import threading
import time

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


# ---------------------------------------------------------------- scanner
class Scanner:
    """Background BlueZ discovery poller. Start it once; read .snapshot() every
    frame; .stop() on the way out (restores the adapter and stops discovery)."""

    def __init__(self):
        self.error = None
        self.fake = FAKE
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
            self.running = True
            return
        if not self._connect():                 # sets self.error
            self.fake = True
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
        svc = {}
        sd = d.get("ServiceData")
        if sd:
            for uuid, val in sd.items():
                try:
                    svc[str(uuid).lower()] = bytes(bytearray(val))
                except Exception:                # noqa: BLE001
                    pass
        return {
            "address": gs("Address") or "",
            "rssi_raw": gi("RSSI"),
            "service_data": svc,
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
                heard = raw is not None          # BlueZ clears RSSI once a device goes quiet
                prev = self._devices.get(addr)
                dv["rssi"] = st["ema"]
                dv["heard"] = heard
                dv["first_seen"] = st["first"]
                dv["last_seen"] = now if (heard or prev is None) else prev["last_seen"]
                dv["dist"] = dist_m(dv["rssi"], dv["txpower"])
                dv["angle"] = hashed_angle(addr)
                self._devices[addr] = dv
            for addr in list(self._devices):     # forget what wandered off
                if now - self._devices[addr]["last_seen"] > STALE:
                    del self._devices[addr]
                    self._raw.pop(addr, None)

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
