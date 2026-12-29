#!/usr/bin/env python3
"""blescan.py: a passive BLE advertisement scanner over BlueZ D-Bus (shared SDK).

Listen-only. It turns discovery on, polls the object tree BlueZ maintains, and
reads the advert properties BlueZ has already collected -- Address, AddressType,
RSSI, Name, ManufacturerData, ServiceData, UUIDs. It never connects, pairs,
reads a characteristic, or transmits anything.

This is a lean sibling of apps/btradar/btscan.py, kept in the SDK so more than
one app can share it. The differences: it also reads ServiceData (needed to see
OpenDroneID RemoteID, which rides in Service Data for UUID 0xFFFA), and it keeps
per-address first_seen / last_seen / a poll counter so a caller can measure how
busy the air is (advert-flood detection) as well as what is out there.

dbus is imported lazily. Where python3-dbus or BlueZ is missing -- a laptop, the
headless preview -- start() fails softly, records the reason in .error, and
snapshot() returns []. There is NO fake sample here on purpose: each app owns its
own FAKE gate and sample data, so this module stays a thin, honest radio seam.

    sc = blescan.Scanner(); sc.start()
    ... sc.snapshot() -> [ {address, addr_type, rssi, name, mfg, service_data,
                            uuids, first_seen, last_seen, polls} ]
    sc.stop()
"""
import os
import threading
import time

ADAPTER_PATH = os.environ.get("CP0_BT_ADAPTER", "/org/bluez/hci0")
POLL = 0.6          # seconds between GetManagedObjects() polls
STALE = 15.0        # drop a device not heard for this long (seconds)


def available():
    """True if python3-dbus imports. Does not prove a BlueZ adapter exists; a
    real start() still reports that in .error."""
    try:
        import dbus  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


class Scanner:
    """Background BlueZ discovery poller. start() once, read snapshot() as often
    as you like, stop() on the way out (restores the adapter power state)."""

    def __init__(self):
        self.error = None
        self.running = False
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._devices = {}          # address -> device dict
        self._dbus = None
        self._adapter = None
        self._props = None
        self._mgr = None
        self._prev_powered = None

    # ---- lifecycle
    def start(self):
        """Connect to BlueZ and start discovery on a background thread. Returns
        True on success; on failure sets .error and returns False (snapshot()
        then stays empty)."""
        if self._thread is not None:
            return self.running
        if not self._connect():
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self.running = True
        return True

    def _connect(self):
        try:
            import dbus
        except Exception as e:  # noqa: BLE001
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
        except Exception as e:  # noqa: BLE001
            self.error = "no BlueZ adapter at %s (%s)" % (ADAPTER_PATH, e)
            return False
        try:
            self._prev_powered = bool(self._props.Get("org.bluez.Adapter1", "Powered"))
            if not self._prev_powered:
                self._props.Set("org.bluez.Adapter1", "Powered", dbus.Boolean(True))
            self._props.Set("org.bluez.Adapter1", "Discoverable", dbus.Boolean(False))
            self._props.Set("org.bluez.Adapter1", "Pairable", dbus.Boolean(False))
        except Exception as e:  # noqa: BLE001
            self.error = "adapter setup failed (%s)" % e
            return False
        try:
            self._adapter.SetDiscoveryFilter({"Transport": dbus.String("le")})
        except Exception:  # noqa: BLE001 - filter is best-effort
            pass
        try:
            self._adapter.StartDiscovery()
        except Exception as e:  # noqa: BLE001
            if "InProgress" not in self._dbus_name(e):
                self.error = "StartDiscovery failed (%s)" % e
                return False
        return True

    @staticmethod
    def _dbus_name(e):
        getn = getattr(e, "get_dbus_name", None)
        try:
            return getn() if getn else str(e)
        except Exception:  # noqa: BLE001
            return str(e)

    def _run(self):
        while not self._stop.is_set():
            try:
                objs = self._mgr.GetManagedObjects()
            except Exception as e:  # noqa: BLE001
                self.error = "poll failed (%s)" % e
                self._stop.wait(POLL)
                continue
            self.error = None
            found = []
            for _path, ifaces in objs.items():
                dev = ifaces.get("org.bluez.Device1")
                if dev is not None:
                    p = self._parse(dev)
                    if p["address"]:
                        found.append(p)
            self._merge(found)
            self._stop.wait(POLL)

    def stop(self):
        self._stop.set()
        t = self._thread
        self._thread = None
        if t is not None:
            t.join(timeout=1.0)
        self.running = False
        if self._adapter is None:
            return
        try:
            self._adapter.StopDiscovery()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._prev_powered is False:
                self._props.Set("org.bluez.Adapter1", "Powered", self._dbus.Boolean(False))
        except Exception:  # noqa: BLE001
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
                except Exception:  # noqa: BLE001
                    pass
        svc = {}
        sd = d.get("ServiceData")
        if sd:
            for uuid, val in sd.items():
                try:
                    svc[str(uuid).lower()] = bytes(bytearray(val))
                except Exception:  # noqa: BLE001
                    pass
        return {
            "address": gs("Address") or "",
            "addr_type": gs("AddressType") or "",
            "rssi": gi("RSSI"),
            "name": gs("Name") or gs("Alias"),
            "mfg": mfg,
            "service_data": svc,
            "uuids": [str(u).lower() for u in (d.get("UUIDs") or [])],
        }

    def _merge(self, found):
        now = time.time()
        with self._lock:
            for dv in found:
                addr = dv["address"]
                old = self._devices.get(addr)
                if old is None:
                    dv["first_seen"] = now
                    dv["polls"] = 1
                else:
                    dv["first_seen"] = old["first_seen"]
                    dv["polls"] = old["polls"] + 1
                dv["last_seen"] = now
                self._devices[addr] = dv
            for addr in list(self._devices):
                if now - self._devices[addr]["last_seen"] > STALE:
                    del self._devices[addr]

    # ---- read side (thread-safe)
    def snapshot(self):
        with self._lock:
            return [dict(v) for v in self._devices.values()]


if __name__ == "__main__":
    sc = Scanner()
    ok = sc.start()
    print("started=%s error=%s" % (ok, sc.error))
    if ok:
        time.sleep(2.0)
        for d in sc.snapshot():
            print("  %-17s %-7s rssi=%s %s" % (d["address"], d["addr_type"],
                  d["rssi"], d.get("name") or ""))
        sc.stop()
