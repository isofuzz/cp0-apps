#!/usr/bin/env python3
"""diskwriter: write a whole OS (or a rescue tool) to a plugged-in USB drive.

A pocket Raspberry-Pi-Imager. Pick an image -- Raspberry Pi OS, Ubuntu LTS,
DietPi, CachyOS, a drive-clone or disk-wipe tool, or any URL -- and it streams
the download straight onto the USB drive, nothing stored on the Zero's little SD
card. Every image is fetched live from the project's own source, so versions are
never stale.

Writing ERASES the drive, so you confirm the exact device first. The Zero's own
boot card is never offered and never written (the guard is in cp0disk).

The same catalog + writer is the `cp0-diskwriter` CLI, so the agent can do it too.

Headless preview:  cp0-app test diskwriter wait:1 down enter wait:1 esc esc
"""
import collections
import json
import os
import queue
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python"))

import cp0
import cp0widgets as w
import catalog
import cp0disk

W, H = cp0.W, cp0.H
CTL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "imagectl.py")
HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

ABOUT = ("Write a whole OS or a rescue tool to a USB drive. Pick a source (Raspberry Pi & ARM is "
         "searchable -- Raspberry Pi OS, Ubuntu LTS, DietPi and more; CachyOS and the rescue tools "
         "are for x86-64 PCs; or paste any URL). Pick the plugged-in USB drive. Confirm -- this "
         "ERASES that drive -- and it streams the image straight on, nothing stored on the Zero. "
         "Images are fetched live from each project, so they're never out of date. The Zero's own "
         "boot card is never listed and never written.")

HELP_KEYS = "arrows move   enter select   / search   esc back"


# --------------------------------------------------------------- helpers
def _resolve(app, entry_id):
    app.busy("resolving latest image...")
    try:
        return catalog.resolve(entry_id)
    except Exception as e:  # noqa: BLE001
        app.message("Couldn't resolve that image:\n%s" % e, title="diskwriter")
        return None


def _entries_menu(app, entries, title):
    """Show a list of catalog entries; return the chosen id or None."""
    if not entries:
        app.message("Nothing found. Try another search, or 'Custom URL'.", title=title)
        return None
    rows = []
    for e in entries:
        sz = ("  " + catalog.human_size(e["size"])) if e.get("size") else ""
        arch = {"arm": "Pi/ARM", "x86_64": "PC"}.get(e.get("arch"), "")
        rows.append("%s%s  %s" % (e["name"][:30], sz, arch))
    sel = app.menu(rows, title=title, hint=HELP_KEYS)
    if sel is None:
        return None
    return entries[sel]["id"]


def _browse_source(app, src):
    """Drill into one source; return a chosen entry id or None."""
    sid = src["id"]
    if sid == "custom":
        url = app.input("image URL (http/https)", default="https://")
        if not url or url == "https://":
            return None
        return "custom:" + url.strip()
    if sid == "rpi":
        q = app.input("search (blank = list all)", default="")
        app.busy("fetching the catalog...")
        try:
            entries = catalog.browse("rpi", (q or "").strip())
        except Exception as e:  # noqa: BLE001
            app.message("Couldn't load the Raspberry Pi catalog:\n%s" % e, title="diskwriter")
            return None
        return _entries_menu(app, entries, "Raspberry Pi & ARM")
    app.busy("fetching...")
    try:
        entries = catalog.browse(sid, "")
    except Exception as e:  # noqa: BLE001
        app.message("Couldn't load that source:\n%s" % e, title="diskwriter")
        return None
    return _entries_menu(app, entries, src["label"])


def _search_all(app):
    q = app.input("search all images", default="")
    if not q or not q.strip():
        return None
    app.busy("searching...")
    try:
        entries = catalog.search(q.strip())
    except Exception as e:  # noqa: BLE001
        app.message("Search failed:\n%s" % e, title="diskwriter")
        return None
    return _entries_menu(app, entries, "results for '%s'" % q.strip()[:16])


# --------------------------------------------------------------- targets
def _pick_target(app):
    try:
        tg = cp0disk.targets()
    except Exception as e:  # noqa: BLE001
        app.message("Couldn't list drives:\n%s" % e, title="diskwriter")
        return None
    if not tg:
        app.message("No USB drive found.\n\nPlug a spare USB stick / SD reader into the Zero "
                    "(the RIGHT-side ports). It will be ERASED. The Zero's own boot card is "
                    "never listed.", title="pick a drive")
        return None
    rows = ["%s  %s  %s" % (t["name"], (t["model"] or "drive")[:14], t["size_h"]) for t in tg]
    sel = app.menu(rows, title="write to which drive?", hint="this drive gets ERASED")
    if sel is None:
        return None
    return tg[sel]


def _confirm(app, img, target):
    name = img["name"][:34]
    sz = catalog.human_size(img["size"]) if img.get("size") else "unknown size"
    dev = "%s  %s  %s" % (target["name"], (target["model"] or "drive")[:14], target["size_h"])
    body = ("Write:  %s  (%s)\nOnto:   %s\n\nThis ERASES everything on %s.\nThere is no undo." %
            (name, sz, dev, target["path"]))
    sel = app.menu(["no, cancel", "ERASE %s and write" % target["name"]],
                   title="confirm", hint=body)
    return sel == 1


# --------------------------------------------------------------- write
def _terminal(msg):
    """The engine's last word: a {"done": true} result, or any object that says
    ok=false with an error (a refusal or usage error has no "done")."""
    return bool(msg.get("done")) or (msg.get("ok") is False and "error" in msg)


def _stream(app, args, draw, cancel_warn):
    """Run a root engine command (write/wipe) via sudo, streaming its JSON
    progress lines. Returns (result_dict_or_None, cancelled). draw(read,total,
    started) paints the screen each tick; esc offers to cancel."""
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except Exception as e:  # noqa: BLE001
        app.message("Couldn't start the engine:\n%s" % e, title="diskwriter")
        return None, False
    q = queue.Queue()
    errtail = collections.deque(maxlen=20)    # last stderr lines, for the error screen

    def reader():
        for line in proc.stdout:
            line = line.strip()
            if line:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    q.put(obj)
        q.put({"_eof": True})

    def drain_err():
        # keep stderr flowing so a chatty engine never blocks on a full pipe
        for line in proc.stderr:
            errtail.append(line.rstrip())

    threading.Thread(target=reader, daemon=True).start()
    errt = threading.Thread(target=drain_err, daemon=True)
    errt.start()
    read = total = 0
    started = time.time()
    result = None
    cancelled = False
    eof = False
    old_esc, app.esc_quits = app.esc_quits, False   # esc asks first; it never just quits
    try:
        while True:
            try:
                while True:
                    msg = q.get_nowait()
                    if msg.get("_eof"):
                        eof = True
                        continue
                    if "progress" in msg:
                        read, total = msg["progress"], msg.get("total", 0)
                    if _terminal(msg):
                        result = msg
            except queue.Empty:
                pass
            if result is not None:
                break
            # stdout is fully read (EOF seen) before we decide the result is missing
            if eof and proc.poll() is not None:
                break
            if not app.running:                     # the app is being closed
                proc.terminate()
                cancelled = True
                break
            draw(read, total, started)
            ks = app.keys(0.15)
            if any(getattr(k, "name", "") == "esc" for k in ks):
                if _confirm_cancel(app, cancel_warn):
                    proc.terminate()
                    cancelled = True
                    break
    finally:
        app.esc_quits = old_esc
    if cancelled:
        try:
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            proc.kill()
    elif result is None:
        try:
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            pass
        errt.join(timeout=1)
        err = " ".join(errtail).strip()[-200:]
        result = {"ok": False, "error": err or "the engine stopped unexpectedly"}
    return result, cancelled


def _run_write(app, img, target):
    device = target["path"]
    args = ["sudo", "-n", "python3", CTL, "write", img["url"], device,
            "--name", img.get("compressed_name") or ""]
    if img.get("sha256"):
        args += ["--sha256", img["sha256"]]

    def draw(read, total, started):
        _draw_progress(app, "writing", img["name"], target, read, total, started,
                       "downloads + writes straight to the drive   esc cancel")

    result, cancelled = _stream(app, args, draw,
                                "cancelling leaves the drive unbootable")
    if cancelled:
        app.message("Cancelled. %s was partly written and is NOT bootable -- reformat or rewrite "
                    "it before use." % target["name"], title="diskwriter")
        return
    if result is None:
        return
    _result_screen(app, img, target, result)


def _run_wipe(app):
    target = _pick_target(app)
    if not target:
        return
    sel = app.menu(["quick erase (wipe partition table)", "full erase (zero the whole drive)"],
                   title="erase %s?" % target["name"],
                   hint="%s %s" % ((target["model"] or "drive")[:16], target["size_h"]))
    if sel is None:
        return
    mode = "quick" if sel == 0 else "full"
    pretty = "quick-erase" if mode == "quick" else "FULL-erase (zero everything)"
    body = ("%s  %s  %s\n\nThis ERASES everything on %s.\nThere is no undo." %
            (target["name"], (target["model"] or "drive")[:14], target["size_h"], target["path"]))
    if app.menu(["no, cancel", "%s %s" % (pretty, target["name"])],
                title="confirm erase", hint=body) != 1:
        return
    args = ["sudo", "-n", "python3", CTL, "wipe", target["path"], "--mode", mode]

    def draw(read, total, started):
        _draw_progress(app, "erasing", "%s erase" % mode, target, read, total, started,
                       "esc cancel")

    result, cancelled = _stream(app, args, draw, "the drive is mid-erase")
    if cancelled:
        app.message("Stopped. %s is partly erased." % target["name"], title="diskwriter")
        return
    if result is None:
        return
    if result.get("ok") and mode == "quick":
        app.message("Quick-erased %s.\n\nThe partition table is gone, so it shows up as an "
                    "empty drive. The old data is still on it until overwritten -- use full "
                    "erase if that matters." % target["name"], title="diskwriter")
    elif result.get("ok"):
        app.message("Erased %s.\n\nEvery byte is zeroed; the drive reads blank -- repartition "
                    "or write a fresh image." % target["name"], title="diskwriter")
    else:
        app.message("Erase failed:\n%s" % result.get("error", "unknown"), title="diskwriter")


def _draw_progress(app, verb, label, target, read, total, started, foot):
    app.clear()
    app.title("diskwriter", right=verb)
    app.text(6, 24, label[:34], size=14, color=cp0.WHITE)
    app.text(6, 42, "%s  %s  %s" % (target["name"], (target["model"] or "drive")[:12],
             target["size_h"]), size=12, color=cp0.DIM)
    bx, by, bw, bh = 6, 70, W - 12, 18
    app.rect(bx, by, bw, bh, color=cp0.MID)
    frac = (read / total) if total else 0.0
    if total:
        app.rect(bx + 1, by + 1, max(1, int((bw - 2) * frac)), bh - 2, color=cp0.ACCENT, fill=True)
    elapsed = max(0.001, time.time() - started)
    rate = read / elapsed
    pct = ("%.0f%%" % (frac * 100)) if total else catalog.human_size(read)
    line = "%s   %s/s" % (pct, catalog.human_size(rate))
    if total and rate > 0:
        eta = int((total - read) / rate)
        line += "   ~%d:%02d left" % (eta // 60, eta % 60)
    app.text(bx, by + bh + 8, line, size=13, color=cp0.MID)
    app.text(6, H - 22, foot, size=11, color=cp0.DIM)
    app.show()


def _confirm_cancel(app, warn):
    sel = app.menu(["keep going", "stop now"], title="cancel?", hint=warn)
    return sel == 1


def _result_screen(app, img, target, res):
    if not res.get("ok"):
        err = res.get("error")
        if err:
            app.message("Write failed:\n%s" % err, title="diskwriter")
        else:
            app.message("CHECKSUM MISMATCH.\n\nThe data written to %s does not match the "
                        "published checksum -- the download may be corrupt. Do not boot it; "
                        "try again." % target["name"], title="diskwriter")
        return
    wrote = catalog.human_size(res.get("bytes_written", 0))
    if img.get("sha256"):
        tail = "Checksum verified."
    else:
        tail = "No published checksum to verify against."
    app.message("Done. Wrote %s to %s.\n%s\n\nEject it and boot it on the target machine." %
                (wrote, target["name"], tail), title="diskwriter")


# --------------------------------------------------------------- health
def _ctl_json(args, timeout=120):
    try:
        r = subprocess.run(["sudo", "-n", "python3", CTL, *args],
                           capture_output=True, text=True, timeout=timeout)
        lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
        if lines:
            return json.loads(lines[-1])
        return {"ok": False, "error": (r.stderr.strip()[:140] or "no output")}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:140]}


def _run_health(app):
    try:
        drives = cp0disk.all_drives()
    except Exception as e:  # noqa: BLE001
        app.message("Couldn't list drives:\n%s" % e, title="diskwriter")
        return
    if not drives:
        app.message("No drives found.", title="diskwriter")
        return
    rows = ["%s  %s  %s%s" % (d["name"], (d["model"] or "drive")[:13], d["size_h"],
            "  (boot)" if d["boot"] else "") for d in drives]
    sel = app.menu(rows, title="check which drive?", hint="SMART health is read-only")
    if sel is None:
        return
    d = drives[sel]
    app.busy("reading SMART...")
    _health_report(app, d, _ctl_json(["health", d["path"]]))


def _health_report(app, d, h):
    verdict_color = {"healthy": cp0.GOOD, "warning": cp0.WARN, "failing": cp0.BAD}
    while app.running:
        v = h.get("verdict", "unknown")
        app.clear()
        app.title("diskwriter", right="health")
        app.text(6, 24, "%s  %s" % (d["name"], (h.get("model") or d.get("model") or "drive")[:22]),
                 size=14, color=cp0.WHITE)
        info = "%s  %s" % (h.get("kind", "disk"), h.get("capacity_h") or d["size_h"])
        if h.get("temperature_c"):
            info += "  %d C" % h["temperature_c"]
        if h.get("power_on_hours"):
            info += "  %dh" % h["power_on_hours"]
        app.text(6, 42, info, size=12, color=cp0.MID)
        w.lamp(app, 6, 63, v in verdict_color, color=verdict_color.get(v, cp0.MID))
        app.text(28, 62, v.upper(), size=17, color=verdict_color.get(v, cp0.MID), bold=True)
        y = 84
        for reason in (h.get("reasons") or [])[:3]:
            app.text(6, y, "- " + reason, size=11, color=cp0.DIM, width=W - 12)
            y += 16
        app.show()
        opts = ["read speed test"]
        can_cap = (not d["boot"]) and (d["removable"] or d["usb"])
        if can_cap:
            opts.append("capacity / fake-flash test (ERASES)")
        opts.append("back")
        sel = app.menu(opts, title=d["name"], hint="")
        if sel is None or opts[sel] == "back":
            return
        if opts[sel] == "read speed test":
            app.busy("reading...")
            rt = _ctl_json(["readtest", d["path"]])
            app.message("Read speed: %s MB/s (%s)" % (rt.get("read_mb_s", "?"), rt.get("method", ""))
                        if rt.get("ok") else "failed: %s" % rt.get("error"), title="read test")
        else:
            body = ("%s  %s  %s\n\nThis ERASES the drive to verify its true capacity.\n"
                    "There is no undo." % (d["name"], (d["model"] or "drive")[:14], d["size_h"]))
            if app.menu(["no, cancel", "test %s (erases)" % d["name"]],
                        title="capacity test", hint=body) == 1:
                app.busy("testing capacity (can take a while)...")
                ct = _ctl_json(["captest", d["path"]], timeout=3600)
                if ct.get("ok"):
                    msg = {"genuine": "Genuine: the drive really holds its claimed size.",
                           "fake": "FAKE / counterfeit: this drive lies about its capacity.",
                           "unknown": "Inconclusive -- see the device."}.get(ct.get("verdict"),
                                                                              str(ct.get("verdict")))
                    if ct.get("usable"):
                        msg += "\nusable %s / announced %s" % (ct.get("usable"), ct.get("announced"))
                    app.message(msg, title="capacity test")
                else:
                    app.message("failed: %s" % ct.get("error"), title="capacity test")


# --------------------------------------------------------------- main
def main():
    app = cp0.App("diskwriter")
    if "--about" in sys.argv:
        app.message(ABOUT, title="diskwriter")
        return 0
    app.esc_quits = True
    srcs = catalog.sources()
    tail = ["check a drive", "erase a drive", "help"]
    while app.running:
        rows = ["search all images"] + [s["label"] for s in srcs] + tail
        sel = app.menu(rows, title="diskwriter  —  write an OS to USB",
                       hint="pick a source   enter select   esc quit")
        if sel is None:
            return 0
        label = rows[sel]
        if label == "help":
            app.message(ABOUT, title="diskwriter  about")
            continue
        if label == "check a drive":
            app.message("(headless) check a drive", title="diskwriter") if HEADLESS else _run_health(app)
            continue
        if label == "erase a drive":
            app.message("(headless) erase a drive", title="diskwriter") if HEADLESS else _run_wipe(app)
            continue
        if sel == 0:
            entry_id = _search_all(app)
        else:
            entry_id = _browse_source(app, srcs[sel - 1])
        if not entry_id:
            continue
        img = _resolve(app, entry_id)
        if not img:
            continue
        if HEADLESS:
            app.message("(headless) resolved %s" % img["name"], title="diskwriter")
            continue
        target = _pick_target(app)
        if not target:
            continue
        if not _confirm(app, img, target):
            continue
        _run_write(app, img, target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
