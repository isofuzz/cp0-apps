#!/usr/bin/env python3
"""cp0-fw (alias cp0-flasher): flash anything plugged in, build elsewhere. JSON out.

The headless face of the flasher app, and the tool the firmware agent drives.

  cp0-fw detect                         boards on USB (name, family, port, UF2 drive)
  cp0-fw builders | boards [--host H]   build hosts / boards a host can build
  cp0-fw new NAME --fqbn F              new project in ~/firmware/NAME
  cp0-fw set [P] [--fqbn F] [--libs "A,B"] [--baud N] [--host H] [--about TEXT]
  cp0-fw build [P] [--host H] [--json]  compile remotely -> P/build/; prints the errors a
                                        model can fix from (file:line, the lines around it,
                                        a hint) and the fix loop's state (try 2 of 5)
  cp0-fw flash [P | --file F] --yes [--port P] [--stale-ok] [--offset N]
                                        flash the last build (or a file) to the board;
                                        refuses a build older than the sources unless
                                        --stale-ok; --offset (hex/dec) for a loose .bin
  cp0-fw monitor [P] [--seconds 6] [--send TEXT] [--baud N]
  cp0-fw run [P] --yes [--seconds 6]    build + flash + monitor
  cp0-fw pins [P | --fqbn F]            the board's pin numbers, read from its core
  cp0-fw datasheet PART [--find W]... [--pages A-B] [--url U]  a part's datasheet (cp0-tool pdf)
  cp0-fw lib WORDS|HEADER.h             exact Arduino library names (for --libs)
  cp0-fw loop [P] [--reset]             the fix loop: tries used, errors per try
  cp0-fw stage list | add FILE [--fqbn F] | add --name N --chip C --part OFF:FILE..
         | add-idf BUILD_DIR [--name N] | flash NAME --yes [--port P] | rm NAME
                                        pocket flasher: stage a pre-built image (it
                                        carries its own esptool/uf2/avr recipe) and
                                        flash it later with no build host
  cp0-fw info / erase --yes [--port]    ESP chip info / erase (esptool)
  cp0-fw selftest

P = project name or path; default $CP0_FW_PROJECT, then the current folder,
then the most recently touched project. A P (or $CP0_FW_PROJECT) that isn't a
project is an error, never a fallback. Several boards that could take the build,
or one that can't: an error naming them; pick with --port. Exit code 0 = ok.
"""
import argparse
import json
import os
import sys

os.environ["CP0_HEADLESS"] = "1"
os.environ.setdefault("CP0_REAL", "1")

_HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import boards           # noqa: E402
import builder          # noqa: E402
import flasher as fl    # noqa: E402
import methods          # noqa: E402
import projects         # noqa: E402
import serialmon        # noqa: E402
import boardinfo        # noqa: E402
import buildloop        # noqa: E402
import staging          # noqa: E402


def emit(obj):
    print(json.dumps(obj, indent=1, default=str))
    sys.exit(0 if obj.get("ok") else 1)


def _is_project(pr):
    return bool(pr) and (os.path.exists(os.path.join(pr.path, "project.json"))
                         or any(f.endswith(".ino") for f in os.listdir(pr.path)))


def find_project(a):
    """(Project, None) or (None, error). A project named on the command line
    (or in $CP0_FW_PROJECT) must exist: a typo is an error, not a reason to
    pick some other project. Discovery (cwd, newest) only when none is named."""
    for cand, what in ((getattr(a, "project", None), "project"),
                       (os.environ.get("CP0_FW_PROJECT"), "CP0_FW_PROJECT")):
        if cand:
            pr = projects.get(cand)
            if _is_project(pr):
                return pr, None
            return None, "no such project: %r (%s; cp0-fw new NAME --fqbn F)" % (cand, what)
    pr = projects.get(os.getcwd())
    if _is_project(pr):
        return pr, None
    ps = projects.list_projects()
    if ps:
        return ps[0], None
    return None, "no project (cp0-fw new NAME --fqbn F)"


def project(a):
    pr, err = find_project(a)
    if err:
        emit({"ok": False, "error": err})
    return pr


def _no_board():
    mode = boards.usb_mode()
    return boards.USB_MODE_HELP[mode] if mode != "host" else "no board plugged in"


def device_for(pr=None, family=None):
    """(Device, None) or (None, error). The board for this project's build:
    incompatible boards are refused, several candidates need --port."""
    fam = family if family is not None else (pr.family if pr else "")
    dev, err = boards.choose(fam)
    if not dev and not err:
        err = _no_board()
    return dev, err


def parse_offset(text):
    """--offset as hex (0x10000) or decimal -> int, or raise ValueError."""
    try:
        off = int(str(text).strip(), 0)
    except ValueError:
        raise ValueError("bad --offset %r: give hex (0x10000) or decimal" % text)
    if off < 0 or off >= 0x10000000:
        raise ValueError("--offset %s is outside the flash" % text)
    if off % 0x1000:
        raise ValueError("--offset %s isn't on a 4 KB flash sector (0x1000) boundary" % text)
    return off


def say(text, ok=True):
    """Plain-text output (for the agent: easier for a small model than JSON)."""
    print(text)
    sys.exit(0 if ok else 1)


def c_detect(a):
    devs = boards.detect()
    mode = boards.usb_mode()
    out = {"ok": True, "usb_mode": mode, "devices": [dict(d.as_dict(), fqbn_guess=boards.guess_fqbn(d))
                                                     for d in devs]}
    if any(d.family in ("esp32", "serial") for d in devs):
        out["next"] = "ESP32s share one USB id: cp0-fw info tells the exact chip"
    if mode != "host":
        out["problem"] = boards.USB_MODE_HELP[mode]
    emit(out)


def c_builders(a):
    out = []
    for n, u in builder.builders():
        h = builder.health(n)
        out.append({"name": n, "url": u, "up": bool(h.get("ok")), "busy": h.get("busy"),
                    "error": h.get("error")})
    emit({"ok": True, "builders": out})


def c_boards(a):
    emit({"ok": True, "boards": builder.board_list(a.host or builder.builders()[0][0])})


def c_new(a):
    pr = projects.new_project(a.name, a.fqbn, a.baud)
    emit({"ok": True, "project": pr.path, "fqbn": pr.fqbn, "sketch": pr.main_file()})


def c_set(a):
    pr = project(a)
    kw = {}
    if a.fqbn:
        kw["fqbn"] = a.fqbn
    if a.libs is not None:
        kw["libraries"] = [x.strip() for x in a.libs.split(",") if x.strip()]
    if a.baud:
        kw["baud"] = a.baud
    if a.host:
        kw["builder"] = a.host
    if a.about is not None:
        kw["about"] = a.about.strip()[:80]
    pr.set(**kw)
    emit({"ok": True, "project": pr.path, "meta": pr.meta})


def _stage(pr, text):
    """Tell the flasher UI what's happening (it shows this while the agent works)."""
    try:
        if pr:
            pr.set_stage(text)
    except OSError:
        pass


def _build(pr, host):
    """One try of the fix loop: build, record it, and a text report."""
    st = buildloop.current(pr.path)
    n = buildloop.failed_tries(st)
    if buildloop.blocked(st):
        last = (st.get("tries") or [{}])[-1]
        return {"ok": False, "counted": False, "stage": "build", "text": (
            "NOT BUILT: this request already used its %d tries (last error: %s). Don't build again. Reply "
            "now: 'Stuck:' + the problem in plain words, what you tried, one question for the user." % (
                n, last.get("first") or "?"))}
    where = host or pr.meta.get("builder") or builder.builders()[0][0]
    _stage(pr, "building on %s (try %d/%d)" % (where, n + 1, st.get("max", buildloop.MAX_TRIES)))
    r = pr.build(host)
    rec = r.get("record") or {}
    used = rec.get("host", where)
    if not r["ok"] and not (r.get("log") or "").strip():
        _stage(pr, "build host down")                   # not the code's fault: not a try
        return {"ok": False, "counted": False, "stage": "build", "error": r.get("error"),
                "text": "BUILD NOT RUN: %s. Not counted as a try. Tell the user the build host is down "
                        "and stop." % (r.get("error") or "no build host answered")}
    if r["ok"]:
        att = buildloop.record(pr.path, st, True, seconds=r.get("seconds"), host=used)
        _stage(pr, "built")
        return {"ok": True, "stage": "build", "attempt": att["n"], "artifact": r.get("path"),
                "format": rec.get("format"), "size": rec.get("size"), "seconds": round(r.get("seconds") or 0, 1),
                "host": used, "text": buildloop.ok_report(r, att, st)}
    parsed = buildloop.parse(r.get("log") or "", pr.files())
    att = buildloop.record(pr.path, st, False, parsed, r.get("seconds"), used)
    text = buildloop.report(parsed, att, st, used, r.get("seconds") or 0)
    unknown = [h for h in parsed["libs_missing"] if os.path.basename(h) not in buildloop.LIBS
               and os.path.basename(h) not in buildloop.CORE]
    if unknown and not buildloop.blocked(st):
        try:                                            # look the library up now: one step less
            text += "\n\n" + boardinfo.libs(unknown[0])
        except Exception:                               # noqa: BLE001
            pass
    _stage(pr, "build failed: %s, fixing" % parsed["summary"])
    return {"ok": False, "stage": "build", "attempt": att["n"], "errors": parsed["count"],
            "repeat": att.get("repeat"), "blocked": bool(buildloop.blocked(st)), "host": used, "text": text,
            "log": "\n".join(builder.errors_only(r.get("log") or ""))}


def c_build(a):
    b = _build(project(a), a.host)
    if a.json:
        emit(b)
    say(b["text"], b["ok"])


def _flash(pr, file_path=None, port=None, offset=None, stale_ok=False):
    if file_path:
        ext = os.path.splitext(file_path)[1].lstrip(".").lower()
        path, fmt, off = file_path, ext, 0
        fqbn = pr.fqbn if pr else None
        fam = {"bin": "esp32", "hex": "avr", "uf2": ""}[ext] if ext in ("bin", "hex", "uf2") else ""
        if offset is not None:
            if ext != "bin":
                return {"ok": False, "error": "--offset only applies to a .bin (esptool); a .%s carries "
                                              "its own addresses" % ext}
            try:
                off = parse_offset(offset)
            except ValueError as e:
                return {"ok": False, "error": str(e)}
    else:
        if offset is not None:
            return {"ok": False, "error": "--offset is for a loose --file .bin; a build records its own offset"}
        art = pr.artifact()
        if not art:
            return {"ok": False, "error": "no successful build yet (cp0-fw build)"}
        path, fmt, off = art
        fqbn, fam = pr.fqbn, pr.family
        rec = pr.last_build() or {}
        if (rec.get("fqbn") or "") != pr.fqbn:
            return {"ok": False, "error": "the last build was for %s but the project's board is now %s: "
                                          "build again (cp0-fw build)" % (rec.get("fqbn") or "?", pr.fqbn or "?")}
        if pr.stale() and not stale_ok:
            return {"ok": False, "error": "the sketch or its libraries changed since the last build: build "
                                          "again (cp0-fw build), or pass --stale-ok to flash the old one"}
    if port:
        dev = boards.by_port(port, fam)
        if not boards.compatible(dev, fam):
            return {"ok": False, "error": "%s on %s can't take a %s build" % (dev.name, port, fam)}
    else:
        dev, err = device_for(pr, fam)
        if not dev:
            return {"ok": False, "error": err}
    _stage(pr, "flashing %s" % dev.name)
    r = methods.flash(dev, path, fmt, fqbn, off)
    _stage(pr, "flashed" if r.get("ok") else "flash failed")
    r.update(device=dev.as_dict(), file=path)
    if not r.get("ok"):
        r["log"] = "\n".join((r.get("log") or "").splitlines()[-12:])
    else:
        r.pop("log", None)
    return r


def c_flash(a):
    if not a.yes:
        emit({"ok": False, "error": "flashing overwrites the board; pass --yes"})
    pr = None if a.file else project(a)
    emit(_flash(pr, a.file, a.port, a.offset, a.stale_ok))


def c_monitor(a):
    pr = project(a) if not a.port else None
    if a.port:
        dev = boards.by_port(a.port)
    else:
        dev, err = device_for(pr)
        if not dev:
            emit({"ok": False, "error": err})
    log = os.path.join(pr.build_dir(), "serial.log") if pr else None
    _stage(pr, "reading serial")
    text, status = serialmon.capture(dev, a.baud or (pr.baud if pr else 115200),
                                     a.seconds, a.send, log, reset=a.reset)
    emit({"ok": True, "port": dev.port, "status": status, "serial": text[-6000:]})


def c_run(a):
    if not a.yes:
        emit({"ok": False, "error": "run flashes the board; pass --yes"})
    pr = project(a)
    b = _build(pr, a.host)
    if not b["ok"]:
        say(b["text"], False)
    dev, err = device_for(pr)
    if not dev:
        say(b["text"].split("\nNEXT:")[0] + "\nNOT FLASHED: %s. Tell the user it builds and %s." % (
            err, "to plug the board in" if err == _no_board() else "which board to use"), True)
    f = _flash(pr)
    if not f.get("ok"):
        say(b["text"].split("\nNEXT:")[0] + "\nFLASH FAILED: %s\n%s" % (f.get("error") or "?", f.get("log") or ""),
            False)
    import time
    time.sleep(1.5)                                     # let it re-enumerate
    dev = boards.refind(dev)                            # the board we flashed, or nobody
    _stage(pr, "reading serial")
    text, status = (serialmon.capture(dev, pr.baud, a.seconds, None,
                                      os.path.join(pr.build_dir(), "serial.log"))
                    if dev else ("", "board not back on USB yet"))
    lines = [ln for ln in text.splitlines() if ln.strip()][-25:]
    say("%s\nFLASHED to %s.\nSERIAL (%gs at %d baud%s):\n%s\nNEXT: if the serial output shows it works, "
        "reply Done/Saw/Next; if not, fix and run again." % (
            b["text"].split("\nNEXT:")[0], (f.get("device") or {}).get("name", "the board"), a.seconds, pr.baud,
            ", " + status if status else "", "\n".join(lines) or "(nothing printed)"), True)


def c_pins(a):
    fqbn = a.fqbn or project(a).fqbn
    if not fqbn:
        say("error: no board set (cp0-fw set --fqbn F; cp0-fw boards lists them)", False)
    t = boardinfo.pins_text(fqbn, a.host)
    say(t, not t.startswith("error"))


def c_datasheet(a):
    t = boardinfo.datasheet(" ".join(a.part), a.find or (), a.pages, a.url)
    say(t, not t.startswith("error"))


def c_lib(a):
    t = boardinfo.libs(" ".join(a.words))
    say(t, not t.startswith("error"))


def c_loop(a):
    pr = project(a)
    if a.reset:
        buildloop.begin(pr.path)
        say("loop reset: %d tries again" % buildloop.MAX_TRIES)
    st = buildloop.load(pr.path)
    tr = st.get("tries") or []
    if not tr:
        say("no builds yet in this request (%d tries available)" % buildloop.MAX_TRIES)
    rows = ["%d. %s %s" % (t["n"], "ok" if t.get("ok") else "%d errors%s" % (
        t.get("count", 0), " (same as before)" if t.get("repeat") else ""), t.get("first", "")[:80]) for t in tr]
    say("%s\n%s" % (buildloop.status_text(st), "\n".join(rows)))


def c_stage(a):
    cmd = a.stage_cmd
    if cmd == "list":
        emit({"ok": True, "staged": [dict(summary=staging.summary(m),
              **{k: m.get(k) for k in ("name", "tool", "chip", "family", "fqbn",
                                       "size", "label", "origin", "parts", "when")})
              for m in staging.list_staged()]})
    if cmd == "rm":
        nm = a.target or a.name
        emit({"ok": staging.remove(nm), "removed": nm})
    if cmd == "add-idf":
        if not a.target:
            emit({"ok": False, "error": "stage add-idf BUILD_DIR [--name N]  (esp-idf build or a manifest.json bundle)"})
        try:
            m = staging.from_dir(a.target, a.name, a.label or "")
        except Exception as e:  # noqa: BLE001
            emit({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
        emit({"ok": True, "staged": m})
    if cmd == "add":
        try:
            if a.part:
                parts = []
                for p in a.part:
                    off, _, fn = p.partition(":")
                    if not fn:
                        emit({"ok": False, "error": "--part OFFSET:FILE"})
                    parts.append((off, fn))
                m = staging.add_recipe(a.name or "firmware", parts, tool="esptool", chip=a.chip,
                                       baud=a.baud or 460800, flash_args=a.flash_arg or [], label=a.label or "")
            elif a.target:
                m = staging.add_file(a.target, a.fqbn, a.name, a.label or "")
            else:
                emit({"ok": False, "error": "stage add FILE [--fqbn F] | stage add --name N --chip C --part OFF:FILE..."})
        except Exception as e:  # noqa: BLE001
            emit({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
        emit({"ok": True, "staged": m})
    if cmd == "flash":
        nm = a.target or a.name
        if not a.yes:
            emit({"ok": False, "error": "flashing overwrites the board; pass --yes"})
        m = staging.get(nm)
        if not m:
            emit({"ok": False, "error": "no staged firmware %r (cp0-fw stage list)" % nm})
        r = staging.flash(m, a.port)
        r["staged"] = m["name"]
        if not r.get("ok"):
            r["log"] = "\n".join((r.get("log") or "").splitlines()[-15:])
        else:
            r.pop("log", None)
        emit(r)


def c_info(a):
    port = a.port or next((d.port for d in boards.detect() if d.port), None)
    if not port:
        emit({"ok": False, "error": "no serial port found"})
    emit(fl.detect(port))


def c_erase(a):
    if not a.yes:
        emit({"ok": False, "error": "erase is destructive; pass --yes"})
    port = a.port
    if not port:
        dev, err = boards.choose("esp32", [d for d in boards.detect() if d.port])
        if not dev:
            emit({"ok": False, "error": err or "no ESP32 serial port (pass --port)"})
        port = dev.port
    emit(fl.erase_flash(port))


def selftest():
    """Runs against a throwaway firmware root (never $CP0_FIRMWARE_DIR or
    ~/firmware), removed afterwards whatever happens."""
    import importlib
    import shutil
    import tempfile
    os.environ["CP0_FAKE"] = "1"
    root = tempfile.mkdtemp(prefix="cp0-fw-selftest-")
    old_root = os.environ.get("CP0_FIRMWARE_DIR")
    os.environ["CP0_FIRMWARE_DIR"] = root
    try:
        for m in (boards, builder, projects, methods, serialmon):
            importlib.reload(m)
        assert os.path.realpath(projects.ROOT) == os.path.realpath(root), projects.ROOT
        _selftest_body()
    finally:
        shutil.rmtree(root, ignore_errors=True)
        if old_root is None:
            os.environ.pop("CP0_FIRMWARE_DIR", None)
        else:
            os.environ["CP0_FIRMWARE_DIR"] = old_root
    assert fl._selftest() == 0
    assert buildloop._selftest() == 0
    assert boardinfo._selftest() == 0
    print("cp0-fw selftest: OK")
    return 0


def _selftest_body():
    import argparse as _ap
    assert boards.family_of_fqbn("esp32:esp32:XIAO_ESP32C6") == "esp32"
    assert boards.family_of_fqbn("Seeeduino:samd:seeed_XIAO_m0") == "samd"
    assert boards.family_of_fqbn("arduino:avr:uno") == "avr"
    assert boards.detect()[0].family == "rp2040"
    assert boards.usb_mode() == "host"

    # --- re-finding a board: a missing or ambiguous identity is None, never another board
    D = boards.Device
    a = D("2886", "0042", "XIAO RP2040", "rp2040", "app", port="/dev/ttyACM0", serial="AAA", sysfs="/s/1-1.1")
    b = D("2e8a", "0003", "RP2040 bootloader", "rp2040", "boot", drive="/dev/sda", serial="BBB", sysfs="/s/1-1.2")
    c = D("1a86", "7523", "CH340 serial board", "serial", "app", port="/dev/ttyUSB0", sysfs="/s/1-1.3")
    assert boards.find("nope") is None                  # FAKE board has no such serial
    assert boards.refind(D("2886", "0042", "x", "rp2040", "app", serial="ZZZ"), [a, b]) is None
    assert boards.refind(D("2e8a", "0003", "x", "rp2040", "boot", serial="AAA"), [a, b]) is a
    assert boards.refind(D("2886", "0042", "x", "rp2040", "app", sysfs="/s/1-1.2"), [a, b]) is b
    assert boards.refind(None, [a, b]) is None and boards.refind(None, [a]) is a
    twin = D("2886", "0042", "XIAO RP2040", "rp2040", "app", port="/dev/ttyACM1", serial="AAA", sysfs="/s/1-1.4")
    assert boards.refind(D("2886", "0042", "x", "rp2040", "app", serial="AAA"), [a, twin]) is None

    # --- choosing the board for a build: refuse incompatible, ask when several fit
    assert boards.choose("rp2040", [a]) == (a, None)
    dev, err = boards.choose("esp32", [a])
    assert dev is None and "can't take" in err, err
    dev, err = boards.choose("rp2040", [a, b])
    assert dev is None and "--port" in err, err
    assert boards.choose("rp2040", [a, c]) == (a, None)      # a serial bridge can't be an rp2040
    dev, err = boards.choose("esp32", [c, D("303a", "1001", "ESP32", "esp32", "app", port="/dev/ttyACM2")])
    assert dev is None and "--port" in err, err             # a CH340 could be an ESP32 too
    dev, err = boards.choose("", [a, c])
    assert dev is None and "--port" in err, err

    # --- UF2 drive: the same board by serial / USB port, not by vendor or family
    real_detect = boards.detect
    try:
        other = D("2e8a", "0003", "RP2040 bootloader", "rp2040", "boot", drive="/dev/sdb", serial="", sysfs="/s/1-1.9")
        boards.detect = lambda: [other]
        d, why = methods.wait_drive(a, seconds=0.6)
        assert d is None, d                             # same vendor/family, different board
        boards.detect = lambda: [other, D("2e8a", "0003", "RP2040 bootloader", "rp2040", "boot",
                                          drive="/dev/sdc", sysfs="/s/1-1.1")]
        d, why = methods.wait_drive(a, seconds=0.6)
        assert d and d.drive == "/dev/sdc", d           # its own USB port came back as a drive
        bare = D("?", "?", "/dev/ttyACM0", "rp2040", "app", port="/dev/ttyACM0")
        boards.detect = lambda: [other, b]
        d, why = methods.wait_drive(bare, seconds=0.6, before={"/dev/sdb"})
        assert d is b, d                                # exactly one new drive
        d, why = methods.wait_drive(bare, seconds=0.6)
        assert d is None and "several" in (why or ""), (d, why)
    finally:
        boards.detect = real_detect

    # --- AVR: a known board, options stripped, never a silent Uno
    assert methods.avr_params("arduino:avr:nano:cpu=atmega328") == methods.AVR["arduino:avr:nano"]
    assert methods.avr_params("arduino:avr:nano:cpu=atmega328old")[2] == 57600
    if not os.environ.get("CP0_FLASHER_AVR_PARAMS"):
        assert methods.avr_params("arduino:avr:pro") is None
        assert methods.avr_params(None) is None

    # --- --offset
    assert parse_offset("0x10000") == 0x10000 and parse_offset("65536") == 0x10000
    for bad in ("0x10", "-4096", "zz"):
        try:
            parse_offset(bad)
            raise AssertionError("offset %s accepted" % bad)
        except ValueError:
            pass

    # --- builder replies are checked before anything is flashed
    import base64
    assert not builder.parse_build(["nope"])["ok"]
    assert not builder.parse_build({"ok": True})["ok"]
    assert not builder.parse_build({"ok": True, "artifact": {"format": "exe", "data_b64": "AA=="}})["ok"]
    assert not builder.parse_build({"ok": True, "artifact": {"format": "uf2", "data_b64": "!!"}})["ok"]
    assert not builder.parse_build({"ok": True, "artifact": {"format": "uf2", "data_b64": ""}})["ok"]
    good = builder.parse_build({"ok": True, "log": "x", "artifact": {
        "format": "uf2", "offset": 0, "data_b64": base64.b64encode(b"UF2").decode()}})
    assert good["ok"] and good["artifact"]["data"] == b"UF2", good

    # --- serial: a stream with no newline doesn't grow forever
    mon = serialmon.Monitor(None)
    mon._read = lambda: b"x" * (serialmon.MAX_PARTIAL * 3)
    new, part = mon.poll()
    assert len(part) <= serialmon.MAX_PARTIAL and new, (len(part), len(new))

    # --- a project, end to end
    pr = projects.new_project("cli selftest", "rp2040:rp2040:seeed_xiao_rp2040")
    assert pr.path.startswith(projects.ROOT)
    pr2, err = find_project(_ap.Namespace(project="cli_selftset"))        # a typo
    assert pr2 is None and "no such project" in err, err
    pr2, err = find_project(_ap.Namespace(project="cli_selftest"))
    assert pr2 and pr2.path == pr.path, err
    r = pr.build("local")
    assert r["ok"] and pr.artifact(), r
    assert not pr.stale()
    f = _flash(pr)
    assert f["ok"], f
    with open(pr.main_file(), "a") as fh:
        fh.write("// edited after the build\n")
    f = _flash(pr)
    assert not f["ok"] and "--stale-ok" in f["error"], f
    assert _flash(pr, stale_ok=True)["ok"]
    assert not _flash(pr, offset="0x10000")["ok"]       # --offset is for loose .bin files
    pr.set(fqbn="esp32:esp32:XIAO_ESP32C6")
    f = _flash(pr, stale_ok=True)
    assert not f["ok"] and "build again" in f["error"], f    # recorded target != current board
    pr.set(fqbn="rp2040:rp2040:seeed_xiao_rp2040")
    r = pr.build("local")
    text, _ = serialmon.capture(boards.detect()[0], 115200, 1.0)
    assert "hello" in text, text
    pr.snapshot("make it faster")
    with open(pr.main_file(), "a") as fh:
        fh.write("// changed\n")
    pr.set(added_later="x")
    assert pr.undo() == "make it faster" and "// changed" not in open(pr.main_file()).read()
    assert "added_later" not in pr.meta, pr.meta        # undo restores the metadata, not merges it
    assert pr.undo() is None
    assert projects.auto_name("make the LED blink when I press the button").startswith("led_blink_press")
    assert boards.guess_fqbn(boards.detect()[0]) == "rp2040:rp2040:seeed_xiao_rp2040"


def main():
    p = argparse.ArgumentParser(prog="cp0-fw", description=__doc__.splitlines()[0])
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("detect")
    s.add_parser("builders")
    x = s.add_parser("boards"); x.add_argument("--host")
    x = s.add_parser("new"); x.add_argument("name"); x.add_argument("--fqbn", default="")
    x.add_argument("--baud", type=int, default=115200)
    x = s.add_parser("set"); x.add_argument("project", nargs="?"); x.add_argument("--fqbn")
    x.add_argument("--libs"); x.add_argument("--baud", type=int); x.add_argument("--host")
    x.add_argument("--about")
    x = s.add_parser("build"); x.add_argument("project", nargs="?"); x.add_argument("--host")
    x.add_argument("--json", action="store_true")
    x = s.add_parser("pins"); x.add_argument("project", nargs="?"); x.add_argument("--fqbn")
    x.add_argument("--host")
    x = s.add_parser("datasheet"); x.add_argument("part", nargs="+"); x.add_argument("--find", action="append")
    x.add_argument("--pages"); x.add_argument("--url")
    x = s.add_parser("lib"); x.add_argument("words", nargs="+")
    x = s.add_parser("loop"); x.add_argument("project", nargs="?"); x.add_argument("--reset", action="store_true")
    x = s.add_parser("flash"); x.add_argument("project", nargs="?"); x.add_argument("--file")
    x.add_argument("--port"); x.add_argument("--yes", action="store_true")
    x.add_argument("--bin", dest="file", help=argparse.SUPPRESS)      # old cp0-arduino flag
    x.add_argument("--offset", help="flash offset for a loose --file .bin (hex or decimal)")
    x.add_argument("--stale-ok", action="store_true", dest="stale_ok",
                   help="flash the last build even if the sources changed since")
    x.add_argument("--no-verify", action="store_true", help=argparse.SUPPRESS)
    x = s.add_parser("monitor"); x.add_argument("project", nargs="?")
    x.add_argument("--seconds", type=float, default=6.0); x.add_argument("--send")
    x.add_argument("--baud", type=int); x.add_argument("--port")
    x.add_argument("--reset", action="store_true", help="pulse reset on open (catch boot / self-test output)")
    x = s.add_parser("run"); x.add_argument("project", nargs="?"); x.add_argument("--host")
    x.add_argument("--seconds", type=float, default=6.0); x.add_argument("--yes", action="store_true")
    x = s.add_parser("info"); x.add_argument("--port")
    x = s.add_parser("erase"); x.add_argument("--port"); x.add_argument("--yes", action="store_true")
    x = s.add_parser("stage")
    x.add_argument("stage_cmd", choices=["list", "add", "add-idf", "flash", "rm"])
    x.add_argument("target", nargs="?")
    x.add_argument("--name"); x.add_argument("--fqbn"); x.add_argument("--chip"); x.add_argument("--baud", type=int)
    x.add_argument("--part", action="append"); x.add_argument("--flash-arg", action="append", dest="flash_arg")
    x.add_argument("--label"); x.add_argument("--port"); x.add_argument("--yes", action="store_true")
    s.add_parser("ports")
    s.add_parser("selftest")
    a = p.parse_args()
    if a.cmd == "selftest":
        sys.exit(selftest())
    if a.cmd == "ports":
        a.cmd = "detect"
    try:
        {"detect": c_detect, "builders": c_builders, "boards": c_boards, "new": c_new,
         "set": c_set, "build": c_build, "flash": c_flash, "monitor": c_monitor, "run": c_run,
         "info": c_info, "erase": c_erase, "pins": c_pins, "datasheet": c_datasheet, "lib": c_lib,
         "loop": c_loop, "stage": c_stage}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:                              # noqa: BLE001
        emit({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


if __name__ == "__main__":
    main()
