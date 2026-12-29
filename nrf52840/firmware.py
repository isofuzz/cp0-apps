"""firmware.py: mode -> firmware mapping, fetch, and flash for the nRF52840 dongle.

UI-free (no cp0 import); stays LOCAL to this app (consumers never flash). The
driver it pairs with was promoted to apps/sdk/python/nrf52840.py. The flash path reuses
the shape of apps/flasher/flasher.py: run the flasher as a subprocess, stream
its stdout, and report progress through a `progress(pct, msg)` callback -- never
import the flashing tool, and degrade to a clear "not installed" error when it
is missing. (flasher.py does this with esptool; here it is nrfutil / a UF2 copy.)

=============================================================================
EVERYTHING HERE IS HARDWARE/FIRMWARE-DEPENDENT AND UNVERIFIED (no dongle).
=============================================================================
Two flash mechanisms, because nRF52840 dongles ship with different bootloaders:

  * "dfu"  Nordic Open Bootloader (e.g. the PCA10059 dongle): a signed DFU .zip
           flashed over the USB-serial bootloader with `nrfutil` (or the pure-
           python `adafruit-nrfutil`). The dongle must be in bootloader mode
           (tap RESET). We shell out; we never import nrfutil.
  * "uf2"  UF2 bootloaders (Makerdiary, many April Brother builds): copy a .uf2
           file onto the mounted bootloader volume (double-tap RESET to mount).

The exact board target decides the firmware build AND the mechanism, so BOTH are
configurable (see settings below). The GitHub asset names, the DFU package
layout, the bootloader trigger, and the mount path can only be confirmed with
the dongle in hand -- every real branch is gated on FAKE and flagged.
"""
import os
import shutil
import subprocess
import time

FAKE = (os.environ.get("CP0_HEADLESS") == "1" and os.environ.get("CP0_REAL") != "1") \
    or os.environ.get("CP0_NRF_FAKE") == "1"

DATA_DIR = os.path.expanduser(os.environ.get("CP0_NRF52840_DATA", "~/apps/nrf52840/data"))
FIRMWARE_DIR = os.path.join(DATA_DIR, "firmware")

# Board targets the user can pick / configure. method is the default flash
# mechanism for that board; both are overridable via settings (below).
BOARDS = {
    "pca10059":   {"label": "Nordic nRF52840 Dongle (PCA10059)", "method": "dfu"},
    "makerdiary": {"label": "Makerdiary nRF52840 MDK",           "method": "uf2"},
    "april":      {"label": "April Brother nRF52840",            "method": "uf2"},
}
DEFAULT_BOARD = "pca10059"

# mode key -> where to get the firmware. asset_hint is matched against release
# asset names when fetching; doc is the human page to read if auto-fetch fails.
# Asset names are BEST-GUESS and MUST be confirmed against the live releases.
FIRMWARE_SOURCES = {
    "esb": {
        "repo": "RoganDawes/LOGITacker",
        "asset_hint": {"dfu": "logitacker", "uf2": "logitacker"},
        "doc": "https://github.com/RoganDawes/LOGITacker/releases",
    },
    "ble": {
        "repo": "nccgroup/Sniffle",
        "asset_hint": {"dfu": "sniffle", "uf2": "sniffle"},
        "doc": "https://github.com/nccgroup/Sniffle/releases",
    },
    "zigbee": {
        "repo": "NordicSemiconductor/nRF-Sniffer-for-802.15.4",
        "asset_hint": {"dfu": "nrf52840dongle", "uf2": "nrf52840dongle"},
        "doc": "https://github.com/NordicSemiconductor/nRF-Sniffer-for-802.15.4/releases",
    },
    "ble_hijack": {
        "repo": "decoded-fr/InjectaBLE",
        "asset_hint": {"dfu": "injectable", "uf2": "injectable"},
        "doc": "https://github.com/decoded-fr/InjectaBLE",
    },
    "zigbee_coord": {
        "repo": "zigpy/zigpy",
        "asset_hint": {"dfu": "zboss", "uf2": "zboss"},
        "doc": "https://github.com/zigpy/zigpy",
    },
}


# ---------------------------------------------------------------- settings
def _setting(name, default=None):
    """Read a cp0 setting WITHOUT importing cp0 (keeps this module UI-free):
    env CP0_<NAME> first, then NAME=value lines in ~/.config/cp0/settings. Same
    contract as cp0.setting(), so it is configurable the documented way."""
    env = os.environ.get("CP0_" + name)
    if env:
        return env
    try:
        path = os.path.expanduser("~/.config/cp0/settings")
        for line in open(path):
            k, _, v = line.rstrip("\n").partition("=")
            if k.strip() == name and v.strip():
                return v.strip()
    except OSError:
        pass
    return default


def board():
    """The configured board target (setting NRF52840_BOARD), else the default."""
    b = (_setting("NRF52840_BOARD") or DEFAULT_BOARD).lower()
    return b if b in BOARDS else DEFAULT_BOARD


def flash_method():
    """The flash mechanism: setting NRF52840_FLASH ('dfu'|'uf2'), else the
    board's default."""
    m = (_setting("NRF52840_FLASH") or BOARDS[board()]["method"]).lower()
    return m if m in ("dfu", "uf2") else BOARDS[board()]["method"]


# ---------------------------------------------------------------- tool presence
def nrfutil_cmd():
    """The nrfutil-style flasher on PATH, or None. Tries nrfutil then
    adafruit-nrfutil."""
    for name in ("nrfutil", "adafruit-nrfutil"):
        if shutil.which(name):
            return name
    return None


DFU_HINT = ("nrfutil not installed. run: pip install --user adafruit-nrfutil "
            "(or install Nordic's nrfutil)")


# ---------------------------------------------------------------- local images
def local_image(mode, method=None):
    """A firmware file already in FIRMWARE_DIR for this mode, or None. Matches
    the mode key and the method's extension (.zip for dfu, .uf2 for uf2)."""
    method = method or flash_method()
    ext = ".zip" if method == "dfu" else ".uf2"
    try:
        names = sorted(os.listdir(FIRMWARE_DIR))
    except OSError:
        return None
    for name in names:
        if name.endswith(ext) and mode in name.lower():
            return os.path.join(FIRMWARE_DIR, name)
    return None


def human_size(n):
    if n is None:
        return "--"
    n = float(n)
    for u in ("B", "K", "M"):
        if n < 1024 or u == "M":
            return ("%d%s" % (int(n), u)) if u == "B" else ("%.1f%s" % (n, u))
        n /= 1024.0


# ---------------------------------------------------------------- fetch
def fetch_firmware(mode, board_key=None, method=None, progress=None):
    """Download the right release asset for `mode` into FIRMWARE_DIR.

    Returns {ok, path, error, doc}. UNVERIFIED: the GitHub asset-name match is a
    best guess, so on a miss we return ok=False with the releases page to open
    by hand. FAKE simulates a download and returns a placeholder path."""
    src = FIRMWARE_SOURCES.get(mode)
    if not src:
        return {"ok": False, "error": "unknown mode %r" % mode, "doc": None}
    method = method or flash_method()
    ext = ".zip" if method == "dfu" else ".uf2"
    os.makedirs(FIRMWARE_DIR, exist_ok=True)
    if FAKE:
        for pct in range(0, 101, 20):
            if progress:
                progress(pct, "downloading %s %d%%" % (src["repo"].split("/")[-1], pct))
            time.sleep(0.02)
        path = os.path.join(FIRMWARE_DIR, "%s-%s%s" % (mode, board_key or board(), ext))
        return {"ok": True, "path": path, "error": None, "doc": src["doc"]}
    # --- real fetch (UNVERIFIED) ---------------------------------------------
    try:
        import json
        import urllib.request
        api = "https://api.github.com/repos/%s/releases/latest" % src["repo"]
        if progress:
            progress(5, "querying releases...")
        req = urllib.request.Request(api, headers={"User-Agent": "cp0-nrf52840"})
        with urllib.request.urlopen(req, timeout=15) as r:
            rel = json.load(r)
        hint = src["asset_hint"].get(method, mode)
        asset = None
        for a in rel.get("assets", []):
            nm = a.get("name", "").lower()
            if nm.endswith(ext) and (hint in nm or mode in nm):
                asset = a
                break
        if not asset:
            return {"ok": False, "path": None, "doc": src["doc"],
                    "error": "no %s asset matched; fetch by hand from the releases page" % ext}
        url = asset["browser_download_url"]
        dest = os.path.join(FIRMWARE_DIR, asset["name"])
        if progress:
            progress(20, "downloading %s" % asset["name"][:28])
        with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)
        if progress:
            progress(100, "downloaded")
        return {"ok": True, "path": dest, "error": None, "doc": src["doc"]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "path": None, "doc": src["doc"],
                "error": "%s: %s" % (type(e).__name__, str(e)[:80])}


# ---------------------------------------------------------------- flash
def _stream(args, progress, timeout=300):
    """Run a flasher subprocess, stream stdout, call progress on each % line.
    Returns (rc, last_line). Mirrors flasher.py's _stream()."""
    import re
    try:
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, bufsize=1)
    except FileNotFoundError:
        return 127, "flasher not found"
    last = ""
    deadline = time.time() + timeout
    pct_re = re.compile(r"(\d+)\s*%")
    for line in iter(p.stdout.readline, ""):
        line = line.rstrip()
        if line:
            last = line
        m = pct_re.search(line)
        if m and progress:
            progress(int(m.group(1)), line[:46])
        if time.time() > deadline:
            p.kill()
            return 124, "timeout"
    p.wait()
    if progress and p.returncode == 0:
        progress(100, "done")
    return p.returncode, last


def flash(mode, image_path, method=None, dfu_port=None, dfu_volume=None,
          progress=None):
    """Flash `image_path` onto the dongle for `mode`. Returns {ok, error, mode}.

    ENTIRELY UNVERIFIED (no dongle). The dongle must be in bootloader mode first
    (the UI tells the user to tap RESET). FAKE simulates progress end-to-end."""
    method = method or flash_method()
    if FAKE:
        for pct in range(0, 101, 10):
            if progress:
                progress(pct, "%s flash %d%%" % (method, pct))
            time.sleep(0.03)
        return {"ok": True, "error": None, "mode": mode}

    if method == "uf2":
        # Copy the .uf2 onto the mounted bootloader volume; it reboots itself.
        if not dfu_volume or not os.path.isdir(dfu_volume):
            return {"ok": False, "mode": mode,
                    "error": "no UF2 bootloader volume mounted (double-tap RESET)"}
        if not image_path or not os.path.isfile(image_path):
            return {"ok": False, "mode": mode, "error": "no firmware image: %s" % image_path}
        try:
            if progress:
                progress(10, "copying UF2...")
            shutil.copy(image_path, os.path.join(dfu_volume, os.path.basename(image_path)))
            if progress:
                progress(100, "copied; dongle rebooting")
            return {"ok": True, "error": None, "mode": mode}
        except OSError as e:
            return {"ok": False, "mode": mode, "error": "copy failed: %s" % e}

    # --- dfu via nrfutil -----------------------------------------------------
    cmd = nrfutil_cmd()
    if not cmd:
        return {"ok": False, "mode": mode, "error": DFU_HINT}
    if not image_path or not os.path.isfile(image_path):
        return {"ok": False, "mode": mode, "error": "no firmware package: %s" % image_path}
    # adafruit-nrfutil and Nordic nrfutil share this serial-DFU shape; the exact
    # subcommand/flags MUST be confirmed on the dongle.
    args = [cmd, "dfu", "usb-serial", "-pkg", image_path, "-p", dfu_port or "/dev/ttyACM0"]
    rc, last = _stream(args, progress, timeout=300)
    if rc == 127:
        return {"ok": False, "mode": mode, "error": DFU_HINT}
    return {"ok": rc == 0, "mode": mode, "error": None if rc == 0 else last}


# ---------------------------------------------------------------- selftest
def _selftest():
    """Headless assertions: mode->source mapping, board/method settings, local
    image matching, a simulated fetch + flash. Run:
        CP0_HEADLESS=1 python3 firmware.py selftest"""
    assert set(FIRMWARE_SOURCES) == {"esb", "ble", "zigbee", "ble_hijack", "zigbee_coord"}
    assert FIRMWARE_SOURCES["esb"]["repo"] == "RoganDawes/LOGITacker"
    assert FIRMWARE_SOURCES["ble"]["repo"] == "nccgroup/Sniffle"
    assert FIRMWARE_SOURCES["zigbee"]["repo"].endswith("nRF-Sniffer-for-802.15.4")

    # board / method resolution + env override
    assert board() == DEFAULT_BOARD
    os.environ["CP0_NRF52840_BOARD"] = "makerdiary"
    assert board() == "makerdiary" and flash_method() == "uf2"
    os.environ["CP0_NRF52840_FLASH"] = "dfu"
    assert flash_method() == "dfu"
    os.environ.pop("CP0_NRF52840_BOARD")
    os.environ.pop("CP0_NRF52840_FLASH")

    assert human_size(983040) == "960.0K", human_size(983040)
    assert human_size(None) == "--"

    # simulated fetch (FAKE) returns a plausible path + the doc URL
    steps = []
    fr = fetch_firmware("ble", progress=lambda pct, msg: steps.append(pct))
    assert fr["ok"] and fr["path"].endswith(".zip"), fr
    assert steps and steps[-1] == 100 and fr["doc"], (steps, fr)

    # simulated flash (FAKE), both mechanisms
    steps.clear()
    res = flash("ble", "/tmp/x.zip", method="dfu", progress=lambda pct, msg: steps.append(pct))
    assert res["ok"] and res["mode"] == "ble" and steps[-1] == 100, (res, steps)
    res2 = flash("zigbee", "/tmp/x.uf2", method="uf2", progress=None)
    assert res2["ok"], res2

    print("firmware selftest: OK")
    return 0


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        os.environ.setdefault("CP0_HEADLESS", "1")
        FAKE = True
        sys.exit(_selftest())
