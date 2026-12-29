#!/usr/bin/env python3
"""blewatch headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/blewatch/blewatch.py. Prints one JSON object
per run and exits non-zero on failure.

    cp0-floodwatch state      # mode (real|sample), window, threshold
    cp0-floodwatch check      # judge one sample/real window (flood stats only;
                            # ALERT in a room full of phones = busy, not an attack)
    cp0-floodwatch list [--secs N]   # ~12 s: nearby BLE devices, nearest first (top
                            # 10): "rssi name/vendor addr (random|public)"
    cp0-floodwatch selftest   # assertions on the flood logic, scans nothing

CP0_HEADLESS=1 is forced. Without CP0_REAL=1 a sample flood is used and no radio
runs. blewatch only listens; it never connects, pairs, or transmits.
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

import blewatch as B  # noqa: E402


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    now = time.time()

    # a quiet window: a couple of public devices, no flood
    quiet = [{"ts": now, "addr": "AA:BB:CC:00:00:01", "type": "public",
              "rssi": -60, "name": "Pixel"},
             {"ts": now, "addr": "AA:BB:CC:00:00:02", "type": "public",
              "rssi": -70, "name": "Buds"}]
    lvl, st = B.analyze(quiet, present=2, min_flood=20)
    ck("quiet: CLEAR", lvl == "CLEAR")
    ck("quiet: counts right", st["new_total"] == 2 and st["new_random"] == 0)

    # a flood of random addresses -> ALERT
    flood = [dict(e, ts=now) for e in B.sample_flood(n_random=24, n_public=3)]
    lvl, st = B.analyze(flood, present=30, min_flood=20)
    ck("flood: ALERT", lvl == "ALERT")
    ck("flood: 24 new random", st["new_random"] == 24)
    ck("flood: public not counted as random", st["new_random"] < st["new_total"])

    # right at the threshold is ALERT; just under is SUSPECT
    rnd = [{"ts": now, "addr": "%02X:00:00:00:00:%02x" % (i, i), "type": "random",
            "rssi": -60, "name": None} for i in range(20)]
    ck("threshold: 20 random is ALERT at min 20", B.analyze(rnd, 20, 20)[0] == "ALERT")
    ck("threshold: 19 random is SUSPECT at min 20",
       B.analyze(rnd[:19], 19, 20)[0] == "SUSPECT")
    ck("threshold: a handful is CLEAR", B.analyze(rnd[:4], 4, 20)[0] == "CLEAR")

    # suspect can also trip on sheer volume even if public
    pub = [{"ts": now, "addr": "AA:00:00:00:00:%02x" % i, "type": "public",
            "rssi": -60, "name": None} for i in range(22)]
    ck("volume: 22 new (public) is at least SUSPECT",
       B.analyze(pub, 22, 20)[0] in ("SUSPECT", "ALERT"))

    ck("empty window: CLEAR", B.analyze([], 0, 20)[0] == "CLEAR")

    # rssi floor: a distant spam burst can be filtered below the alarm
    near = [{"ts": now, "addr": "AA:00:00:00:01:%02x" % i, "type": "random",
             "rssi": -50, "name": None} for i in range(12)]
    far = [{"ts": now, "addr": "BB:00:00:00:02:%02x" % i, "type": "random",
            "rssi": -95, "name": None} for i in range(20)]
    mixed = near + far
    ck("rssi floor off: the whole burst is ALERT", B.analyze(mixed, 32, 20)[0] == "ALERT")
    ck("rssi floor -60: distant half is dropped, no longer ALERT",
       B.analyze(mixed, 32, 20, rssi_floor=-60)[0] != "ALERT")
    ck("rssi floor -60: keeps the near devices",
       B.analyze(mixed, 32, 20, rssi_floor=-60)[1]["new_random"] == 12)
    ck("rssi floor: unknown-rssi adverts are always kept",
       B.analyze([{"ts": now, "addr": "CC:00:00:00:00:01", "type": "random",
                   "rssi": None, "name": None}], 1, 20, rssi_floor=-50)[1]["new_random"] == 1)

    ck("headless: mode is sample", B.mode() == "sample")
    ck("setting: min is a sane int", isinstance(B.setting_min(), int) and B.setting_min() >= 4)
    ck("setting: rssi floor is in [-100, 0]",
       isinstance(B.setting_rssi(), int) and -100 <= B.setting_rssi() <= 0)

    # a device that stays present is "new" once, not every few windows
    class _Snap:
        error = ""

        def snapshot(self):
            return [{"address": "11:22:33:44:55:66", "addr_type": "random",
                     "rssi": -50, "last_seen": self.t}]
    wt = B.Watcher()
    wt.fake, wt.scanner = False, _Snap()
    news = 0
    for i in range(int(B.WINDOW * 4 / B.POLL) + 2):
        t = 1000.0 + i * B.POLL
        wt.scanner.t = t
        fresh, _ = wt._observe(t)
        news += len(fresh)
        wt._first = {a: ts for a, ts in wt._first.items() if t - ts <= B.WINDOW * 3}
    ck("continuously present device counted new once", news == 1)
    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


def _company(dev):
    """'Apple' from the advert's manufacturer id, via btradar's table if present."""
    mfg = dev.get("mfg") or {}
    if not mfg:
        return ""
    try:
        sys.path.insert(0, os.path.normpath(os.path.join(_HERE, "..", "nearby")))
        import btscan
        return btscan.company_name(sorted(mfg)[0])
    except Exception:  # noqa: BLE001
        return ""


def _list(secs):
    """Listen `secs` seconds (passive) and return the nearest devices, one short
    line each. Sample mode returns a canned room."""
    if B.mode() == "sample":
        devs = [{"address": "4C:11:22:33:44:%02X" % i, "addr_type": "random" if i % 3 else "public",
                 "rssi": -40 - 6 * i, "name": ["Pixel 9", None, "JBL Flip 6", None, "Tile"][i % 5],
                 "mfg": {0x004C: b""} if i % 5 in (1, 3) else {}} for i in range(14)]
    else:
        import blescan
        sc = blescan.Scanner()
        if not sc.start():
            return {"ok": False, "error": "bluetooth scan failed: %s" % sc.error}
        try:
            time.sleep(max(3, min(secs, 60)))
            devs = sc.snapshot()
        finally:
            sc.stop()
    devs.sort(key=lambda x: -(x.get("rssi") if x.get("rssi") is not None else -999))
    for x in devs:   # BlueZ's Alias falls back to the address: that's no name
        n = x.get("name") or ""
        if n.replace("-", ":").upper() == (x.get("address") or "").upper():
            x["name"] = None
    rows = []
    for x in devs[:10]:
        who = x.get("name") or _company(x) or "unnamed"
        if x.get("name") and _company(x):
            who += " (%s)" % _company(x)
        rows.append("%s dBm %s %s (%s)" % (x.get("rssi"), who, x.get("address"),
                                         x.get("addr_type") or "?"))
    rnd = sum(1 for x in devs if x.get("addr_type") == "random")
    return {"ok": True, "mode": B.mode(),
            "summary": "%d BLE devices heard in %d s (%d with random addresses, i.e. phones,"
                       " watches, earbuds)" % (len(devs), secs, rnd),
            "nearest": rows}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "state":
            d = {"ok": True, "mode": B.mode(), "window_s": B.WINDOW,
                 "min_flood": B.setting_min(), "rssi_floor": B.setting_rssi(),
                 "dbus": __import__("blescan").available()}
        elif cmd == "check":
            mn = B.setting_min()
            now = time.time()
            if B.mode() == "sample":
                ev = [dict(e, ts=now) for e in B.sample_flood()]
                lvl, st = B.analyze(ev, present=30, min_flood=mn)
                d = {"ok": True, "mode": "sample", "level": lvl, "stats": st}
            else:
                w = B.Watcher()
                w.start()
                time.sleep(B.WINDOW)
                s = w.status()
                w.stop()
                d = {"ok": not s["err"], "mode": "real", "level": s["level"],
                     "stats": s["stats"], "error": s["err"]}
        elif cmd == "list":
            d = _list(int(sys.argv[sys.argv.index("--secs") + 1]) if "--secs" in sys.argv else 12)
        elif cmd == "selftest":
            d = _selftest()
        else:
            d = {"ok": False, "error": "usage: cli.py state|check|list [--secs N]|selftest"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d, ensure_ascii=False))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
