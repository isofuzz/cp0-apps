#!/usr/bin/env python3
"""arcade: browse a RomM library, download a game and launch it in RetroArch.

This is only the launcher: pick a platform, pick a game, and it downloads the
ROM (cached on the device) and replaces itself with RetroArch in fullscreen.
Quitting RetroArch (Esc) returns to the home screen with nothing left running.

Settings (~/.config/cp0/settings, or env CP0_<NAME>):
    ARCADE_URL         the RomM server, e.g. https://romm.example.com
    ARCADE_VERIFY_TLS  set to 0 for a server with a self-signed or private-CA
                       certificate (default: verify)
Login, set once on the device:
    cp0-secret set ROMM_USER
    cp0-secret set ROMM_PASS

Only NES, Game Boy and Game Boy Color are enabled. GBA, SNES, Genesis, SMS and
PC Engine can be added (see CORES below and install.sh). PSX, N64 and PSP are
too heavy for the CPU, and the panel has no GPU scanout.

Preview without a device:  tools/cp0-preview apps/arcade --no-net

Not yet tested on the device:
  1. whether RetroArch can draw to the SPI panel at all (see the video_driver
     notes at the top of arcade.cfg). This is the main unknown.
  2. how the keyboard-to-gamepad bindings feel.
  3. the RomM JSON field names and platform slugs.
"""
import base64
import glob
import os
import re
import shutil
import urllib.parse

import cp0

try:
    import requests
    import urllib3
    urllib3.disable_warnings()
except ImportError:
    requests = None

HERE = os.path.dirname(os.path.realpath(__file__))
ROMDIR = os.path.join(HERE, "data", "roms")   # gitignored; not /tmp (32 MB tmpfs)
RA_CFG = os.path.expanduser("~/.config/retroarch/arcade.cfg")

# RomM platform slug (IGDB style) -> libretro core basename. The .so is found by
# glob, so the architecture directory doesn't matter. The slug fields
# (platform_slug / platform_fs_slug) match RomM's OpenAPI schema. RomM also has
# platform.libretro_slug; the explicit list here decides which cores are on.
#
# Only the 8-bit systems are on: NES, Game Boy and Game Boy Color. They are
# easy for the A53 and small to download, which makes them a good first test of
# the download, launch and video path.
#
# To enable more systems:
#   1. add their packages to CORES= in install.sh:
#        GBA   -> libretro-mgba          SNES -> libretro-snes9x
#        Genesis/SMS/GG -> libretro-genesisplusgx
#        PC Engine -> libretro-beetle-pce-fast
#   2. uncomment the matching lines in HEAVIER below and merge them into CORES.
# PSX, N64 and PSP are left out: too heavy for 1 GHz, and no GPU scanout.
CORES = {
    "nes": "nestopia", "famicom": "nestopia", "fds": "nestopia",
    "gb": "gambatte", "gbc": "gambatte", "game-boy": "gambatte", "game-boy-color": "gambatte",
}
HEAVIER = {
    # "gba": "mgba", "game-boy-advance": "mgba",
    # "snes": "snes9x", "sfam": "snes9x", "super-famicom": "snes9x",
    # "super-nintendo-entertainment-system": "snes9x",
    # "genesis": "genesis_plus_gx", "genesis-slash-megadrive": "genesis_plus_gx",
    # "sega-mega-drive-slash-genesis": "genesis_plus_gx", "megadrive": "genesis_plus_gx",
    # "sms": "genesis_plus_gx", "sega-master-system": "genesis_plus_gx",
    # "sega-master-system-slash-mark-iii": "genesis_plus_gx",
    # "gamegear": "genesis_plus_gx", "game-gear": "genesis_plus_gx",
    # "turbografx-16-slash-pc-engine": "mednafen_pce_fast", "turbografx16--1": "mednafen_pce_fast",
    # "pc-engine": "mednafen_pce_fast",
}


NO_NET = os.environ.get("CP0_NO_NET") == "1"
DEMO_EMPTY = os.environ.get("CP0_DEMO_EMPTY") == "1"   # preview-only
DEMO_ERROR = os.environ.get("CP0_DEMO_ERROR") == "1"   # preview-only


def _setting(name):
    if hasattr(cp0, "setting"):
        return cp0.setting(name)
    return os.environ.get("CP0_" + name)


URL_KEY = "ARCADE_URL"


def cfg():
    # older installs kept the URL in the secret ROMM_URL
    url = (_setting(URL_KEY) or cp0.secret("ROMM_URL") or "").rstrip("/")
    user, pw = cp0.secret("ROMM_USER"), cp0.secret("ROMM_PASS")
    if NO_NET and not (user and pw):
        user = pw = "demo"
    return url, user, pw


def _headers():
    _, user, pw = cfg()
    tok = base64.b64encode(("%s:%s" % (user, pw)).encode()).decode()
    return {"Authorization": "Basic " + tok}


def _verify_for(url):
    """Verify TLS unless ARCADE_VERIFY_TLS=0. Verifying by default keeps the
    password from going to an impostor server."""
    return _setting("ARCADE_VERIFY_TLS") != "0"


def _safe(name):
    """One safe path component: basename only, conservative charset."""
    name = os.path.basename((name or "").strip().replace("\\", "/"))
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name).lstrip(".")
    return name or "rom"


def api(path, **params):
    url, _, _ = cfg()
    r = requests.get(url + path, params=params or None, headers=_headers(), timeout=30, verify=_verify_for(url))
    if r.status_code in (401, 403):
        raise RuntimeError("login rejected (check ROMM_USER / ROMM_PASS)")
    r.raise_for_status()
    return r.json()


def list_platforms():
    if NO_NET:
        if DEMO_ERROR:
            raise RuntimeError("connection refused")
        if DEMO_EMPTY:
            return []
        return [{"id": 1, "name": "Game Boy", "slug": "gb", "rom_count": 7},
                {"id": 2, "name": "Game Boy Color", "slug": "gbc", "rom_count": 5},
                {"id": 3, "name": "NES", "slug": "nes", "rom_count": 12}]
    data = api("/api/platforms")
    rows = data if isinstance(data, list) else data.get("items", [])
    # Only show platforms that have both ROMs and a core installed on the device,
    # so you never drill into a platform just to hit "no core for this platform".
    return [p for p in rows
            if (p.get("rom_count") or p.get("roms_count") or 0) >= 1
            and _platform_playable(p)]


def _platform_playable(p):
    """True if a libretro core for this platform is in CORES (by either slug)."""
    for key in (p.get("slug"), p.get("fs_slug")):
        if key and key.lower() in CORES:
            return True
    return False


def list_roms(platform_id):
    if NO_NET:
        if DEMO_EMPTY:
            return []
        return [{"id": 10, "name": "Tetris", "fs_name": "Tetris.gb", "platform_slug": "gb",
                 "files": [{"file_name": "Tetris.gb"}]},
                {"id": 11, "name": "Link's Awakening", "fs_name": "Zelda.gb", "platform_slug": "gb",
                 "files": [{"file_name": "Zelda.gb"}]}]
    data = api("/api/roms", platform_ids=platform_id, order_by="name", order_dir="asc", limit=80)
    return data if isinstance(data, list) else data.get("items", [])


def rom_filename(rom):
    # /api/roms list items (SimpleRomSchema) carry the filename as fs_name;
    # a multi-file rom (RomFileSchema in .files) is handled if present.
    if rom.get("fs_name"):
        return rom["fs_name"]
    files = rom.get("files") or []
    if files:
        return files[0].get("file_name") or files[0].get("filename")
    return rom.get("file_name")


def core_for(rom, platform):
    if cp0.HEADLESS:
        return "/fake/gambatte_libretro.so"
    for key in (rom.get("platform_slug"), rom.get("platform_fs_slug"),
                platform.get("slug"), platform.get("fs_slug")):
        if key and key.lower() in CORES:
            name = CORES[key.lower()]
            hits = (glob.glob("/usr/lib/*/libretro/%s_libretro.so" % name)
                    + glob.glob(os.path.expanduser("~/.config/retroarch/cores/%s_libretro.so" % name)))
            if hits:
                return hits[0]
    return None


def download(app, rom, platform):
    raw = rom_filename(rom)
    if not raw:
        raise RuntimeError("cannot find the ROM file name")
    slug = _safe(rom.get("platform_slug") or platform.get("slug") or "misc")
    fname = _safe(raw)                       # sanitized name for the LOCAL path
    d = os.path.join(ROMDIR, slug)
    os.makedirs(d, exist_ok=True)
    dest = os.path.join(d, fname)
    # a hostile server's file name must never escape ROMDIR
    if not os.path.realpath(dest).startswith(os.path.realpath(ROMDIR) + os.sep):
        raise RuntimeError("unsafe rom path")
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        return dest  # cached
    if NO_NET or cp0.HEADLESS:
        return dest  # preview: no download
    url, _, _ = cfg()
    full = "%s/api/roms/%s/content/%s" % (url, rom["id"], urllib.parse.quote(raw))
    tmp = dest + ".part"
    with requests.get(full, headers=_headers(), timeout=120, verify=_verify_for(url), stream=True) as r:
        r.raise_for_status()
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                f.write(chunk)
                got += len(chunk)
                if total:
                    app.clear()
                    app.title("arcade")
                    app.text(8, 50, "downloading", size=15)
                    app.text(8, 70, fname[:36], size=12, color=cp0.MID)
                    app.rect(8, 96, cp0.W - 16, 8, color=cp0.DIM)
                    fillw = int((cp0.W - 16) * got / total)
                    if fillw >= 1:
                        app.rect(8, 96, fillw, 8, fill=cp0.WHITE)
                    app.show()
    os.replace(tmp, dest)
    return dest


def launch(app, core, rompath):
    """Hand the screen to RetroArch and replace this process, so when RetroArch
    exits the device returns to the home screen with nothing left running."""
    app.clear()
    app.title("arcade")
    app.text(0, 75, "launching...", size=15, color=cp0.MID, align="center", width=cp0.W)
    app.show()
    cmd = ["retroarch"]
    if os.path.exists(RA_CFG):
        cmd += ["--config", RA_CFG]
    cmd += ["-L", core, rompath, "--fullscreen"]
    # lower CPU and IO priority on a 1 GHz / 414 MB device
    if shutil.which("ionice"):
        cmd = ["ionice", "-c", "3"] + cmd
    if shutil.which("nice"):
        cmd = ["nice", "-n", "5"] + cmd
    if cp0.HEADLESS:
        print("cp0: would exec:", " ".join(cmd))
        app.quit()
        return
    app._close()  # release the framebuffer and keyboard for RetroArch
    os.execvp(cmd[0], cmd)


# ---------------------------------------------------------------- UI

def load(app, label, fn):
    app.busy(label)
    job = app.background(fn)
    while app.running and not job["done"]:
        app.keys(0.1)
    if not app.running:
        return None
    if "error" in job:
        app.message("could not reach RomM:\n\n" + job["error"], "arcade")
        return None
    return job.get("result")


def fit(s, n=32):
    s = str(s)
    return s if len(s) <= n else s[:n]


def disk_use():
    if not os.path.isdir(ROMDIR):
        return 0.0
    return sum(os.path.getsize(os.path.join(dp, f))
               for dp, _, fs in os.walk(ROMDIR) for f in fs) / (1024 * 1024)


def play_flow(app):
    plats = load(app, "loading platforms...", list_platforms)
    if plats is None:
        return  # error / esc already handled
    if not plats:
        app.message("no games in the RomM library yet", "arcade")
        return
    plabels = [fit("%s (%s)" % (p.get("name", "?"), p.get("rom_count") or p.get("roms_count") or 0)) for p in plats]
    psel = 0
    while app.running:
        pi = app.menu(plabels, "platforms", selected=psel, hint="enter open  esc back")
        if pi is None:
            return
        psel = pi
        platform = plats[pi]
        roms = load(app, "loading games...", lambda pid=platform["id"]: list_roms(pid))
        if roms is None:
            continue
        if not roms:
            app.message("no games for %s" % platform.get("name", "this platform"), "arcade")
            continue
        rlabels = [fit(r.get("name") or r.get("fs_name") or "?") for r in roms]
        rsel = 0
        while app.running:
            ri = app.menu(rlabels, platform.get("name", "games")[:28], selected=rsel, hint="enter play  esc back")
            if ri is None:
                break
            rsel = ri
            rom = roms[ri]
            core = core_for(rom, platform)
            if not core:
                app.message("No emulator core on the device for this platform.\n\n"
                            "Enabled: NES, Game Boy, Game Boy Color.\n"
                            "More can be added, see install.sh.",
                            "arcade")
                continue
            try:
                rompath = load(app, "preparing...", lambda: download(app, rom, platform))
                if rompath is None:
                    continue
            except Exception as e:  # noqa: BLE001
                app.message("download failed:\n\n%s" % e, "arcade")
                continue
            launch(app, core, rompath)
            return  # launch() execs RetroArch; only reached in headless preview


def clean_flow(app):
    mb = disk_use()
    if mb == 0:
        app.message("No games downloaded yet.", "arcade")
        return
    i = app.menu(["keep them", "delete all downloads"],
                 "downloads: %.0f MB" % mb, hint="enter choose  esc back")
    if i == 1:
        shutil.rmtree(ROMDIR, ignore_errors=True)
        app.message("Cleared.", "arcade")


def main():
    app = cp0.App("arcade", fps=10)
    if requests is None:
        app.message("python 'requests' is missing on this device.", "arcade")
        return
    url, user, pw = cfg()
    if not url and not NO_NET:
        app.message("No RomM server set.\n\nSet %s in\n~/.config/cp0/settings" % URL_KEY,
                    "arcade")
        return
    if not (user and pw):
        app.message("No RomM login set.\n\nOn the device:\n  cp0-secret set ROMM_USER\n  cp0-secret set ROMM_PASS",
                    "arcade")
        return
    if not cp0.HEADLESS and not any(os.access(os.path.join(p, "retroarch"), os.X_OK)
                                    for p in os.environ.get("PATH", "/usr/bin:/bin").split(":")):
        app.message("RetroArch is not installed.\nSee apps/arcade/install.sh.", "arcade")
        return
    sel = 0
    while app.running:
        i = app.menu(["browse & play", "downloads / free space"], "arcade", selected=sel, hint="enter open  esc quit")
        if i is None:
            return
        sel = i
        try:
            if i == 0:
                play_flow(app)
            else:
                clean_flow(app)
        except Exception as e:  # noqa: BLE001
            app.message("error:\n\n%s" % e, "arcade")


if __name__ == "__main__":
    main()
