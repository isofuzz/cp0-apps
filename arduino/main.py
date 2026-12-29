#!/usr/bin/env python3
"""arduino: a mini Arduino IDE where an agent does the coding.

Say what the board should do; a pi-rust agent writes the sketch, builds it on
another machine, flashes the plugged-in board, reads serial, and iterates. You
steer in plain words; Tab has the manual tools (run again, serial, undo, code).

    boards     ESP32 (esptool), RP2040 / nRF52 / SAMD (UF2), AVR (avrdude):
               the XIAOs, Picos, Arduinos, ESP dev boards. Detected on USB.
    projects   sketches in ~/firmware/<name>/, compiled by a build host
               ([[builder]] in agent-providers.toml or FLASHER_BUILDERS: the
               first, then the next if it doesn't answer), artifact flashed here.
    agent      a pi-rust firmware engineer per project: describe what you want,
               it writes the sketch, builds, flashes, reads serial, fixes.
    serial     monitor any board's port (follows it across reboots).

UI only; the work is in boards / builder / projects / methods / serialmon /
agent (all UI-free, FAKE when headless) and the same pipeline is the cp0-fw CLI.
Preview on the device:  cp0-app test arduino wait:1 enter wait:1 enter wait:2 esc esc esc
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import agent as ag
import boards
import builder
import buildloop
import cp0agent as ca
import methods
import projects
import serialmon
import fwgit
import cp0code
import cp0tts
import staging

W, H = cp0.W, cp0.H

ABOUT = (
    "Pick '+ new idea', say what the board should do (type it, or space to dictate). "
    "The agent works it through: it checks the board's pins and looks up the parts' "
    "datasheets, writes the code, compiles it on a build host, fixes what the "
    "compiler complains about (up to 5 tries per request; the title shows 'build "
    "2/5 · 3 errors'), then flashes a plugged-in board and reads serial to check. "
    "It answers Done / Saw / Next, or Stuck / Tried / Next when it can't get there. "
    "Reply to steer it ('faster', 'keep going'). Tab has the manual tools: run "
    "again, serial, undo, code, build log (every try), board, libraries.\n\n"
    "Projects live in ~/firmware/<name>/ (a .ino sketch + project.json with the "
    "board). Build sends the sketch to a build host, which compiles it and sends "
    "back a ready file. The first build host is the default, the next ones the backup. Pick another "
    "with 'build host' (list: [[builder]] in ~/.config/cp0/agent-providers.toml).\n\n"
    "Flash picks the method from the board: esptool for ESP32, a UF2 copy for "
    "RP2040 / nRF52 / SAMD (it reboots the board into its bootloader itself; if "
    "that fails, double-tap reset or hold BOOT while plugging in), avrdude for "
    "Arduino AVR. After a flash the serial monitor opens.\n\n"
    "agent: pi-rust inside the project, the same brain as the agent app (alt "
    "switches model, the same list; a busy local model can hand the "
    "request over). Esc stops it.\n\n"
    "flash a file: .bin / .uf2 / .hex dropped straight into ~/firmware.\n\n"
    "Same pipeline from a shell: cp0-fw detect | build | flash | monitor | run.")

KEYS_SERIAL = [("enter", "send line"), ("tab", "cycle baud rate"), ("fn+f/x", "scroll")]


# ================================================================ helpers
def _voice_words(pr=None):
    """Tell speech-to-text the boards in play: the ones plugged in and the
    project's (its [voice.app_vocabulary] arduino words come from the config)."""
    try:
        import voiceapi
        words = [d.name for d in boards.detect()]
        if pr is not None and getattr(pr, "fqbn", None):
            words.append(str(pr.fqbn).split(":")[-1].replace("_", " "))
        voiceapi.set_context("arduino", words)
    except Exception:  # noqa: BLE001 - only a hint for the speech model
        pass


def _msg(app, text, title, keys=None):
    old, app.esc_quits = app.esc_quits, False
    try:
        app.message(text, title=title, keys=keys)
    finally:
        app.esc_quits = old


def _menu(app, items, title, selected=0):
    old, app.esc_quits = app.esc_quits, False
    try:
        return app.menu(items, title=title, selected=selected)
    finally:
        app.esc_quits = old


def _input(app, prompt, default=""):
    old, app.esc_quits = app.esc_quits, False
    try:
        return app.input(prompt, default)
    finally:
        app.esc_quits = old


def _confirm(app, title, body):
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("arduino", right="confirm")
            app.text(0, 34, title, size=15, bold=True, align="center", width=W)
            y = 60
            for ln in app.wrap(body, width=W - 24, size=12)[:5]:
                app.text(12, y, ln, size=12, color=cp0.MID)
                y += 16
            app.hint("y yes  n no")
            app.show()
            for k in app.keys(0.5):
                if k.name in ("y", "enter"):
                    return True
                if k.name in ("n", "esc", "del"):
                    return False
    finally:
        app.esc_quits = old
    return False


def _lines(app, title, lines):
    entries = [(t, c) if isinstance(t, str) else t for t, c in lines]
    scroll = 0
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title(title[:24], right="%d" % len(entries))
            scroll = min(scroll, w.log_view(app, entries, scroll))
            app.hint("up/down scroll  esc back")
            app.show()
            for k in app.keys(0.5):
                if k.name == "up":
                    scroll += 3
                elif k.name == "down":
                    scroll = max(0, scroll - 3)
                elif k.name in ("esc", "del", "enter"):
                    return
    finally:
        app.esc_quits = old


def run_job(app, title, fn):
    """fn(progress) in the background with a progress screen. Esc hides the
    screen only after the job ends (a half-done flash must not be abandoned)."""
    st = {"pct": None, "text": "starting..."}

    def progress(pct, text=""):
        st["pct"], st["text"] = pct, text
    job = app.background(fn, progress)
    t0 = time.time()
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running and not job["done"]:
            app.clear()
            app.title("arduino", right="%ds" % (time.time() - t0))
            w.ctext(app, W // 2, 50, title[:30], size=15, bold=True)
            if st["pct"] is not None:
                w.meter(app, 30, 80, W - 92, st["pct"] / 100.0, value="%d%%" % st["pct"])
            for i, ln in enumerate(app.wrap(st["text"] or "", width=W - 40, size=11)[:2]):
                w.ctext(app, W // 2, 104 + i * 14, ln, size=11, color=cp0.MID)
            app.hint("working...")
            app.show()
            app.keys(0.3)
    finally:
        app.esc_quits = old
    if job.get("error"):
        return {"ok": False, "error": str(job["error"])}
    return job.get("result")


def pick_device(app, family=None):
    devs = boards.detect()
    if family:
        same = [d for d in devs if d.family == family]
        loose = [d for d in devs if d.family in ("serial", "")]
        devs = same or loose or devs
    if not devs and boards.usb_mode() != "host":
        _msg(app, boards.USB_MODE_HELP[boards.usb_mode()] + "\n\nIn Slave mode the "
             "Cardputer is the USB device itself (badusb, adb), so the USB-A and left "
             "USB-C ports are off. Flipping the switch only takes effect after a reboot.",
             "USB mode")
        return None
    if not devs:
        _msg(app, "No board found on USB.\n\nPlug one in (USB-A, or the USB-C OTG port "
             "with an adapter). A board with no firmware may need its bootloader: "
             "double-tap reset, or hold BOOT while plugging in.", "arduino")
        return None
    if len(devs) == 1:
        return devs[0]
    i = _menu(app, ["%s  %s" % (d.short(), d.where()) for d in devs], "which board?")
    return devs[i] if i is not None else None


def host_name(s):
    return s.get("host") or builder.builders()[0][0]


# ================================================================ home
def screen_home(app, s):
    """New idea first, then the projects (each opens its agent chat), then more."""
    app.esc_quits = True
    sel = s.get("sel", 0)
    while app.running:
        devs = boards.detect()
        ps = projects.list_projects()
        rows = [("+ new idea", "describe it, the agent builds it", cp0.MID)]
        for p in ps:
            nm = _fit(app, p.name, 170, 13)
            rows.append((nm, _fit(app, p.about or p.state(), W - 36 - app.text_width(nm, 13), 11)))
        rows += [("more", "model, serial, files, build host")]
        sel = min(sel, len(rows) - 1)
        app.clear()
        app.title("arduino", right=_fit(app, ag.short_model(ag.chosen_model()), 230, 13))
        mode = boards.usb_mode()
        if mode != "host":
            chips = [("USB switch on Slave", True, True)]
        elif devs:
            chips = [(devs[0].short()[:24], True)]
            if len(devs) > 1:
                chips.append(("+%d" % (len(devs) - 1), True))
        else:
            chips = [("no board plugged in", False)]
        x = w.chips(app, chips)
        if mode != "host":
            app.text(x + 2, 28, "set USB-SW to Host, reboot", size=11, color=cp0.ACCENT)
        app.list(rows, sel, y=46, row_h=17, size=13, bottom=H - 18)
        app.hint("enter open  esc quit")
        app.show()
        for k in app.keys(1.0):
            if k.name == "down":
                sel = (sel + 1) % len(rows)
            elif k.name == "up":
                sel = (sel - 1) % len(rows)
            elif k.name == "enter":
                s["sel"] = sel
                if sel == 0:
                    return ("new", None)
                if sel == len(rows) - 1:
                    return ("more", None)
                return ("open", ps[sel - 1])
    return ("quit", None)


MORE_ROWS = ["coding model", "serial monitor", "flash a file", "write an OS to USB",
             "build host", "about"]


def _imager_jump(app):
    """Hop to the diskwriter app (write a whole OS image / erase a USB drive)."""
    run = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "diskwriter", "run")
    if not os.path.exists(run):
        _msg(app, "The diskwriter app isn't installed (hardware folder).", "write an OS to USB")
        return
    if _confirm(app, "write an OS to USB", "Open diskwriter? It writes a whole OS image (Raspberry "
                "Pi OS, Ubuntu, DietPi, rescue tools...) to a plugged-in USB drive, or erases a "
                "drive. This leaves the arduino app."):
        try:
            os.execv(run, [run])
        except OSError as e:
            _msg(app, "Couldn't open diskwriter:\n%s" % e, "write an OS to USB")


def screen_more(app, s):
    rows = list(MORE_ROWS)
    rows.insert(3, "staged firmware")         # pocket flasher: pre-built images
    rows.insert(4, "firmware git")
    i = _menu(app, rows, "more")
    if i is None:
        return
    act = rows[i]
    if act == "coding model":
        pick_model(app)
    elif act == "serial monitor":
        monitor(app, pick_device(app))
    elif act == "flash a file":
        screen_files(app, s)
    elif act == "write an OS to USB":
        _imager_jump(app)
    elif act == "staged firmware":
        screen_staged(app, s)
    elif act == "firmware git":
        screen_fwgit(app, s)
    elif act == "build host":
        screen_host(app, s)
    elif act == "about":
        _msg(app, ABOUT, "arduino  about")


def screen_fwgit(app, s):
    """Version control for ~/firmware: state, recent commits, push now."""
    if not fwgit.configured():
        _msg(app, "Version control is off. Point it at a git remote to push your firmware:\n\n"
                  "set 'firmware_remote' in ~/.config/cp0/settings (or the CP0_FIRMWARE_REMOTE "
                  "env), e.g. ssh://git@host:port/you/cp0-firmware.git. Then a flash auto-commits "
                  "and pushes.", "firmware git")
        return
    while app.running:
        app.busy("checking git...")
        st = fwgit.state()
        hist = fwgit.history(n=12)
        top = ("sync now (local changes)" if st == "local"
               else "synced to git" if st == "synced" else st)
        rows = [top] + ["%s  %s" % (h["date"], h["subject"][:30]) for h in hist]
        i = _menu(app, rows, "firmware git")
        if i == 0 and st == "local":
            app.busy("pushing to git...")
            fwgit.sync(label="manual sync")
            continue
        return


def screen_staged(app, s):
    """Pocket flasher: pick a pre-built, staged image and flash it to the board.
    The image carries its own recipe, so no build host is needed."""
    while app.running:
        items = staging.list_staged()
        if not items:
            _msg(app, "No staged firmware yet.\n\nStage a pre-built image to flash it here with no build "
                      "host:\n- from a project: Tab > 'stage this build' after it builds\n- from a laptop: "
                      "copy the image over, then on the device\n  cp0-fw stage add-idf <build dir>   (esp-idf)\n"
                      "  cp0-fw stage add <file> --fqbn <board>", "staged firmware")
            return
        i = _menu(app, [staging.summary(m) for m in items], "staged firmware")
        if i is None:
            return
        m = items[i]
        if not _confirm(app, "flash %s?" % m["name"][:16],
                        "%s\nto the plugged-in board. This replaces its firmware." % staging.summary(m)):
            continue
        dev = pick_device(app, m.get("family") or None)
        if not dev:
            continue
        r = run_job(app, "flashing %s" % m["name"][:16], lambda p: staging.flash(m, dev.port or dev.drive, p))
        if r and r.get("ok"):
            time.sleep(1.0)
            monitor(app, boards.refind(dev) or dev, 115200, note="flashed (staged)", reset=True)
        else:
            _lines(app, "flash failed", [((r or {}).get("error") or "failed", cp0.ACCENT)]
                   + [(ln, cp0.WHITE) for ln in ((r or {}).get("log") or "").splitlines()[-25:]])


def screen_host(app, s):
    hosts = builder.builders()
    job = app.background(lambda: [builder.health(n) for n, _ in hosts])
    app.busy("checking build hosts...")
    while app.running and not job["done"]:
        app.keys(0.1)
    res = job.get("result") or [{} for _ in hosts]
    items = ["%s  %s" % (n, "up" if r.get("ok") else "down") for (n, _), r in zip(hosts, res)]
    cur = [n for n, _ in hosts].index(host_name(s)) if host_name(s) in [n for n, _ in hosts] else 0
    i = _menu(app, items, "build host", selected=cur)
    if i is not None:
        s["host"] = hosts[i][0]


def _board_short(fqbn):
    """XIAO RP2040, not seeed_xiao_rp2040."""
    if not fqbn:
        return "no board"
    for f, name, _fam, _fmt in builder.OFFLINE_BOARDS:
        if f == fqbn:
            return name
    return fqbn.split(":")[-1][:16]


def _fit(app, text, width, size=11):
    if app.text_width(text, size) <= width:
        return text
    while text and app.text_width(text + "\u2026", size) > width:
        text = text[:-1]
    return text.rstrip() + "\u2026"


def pick_board(app, s, family=None, current=None):
    app.busy("asking %s for boards..." % host_name(s))
    job = app.background(builder.board_list, host_name(s))
    while app.running and not job["done"]:
        app.keys(0.1)
    bl = job.get("result") or []
    if family and family not in ("serial", ""):
        bl = [b for b in bl if b.get("family") == family] + \
             [b for b in bl if b.get("family") != family]
    if not bl:
        return None
    names = [b["name"] for b in bl]
    sel = next((n for n, b in enumerate(bl) if b["fqbn"] == current), 0)
    i = _menu(app, names, "board", selected=sel)
    return bl[i]["fqbn"] if i is not None else None


def pick_model(app):
    """Which model writes the code: every configured one, your own machines first.
    Returns the key picked (also saved as the flasher's default), or None."""
    app.busy("listing models...")
    job = app.background(lambda: [(m, ag.reachable(m)) for m in ag.list_models()])
    while app.running and not job["done"]:
        app.keys(0.1)
    ms = job.get("result") or []
    if not ms:
        _msg(app, "No models found. Is pi-rust set up (~/.pi/agent/models.json)?", "model")
        return None
    cur = ag.chosen_model()
    items = []
    for m, up in ms:
        tag = ("local" if up else "local, off") if ag.is_local(m) else "cloud"
        items.append("%s  %s%s" % (m.split("/", 1)[-1].replace(":cloud", ""), tag, "  <" if m == cur else ""))
    sel = next((i for i, (m, _) in enumerate(ms) if m == cur), 0)
    i = _menu(app, items, "coding model", selected=sel)
    if i is None:
        return None
    ag.set_model(ms[i][0])
    return ms[i][0]


def screen_new(app, s):
    """A new idea: the workbench with no project yet. The first message (typed
    or dictated) names the project, the board is guessed from USB (or left for
    the agent), and the agent starts on it straight away."""
    screen_agent(app, s, None)


def do_build(app, s, pr, show_ok=False):
    host = host_name(s)
    r = run_job(app, "building on %s" % host, lambda p: (p(None, pr.fqbn), pr.build(host))[1])
    if not r or not r.get("ok"):
        err = (r or {}).get("error") or "build failed"
        lines = builder.errors_only((r or {}).get("log") or "")
        _lines(app, "build failed", [(err, cp0.ACCENT)] + [(ln, cp0.WHITE) for ln in lines])
        return False
    if show_ok:
        rec = r["record"]
        _msg(app, "built on %s in %.0fs\n%s, %d bytes\n\n%s" % (
            rec["host"], rec.get("seconds") or 0, rec["format"], rec["size"],
            "\n".join((r.get("log") or "").strip().splitlines()[-3:])), "build")
    return True


def do_flash(app, pr=None, file_path=None):
    if file_path:
        fmt = os.path.splitext(file_path)[1].lstrip(".").lower()
        path, off, fqbn = file_path, 0, None
        fam = {"bin": "esp32", "hex": "avr"}.get(fmt)
    else:
        art = pr.artifact()
        if not art:
            _msg(app, "Nothing built yet. Build first.", "flash")
            return
        path, fmt, off = art
        fqbn, fam = pr.fqbn, pr.family
        if pr.stale() and not _confirm(app, "old build?", "The sketch, board or libraries changed since "
                                       "this build. Flash the old build anyway?"):
            return
    dev = pick_device(app, fam)
    if not dev:
        return
    if fam and not boards.compatible(dev, fam):
        if not _confirm(app, "board mismatch?", "The build is for %s but the plugged-in board "
                        "looks like %s. Flash anyway?" % (fam, dev.family)):
            return
    if not _confirm(app, "flash %s?" % os.path.basename(path)[:22],
                    "to %s on %s. This replaces the firmware on that board." % (
                        dev.name, dev.where())):
        return
    r = run_job(app, "flashing %s" % dev.name.lower()[:18],
                lambda p: methods.flash(dev, path, fmt, fqbn, off, p))
    if not r or not r.get("ok"):
        _lines(app, "flash failed", [((r or {}).get("error") or "failed", cp0.ACCENT)] +
               [(ln, cp0.WHITE) for ln in ((r or {}).get("log") or "").splitlines()[-30:]])
        return
    if pr is not None and fwgit.configured():        # version the flashed source (push in the background)
        app.background(fwgit.sync, pr.name, "flash " + (pr.fqbn or pr.family or "board"))
    time.sleep(1.0)
    nd = boards.refind(dev) or dev
    monitor(app, nd, pr.baud if pr else 115200,
            os.path.join(pr.build_dir(), "serial.log") if pr else None, note="flashed")


# ================================================================ serial
def monitor(app, dev, baud=115200, log_path=None, note="", reset=False):
    if not dev:
        return
    m = serialmon.Monitor(dev, baud, log_path, reset=reset)
    m.open()
    lines, partial, buf, scroll = [], "", "", 0
    old, app.esc_quits = app.esc_quits, False
    need = True
    try:
        while app.running:
            new, p2 = m.poll()
            if new or p2 != partial:
                lines.extend(new)
                del lines[:-500]
                partial = p2
                need = True
            if need:
                app.clear()
                app.title("serial", right="%s %d %s" % ((m.port or "...").replace("/dev/", ""),
                                                       baud, note))
                shown = lines + ([partial] if partial else [])
                if not shown and m.status:
                    shown = [(m.status, cp0.MID)]
                scroll = min(scroll, w.log_view(app, shown, scroll, y1=H - 34, gap=0))
                app.line(8, H - 33, W - 8, H - 33, cp0.DIM)
                app.text(8, H - 31, ("> " + buf + "_")[-46:], size=12, color=cp0.ACCENT)
                app.hint("enter send  fn+f/x scroll  tab baud  esc back")
                app.show()
                need = False
            for k in app.keys(0.08, raw=True):
                need = True
                if k.name == "esc":
                    return
                if k.name in ("?", "help"):
                    _msg(app, ABOUT, "arduino  about", keys=KEYS_SERIAL)
                elif k.name == "enter":
                    m.send(buf)
                    buf, scroll = "", 0
                elif k.name == "del":
                    buf = buf[:-1]
                elif k.name == "up":
                    scroll += 3
                elif k.name == "down":
                    scroll = max(0, scroll - 3)
                elif k.name == "tab":
                    rates = [9600, 57600, 115200, 230400, 460800, 921600]
                    baud = rates[(rates.index(baud) + 1) % len(rates)] if baud in rates else 115200
                    m.close()
                    m = serialmon.Monitor(dev, baud, log_path)
                    m.open()
                elif k.ch:
                    buf += k.ch
    finally:
        app.esc_quits = old
        m.close()


# ================================================================ agent (the workbench)
ACTIONS = ["run it again", "watch serial", "speak replies", "undo last change", "coding model",
           "view / edit code", "stage this build", "build log", "board", "libraries", "rename", "delete project"]


def _actions(app, s, pr, wb):
    """Tab menu: the manual tools, for when you want to poke at it yourself.
    Returns the (possibly renamed) project, or None if it was deleted."""
    rights = {"board": _board_short(pr.fqbn), "libraries": str(len(pr.meta.get("libraries") or [])),
              "undo last change": str(len(pr.snapshots())),
              "coding model": ag.short_model(wb.model, wb.models),
              "speak replies": "on" if wb.speak else ("off" if (cp0tts.tts_available() or boards.fake()) else "no tts")}
    i = _menu(app, ["%s  %s" % (a, rights[a]) if a in rights else a for a in ACTIONS], pr.name[:20])
    if i is None:
        return pr
    act = ACTIONS[i]
    if act == "run it again":
        if do_build(app, s, pr):
            do_flash(app, pr)
    elif act == "watch serial":
        monitor(app, pick_device(app, pr.family), pr.baud, os.path.join(pr.build_dir(), "serial.log"))
    elif act == "undo last change":
        label = pr.undo()
        wb.note("undid: %s" % label if label else "nothing to undo")
        if label and _confirm(app, "undone", "The sketch is back to before \"%s\". Flash that "
                              "version now?" % label[:40]):
            if do_build(app, s, pr):
                do_flash(app, pr)
    elif act == "coding model":
        k = pick_model(app)
        if k:
            wb.set_model(k)
    elif act == "speak replies":
        if not (cp0tts.tts_available() or boards.fake()):
            wb.note("no tts server set (voice tts_url)")
        else:
            wb.speak = not wb.speak
            if not wb.speak:
                wb.hush()
            wb.note("speak replies: " + ("on" if wb.speak else "off") + " (talk mode)")
    elif act == "view / edit code":
        paths = [os.path.join(pr.path, r) for r in sorted(pr.files())] or [pr.main_file()]
        if len(paths) == 1:
            path = paths[0]
        else:
            j = _menu(app, [os.path.basename(p) for p in paths], "which file")
            if j is None:
                return pr
            path = paths[j]
        if cp0code.edit(app, path, os.path.basename(path)):    # read-first; edit a line when you want
            pr.snapshot("hand edit")                           # so undo + git capture it
            wb.note("edited " + os.path.basename(path))
    elif act == "stage this build":
        art = pr.artifact()
        if not art:
            wb.note("build it first (nothing to stage)")
        else:
            m = staging.add_file(art[0], pr.fqbn, pr.name, origin="built here", offset=art[2])
            wb.note("staged %s · flash from More > staged firmware" % m["name"])
    elif act == "build log":
        st = buildloop.load(pr.path)
        rows = [("try %d: %s" % (t["n"], "built" if t.get("ok") else "%d errors%s, %s" % (
            t.get("count", 0), " (same)" if t.get("repeat") else "", t.get("first", "")[:60])),
            cp0.WHITE if t.get("ok") else cp0.ACCENT) for t in st.get("tries") or []]
        try:
            with open(os.path.join(pr.build_dir(), "log.txt")) as f:
                log = f.read()
        except OSError:
            log = "no build yet"
        _lines(app, "build log", rows + [(ln or " ", cp0.MID) for ln in log.splitlines()[-200:]])
    elif act == "board":
        f = pick_board(app, s, pr.family, pr.fqbn)
        if f:
            pr.set(fqbn=f)
    elif act == "libraries":
        v = _input(app, "Arduino libraries, comma separated", ", ".join(pr.meta.get("libraries") or []))
        if v is not None:
            pr.set(libraries=[x.strip() for x in v.split(",") if x.strip()])
    elif act == "rename":
        v = _input(app, "new name", pr.name)
        if v:
            pr = projects.rename(pr, v)
    elif act == "delete project":
        if _confirm(app, "delete %s?" % pr.name[:20], "The sketch, its builds and the agent's "
                    "memory of it go away. The board keeps what's on it."):
            projects.delete(pr)
            return None
    return pr


# chat layout (same grid as the agents app)
CHAT_TOP, CHAT_BOT = 42, 124
INPUT_Y = 129
LINE_H, SIZE = 16, 13
SHOW_STEPS = 3                                       # tool lines shown live under a running turn


class Workbench:
    """One project's chat with its firmware agent: you say what the board should
    do (typed or dictated), the agent works the loop (facts, code, build, fix,
    flash, serial), the answer lands as Done/Saw/Next. Tool lines stay dim and
    fold into one line when the turn ends."""

    def __init__(self, app, s, pr=None, first=None):
        self.app, self.s, self.pr = app, s, pr
        self.models = ag.models()
        self.toggles = ag.toggles(self.models)
        self.model = ag.chosen_model(self.models)
        self.entries = []                  # {"who": you|pi|note, "text", "tools"}
        self.buf, self.spoken = "", False
        self.job = None                    # ag.Ask
        self.pi_entry = None
        self.dict = None                   # cp0agent.Dictation
        self.speak = False                 # talk mode: read replies aloud (off by default)
        self.speaker = None                # cp0tts.Speaker while one is talking
        self.scroll = 0
        self.anchor = None
        self._flash = None
        self.voice = ca.voice_ok()
        self.awake = None
        self.handoff = None
        try:
            import awake
            self.awake = awake.KeepAwake("arduino", "building")
        except Exception:                               # noqa: BLE001
            pass
        if pr:
            for r, t in ag.history(pr):
                self.entries.append({"who": "you" if r == "user" else "pi", "text": t, "tools": []})
            if not pr.meta.get("builder"):
                pr.set(builder=host_name(s))
        if first:
            self.buf = first
            self.send()

    # ---- helpers
    def note(self, text):
        self.entries.append({"who": "note", "text": text})
        self.scroll = 0

    def flash(self, text, secs=2.5):
        self._flash = (text, time.time() + secs)

    def hush(self):
        if self.speaker:
            self.speaker.stop()
            self.speaker = None

    def set_model(self, key, keep=True):
        self.model = key
        if keep:
            ag.set_model(key)
        self.note("model: %s" % ag.short_model(key, self.models))

    def last_reply(self):
        for e in reversed(self.entries):
            if e["who"] == "pi" and e["text"]:
                return e
        return None

    def keep_awake(self, on):
        if self.awake is None or cp0.HEADLESS:
            return
        try:
            self.awake.enable() if on else self.awake.disable()
        except Exception:                               # noqa: BLE001
            pass

    # ---- actions
    def send(self):
        text = self.buf.strip()
        if not text:
            return
        self.hush()                                     # stop talking when you send the next message
        if not ag.binary() and not boards.fake():
            self.note("pi-rust isn't installed on this device (apps/agents/install.sh)")
            return
        if self.pr is None:                             # '+ new idea': the words name the project
            devs = boards.detect()
            self.pr = projects.new_project(projects.auto_name(text), boards.guess_fqbn(devs[0] if devs else None))
            self.pr.set(builder=host_name(self.s))
        self.entries.append({"who": "you", "text": text})
        self.start(text, self.spoken)
        self.buf, self.spoken = "", False

    def start(self, text, spoken, model=None):
        devs = boards.detect()
        self.job = ag.Ask(self.pr, text, devs[0] if devs else None, model=model or self.model,
                          spoken=spoken).start()
        self.pi_entry = {"who": "pi", "text": "", "tools": self.job.tools, "done": False}
        self.entries.append(self.pi_entry)
        self.scroll = 0
        self.keep_awake(True)

    def tick(self):
        j = self.job
        if j and j.done:
            if self.handoff:                            # alt while a busy local model kept it waiting
                key, self.handoff = self.handoff, None
                self.entries.remove(self.pi_entry)
                self.model = key
                self.note("asked %s instead" % ca.short_name(key))
                self.start(j.text, j.spoken, model=key)
                return
            self.pi_entry.update(text=j.reply, done=True, tools=list(j.tools))
            if j.note and j.model:
                self.model = j.model                    # the first model was off: say what answered
            self.job = None
            self.pr = projects.Project(self.pr.path)
            self.anchor = self.pi_entry
            self.keep_awake(False)
            cp0.tone(1320, 30) if not os.environ.get("FLASHER_MUTE") else None
            if self.speak and j.reply and (cp0tts.tts_available() or boards.fake()):
                self.hush()
                self.speaker = cp0tts.Speaker(cp0tts.spoken_part(j.reply), fake=boards.fake())
        d = self.dict
        if d and d.done:
            self.dict = None
            if d.err:
                self.note("didn't catch that: %s" % d.err[:60])
            elif not d.text:
                self.note("didn't catch that: no words came back")
            else:
                self.buf = (self.buf + " " + d.text).strip()
                self.spoken = True

    # ---- keys
    def on_key(self, k):
        """Returns 'back' to leave the screen."""
        n = k.name
        if n in ("up", "down"):
            self.scroll = max(0, self.scroll + (LINE_H * 2 if n == "up" else -LINE_H * 2))
            return None
        if self.dict:                                   # dictating
            if n == "esc":
                self.dict.cancel()
                self.dict = None
            elif n in ("space", "enter") and not self.dict.stopped:
                self.dict.stop()
            return None
        if self.job:                                    # the agent is working
            if n == "esc":
                self.job.cancel()
            elif n == "alt" and self.job.busy_waiting() and len(self.toggles) > 1:
                cur = self.job.model
                self.handoff = next((t for t in self.toggles if t != cur), None)
                if self.handoff:
                    self.job.cancel()
            return None
        empty = not self.buf
        if n == "esc":
            if self.speaker and self.speaker.playing:    # esc first stops the voice
                self.hush()
                return None
            if self.buf:
                self.buf, self.spoken = "", False
                return None
            return "back"
        if n == "enter" and empty:
            e = self.last_reply()
            if e:
                steps = "\n".join("· " + t for t in e.get("tools") or [])
                _msg(self.app, e["text"] + ("\n\nsteps:\n" + steps if steps else ""),
                     "%s says" % ca.short_name(self.model))
        elif n == "enter":
            self.send()
        elif n == "tab":
            if self.pr is None:
                self.flash("say what to build first")
                return None
            pr = _actions(self.app, self.s, self.pr, self)
            if pr is None:
                return "back"
            self.pr = pr
        elif n == "alt":
            if len(self.toggles) > 1:
                i = self.toggles.index(self.model) if self.model in self.toggles else -1
                self.set_model(self.toggles[(i + 1) % len(self.toggles)])
        elif n == "space" and empty and self.voice:
            _voice_words(self.pr)
            self.dict = ca.Dictation()
        elif n == "del":
            self.buf = self.buf[:-1]
            if not self.buf:
                self.spoken = False
        elif k.ch == "?" and empty:
            self.help()
        elif k.ch and k.ch.isprintable():
            self.buf += k.ch
        return None

    def help(self):
        keys = [("enter", "send; on an empty line, read the last answer and its steps")]
        if self.voice:
            keys.append(("space", "on an empty line: dictate; space again puts the words in the line"))
        keys += [("tab", "manual tools: run again, serial, undo, code, build log, board, libraries"),
                 ("alt", "switch model: " + " / ".join(ca.short_name(k) for k in self.toggles)
                  + "; while a busy local model keeps you waiting, ask the other one"),
                 ("up/down", "scroll the chat"),
                 ("esc", "stop the agent, clear the line, then back")]
        _msg(self.app, ABOUT, "arduino  help", keys=keys)

    # ---- drawing
    def frame_key(self):
        j, d = self.job, self.dict
        last = self.entries[-1] if self.entries else {}
        now = time.time()
        return (len(self.entries), last.get("text"), len(last.get("tools") or []), self.scroll, self.buf,
                self.model, self.anchor is not None, self._flash[0] if self._flash and now < self._flash[1] else None,
                (j.stage(), int(now)) if j else None,
                (round(d.level, 1), d.ready, d.stopped, int(d.seconds())) if d else None)

    def loop_status(self):
        if not self.pr:
            return ""
        return buildloop.status_text(buildloop.load(self.pr.path))

    def rows(self):
        out, width = [], W - 16
        self._starts = {}
        for e in self.entries:
            self._starts[id(e)] = sum(self._h(r) for r in out)
            if e["who"] == "you":
                for ln in self.app.wrap(e["text"], width - 40, SIZE):
                    out.append(("t", ln, cp0.MID, "right"))
            elif e["who"] == "note":
                for ln in self.app.wrap(e["text"], width, 11):
                    out.append(("n", ln, cp0.DIM, "center"))
            else:
                tools = e.get("tools") or []
                if not e.get("done"):                   # working: the last few steps, live
                    if len(tools) > SHOW_STEPS:
                        out.append(("n", "· %d earlier steps" % (len(tools) - SHOW_STEPS), cp0.DIM))
                    for tl in tools[-SHOW_STEPS:]:
                        out.append(("n", "· " + _fit(self.app, tl, width - 10, 11), cp0.DIM))
                for ln in (self.app.wrap(e["text"], width, SIZE) if e["text"].strip() else []):
                    out.append(("t", ln, cp0.WHITE))
                if e.get("done") and tools:             # answer first, the steps folded under it
                    builds = [t for t in tools if t.startswith(("build", "built"))]
                    tail = builds[-1] if builds else tools[-1]
                    out.append(("n", _fit(self.app, "· %d steps · %s" % (len(tools), tail), width, 11), cp0.DIM))
            out.append(("gap",))
        return out[:-1] if out else out

    @staticmethod
    def _h(r):
        return {"gap": 5, "n": 14}.get(r[0], LINE_H)

    def draw(self):
        app = self.app
        app.clear()
        name = self.pr.name if self.pr else "new idea"
        loop = self.loop_status()
        right = loop if (self.job and loop) or loop.startswith("stuck") else ag.short_model(self.model, self.models)
        app.title(_fit(app, name, W - app.text_width(right, 13) - 30, 15), right=right)
        # one dim line: the board and where things stand
        if self.pr:
            devs = [] if self.job else boards.detect()
            usb = ("plugged in" if devs else "USB on Slave" if boards.usb_mode() != "host" else "no board")
            st = {"new": "not built", "changed": "edited", "failed": "build failed"}.get(self.pr.state(),
                                                                                       self.pr.state())
            sub = "%s · %s · %s" % (_board_short(self.pr.fqbn), usb if not self.job else "working", st)
        else:
            sub = "say what the board should do"
        app.text(8, 26, _fit(app, sub, W - 16, 11), size=11, color=cp0.MID)
        if self.dict:
            self.draw_listening()
        else:
            self.draw_chat()
        app.line(8, INPUT_Y - 3, W - 8, INPUT_Y - 3, cp0.DIM)
        self.draw_input()
        app.hint(self.hint_text())

    def draw_chat(self):
        app = self.app
        rows = self.rows()
        total = sum(self._h(r) for r in rows)
        view = CHAT_BOT - CHAT_TOP
        if self.anchor is not None:                     # a reply opens at its first line
            start = self._starts.get(id(self.anchor))
            if start is not None:
                self.scroll = max(0, total - start - view)
            self.anchor = None
        self.scroll = min(self.scroll, max(0, total - view))
        y = CHAT_BOT - total + self.scroll
        for r in rows:
            h = self._h(r)
            if r[0] in ("t", "n") and y + h > CHAT_TOP and y + h <= CHAT_BOT + 1 and y >= CHAT_TOP - 1:
                al = r[3] if len(r) > 3 else "left"
                app.text(8, y, r[1], size=SIZE if r[0] == "t" else 11, color=r[2], align=al,
                         width=W - 30 if al == "right" else W - 16)     # clear of the scroll arrows
            y += h
        if not rows:
            tips = ["what should the board do?", "e.g. \"blink the LED twice a second\""]
            if self.voice:
                tips.append("type it, or space to say it")
            for i, t in enumerate(tips):
                app.text(0, 52 + i * 20, t, size=13, color=cp0.DIM if i else cp0.MID, align="center", width=W)
        if CHAT_BOT - total + self.scroll < CHAT_TOP:
            app.rect(W - 16, CHAT_TOP, 12, 14, fill=cp0.BLACK)
            app.text(W - 14, CHAT_TOP, "↑", size=11, color=cp0.MID)
        if self.scroll:
            app.rect(W - 16, CHAT_BOT - 14, 12, 14, fill=cp0.BLACK)
            app.text(W - 14, CHAT_BOT - 13, "↓", size=11, color=cp0.MID)

    def draw_listening(self):
        app, d = self.app, self.dict
        top = CHAT_TOP + 8
        if d.stopped:
            app.text(0, top, "turning it into text...", size=15, color=cp0.MID, align="center", width=W)
            return
        if not d.ready:
            app.text(0, top, "starting the mic...", size=15, color=cp0.MID, align="center", width=W)
            return
        label = "LISTENING"
        tw = app.text_width(label, 15, True)
        x = (W - tw - 18) // 2
        app.draw.ellipse((x, top + 3, x + 10, top + 13), fill=cp0.BAD)
        app.text(x + 18, top, label, size=15, bold=True)
        app.text(0, top + 22, "say what the board should do, then space", size=11, color=cp0.MID,
                 align="center", width=W)
        hist = d.history[-((W - 16) // 3):]
        x = W - 8 - len(hist) * 3
        for lv in hist:
            h = max(1, int(14 * lv))
            app.rect(x, 104 - h, 2, 2 * h, fill=cp0.WHITE if lv > 0.37 else cp0.DIM)
            x += 3

    def draw_input(self):
        app = self.app
        if self.dict:
            secs = int(self.dict.seconds())
            app.text(8, INPUT_Y, "%d:%02d" % (secs // 60, secs % 60), size=SIZE)
            return
        if self.job:
            dots = "." * (1 + int(time.time() * 2) % 3)
            secs = "%ds" % (time.time() - self.job.started)
            room = W - 16 - app.text_width(secs, 11) - 8
            app.text(8, INPUT_Y, _fit(app, self.job.stage() + dots, room, SIZE), size=SIZE, color=cp0.MID)
            app.text(8, INPUT_Y + 2, secs, size=11, color=cp0.DIM, align="right", width=W - 16)
            return
        s = "› " + self.buf + "_"
        while len(s) > 3 and app.text_width(s, SIZE) > W - 16:
            s = "…" + s[2:]
        app.text(8, INPUT_Y, s, size=SIZE, color=cp0.WHITE)

    def hint_text(self):
        if self.dict:
            return "space done · esc cancel" if not self.dict.stopped else "esc cancel"
        if self._flash and time.time() < self._flash[1]:
            return self._flash[0]
        if self.job:
            if self.job.busy_waiting() and len(self.toggles) > 1:
                other = next((t for t in self.toggles if t != self.job.model), None)
                return "alt: ask %s instead · esc stop" % ca.short_name(other)
            return "esc stops it"
        parts = []
        if self.buf:
            parts.append("enter send")
        elif self.last_reply():
            parts.append("enter read")
        if self.voice and not self.buf:
            parts.append("space dictate")
        if self.pr:
            parts.append("tab tools")
        if len(self.toggles) > 1:
            parts.append("alt model")
        if not self.buf:
            parts.append("? help")
        while len(parts) > 1 and self.app.text_width(" · ".join(parts), 11) > W - 16:
            parts.pop()
        return " · ".join(parts)


def screen_agent(app, s, pr=None, first=None):
    """The workbench: pr=None is a new idea (the first message names the project)."""
    wb = Workbench(app, s, pr, first)
    old, app.esc_quits = app.esc_quits, False
    shown = None
    try:
        while app.running:
            keys = app.keys(0.1 if (wb.job or wb.dict) else 0.5, raw=True)
            for k in keys:
                if wb.on_key(k) == "back":
                    return
            wb.tick()
            now = wb.frame_key()
            if keys or now != shown:                    # a frame is ~110 ms of the Zero's CPU
                wb.draw()
                app.show()
                shown = now
    finally:
        if wb.job:
            wb.job.cancel()
        if wb.dict:
            wb.dict.cancel()
        wb.keep_awake(False)
        app.esc_quits = old


# ================================================================ files
def screen_files(app, s):
    fs = projects.loose_files()
    if not fs:
        _msg(app, "Drop a .bin (ESP32, merged @0x0), .uf2 or .hex into ~/firmware "
             "and it shows up here.", "flash a file")
        return
    i = _menu(app, [os.path.basename(f) for f in fs], "flash a file")
    if i is not None:
        do_flash(app, None, fs[i])


# ================================================================ main
def main():
    app = cp0.App("arduino")
    s = {"sel": 0, "host": None}
    while app.running:
        act, pr = screen_home(app, s)
        if act == "quit":
            break
        app.esc_quits = False
        if act == "new":
            screen_new(app, s)
            s["sel"] = 1
        elif act == "open":
            screen_agent(app, s, pr)
        elif act == "more":
            screen_more(app, s)
        app.esc_quits = True


if __name__ == "__main__":
    main()
