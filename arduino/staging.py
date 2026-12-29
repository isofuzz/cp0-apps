"""staging: pre-built firmware the flasher can flash without a build host.

Compile once (here, or on a laptop with esp-idf / arduino), stage the artifact
on the Cardputer, then flash it to a plugged-in board in the field -- the Zero
as a pocket flasher, no laptop needed.

Each staged image carries its own flash recipe, so the Zero needs no built-in
board definition: an image defines how to flash itself. An entry lives in
~/firmware/.staged/<name>/ with the part file(s) + stage.json:

    {name, label, origin, tool, chip, baud, flash_args[],
     parts: [{offset, file}], fqbn, family, size, when}

  tool = "esptool"  chip + flash_args + parts (offset -> file), e.g. an esp-idf
                    build: bootloader@0x2000, partitions@0x8000, app@0x10000.
         "uf2"      copy the single part to the board's UF2 drive.
         "avrdude"  flash the single .hex (fqbn picks the part/programmer).

UI-free; FAKE-safe. Flashing reuses methods.py for uf2/avr and esptool directly
for the multi-part esptool recipe (which methods' single-file path can't do).
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import time

import boards

ROOT = os.path.expanduser(os.environ.get("CP0_FIRMWARE_DIR", "~/firmware"))
if boards.fake() and "CP0_FIRMWARE_DIR" not in os.environ:
    ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "fake-firmware")
STAGED = os.path.join(ROOT, ".staged")
ESPTOOL = os.environ.get("CP0_ESPTOOL", "esptool")


def _slug(s):
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")
    return s[:40] or "firmware"


def _dir(name):
    return os.path.join(STAGED, _slug(name))


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def add_recipe(name, parts, tool="esptool", chip=None, baud=460800, flash_args=None,
               fqbn=None, family=None, label="", origin="", extra=None):
    """Stage an image from a flash recipe. `parts` = [(offset, src_path)] (offset
    ignored for uf2/avrdude single-file). Copies the part files in. `extra` is
    merged into the meta (e.g. serial_monitor patterns). Returns meta."""
    nm = _slug(name)
    d = _dir(nm)
    if os.path.isdir(d):
        shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d, exist_ok=True)
    stored, total = [], 0
    for off, src in parts:
        if not os.path.isfile(src):
            raise FileNotFoundError(src)
        fn = os.path.basename(src)
        shutil.copy2(src, os.path.join(d, fn))
        stored.append({"offset": str(off), "file": fn, "sha256": _sha(src)[:16]})
        total += os.path.getsize(src)
    meta = {"name": nm, "label": label or "", "origin": origin or "", "tool": tool,
            "chip": chip or "", "baud": int(baud or 0) or None, "flash_args": list(flash_args or []),
            "parts": stored, "fqbn": fqbn or "", "family": family or (boards.family_of_fqbn(fqbn) if fqbn else ""),
            "size": total, "when": int(time.time())}
    if extra:
        meta.update(extra)
    with open(os.path.join(d, "stage.json"), "w") as f:
        json.dump(meta, f, indent=1)
    return meta


def add_file(src_path, fqbn=None, name=None, label="", origin="", offset=0):
    """Stage a single artifact (bin / uf2 / hex); the tool is inferred."""
    fmt = os.path.splitext(src_path)[1].lstrip(".").lower()
    tool = {"bin": "esptool", "uf2": "uf2", "hex": "avrdude"}.get(fmt, "esptool")
    fam = boards.family_of_fqbn(fqbn) if fqbn else {"bin": "esp32", "hex": "avr"}.get(fmt, "")
    chip = {"esp32": "esp32"}.get(fam) if tool == "esptool" else None
    nm = name or os.path.splitext(os.path.basename(src_path))[0]
    return add_recipe(nm, [(offset, src_path)], tool=tool, chip=chip, fqbn=fqbn, family=fam,
                      label=label, origin=origin)


def from_manifest(path, name=None, label="", origin=""):
    """Stage from a manifest.json bundle (a dir with the manifest + part files):
    {chip, baud, flash_mode/freq/size, parts:[{offset,file}], serial_monitor:{...}}.
    A self-describing bundle, handy to hand a field flasher."""
    mdir = path if os.path.isdir(path) else (os.path.dirname(path) or ".")
    with open(os.path.join(mdir, "manifest.json")) as f:
        man = json.load(f)
    chip = man.get("chip")
    parts = [(p["offset"], os.path.join(mdir, p["file"])) for p in man.get("parts") or []]
    if not (chip and parts):
        raise ValueError("manifest.json missing chip or parts")
    flash_args = []
    for k in ("flash_mode", "flash_freq", "flash_size"):
        if man.get(k):
            flash_args += ["--%s" % k.replace("_", "-"), str(man[k])]
    extra = {"serial_monitor": man["serial_monitor"]} if man.get("serial_monitor") else None
    return add_recipe(name or man.get("name") or os.path.basename(os.path.realpath(mdir)), parts,
                      tool="esptool", chip=chip, baud=man.get("baud", 460800), flash_args=flash_args,
                      label=label or man.get("name", ""), origin=origin or "manifest", extra=extra)


def from_dir(path, name=None, label="", origin=""):
    """Ingest a build/bundle dir, auto-detecting manifest.json or esp-idf's
    flasher_args.json."""
    base = path if os.path.isdir(path) else (os.path.dirname(path) or ".")
    if os.path.isfile(os.path.join(base, "manifest.json")):
        return from_manifest(base, name, label, origin)
    return from_idf(base, name, label, origin)


def from_idf(build_dir, name=None, label="", origin=""):
    """Stage from an esp-idf build dir, reading the standard flasher_args.json
    (flash_files, write_flash_args, extra_esptool_args.chip)."""
    fa_path = os.path.join(build_dir, "flasher_args.json")
    with open(fa_path) as f:
        fa = json.load(f)
    extra = fa.get("extra_esptool_args") or {}
    chip = extra.get("chip")
    if not chip:
        try:
            with open(os.path.join(build_dir, "project_description.json")) as f:
                chip = json.load(f).get("target")
        except (OSError, ValueError):
            pass
    flash_args = fa.get("write_flash_args") or []
    files = fa.get("flash_files") or {}
    parts = [(off, os.path.join(build_dir, rel)) for off, rel in sorted(files.items(), key=lambda kv: int(kv[0], 16))]
    if not (chip and parts):
        raise ValueError("flasher_args.json missing chip or flash_files")
    return add_recipe(name or os.path.basename(os.path.realpath(build_dir)), parts, tool="esptool",
                      chip=chip, flash_args=flash_args, label=label, origin=origin or "esp-idf")


def list_staged():
    out = []
    if os.path.isdir(STAGED):
        for n in sorted(os.listdir(STAGED)):
            mp = os.path.join(STAGED, n, "stage.json")
            if os.path.isfile(mp):
                try:
                    with open(mp) as f:
                        out.append(json.load(f))
                except (OSError, ValueError):
                    pass
    return sorted(out, key=lambda m: m.get("when", 0), reverse=True)


def get(name):
    mp = os.path.join(_dir(name), "stage.json")
    if os.path.isfile(mp):
        with open(mp) as f:
            return json.load(f)
    return None


def remove(name):
    d = _dir(name)
    if os.path.isdir(d):
        shutil.rmtree(d, ignore_errors=True)
        return True
    return False


def summary(meta):
    """One line for a list row: 'p4-bench · esp32p4 · 3 parts · 1.1 MB'."""
    where = meta.get("chip") or meta.get("family") or meta.get("tool")
    kb = meta.get("size", 0) / 1024.0
    size = "%.0f KB" % kb if kb < 1024 else "%.1f MB" % (kb / 1024.0)
    return "%s · %s · %d part%s · %s" % (
        meta["name"], where, len(meta.get("parts") or []), "" if len(meta.get("parts") or []) == 1 else "s", size)


def flash(meta, port=None, progress=None):
    """Flash a staged image to a plugged board using its recipe. Returns
    {ok, error, log}."""
    import methods
    d = _dir(meta["name"])
    parts = [(p["offset"], os.path.join(d, p["file"])) for p in meta.get("parts") or []]
    tool = meta.get("tool") or "esptool"
    if boards.fake():
        return {"ok": True, "error": None, "log": "simulated %s flash of %s" % (tool, meta["name"])}
    if not parts:
        return {"ok": False, "error": "no parts staged", "log": ""}
    if tool == "esptool":
        return _esptool_flash(meta, parts, port)
    # single-file tools reuse the flasher's proven path
    path = parts[0][1]
    if port:
        dev, err = boards.by_port(port, meta.get("family", "")), None
    else:
        dev, err = boards.choose(meta.get("family") or "")
    if not dev:
        return {"ok": False, "error": err or "no board plugged in", "log": ""}
    fmt = "uf2" if tool == "uf2" else "hex"
    return methods.flash(dev, path, fmt, meta.get("fqbn") or None, int(parts[0][0] or 0), progress)


def _esptool_flash(meta, parts, port):
    if not port:
        dev, err = boards.choose(meta.get("family") or "esp32", [d for d in boards.detect() if d.port])
        if not dev:
            return {"ok": False, "error": err or "no serial port for the board", "log": ""}
        port = dev.port
    argv = [ESPTOOL, "--chip", meta.get("chip") or "auto", "--port", port]
    if meta.get("baud"):
        argv += ["-b", str(meta["baud"])]
    # esptool 5.x wants hyphenated flags; esp-idf's flasher_args.json still emits
    # underscores (--flash_mode ...), so normalise option names (not their values).
    argv += ["--before", "default-reset", "--after", "hard-reset", "write-flash"]
    argv += [a.replace("_", "-") if a.startswith("--") else a for a in (meta.get("flash_args") or [])]
    for off, path in parts:
        argv += [str(off), path]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=300)
    except FileNotFoundError:
        return {"ok": False, "error": "esptool not found (%s)" % ESPTOOL, "log": ""}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "esptool timed out", "log": ""}
    log = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        tail = [ln for ln in log.splitlines() if ln.strip()]
        return {"ok": False, "error": (tail[-1] if tail else "esptool failed"), "log": log}
    return {"ok": True, "error": None, "log": log}
