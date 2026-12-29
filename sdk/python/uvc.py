#!/usr/bin/env python3
"""uvc.py: shared front door for USB (UVC) cameras on the CardputerZero.

USB microscopes, USB webcams, night-vision webcams and anything else that
enumerates as a standard USB Video Class device. The built-in IMX219 (unicam /
libcamera) and the Pi's codec/ISP nodes are not USB and are never listed here;
the `camera` app owns the IMX219.

  devices()            USB capture nodes, from /sys (never opens a device)
  status()             present / tools / holders, never opens a device
  formats(dev)         pixel formats + sizes + frame rates (v4l2-ctl)
  controls(dev)        brightness / contrast / LED / ... (v4l2-ctl)
  set_control(dev, name, value)
  stream_mode(fmts)    a light mode for a live view (MJPEG first, <= 800 px wide)
  still_mode(fmts)     the largest mode, for a full-resolution still
  Stream(dev, mode)    live RGB frames over an ffmpeg pipe, newest frame wins
  snapshot(dev, mode, path)   one full-resolution JPEG
  claim(dev, owner) / release(dev)   advisory per-device lock

Closing and reopening a UVC device too fast can wedge it on the Zero's dwc2
USB, so every open waits SETTLE seconds after the last close, and a stream
gets CLOSE_GRACE seconds to exit before it is killed.

FAKE (headless preview, CP0_FAKE=1): one pretend device whose frames come from
a callable the app passes in (fake_source), or a test pattern. CP0_FAKE_UVC=none
pretends nothing is plugged in; CP0_FAKE_UVC=busy pretends the device is busy.

CLI:  python3 -m uvc status | devices | formats DEV | controls DEV
"""
import fcntl
import glob
import json
import os
import re
import shutil
import subprocess
import threading
import time

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


FAKE = _fake()

TOOLS = ("ffmpeg", "v4l2-ctl")
CLOSE_GRACE = 3.0           # s a stream gets to exit after SIGTERM before SIGKILL
SETTLE = 0.5                # s between closing a device and opening it again
LIVE_MAX_W = 800            # live view: widest mode we stream (CPU on the A53)
_LOCK_DIR = os.path.expanduser("~/.cache/cp0")
_last_close = {}            # dev -> time it was last closed
_locks = {}                 # dev -> fd

FAKE_DEV = {"dev": "/dev/video-fake", "name": "Sample USB Microscope",
            "usb": "0000:0000", "port": "1-1", "key": "0000:0000 Sample USB Microscope"}
FAKE_FORMATS = [
    {"fourcc": "MJPG", "w": 1920, "h": 1080, "fps": [30.0]},
    {"fourcc": "MJPG", "w": 1280, "h": 720, "fps": [30.0]},
    {"fourcc": "MJPG", "w": 640, "h": 480, "fps": [30.0]},
    {"fourcc": "YUYV", "w": 640, "h": 480, "fps": [30.0]},
    {"fourcc": "YUYV", "w": 320, "h": 240, "fps": [30.0]},
]
FAKE_CONTROLS = [
    {"name": "brightness", "type": "int", "min": -64, "max": 64, "step": 1, "default": 0, "value": 0},
    {"name": "contrast", "type": "int", "min": 0, "max": 64, "step": 1, "default": 32, "value": 32},
    {"name": "saturation", "type": "int", "min": 0, "max": 128, "step": 1, "default": 64, "value": 64},
    {"name": "sharpness", "type": "int", "min": 0, "max": 6, "step": 1, "default": 3, "value": 3},
    {"name": "white_balance_automatic", "type": "bool", "min": 0, "max": 1, "step": 1, "default": 1, "value": 1},
    {"name": "power_line_frequency", "type": "menu", "min": 0, "max": 2, "step": 1, "default": 1, "value": 1,
     "menu": {0: "Disabled", 1: "50 Hz", 2: "60 Hz"}},
]
_fake_ctl = {c["name"]: c["value"] for c in FAKE_CONTROLS}


def _run(argv, timeout=6):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


# ---------------------------------------------------------------- discovery
def devices():
    """[{dev, name, usb 'vid:pid', port, key}] for every USB video capture node.
    Reads /sys only. UVC cameras expose two nodes (video + metadata); only the
    index-0 node captures pictures."""
    if FAKE:
        return [] if os.environ.get("CP0_FAKE_UVC") == "none" else [dict(FAKE_DEV)]
    out = []
    for node in sorted(glob.glob("/sys/class/video4linux/video*"),
                       key=lambda p: int(re.sub(r"\D", "", os.path.basename(p)) or 0)):
        real = os.path.realpath(os.path.join(node, "device"))
        if "/usb" not in real:
            continue                            # unicam, bcm2835 codec/isp: not USB
        if _read(os.path.join(node, "index")) not in ("", "0"):
            continue                            # the metadata node of a UVC camera
        # walk up from the interface to the USB device that has idVendor
        d, vid, pid, port = real, "", "", ""
        for _ in range(4):
            if os.path.exists(os.path.join(d, "idVendor")):
                vid, pid = _read(os.path.join(d, "idVendor")), _read(os.path.join(d, "idProduct"))
                port = os.path.basename(d)
                break
            d = os.path.dirname(d)
        name = _read(os.path.join(node, "name")) or "USB camera"
        usb = "%s:%s" % (vid, pid) if vid else ""
        out.append({"dev": "/dev/" + os.path.basename(node), "name": name, "usb": usb,
                    "port": port, "key": ("%s %s" % (usb, name)).strip()})
    return out


def present():
    return bool(devices())


def holders(dev):
    """[(pid, comm)] of processes with `dev` open (reads /proc, never opens it)."""
    if FAKE or not dev:
        return []
    out = []
    for fd in glob.glob("/proc/[0-9]*/fd/*"):
        try:
            if os.readlink(fd) == dev:
                pid = fd.split("/")[2]
                if int(pid) == os.getpid():
                    continue
                out.append((int(pid), _read("/proc/%s/comm" % pid)))
        except OSError:
            continue
    return sorted(set(out))


def status():
    """Everything an app needs to decide what to show, without opening a device."""
    devs = devices()
    tools = {t: bool(FAKE or shutil.which(t)) for t in TOOLS}
    st = {"present": bool(devs), "devices": devs, "tools": tools,
          "usable": bool(devs) and all(tools.values()), "fake": FAKE}
    if devs and not FAKE:
        st["busy"] = {d["dev"]: [c for _, c in holders(d["dev"])] for d in devs}
        st["permission"] = all(os.access(d["dev"], os.R_OK | os.W_OK) for d in devs)
    return st


def classify_error(text):
    """ffmpeg/v4l2 stderr -> 'busy' | 'permission' | 'absent' | 'format' | ''."""
    t = (text or "").lower()
    if "busy" in t:
        return "busy"
    if "permission denied" in t or "operation not permitted" in t:
        return "permission"
    if "no such file" in t or "no such device" in t:
        return "absent"
    if "invalid argument" in t or "not supported" in t or "could not find" in t:
        return "format"
    return ""


# ---------------------------------------------------------------- formats
_FMT_RE = re.compile(r"\[\d+\]:\s*'(\w+)'")
_SIZE_RE = re.compile(r"Size:\s*Discrete\s+(\d+)x(\d+)")
_FPS_RE = re.compile(r"\(([\d.]+)\s*fps\)")


def parse_formats(text):
    """`v4l2-ctl --list-formats-ext` -> [{fourcc, w, h, fps:[...]}], largest first."""
    out, fourcc, cur = [], None, None
    for line in text.splitlines():
        m = _FMT_RE.search(line)
        if m:
            fourcc = m.group(1)
            continue
        m = _SIZE_RE.search(line)
        if m and fourcc:
            cur = {"fourcc": fourcc, "w": int(m.group(1)), "h": int(m.group(2)), "fps": []}
            out.append(cur)
            continue
        m = _FPS_RE.search(line)
        if m and cur is not None:
            cur["fps"].append(float(m.group(1)))
    out.sort(key=lambda f: (-(f["w"] * f["h"]), f["fourcc"] != "MJPG"))
    return out


def formats(dev):
    if FAKE:
        return [dict(f) for f in FAKE_FORMATS]
    rc, out, _ = _run(["v4l2-ctl", "-d", dev, "--list-formats-ext"])
    return parse_formats(out) if rc == 0 else []


def _usable(fmts):
    return [f for f in fmts if f["fourcc"] in ("MJPG", "YUYV")]


def stream_mode(fmts, max_w=LIVE_MAX_W):
    """A light mode for a live view: MJPEG if the camera has it (cheap over USB
    2.0), the largest one no wider than max_w, else the smallest available."""
    fm = _usable(fmts)
    if not fm:
        return None
    for want in ("MJPG", "YUYV"):
        c = [f for f in fm if f["fourcc"] == want and f["w"] <= max_w]
        if c:
            return max(c, key=lambda f: f["w"] * f["h"])
    return min(fm, key=lambda f: f["w"] * f["h"])


def still_mode(fmts):
    """The largest mode (MJPEG preferred at a tie), for a full-resolution still."""
    fm = _usable(fmts)
    if not fm:
        return None
    return max(fm, key=lambda f: (f["w"] * f["h"], f["fourcc"] == "MJPG"))


def mode_label(m):
    return "%dx%d %s" % (m["w"], m["h"], "mjpeg" if m["fourcc"] == "MJPG" else "raw") if m else "—"


# ---------------------------------------------------------------- controls
_CTRL_RE = re.compile(r"^\s*(\w+)\s+0x[0-9a-f]+\s+\((\w+)\)\s*:\s*(.*)$")


def parse_controls(text):
    """`v4l2-ctl --list-ctrls-menus` -> [{name, type, min, max, step, default,
    value, menu?}]. Read-only and inactive controls are left out."""
    out, cur = [], None
    for line in text.splitlines():
        m = _CTRL_RE.match(line)
        if m:
            name, typ, rest = m.groups()
            kv = dict(re.findall(r"(\w+)=(-?\d+)", rest))
            flags = re.search(r"flags=([\w,-]+)", rest)
            flags = flags.group(1) if flags else ""
            cur = None
            if typ not in ("int", "bool", "menu", "intmenu") or "read-only" in flags or "inactive" in flags:
                continue
            cur = {"name": name, "type": "menu" if typ == "intmenu" else typ,
                   "min": int(kv.get("min", 0)), "max": int(kv.get("max", 1)),
                   "step": max(1, int(kv.get("step", 1))),
                   "default": int(kv.get("default", 0)), "value": int(kv.get("value", 0))}
            if cur["type"] == "menu":
                cur["menu"] = {}
            out.append(cur)
            continue
        mm = re.match(r"^\s+(\d+):\s*(.+)$", line)
        if mm and cur is not None and cur.get("type") == "menu":
            cur["menu"][int(mm.group(1))] = mm.group(2).strip()
    return out


def controls(dev):
    if FAKE:
        out = []
        for c in FAKE_CONTROLS:
            c = dict(c)
            c["value"] = _fake_ctl.get(c["name"], c["value"])
            out.append(c)
        return out
    rc, out, _ = _run(["v4l2-ctl", "-d", dev, "--list-ctrls-menus"])
    return parse_controls(out) if rc == 0 else []


def set_control(dev, name, value):
    """Set one control. True on success. Works while a stream is running."""
    if FAKE:
        _fake_ctl[name] = int(value)
        return True
    rc, _, _ = _run(["v4l2-ctl", "-d", dev, "--set-ctrl", "%s=%d" % (name, int(value))])
    return rc == 0


def fake_control(name, default=0):
    return _fake_ctl.get(name, default)


# ---------------------------------------------------------------- lock + settle
def claim(dev, owner):
    """Advisory per-device lock. None when it's yours, else who has it."""
    if FAKE:
        return None
    if dev in _locks:
        return None
    path = os.path.join(_LOCK_DIR, "uvc-%s.lock" % os.path.basename(dev))
    try:
        os.makedirs(_LOCK_DIR, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            who = os.read(fd, 64).decode(errors="replace").strip() or "another app"
        finally:
            os.close(fd)
        return who
    name = str(owner).encode()[:64]
    os.pwrite(fd, name, 0)
    os.ftruncate(fd, len(name))
    _locks[dev] = fd
    return None


def release(dev):
    fd = _locks.pop(dev, None)
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass


def _settle(dev):
    gap = SETTLE - (time.time() - _last_close.get(dev, 0))
    if gap > 0:
        time.sleep(gap)


def _closed(dev):
    _last_close[dev] = time.time()


def _input_args(dev, mode):
    fmt = "mjpeg" if mode["fourcc"] == "MJPG" else "yuyv422"
    a = ["-f", "v4l2", "-input_format", fmt, "-video_size", "%dx%d" % (mode["w"], mode["h"])]
    fps = pick_fps(mode.get("fps") or [])
    if fps:
        a += ["-framerate", "%g" % fps]
    return a + ["-i", dev]


def pick_fps(rates, want=15.0):
    """The camera's lowest rate that is still >= `want` (less decoding on the
    A53), else its fastest. None when the camera lists none."""
    if not rates:
        return None
    ok = [r for r in rates if r >= want]
    return min(ok) if ok else max(rates)


# ---------------------------------------------------------------- live stream
def _test_pattern(w, h, t):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (w, h), (24, 24, 24))
    d = ImageDraw.Draw(im)
    step = max(8, w // 16)
    off = int(t * 20) % step
    for x in range(-step, w, step):
        d.line([(x + off, 0), (x + off, h)], fill=(70, 70, 70))
    for y in range(0, h, step):
        d.line([(0, y), (w, y)], fill=(70, 70, 70))
    return im


class Stream:
    """Live frames from one UVC device. A reader thread keeps only the newest
    frame, so the pipe never backs up and the view never lags. latest() returns
    (PIL RGB image, sequence number) or (None, 0) before the first frame."""

    def __init__(self, dev, mode, fake_source=None):
        self.dev, self.mode = dev, mode
        self.w, self.h = (mode["w"], mode["h"]) if mode else (640, 480)
        self.fake_source = fake_source
        self.proc = None
        self.error = ""
        self.kind = ""             # classify_error() of the failure, if any
        self._buf = None
        self._seq = 0
        self._img = (None, -1)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self.fps = 0.0

    def start(self):
        self._stop.clear()
        self.error, self.kind = "", ""
        if FAKE and os.environ.get("CP0_FAKE_UVC") == "busy":
            self.error, self.kind = "Device or resource busy", "busy"
            return False
        if FAKE:
            self._thread = threading.Thread(target=self._fake_loop, daemon=True)
            self._thread.start()
            return True
        if not shutil.which("ffmpeg"):
            self.error, self.kind = "ffmpeg is not installed", "absent"
            return False
        _settle(self.dev)
        argv = (["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
                + _input_args(self.dev, self.mode)
                + ["-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"])
        try:
            self.proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         bufsize=0)
        except OSError as e:
            self.error, self.kind = str(e), classify_error(str(e))
            return False
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return True

    def _loop(self):
        n = self.w * self.h * 3
        f = self.proc.stdout
        t0, count = time.time(), 0
        while not self._stop.is_set():
            buf = bytearray(n)
            view, got = memoryview(buf), 0
            while got < n:
                k = f.readinto(view[got:])
                if not k:
                    break
                got += k
            if got < n:
                break
            with self._lock:
                self._buf = bytes(buf)
                self._seq += 1
            count += 1
            dt = time.time() - t0
            if dt >= 2.0:
                self.fps, t0, count = count / dt, time.time(), 0
        if not self._stop.is_set():                 # ffmpeg died on its own
            err = b""
            try:
                err = self.proc.stderr.read() or b""
            except Exception:  # noqa: BLE001
                pass
            text = err.decode(errors="replace").strip().splitlines()
            self.error = text[-1] if text else "the camera stopped sending pictures"
            self.kind = classify_error(err.decode(errors="replace")) or "stopped"

    def _fake_loop(self):
        t0 = time.time()
        while not self._stop.is_set():
            t = time.time() - t0
            im = (self.fake_source(self.w, self.h, t) if self.fake_source
                  else _test_pattern(self.w, self.h, t))
            with self._lock:
                self._img_fake = im
                self._seq += 1
            self.fps = 10.0
            time.sleep(0.1)

    def latest(self):
        with self._lock:
            seq = self._seq
            if FAKE:
                return getattr(self, "_img_fake", None), seq
            buf = self._buf
        if buf is None:
            return None, 0
        if self._img[1] == seq:
            return self._img[0], seq
        from PIL import Image
        im = Image.frombytes("RGB", (self.w, self.h), buf)
        self._img = (im, seq)
        return im, seq

    def running(self):
        if FAKE:
            return self._thread is not None and not self._stop.is_set()
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        self._stop.set()
        p, self.proc = self.proc, None
        if p is not None:
            try:
                p.terminate()
                p.wait(timeout=CLOSE_GRACE)
            except Exception:  # noqa: BLE001
                try:
                    p.kill()
                    p.wait(timeout=1)
                except Exception:  # noqa: BLE001
                    pass
            _closed(self.dev)


# ---------------------------------------------------------------- stills
def snapshot(dev, mode, path, skip=5, fake_image=None):
    """Capture one JPEG at `mode` to `path`. Throws the first `skip` frames away
    so auto-exposure settles. Returns (path, '') or (None, error). Stop any
    Stream on this device first."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if FAKE:
        im = fake_image if fake_image is not None else _test_pattern(mode["w"], mode["h"], 0)
        im.convert("RGB").save(path, "JPEG", quality=92)
        return path, ""
    _settle(dev)
    argv = (["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
            + _input_args(dev, mode)
            + ["-frames:v", str(skip + 1), "-update", "1", "-q:v", "2", path])
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        _closed(dev)
        return None, "the camera did not answer"
    _closed(dev)
    if r.returncode != 0 or not os.path.exists(path):
        lines = (r.stderr or "").strip().splitlines()
        return None, (lines[-1] if lines else "capture failed")
    return path, ""


# ---------------------------------------------------------------- CLI
def _selftest():
    global FAKE
    FAKE = True
    fx = """ioctl: VIDIOC_ENUM_FMT
	Type: Video Capture

	[0]: 'MJPG' (Motion-JPEG, compressed)
		Size: Discrete 1280x720
			Interval: Discrete 0.033s (30.000 fps)
		Size: Discrete 640x480
			Interval: Discrete 0.033s (30.000 fps)
			Interval: Discrete 0.067s (15.000 fps)
	[1]: 'YUYV' (YUYV 4:2:2)
		Size: Discrete 640x480
			Interval: Discrete 0.033s (30.000 fps)
"""
    cx = """
User Controls

                     brightness 0x00980900 (int)    : min=-64 max=64 step=1 default=0 value=12
                       contrast 0x00980901 (int)    : min=0 max=64 step=1 default=32 value=32
        white_balance_automatic 0x0098090c (bool)   : default=1 value=1
           power_line_frequency 0x00980918 (menu)   : min=0 max=2 default=1 value=2 (60 Hz)
				0: Disabled
				1: 50 Hz
				2: 60 Hz
      white_balance_temperature 0x0098091a (int)    : min=2800 max=6500 step=1 default=4600 value=4600 flags=inactive
"""
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    f = parse_formats(fx)
    ck("formats parsed", len(f) == 3 and f[0]["w"] == 1280 and f[0]["fps"] == [30.0])
    ck("fps list", [x for x in f if x["w"] == 640 and x["fourcc"] == "MJPG"][0]["fps"] == [30.0, 15.0])
    ck("stream mode = 640 mjpeg", stream_mode(f) == [x for x in f if x["w"] == 640 and x["fourcc"] == "MJPG"][0])
    ck("still mode = largest", still_mode(f)["w"] == 1280)
    c = parse_controls(cx)
    names = [x["name"] for x in c]
    ck("controls parsed", names == ["brightness", "contrast", "white_balance_automatic", "power_line_frequency"])
    ck("inactive skipped", "white_balance_temperature" not in names)
    ck("menu items", c[3]["menu"] == {0: "Disabled", 1: "50 Hz", 2: "60 Hz"} and c[3]["value"] == 2)
    ck("bool parsed", c[2]["type"] == "bool" and c[2]["max"] == 1)
    ck("classify busy", classify_error("Device or resource busy") == "busy")
    ck("classify perm", classify_error("Permission denied") == "permission")
    ck("fake device", devices()[0]["dev"] == FAKE_DEV["dev"])
    s = Stream(FAKE_DEV["dev"], {"fourcc": "MJPG", "w": 160, "h": 120, "fps": [30.0]})
    s.start()
    t0 = time.time()
    im = None
    while time.time() - t0 < 2 and im is None:
        im, _ = s.latest()
        time.sleep(0.05)
    s.stop()
    ck("fake stream frame", im is not None and im.size == (160, 120))
    ok = all(x["ok"] for x in checks)
    return {"ok": ok, "passed": sum(x["ok"] for x in checks), "total": len(checks), "checks": checks}


def _main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "status":
        r = status()
    elif cmd == "devices":
        r = devices()
    elif cmd == "formats" and len(argv) > 2:
        r = formats(argv[2])
    elif cmd == "controls" and len(argv) > 2:
        r = controls(argv[2])
    elif cmd == "selftest":
        r = _selftest()
    else:
        print("usage: python3 -m uvc status | devices | formats DEV | controls DEV | selftest")
        return 2
    print(json.dumps(r, indent=1))
    return 0 if not (isinstance(r, dict) and r.get("ok") is False) else 1


if __name__ == "__main__":
    import sys
    sys.exit(_main(sys.argv))
