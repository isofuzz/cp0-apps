#!/usr/bin/env python3
"""cellwatch headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/cellwatch/cellwatch.py. Prints one JSON object
per run and exits non-zero on failure.

    cli.py state                 # mode, region, place, baseline, bands, gain, kal
    cli.py scan [--place P] [--region us|other] [--bands GSM850,EGSM]
                                 # one scan, judged against the place's baseline
    cli.py selftest              # parser + rules + fake gate, scans nothing

CP0_HEADLESS=1 is forced. Without CP0_REAL=1 the sample kal output is used and
no process runs. With it, `scan` runs kal on the RTL-SDR (receive only), and
records the scan as this place's "last scan" for the BLINK rule.
"""
import json
import os
import subprocess
import sys
import tempfile

os.environ["CP0_HEADLESS"] = "1"

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import cellwatch as C  # noqa: E402


def _cell(chan, power, off=0.5, floor_db=86.0):
    db = C._db(power)
    return {"chan": chan, "band": C.band_of(chan), "freq": C.chan_freq(chan),
            "offset_khz": off, "power": power, "db": db, "floor_db": floor_db,
            "snr": round(db - floor_db, 1), "fam": C.family(chan)}


# ---------------------------------------------------------------- rtlsdr stub
try:
    import rtlsdr as _REAL_RTL  # noqa: E402 - only for its classify_error wording
except Exception:  # noqa: BLE001
    _REAL_RTL = None


class _StubRtl:
    """Stands in for the SDK rtlsdr module: records every call, opens nothing."""

    def __init__(self, busy_by=None, claim_who=None, present=True, make=None):
        self.log, self.busy_by, self.claim_who, self.present = [], busy_by, claim_who, present
        self.make = make

    def status(self):
        self.log.append("status")
        return {"present": self.present, "busy": bool(self.busy_by), "busy_by": self.busy_by,
                "usable": self.present and not self.busy_by, "missing_tools": [], "hint": ""}

    def claim(self, owner):
        self.log.append("claim:%s" % owner)
        return self.claim_who

    def release(self):
        self.log.append("release")

    def classify_error(self, text):
        return _REAL_RTL.classify_error(text) if _REAL_RTL is not None else None

    def spawn(self, argv, **kw):
        self.log.append("spawn")
        return self.make(argv, **kw)

    def kill(self, p):
        self.log.append("kill")
        if p.poll() is None:
            p.kill()


class _KalProc:
    """A kal run: writes its output into the pty it was given, then exits with
    rc -- or, with block=True, keeps 'scanning' until killed."""

    def __init__(self, argv, text="", rc=0, block=False, **kw):
        self.fd = os.dup(kw["stdout"])   # hold the slave open like real kal does
        if text:
            os.write(self.fd, text.encode())
        self.rc, self.block, self.returncode = rc, block, None

    def _exit(self, rc):
        self.returncode = rc
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def poll(self):
        if self.returncode is None and not self.block:
            self._exit(self.rc)
        return self.returncode

    def kill(self):
        self._exit(-15)

    terminate = kill

    def wait(self, timeout=None):
        return self.returncode


def _share_checks(ck):
    import shutil as _sh
    import time as _t
    import types
    saved = (C._RTL, C.shutil)
    C.shutil = types.SimpleNamespace(which=lambda n: "/usr/bin/" + n)

    def scan(stub, bands=("GSM850",)):
        C._RTL = stub
        return C.Scan(list(bands), store=C.Store(fake=True), fake=False).run_sync()
    try:
        st = _StubRtl(busy_by="sdr")
        sc = scan(st)
        ck("share: busy -> no kal, no claim, 'SDR busy: held by sdr'",
           sc.state == "error" and sc.err == "SDR busy: held by sdr" and sc.busy == "sdr"
           and st.log == ["status"])
        st = _StubRtl(claim_who="sdr")
        sc = scan(st)
        ck("share: claim lost to the sdr app -> backs off, no kal",
           sc.state == "error" and sc.busy == "sdr" and "spawn" not in st.log)
        st = _StubRtl(present=False)
        sc = scan(st)
        ck("share: unplugged -> 'plug it in', no claim",
           sc.err.startswith("no RTL-SDR") and st.log == ["status"])

        # claims nest in rtlsdr: a run that starts while an older one still
        # holds the dongle must take over that claim, not claim a second time
        st = _StubRtl()
        C._RTL = st
        C._HOLD["by"] = None
        old_run, new_run = object(), object()
        C.sdr_acquire(old_run, fake=False)
        C.sdr_acquire(new_run, fake=False)
        C.sdr_release(old_run)
        C.sdr_release(new_run)
        ck("share: hand-over keeps one claim and one release",
           sum(1 for x in st.log if x.startswith("claim")) == 1
           and st.log.count("release") == 1 and C._HOLD["by"] is None)

        st = _StubRtl(make=lambda argv, **kw: _KalProc(argv, C.SAMPLE_KAL[argv[2]], **kw))
        sc = scan(st, ("GSM850", "EGSM"))
        ck("share: status -> claim -> kal per band (real pty path) -> release last (once)",
           sc.state == "done" and len(sc.cells) == 4
           and st.log[:3] == ["status", "claim:cellwatch", "spawn"]
           and st.log.count("spawn") == 2 and st.log[-1] == "release"
           and st.log.count("release") == 1)
        ck("share: each kal reaped before the release",
           st.log.index("release") > max(i for i, x in enumerate(st.log) if x == "kill"))

        st = _StubRtl(make=lambda argv, **kw: _KalProc(argv, block=True, **kw))
        C._RTL = st
        sc = C.Scan(["GSM850", "EGSM"], store=C.Store(fake=True), fake=False).start()
        t0 = _t.time()
        while "spawn" not in st.log and _t.time() - t0 < 3:
            _t.sleep(0.02)
        sc.cancel()
        while sc.state == "running" and _t.time() - t0 < 5:
            _t.sleep(0.02)
        ck("share: esc mid-scan kills kal, then releases, starts no next band",
           sc.state == "cancelled" and st.log.count("spawn") == 1
           and st.log.count("release") == 1 and st.log.index("kill") < st.log.index("release"))

        st = _StubRtl(make=lambda argv, **kw: _KalProc(
            argv, "usb_claim_interface error -6\nFailed to open rtlsdr device #0.\n", rc=1, **kw))
        sc = scan(st, ("GSM850", "EGSM"))
        ck("share: kal error -> worded via classify_error, released, next band not tried",
           sc.state == "error" and sc.err.startswith("SDR busy") and st.log.count("spawn") == 1
           and st.log[-1] == "release")

        C._RTL = None
        ck("share: old device without rtlsdr -> no gate, old wording",
           C.sdr_acquire("old", fake=False) == ("", None)
           and C.classify_error("usb_claim_interface error -6", 1).startswith("SDR busy"))
        C.sdr_release("old")
    finally:
        C._RTL, C.shutil = saved
        C._HOLD["by"] = None
        del C._OWN[:]
        assert C.shutil is _sh


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    # ---- parser
    txt = ("kal: Scanning for GSM-850 base stations.\n"
           "GSM-850:\n"
           "\tchan: 128 (869.2MHz + 5.123kHz)\tpower: 54436.85\n"
           "\tchan: 131 (869.8MHz - 1.234kHz)\tpower: 61234.12\n")
    cells, _ = C.parse_kal(txt)
    ck("parse: the spec example gives 2 cells", len(cells) == 2)
    ck("parse: chan/freq/offset/power",
       cells[0]["chan"] == 128 and cells[0]["freq"] == 869.2
       and abs(cells[0]["offset_khz"] - 5.123) < 1e-6 and cells[0]["power"] == 54436.85)
    ck("parse: '- ' offset is negative", abs(cells[1]["offset_khz"] + 1.234) < 1e-6)
    ck("parse: band from header", cells[0]["band"] == "GSM-850")

    noisy = ("Found 1 device(s):\n  0:  Generic RTL2832U OEM\n"
             "[R82XX] PLL not locked!\r\n"
             "kal: Scanning for E-GSM-900 base stations.\n"
             "channel detect threshold: 18122.03\n"
             "E-GSM-900:\n"
             "...chan 3\r...chan 4\r"
             "    chan:    4 (935.8MHz + 512Hz)    power:  413456.23\r\n"
             "    chan:  975 (925.2MHz -  13Hz)    power: 2.0e+06\n"
             "    chan:   62 (947.4MHz)\n"
             "    chan: 13\n"
             "usb noise: something odd\n"
             "    chan: 1000 (931.0MHz - 26.341kHz)    power:   80722.47\n"
             "Only one channel was found. This is unlikely and may indicate...\n")
    nc, floors = C.parse_kal(noisy)
    ck("parse: noise, CR progress and a half line skipped -> 4 cells", len(nc) == 4)
    ck("parse: Hz unit", abs(nc[0]["offset_khz"] - 0.512) < 1e-6)
    ck("parse: '-  13Hz' (padded small offset)", abs(nc[1]["offset_khz"] + 0.013) < 1e-6)
    ck("parse: exponent power", nc[1]["power"] == 2.0e6)
    ck("parse: missing offset and power tolerated",
       nc[2]["offset_khz"] == 0.0 and nc[2]["power"] is None)
    ck("parse: floor from -v threshold, snr attached",
       "E-GSM-900" in floors and nc[0]["snr"] is not None and nc[0]["snr"] > 0)
    ck("parse: no header -> band from ARFCN",
       C.parse_kal("chan: 200 (879.6MHz + 1.0kHz) power: 1000\n")[0][0]["band"] == "GSM-850")
    ck("parse: empty/garbage -> no cells", C.parse_kal("")[0] == [] and C.parse_kal("x\ny")[0] == [])
    ck("warn: PLL not locked noticed", "PLL" in C.warn_of(noisy))

    # ---- errors
    ck("error: busy dongle",
       C.classify_error("usb_claim_interface error -6\nFailed to open rtlsdr device", 1)
       .startswith("SDR busy"))
    ck("error: no dongle", C.classify_error("No supported devices found.\n", 1).startswith("no RTL-SDR"))
    ck("error: missing kal message passes through",
       "install-kal" in C.classify_error("kal not installed: run system/sdr/install-kal.sh", 127))
    ck("error: clean run is no error", C.classify_error(txt, 0) == "")

    th = dict(C.thresholds(), strong_db=20.0, clock_khz=3.0)
    # ---- rules, US region
    lvl, rows, gone, notes = C.analyze([], "us", None, th=th, bands=["GSM850"])
    ck("us: zero GSM = CLEAR", lvl == "CLEAR" and not rows)
    ck("us: zero GSM says that's expected", any("expected" in n for n in notes))
    lvl, rows, _, _ = C.analyze([_cell(140, 40000)], "us", None, th=th, bands=["GSM850"])
    ck("us: one weak GSM = SUSPECT", lvl == "SUSPECT" and rows[0]["flags"] == ["GSM"])
    lvl, rows, _, _ = C.analyze([_cell(140, 5e6)], "us", None, th=th, bands=["GSM850"])
    ck("us: one very strong new GSM = ALERT", lvl == "ALERT" and rows[0]["strong"])
    base = {"cells": {"140": {"band": "GSM-850", "freq": 896.0, "db": 92.0, "snr": 6.0}}}
    lvl, rows, _, _ = C.analyze([_cell(140, 40000)], "us", base, th=th, bands=["GSM850"])
    ck("us: a cell you baselined is CLEAR", lvl == "CLEAR")
    lvl, rows, _, _ = C.analyze([_cell(1000, 5e6)], "us", None, th=th, bands=["EGSM"])
    ck("us: strong hit in 929-932 MHz paging is capped at SUSPECT", lvl == "SUSPECT")

    # ---- rules, other region
    scan = [_cell(128, 50000), _cell(131, 60000), _cell(189, 55000)]
    base = {"cells": {str(c["chan"]): C.baseline_entry(c) for c in scan}}
    lvl, rows, gone, notes = C.analyze(scan, "other", base, th=th, bands=["GSM850"])
    ck("other: baseline match = CLEAR", lvl == "CLEAR" and not gone and not notes)
    lvl, _, _, notes = C.analyze(scan, "other", None, th=th, bands=["GSM850"])
    ck("other: no baseline = CLEAR + learn note", lvl == "CLEAR" and notes)
    lvl, rows, _, _ = C.analyze(scan + [_cell(200, 45000)], "other", base, th=th, bands=["GSM850"])
    ck("other: weak new cell = SUSPECT/NEW", lvl == "SUSPECT" and "NEW" in rows[0]["flags"])
    lvl, rows, _, _ = C.analyze(scan + [_cell(200, 3e6)], "other", base, th=th, bands=["GSM850"])
    ck("other: very strong new cell = ALERT", lvl == "ALERT" and rows[0]["chan"] == 200)
    ck("other: strong new cell is also LOUD", "LOUD" in rows[0]["flags"])
    lvl, rows, gone, _ = C.analyze(scan[:2], "other", base, th=th, bands=["GSM850"])
    ck("other: missing baseline cell listed as gone, not flagged",
       lvl == "CLEAR" and [g["chan"] for g in gone] == [189])
    lvl, _, gone, _ = C.analyze(scan[:2], "other", base, th=th, bands=["EGSM"])
    ck("gone: only for bands actually scanned", gone == [])
    boosted = [_cell(128, 50000 * 10 ** (16 / 20)), scan[1], scan[2]]
    lvl, rows, _, _ = C.analyze(boosted, "other", base, th=th, bands=["GSM850"])
    ck("other: BOOST (16 dB over baseline) flagged", any("BOOST" in r["flags"] for r in rows))
    clk = [_cell(128, 50000, 0.4), _cell(131, 60000, 0.6), _cell(189, 55000, 5.5)]
    lvl, rows, _, _ = C.analyze(clk, "other", base, th=th, bands=["GSM850"])
    ck("other: CLOCK outlier = SUSPECT, never ALERT on its own",
       lvl == "SUSPECT" and rows[0]["chan"] == 189 and rows[0]["flags"] == ["CLOCK"])
    lvl, _, _, _ = C.analyze([_cell(128, 50000, 0.9), _cell(131, 60000, -0.4),
                              _cell(189, 55000, 1.1)], "other", base, th=th, bands=["GSM850"])
    ck("other: sub-kHz spread is normal (CLEAR)", lvl == "CLEAR")
    prev = {"time": 1000, "bands": ["GSM850"], "cells": scan[:2]}
    lvl, rows, _, _ = C.analyze(scan, "other", base, prev=prev, now=1500, th=th, bands=["GSM850"])
    ck("blink: cell absent last scan = SUSPECT/BLINK",
       lvl == "SUSPECT" and rows[0]["chan"] == 189 and "BLINK" in rows[0]["flags"])
    lvl, _, _, _ = C.analyze(scan, "other", base, prev=prev, now=1000 + C.BLINK_WINDOW + 5,
                             th=th, bands=["GSM850"])
    ck("blink: stale previous scan ignored", lvl == "CLEAR")
    ck("merge: GSM900 + EGSM overlap dedupes by ARFCN",
       len(C.merge_cells([_cell(62, 1000), _cell(62, 2000)])) == 1)
    ck("freq: ARFCN 128 = 869.2, 62 = 947.4, 975 = 925.2",
       C.chan_freq(128) == 869.2 and C.chan_freq(62) == 947.4 and C.chan_freq(975) == 925.2)

    # ---- storage in a temp dir
    old = os.environ.get("CELLWATCH_DIR")
    with tempfile.TemporaryDirectory() as d:
        os.environ["CELLWATCH_DIR"] = d
        st = C.Store(fake=False)
        st.save_baseline("Home Office", scan, "other", now=100)
        b = st.baseline("home office")
        ck("store: baseline saved by slug and read back", b and len(b["cells"]) == 3 and b["saved"] == 100)
        st.trust("Home Office", _cell(200, 1000), "other")
        ck("store: trust adds one cell", len(st.baseline("Home Office")["cells"]) == 4)
        ck("store: places lists it", st.places() == ["Home Office"])
        # a failed write reports None and leaves the old baseline in place
        real_write = st._write
        st._write = lambda name, dd: False
        ck("store: failed save returns None",
           st.save_baseline("Home Office", scan[:1], "other", now=200) is None)
        st._write = real_write
        ck("store: old baseline kept after failed save",
           st.baseline("Home Office")["saved"] != 200 and len(st.baseline("Home Office")["cells"]) == 4)
    if old is None:
        os.environ.pop("CELLWATCH_DIR", None)
    else:
        os.environ["CELLWATCH_DIR"] = old

    # ---- dongle sharing, real code path against a stubbed SDK rtlsdr
    _share_checks(ck)

    # ---- FAKE gate never shells out
    ck("headless: mode is sample", C.mode() == "sample")
    real_popen, real_run, called = subprocess.Popen, subprocess.run, []

    def boom(*a, **k):
        called.append(a)
        raise AssertionError("shelled out in FAKE mode")
    subprocess.Popen = subprocess.run = boom
    gate_stub, saved_rtl = _StubRtl(), C._RTL
    C._RTL = gate_stub
    try:
        os.environ["CELLWATCH_SAMPLE_BUSY"] = "sdr"
        bz = C.Scan(["GSM850"], store=C.Store()).run_sync()
        os.environ.pop("CELLWATCH_SAMPLE_BUSY")
        ck("fake busy: sample 'held by sdr' -> error, no scan",
           bz.state == "error" and bz.busy == "sdr" and bz.err == "SDR busy: held by sdr")
        sc = C.Scan(["GSM850", "EGSM"], store=C.Store(), fake=C._fake())
        sc.FAKE_SECS = 0.05
        sc.run_sync()
        ck("fake: scan finishes with sample cells", sc.state == "done" and len(sc.cells) == 4)
        ck("fake: sample scan judged ALERT in us",
           C.analyze(sc.cells, "us", C.Store().baseline("default"), bands=sc.bands)[0] == "ALERT")
        ck("fake: Store writes nothing to disk", C.Store().fake is True)
        sc2 = C.Scan(["GSM850"], store=C.Store()).start()
        sc2.cancel()
    finally:
        os.environ.pop("CELLWATCH_SAMPLE_BUSY", None)
        C._RTL = saved_rtl
        subprocess.Popen, subprocess.run = real_popen, real_run
    ck("fake: no subprocess was started", not called)
    ck("fake gate: rtlsdr never asked (no status/claim/release/spawn)", not gate_stub.log)

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


def _arg(name, default=None):
    a = sys.argv
    if name in a and a.index(name) + 1 < len(a):
        return a[a.index(name) + 1]
    return default


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        store = C.Store()
        if cmd == "state":
            region = C.setting_region()
            place = store.place()
            b = store.baseline(place)
            d = {"ok": True, "mode": C.mode(), "region": region, "place": place,
                 "places": store.places(),
                 "baseline": {"cells": len(b["cells"]), "saved": b.get("saved"),
                              "age": C.age_str(b.get("saved"))} if b else None,
                 "bands": C.setting_bands(region), "gain": C.setting_gain(),
                 "kal": C.kal_path(), "sdr": C.sdr_state(), "thresholds": C.thresholds(),
                 "data_dir": None if store.fake else C.data_dir()}
        elif cmd == "scan":
            region = _arg("--region", C.setting_region())
            if region not in C.REGIONS:
                region = "us"
            place = _arg("--place", store.place())
            bands = (C.setting_bands(region) if not _arg("--bands") else
                     [b for b in _arg("--bands").upper().split(",") if b in C.BANDS])
            sc = C.Scan(bands, gain=C.setting_gain(), store=store)
            if store.fake:
                sc.FAKE_SECS = 0.0
            sc.run_sync()
            base, prev = store.baseline(place), store.last(place)
            lvl, rows, gone, notes = C.analyze(sc.cells, region, base, prev=prev, bands=bands)
            if sc.state == "done":
                store.save_last(place, sc.cells, bands)
            d = {"ok": sc.state == "done", "mode": C.mode(), "region": region, "place": place,
                 "bands": bands, "level": lvl if sc.state == "done" else None,
                 "error": sc.err, "busy_by": sc.busy, "warning": sc.warn, "notes": notes,
                 "seconds": round(sc.finished - sc.started, 1),
                 "cells": rows, "gone": gone,
                 "flagged": [r for r in rows if r["flags"]]}
        elif cmd == "selftest":
            d = _selftest()
        else:
            d = {"ok": False, "error": "usage: cli.py state|scan|selftest"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
