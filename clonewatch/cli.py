#!/usr/bin/env python3
"""apwatch headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/apwatch/apwatch.py. Prints one JSON object per
run and exits non-zero on failure.

    cp0-clonewatch state      # mode (real|sample), iface, baseline size
    cp0-clonewatch check      # one passive scan, compared with the baseline
    cp0-clonewatch selftest   # assertions on parsing and detection, scans nothing

CP0_HEADLESS=1 is forced. Without CP0_REAL=1 the sample scan is used and no tool
runs. With it, `check` does one normal `iw` scan on your own adapter. apwatch
only listens; it never transmits anything beyond the scan itself.
"""
import json
import os
import sys
import tempfile

os.environ["CP0_HEADLESS"] = "1"

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import apwatch as A  # noqa: E402
import copy  # noqa: E402


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    aps = A.parse_iw(A.SAMPLE_IW)
    ck("parse: 5 aps", len(aps) == 5)
    ck("parse: bssid lowercased, no '(on' glue", aps[0]["bssid"] == "a4:2b:b0:11:22:33")
    ck("parse: channel from freq", aps[0]["channel"] == 36 and aps[1]["channel"] == 6)
    ck("parse: rsn is secure", aps[0]["secure"] and aps[4]["secure"])
    ck("parse: no rsn, no privacy is open", not aps[2]["secure"])
    ck("parse: signal float", aps[2]["signal"] == -34.0)
    ck("channel: 5 ghz and 2.4", A.freq_to_channel(5180) == 36 and A.freq_to_channel(2412) == 1)

    base = copy.deepcopy(A.SAMPLE_BASE)
    lvl, rows = A.analyze(base, aps)
    flagged = [r for r in rows if r["flag"]]
    ck("sample: ALERT", lvl == "ALERT")
    ck("sample: exactly one flagged", len(flagged) == 1)
    f = flagged[0]
    ck("sample: open clone of HomeNet", f["flag"] == "OPEN-CLONE" and f["ssid"] == "HomeNet")
    ck("sample: names suspect and trusted", f["bssid"] == "02:9a:3c:5e:71:08"
       and f["trusted"].startswith("a4:2b:b0:11:22:3"))
    ck("sample: clean networks unflagged",
       all(not r["flag"] for r in rows if r["ssid"] != "HomeNet" or r["secure"]))

    # a quiet twin: secured, new BSSID, quiet -> SUSPECT, not ALERT
    quiet = [dict(a) for a in aps if a["bssid"] != "02:9a:3c:5e:71:08"]
    quiet.append({"bssid": "02:11:22:33:44:55", "ssid": "HomeNet", "signal": -85.0,
                  "freq": 2437, "channel": 6, "secure": True})
    lvl, rows = A.analyze(base, quiet)
    ck("quiet secured twin: SUSPECT/TWIN", lvl == "SUSPECT"
       and [r["flag"] for r in rows if r["flag"]] == ["TWIN"])
    # trusted gone -> IMPOSTOR
    gone = [a for a in quiet if a["bssid"] not in base["HomeNet"]["bssids"]]
    lvl, rows = A.analyze(base, gone)
    ck("trusted gone: IMPOSTOR", [r["flag"] for r in rows if r["flag"]] == ["IMPOSTOR"])
    # open clone far away -> SUSPECT only
    weak = [dict(a) for a in aps]
    for a in weak:
        if a["bssid"] == "02:9a:3c:5e:71:08":
            a["signal"] = -90.0
    ck("weak open clone: SUSPECT", A.analyze(base, weak)[0] == "SUSPECT")
    # nothing known -> clear; learning adds SSIDs
    ck("empty baseline: CLEAR", A.analyze({}, aps)[0] == "CLEAR")
    fresh = {}
    ck("learn: adds new ssids", set(A.learn(fresh, aps)) == {"HomeNet", "Neighbor-2G", "CornerCafe"})
    ck("learn: known ssid new bssid is not learned",
       len(fresh["HomeNet"]["bssids"]) == 1)
    A.trust(base, "HomeNet", "02:9a:3c:5e:71:08", True, 6)
    ck("trust: clears the flag", A.analyze(base, aps)[0] == "CLEAR")

    # persistence round trip in a temp dir
    p = os.path.join(tempfile.mkdtemp(), "b.json")
    ck("baseline: save+load", A.save_baseline(fresh, p) and A.load_baseline(p) == fresh)
    ck("baseline: missing file is empty", A.load_baseline(p + ".nope") == {})

    ck("headless: mode is sample", A.mode() == "sample")

    # a failed save is reported and the previous baseline is kept
    wt = A.Watcher()
    wt.fake = False
    real_save = A.save_baseline
    A.save_baseline = lambda base, path=None: False
    try:
        before = json.dumps(wt.base, sort_keys=True)
        row = {"ssid": "x-test", "bssid": "02:00:00:00:00:01", "secure": True, "channel": 6}
        ck("trust: failed save returns False, baseline unchanged",
           wt.trust(row) is False and json.dumps(wt.base, sort_keys=True) == before
           and wt.status()["save_err"])
    finally:
        A.save_baseline = real_save
    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "state":
            d = {"ok": True, "mode": A.mode(), "iface_setting": A.setting_iface(),
                 "iface": None if A.mode() == "sample" else A.find_iface(),
                 "baseline_ssids": len(A.load_baseline()) if A.mode() == "real" else
                 len(A.SAMPLE_BASE), "data_dir": A.data_dir()}
        elif cmd == "check":
            if A.mode() == "sample":
                base, aps, err = A.SAMPLE_BASE, A.sample_scan(), ""
            else:
                iface = A.find_iface()
                raw = []
                aps, err = (A._run_scan(iface, raw) if iface
                            else ([], "no wi-fi adapter (set APWATCH_IFACE)"))
                base = A.load_baseline()
            lvl, rows = A.analyze(base, aps)
            d = {"ok": not err, "mode": A.mode(), "level": lvl, "error": err,
                 "flagged": [r for r in rows if r["flag"]], "count": len(rows)}
        elif cmd == "selftest":
            d = _selftest()
        else:
            d = {"ok": False, "error": "usage: cli.py state|check|selftest"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
