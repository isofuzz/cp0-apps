#!/usr/bin/env python3
"""Headless JSON CLI for the sensors app, following the cp0 CLI convention.

Reuses the Reader class from apps/sensors/main.py (Grove ENV Pro, CO2L, MiCS CO
and DLight over I2C, the built-in IMU and compass over IIO) without running its
main(). Prints one JSON object and exits non-zero on failure.

    cp0-sensors read [--json]     # all detected units' current values; "summary" first
                                  # says what's missing (no ENV Pro -> no room temperature)

CP0_HEADLESS defaults to 1 (no framebuffer), so the Reader serves sample values
(pick which units appear with CP0_FAKE=min|env|full). To read the real sensors on
the device, run with CP0_HEADLESS=0.
"""
import argparse
import importlib.util
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)


def _load_app():
    spec = importlib.util.spec_from_file_location("sensors_main", os.path.join(_HERE, "main.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _summary(r, app):
    """One plain line with the answer first, saying what is missing too."""
    parts = []
    if r.temp is not None:
        src = "ENV Pro" if "env" in r.present else (r.climate_src or "CO2L")
        parts.append("%.1f C, %s%% humidity (%s)" % (r.temp, "%.0f" % r.hum if r.hum is not None else "?", src))
    if r.pres is not None:
        parts.append("%.0f hPa" % r.pres)
    if r.co2 is not None:
        parts.append("CO2 %d ppm" % r.co2)
    if r.co is not None:
        parts.append("CO ~%.0f ppm (relative)" % r.co)
    if r.lux is not None:
        parts.append("%.0f lux" % r.lux)
    if getattr(app, "GROVE_NOTE", None):
        parts.append("Grove: " + app.GROVE_NOTE[0])
    if not ({"env", "co2"} & r.present) and r.temp is None:
        parts.append("no climate Unit on Grove (ENV Pro, ENV III/IV or CO2L), so no room temperature")
    if "light" not in r.present:
        parts.append("no DLight, so no light level")
    parts.append("facing %s (%d deg)" % (app.cardinal(r.heading), round(r.heading)))
    return "; ".join(parts)


def _other_units(r):
    """Grove Units the dashboard doesn't draw (ENV III/IV, ToF, NCIR...): the
    Reader already identified and read them (the "more" page); then a full
    scan adds devices at addresses groveunits doesn't know."""
    import groveunits
    out = []
    names = dict(zip(sorted(r.extra), (n for n, _t in r.unit_rows())))
    for a in sorted(r.extra):
        vals = {k: v for k, v in r.extra_vals.get(a, {}).items()}
        e = groveunits.entry(r.extra[a]) if r.extra[a] else None
        if not vals and e and e["reader"] and r._bus is not None:
            vals = groveunits.read_once(r._bus, r.extra[a], a)
        out.append({"unit": names[a], "addr": "0x%02x" % a,
                    "values": vals or {"reading": "no driver yet" if e else "unidentified"}})
    if r._fake:
        return out
    try:
        import cp0caps
        scan = cp0caps.grove_scan(restore=False)
    except Exception:  # noqa: BLE001
        return out
    known = set(groveunits.known_addrs())
    for u in scan["units"]:
        if u["key"] == "unknown" and int(u["addr"], 16) not in known:
            out.append({"unit": u["unit"], "addr": u["addr"], "values": {"reading": "no driver yet"}})
    return out


def _fmt(vals):
    import groveunits
    pretty = groveunits.format_values(vals)
    if pretty:
        return ", ".join(("%s %s" % lv) if lv[0] else lv[1] for lv in pretty)
    return ", ".join("%s %s" % (k, v) for k, v in vals.items())


def cmd_read(_a):
    app = _load_app()
    try:
        r = app.Reader()
        # One-shot read: a freshly powered Unit isn't ready on the first poll --
        # the SCD41's first CO2 takes ~5 s, and the BME688 (ENV Pro) returns None
        # on its first get_sensor_data() then real values (temp/hum/pressure, gas
        # one cycle later). The GUI polls in a loop; here we wait for the first
        # real reading of each present Unit so values are never null when it's there.
        if not r._fake:
            import time
            t0 = time.time()

            def _pending():
                return (("co2" in r.present and r.co2 is None)
                        or ("env" in r.present and r.temp is None)
                        or ("co" in r.present and r.co is None)
                        or ("light" in r.present and r.lux is None))

            while _pending() and time.time() - t0 < 6:
                time.sleep(0.4)
                r.poll()
        others = _other_units(r)
    finally:
        if not app.USE_FAKE:
            app.disable_grove()                      # leave the Grove port as it was found
    heading = r.heading
    obj = {
        "ok": True,
        "summary": _summary(r, app) + "".join("; %s: %s" % (o["unit"], _fmt(o["values"]))
                                              for o in others),
        "other_units": others,
        "units": sorted(r.present),
        "temp_c": r.temp, "humidity_pct": r.hum, "pressure_hpa": r.pres,
        "lux": r.lux, "gas_ohms": r.gas, "co2_ppm": r.co2, "co_ppm": r.co,
        "pitch": r.pitch, "roll": r.roll, "yaw": r.yaw,
        "bearing": round(r.bearing, 1),
        "heading": round(heading, 1), "cardinal": app.cardinal(heading),
    }
    print(json.dumps(obj))
    sys.exit(0)


def _app_detect(app, devs):
    """Run the app's real Grove detection against a fake bus. -> (reader, bus)."""
    import groveunits_selftest as gt
    r = app.Reader.__new__(app.Reader)
    r.present, r._fake, r._busnum = {"imu", "compass"}, False, 99
    r.temp = r.hum = r.pres = r.lux = r.gas = r.co2 = r.co = None
    r.hist, r.ids, r.extra, r.extra_vals, r._extra_t, r.climate_src = [], {}, {}, {}, 0.0, None
    r._imu, r._env, r._co_addr = None, None, None
    r._co_r0, r._co_t0, r._ok = None, 0.0, {}
    r._bus = gt.FakeBus(devs)
    r._detect_grove()
    return r, r._bus


def cmd_selftest(_a):
    """groveunits' fake-bus tests, then the app's detection on the same fakes:
    the ENV IV regression (no CO, no write to its BMP280), a real MiCS still
    found and woken, the climate panel fed by an SHT40 + BMP280."""
    import groveunits_selftest as gt
    rc = gt.main()
    app = _load_app()
    fails = []
    r, bus = _app_detect(app, {0x44: gt.sht4x(), 0x76: gt.bmp280()})
    if "co" in r.present or bus.data_writes(0x76):
        fails.append("ENV IV: present=%s writes to 0x76=%s" % (sorted(r.present), bus.data_writes(0x76)))
    r.poll()
    if r.pres is None or r.temp is None or r.climate_src != "SHT40":
        fails.append("ENV IV climate: temp=%s pres=%s src=%s" % (r.temp, r.pres, r.climate_src))
    if [n for n, _t in r.unit_rows()] != ["ENV IV: SHT40", "ENV IV: BMP280"]:
        fails.append("ENV IV rows %r" % r.unit_rows())
    r, bus = _app_detect(app, {0x76: gt.mics()})
    if "co" not in r.present or (0x76, ("reg", 0x0A, [0x01])) not in bus.writes:
        fails.append("MiCS at 0x76 not detected/woken: %s %s" % (sorted(r.present), bus.writes))
    r, bus = _app_detect(app, {0x77: gt.Dev(regs={0xD0: 0x58})})
    if "env" in r.present or r.extra.get(0x77) != "bmp280":
        fails.append("BMP280 at 0x77 taken for an ENV Pro: %s %s" % (sorted(r.present), r.extra))
    for f in fails:
        print("FAIL", f)
    print("sensors app selftest: %s" % ("ok" if not fails else "%d FAILED" % len(fails)))
    print(json.dumps({"ok": not (rc or fails)}))
    sys.exit(1 if (rc or fails) else 0)


def main():
    p = argparse.ArgumentParser(prog="cp0-sensors", description="headless sensor dashboard (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("read", help="all detected units' current values")
    rp.add_argument("--json", action="store_true", help="accepted; output is always JSON")
    sub.add_parser("selftest", help="Grove identification + drivers against a fake I2C bus")
    a = p.parse_args()
    try:
        {"read": cmd_read, "selftest": cmd_selftest}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
