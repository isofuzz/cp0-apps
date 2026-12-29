#!/usr/bin/env python3
"""sdr headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/sdr/main.py (dongle detect, the spectrum sweep
reader, the 433 and ADS-B decoders). main.py is imported but main() is not run.
Prints one JSON object and exits non-zero on failure.

    cp0-spectrum state                 # dongle / hackrf present? + the modes and bands
    cp0-spectrum spectrum [--band N]   # one normalised sweep of a band (peak freq/dB)
    cp0-spectrum sensors               # decoded 433 ISM devices (newest reading each)
    cp0-spectrum planes                # aircraft seen via ADS-B (icao/callsign/msgs)
    cp0-spectrum wide [--band N]       # one HackRF sweep of a wide band (to 6 GHz)
    cp0-spectrum captures              # recorded I/Q files in ~/captures
    cp0-spectrum selftest              # headless assertions on the decoders + fake data

CP0_HEADLESS=1 and CP0_REAL=1 are forced, so on the device this drives the real
rtl_* tools (rtl_test / rtl_power / rtl_433 / rtl_adsb). On a computer without
the dongle or tools it falls back to FAKE sample data, so `state` and `selftest`
still emit valid JSON. Everything here only receives. Transmitting (replay) is
GUI-only, behind a confirm, on purpose: no script can key up the HackRF.
"""
import argparse
import importlib.util
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")
os.environ.setdefault("CP0_REAL", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)


def _load_app():
    spec = importlib.util.spec_from_file_location("sdr_main", os.path.join(_HERE, "main.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _out(obj):
    print(json.dumps(obj))
    sys.exit(0 if obj.get("ok") else 1)


def cmd_state(_a):
    app = _load_app()
    ok, label = app.detect_dongle()
    hok, hlabel = app.detect_hackrf()
    _out({"ok": True, "dongle": ok, "label": label, "fake": app.FAKE,
          "hackrf": hok, "hackrf_label": hlabel,
          "modes": [name for name, _d in app.MODES],
          "bands": [b["label"] for b in app.BANDS],
          "wide_bands": [b["label"] for b in app.hackrf.WIDE_BANDS]})


def _sweep(app, band_i):
    band = app.BANDS[band_i % len(app.BANDS)]
    r = app.SpectrumReader(band)
    r.start()
    for _ in range(4):
        r.poll()
    peak = None
    if r.peak:
        f, db = r.peak
        peak = {"freq_mhz": round(f / 1e6, 3), "db": round(db, 1)}
    cols = int(len(r.cols)) if r.cols is not None else 0
    r.stop()
    return band, peak, cols


def cmd_spectrum(a):
    app = _load_app()
    band, peak, cols = _sweep(app, a.band)
    _out({"ok": True, "band": band["label"],
          "f0_mhz": band["f0"] / 1e6, "f1_mhz": band["f1"] / 1e6,
          "columns": cols, "peak": peak})


def cmd_sensors(_a):
    app = _load_app()
    sr = app.SensorReader()
    sr.start()
    try:
        devs = [{"name": d["name"], "id": d["id"], "reading": d["reading"],
                 "count": d["count"]} for d in sr.sorted_devs()]
    finally:
        sr.stop()
    _out({"ok": True, "count": len(devs), "devices": devs})


def cmd_planes(_a):
    app = _load_app()
    pr = app.PlaneReader()
    pr.start()
    try:
        planes = [{"icao": p["icao"], "call": p["call"], "count": p["count"]}
                  for p in pr.sorted_planes()]
    finally:
        pr.stop()
    _out({"ok": True, "count": len(planes), "planes": planes})


def cmd_wide(a):
    app = _load_app()
    hok, hlabel = app.detect_hackrf()
    if not hok:
        _out({"ok": False, "error": hlabel})
    band = app.hackrf.WIDE_BANDS[a.band % len(app.hackrf.WIDE_BANDS)]
    sw = app.hackrf.Sweep(band, width=app.SPEC_W)
    sw.start()
    try:
        import time
        for _ in range(30):               # up to ~6 s for the first full sweep
            if sw.poll() and sw.peak:
                break
            time.sleep(0.2)
    finally:
        sw.stop()
    peak = None
    if sw.peak:
        peak = {"freq_mhz": round(sw.peak[0] / 1e6, 3), "db": round(sw.peak[1], 1)}
    _out({"ok": peak is not None, "band": band["label"], "hackrf": hlabel,
          "f0_mhz": band["f0"] / 1e6, "f1_mhz": band["f1"] / 1e6, "peak": peak})


def cmd_captures(_a):
    app = _load_app()
    caps = [{"name": c["name"], "center_mhz": c["center_hz"] / 1e6 if c["center_hz"] else None,
             "rate_hz": c["rate_hz"], "bytes": c["bytes"]} for c in app.hackrf.captures()]
    _out({"ok": True, "count": len(caps), "dir": app.hackrf.CAP_DIR, "captures": caps})


def cmd_selftest(_a):
    """Headless assertions on dongle detect, the sweep normalisation, the 433 +
    ADS-B decoders and the fake sample layer (the parts the GUI and CLI share)."""
    os.environ["CP0_FAKE"] = "1"
    app = _load_app()
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    ck("fake mode is on", app.FAKE)
    ok, label = app.detect_dongle()
    ck("fake dongle detects", ok and "rtl" in label)
    ck("mhz format", app.mhz(433_920_000) == "433.92 MHz")

    # --- spectrum sweep: a finished sweep normalises to 0..1 with a real peak
    band, peak, cols = _sweep(app, 2)   # 433 ism
    ck("sweep fills all columns", cols == app.SPEC_W)
    ck("sweep has a peak", peak is not None and "freq_mhz" in peak)
    r = app.SpectrumReader(app.BANDS[2])
    r.start()
    r.poll()
    ck("cols normalised 0..1", r.cols is not None
       and float(r.cols.min()) >= 0.0 and float(r.cols.max()) <= 1.0)
    r.stop()

    # --- 433: fake decodes a handful of ISM devices with readings
    sr = app.SensorReader()
    sr.start()
    devs = sr.sorted_devs()
    sr.stop()
    ck("433 fake devices", len(devs) >= 3)
    ck("433 device shape", all({"name", "id", "reading", "count"} <= set(d) for d in devs))
    ck("summarize_433 temp+humidity",
       app.rtlsdr.summarize_433({"temperature_C": 21.3, "humidity": 48}) == "21.3C  48%")

    # --- planes: fake aircraft + the real ADS-B callsign decoder
    pr = app.PlaneReader()
    pr.start()
    planes = pr.sorted_planes()
    pr.stop()
    ck("adsb fake planes", len(planes) >= 3)
    ck("adsb ranked by count",
       [p["count"] for p in planes] == sorted((p["count"] for p in planes), reverse=True))
    # a real DF17 identification frame -> callsign "KLM1023 "
    msg = bytes.fromhex("8D4840D6202CC371C32CE0576098")
    ck("callsign decode", app.rtlsdr._callsign(msg) == "KLM1023")

    # --- hackrf: detect, the wide reader feeds the waterfall, record/replay plumbing
    hok, hlabel = app.detect_hackrf()
    ck("fake hackrf detects", hok and "hackrf" in hlabel)
    ck("hackrf modes listed", all(m in [n for n, _d in app.MODES] for m in app.HACKRF_MODES))
    for m in app.HACKRF_MODES:
        ck("help + raw for " + m, m in app.HELP and m in app.RAW)
    wr = app.WideReader(app.hackrf.WIDE_BANDS[6])
    wr.start()
    wr.poll()
    ck("wide fills columns", wr.cols is not None and len(wr.cols) == app.SPEC_W)
    ck("wide peak in 2.4 GHz", wr.peak is not None and 2400e6 <= wr.peak[0] <= 2483e6)
    ck("wide history scrolled", len(wr.view.history) >= 2)
    wr.stop()
    ck("rec size 2 Msps 2 s = 8 MB", app.rec_bytes(2_000_000, 2) == 8_000_000)
    ck("human bytes", app.human_bytes(8_000_000) == "7.6 MB")
    ck("tx gains within 0..47", all(0 <= g <= 47 for g in app.TX_GAINS))
    ck("loop is capped", 0 < app.LOOP_MAX_S <= 120)

    # --- ships: the AIS decoder against messages decoded independently (pyais)
    ais, sonde, wh = app.ais, app.sonde, app.sonde.WH
    for m in (ais.NAME, sonde.NAME):
        ck("mode listed + help: " + m, m in [n for n, _d in app.MODES] and m in app.HELP and m in app.RAW)
    msgs = ais.decode(ais.SAMPLE)
    first = msgs[0] if msgs else {}
    ck("ais type 1 doc example", first.get("mmsi") == 477553000 and first.get("status") == 5
       and abs(first.get("lat", 0) - 47.582833) < 1e-5 and abs(first.get("lon", 0) + 122.345833) < 1e-5)
    static = [m for m in msgs if m["type"] == 5]
    ck("ais two-part static message", static and static[0].get("name") == "PUGET TRADER"
       and static[0].get("dest") == "TACOMA" and static[0].get("length") == 150)
    ck("ais class B name (type 24)", any(m.get("name") == "MISTRAL" for m in msgs))
    ck("ais bad checksum dropped", not ais.decode([ais.SAMPLE[0][:-2] + "00"]))
    ck("ais ship type names", ais.ship_type(70) == "cargo" and ais.ship_type(37) == "pleasure")
    am = ais.Mode(None)
    for line in ais.SAMPLE:
        am._ingest(line)
    ck("ais merges by vessel", len(am.ships) == 5 and am.ships[367123450].get("name") == "PUGET TRADER"
       and am.ships[367123450].get("speed") == 11.2)

    # --- balloons: the frame parser, the fall estimate, the geometry
    sm = sonde.Mode(None)
    for line in sonde.SAMPLE:
        sm._ingest(line)
    s = sm.sondes.get("S3420571", {})
    ck("sonde frames merged", s.get("frames") == len(sonde.SAMPLE) and s.get("type") == "RS41")
    ck("sonde ignores junk", sm._ingest("IF: 48000") is None and len(sm.sondes) == 1)
    mins = sonde.fall_minutes(12500, 50, -18.0)
    ck("fall estimate 12.5 km at 18 m/s ~18 min", mins is not None and 15 < mins < 22)
    ck("no fall estimate while rising", sonde.fall_minutes(12500, 0, 5.0) is None)
    ck("next launch is HH:MM", len(sonde.next_launch()) == 5)
    km = wh.distance_km(47.6062, -122.3321, 45.5152, -122.6784)        # Seattle -> Portland
    ck("distance Seattle-Portland ~233 km", 228 < km < 238)
    ck("bearing due east", wh.compass(wh.bearing_deg(0, 0, 0, 1)) == "E")
    la, lo = wh.travel(47.0, -122.0, 90.0, 10.0)
    ck("travel 10 km east", abs(wh.distance_km(47.0, -122.0, la, lo) - 10.0) < 0.01)

    # --- settings: FAKE keeps them in memory, never the real ~/.config file
    real_path = app.STATE_PATH
    app.STATE_PATH = "/nonexistent/cp0-sdr-selftest.json"
    try:
        ck("fake save_state in memory", app.save_state({"rds": True}) is True
           and app.load_state().get("rds") is True
           and not os.path.exists(app.STATE_PATH))
    finally:
        app.STATE_PATH = real_path
    # --- scanner: junk scan_names / scan_skip in settings never crash init
    import scanner as _scn
    junk = _scn.Scanner(load=lambda: {"scan_names": [1, 2], "scan_skip": {"a": 1}},
                        save=lambda d: True, speaker=False)
    ck("scanner ignores malformed names/skip", junk.names == {} and junk.skips == set())
    junk2 = _scn.Scanner(load=lambda: {"scan_names": {"462.5625": "frs1", "x": 5},
                                       "scan_skip": ["462.5500", 7]},
                         save=lambda d: True, speaker=False)
    ck("scanner keeps valid entries", junk2.names == {"462.5625": "frs1"}
       and junk2.skips == {"462.5500"})

    os.environ.pop("CP0_FAKE", None)
    passed = sum(1 for c in checks if c["ok"])
    _out({"ok": passed == len(checks), "passed": passed,
          "total": len(checks), "checks": checks})


def main():
    p = argparse.ArgumentParser(prog="cp0-spectrum", description="RTL-SDR + HackRF receive (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state", help="dongle present? + modes/bands")
    sp = sub.add_parser("spectrum", help="one normalised sweep of a band")
    sp.add_argument("--band", type=int, default=2, help="band index (default 2 = 433 ism)")
    sub.add_parser("sensors", help="decoded 433 ISM devices")
    sub.add_parser("planes", help="aircraft via ADS-B")
    wp = sub.add_parser("wide", help="one HackRF sweep of a wide band")
    wp.add_argument("--band", type=int, default=6, help="wide band index (default 6 = 2.4 GHz)")
    sub.add_parser("captures", help="recorded I/Q files")
    sub.add_parser("selftest", help="headless assertions (fake data)")
    a = p.parse_args()
    try:
        {"state": cmd_state, "spectrum": cmd_spectrum, "sensors": cmd_sensors,
         "planes": cmd_planes, "wide": cmd_wide, "captures": cmd_captures,
         "selftest": cmd_selftest}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
