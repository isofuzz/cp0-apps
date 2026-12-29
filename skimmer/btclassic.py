#!/usr/bin/env python3
"""btclassic.py: passive BR/EDR (Classic) + BLE discovery over BlueZ D-Bus.

skimmer's own extension of the SDK seam apps/sdk/python/blescan.py (the SDK is
not edited). blescan is LE-only: it calls SetDiscoveryFilter({"Transport":
"le"}) and never reads Class. Skimmers are mostly Classic SPP modules (HC-05,
RN-42), so this subclass:

  * sets the discovery filter to Transport "auto" (BlueZ interleaves BR/EDR
    inquiry and LE scanning; on a single-radio controller like the CM0's that
    is the standard "interleaved discovery") and DuplicateData True so RSSI
    keeps updating as you walk toward the pump
  * also reads org.bluez.Device1 "Class" (24-bit Class of Device, present for
    BR/EDR devices) and "Icon", and labels each device bredr / le

Everything else (adapter power, not-discoverable/not-pairable, polling
GetManagedObjects, stale pruning, stop() restoring Powered) is blescan's.
Still listen-only: no Connect, no Pair, no RemoveDevice, nothing sent beyond
the inquiry/scan requests discovery itself makes. Classic names arrive via the
remote-name request BlueZ issues during discovery (main.conf NameResolving,
default on), so a name may show up a few seconds after the address.
"""
import blescan


class ClassicScanner(blescan.Scanner):
    TRANSPORT = "auto"     # "bredr" = Classic only, "le" = what blescan does

    def _connect(self):
        if not super()._connect():
            return False
        dbus = self._dbus
        filt = {"Transport": dbus.String(self.TRANSPORT),
                "DuplicateData": dbus.Boolean(True)}
        try:
            # BlueZ re-applies a changed filter to a running discovery session
            self._adapter.SetDiscoveryFilter(filt)
            return True
        except Exception:  # noqa: BLE001 - fall back to stop / set / start
            pass
        try:
            self._adapter.StopDiscovery()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._adapter.SetDiscoveryFilter(filt)
        except Exception as e:  # noqa: BLE001
            self.error = "classic filter refused (%s); LE only" % e
        try:
            self._adapter.StartDiscovery()
        except Exception as e:  # noqa: BLE001
            if "InProgress" not in self._dbus_name(e):
                self.error = "StartDiscovery failed (%s)" % e
                return False
        return True

    @staticmethod
    def _parse(d):
        out = blescan.Scanner._parse(d)
        cls = d.get("Class")
        out["cls"] = int(cls) if cls is not None else None
        icon = d.get("Icon")
        out["icon"] = str(icon) if icon is not None else None
        if out["cls"] is not None:
            out["transport"] = "bredr"
        elif out["addr_type"] == "random" or out["mfg"] or out["service_data"]:
            out["transport"] = "le"
        else:
            out["transport"] = "?"
        return out


if __name__ == "__main__":
    import time
    sc = ClassicScanner()
    ok = sc.start()
    print("started=%s error=%s" % (ok, sc.error))
    if ok:
        time.sleep(12.0)       # one full BR/EDR inquiry is ~10 s
        for d in sc.snapshot():
            print("  %-17s %-5s cls=%s rssi=%s %s" % (
                d["address"], d["transport"],
                "0x%06X" % d["cls"] if d["cls"] is not None else "-",
                d["rssi"], d.get("name") or ""))
        sc.stop()
