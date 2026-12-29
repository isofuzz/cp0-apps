#!/usr/bin/env python3
"""Control an Android TV or Google TV over adb. No UI code.

The TV is driven with `adb` keyevents over the network (port 5555), so it needs
network debugging turned on in the TV's developer options. Nothing goes through
Home Assistant or the Android TV Remote protocol, and no secret is needed.

Configuration: TV_ADDR in ~/.config/cp0/settings (or env CP0_TV_ADDR), the TV's
address as host or host:port, e.g. 192.168.1.50:5555.

The TV has to approve this device's adb key once: accept the "Allow USB
debugging?" prompt on the TV. After that `adb connect` needs no interaction.

main.py (the on-screen remote) and cli.py both import this. With CP0_FAKE=1,
or when headless without CP0_REAL=1, it reports 'ready' and press()/launch() do
nothing, so the preview renders.
"""
import os
import shutil
import subprocess

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = True


def _setting(name):
    if cp0 is not None and hasattr(cp0, "setting"):
        return cp0.setting(name)
    return os.environ.get("CP0_" + name)


ADDR_KEY = "TV_ADDR"
NEED_ADDR = "set %s in ~/.config/cp0/settings" % ADDR_KEY
ADDR = (_setting(ADDR_KEY) or "").strip()
if ADDR and ":" not in ADDR:
    ADDR += ":5555"


def _adb_bin():
    return shutil.which("adb") or next(
        (p for p in ("/usr/bin/adb", "/usr/local/bin/adb") if os.path.exists(p)), "adb")


ADB = _adb_bin()

# Cardputer key / action -> Android keycode. These are what the remote sends.
KEYCODES = {
    "up": 19, "down": 20, "left": 21, "right": 22, "center": 23,
    "back": 4, "home": 3, "menu": 82,
    "volup": 24, "voldown": 25, "mute": 164,
    "power": 26, "playpause": 85, "next": 87, "prev": 88,
    "rewind": 89, "forward": 90,
}

# App shortcuts: (key, label, package). `cp0-tv apps` shows which are installed.
APPS = [
    ("n", "netflix", "com.netflix.ninja"),
    ("a", "max", "com.wbd.stream"),
    ("j", "jellyfin", "org.jellyfin.androidtv"),
    ("g", "moonlight", "com.limelight"),
    ("s", "steamlink", "com.valvesoftware.steamlink"),
]
APP_BY_KEY = {k: (lbl, pkg) for (k, lbl, pkg) in APPS}


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()


def _run(args, timeout=6):
    try:
        r = subprocess.run([ADB] + args, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except FileNotFoundError:
        return 127, "", "adb not installed"
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except Exception as e:  # noqa: BLE001
        return 1, "", str(e)[:80]


def have_adb():
    return bool(shutil.which(ADB) or os.path.exists(ADB))


def addr_set():
    return bool(ADDR)


def state():
    """TV connection state: 'ready' | 'unauthorized' | 'offline' | 'absent' |
    'no-adb' | 'no-addr'. 'unauthorized' means the TV hasn't approved this
    device's adb key yet."""
    if FAKE:
        return "ready"
    if not ADDR:
        return "no-addr"
    if not have_adb():
        return "no-adb"
    rc, out, _ = _run(["devices"], timeout=6)
    if rc != 0:
        return "absent"
    for line in out.splitlines()[1:]:
        if line.startswith(ADDR):
            tag = line.split()[-1] if len(line.split()) > 1 else "offline"
            return {"device": "ready", "unauthorized": "unauthorized",
                    "offline": "offline"}.get(tag, tag)
    return "absent"


def connect(timeout=8):
    """adb connect to the TV; returns (state, message)."""
    if FAKE:
        return "ready", "connected (sample)"
    if not ADDR:
        return "no-addr", NEED_ADDR
    if not have_adb():
        return "no-adb", "adb not installed, run: sudo apt-get install -y adb"
    rc, out, err = _run(["connect", ADDR], timeout=timeout)
    st = state()
    msg = (out or err or "").splitlines()[-1] if (out or err) else ""
    return st, msg


def press(name):
    """Send one keyevent (by action name). Returns (ok, message)."""
    code = KEYCODES.get(name)
    if code is None:
        return False, "unknown key %r" % name
    if FAKE:
        return True, name
    rc, _, err = _run(["-s", ADDR, "shell", "input", "keyevent", str(code)], timeout=5)
    return rc == 0, (name if rc == 0 else (err or "failed"))


def launch(pkg):
    if FAKE:
        return True, pkg
    rc, _, err = _run(["-s", ADDR, "shell", "monkey", "-p", pkg,
                       "-c", "android.intent.category.LAUNCHER", "1"], timeout=8)
    return rc == 0, (pkg if rc == 0 else (err or "failed"))


def type_text(s):
    """Type into a focused text field (e.g. a search box)."""
    if not s:
        return True, ""
    if FAKE:
        return True, s
    esc = s.replace(" ", "%s")       # adb input text uses %s for space
    rc, _, err = _run(["-s", ADDR, "shell", "input", "text", esc], timeout=6)
    return rc == 0, (s if rc == 0 else (err or "failed"))


def installed_packages():
    """Which of the known app packages are actually on the TV (for `cp0-tv apps`)."""
    if FAKE:
        return {pkg for (_, _, pkg) in APPS}
    rc, out, _ = _run(["-s", ADDR, "shell", "pm", "list", "packages"], timeout=8)
    if rc != 0:
        return set()
    present = {ln.split(":", 1)[1].strip() for ln in out.splitlines() if ":" in ln}
    return {pkg for (_, _, pkg) in APPS if pkg in present}
