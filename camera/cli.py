#!/usr/bin/env python3
"""Headless JSON CLI for the camera app (cp0 CLI convention).

Uses the UI-free code in camera.py (looks and capture); the GUI is not run.
Prints one JSON object and exits non-zero on failure.

    cp0-camera state                 # mode, look, saved settings, what auto chose, limits
    cp0-camera looks                 # the available looks + one-line descriptions
    cp0-camera snap [--look X] [--auto]   # capture a still to ~/Pictures, print its path
    cp0-camera orient [--watch]      # live IMU orientation (hold each way to calibrate orient.py)
    cp0-camera selftest              # headless assertions on the look/control/capture logic

snap uses the app's saved exposure settings (~/.config/cp0/camera.json) unless
--auto is given.

CP0_HEADLESS=1 and CP0_REAL=1 are set by default so it captures from the sensor
on the device. Without picamera2 or a sensor it uses the generated sample frame,
so snap and selftest still write real files.
"""
import argparse
import importlib.util
import json
import os
import sys
import tempfile
import time

os.environ.setdefault("CP0_HEADLESS", "1")
os.environ.setdefault("CP0_REAL", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)


def _load():
    spec = importlib.util.spec_from_file_location("camera_mod", os.path.join(_HERE, "camera.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _selftest(C):
    """Headless assertions on the look, control and capture logic (no GUI, no
    real sensor)."""
    from PIL import Image, ImageStat
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    ck("looks non-empty", len(C.LOOKS) >= 4)
    ck("every look is described", all(k in C.LOOK_DESC for k in C.ALL_LOOKS))
    ck("strange looks are separate", not (set(C.STRANGE) & set(C.LOOKS)))

    # the sample scene renders at the asked size
    s = C.sample_frame((208, 120), t=0.0)
    ck("sample frame size", s.size == (208, 120))

    # each look yields an RGB image of the right size
    base = C.sample_frame((80, 60), t=0.0)
    rendered = {}
    for look in C.ALL_LOOKS:
        im = C.apply_look(base, look)
        rendered[look] = im.tobytes()
        ck("look %s -> RGB same size" % look, im.mode == "RGB" and im.size == (80, 60))
    ck("looks differ from mono",
       all(rendered[k] != rendered["mono"] for k in C.LOOKS if k != "mono"))
    # dither must contain only pure black and white
    dith = C.apply_look(base, "dither").convert("L").getcolors()
    ck("dither is 1-bit", dith is not None and {v for _, v in dith} <= {0, 255})
    # gameboy uses at most 4 shades
    gb = C.apply_look(base, "gameboy").convert("L").getcolors(maxcolors=256)
    ck("gameboy <= 4 shades", gb is not None and len(gb) <= 4)
    # unknown look falls back to color
    ck("unknown look -> color", C.apply_look(base, "nope").tobytes() == rendered["color"])

    # looks with memory: run a few frames, then a bigger "still" from the same history
    import camfx
    fx = camfx.Fx()
    for look in C.STRANGE:
        out = None
        for i in range(6):
            out = fx.apply(C.sample_frame((80, 60), t=i * 0.4), look)
        big = fx.apply(C.sample_frame((320, 240), t=2.4), look, still=True)
        ck("fx %s live + still sizes" % look, out.size == (80, 60) and big.size == (320, 240)
           and big.mode == "RGB")
    moved = fx.apply(C.sample_frame((80, 60), t=0), "tide")
    for i in range(1, 12):
        moved = fx.apply(C.sample_frame((80, 60), t=i * 0.5), "tide")
    ck("tide mixes moments", moved.tobytes() != C.sample_frame((80, 60), t=5.5).tobytes())

    # look options (camfx.OPTIONS): valid defaults, cleaning, every choice renders
    ck("every option default is one of its choices",
       all(default in choices for specs in camfx.OPTIONS.values() for _n, choices, default in specs))
    ck("clean_opts keeps the good, drops the bad",
       camfx.clean_opts("mono", {"tone": "nope", "bogus": 1, "tint": "green"})
       == {"tone": "normal", "tint": "green", "grain": "off"})
    renders_ok = True
    for look, specs in camfx.OPTIONS.items():
        for name, choices, _d in specs:
            for val in choices:
                im = C.apply_look(base, look, {name: val})
                renders_ok = renders_ok and im.mode == "RGB" and im.size == base.size
    ck("every look option renders RGB at size", renders_ok)
    # dither: ordered honours the shade count, diffusion stays 1-bit at 2 shades
    for n in (2, 3, 4):
        oc = C.apply_look(base, "dither", {"style": "ordered", "shades": n}).convert("L").getcolors(256)
        ck("ordered dither <= %d shades" % n, oc is not None and len(oc) <= n)
    df = C.apply_look(base, "dither", {"style": "diffuse", "shades": 2}).convert("L").getcolors()
    ck("diffusion dither is 1-bit", df is not None and {v for _, v in df} <= {0, 255})
    # a colour look's amount actually changes it
    ck("amount changes a colour look",
       C.apply_look(base, "vignette", {"amount": 0.5}).tobytes()
       != C.apply_look(base, "vignette", {"amount": 1.5}).tobytes())
    # defaults reproduce the old looks exactly (no silent change)
    ck("mono default is plain grayscale",
       C.apply_look(base, "mono").tobytes() == base.convert("L").convert("RGB").tobytes())
    ck("dither default is full-res 1-bit",
       C.apply_look(base, "dither").tobytes() == base.convert("L").convert("1").convert("L").convert("RGB").tobytes())
    ck("amount 1.0 is the look as designed",
       C.apply_look(base, "warm", {"amount": 1.0}).tobytes() == C.apply_look(base, "warm").tobytes())
    # every amount step is distinct for the looks Codex flagged as flat (faded/warm/cool)
    for lk in ("faded", "warm", "cool"):
        seen = {C.apply_look(base, lk, {"amount": a}).tobytes() for a in (0.5, 0.75, 1.0, 1.25, 1.5)}
        ck("amount steps all differ for %s" % lk, len(seen) == 5)
    # a partial opts dict keeps the look's own defaults (noir stays tone=hard)
    ck("partial opts keep look defaults",
       C.apply_look(base, "noir", {"tint": "sepia"}).tobytes()
       == C.apply_look(base, "noir", {"tone": "hard", "tint": "sepia", "grain": "off"}).tobytes())
    # Camera's option accessors: list, step+store, clamp, reset
    co = C.Camera(preview_size=(40, 30), look="mono", sample=True)
    ck("options list for the mono look", [n for n, _c, _d in co.options()] == ["tone", "tint", "grain"])
    co.adjust_opt("tint", 1)                                  # grey -> sepia
    ck("adjust_opt steps and stores", co.opt_value("tint") == "sepia"
       and co.look_opts["mono"]["tint"] == "sepia")
    for _ in range(9):
        co.adjust_opt("tint", 1)
    ck("adjust_opt clamps at the last choice", co.opt_value("tint") == "green")
    co.reset_opt("tint")
    ck("reset_opt restores the default", co.opt_value("tint") == "grey")

    # orientation math (orient.py): snap-to-quarter, flat-hold, hysteresis, rotate
    import contextlib
    import io as _io
    import orient
    try:
        with contextlib.redirect_stdout(_io.StringIO()):
            orient._selftest()
        ok = True
    except AssertionError:
        ok = False
    ck("orient math selftest (snap, flat-hold, hysteresis, rotate)", ok)

    # settings: cleaning, stepping, formatting, auto/reset
    d = C.clean({"ev": "x", "iso": True, "wb": "nope", "shutter": 0.5, "bogus": 1})
    ck("clean drops bad values", d["ev"] == 0 and d["iso"] == 0 and d["wb"] == "auto"
       and d["shutter"] == 0.5 and "bogus" not in d)
    ck("defaults are auto", C.is_auto(C.DEFAULTS))
    lim = {"shutter_max": 5.88, "iso_max": 1600, "gains": (1.5, 1.7),
           "chosen": {"shutter": 1 / 60.0, "iso": 400}}
    sh = C.step(C.DEFAULTS, "shutter", 1, lim)
    ck("shutter leaves auto near what auto chose", sh["shutter"] == 1 / 60.0)
    ck("shutter left past lowest -> auto",
       C.step(dict(C.DEFAULTS, shutter=C.SHUTTERS[0]), "shutter", -1, lim)["shutter"] == 0)
    top = C.DEFAULTS
    for _ in range(30):
        top = C.step(top, "shutter", 1, lim)
    ck("shutter stops at the sensor limit", top["shutter"] == 5.88)
    ck("iso leaves auto near what auto chose", C.step(C.DEFAULTS, "iso", -1, lim)["iso"] == 400)
    ev = C.DEFAULTS
    for _ in range(9):
        ev = C.step(ev, "ev", -1)
    ck("ev clamps at -2", ev["ev"] == -2.0)
    ck("ev in thirds", C.fmt_ev(C.step(C.DEFAULTS, "ev", 1)["ev"]) == "+1/3"
       and C.fmt_ev(4 / 3.0) == "+1 1/3" and C.fmt_ev(0) == "0")
    ck("fmt_shutter", C.fmt_shutter(1 / 125.0) == "1/125" and C.fmt_shutter(2.0) == "2s"
       and C.fmt_shutter(0) == "auto")
    wb = C.step(C.DEFAULTS, "wb", 1)
    ck("wb steps to a preset", wb["wb"] == "incandescent")
    red = C.step(C.DEFAULTS, "red", 1, lim)
    ck("red gain -> custom wb from auto's gains", red["wb"] == "custom" and red["red"] == 1.55
       and red["blue"] == 1.7)
    ck("reset one key", C.reset(dict(C.DEFAULTS, iso=800, ev=1.0), "iso")["ev"] == 1.0
       and C.reset(dict(C.DEFAULTS, iso=800), "iso")["iso"] == 0)
    ck("reset all", C.reset(dict(C.DEFAULTS, iso=800, ev=1.0, contrast=1.5)) == C.DEFAULTS)

    # libcamera controls
    c = C.controls_for(C.DEFAULTS)
    ck("auto -> ExposureTimeMode/AnalogueGainMode 0, AWB on",
       c["ExposureTimeMode"] == 0 and c["AnalogueGainMode"] == 0 and c["AwbEnable"] is True
       and "ExposureTime" not in c)
    m = C.controls_for(dict(C.DEFAULTS, shutter=2.0, iso=200))
    ck("viewfinder caps a long shutter and raises gain",
       m["ExposureTime"] == C.PREVIEW_MAX_US and m["AnalogueGain"] == 16.0)   # 2.0 x 16, capped
    st = C.controls_for(dict(C.DEFAULTS, shutter=2.0, iso=200), still=True)
    ck("still gets the real shutter and long frame limit",
       st["ExposureTime"] == 2000000 and st["AnalogueGain"] == 2.0
       and st["FrameDurationLimits"][1] >= 2000000)
    sp = C.controls_for(dict(C.DEFAULTS, shutter=1 / 500.0))
    ck("shutter priority keeps gain auto", sp["ExposureTimeMode"] == 1 and sp["AnalogueGainMode"] == 0)
    cw = C.controls_for(dict(C.DEFAULTS, wb="custom", red=2.0, blue=1.2))
    ck("custom wb -> ColourGains, AWB off", cw["AwbEnable"] is False and cw["ColourGains"] == (2.0, 1.2))
    old = C.controls_for(dict(C.DEFAULTS, shutter=0.01, iso=100), has={"AeEnable": 1})
    ck("old libcamera falls back to AeEnable", old.get("AeEnable") is False
       and "ExposureTimeMode" not in old)
    ck("flicker 50hz", C.controls_for(dict(C.DEFAULTS, flicker="50hz"))["AeFlickerPeriod"] == 10000)

    # config round trip
    d = tempfile.mkdtemp(prefix="cam-selftest-")
    conf = os.path.join(d, "camera.json")
    C.save_config({"settings": dict(C.DEFAULTS, iso=400), "look": "tide", "strange": True,
                   "grid": False}, conf)
    back = C.load_config(conf)
    ck("config round trip", back["settings"]["iso"] == 400 and back["look"] == "tide"
       and back["strange"] and back["grid"] is False)
    C.save_config({"settings": {}, "look": "tide", "strange": False}, conf)
    ck("strange look not restored while hidden", C.load_config(conf)["look"] == "color")
    ck("missing config -> defaults", C.load_config(os.path.join(d, "none.json"))["settings"] == C.DEFAULTS)
    ck("sound defaults on", C.load_config(os.path.join(d, "none.json"))["sound"] is True)
    C.save_config({"settings": {}, "look": "color", "sound": False}, conf)
    ck("sound round trips off", C.load_config(conf)["sound"] is False)
    ck("autorotate defaults on", C.load_config(os.path.join(d, "none.json"))["autorotate"] is True)
    C.save_config({"settings": {}, "look": "color", "autorotate": False}, conf)
    ck("autorotate round trips off", C.load_config(conf)["autorotate"] is False)
    C.save_config({"settings": {}, "look": "gameboy",
                   "look_opts": {"gameboy": {"shades": 2, "tint": "green"}, "bogus": {"x": 1}}}, conf)
    lo = C.load_config(conf)["look_opts"]
    ck("look_opts round trip, junk dropped",
       lo.get("gameboy", {}).get("shades") == 2 and lo["gameboy"]["tint"] == "green" and "bogus" not in lo)
    C.save_config({"settings": {}, "look": "night"}, conf)
    nb = C.load_config(conf)
    ck("retired 'night' migrates to green mono",
       nb["look"] == "mono" and nb["look_opts"].get("mono", {}).get("tint") == "green")

    # capture writes a real, openable JPEG with the cam- name shape
    cam = C.Camera(preview_size=(80, 60), look="gameboy").start()
    if not cam.real:      # no sensor here: run the capture checks on the explicit sample scene
        ck("no sensor -> snap would fail, not fake a photo", bool(cam.failed) or not C._want_real())
        cam = C.Camera(preview_size=(80, 60), look="gameboy", sample=True).start()
    # "real" with a sensor, "sample" without one
    ck("mode is valid (sample|real)", cam.mode() in ("sample", "real"))
    p1 = cam.snap(path=os.path.join(d, C.next_path().split(os.sep)[-1]))
    ck("snap file exists", os.path.exists(p1) and os.path.getsize(p1) > 0)
    with Image.open(p1) as im:
        im.load()
        ck("snap is a valid jpeg", im.format == "JPEG")
    ck("snap name shape", os.path.basename(p1).startswith("cam-") and p1.endswith(".jpg"))
    # snap honours an explicit look override
    p2 = cam.snap(look="invert", path=os.path.join(d, "ov.jpg"))
    ck("snap --look override", os.path.exists(p2))
    # autorotate: snap() reads the IMU at the shutter, even with no preview loop
    # (cp0-camera snap). The bare snap below is the FIRST sensor read on this
    # camera -- nothing primed the cached orientation -- so a portrait result
    # proves snap() read the IMU itself (the old cached-only snap fails here).
    cr = C.Camera(preview_size=(40, 30), look="color", sample=True).start()
    ck("orientation starts native (0)", cr.orientation == 0)
    cr._sensor = lambda: {"ax": 0.0, "ay": 9.0, "az": 1.5}     # held in a portrait grip
    with Image.open(cr.snap(path=os.path.join(d, "rot.jpg"))) as im:   # no preview()/track first
        ck("a bare snap reads the IMU and saves portrait", im.size[0] < im.size[1])
    ck("the bare snap set orientation from the IMU", cr.orientation in (90, 270))
    cr.autorotate = False
    with Image.open(cr.snap(path=os.path.join(d, "flat.jpg"))) as im:
        ck("autorotate off keeps the still landscape", im.size[0] > im.size[1])
    cr.close()
    # look cycling wraps, and the strange looks only join once found
    cam.set_look(C.LOOKS[-1])
    ck("cycle_look wraps", cam.cycle_look() == C.LOOKS[0])
    ck("strange hidden by default", not (set(cam.available_looks()) & set(C.STRANGE)))
    cam.strange = True
    cam.set_look(C.LOOKS[-1])
    ck("strange joins the cycle once found", cam.cycle_look() == C.STRANGE[0])
    if not cam.real:
        # the sample scene follows the exposure settings
        cam.set_look("color")
        mean = lambda: ImageStat.Stat(cam.preview().convert("L")).mean[0]   # noqa: E731
        m0 = mean()
        cam.set_settings(dict(C.DEFAULTS, ev=-2.0))
        ck("ev -2 darkens the sample", mean() < m0 - 10)
        ck("chosen() reports auto's shutter", cam.chosen()["shutter"] > 0)
        cam.set_settings(C.DEFAULTS)
        cam.preview()
        cam.lock()
        ck("lock -> manual shutter, iso, custom wb", cam.settings["shutter"] > 0
           and cam.settings["iso"] >= 100 and cam.settings["wb"] == "custom")
    cam.close()

    # real camera expected but missing: black viewfinder, snap raises, no file
    gone = C.Camera(preview_size=(40, 30))
    gone._want, gone.error = True, "no sensor"
    ck("missing camera reports failed", gone.failed and "no camera" in gone.failed)
    ck("missing camera previews black, not the sample",
       ImageStat.Stat(gone.preview().convert("L")).extrema[0] == (0, 0))
    bad_path = os.path.join(d, "never.jpg")
    try:
        gone.snap(path=bad_path)
        raised = False
    except RuntimeError:
        raised = True
    ck("missing camera: snap raises, nothing saved", raised and not os.path.exists(bad_path))

    # a real still that fails propagates (no fallback to the preview/sample)
    class _BrokenPicam:
        camera_controls = {}

        def switch_mode_and_capture_request(self, cfg):
            raise OSError("pipeline died")

        def capture_metadata(self):
            return {"AeState": 2}

        def set_controls(self, c):
            pass

    broke = C.Camera(preview_size=(40, 30), settings=dict(C.DEFAULTS, shutter=0.01, iso=100))
    broke._want, broke._picam, broke._still_cfg = True, _BrokenPicam(), {}
    broke._t0 = broke._changed = time.time() - 5
    try:
        broke.snap(path=bad_path)
        raised = False
    except RuntimeError as e:
        raised = "still capture failed" in str(e)
    ck("failed real still raises, nothing saved", raised and not os.path.exists(bad_path))
    broke._picam = None

    # config that's valid JSON but not an object -> defaults
    for junk in ("[1, 2]", "null", '{"settings": [1], "look": 5}'):
        with open(conf, "w") as f:
            f.write(junk)
        ck("config %s -> defaults" % junk, C.load_config(conf)["settings"] == C.DEFAULTS)

    # a bare filename saves into the current dir (no makedirs(''))
    old_cwd = os.getcwd()
    try:
        os.chdir(d)
        p3 = C.Camera(preview_size=(40, 30), sample=True).snap(path="photo.jpg")
        ck("snap to a bare filename", os.path.exists(os.path.join(d, p3)))
    finally:
        os.chdir(old_cwd)

    # the shared capture gesture (tap=photo, hold/toggle=video) that camera and
    # any other viewfinder app drive the same way
    import cp0cam
    g = cp0cam.VideoGesture(hold_secs=0.0, max_secs=5)
    g.shutter(); ck("gesture: quick tap -> photo", g.poll(False, False) == "photo")
    g.shutter(); ck("gesture: hold space -> start", g.poll(True, False) == "start")
    ck("gesture: release while recording -> stop", g.poll(False, True) == "stop")
    g.toggle(); ck("gesture: toggle idle -> start", g.poll(False, False) == "start")
    g.toggle(); ck("gesture: toggle recording -> stop", g.poll(True, True) == "stop")
    ck("gesture: hit the cap -> stop", g.poll(True, True, rec_seconds=5) == "stop")
    ck("gesture: nothing pressed -> None", g.poll(False, False) is None)

    # video: record a few sample frames to a real mp4 (needs ffmpeg; else a clean error)
    vp = os.path.join(d, "clip.mp4")
    vw = C.VideoWriter(vp, (64, 48), fps=12).start()
    if vw.error == "no ffmpeg":
        ck("video reports missing ffmpeg cleanly", not os.path.exists(vp))
    else:
        for i in range(12):
            vw.add(C.sample_frame((64, 48), t=i * 0.1))
            time.sleep(0.04)
        vw.stop()
        ck("video writes an openable mp4",
           not vw.error and os.path.exists(vp) and os.path.getsize(vp) > 0 and vw.frames > 0)
    ck("video path shape", os.path.basename(C.next_video_path()).startswith("vid-")
       and C.next_video_path().endswith(".mp4"))

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-camera", description="toy camera (JSON output)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sub.add_parser("looks")
    sub.add_parser("selftest")
    op = sub.add_parser("orient", help="live IMU orientation (hold the device each way to calibrate)")
    op.add_argument("--watch", action="store_true", help="stream one JSON line per read")
    op.add_argument("--hz", type=float, default=4.0)
    sp = sub.add_parser("snap")
    sp.add_argument("--look", default=None)
    sp.add_argument("--auto", action="store_true", help="ignore the saved exposure settings")
    a = p.parse_args()

    C = _load()
    try:
        if a.cmd == "state":
            cfg = C.load_config()
            cam = C.Camera(settings=cfg["settings"]).start()
            cam.preview()
            d = {"ok": True, "mode": cam.mode(), "look": cfg["look"],
                 "looks": C.LOOKS + (C.STRANGE if cfg["strange"] else []), "dir": C.PICTURES,
                 "settings": cam.settings, "chosen": cam.chosen(), "limits": cam.limits}
            if cam.error:
                d["note"] = cam.error
            cam.close()
        elif a.cmd == "looks":
            shown = C.LOOKS + (C.STRANGE if C.load_config()["strange"] else [])
            d = {"ok": True, "looks": [{"name": n, "desc": C.LOOK_DESC[n]} for n in shown]}
        elif a.cmd == "snap":
            look = a.look if (a.look is None or a.look in C.ALL_LOOKS) else None
            if a.look is not None and look is None:
                d = {"ok": False, "error": "unknown look %r; try: %s" % (a.look, ", ".join(C.LOOKS))}
            else:
                cfg = C.load_config()
                cam = C.Camera(look=look or "mono",
                               settings=None if a.auto else cfg["settings"]).start()
                cam.autorotate = cfg["autorotate"]      # honour the saved auto-rotate toggle
                path = cam.snap(look=look)
                d = {"ok": True, "path": path, "look": look or cam.look,
                     "mode": cam.mode(), "orientation": cam.orientation}
                cam.close()
        elif a.cmd == "orient":
            import imu_read
            import orient
            imu = imu_read.Imu()
            imu.start()

            def sample():
                r = imu.read()
                if not r:
                    return {"ok": False, "error": "no IMU"}
                ax, ay, az = r["accel"]["x"], r["accel"]["y"], r["accel"]["z"]
                o = orient.orientation_from(ax, ay, az)
                return {"ok": True, "accel": {"x": round(ax, 3), "y": round(ay, 3), "z": round(az, 3)},
                        "cw": round(orient.device_cw(ax, ay), 1), "orientation": o,
                        "down": orient.down_edge(o) if o is not None else None}

            if a.watch:
                period = 1.0 / max(0.2, a.hz)
                try:
                    while True:
                        print(json.dumps(sample()), flush=True)
                        time.sleep(period)
                except KeyboardInterrupt:
                    pass
                return
            d = sample()
        elif a.cmd == "selftest":
            d = _selftest(C)
        else:  # pragma: no cover
            d = {"ok": False, "error": "unknown command"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
