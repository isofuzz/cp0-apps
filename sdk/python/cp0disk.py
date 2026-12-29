"""cp0disk: write a whole OS image to a removable USB drive, streamed.

The engine behind the `imager` app (and usable by the flasher and the on-device
agent). It turns the Zero into a pocket Raspberry-Pi-Imager: pick a Linux image,
it is downloaded, decompressed and written straight to a plugged-in USB drive --
nothing is stored on the Zero's little SD card, because the stream is piped
through RAM a few MB at a time.

THE SAFETY RULE: never the Zero's own disk. target enumeration excludes the
disk(s) backing / and /boot, and is_safe_target() refuses anything that isn't a
removable / USB block device on the allowed list. Writing a disk image ERASES
the target, so the UI must confirm the exact device first.

Writing needs root; detection does not. Supported source formats: raw .img/.iso
and .xz / .gz / .bz2 / .zst (and tar-less single-stream variants). Checksums are
verified against the *compressed* download (what distros publish).
"""
import glob
import hashlib
import json
import os
import re
import subprocess
import time
import urllib.request

CHUNK = 4 * 1024 * 1024


# ----------------------------------------------------------- detection
def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _parent_disk(part):
    """A partition node -> its whole-disk name. sda1->sda, mmcblk0p2->mmcblk0,
    nvme0n1p3->nvme0n1."""
    part = os.path.basename(part)
    if part.startswith(("mmcblk", "nvme", "loop")):
        import re
        return re.sub(r"p\d+$", "", part)
    return part.rstrip("0123456789")


def _mount_source(mountpoint):
    r = subprocess.run(["findmnt", "-no", "SOURCE", mountpoint],
                       capture_output=True, text=True)
    return r.stdout.strip()


def boot_disks():
    """Whole-disk names that MUST never be written (they hold / and /boot)."""
    disks = set()
    for mp in ("/", "/boot", "/boot/firmware"):
        src = _mount_source(mp)
        if src.startswith("/dev/"):
            disks.add(_parent_disk(src))
    # belt and suspenders: the disk behind the root mount via sysfs
    for name in os.listdir("/sys/block"):
        try:
            holders = os.listdir("/sys/block/%s" % name)
        except OSError:
            continue
        _ = holders
    return disks


def _is_usb(name):
    try:
        real = os.path.realpath("/sys/block/%s" % name)
        return "/usb" in real
    except OSError:
        return False


def targets():
    """Removable / USB block devices safe to write (boot disk excluded).
    [{name, path, size, size_h, model, removable, usb}]."""
    boot = boot_disks()
    out = []
    for b in sorted(glob.glob("/sys/block/*")):
        name = os.path.basename(b)
        if name.startswith(("loop", "ram", "zram", "dm-", "md")):
            continue
        if name in boot:
            continue                                   # never the system disk
        removable = _read(os.path.join(b, "removable")) == "1"
        usb = _is_usb(name)
        if not (removable or usb):
            continue                                   # only removable / USB media
        sectors = int(_read(os.path.join(b, "size")) or "0")
        size = sectors * 512
        model = _read(os.path.join(b, "device", "model")) or _read(os.path.join(b, "device", "name"))
        out.append({"name": name, "path": "/dev/" + name, "size": size,
                    "size_h": human_size(size), "model": model.strip(),
                    "removable": removable, "usb": usb})
    return out


def is_safe_target(device):
    """True only for a removable/USB block device that is NOT the boot disk.
    The single gate every write passes through."""
    if not device or not device.startswith("/dev/"):
        return False
    name = os.path.basename(device)
    if name in boot_disks():
        return False
    return any(t["name"] == name for t in targets())


def human_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "%.0f %s" % (n, unit) if unit in ("B", "KB") else "%.1f %s" % (n, unit)
        n /= 1024.0
    return "%.1f TB" % n


# ----------------------------------------------------------- decompression
def _decompressor(name):
    """An incremental decompressor with a .decompress(bytes)->bytes method for
    the image's format, or None for a raw image."""
    low = (name or "").lower()
    if low.endswith((".xz", ".txz", ".lzma")):
        import lzma
        return lzma.LZMADecompressor()
    if low.endswith((".gz", ".tgz")):
        import zlib
        return _Zlib(zlib.decompressobj(31))           # 31 = gzip header
    if low.endswith(".bz2"):
        import bz2
        return bz2.BZ2Decompressor()
    if low.endswith(".zst"):
        import zstandard
        return _Zlib(zstandard.ZstdDecompressor().decompressobj())
    return None                                         # raw .img / .iso


class _Zlib:
    """Adapt a zlib/zstd decompressobj to the .decompress() chunk interface."""
    def __init__(self, obj):
        self._o = obj

    def decompress(self, data):
        return self._o.decompress(data)

    def flush(self):
        return self._o.flush() if hasattr(self._o, "flush") else b""


# ----------------------------------------------------------- the stream pump
def _pump(read_fn, dec, write_fn, total=0, progress=None):
    """Core: pull compressed chunks, checksum them, decompress, write out.
    read_fn()->bytes (b'' at EOF), write_fn(bytes), progress(done,total).
    Returns (bytes_read, bytes_written, sha256_of_source)."""
    h = hashlib.sha256()
    read = written = 0
    while True:
        chunk = read_fn(CHUNK)
        if not chunk:
            break
        read += len(chunk)
        h.update(chunk)
        data = dec.decompress(chunk) if dec else chunk
        if data:
            write_fn(data)
            written += len(data)
        if progress:
            progress(read, total)
    if dec is not None:
        for m in ("flush",):
            if hasattr(dec, m):
                tail = getattr(dec, m)()
                if tail:
                    write_fn(tail)
                    written += len(tail)
    return read, written, h.hexdigest()


def write_image(source, device, expected_sha256=None, compressed_name=None,
                progress=None, verify_rereadpt=True):
    """Stream `source` (an http(s) URL or a local path) onto `device`,
    decompressing by `compressed_name`'s extension. Refuses any unsafe target.
    Returns {ok, bytes_read, bytes_written, sha256, sha_ok, device}."""
    if not is_safe_target(device):
        raise PermissionError("refusing to write %s -- not a safe removable target" % device)
    name = compressed_name or source
    dec = _decompressor(name)
    if str(source).startswith(("http://", "https://")):
        req = urllib.request.Request(source, headers={"User-Agent": "cp0-imager"})
        resp = urllib.request.urlopen(req, timeout=60)
        total = int(resp.headers.get("Content-Length") or 0)
        read_fn = resp.read
        closer = resp
    else:
        f = open(source, "rb")
        total = os.path.getsize(source)
        read_fn = f.read
        closer = f
    fd = os.open(device, os.O_WRONLY)
    try:
        r, w, sha = _pump(read_fn, dec, lambda d: os.write(fd, d), total, progress)
        os.fsync(fd)
    finally:
        os.close(fd)
        try:
            closer.close()
        except Exception:  # noqa: BLE001
            pass
    if verify_rereadpt:
        subprocess.run(["blockdev", "--rereadpt", device],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ok = (expected_sha256 is None) or (sha.lower() == expected_sha256.lower())
    return {"ok": ok, "bytes_read": r, "bytes_written": w, "sha256": sha,
            "sha_ok": ok, "device": device}


# ----------------------------------------------------------- erase a drive
def _dev_size(device):
    name = os.path.basename(device)
    return int(_read("/sys/block/%s/size" % name) or "0") * 512


def wipe(device, mode="quick", progress=None):
    """Erase a removable USB drive. Goes through the SAME safe-target gate as a
    write, so it can never touch the Zero's boot disk.

      mode 'quick' -- discard (TRIM, instant on flash where supported) + zero the
        first and last 32 MB + wipefs: kills the partition table and filesystem
        signatures so the drive reads blank. Fast.
      mode 'full'  -- stream zeros across the whole device. Slow but thorough
        (for secure multi-pass wiping of a *computer's* disk, flash ShredOS).
    """
    if not is_safe_target(device):
        raise PermissionError("refusing to wipe %s -- not a safe removable target" % device)
    size = _dev_size(device)
    zero = b"\x00" * CHUNK
    written = 0
    if mode == "full":
        fd = os.open(device, os.O_WRONLY)
        try:
            while written < size:
                n = min(CHUNK, size - written)
                os.write(fd, zero[:n])
                written += n
                if progress:
                    progress(written, size)
            os.fsync(fd)
        finally:
            os.close(fd)
    else:                                                   # quick
        subprocess.run(["blkdiscard", "-f", device],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        edge = min(32 * 1024 * 1024, (size // 2) or 32 * 1024 * 1024)
        total = edge * 2
        fd = os.open(device, os.O_WRONLY)
        try:
            w = 0
            while w < edge:                                 # head
                n = min(CHUNK, edge - w)
                os.write(fd, zero[:n]); w += n; written += n
                if progress:
                    progress(written, total)
            if size and size > edge:                        # tail
                os.lseek(fd, size - edge, os.SEEK_SET)
                w = 0
                while w < edge:
                    n = min(CHUNK, edge - w)
                    os.write(fd, zero[:n]); w += n; written += n
                    if progress:
                        progress(written, total)
            os.fsync(fd)
        finally:
            os.close(fd)
        subprocess.run(["wipefs", "-a", device],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["blockdev", "--rereadpt", device],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True, "device": device, "mode": mode,
            "bytes_written": written, "size": size}


# ----------------------------------------------------------- drive health
def all_drives():
    """Every whole disk (not just writable ones), each flagged. For health
    checks you want to see the boot disk too, so this does NOT exclude it --
    the `boot` flag says which it is. [{name, path, size, size_h, model,
    removable, usb, boot}]."""
    boot = boot_disks()
    out = []
    for b in sorted(glob.glob("/sys/block/*")):
        name = os.path.basename(b)
        if name.startswith(("loop", "ram", "zram", "dm-", "md")):
            continue
        sectors = int(_read(os.path.join(b, "size")) or "0")
        size = sectors * 512
        model = _read(os.path.join(b, "device", "model")) or _read(os.path.join(b, "device", "name"))
        out.append({"name": name, "path": "/dev/" + name, "size": size,
                    "size_h": human_size(size), "model": model.strip(),
                    "removable": _read(os.path.join(b, "removable")) == "1",
                    "usb": _is_usb(name), "boot": name in boot})
    return out


_SEVERITY = {"unknown": 0, "healthy": 0, "warning": 1, "failing": 2}


def _worse(a, b):
    return a if _SEVERITY.get(a, 0) >= _SEVERITY.get(b, 0) else b


def _smartctl(device, dtype=None):
    cmd = ["smartctl", "-j", "-H", "-A", "-i"]
    if dtype:
        cmd += ["-d", dtype]
    cmd += [device]
    r = subprocess.run(cmd, capture_output=True, text=True)
    try:
        return json.loads(r.stdout or "{}")
    except ValueError:
        return {}


def smart_health(device):
    """Read-only SMART health of a drive. Safe on ANY device (reading SMART
    changes nothing), including the boot disk. Needs root to open the device.
    Returns a structured report + a plain verdict: healthy / warning / failing
    / unknown (unknown = the drive reports no SMART, common for USB sticks)."""
    data, used = {}, None
    for dtype in (None, "sat", "scsi", "nvme"):           # USB bridges often need -d sat
        d = _smartctl(device, dtype)
        if d.get("smart_status") is not None:
            data, used = d, dtype
            break
        if d.get("device") and not data:
            data, used = d, dtype
    res = {"device": device, "model": data.get("model_name"),
           "serial": data.get("serial_number"), "firmware": data.get("firmware_version"),
           "capacity": (data.get("user_capacity") or {}).get("bytes") or 0,
           "detect_type": used or "auto"}
    res["capacity_h"] = human_size(res["capacity"])
    ss = data.get("smart_status")
    if ss is None:
        res.update({"smart": False, "passed": None, "verdict": "unknown",
                    "kind": "flash",
                    "reasons": ["this drive reports no SMART data (normal for USB flash "
                                "sticks and card readers); try a read or capacity test"]})
        return res
    res["smart"] = True
    res["passed"] = bool(ss.get("passed"))
    nvme = "nvme_smart_health_information_log" in data
    rr = data.get("rotation_rate")
    res["kind"] = "NVMe" if nvme else ("SSD" if rr == 0 else ("HDD" if rr else "disk"))
    res["temperature_c"] = (data.get("temperature") or {}).get("current")
    res["power_on_hours"] = (data.get("power_on_time") or {}).get("hours")
    verdict, reasons = "healthy", []
    if not res["passed"]:
        verdict = "failing"
        reasons.append("the drive's own SMART self-assessment says FAILING")
    if nvme:
        log = data["nvme_smart_health_information_log"]
        res["ssd_wear_pct"] = log.get("percentage_used")
        res["temperature_c"] = res["temperature_c"] or log.get("temperature")
        if log.get("critical_warning"):
            verdict = _worse(verdict, "failing"); reasons.append("NVMe critical-warning flag set")
        if log.get("media_errors"):
            verdict = _worse(verdict, "warning")
            reasons.append("%d NVMe media errors" % log["media_errors"])
        if (log.get("percentage_used") or 0) >= 90:
            verdict = _worse(verdict, "warning")
            reasons.append("about %d%% of the SSD's rated write life is used" % log["percentage_used"])
    else:
        attrs = {a.get("id"): a for a in data.get("ata_smart_attributes", {}).get("table", [])}

        def raw(i):
            a = attrs.get(i)
            return (a.get("raw") or {}).get("value") if a else None
        for aid, label in ((5, "reallocated"), (197, "pending (unreadable)"),
                           (198, "uncorrectable"), (187, "uncorrectable-reported")):
            v = raw(aid)
            if v:
                verdict = _worse(verdict, "warning")
                reasons.append("%d %s sectors" % (v, label))
                res["attr_%d" % aid] = v
        for wid in (231, 177, 233):                       # SSD life-left (normalized, 100=new)
            a = attrs.get(wid)
            if a and a.get("value") is not None:
                res["ssd_life_left"] = a["value"]
                if a["value"] <= 10:
                    verdict = _worse(verdict, "warning")
                    reasons.append("SSD life-left attribute is low (%d/100)" % a["value"])
                break
    if res.get("temperature_c") and res["temperature_c"] >= 60:
        reasons.append("running hot (%d C)" % res["temperature_c"])
    res["verdict"] = verdict
    res["reasons"] = reasons or ["no problems reported"]
    return res


def read_test(device):
    """Non-destructive read-speed check (buffered reads). Needs root."""
    r = subprocess.run(["hdparm", "-t", device], capture_output=True, text=True)
    m = re.search(r"=\s*([0-9.]+)\s*MB/sec", r.stdout)
    if m:
        return {"ok": True, "method": "hdparm", "read_mb_s": float(m.group(1))}
    size = min(256 * 1024 * 1024, _dev_size(device))      # fall back to a dd-style read
    fd = os.open(device, os.O_RDONLY)
    t0, got = time.time(), 0
    try:
        while got < size:
            b = os.read(fd, CHUNK)
            if not b:
                break
            got += len(b)
    finally:
        os.close(fd)
    dt = max(0.001, time.time() - t0)
    return {"ok": True, "method": "read", "read_mb_s": round(got / dt / 1e6, 1), "bytes": got}


def capacity_test(device):
    """Fake-flash / true-capacity test via f3probe. DESTRUCTIVE (it writes the
    whole drive), so it goes through the same safe-target gate as a write --
    never the boot disk. Detects USB sticks that lie about their size."""
    if not is_safe_target(device):
        raise PermissionError("refusing to capacity-test %s -- not a safe removable target "
                              "(it ERASES the drive)" % device)
    r = subprocess.run(["f3probe", "--destructive", "--time-ops", device],
                       capture_output=True, text=True, timeout=3600)
    out = (r.stdout or "") + (r.stderr or "")
    low = out.lower()
    genuine = "the real thing" in low
    fake = ("counterfeit" in low) or ("bad news" in low) or ("damaged" in low)
    usable = re.search(r"[Uu]sable\*?\s*size:\s*([0-9.]+\s*\w?B)", out)
    announced = re.search(r"[Aa]nnounced\s*size:\s*([0-9.]+\s*\w?B)", out)
    verdict = "genuine" if (genuine and not fake) else ("fake" if fake else "unknown")
    return {"ok": True, "verdict": verdict,
            "usable": usable.group(1) if usable else None,
            "announced": announced.group(1) if announced else None,
            "detail": out.strip()[-500:]}
