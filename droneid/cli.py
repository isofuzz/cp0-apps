#!/usr/bin/env python3
"""droneid headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/droneid/droneid.py. Prints one JSON object per
run and exits non-zero on failure.

    cp0-droneid state      # mode (real|sample), dbus availability
    cp0-droneid list       # drones heard (sample, or one real window)
    cp0-droneid selftest   # assertions on the OpenDroneID parser, no radio

CP0_HEADLESS=1 is forced. Without CP0_REAL=1 a sample drone stands in. droneid
only listens; it never transmits, connects, or commands anything. Wi-Fi Remote
ID is not wired up (BLE path only) -- a documented limitation.
"""
import json
import os
import sys
import time

os.environ["CP0_HEADLESS"] = "1"

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import droneid as D  # noqa: E402


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    # the parser round-trips the sample service data
    sd = D._sample_service_data()
    r = D.parse_odid(sd)
    ck("parse: sample decodes", r is not None)
    ck("parse: UA type is Multirotor", r.get("ua_type") == "Multirotor")
    ck("parse: id read", r.get("id") == "1581F4A7B9C2D3E4F5A6")
    ck("parse: operator id read", r.get("operator_id") == "FA3DTA9KV7XM234")
    ck("parse: latitude", abs(r.get("lat", 0) - 37.7749) < 1e-6)
    ck("parse: longitude", abs(r.get("lon", 0) + 122.4194) < 1e-6)
    ck("parse: altitude ~100m", abs(r.get("alt", 0) - 100.0) < 0.6)
    ck("parse: speed 10 m/s", abs(r.get("speed", 0) - 10.0) < 0.3)
    ck("parse: heading 90", r.get("heading") == 90)
    # System message (type 4): operator position, area, EU classification
    ck("system: operator lat/lon", abs(r.get("op_lat", 0) - 37.7739) < 1e-6
       and abs(r.get("op_lon", 0) + 122.4184) < 1e-6)
    ck("system: take-off point", r.get("op_loc_type") == "take-off point")
    ck("system: area 1 aircraft, 500 m, 0-120 m", (r.get("area_count"), r.get("area_radius"),
       r.get("area_floor"), r.get("area_ceiling")) == (1, 500, 0.0, 120.0))
    ck("system: eu open C1", r.get("eu_class") == "open · class C1")
    ck("system: timestamp from 2019 epoch", r.get("sys_time") == 1546300800 + 250000000)
    ck("raw: every message kept as hex",
       set(r.get("msgs", {})) == {"basic id", "location", "system", "operator id"}
       and len(r["msgs"]["system"].split()) == 25)

    # app code + counter is stripped
    ck("parse: handles app-code prefix", sd[0] == D.ODID_APP_CODE)
    # a lone Basic ID message (no pack) still parses
    basic = bytearray(24)
    basic[0] = (1 << 4) | 1
    basic[1:5] = b"ABCD"
    one = D._mk_message(0, basic)
    ck("parse: single message (no pack)", D.parse_odid(one).get("id") == "ABCD")
    ck("parse: UA type Aeroplane from lone msg", D.parse_odid(one)["ua_type"] == "Aeroplane")

    # non-ODID data is rejected
    ck("parse: random bytes -> None", D.parse_odid(b"\x11\x22\x33") is None)
    ck("parse: empty -> None", D.parse_odid(b"") is None)

    # device filtering: the drone is found, the phone is not
    devs = D.sample_devices()
    drones = [D.drone_from_device(d) for d in devs]
    ck("device: drone found, phone ignored",
       drones[0] is not None and drones[1] is None)
    ck("device: drone carries its address + rssi",
       drones[0]["address"] == "D1:0E:CA:FE:00:01" and drones[0]["rssi"] == -58)

    # manufacturer-data path (CID 0xFFFA) also works
    mfg_dev = {"address": "AA:BB:CC:DD:EE:FF", "mfg": {D.ODID_CID: sd},
               "service_data": {}}
    ck("device: ODID via manufacturer data", D.drone_from_device(mfg_dev) is not None)

    ck("headless: mode is sample", D.mode() == "sample")
    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "state":
            d = {"ok": True, "mode": D.mode(), "dbus": __import__("blescan").available(),
                 "wifi_remoteid": "not implemented (BLE only)"}
        elif cmd == "list":
            if D.mode() == "sample":
                drones = [x for x in (D.drone_from_device(dv) for dv in D.sample_devices()) if x]
                d = {"ok": True, "mode": "sample", "count": len(drones), "drones": drones}
            else:
                w = D.Watcher()
                w.start()
                time.sleep(3.0)
                s = w.status()
                w.stop()
                d = {"ok": not s["err"], "mode": "real", "count": s["count"],
                     "drones": s["drones"], "error": s["err"]}
        elif cmd == "selftest":
            d = _selftest()
        else:
            d = {"ok": False, "error": "usage: cli.py state|list|selftest"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
