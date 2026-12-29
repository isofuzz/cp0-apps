#!/usr/bin/env python3
"""imagectl: the privileged engine behind the `imager` app. Runs as root (via
sudo), emits JSON lines. The UI (as the user) resolves an image URL + checksum
from catalog.py, then hands this engine just the url/device to stream-write.

All the safety lives in cp0disk: is_safe_target() refuses anything that isn't a
removable / USB block device, and never the Zero's own boot disk. A write ERASES
the target; the UI confirms the exact device before calling us.

  imagectl targets
  imagectl drives
  imagectl health <device>
  imagectl readtest <device>
  imagectl captest <device>
  imagectl write <url> <device> [--sha256 HEX] [--name FILENAME]
  imagectl wipe <device> [--mode quick|full]

`write` / `wipe` print one JSON object per line: {"progress":bytes,"total":bytes}
as they stream, then a final {"done":true, ...result...}.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python"))
import cp0disk


def emit(d):
    sys.stdout.write(json.dumps(d) + "\n")
    sys.stdout.flush()


def cmd_targets():
    emit({"ok": True, "targets": cp0disk.targets(),
          "boot": sorted(cp0disk.boot_disks())})
    return 0


def cmd_drives():
    emit({"ok": True, "drives": cp0disk.all_drives()})
    return 0


def cmd_health(args):
    if not args:
        emit({"ok": False, "error": "usage: health <device>"})
        return 1
    res = cp0disk.smart_health(args[0])
    res["ok"] = True
    emit(res)
    return 0


def cmd_readtest(args):
    if not args:
        emit({"ok": False, "error": "usage: readtest <device>"})
        return 1
    emit(cp0disk.read_test(args[0]))
    return 0


def cmd_captest(args):
    if not args:
        emit({"ok": False, "error": "usage: captest <device>"})
        return 1
    device = args[0]
    if not cp0disk.is_safe_target(device):
        emit({"ok": False, "error": "refusing %s: not a safe removable target "
              "(never the boot disk)" % device})
        return 1
    try:
        res = cp0disk.capacity_test(device)
        res["done"] = True
        emit(res)
        return 0
    except Exception as e:  # noqa: BLE001
        emit({"ok": False, "done": True, "error": "%s: %s" % (type(e).__name__, e)})
        return 1


def cmd_write(args):
    if len(args) < 2:
        emit({"ok": False, "error": "usage: write <url> <device> [--sha256 H] [--name N]"})
        return 1
    url, device = args[0], args[1]
    sha = name = None
    i = 2
    while i < len(args):
        if args[i] == "--sha256" and i + 1 < len(args):
            sha = args[i + 1]; i += 2
        elif args[i] == "--name" and i + 1 < len(args):
            name = args[i + 1]; i += 2
        else:
            i += 1
    if not cp0disk.is_safe_target(device):
        emit({"ok": False, "error": "refusing %s: not a safe removable target "
              "(never the boot disk)" % device})
        return 1
    last = [0.0]

    def prog(read, total):
        now = time.time()
        if now - last[0] >= 0.5 or (total and read >= total):
            emit({"progress": read, "total": total})
            last[0] = now

    try:
        res = cp0disk.write_image(url, device, expected_sha256=sha,
                                  compressed_name=name, progress=prog)
        res["done"] = True
        emit(res)
        return 0 if res.get("ok") else 1
    except Exception as e:  # noqa: BLE001
        emit({"ok": False, "done": True, "error": "%s: %s" % (type(e).__name__, e)})
        return 1


def cmd_wipe(args):
    if not args:
        emit({"ok": False, "error": "usage: wipe <device> [--mode quick|full]"})
        return 1
    device = args[0]
    mode = "quick"
    if "--mode" in args:
        j = args.index("--mode")
        if j + 1 < len(args):
            mode = args[j + 1]
    if not cp0disk.is_safe_target(device):
        emit({"ok": False, "error": "refusing %s: not a safe removable target "
              "(never the boot disk)" % device})
        return 1
    last = [0.0]

    def prog(done, total):
        now = time.time()
        if now - last[0] >= 0.5 or (total and done >= total):
            emit({"progress": done, "total": total})
            last[0] = now

    try:
        res = cp0disk.wipe(device, mode=mode, progress=prog)
        res["done"] = True
        emit(res)
        return 0 if res.get("ok") else 1
    except Exception as e:  # noqa: BLE001
        emit({"ok": False, "done": True, "error": "%s: %s" % (type(e).__name__, e)})
        return 1


def main(argv):
    cmd = argv[0] if argv else "targets"
    try:
        if cmd == "targets":
            return cmd_targets()
        if cmd == "drives":
            return cmd_drives()
        if cmd == "health":
            return cmd_health(argv[1:])
        if cmd == "readtest":
            return cmd_readtest(argv[1:])
        if cmd == "captest":
            return cmd_captest(argv[1:])
        if cmd == "write":
            return cmd_write(argv[1:])
        if cmd == "wipe":
            return cmd_wipe(argv[1:])
        emit({"ok": False, "error": "unknown command: %s" % cmd})
        return 1
    except Exception as e:  # noqa: BLE001
        emit({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
