#!/usr/bin/env python3
"""Headless JSON CLI for the microscope app (cp0 CLI convention).

    cli.py state            cameras found, tools, chosen modes, calibrations
    cli.py devices          USB video devices
    cli.py formats [--dev D]
    cli.py controls [--dev D]
    cli.py snap [--dev D]   one full-resolution photo to ~/Pictures
    cli.py selftest         headless checks (view math, focus, calibration, capture)

Real hardware by default (CP0_HEADLESS=1, CP0_REAL=1); CP0_FAKE=1 uses the
sample camera. Prints one JSON object; exits non-zero on failure.
"""
import argparse
import json
import os
import sys
import tempfile

os.environ.setdefault("CP0_HEADLESS", "1")
os.environ.setdefault("CP0_REAL", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.append(_SDK)

import uvc  # noqa: E402
import scope as S  # noqa: E402


def _dev(arg):
    devs = uvc.devices()
    if arg:
        for d in devs:
            if arg in (d["dev"], os.path.basename(d["dev"]), d["key"]):
                return d
        return None
    want = S.get_pref("device")
    for d in devs:
        if d["key"] == want:
            return d
    return devs[0] if devs else None


def cmd_state(a):
    st = uvc.status()
    cams = []
    for d in st["devices"]:
        f = uvc.formats(d["dev"])
        live, still = uvc.stream_mode(f), uvc.still_mode(f)
        cams.append({**d, "live": uvc.mode_label(live), "still": uvc.mode_label(still),
                     "calibrated_mm": (S.get_calibration(d["key"], live["w"], live["h"])
                                       if live else None)})
    r = {"ok": True, "mode": "fake" if uvc.FAKE else "real", "present": st["present"],
         "label": ("%d camera%s" % (len(cams), "" if len(cams) == 1 else "s")) if cams
         else "no microscope", "cameras": cams, "tools": st["tools"],
         "pictures": S.PICTURES}
    for k in ("busy", "permission"):
        if k in st:
            r[k] = st[k]
    return r


def cmd_devices(a):
    return {"ok": True, "devices": uvc.devices()}


def _need(a):
    d = _dev(a.dev)
    if not d:
        raise SystemExit(json.dumps({"ok": False, "error": "no microscope"}))
    return d


def cmd_formats(a):
    d = _need(a)
    return {"ok": True, "dev": d["dev"], "formats": uvc.formats(d["dev"])}


def cmd_controls(a):
    d = _need(a)
    return {"ok": True, "dev": d["dev"], "controls": uvc.controls(d["dev"])}


def cmd_snap(a):
    d = _need(a)
    who = uvc.claim(d["dev"], "microscope-cli")
    if who:
        return {"ok": False, "error": "in use by %s" % who}
    try:
        mode = uvc.still_mode(uvc.formats(d["dev"]))
        if not mode:
            return {"ok": False, "error": "no supported picture format"}
        fake = S.sample_frame(mode["w"], mode["h"], blur=0) if uvc.FAKE else None
        path, err = uvc.snapshot(d["dev"], mode, S.shot_path(), fake_image=fake)
        return {"ok": bool(path), "path": path, "mode": uvc.mode_label(mode), "error": err}
    finally:
        uvc.release(d["dev"])


def cmd_selftest(a):
    uvc.FAKE = True
    tmp = tempfile.mkdtemp(prefix="microscope-test-")
    cfg = os.path.join(tmp, "settings.json")
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    # view math
    v = S.View(640, 480, (0, 0, 228, 170))
    ck("1x crop is whole frame", v.crop() == (0.0, 0.0, 640.0, 480.0))
    s, dx, dy, dw, dh = v.fit()
    ck("fit keeps 4:3 in box", (dw, dh) == (227, 170) and dx == 0)
    v.zoom_in(); v.zoom_in()                      # 2x
    x0, y0, x1, y1 = v.crop()
    ck("2x crop is half", abs((x1 - x0) - 320) < 1e-6 and abs((y1 - y0) - 240) < 1e-6)
    v.pan(-5, -5)
    ck("pan clamps to edge", v.crop()[:2] == (0.0, 0.0))
    sx, sy = v.to_screen(0, 0)
    ck("source origin maps to picture corner", (round(sx), round(sy)) == (dx, dy))
    v.reset()
    ck("reset to 1x centre", v.zoom == 1.0 and v.cx == 320)
    v.resize_src(1280, 960)
    ck("resize keeps centre", v.cx == 640 and v.cy == 480)

    # focus: sharp beats blurred
    sharp = S.sample_frame(320, 240, blur=0)
    soft = S.sample_frame(320, 240, blur=3)
    ck("sharp scores higher", S.sharpness(sharp) > 2 * S.sharpness(soft))
    m = S.FocusMeter()
    m.update(10.0)
    ck("meter full at peak", m.update(10.0) == 1.0)
    ck("meter drops when soft", m.update(4.0) < 0.5)

    # calibration round trip
    ck("no calibration yet", S.get_calibration("k", 640, 480, cfg) is None)
    ppm = S.set_calibration("k", 640, 480, 152.4, 3.81, "SOIC", cfg)
    ck("px/mm stored", abs(ppm - 40.0) < 1e-6 and abs(S.get_calibration("k", 640, 480, cfg) - 40.0) < 1e-6)
    ck("per resolution", S.get_calibration("k", 1280, 720, cfg) is None)
    S.clear_calibration("k", 640, 480, cfg)
    ck("forget", S.get_calibration("k", 640, 480, cfg) is None)
    S.set_pref("device", "abc", cfg)
    ck("prefs", S.get_pref("device", None, cfg) == "abc")

    # scale bar
    mm, px = S.nice_bar(40.0, max_px=80)
    ck("scale bar 2 mm at 40 px/mm", mm == 2 and px == 80)
    mm, px = S.nice_bar(400.0, max_px=80)
    ck("scale bar 200 µm at 400 px/mm", mm == 0.2 and S.fmt_bar(mm) == "200 µm")
    ck("fmt mm", S.fmt_mm(1.27) == "1.27 mm" and S.fmt_mm(0.05) == "50 µm")

    # the sample frame is calibrated: one SOIC pitch = 1.27 mm at 40 px/mm
    ck("sample scale", S.SAMPLE_PX_PER_MM == 40.0)
    ck("sample keeps aspect", S.sample_frame(1280, 720, blur=0).size == (1280, 720))

    # fake capture
    d = uvc.devices()[0]
    mode = uvc.still_mode(uvc.formats(d["dev"]))
    out = os.path.join(tmp, "shot.jpg")
    path, err = uvc.snapshot(d["dev"], mode, out, fake_image=S.sample_frame(mode["w"], mode["h"], blur=0))
    from PIL import Image
    ck("fake snapshot is a full-res jpeg", path == out and Image.open(out).size == (mode["w"], mode["h"]))
    ck("shot name", os.path.basename(S.shot_path()).startswith("scope-"))
    import datetime as _dt
    t = _dt.datetime(2026, 1, 2, 3, 4, 5)
    first = S.shot_path(t, tmp)
    open(first, "w").close()
    ck("same-second shots get a new name", S.shot_path(t, tmp) != first)
    # calibration must be finite and positive, stored or typed
    try:
        S.set_calibration("k", 640, 480, 100.0, float("nan"), "x", cfg)
        ck("NaN length rejected", False)
    except ValueError:
        ck("NaN length rejected", True)
    S.save_settings({"calibration": {"k|640x480": {"px_per_mm": "inf"}}}, cfg)
    ck("stored inf calibration ignored", S.get_calibration("k", 640, 480, cfg) is None)
    S.save_settings({}, cfg)

    # controls (fake)
    c = uvc.controls(d["dev"])
    ck("controls listed", any(x["name"] == "brightness" for x in c))
    ck("set control", uvc.set_control(d["dev"], "brightness", 20) and uvc.fake_control("brightness") == 20)
    uvc.set_control(d["dev"], "brightness", 0)

    # main.py helpers import headless
    os.environ["CP0_HEADLESS"] = "1"
    import importlib.util
    spec = importlib.util.spec_from_file_location("ms_main", os.path.join(_HERE, "main.py"))
    mm_ = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mm_)
    ck("adjust int", mm_.adjust({"type": "int", "min": 0, "max": 64, "step": 1, "value": 32}, 1) == 34)
    ck("adjust bool", mm_.adjust({"type": "bool", "value": 1}, 1) == 0)
    ck("adjust menu", mm_.adjust({"type": "menu", "min": 0, "max": 2, "value": 1,
                                  "menu": {0: "a", 1: "b", 2: "c"}}, 1) == 2)

    ok = all(x["ok"] for x in checks)
    return {"ok": ok, "passed": sum(x["ok"] for x in checks), "total": len(checks),
            "failed": [x["check"] for x in checks if not x["ok"]]}


def main():
    ap = argparse.ArgumentParser(description="microscope CLI")
    sp = ap.add_subparsers(dest="cmd")
    for name in ("state", "devices", "selftest"):
        sp.add_parser(name)
    for name in ("formats", "controls", "snap"):
        p = sp.add_parser(name)
        p.add_argument("--dev")
    a = ap.parse_args()
    fn = {"state": cmd_state, "devices": cmd_devices, "formats": cmd_formats,
          "controls": cmd_controls, "snap": cmd_snap, "selftest": cmd_selftest}.get(a.cmd or "state")
    r = fn(a)
    print(json.dumps(r, indent=1, default=str))
    sys.exit(0 if r.get("ok") else 1)


if __name__ == "__main__":
    main()
