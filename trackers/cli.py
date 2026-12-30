#!/usr/bin/env python3
"""trackers headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/trackers/trackers.py. The GUI (main.py) is not
run. Prints one JSON object per run and exits non-zero on failure.

    cp0-trackers state      # mode (real|sample), whether a bluetooth adapter is in play
    cp0-trackers sweep      # run rounds and print the ranked report (--rounds N)
                            # --tpms also listens for car tyre sensors (RTL-SDR)
    cp0-trackers selftest   # headless assertions on classification, verdicts, sample

CP0_HEADLESS=1 is forced. Without CP0_REAL=1 every command uses the built-in
sample and never touches Bluetooth. On the device, `sweep` with CP0_REAL=1
listens passively (it never connects or pairs); one round takes a few seconds.
"""
import argparse
import json
import os
import sys
import time

os.environ.setdefault("CP0_HEADLESS", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import trackers as T  # noqa: E402


def _public(d):
    keep = ("address", "label", "kind", "vendor", "level", "why", "dist", "trend",
            "rounds", "present")
    out = {k: d[k] for k in keep}
    out["seconds"] = int(d["span"])
    out["ratio"] = round(d["ratio"], 2)
    out["avg_dbm"] = None if d["avg"] is None else round(d["avg"], 1)
    mv = d["move"]
    out["movement"] = {"state": mv["state"], "text": T.move_text(mv),
                       "churn": None if mv["churn"] is None else round(mv["churn"], 2),
                       "meters": None if mv["meters"] is None else round(mv["meters"])}
    out["capped"] = d["capped"]
    out["source"] = d.get("src", "ble")
    if out["source"] == "tpms":
        out.update(sightings=d["sightings"], reading=d["reading"],
                   last_ago_s=int(d["gap"]))
    return out


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    findmy = {"address": "A", "mfg": {0x004C: bytes([0x12, 0x19, 0x00])}}
    ibeacon = {"address": "B", "mfg": {0x004C: bytes([0x02, 0x15, 0x00])}}
    tile = {"address": "C", "uuids": ["0000feed-0000-1000-8000-00805f9b34fb"]}
    stag = {"address": "D", "uuids": ["0000fd5a-0000-1000-8000-00805f9b34fb"]}
    chip = {"address": "E", "uuids": ["0000fe65-0000-1000-8000-00805f9b34fb"]}
    ck("classify: Find My payload", T.classify(findmy) == T.KIND_AIRTAG)
    ck("classify: iBeacon is not a tracker", T.classify(ibeacon) is None)
    ck("classify: Tile uuid", T.classify(tile) == T.KIND_TILE)
    ck("classify: SmartTag uuid", T.classify(stag) == T.KIND_SMARTTAG)
    ck("classify: SmartTag service data 0xFD5A", T.classify({"address": "D2", "service_data": {
        "0000fd5a-0000-1000-8000-00805f9b34fb": b"\x42\x09"}}) == T.KIND_SMARTTAG)
    ck("classify: Samsung mfg alone is not a tag", T.classify({"address": "D3", "mfg": {
        T.SAMSUNG: b"\x42\x09"}}) is None)
    ck("classify: Chipolo uuid", T.classify(chip) == T.KIND_CHIPOLO)
    ck("classify: plain device", T.classify({"address": "F"}) is None)
    ck("vendor: Apple from mfg id", T.vendor(findmy) == "Apple")
    ck("near/far buckets", [T.near_far(-50), T.near_far(-72), T.near_far(-90)]
       == ["near", "mid", "far"])
    ck("trend: closing", T.trend_of([-80] * 4 + [-60] * 4) == "closing")
    ck("trend: steady", T.trend_of([-70, -71, -70, -69, -70, -70]) == "steady")
    ck("trend: too few readings", T.trend_of([-70, -70]) == "too early")
    ck("fmt: seconds then minutes", T.fmt_dur(40) == "40s" and T.fmt_dur(125) == "2m")

    # synthetic sweep: a steady near tag, a weak fixed beacon, a passer-by
    sw = T.Sweep()

    def dev(addr, rssi, **kw):
        d = {"address": addr, "rssi_raw": rssi, "rssi": rssi}
        d.update(kw)
        return d

    for i in range(1, 41):
        t = i * 15
        batch = [dev("TAG", -62 + (i % 3), mfg={0x004C: bytes([0x12, 0x19])}),
                 dev("BEACON", -90 + (i % 4))]
        if i < 5:
            batch.append(dev("PASS", -60))
        sw.feed(batch, t)
    now = 40 * 15
    rep = {d["address"]: d for d in sw.report(now)}
    ck("sweep: steady near tag is following", rep["TAG"]["level"] == "following")
    ck("sweep: weak fixed beacon is not following", rep["BEACON"]["level"] != "following")
    ck("sweep: gone passer-by not listed", "PASS" not in rep)
    ck("sweep: following ranks first", sw.report(now)[0]["address"] == "TAG")
    ck("sweep: kind recognised", rep["TAG"]["kind"] == T.KIND_AIRTAG)
    sw.mark_mine("TAG")
    ck("sweep: marking mine clears the verdict", sw.get("TAG", now)["level"] == "passing")
    sw.mark_mine("TAG", False)

    # a device that is steady but only heard now and then is not following
    sw2 = T.Sweep()
    for i in range(1, 61):
        sw2.feed([dev("X", -60)] if i % 4 == 0 else [dev("Y", -60)], i * 15)
    ck("sweep: sporadic device not following", sw2.get("X", 900)["level"] != "following")

    # movement: the math
    ck("move: jaccard of half-shared places",
       abs(T.jaccard({"a", "b", "c"}, {"b", "c", "d"}) - 0.5) < 1e-9)
    ck("move: same place, no churn", T.churn({"a", "b"}, {"b", "a"}) == 0.0)
    ck("move: disjoint places, full churn", T.churn({"a"}, {"b"}) == 1.0)
    ck("move: two empty places are the same place", T.churn(set(), set()) == 0.0)
    ck("move: one of eight APs missing is 12.5% churn",
       abs(T.churn({str(k) for k in range(8)}, {str(k) for k in range(7)}) - 0.125) < 1e-9)
    ck("move: fingerprint drops weak APs, lower-cases",
       T.place_of([{"bssid": "AA:BB", "signal": -60.0}, {"bssid": "cc:dd", "signal": -90.0}])
       == frozenset({"aa:bb"}))
    ck("move: gps distance (0.002 deg of latitude ~ 222 m)",
       215 < T.meters((40.0, -73.0), (40.002, -73.0)) < 230)
    ck("move: one odd scan is not a move",
       T._sustained([0.1, 0.9, 0.1]) == 0.1 and T._sustained([0.1, 0.8, 0.7]) == 0.7)

    # movement: the verdict. A steady near tag for 40 rounds (10 min), with a
    # movement reading every 3 rounds.
    home = {"h%d" % k for k in range(8)}

    def walk(i):
        return {"w%d" % k for k in range(i * 3, i * 3 + 7)}

    def run(place=None, fix=None, need_move=None, heard=lambda i: True, rounds=40):
        s = T.Sweep(need_move=need_move)
        for i in range(1, rounds + 1):
            t = i * 15
            if i % 3 == 1:
                s.motion.add(t, place(i) if place else None, fix(i) if fix else None)
            s.feed([dev("TAG", -62 + (i % 3), mfg={0x004C: bytes([0x12, 0x19])})]
                   if heard(i) else [], t)
        return s, s.get("TAG", rounds * 15)

    s, d = run(place=lambda i: home)
    ck("move: still at home -> capped at watch",
       d["level"] == "watch" and d["capped"] and "haven't moved" in d["why"]
       and d["move"]["state"] == "still")
    ck("move: capped advice says you have not moved", "not moved" in T.advice(d))
    s, d = run(place=lambda i: home - {"h%d" % (i % 8)})
    ck("move: one AP flickering is still still", d["level"] == "watch" and d["capped"])
    s, d = run(place=walk)
    ck("move: walking -> following", d["level"] == "following" and d["move"]["state"] == "moved")
    s, d = run(place=lambda i: walk(i) if i < 10 else home, rounds=100)
    ck("move: walked together, then sat 20 min -> still following",
       d["level"] == "following" and d["move"]["state"] == "moved")
    s, d = run(place=lambda i: walk(i) if 14 <= i <= 24 else home,
               heard=lambda i: not (14 <= i <= 24))
    ck("move: you walked off without it and came back -> capped",
       d["level"] == "watch" and d["capped"])
    s, d = run()
    ck("move: no source -> time-only following, movement unknown",
       d["level"] == "following" and d["move"]["state"] == "unknown"
       and s.motion.status(600)["state"] == "unknown")
    s, d = run(place=lambda i: {"lonely-ap"})
    ck("move: too few APs -> unknown, time-only", d["level"] == "following"
       and d["move"]["state"] == "unknown")
    s, d = run(place=lambda i: home, need_move=False)
    ck("move: need_move off -> following while still", d["level"] == "following")
    old = os.environ.get("CP0_TRACKERS_NEED_MOVE")
    os.environ["CP0_TRACKERS_NEED_MOVE"] = "0"
    try:
        ck("move: TRACKERS_NEED_MOVE=0 turns the check off",
           not T.need_move_setting() and not T.Sweep().need_move
           and run(place=lambda i: home)[1]["level"] == "following")
    finally:
        if old is None:
            del os.environ["CP0_TRACKERS_NEED_MOVE"]
        else:
            os.environ["CP0_TRACKERS_NEED_MOVE"] = old
    s, d = run(fix=lambda i: {"lat": 40.0 + i * 0.0005, "lon": -73.0})
    ck("move: gps only, walking -> following", d["level"] == "following"
       and d["move"]["meters"] >= T.MOVED_GPS_M)
    s, d = run(fix=lambda i: (40.0 + (i % 2) * 0.0002, -73.0))
    ck("move: gps jitter (~22 m) -> capped", d["level"] == "watch" and d["capped"])
    ck("move: status chip text", T.CHIP[s.motion.status(600)["state"]] == "you: still")

    # sample: shape, determinism, and that the follower fires, headless
    # ---- tags that change address
    def tag(addr, rssi=-60, kind=T.APPLE):
        return T._dev(addr, rssi, mfg={kind: T._FINDMY} if kind == T.APPLE else {},
                      uuids=[] if kind == T.APPLE else ["0000feed-0000-1000-8000-00805f9b34fb"])

    def spin(rounds, every, also=lambda i: [], step=15.0):
        """A tag that takes a new address every `every` rounds while you walk."""
        s = T.Sweep(need_move=False)
        for i in range(rounds):
            s.feed([tag("C0:00:00:00:00:%02X" % (i // every))] + also(i), i * step)
        return s, s.report((rounds - 1) * step)
    s, rows = spin(40, 4)                                   # a new address every minute
    ck("handoff: a tag that swaps address every minute is one follower",
       len(rows) == 1 and rows[0]["level"] == "following" and len(rows[0]["was"]) == 9)
    ck("handoff: the old address still leads to it",
       s.current("C0:00:00:00:00:00") == "C0:00:00:00:00:09" and s.current("nope") == "nope")
    s, rows = spin(12, 4, lambda i: [tag("D0:00:00:00:00:%02X" % (i // 4))])
    ck("handoff: two candidates at once -> nothing joined", not any(d["was"] for d in rows))
    s = T.Sweep(need_move=False)
    for i in range(8):
        s.feed([tag("C1:00:00:00:00:01")] if i < 4 else [tag("C1:00:00:00:00:02", kind=T.TILE_CID)], i * 15.0)
    ck("handoff: another tag type is not it", not any(d["was"] for d in s.report(105.0)))
    s = T.Sweep(need_move=False)
    for i in range(8):
        s.feed([tag("C1:00:00:00:00:01", -55)] if i < 4 else [tag("C1:00:00:00:00:02", -88)], i * 15.0)
    ck("handoff: a far weaker one is not it", not any(d["was"] for d in s.report(105.0)))
    s = T.Sweep(need_move=False)
    for i in range(4):
        s.feed([tag("C1:00:00:00:00:01")], i * 15.0)
    s.feed([], 90.0)
    s.feed([tag("C1:00:00:00:00:02")], 120.0)
    ck("handoff: too late is not it", not any(d["was"] for d in s.report(120.0)))
    s = T.Sweep(need_move=False)
    for i in range(4):
        s.feed([tag("C1:00:00:00:00:01")], i * 15.0)
    s.mark_mine("C1:00:00:00:00:01")
    s.feed([tag("C1:00:00:00:00:02")], 60.0)
    ck("handoff: your own tag stays yours", s.report(60.0)[0]["mine"])
    s, rows = spin(200, 20, step=3.0)                       # the real pace on the Zero
    ck("handoff: a new address every minute at 3 s a round is one follower",
       len(rows) == 1 and rows[0]["level"] == "following" and len(rows[0]["was"]) == 9)
    s, rows = spin(200, 10, step=3.0)                       # each one near for 30 s
    ck("handoff: strangers' tags passing one after another never add up",
       not any(d["was"] for d in rows) and all(d["level"] == "passing" for d in rows))
    s = T.Sweep(need_move=False)
    for i in range(30):
        s.feed([T._dev("50:00:00:00:00:%02X" % (i // 3), -60, mfg={T.APPLE: b"\x10\x05\x01"})], i * 15.0)
    ck("handoff: phones (unknown types) are never joined", not any(d["was"] for d in s.report(435.0)))

    # ---- the finder
    def walked(levels):
        s = T.Sweep(need_move=False)
        for i, v in enumerate(levels):
            s.feed([tag("C2:00:00:00:00:01", v)], i * 3.0)
        return s.signal("C2:00:00:00:00:01", (len(levels) - 1) * 3.0)
    ck("find: walking to it is warmer, away is colder, standing is steady",
       [walked(x)["trend"] for x in (range(-90, -50, 4), range(-50, -90, -4), [-60] * 10)]
       == ["warmer", "colder", "steady"])
    ck("find: unknown device -> None", s.signal("nope", 1.0) is None)
    ck("find: meter runs 0..1", (T.meter_frac(-120), T.meter_frac(-65), T.meter_frac(-20)) == (0.0, 0.5, 1.0))
    ck("sample: round is deterministic", T.sample_round(9) == T.sample_round(9))
    shelled = []

    def no_shell(*a, **k):
        shelled.append(a)
        raise RuntimeError("headless must not scan")

    real_scan, real_iface = T.wifiscan.run_scan, T.wifiscan.find_iface
    T.wifiscan.run_scan = T.wifiscan.find_iface = no_shell
    f = T.Feeder()
    ck("headless: feeder picks sample mode", f.mode == "sample" and not T.real_allowed())

    # a real Bluetooth failure is "unavailable", never simulated followers
    class _DeadScanner:
        fake, error = True, "org.bluez not on the bus"

        def start(self):
            pass

        def stop(self):
            pass
    real_allowed0, scanner0 = T.real_allowed, T.btscan.Scanner
    T.real_allowed, T.btscan.Scanner = (lambda: True), _DeadScanner
    try:
        fu = T.Feeder()
        fu.start()
        fu.step(60)
        ck("bt failure -> unavailable, no sample rows, not live",
           fu.mode == "unavailable" and not fu.report() and not fu.live
           and "bluez" in fu.note and fu._thread is None)
        fu.stop()
    finally:
        T.real_allowed, T.btscan.Scanner = real_allowed0, scanner0
    f.step(10)
    early = [d for d in f.report() if d["level"] == "following"]
    ck("sample: nothing following after 2.5 pretend minutes", not early)
    f.step(30)
    fol = f.sweep.following(f.now())
    ck("sample: the follower fires", len(fol) == 1 and fol[0]["kind"] == T.KIND_AIRTAG)
    rows = f.report()
    ck("sample: beacon listed, not following",
       any(d["address"] == T._BEACON_ADDR and d["level"] != "following" for d in rows))
    ck("sample: Tile is watch or passing",
       all(d["level"] != "following" for d in rows if d["kind"] == T.KIND_TILE))
    ck("sample: transients never follow",
       all(d["level"] != "following" for d in rows if d["kind"] is None))
    ck("sample: report shape", all({"label", "level", "span", "dist", "trend", "why"} <= set(d)
                                   for d in rows))
    ck("advice: following has a what-to-do", "bag" in T.advice(fol[0]))
    ck("raw text renders", "following" in f.sweep.raw_text(f.now()))
    ck("headless: no Bluetooth scanner started", f._scanner is None)
    cafe = [d for d in rows if d["address"] == T._CAFE_TAG_ADDR]
    ck("sample: cafe SmartTag capped at watch (you sat down)",
       len(cafe) == 1 and cafe[0]["level"] == "watch" and cafe[0]["capped"]
       and cafe[0]["kind"] == T.KIND_SMARTTAG)
    ck("sample: the follower moved with you", fol[0]["move"]["state"] == "moved")
    ck("sample: movement comes from (pretend) wi-fi", f.sweep.motion.sources() == ["wi-fi"])
    ck("sample: chip unknown before any scan, still once sat",
       T.Feeder().sweep.motion.status(0)["state"] == "unknown"
       and f.sweep.motion.status(f.now())["state"] == "still")
    f.start()                                    # the threaded sample path too
    f.stop()
    T.wifiscan.run_scan, T.wifiscan.find_iface = real_scan, real_iface
    ck("headless: no wi-fi scan, no movement thread", not shelled and f._mthread is None)
    f2 = T.Feeder()
    f2.step(9)
    ck("sample: chip says moved while walking", f2.sweep.motion.status(f2.now())["state"] == "moved")

    # tyre sensors (TPMS): what counts, sightings, the verdict, the dongle gate
    ck("tpms: model name / pressure field / type",
       T.is_tpms({"model": "Schrader-TPMS", "id": 1})
       and T.is_tpms({"model": "Toyota", "id": 1, "pressure_kPa": 230.0})
       and T.is_tpms({"model": "Ford", "type": "TPMS", "id": 1}))
    ck("tpms: weather station (hPa) and door contact are not",
       not T.is_tpms({"model": "Bresser-5in1", "pressure_hPa": 1013.0})
       and not T.is_tpms({"model": "Honeywell-Door", "event": "open"}))
    ck("tpms: rtl_433 arguments cover every frequency, hop only if several",
       T.tpms_args() == ["-f", "315M", "-f", "433.92M", "-H", "30"])
    car = {"model": "Schrader-TPMS", "id": "0xabc", "pressure_PSI": 32.0}
    key = T.tpms_key(car)

    def tp(times, place=None, need_move=None):
        w = T.TpmsWatch(need_move=need_move)
        for t in times:
            if place:
                w.motion.add(t, place(t))
            w.feed(car, t)
        return w, w.get(key, times[-1])

    w, d = tp([0, 1, 2, 30, 60, 120])
    ck("tpms: a burst of packets is one sighting, not flagged",
       d["sightings"] == 1 and d["level"] == "passing" and d["rounds"] == 6)
    w, d = tp([0, 200])
    ck("tpms: two sightings -> watch", d["sightings"] == 2 and d["level"] == "watch")
    w, d = tp([0, 200, 400], place=lambda t: walk(t // 100))
    ck("tpms: three sightings in different places -> following",
       d["level"] == "following" and d["move"]["state"] == "moved" and d["src"] == "tpms")
    ck("tpms: following advice names the car", "car" in T.advice(d))
    w, d = tp([0, 200, 400, 600], place=lambda t: home)
    ck("tpms: many sightings in one place -> capped at watch",
       d["level"] == "watch" and d["capped"] and d["move"]["state"] == "still")
    w, d = tp([0, 200, 400], place=lambda t: home, need_move=False)
    ck("tpms: need_move off -> following in one place", d["level"] == "following")
    w, d = tp([0, 200, 400])
    ck("tpms: no movement source -> sightings alone decide",
       d["level"] == "following" and d["move"]["state"] == "unknown")
    w, d = tp([0, 4000, 8000], place=lambda t: walk(t // 100))
    ck("tpms: hours apart still counts (place pinned per sighting)",
       d["level"] == "following")
    ck("tpms: not heard for a while -> back to watch",
       w.get(key, 8000 + T.TPMS_RECENT_S + 1)["level"] == "watch")
    w.mark_mine(key)
    ck("tpms: marking mine clears the verdict", w.get(key, 8000)["level"] == "passing")
    w.feed({"model": "Acurite-Tower", "id": 5, "temperature_C": 20.0}, 8000)
    ck("tpms: other sensors are ignored", len(w.recs) == 1)
    w.feed(car, 8000 + T.TPMS_KEEP_S + 500)
    w.feed({"model": "Ford", "type": "TPMS", "id": "1"}, 8000 + 2 * T.TPMS_KEEP_S + 1000)
    ck("tpms: a car not heard for hours is forgotten", key not in w.recs)

    f3 = T.Feeder()
    f3.step(40)
    ck("tpms: off by default, sample holds no tyre rows",
       not f3.tpms_on and all(x.get("src") != "tpms" for x in f3.report()))
    f3 = T.Feeder()
    ck("tpms: sample source turns on (FAKE rtlsdr.Sensors)", f3.tpms_start() and f3.tpms_on)
    f3.step(20)
    ck("tpms: sample, nothing flagged after two sightings",
       all(x["level"] != "following" for x in f3.report() if x.get("src") == "tpms"))
    f3.step(25)
    tyres = [x for x in f3.report() if x.get("src") == "tpms"]
    tfol = [x for x in tyres if x["level"] == "following"]
    ck("tpms: sample, the Schrader that came along is following",
       len(tfol) == 1 and tfol[0]["model"] == "Schrader-TPMS"
       and tfol[0]["move"]["state"] == "moved")
    ck("tpms: sample, car parked at the cafe capped at watch",
       any(x["model"] == "Toyota" and x["level"] == "watch" and x["capped"] for x in tyres))
    ck("tpms: sample, passing cars never flagged",
       all(x["level"] == "passing" for x in tyres if x["model"] == "Ford"))
    ck("tpms: bluetooth verdicts unchanged next to it",
       [x["address"] for x in f3.sweep.following(f3.now())] == [T._FOLLOWER_ADDR])
    ck("tpms: raw text lists tyre sensors", "tyre sensors (on" in f3.raw_text(f3.now()))
    f3.mark_mine(tfol[0]["address"])
    ck("tpms: feeder routes mark-mine to the tyre record",
       f3.get(tfol[0]["address"], f3.now())["mine"])
    f3.stop()
    ck("tpms: stop turns the source off", not f3.tpms_on and f3._sensors is None)

    class _Sdr:                                   # a stand-in dongle: never a real one
        FAKE = False
        calls = []

        def __init__(self, **st):
            self.st = dict({"present": True, "busy": False, "busy_by": None,
                            "usable": True, "hint": ""}, **st)
            self.who = None

        def status(self):
            return self.st

        def claim(self, name):
            self.calls.append("claim")
            return self.who

        def Sensors(self, **kw):
            raise AssertionError("must not start rtl_433")

        def kill_all(self):
            self.calls.append("kill_all")

        def release(self):
            self.calls.append("release")

    real_sdr = T.rtlsdr

    def gate(sdr, mode="real"):
        T.rtlsdr = sdr
        try:
            g = T.Feeder()
            g.mode = mode
            return g.tpms_start(), g.tpms_note
        finally:
            T.rtlsdr = real_sdr

    ck("tpms gate: no sdr module -> off, with a reason", gate(None) == (False, "tyres: no sdr module"))
    ck("tpms gate: no dongle -> off, never claimed",
       gate(_Sdr(present=False, usable=False)) == (False, "tyres: no rtl-sdr dongle")
       and "claim" not in _Sdr.calls)
    ck("tpms gate: dongle busy -> off, names the holder",
       gate(_Sdr(busy=True, busy_by="sdr", usable=False)) == (False, "tyres: dongle busy (sdr)")
       and "claim" not in _Sdr.calls)
    held = _Sdr()
    held.who = "sonify"
    ck("tpms gate: claim lost -> off", gate(held) == (False, "tyres: dongle busy (sonify)"))
    ck("tpms gate: real dongle but sample sweep -> off",
       gate(_Sdr(), mode="sample") == (False, "tyres need a live sweep"))

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-trackers", description="BLE tracker sweep (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sw = sub.add_parser("sweep")
    sw.add_argument("--rounds", type=int, default=40)
    sw.add_argument("--tpms", action="store_true",
                    help="also listen for car tyre sensors (takes the RTL-SDR dongle)")
    sub.add_parser("selftest")
    a = p.parse_args()

    try:
        if a.cmd == "state":
            d = {"ok": True, "mode": "real" if T.real_allowed() else "sample",
                 "passive": True, "window_s": T.WINDOW_S, "follow_s": T.FOLLOW_S,
                 "need_move": T.need_move_setting(), "moved_churn": T.MOVED_CHURN,
                 "moved_gps_m": T.MOVED_GPS_M, "move_scan_s": T.MOVE_SCAN_S,
                 "note": "sample data; no bluetooth is touched" if not T.real_allowed()
                 else "listens passively through BlueZ",
                 "tpms": {"opt_in": True, "available": T.rtlsdr is not None,
                          "rtl_433_args": T.tpms_args(), "args_tested_on_device": False,
                          "sep_s": T.TPMS_SEP_S, "follow_sightings": T.TPMS_FOLLOW_N}}
        elif a.cmd == "sweep":
            f = T.Feeder()
            f.start()
            if f.mode == "unavailable":
                f.stop()
                print(json.dumps({"ok": False, "mode": "unavailable",
                                  "error": "bluetooth unavailable: %s" % f.note}))
                sys.exit(1)
            if f.mode == "sample":
                f.stop()                                # drive rounds ourselves, instantly
                if a.tpms:
                    f.tpms_start()
                f.step(max(1, a.rounds))
            else:
                if a.tpms:
                    f.tpms_start()
                time.sleep(max(1, a.rounds) * T.ROUND_S)
            rows = [_public(x) for x in f.report()]
            mv = f.sweep.motion
            d = {"ok": True, "mode": f.mode, "note": f.note,
                 "tpms": {"on": f.tpms_on, "note": f.tpms_note},
                 "movement": {"state": mv.status(f.now())["state"],
                              "sources": mv.sources(), "note": mv.note,
                              "need_move": f.sweep.need_move},
                 "following": sum(1 for x in rows if x["level"] == "following"),
                 "count": len(rows), "devices": rows}
            f.stop()
        elif a.cmd == "selftest":
            d = _selftest()
        else:  # pragma: no cover
            d = {"ok": False, "error": "unknown command"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
