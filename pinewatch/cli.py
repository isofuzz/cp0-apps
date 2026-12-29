#!/usr/bin/env python3
"""pineap headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/pineap/pineap.py. Prints one JSON object per
run and exits non-zero on failure.

    cp0-pinewatch state      # mode (real|sample), iface, ALERT threshold
    cp0-pinewatch check      # one passive scan, clustered and judged
    cp0-pinewatch selftest   # assertions on clustering and detection, scans nothing

CP0_HEADLESS=1 is forced. Without CP0_REAL=1 the sample scan is used and no tool
runs. With it, `check` does one normal nmcli scan on your own adapter. pineap
only listens; it never transmits anything beyond the scan itself.
"""
import json
import os
import sys

os.environ["CP0_HEADLESS"] = "1"

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import pineap as P  # noqa: E402


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    aps = P.sample_scan()
    ck("parse: 11 aps", len(aps) == 11)
    ck("parse: bssid lowercased", aps[0]["bssid"] == "de:ad:be:ef:00:01")
    ck("parse: open pineapple line", aps[0]["secure"] is False)
    ck("parse: secured home line", aps[6]["secure"] is True)

    ck("radio_key: drops last octet, keeps channel",
       P.radio_key(aps[0]) == ("de:ad:be:ef:00", 6))
    ck("radio_key: pineapple crowd is one radio",
       len({P.radio_key(a) for a in aps[:6]}) == 1)

    ck("family: HomeNet set is a family",
       P._family(["HomeNet", "HomeNet-Guest", "HomeNet-5G"]) is True)
    ck("family: unrelated crowd is not a family",
       P._family(["attwifi", "xfinitywifi", "Starbucks"]) is False)
    ck("family: a single name is never a crowd", P._family(["attwifi"]) is True)
    ck("family: one odd name breaks the family",
       P._family(["HomeNet", "HomeNet-5G", "attwifi"]) is False)

    lvl, radios = P.analyze(aps, min_ssids=5)
    ck("sample: ALERT", lvl == "ALERT")
    karma = [r for r in radios if r["flag"] == "KARMA"]
    ck("sample: exactly one KARMA radio", len(karma) == 1)
    k = karma[0]
    ck("sample: karma radio is the pineapple",
       k["prefix"] == "de:ad:be:ef:00" and k["count"] == 6 and k["open"] == 6)
    ck("sample: karma sorts first", radios[0]["flag"] == "KARMA")
    ck("sample: home router is NOT flagged",
       all(r["flag"] == "" for r in radios if r["prefix"] == "a4:2b:b0:11:22"))
    ck("sample: single-name neighbours unflagged",
       all(r["flag"] == "" for r in radios if r["count"] == 1))

    # threshold respected: at min 7 the 6-name pineapple drops to an ODD suspect
    lvl7, radios7 = P.analyze(aps, min_ssids=7)
    k7 = [r for r in radios7 if r["prefix"] == "de:ad:be:ef:00"][0]
    ck("threshold: min 7 downgrades 6 names to SUSPECT/ODD",
       lvl7 == "SUSPECT" and k7["flag"] == "ODD")

    # a big but RELATED multi-SSID radio stays SUSPECT/MULTI, never ALERT
    fam_aps = [{"bssid": "aa:bb:cc:dd:ee:%02x" % i, "ssid": "Corp-%d" % i,
                "signal": -50.0, "freq": 2437, "channel": 6, "secure": True}
               for i in range(6)]
    lvlf, radiosf = P.analyze(fam_aps, min_ssids=5)
    ck("related crowd: MULTI not KARMA, SUSPECT not ALERT",
       lvlf == "SUSPECT" and radiosf[0]["flag"] == "MULTI")

    ck("empty scan: CLEAR", P.analyze([], 5)[0] == "CLEAR")
    ck("headless: mode is sample", P.mode() == "sample")

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "state":
            d = {"ok": True, "mode": P.mode(), "iface_setting": P.setting_iface(),
                 "iface": None if P.mode() == "sample" else P.find_iface(),
                 "min_ssids": P.setting_min()}
        elif cmd == "check":
            mn = P.setting_min()
            if P.mode() == "sample":
                aps, err = P.sample_scan(), ""
            else:
                iface = P.find_iface()
                aps, err, _ = (wifi_scan(iface) if iface
                               else ([], "no wi-fi adapter (set PINEAP_IFACE)", []))
            lvl, radios = P.analyze(aps, mn)
            d = {"ok": not err, "mode": P.mode(), "level": lvl, "error": err,
                 "min_ssids": mn, "radios": radios,
                 "flagged": [r for r in radios if r["flag"]]}
        elif cmd == "selftest":
            d = _selftest()
        else:
            d = {"ok": False, "error": "usage: cli.py state|check|selftest"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


def wifi_scan(iface):
    import wifiscan
    return wifiscan.run_scan(iface)


if __name__ == "__main__":
    main()
