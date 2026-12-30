#!/usr/bin/env python3
"""bugsweep headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/bugsweep/bugsweep.py. Prints one JSON object
per run and exits non-zero on failure.

    cp0-bugsweep state                    # mode, tools, presets, saved baselines
    cp0-bugsweep sweep [preset]           # room sweep, judged against the saved baseline
    cp0-bugsweep sweep [preset] --baseline   # take + save a baseline instead
    cp0-bugsweep ultrasonic [seconds]     # listen for ultrasonic beacon tones (default 10 s)
    cp0-bugsweep ultralog                 # the saved ultrasonic hit log, newest first
    cp0-bugsweep selftest                 # parser / diff / clustering / hints, runs nothing

CP0_HEADLESS=1 is forced. Without CP0_REAL=1 synthetic sweeps are used and no
tool runs (baselines go to a temp dir). With it, `sweep` runs rtl_power on the
dongle. Receive-only: nothing here transmits.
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

import numpy as np  # noqa: E402

import bugsweep as B  # noqa: E402
import ultrasonic as U  # noqa: E402

SAMPLE_CSV = """\
2026-12-20, 14:03:11, 433000000, 433200000, 25000.00, 4096, -40.10, -41.00, -12.50, -40.70, -39.90, -41.20, -40.00, -40.50, -40.50
2026-12-20, 14:03:11, 433200000, 433400000, 25000.00, 4096, -42.00, -41.50, -41.10, -40.00, -nan, -41.30, -inf, -40.80, -40.80
garbage line without commas
Found 1 device(s):
2026-12-20, 14:03:11, bad, 433600000, 25000.00, 4096, -40.0
2026-12-20, 14:03:11, 433400000, 433450000, 25000.00, 4096, -39.00, -38.00
"""


def _band(f0, f1, binhz, db):
    return {"f0": f0, "f1": f1, "bin": binhz, "label": "t", "db": db}


def _synth(f0, f1, binhz, carriers, seed):
    """Floor ~-45 dB with 0.6 dB noise plus (MHz, dB-over-floor, bins) carriers."""
    rng = np.random.RandomState(seed)
    n = B.grid_size(f0, f1, binhz)
    f = B.grid_freqs(f0, f1, binhz)
    p = 10 ** ((-45 + rng.normal(0, 0.6, n)) / 10)
    for mhz, a, wbins in carriers:
        k = int(np.argmin(np.abs(f - mhz * 1e6)))
        for j in range(max(0, k - wbins // 2), min(n, k + wbins // 2 + 1)):
            p[j] += 10 ** ((-45 + a) / 10)
    return 10 * np.log10(p)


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
        if _REAL_RTL is not None:
            return _REAL_RTL.classify_error(text)
        t = (text or "").lower()
        return ("busy" if "usb_claim_interface" in t else "absent" if "no supported" in t
                else "driver" if "pll not locked" in t else None)

    def spawn(self, argv, **kw):
        self.log.append("spawn")
        return self.make(argv, **kw)

    def kill(self, p):
        self.log.append("kill")
        if p.poll() is None:
            p.kill()


class _PowerProc:
    """A finished rtl_power run: sample CSV for its -f range, or nothing."""

    def __init__(self, argv, err="", empty=False, hook=None):
        f0, f1, bn = (float(x) for x in argv[argv.index("-f") + 1].split(":"))
        self.out = "" if empty else B.fake_csv(f0, f1, bn, "room")
        self.err, self.hook, self.returncode = err, hook, None

    def communicate(self, timeout=None):
        if self.hook:
            self.hook()
        if self.returncode is None:
            self.returncode = 0 if self.out else 1
        return self.out, self.err

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9

    terminate = kill

    def wait(self, timeout=None):
        return self.returncode


class _Pipe:
    def __init__(self, dead, data=b""):
        self.dead, self.lines = dead, data.splitlines(True)

    def read(self, n=-1):
        self.dead.wait(5)
        return b""

    def readline(self):
        if self.lines:
            return self.lines.pop(0)
        self.dead.wait(5)
        return b""


class _StreamProc:
    """An rtl_sdr stream: runs until killed (block) or has already died."""

    def __init__(self, err=b"", block=False):
        import threading
        self.dead = threading.Event()
        self.returncode = None
        if not block:
            self.dead.set()
            self.returncode = 1
        self.stdout, self.stderr = _Pipe(self.dead), _Pipe(self.dead, err)

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9
        self.dead.set()

    terminate = kill

    def wait(self, timeout=None):
        return self.returncode


def _share_checks(ck):
    saved_rtl, saved_tool = B._RTL, B.tool
    B.tool = lambda name: "/usr/bin/" + name
    n_ism = len(B.chunks("ism"))

    def sweep(stub):
        B._RTL = stub
        return B.Sweeper("ism", "room", fake=False, delay=0).run()
    try:
        st = _StubRtl(busy_by="sdr")
        sw = sweep(st)
        ck("share: busy -> no launch, no claim, 'SDR busy: held by sdr'",
           sw.state == "error" and sw.err == "SDR busy: held by sdr" and sw.busy == "sdr"
           and st.log == ["status"])
        st = _StubRtl(claim_who="sdr")
        sw = sweep(st)
        ck("share: claim lost to the sdr app -> backs off, no launch",
           sw.state == "error" and sw.busy == "sdr" and "spawn" not in st.log)
        st = _StubRtl(present=False)
        sw = sweep(st)
        ck("share: unplugged -> 'plug it in', no claim", sw.err == B.NO_DONGLE
           and st.log == ["status"])

        # claims nest in rtlsdr: a run that starts while an older one still
        # holds the dongle must take over that claim, not claim a second time
        st = _StubRtl()
        B._RTL = st
        B._HOLD["by"] = None
        old_run, new_run = object(), object()
        B.sdr_acquire(old_run, fake=False)
        B.sdr_acquire(new_run, fake=False)
        B.sdr_release(old_run)
        B.sdr_release(new_run)
        ck("share: hand-over keeps one claim and one release",
           sum(1 for x in st.log if x.startswith("claim")) == 1
           and st.log.count("release") == 1 and B._HOLD["by"] is None)

        st = _StubRtl(make=lambda argv, **kw: _PowerProc(argv))
        sw = sweep(st)
        ck("share: status -> claim -> one spawn per chunk -> release last (once)",
           sw.state == "done" and st.log[:3] == ["status", "claim:bugsweep", "spawn"]
           and st.log.count("spawn") == n_ism and st.log[-1] == "release"
           and st.log.count("release") == 1)
        ck("share: every rtl_power reaped before the release",
           st.log.count("kill") >= n_ism and st.log.index("release") > max(
               i for i, x in enumerate(st.log) if x == "kill"))

        box = {}
        st = _StubRtl(make=lambda argv, **kw: _PowerProc(argv, hook=lambda: box["sw"].cancel()))
        B._RTL = st
        box["sw"] = sw = B.Sweeper("ism", "room", fake=False, delay=0)
        sw.run()
        ck("share: esc mid-chunk kills the tool, then releases, launches nothing more",
           sw.state == "cancelled" and st.log.count("spawn") == 1
           and st.log.count("release") == 1 and st.log.index("kill") < st.log.index("release"))

        st = _StubRtl(make=lambda argv, **kw: _PowerProc(
            argv, err="usb_claim_interface error -6\n", empty=True))
        sw = sweep(st)
        ck("share: tool error -> worded via classify_error, released, no retry",
           sw.state == "error" and sw.err.startswith("SDR busy") and st.log.count("spawn") == 1
           and st.log[-1] == "release")
        st = _StubRtl(make=lambda argv, **kw: _PowerProc(argv, err="[R82XX] PLL not locked!\n"))
        sw = sweep(st)
        ck("share: PLL not locked -> finished, warns to run install-driver.sh",
           sw.state == "done" and "install-driver.sh" in sw.warn)

        # locate
        st = _StubRtl(make=lambda argv, **kw: _StreamProc(block=True))
        B._RTL = st
        loc = B.Locator(433.92e6, fake=False).start()
        ck("locate: status -> claim -> spawn", st.log == ["status", "claim:bugsweep", "spawn"])
        loc.set_gain(20)
        ck("locate: gain change restarts the stream without letting go",
           "release" not in st.log and st.log.count("spawn") == 2)
        loc.stop()
        ck("locate: esc kills the stream, then releases", st.log[-2:] == ["kill", "release"])
        st = _StubRtl(busy_by="sonify")
        B._RTL = st
        loc = B.Locator(433.92e6, fake=False).start()
        ck("locate: busy -> no launch, 'held by sonify', no readings",
           loc.busy == "sonify" and "spawn" not in st.log and loc.read() is None)
        st = _StubRtl(make=lambda argv, **kw: _StreamProc(err=b"usb_claim_interface error -6\n"))
        B._RTL = st
        loc = B.Locator(433.92e6, fake=False).start()
        t0 = time.time()
        while "release" not in st.log and time.time() - t0 < 3:
            time.sleep(0.05)
        ck("locate: stream dies -> error shown, dongle released",
           loc.err.startswith("SDR busy") and st.log[-1] == "release")
        loc.stop()

        B._RTL = None
        ck("share: old device without rtlsdr -> no gate, old wording",
           B.sdr_acquire("old", fake=False) == ("", None)
           and B.classify_error("usb_claim_interface error -6\n") == "SDR busy or unplugged")
        B.sdr_release("old")
    finally:
        B._RTL, B.tool = saved_rtl, saved_tool
        B._HOLD["by"] = None
        del B._OWN[:]


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    # --- CSV parser
    f, d = B.parse_csv(SAMPLE_CSV, notch=False)
    ck("csv: junk/stray lines skipped, nan/-inf dropped", len(f) == 8 + 6 + 2 and np.isfinite(d).all())
    ck("csv: duplicate last bin dropped (8 per 200k/25k row)",
       len([x for x in f if 433.0e6 <= x < 433.2e6]) == 8)
    ck("csv: bin centres at lo + step*(i+.5)", abs(f[0] - 433012500) < 1)
    ck("csv: sorted by freq", bool(np.all(np.diff(f) >= 0)))
    ck("csv: carrier at 433.0625 MHz is the max",
       abs(f[int(np.argmax(d))] - 433062500) < 1 and abs(d.max() + 12.5) < 1e-6)
    fn, dn = B.parse_csv(SAMPLE_CSV, notch=True)
    k = int(np.argmin(np.abs(fn - 433112500)))      # row 1 centre bin (index 4 of 8)
    ck("csv: notch replaces each hop's centre bin with its +-2 neighbours' mean",
       abs(dn[k] - (-12.5 - 40.7 - 41.2 - 40.0) / 4) < 1e-6)
    ck("csv: empty / garbage input -> empty arrays",
       B.parse_csv("")[0].size == 0 and B.parse_csv("a,b,c\nnope")[0].size == 0)
    g = B.to_grid(f, d, 433.0e6, 433.4e6, 50e3)
    ck("grid: 8 cells, max-pooled, carrier kept", len(g) == 8 and abs(g[1] + 12.5) < 1e-6)
    g2 = B.to_grid(np.array([433.01e6, 433.39e6]), np.array([-40.0, -50.0]), 433.0e6, 433.4e6, 50e3)
    ck("grid: gaps interpolated", np.isfinite(g2).all() and -50 <= g2[4] <= -40)
    ck("grid: no points -> all NaN", np.isnan(B.to_grid([], [], 1e6, 2e6, 1e5)).all())

    # --- fake CSV round-trips through the parser
    fc = B.fake_csv(430e6, 440e6, 25e3, "room")
    ff, fd = B.parse_csv(fc)
    gg = B.to_grid(ff, fd, 430e6, 440e6, 25e3)
    pk = B.grid_freqs(430e6, 440e6, 25e3)[int(np.argmax(gg))]
    ck("fake csv: parses, 433.92 bug is the peak", abs(pk - 433.92e6) < 60e3)

    # --- runs / clustering
    m = np.zeros(30, bool)
    m[[2, 3, 4, 6, 15, 16, 29]] = True
    ck("runs: merge across small gap, split far ones",
       B.find_runs(m, gap=3) == [(2, 6), (15, 16), (29, 29)])
    ck("runs: gap 1 keeps them apart", B.find_runs(m, gap=1)[:2] == [(2, 4), (6, 6)])
    ck("runs: empty mask", B.find_runs(np.zeros(5, bool)) == [])

    # --- smoothing keeps a 1-bin carrier within 3 dB
    x = np.full(21, -45.0)
    x[10] = -15.0
    ck("smooth: 1-bin carrier loses <= 3.1 dB", B.smooth_db(x)[10] > -18.1)
    ck("dilate: +-2 max-hold", list(B.dilate(np.array([0, 0, 0, 9, 0, 0, 0, 0.]), 2)) ==
       [0, 9, 9, 9, 9, 9, 0, 0])

    # --- diff on synthetic arrays (UHF band, 25 kHz)
    f0, f1, bn = 400e6, 440e6, 25e3
    base = _synth(f0, f1, bn, [(410.0, 25, 3), (425.0, 10, 1)], seed=1)
    room = _synth(f0, f1, bn, [(410.0, 26, 3),           # common: cancels
                               (425.0, 23, 1),           # +13 over a weak baseline carrier
                               (433.92, 30, 3),          # room-only bug
                               (433.92 + 0.075, 29, 1),  # same bug's skirt -> one cluster
                               (436.5, 15, 3)], seed=2)  # 15 over floor: below ALERT
    rs = {"preset": "t", "bands": [_band(f0, f1, bn, room)]}
    bs = {"preset": "t", "bands": [_band(f0, f1, bn, base)]}
    lvl, sus, info = B.analyze(rs, bs, diff_db=10, alert_db=20)
    fr = [round(s["f"] / 1e6, 2) for s in sus]
    ck("diff: baseline used", info["baseline"] is True)
    ck("diff: ALERT overall", lvl == "ALERT")
    ck("diff: 433.92 bug found, ranked first, ALERT", fr and abs(fr[0] - 433.92) < 0.1
       and sus[0]["level"] == "ALERT" and sus[0]["excess"] >= 20)
    ck("diff: bug + its skirt merged into one cluster",
       sum(1 for v in fr if abs(v - 433.95) < 0.2) == 1)
    ck("diff: common 410 carrier cancelled", not any(abs(v - 410.0) < 0.2 for v in fr))
    s425 = [s for s in sus if abs(s["f"] / 1e6 - 425.0) < 0.1]
    ck("diff: +13 over baseline is SUSPECT not ALERT", s425 and s425[0]["level"] == "SUSPECT")
    s436 = [s for s in sus if abs(s["f"] / 1e6 - 436.5) < 0.1]
    ck("diff: 15 dB room-only carrier SUSPECT", s436 and s436[0]["level"] == "SUSPECT")
    ck("diff: identical sweeps -> CLEAR",
       B.analyze(bs, bs, diff_db=10, alert_db=20)[0] == "CLEAR")
    quiet = {"preset": "t", "bands": [_band(f0, f1, bn, _synth(f0, f1, bn, [], seed=6))]}
    loud = {"preset": "t", "bands": [_band(f0, f1, bn, _synth(f0, f1, bn, [(415.0, 30, 3)], seed=7))]}
    ck("diff: baseline-only carrier ignored", B.analyze(quiet, loud)[0] == "CLEAR")
    bad = {"preset": "other", "bands": bs["bands"]}
    ck("diff: mismatched baseline ignored with a note",
       B.analyze(rs, bad)[2]["baseline"] is False and "ignored" in B.analyze(rs, bad)[2]["note"])

    # --- broadcast bands need the extra margin
    f0, f1, bn = 88e6, 108e6, 50e3
    fb = _synth(f0, f1, bn, [(98.1, 28, 3)], seed=3)
    fr_ = _synth(f0, f1, bn, [(98.1, 41, 3), (99.9, 32, 3)], seed=4)
    lv, su, _ = B.analyze({"preset": "f", "bands": [_band(f0, f1, bn, fr_)]},
                          {"preset": "f", "bands": [_band(f0, f1, bn, fb)]},
                          diff_db=10, alert_db=20)
    ck("bcast: station +13 louder (window) is not a suspect",
       not any(abs(s["f"] / 1e6 - 98.1) < 0.2 for s in su))
    s999 = [s for s in su if abs(s["f"] / 1e6 - 99.9) < 0.2]
    ck("bcast: FM bug +32 (room-only) is a suspect", bool(s999))
    ck("bcast: FM-band ALERT needs alert+extra (32 >= 26)",
       s999 and s999[0]["level"] == "ALERT")

    # --- no-baseline fallback
    lv0, su0, inf0 = B.analyze({"preset": "f", "bands": [_band(f0, f1, bn, fr_)]}, None)
    ck("no baseline: note says weaker evidence", "weaker" in inf0["note"] and not inf0["baseline"])
    ck("no baseline: never ALERT", lv0 != "ALERT" and all(s["level"] != "ALERT" for s in su0))
    ck("no baseline: FM-band carriers listed as known, not flagged",
       su0 and all(s["known"] and s["level"] == "CLEAR" for s in su0))
    f0, f1, bn = 300e6, 340e6, 25e3
    lv1, su1, _ = B.analyze({"preset": "u", "bands": [_band(f0, f1, bn,
                            _synth(f0, f1, bn, [(315.0, 25, 1), (330.0, 9, 1)], seed=5))]}, None)
    ck("no baseline: strong 315 carrier SUSPECT, weak one not",
       lv1 == "SUSPECT" and len([s for s in su1 if not s["known"]]) == 1
       and abs(su1[0]["f"] / 1e6 - 315.0) < 0.05)

    # --- the Zero's own comb (~882.40 kHz multiples across VHF)
    f0, f1, bn = 130e6, 180e6, 25e3
    teeth = [(160 * 0.8824, 25, 1), (170 * 0.8824, 25, 1)]      # 141.184, 150.008
    rc = _synth(f0, f1, bn, teeth + [(151.0, 25, 1)], seed=6)
    bc = _synth(f0, f1, bn, teeth, seed=7)
    _, suc, _ = B.analyze({"preset": "v", "bands": [_band(f0, f1, bn, rc)]}, None,
                          comb_hz=882.4e3)
    own = [s for s in suc if s["known"]]
    ck("self comb: no baseline -> Zero's own carriers listed as known, not flagged",
       len(own) == 2 and all(s["level"] == "CLEAR" and "own noise" in s["label"] for s in own))
    ck("self comb: an off-comb carrier is still SUSPECT",
       [round(s["f"] / 1e6, 1) for s in suc if not s["known"]] == [151.0]
       and suc[0]["level"] == "SUSPECT")
    _, sucb, _ = B.analyze({"preset": "v", "bands": [_band(f0, f1, bn, rc)]},
                           {"preset": "v", "bands": [_band(f0, f1, bn, bc)]})
    ck("self comb: with a baseline the comb cancels, the bug stays",
       [round(s["f"] / 1e6, 1) for s in sucb] == [151.0])
    ck("self comb: outside VHF or on coarse bins it is not excused",
       not B.on_self_comb(400 * 0.8824e6, 25e3, 25e3, 882.4e3)
       and not B.on_self_comb(150.008e6, 100e3, 100e3, 882.4e3)
       and B.on_self_comb(150.008e6, 25e3, 25e3, 882.4e3))

    # --- band hints
    h = B.band_hint
    ck("hint: 433.92 -> 433 ISM, bug band", h(433.92e6)["label"].startswith("433") and h(433.92e6)["bug"])
    ck("hint: 98.1 -> FM bcast, bcast+bug", h(98.1e6)["bcast"] and h(98.1e6)["bug"])
    ck("hint: 836 -> cell uplink: your phone", h(836.5e6)["phone"] and "phone" in h(836.5e6)["label"])
    ck("hint: 881 -> tower", h(881.5e6)["bcast"] and not h(881.5e6)["bug"])
    ck("hint: NOAA beats the VHF bug band", h(162.55e6)["label"] == "NOAA weather")
    ck("hint: 1258 -> 1.2 GHz video bug", "video" in h(1258e6)["label"])
    ck("hint: 1090 -> ADS-B", "ADS-B" in h(1090e6)["label"])
    ck("hint: unallocated -> unknown", h(250e6)["label"] == "unknown carrier")
    bugm, bcm = B._hint_flags(np.array([98.1e6, 162.5e6, 433.9e6, 250e6]))
    ck("hint: vectorised flags match", list(bugm) == [True, False, True, False]
       and list(bcm) == [True, True, False, False])

    # --- persistence
    ss = [{"f": 433.92e6, "width": 50e3}, {"f": 915.0e6, "width": 50e3}]
    B.mark_seen(ss, [[433.95e6], [433.90e6, 300e6]])
    ck("seen: continuous bug 3/3, intermittent 1/3",
       ss[0]["seen"] == 3 and ss[1]["seen"] == 1 and ss[0]["sweeps"] == 3)

    # --- watch: passes add up
    wt = B.Watcher("bugs", B.sweep_sync("bugs", "baseline", fake=True).result, fake=True)
    news = []
    for i in range(6):
        news.append(wt.add(B.Sweeper("bugs", "room", fake=True, delay=0, n=i).run().result))

    def at(mhz):
        return next((x for x in wt.found if abs(x["f"] - mhz * 1e6) < 2e5), None)
    ck("watch: one sweep misses the bursty bug", not any(abs(x["f"] - 315e6) < 2e5 for x in news[0]))
    ck("watch: a later pass catches it, once as new",
       [sum(abs(x["f"] - 315e6) < 2e5 for x in n) for n in news] == [0, 1, 0, 0, 0, 0])
    ck("watch: it's still listed after it goes quiet, as bursts",
       at(315) and at(315)["hits"] == [2, 5] and B.pattern(at(315)) == "bursts")
    ck("watch: the steady bug is seen every pass",
       at(433.92)["seen"] == at(433.92)["sweeps"] == 6 and B.pattern(at(433.92)) == "steady")
    ck("watch: passes of one bug never split it in two",
       sum(abs(x["f"] - 433.92e6) < 2e5 for x in wt.found) == 1)
    ck("watch: a wide video bug stays one entry, heard every pass",
       [x["seen"] for x in wt.found if 1250e6 < x["f"] < 1266e6] == [6])
    ck("watch: results have the single-sweep shape", wt.result()["level"] == "ALERT"
       and set(wt.result()) == {"level", "suspects", "info", "preset", "gain", "base_t"})
    ck("watch: no word on a pattern before 3 passes", B.pattern({"seen": 1, "sweeps": 2}) == "")

    # --- locate measurement on synthetic I/Q
    n = B.LOC_NFFT * B.LOC_FRAMES
    t = np.arange(n) / B.LOC_RATE
    rng = np.random.RandomState(9)

    def iq(amp):
        z = amp * np.exp(2j * np.pi * B.LOC_OFFSET * t) + 0.02 * (rng.randn(n) + 1j * rng.randn(n))
        out = np.empty(2 * n, np.uint8)
        out[0::2] = np.clip(np.round(z.real * 127.5 + 127.5), 0, 255)
        out[1::2] = np.clip(np.round(z.imag * 127.5 + 127.5), 0, 255)
        return out.tobytes()
    weak, strong = B.measure_iq(iq(0.05)), B.measure_iq(iq(0.4))
    ck("locate: carrier well above floor", weak and weak["snr"] > 15)
    ck("locate: 8x amplitude ~ +18 dB", strong and abs((strong["level"] - weak["level"]) - 18.06) < 1.5)
    ck("locate: no clipping at sane levels", strong["clip"] < 0.01)
    ck("locate: clipping detected when pegged", B.measure_iq(iq(1.5))["clip"] > 0.05)
    tr = B.Trend()
    for v in [-40] * 10 + [-36, -32, -28]:
        w = tr.push(v)
    ck("trend: rising -> warmer", w == "warmer")
    for v in [-45] * 4:
        w = tr.push(v)
    ck("trend: falling -> colder", w == "colder")

    # --- commands
    cmd = B.rtl_power_cmd(300e6, 500e6, 25e3, 30)
    ck("cmd: rtl_power single-shot sweep line",
       cmd == ["rtl_power", "-f", "300000000:500000000:25000", "-g", "30", "-i", "1",
               "-c", "20%", "-1", "-"])
    saved_rtl = B._RTL
    B._RTL = _StubRtl()
    try:
        ck("error: usb_claim_interface -> SDR busy (via rtlsdr.classify_error)",
           B.classify_error("usb_claim_interface error -6\n").startswith("SDR busy"))
        ck("error: no device -> plug it in",
           B.classify_error("No supported devices found.\n") == B.NO_DONGLE)
        ck("error: PLL not locked -> install-driver.sh hint",
           "install-driver.sh" in B.classify_error("[R82XX] PLL not locked!\n"))
        ck("error: unknown failure keeps the tool's last line",
           B.classify_error("weird\nsegfault here\n", 139) == "rtl_power failed: segfault here")
    finally:
        B._RTL = saved_rtl
    ck("chunks: tile each band's grid exactly",
       all(sum(B.grid_size(c["f0"], c["f1"], c["bin"]) for c in B.chunks(p) if c["band"] == i)
           == B.grid_size(*PB[:3]) for p in B.PRESETS for i, PB in enumerate(B.PRESETS[p]["bands"])))

    # --- dongle sharing, real code path against a stubbed SDK rtlsdr
    _share_checks(ck)

    # --- FAKE gate: a full sample sweep + locate never shells out
    import subprocess
    calls = []
    saved = (subprocess.Popen, subprocess.run, subprocess.call, subprocess.check_output, os.system)

    def trap(*a, **k):
        calls.append(a[0] if a else k)
        raise AssertionError("shelled out in FAKE mode")
    subprocess.Popen = subprocess.run = subprocess.call = subprocess.check_output = trap
    os.system = trap
    gate_stub, saved_rtl = _StubRtl(), B._RTL
    B._RTL = gate_stub
    try:
        os.environ["BUGSWEEP_SAMPLE_BUSY"] = "sdr"
        bz = B.sweep_sync("bugs", "room")
        bl = B.Locator(433.92e6).start()
        ck("fake busy: sample 'held by sdr' -> error screen, no sweep",
           bz.state == "error" and bz.busy == "sdr" and bz.err == "SDR busy: held by sdr"
           and bl.busy == "sdr" and bl.read() is None)
        bl.stop()
        os.environ.pop("BUGSWEEP_SAMPLE_BUSY")
        ck("headless: mode is sample", B.mode() == "sample")
        sb = B.sweep_sync("bugs", "baseline")
        sr = B.sweep_sync("bugs", "room")
        lvl, sus, info = B.analyze(sr.result, sb.result)
        ck("fake: sweeps finish", sb.state == "done" and sr.state == "done")
        ck("fake: sample room ALERT with 433 + video bugs",
           lvl == "ALERT" and any("433" in s["label"] for s in sus)
           and any("video" in s["label"] for s in sus))
        ck("fake: hallway-only and shared carriers don't show",
           not any(abs(s["f"] / 1e6 - v) < 0.3 for s in sus for v in (162.0, 480.0, 98.1)))
        loc = B.Locator(433.92e6).start()
        ck("fake: locate reads", loc.read() is not None)
        loc.stop()
        ck("fake gate: no subprocess / os.system calls", not calls)
        ck("fake gate: rtlsdr never asked (no status/claim/release/spawn)", not gate_stub.log)
    finally:
        os.environ.pop("BUGSWEEP_SAMPLE_BUSY", None)
        B._RTL = saved_rtl
        (subprocess.Popen, subprocess.run, subprocess.call, subprocess.check_output,
         os.system) = saved

    # --- baseline store round-trip (sample mode writes to a temp dir)
    os.environ["BUGSWEEP_DATA"] = os.path.join(B.tempfile.gettempdir(),
                                               "bugsweep-selftest-%d" % os.getpid())
    try:
        p = B.save_baseline(sb.result)
        lb = B.load_baseline("bugs")
        ck("store: baseline saved small + reloads", lb is not None and os.path.getsize(p) < 200_000
           and B._bands_match(sr.result, lb))
        ck("store: reloaded baseline gives the same verdict",
           B.analyze(sr.result, lb)[0] == lvl)
        ck("store: missing preset -> None", B.load_baseline("full") is None)
    finally:
        import shutil
        shutil.rmtree(os.environ.pop("BUGSWEEP_DATA"), ignore_errors=True)

    _ultra_checks(ck)

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


def _ultra_checks(ck):
    """The ultrasonic analyzer on synthetic rooms, the capture command, the
    FAKE gate and the log/ignore stores. Nothing touches the microphone."""
    def run(seconds, an, **kw):
        for i in range(int(seconds * 10)):
            an.feed(U.synth(0.1, t0=i * 0.1, **kw))
        return an

    hits = []
    an = run(22, U.Analyzer(on_hit=hits.append))
    fl = an.floor_dbfs()
    done = an.close_all()
    by = {round(h["freq"] / 100.0) * 100: h for h in done}
    ck("ultra: floor tracks the room (-100 dBFS synthetic)", fl is not None and abs(fl + 100) < 1.5)
    ck("ultra: pulsed 18.6 kHz beacon found, period 2.0 s",
       18600 in by and by[18600]["pattern"] == "pulsed 2.0s" and abs(by[18600]["freq"] - 18600) < 5)
    ck("ultra: weak steady 21 kHz tone (20 dB over the floor) found",
       21000 in by and by[21000]["pattern"] == "steady")
    ck("ultra: 3-pitch burst flagged multi-tone",
       all(f in by and by[f]["pattern"] == "multi-tone" for f in (19200, 19500, 19800)))
    ck("ultra: each track alerts once (3 tones + 2 bursts 12 s apart = 8)",
       len(hits) == 8 and len({h["id"] for h in hits}) == 8)
    quiet = []
    run(60, U.Analyzer(on_hit=quiet.append), beacon=False, steady=False, burst=False, seed=11)
    ck("ultra: 60 s of noise alone, no hits", not quiet)
    ign = []
    run(10, U.Analyzer(ignored=[18610.0], on_hit=ign.append), steady=False, burst=False)
    ck("ultra: an ignored pitch never alerts", not ign)
    # a 50 ms click at 19 kHz and a loud 15 kHz tone below the band: neither is a hit
    import numpy as _np
    an2, clicks = U.Analyzer(on_hit=None), []
    an2.on_hit = clicks.append
    for i in range(40):
        x = U.synth(0.1, t0=i * 0.1, beacon=False, steady=False, burst=False)
        t = i * 0.1 + _np.arange(len(x)) / U.RATE
        x += 0.01 * _np.sin(2 * _np.pi * 15000 * t)
        if i == 20:
            x[:int(0.05 * U.RATE)] += 0.01 * _np.sin(2 * _np.pi * 19000 * t[:int(0.05 * U.RATE)])
        an2.feed(x.astype(_np.float32))
    ck("ultra: a 50 ms click and a tone below 16 kHz are not hits", not clicks)
    # capture command: raw s16 mono 48k, --raw so pw-record writes PCM to stdout
    saved_which = U.shutil.which
    try:
        U.shutil.which = lambda n: "/usr/bin/" + n
        c = U.capture_cmd()
        ck("ultra: capture is pw-record --raw s16 48 kHz mono to stdout",
           c[:2] == ["pw-record", "--raw"] and "48000" in c and c[-1] == "-")
        U.shutil.which = lambda n: "/usr/bin/arecord" if n == "arecord" else None
        c = U.capture_cmd()
        ck("ultra: falls back to arecord raw", c[0] == "arecord" and "raw" in c)
    finally:
        U.shutil.which = saved_which
    # FAKE listener never shells out
    import subprocess
    calls, saved = [], subprocess.Popen

    def trap(*a, **k):
        calls.append(a)
        raise AssertionError("shelled out in FAKE mode")
    subprocess.Popen = trap
    try:
        ls = U.Listener().start()
        time.sleep(0.5)
        st = ls.status(cols=40)
        ls.stop()
        ck("ultra fake: listener runs, no subprocess",
           not calls and not st["err"] and st["frames"] > 0 and len(st["cols"]) == 40)
    finally:
        subprocess.Popen = saved
    # stores
    os.environ["BUGSWEEP_DATA"] = os.path.join(B.tempfile.gettempdir(),
                                               "bugsweep-ultra-%d" % os.getpid())
    try:
        U.save_ignored([19000.04, 18500])
        ls = U.Listener()
        ls._append([dict(by[18600])])
        ck("ultra store: ignore list + log round-trip",
           U.load_ignored() == [18500.0, 19000.0] and len(U.load_log()) == 1
           and U.load_log()[0]["pattern"] == "pulsed 2.0s" and "id" not in U.load_log()[0])
        with open(U.log_path(), "a") as f:
            f.write('{"freq": 1850\n')                 # a truncated write
        ls._append([dict(by[18600])])
        ck("ultra store: one bad log line doesn't empty the history", len(U.load_log()) == 2)
        with open(B.baseline_path("wide"), "w") as f:
            f.write("[1, 2]")
        ck("baseline: non-object JSON is ignored", B.load_baseline("wide") is None)
    finally:
        import shutil
        shutil.rmtree(os.environ.pop("BUGSWEEP_DATA"), ignore_errors=True)


def _jsonable(s):
    return {k: v for k, v in s.items()}


def main():
    args = sys.argv[1:]
    cmd = args[0] if args else ""
    try:
        if cmd == "state":
            d = {"ok": True, "mode": B.mode(), "gain": B.setting_gain(),
                 "diff_db": B.setting_diff(), "alert_db": B.setting_alert(),
                 "notch": B.setting_notch(), "data_dir": B.data_dir(),
                 "rtl_power": None if B.mode() == "sample" else B.tool("rtl_power"),
                 "rtl_sdr": None if B.mode() == "sample" else B.tool("rtl_sdr"),
                 "sdr": B.sdr_state(), "presets": {}}
            for p in B.PRESET_ORDER:
                bl = B.load_baseline(p)
                d["presets"][p] = {
                    "summary": B.preset_summary(p), "est_s": round(B.est_seconds(p), 1),
                    "commands": [" ".join(B.rtl_power_cmd(c["f0"], c["f1"], c["bin"],
                                                          B.setting_gain()))
                                 for c in B.chunks(p)],
                    "baseline": None if not bl else {
                        "age": B.fmt_age(time.time() - bl["t"]), "gain": bl.get("gain")}}
            d["ultrasonic"] = {"capture": U.tool_name(), "rate": U.RATE,
                               "band_hz": [U.F_LO, U.F_HI], "ignored": U.load_ignored(),
                               "log": U.log_path(), "logged": len(U.load_log(100000))}
        elif cmd == "sweep":
            rest = [a for a in args[1:] if not a.startswith("--")]
            preset = rest[0] if rest else "bugs"
            if preset not in B.PRESETS:
                raise ValueError("unknown preset %r (%s)" % (preset, ", ".join(B.PRESET_ORDER)))
            as_base = "--baseline" in args
            t0 = time.time()
            sw = B.sweep_sync(preset, "baseline" if as_base else "room")
            if sw.state != "done":
                d = {"ok": False, "mode": B.mode(), "error": sw.err or sw.state,
                     "busy_by": sw.busy, "commands": sw.cmds}
            elif as_base:
                d = {"ok": True, "mode": B.mode(), "saved": B.save_baseline(sw.result),
                     "preset": preset, "seconds": round(time.time() - t0, 1),
                     "commands": sw.cmds}
            else:
                bl = B.load_baseline(preset)
                lvl, sus, info = B.analyze(sw.result, bl)
                d = {"ok": True, "mode": B.mode(), "preset": preset, "level": lvl,
                     "note": info["note"], "baseline": info["baseline"],
                     "baseline_age": B.fmt_age(time.time() - bl["t"]) if bl else None,
                     "seconds": round(time.time() - t0, 1), "commands": sw.cmds,
                     "suspects": [_jsonable(s) for s in sus]}
        elif cmd == "ultrasonic":
            secs = float(args[1]) if len(args) > 1 else 10.0
            st, ls = U.listen_sync(secs)
            d = {"ok": not st["err"], "mode": B.mode(), "capture": U.tool_name(),
                 "seconds": secs, "error": st["err"] or None,
                 "floor_dbfs": None if st["floor"] is None else round(st["floor"], 1),
                 "frames": st["frames"],
                 "hits": [{k: v for k, v in h.items() if k != "id"}
                          for h in ls.status()["hits"]]}
        elif cmd == "ultralog":
            d = {"ok": True, "log": U.log_path(), "hits": U.load_log()}
        elif cmd == "selftest":
            d = _selftest()
        else:
            d = {"ok": False, "error": "usage: cli.py state|sweep [preset] [--baseline]|"
                                       "ultrasonic [seconds]|ultralog|selftest"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d, default=lambda o: o.tolist() if hasattr(o, "tolist") else str(o)))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
