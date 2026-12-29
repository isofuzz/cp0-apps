#!/usr/bin/env python3
"""skimmer headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/skimmer/skimmer.py. Prints one JSON object per
run and exits non-zero on failure.

    cli.py state          # mode (real|sample), scan length, near threshold, table sizes
    cli.py scan [SECS]    # one scan (sample data, or the radio with CP0_REAL=1)
    cli.py selftest       # assertions on matching + scoring + the FAKE gate

CP0_HEADLESS=1 is forced. Without CP0_REAL=1 the sample gas-station scan is used
and Bluetooth is never touched. skimmer only listens; it never connects, pairs,
or transmits.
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

import skimmer as S  # noqa: E402


def _dev(addr, name=None, cls=None, rssi=-70, addr_type="public", uuids=None, **kw):
    d = {"address": addr, "name": name, "cls": cls, "rssi": rssi,
         "addr_type": addr_type, "uuids": uuids or []}
    d.update(kw)
    return d


def _lvl(**kw):
    return S.assess(_dev(**kw))["level"]


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    # --- names: case-insensitive, whole-name globs
    ck("name: HC-05", S.match_name("HC-05"))
    ck("name: hc-06 lower case", S.match_name("hc-06"))
    ck("name: Hc-05 mixed case", S.match_name("Hc-05"))
    ck("name: linvor", S.match_name("LINVOR"))
    ck("name: RNBT-81E9", S.match_name("RNBT-81E9"))
    ck("name: HMSoft", S.match_name("hmsoft"))
    ck("name: MLT-BT05", S.match_name("MLT-BT05"))
    ck("name: JDY-31-SPP", S.match_name("JDY-31-SPP"))
    ck("name: whitespace trimmed", S.match_name("  HC-05 "))
    ck("name: HC-050 is not HC-05", not S.match_name("HC-050"))
    ck("name: 'my HC-05 robot' is not a default name", not S.match_name("my HC-05 robot"))
    ck("name: iPhone no match", not S.match_name("iPhone"))
    ck("name: BlueZ address alias counts as no name",
       S.clean_name("98-D3-31-F4-2A-10") is None and not S.match_name("98-D3-31-F4-2A-10"))
    ck("name: None", S.match_name(None) is None)

    # --- OUI prefixes
    ck("oui: 00:06:66 Roving", S.match_oui("00:06:66:81:E9:FB"))
    ck("oui: 98:D3:31 Bolutek", S.match_oui("98:d3:31:aa:bb:cc"))
    ck("oui: dash form", S.match_oui("98-D3-35-00-11-22"))
    ck("oui: 00:21:13 HC squatter", S.match_oui("00:21:13:01:02:03"))
    ck("oui: date-burnt 20:17:01", S.match_oui("20:17:01:09:24:37"))
    ck("oui: date-burnt 20:16:11", S.match_oui("20:16:11:21:06:07"))
    ck("oui: 20:16:B9 Intel is not date-burnt", not S.match_oui("20:16:B9:00:00:01"))
    ck("oui: 20:15:82 Apple is not date-burnt", not S.match_oui("20:15:82:00:00:01"))
    ck("oui: 20:17:13 (month 13) no match", not S.match_oui("20:17:13:00:00:01"))
    ck("oui: random address never matches",
       not S.match_oui("98:D3:31:00:00:01", addr_type="random"))
    ck("oui: Apple no match", not S.match_oui("F0:B3:EC:11:22:33"))

    # --- Class of Device + BLE serial UUID
    ck("cod: 0x1F00 uncategorized", S.match_cod(0x001F00))
    ck("cod: uncategorized with service bits", S.match_cod(0x201F00))
    ck("cod: phone 0x5A020C no", not S.match_cod(0x5A020C))
    ck("cod: headphones 0x240404 no", not S.match_cod(0x240404))
    ck("cod: missing no", not S.match_cod(None))
    ck("uuid: FFE0 serial service", S.match_uuid(["0000FFE0-0000-1000-8000-00805F9B34FB"]))
    ck("uuid: heart rate no", not S.match_uuid(["0000180d-0000-1000-8000-00805f9b34fb"]))

    # --- scoring
    ck("score: name + oui -> ALERT", _lvl(addr="98:D3:31:00:00:01", name="HC-05") == "ALERT")
    ck("score: name + cod -> ALERT",
       _lvl(addr="12:34:56:00:00:01", name="HC-06", cls=0x1F00) == "ALERT")
    ck("score: BLE name + FFE0 -> ALERT",
       _lvl(addr="5D:21:9A:00:00:01", addr_type="random", name="HMSoft",
            uuids=["0000ffe0-0000-1000-8000-00805f9b34fb"]) == "ALERT")
    ck("score: oui + cod, unnamed -> ALERT (Bluetana red)",
       _lvl(addr="20:18:04:00:00:01", cls=0x1F00) == "ALERT")
    ck("score: name only -> SUSPECT", _lvl(addr="12:34:56:00:00:01", name="HC-05") == "SUSPECT")
    ck("score: oui only -> SUSPECT", _lvl(addr="00:06:66:00:00:01") == "SUSPECT")
    ck("score: cod only, far -> CLEAR", _lvl(addr="12:34:56:00:00:01", cls=0x1F00, rssi=-85) == "CLEAR")
    ck("score: cod only, at the pump -> SUSPECT",
       _lvl(addr="12:34:56:00:00:01", cls=0x1F00, rssi=-50) == "SUSPECT")
    near = S.assess(_dev("98:D3:31:00:00:01", name="HC-05", rssi=-45))
    far = S.assess(_dev("98:D3:31:00:00:01", name="HC-05", rssi=-90))
    ck("score: strong rssi raises confidence", near["score"] > far["score"])
    ck("score: near tag only when close", "near" in near["tags"] and "near" not in far["tags"])
    peak = S.assess(_dev("98:D3:31:00:00:01", name="HC-05", rssi=-90, peak=-48))
    ck("score: peak rssi counts (you stood at the pump)", peak["near"])
    ck("score: evidence lines present", len(near["evidence"]) >= 4)

    # --- benign devices stay CLEAR
    ck("benign: phone", _lvl(addr="3C:28:6D:12:9F:40", name="Pixel 8", cls=0x5A020C, rssi=-50) == "CLEAR")
    ck("benign: iPhone", _lvl(addr="F0:B3:EC:11:22:33", name="iPhone", cls=0x7A020C, rssi=-45) == "CLEAR")
    ck("benign: headphones",
       _lvl(addr="AC:80:0A:55:01:9C", name="WH-1000XM4", cls=0x240404, rssi=-55) == "CLEAR")
    ck("benign: AirPods (random addr, Apple mfg)",
       _lvl(addr="6A:0F:3B:D2:11:8C", addr_type="random", name="AirPods Pro",
            rssi=-45, mfg={0x004C: b"\x07"}) == "CLEAR")
    ck("benign: car kit", _lvl(addr="00:1E:AE:40:B2:07", name="My Car", cls=0x200408) == "CLEAR")
    ck("benign: nameless random BLE", _lvl(addr="7B:00:11:22:33:44", addr_type="random", rssi=-40) == "CLEAR")

    # --- ranking + sample
    ranked = S.rank([S.assess(d) for d in S.sample_devices()])
    levels = [d["level"] for d in ranked]
    ck("rank: ALERT before SUSPECT before CLEAR",
       levels == sorted(levels, key=lambda lv: -S.LEVELS.index(lv)))
    ck("sample: has an ALERT and stays mostly CLEAR",
       levels[0] == "ALERT" and levels.count("CLEAR") >= 3)

    # --- FAKE gate: a sample scan must not import or touch D-Bus
    class _Tripwire:
        hit = False

        def __getattr__(self, name):
            _Tripwire.hit = True
            raise RuntimeError("dbus touched in FAKE mode")

    saved = {k: sys.modules.get(k) for k in ("dbus", "btclassic")}
    sys.modules["dbus"] = _Tripwire()
    sys.modules.pop("btclassic", None)
    try:
        ck("headless: mode is sample", S.mode() == "sample")
        sess = S.Session(seconds=5)
        sess.start()
        time.sleep(1.3)
        st = sess.status()
        sess.stop()
        ck("fake: session hears sample devices", st["heard"] >= 2 and not st["err"])
        ck("fake: no scanner created", sess.scanner is None)
        ck("fake: D-Bus never touched", not _Tripwire.hit)
        ck("fake: btclassic never imported", "btclassic" not in sys.modules)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    ck("setting: seconds sane", 5 <= S.setting_seconds() <= 600)
    ck("setting: near in [-100, 0]", -100 <= S.setting_near() <= 0)

    # a worker exception still finishes the session (GUI never stuck scanning)
    class _Boom(S.Session):
        def _observe(self, now):
            raise RuntimeError("dbus went away")
    sb = _Boom(seconds=5)
    sb.t0 = time.time()
    sb._loop()
    ck("worker error: done + err set", sb.done and "dbus went away" in sb.err)

    # 0 dBm is a real reading, not "missing"
    class _Zero(S.Session):
        def _observe(self, now):
            return [{"address": "00:11:22:33:44:55", "rssi": 0}]
    sz = _Zero(seconds=5)
    sz.t0 = time.time() - 10
    sz._seen["00:11:22:33:44:55"] = {"address": "00:11:22:33:44:55", "rssi": -70, "peak": -70}
    sz._loop()
    ck("rssi 0 kept as peak", sz._seen["00:11:22:33:44:55"]["peak"] == 0)

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


def _brief(d):
    return {"address": d["address"], "name": d.get("name"), "rssi": d.get("rssi"),
            "cls": ("0x%06X" % d["cls"]) if d.get("cls") is not None else None,
            "transport": d.get("transport"), "level": d["level"], "score": d["score"],
            "tags": d["tags"], "evidence": [t for ok, t in d["evidence"] if ok]}


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "state":
            d = {"ok": True, "mode": S.mode(), "seconds": S.setting_seconds(),
                 "near_dbm": S.setting_near(),
                 "signatures": {"names": len(S.SIGNATURES["names"]),
                                "ouis": len(S.SIGNATURES["ouis"]),
                                "serial_uuids": len(S.SIGNATURES["serial_uuids"])},
                 "dbus": __import__("blescan").available()}
        elif cmd == "scan":
            secs = int(sys.argv[2]) if len(sys.argv) > 2 else S.setting_seconds()
            if S.mode() == "sample":
                res = S.rank([S.assess(x, S.setting_near()) for x in S.sample_devices()])
                err = ""
            else:
                sess = S.Session(seconds=secs)
                sess.start()
                while not sess.done:
                    time.sleep(0.5)
                st = sess.status()
                sess.stop()
                res, err = st["results"], st["err"]
            worst, counts = S.summary(res)
            d = {"ok": not err, "mode": S.mode(), "level": worst, "counts": counts,
                 "devices": [_brief(x) for x in res]}
            if err:
                d["error"] = err
        elif cmd == "selftest":
            d = _selftest()
        else:
            d = {"ok": False, "error": "usage: cli.py state|scan [secs]|selftest"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
