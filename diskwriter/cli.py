#!/usr/bin/env python3
"""Headless JSON CLI for the diskwriter app -- the agent's surface, and testing.

  cp0-diskwriter sources                     the top-level sources
  cp0-diskwriter browse <source> [query]     entries under a source (rpi|cachyos|tools|custom)
  cp0-diskwriter search <query...>           search across every catalog source
  cp0-diskwriter targets                     removable USB drives safe to write (never the boot disk)
  cp0-diskwriter drives                      every plugged-in drive (read-only), boot disk flagged
  cp0-diskwriter health [device]             SMART health; no device = a one-line verdict for each drive
  cp0-diskwriter readtest <device>           non-destructive read-speed check
  cp0-diskwriter captest <device> [--yes]    fake-flash / true-capacity test (ERASES; dry-run w/o --yes)
  cp0-diskwriter resolve <id>                the live url + sha256 for an entry id
  cp0-diskwriter write <id|url> <device> [--yes]   write it (ERASES the drive); dry-run without --yes
  cp0-diskwriter wipe <device> [--mode quick|full] [--yes]   erase a drive; dry-run without --yes
  cp0-diskwriter selftest                    offline safety + catalog self-checks

Every image is fetched live from its project, so nothing is pinned. `write` goes
through the same root engine (imagectl.py via sudo) as the GUI, so the boot disk
is never writable.
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python"))

import catalog
import cp0disk

CTL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "imagectl.py")


def out(d):
    print(json.dumps(d))
    return 0 if d.get("ok", True) else 1


def _slim(e):
    return {"id": e["id"], "name": e["name"], "arch": e.get("arch"),
            "size": e.get("size") or 0, "size_h": catalog.human_size(e.get("size") or 0),
            "desc": e.get("desc", "")[:120]}


def cmd_sources():
    return out({"ok": True, "sources": catalog.sources()})


def cmd_browse(args):
    if not args:
        return out({"ok": False, "error": "usage: browse <source> [query]"})
    src = args[0]
    query = " ".join(args[1:])
    return out({"ok": True, "source": src, "query": query,
                "entries": [_slim(e) for e in catalog.browse(src, query)]})


def cmd_search(args):
    q = " ".join(args)
    return out({"ok": True, "query": q, "results": [_slim(e) for e in catalog.search(q)]})


def cmd_targets():
    return out({"ok": True, "targets": cp0disk.targets(),
                "boot": sorted(cp0disk.boot_disks())})


def cmd_resolve(args):
    if not args:
        return out({"ok": False, "error": "usage: resolve <id>"})
    img = catalog.resolve(args[0])
    img["ok"] = True
    img["size_h"] = catalog.human_size(img.get("size") or 0)
    return out(img)


def cmd_write(args):
    """resolve <id|url> then stream it to <device> via the root engine. Without
    --yes it is a dry run (resolve + target check only) -- a real write erases."""
    pos = [a for a in args if not a.startswith("--")]
    yes = "--yes" in args
    if len(pos) < 2:
        return out({"ok": False, "error": "usage: write <id|url> <device> [--yes]"})
    ident, device = pos[0], pos[1]
    entry_id = ident if ":" in ident else ("custom:" + ident) if ident.startswith("http") else ident
    try:
        img = catalog.resolve(entry_id)
    except Exception as e:  # noqa: BLE001
        return out({"ok": False, "error": "resolve failed: %s" % e})
    safe = cp0disk.is_safe_target(device)
    if not safe:
        return out({"ok": False, "error": "unsafe target: %s (must be a removable USB drive, "
                    "never the boot disk)" % device, "image": img})
    if not yes:
        return out({"ok": True, "dry_run": True, "image": img, "device": device,
                    "note": "pass --yes to ERASE %s and write" % device})
    cmd = ["sudo", "-n", "python3", CTL, "write", img["url"], device,
           "--name", img.get("compressed_name") or ""]
    if img.get("sha256"):
        cmd += ["--sha256", img["sha256"]]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    final = {"ok": False, "error": "no output"}
    for line in proc.stdout:                       # pass progress lines straight through
        line = line.strip()
        if not line:
            continue
        print(line)
        try:
            msg = json.loads(line)
            if msg.get("done"):
                final = msg
        except ValueError:
            pass
    proc.wait()
    return 0 if final.get("ok") else 1


def _sudo(*args):
    """Run the root engine and return its final JSON line (dict)."""
    r = subprocess.run(["sudo", "-n", "python3", CTL, *args], capture_output=True, text=True)
    last = ""
    for line in r.stdout.splitlines():
        if line.strip():
            last = line.strip()
    try:
        return json.loads(last) if last else {"ok": False, "error": r.stderr.strip()[:160] or "no output"}
    except ValueError:
        return {"ok": False, "error": "bad engine output"}


def cmd_drives():
    return out(_sudo("drives"))


def cmd_health(args):
    if args:
        return out(_sudo("health", args[0]))
    # no device: a one-line verdict for every drive
    dr = _sudo("drives").get("drives", [])
    rows = []
    for d in dr:
        h = _sudo("health", d["path"])
        rows.append({"device": d["path"], "model": d.get("model") or h.get("model"),
                     "size_h": d["size_h"], "boot": d["boot"],
                     "verdict": h.get("verdict"), "kind": h.get("kind"),
                     "reasons": h.get("reasons", [])})
    return out({"ok": True, "drives": rows})


def cmd_readtest(args):
    if not args:
        return out({"ok": False, "error": "usage: readtest <device>"})
    return out(_sudo("readtest", args[0]))


def cmd_captest(args):
    pos = [a for a in args if not a.startswith("--")]
    yes = "--yes" in args
    if not pos:
        return out({"ok": False, "error": "usage: captest <device> [--yes]"})
    device = pos[0]
    if not cp0disk.is_safe_target(device):
        return out({"ok": False, "error": "unsafe target: %s (removable USB only; it ERASES)" % device})
    if not yes:
        return out({"ok": True, "dry_run": True, "device": device,
                    "note": "pass --yes to run the capacity test -- it ERASES %s" % device})
    return out(_sudo("captest", device))


def cmd_wipe(args):
    pos = [a for a in args if not a.startswith("--")]
    yes = "--yes" in args
    mode = "quick"
    if "--mode" in args:
        j = args.index("--mode")
        if j + 1 < len(args):
            mode = args[j + 1]
    if not pos:
        return out({"ok": False, "error": "usage: wipe <device> [--mode quick|full] [--yes]"})
    device = pos[0]
    if not cp0disk.is_safe_target(device):
        return out({"ok": False, "error": "unsafe target: %s (must be a removable USB drive, "
                    "never the boot disk)" % device})
    if not yes:
        return out({"ok": True, "dry_run": True, "device": device, "mode": mode,
                    "note": "pass --yes to ERASE %s" % device})
    cmd = ["sudo", "-n", "python3", CTL, "wipe", device, "--mode", mode]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    final = {"ok": False, "error": "no output"}
    for line in proc.stdout:
        line = line.strip()
        if not line:
            continue
        print(line)
        try:
            msg = json.loads(line)
            if msg.get("done"):
                final = msg
        except ValueError:
            pass
    proc.wait()
    return 0 if final.get("ok") else 1


def cmd_selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    boot = cp0disk.boot_disks()
    ck("boot disk detected", len(boot) >= 1)
    ck("boot disk refused", all(not cp0disk.is_safe_target("/dev/" + b) for b in boot))
    ck("bogus device refused", not cp0disk.is_safe_target("/dev/sdX_nope"))
    ck("non-block path refused", not cp0disk.is_safe_target("/etc/passwd"))
    ck("empty device refused", not cp0disk.is_safe_target(""))
    srcs = catalog.sources()
    ck("sources listed", len(srcs) >= 4)
    ck("tools defined", len(catalog.TOOLS) >= 1)
    ids = [s["id"] for s in srcs]
    ck("has rpi + custom", "rpi" in ids and "custom" in ids)
    # decompressor picks the right stream type by extension (offline)
    ck("xz decompressor", catalog and cp0disk._decompressor("x.img.xz") is not None)
    ck("raw passthrough", cp0disk._decompressor("x.img") is None)
    # custom resolve is pure (no network)
    try:
        c = catalog.resolve("custom:https://example.com/a.img.xz")
        ck("custom resolves", c["url"].endswith("a.img.xz") and c["compressed_name"] == "a.img.xz")
    except Exception:  # noqa: BLE001
        ck("custom resolves", False)
    passed = sum(c["ok"] for c in checks)
    return out({"ok": passed == len(checks), "passed": passed, "total": len(checks),
                "checks": checks})


def main(argv):
    cmd = argv[0] if argv else "sources"
    rest = argv[1:]
    try:
        if cmd == "sources":
            return cmd_sources()
        if cmd == "browse":
            return cmd_browse(rest)
        if cmd == "search":
            return cmd_search(rest)
        if cmd == "targets":
            return cmd_targets()
        if cmd == "drives":
            return cmd_drives()
        if cmd == "health":
            return cmd_health(rest)
        if cmd == "readtest":
            return cmd_readtest(rest)
        if cmd == "captest":
            return cmd_captest(rest)
        if cmd == "resolve":
            return cmd_resolve(rest)
        if cmd == "write":
            return cmd_write(rest)
        if cmd == "wipe":
            return cmd_wipe(rest)
        if cmd == "selftest":
            return cmd_selftest()
        return out({"ok": False, "error": "unknown command: %s" % cmd})
    except Exception as e:  # noqa: BLE001
        return out({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
