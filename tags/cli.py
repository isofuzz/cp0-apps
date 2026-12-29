#!/usr/bin/env python3
"""nfc headless CLI, the cp0 JSON convention (see apps/agents/skills/cardputer/tools.md).

Reuses apps/nfc/reader.py (Reader -> PN532Killer / ST25R3916 cap / Proxmark / fake)
and the crapto1 key solvers (crack_hw.py). One JSON object per run.

    cp0-tags read [--port P]              # dump a present tag's UID / type / blocks (passive)
    cp0-tags mode reader|sniffer|emulator # PN532Killer firmware work mode (`mode status` reads it)
    cp0-tags sniff [--seconds S]          # guided sniff -> mfkey64 crack: tap the fob at ITS reader
    cp0-tags emulate [--seconds S]        # guided emulate -> mfkey32 crack: tap the killer on the reader
    cp0-tags crack mfkey64 <uid nt nr ar at>   # recover one Classic sector key from a captured auth (hex)
    cp0-tags clone --yes [--port P]       # write a recovered dump to a gen1a magic card (Proxmark)
    cp0-tags proxmark read|autopwn|mfu|iso15|desfire   # Proxmark3/5 desk crack via the pm3 client

All of this is for 13.56 MHz cards you OWN. read / mode status / crack / proxmark
read are passive; sniff and emulate capture a live auth (you tap the card); `clone`
WRITES a card so it needs --yes. CP0_HEADLESS=1 forces the fake reader (one sample
tag); to drive the real PN532Killer / NFC cap / Proxmark on the device, run with
CP0_HEADLESS=0. This reader can't brute MIFARE from nothing: the path for a hardened
fob is sniff/emulate a live auth -> mfkey, or a Proxmark autopwn.
"""
import argparse
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import reader as nfc  # noqa: E402


def _out(obj):
    print(json.dumps(obj))
    sys.exit(0 if obj.get("ok") else 1)


def _tag_json(tag):
    if not tag:
        return None
    blocks = [{"addr": addr, "data": " ".join("%02X" % b for b in data)}
              for addr, data in tag.get("blocks", [])]
    return {"uid": tag.get("uid"), "atqa": tag.get("atqa"), "sak": tag.get("sak"),
            "type": tag.get("type"), "size": tag.get("size"),
            "sectors_unlocked": tag.get("sectors_unlocked"),
            "sectors_total": tag.get("sectors_total"), "blocks": blocks}


def cmd_read(a):
    r = nfc.Reader(port=a.port)
    try:
        tag = r.read_tag()
        caps = r.capabilities()
    finally:
        r.close()
    out = {"ok": True, "backend": r.backend, "reader": caps["reader"], "status": r.status,
           "present": tag is not None, "tag": _tag_json(tag), "capabilities": caps}
    # One plain next step so the agent never dead-ends on "not connected".
    if tag is None:
        out["note"] = caps["note"] if r.backend in ("none", "fake") else \
            "no tag in the field: hold the tag/fob flat on the reader and try again"
    elif _is_classic(tag) and not tag.get("blocks"):
        out["note"] = ("read the UID, but this tag's data sectors are key-protected. " + (
            caps["note"] if not caps["classic_default"] else
            "The current setup can read its UID but not its protected sectors "
            "(this reader could try a live-auth capture: `cp0-tool tags sniff`)."))
    else:
        out["note"] = ""
    _out(out)


def _is_classic(tag):
    return "Classic" in (tag.get("type") or "")


def cmd_selftest(_a):
    """Headless assertions on tag classification, sector math, the fake reader and
    the reconstructed ID handshake: the pieces the GUI and this CLI share."""
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # classify: ATQA/SAK -> family + capacity
    ck("classify Classic 1K", nfc.classify(0x0004, 0x08)[0] == "MIFARE Classic 1K")
    ck("classify Classic 4K", nfc.classify(0x0002, 0x18)[0] == "MIFARE Classic 4K")
    ck("classify UL/NTAG", "Ultralight" in nfc.classify(0x0044, 0x00)[0])
    ck("classify ISO-4", "ISO14443-4" in nfc.classify(0x0344, 0x20)[0])
    ck("sector count 1K=16", nfc.sector_count("MIFARE Classic 1K") == 16)
    ck("sector count unknown=0", nfc.sector_count("whatever") == 0)

    # fake reader: one sample Classic tag, full dict shape
    r = nfc.Reader()
    try:
        ck("backend fake", r.backend == "fake")
        tag = r.read_tag()
        ck("fake read yields a tag", tag is not None)
        ck("tag shape", {"uid", "atqa", "sak", "type", "size", "blocks"} <= set(tag))
        ck("tag has blocks", len(tag["blocks"]) > 0)
        ck("sectors reported", tag["sectors_total"] == 16 and tag["sectors_unlocked"] == 2)
        ck("fake emulate arms", r.emulate(tag) is True)
        r.stop_emulate()
        ck("fake sniff lines", len(r.sniff()) > 0)
        ck("fake lf tag", (r.lf_read() or {}).get("id"))

        # id_exchange: reconstructed handshake from the tag's own fields
        ex = nfc.id_exchange(tag)
        ck("exchange starts with REQA", ex[0] == ("reader>tag", "26"))
        ck("exchange has anticollision", any(h == "93 20" for _w, h in ex))
        ck("exchange ends in SAK", ex[-1][1].endswith("(SAK)"))
    finally:
        r.close()

    passed = sum(1 for c in checks if c["ok"])
    _out({"ok": passed == len(checks), "passed": passed,
          "total": len(checks), "checks": checks})


def cmd_crack(a):
    """MIFARE Classic key recovery via the on-device crapto1 solvers (crack_hw.py:
    mfkey64 / mfkey32v2 built from proxmark3 tools/mfc). For a HARDENED no-default
    card, the path is SNIFF a live auth -> mfkey64 offline."""
    import crack_hw
    if a.op == "status":
        _out({"ok": True, "tools": crack_hw.tool_status()})
    elif a.op == "selftest":
        ok, key = crack_hw.selftest()
        _out({"ok": ok, "key": key, "expected": "FFFFFFFFFFFF"})
    elif a.op == "mfkey64":
        if len(a.args) != 5:
            _out({"ok": False, "error": "mfkey64 needs: uid nt nr ar at (hex)"})
        key, _raw = crack_hw.mfkey64(*a.args)
        _out({"ok": key is not None, "key": key})
    else:
        _out({"ok": False, "error": "unknown crack op: %s" % a.op})


def cmd_mode(a):
    """Set/show the PN532Killer firmware work mode. The killer has NO physical
    switch -- mode is firmware-only (vendor cmd 0xAC). 'reader' for a desk read /
    crack, 'sniffer' to capture a live fob<->reader auth for mfkey64, 'emulator'
    to replay. Reading back confirms it took."""
    r = nfc.Reader()
    try:
        if r.backend != "serial" or not getattr(r, "is_killer", False):
            _out({"ok": False, "error": "no PN532Killer on %s (backend=%s)" % (r.port, r.backend)})
        if a.mode == "status":
            _out({"ok": True, "work_mode": r.get_work_mode()})
        ok = r.set_work_mode(a.mode)
        _out({"ok": ok, "set": a.mode, "work_mode": r.get_work_mode()})
    finally:
        r.close()


def _default_key_map(r, uid_bytes, total=16):
    """Which sectors open with the default key FFFFFFFFFFFF (A then B). Fast, for
    the merge baseline. Returns {(sector,'A'|'B'): 'FFFFFFFFFFFF'}."""
    known = {}
    for sec in range(total):
        first = sec * 4
        for kt, lab in ((0x60, "A"), (0x61, "B")):
            if r._select_serial() is None:
                continue
            if r._auth(kt, first, "FFFFFFFFFFFF", uid_bytes):
                known[(sec, lab)] = "FFFFFFFFFFFF"
    return known


def cmd_sniff(a):
    """Guided sniff -> mfkey64 crack of the non-default sectors. Puts the killer in
    SNIFFER mode, captures while you TAP THE FOB AT ITS REAL READER, recovers each
    touched sector's key with mfkey64, merges with the default-key sectors, and
    writes a full-dump JSON. Only sectors the reader actually authenticates yield
    keys -- never faked. `sniff selftest` verifies the solve/merge path with no HW."""
    import crack_hw
    if a.selftest:
        ok, key, known = crack_hw.sniff_selftest()
        _out({"ok": ok, "sniff_key": key, "sectors_known": known,
              "note": "verifies decode->mfkey64->merge->dump on the mfkey64 test vector"})
    r = nfc.Reader()
    try:
        if r.backend != "serial" or not getattr(r, "is_killer", False):
            _out({"ok": False, "error": "no PN532Killer on %s (backend=%s)" % (r.port, r.backend)})
        tag = r.read_tag()
        if not tag:
            _out({"ok": False, "error": "no tag on the killer (place the fob to read its UID first)"})
        uid_s = tag["uid"] if isinstance(tag["uid"], str) else " ".join("%02X" % b for b in tag["uid"])
        uid_hex = uid_s.replace(" ", "")
        uid_bytes = bytes.fromhex(uid_hex)
        known = _default_key_map(r, uid_bytes)            # the already-cracked sectors
        raw = r.sniff_capture(seconds=a.seconds)          # TAP AT THE READER NOW
        sniff = crack_hw.crack_sniff(raw, uid_hex)        # mfkey64 per captured auth
        dump = crack_hw.merge_dump(uid_hex, 16, known, sniff)
        path = os.path.join(_HERE, "data", "%s-crack.json" % uid_hex)
        try:
            with open(path, "w") as fh:
                json.dump(dump, fh)
        except OSError:
            path = None
        _out({"ok": True, "uid": uid_s, "captured_bytes": len(raw),
              "sniff_recovered": {"%d%s" % (s, kt): k for (s, kt), k in sniff.items()},
              "sectors_known": dump["sectors_known"], "sectors_total": 16,
              "unknown_sectors": [d["sector"] for d in dump["sectors"] if not d["known"]],
              "saved": path,
              "note": ("tap the fob at its real reader during the capture window. "
                       "ReadSniffData format validated vs the NFC-funs doc; records "
                       "read back 0xFF (empty) until a real auth is captured, so an "
                       "empty sniff_recovered means nothing was tapped yet")})
    finally:
        r.close()


def cmd_emulate(a):
    """Guided emulate -> mfkey32v2 crack. Loads the fob's UID into the killer's
    emulator, captures the reader's auth attempts while you TAP THE KILLER ON THE REAL
    READER a few times, recovers each touched sector's key via mfkey32v2, merges with
    the default-key sectors, writes a full-dump JSON. Only authenticated sectors yield
    keys. `emulate selftest` verifies the solve/merge path with no hardware."""
    import crack_hw
    if a.selftest:
        ok, key, known = crack_hw.emulate_selftest()
        _out({"ok": ok, "emulate_key": key, "sectors_known": known,
              "note": "verifies emulate->mfkey32v2->merge->dump on the mfkey32v2 test vector"})
    r = nfc.Reader()
    try:
        if r.backend != "serial" or not getattr(r, "is_killer", False):
            _out({"ok": False, "error": "no PN532Killer on %s (backend=%s)" % (r.port, r.backend)})
        tag = r.read_tag()
        if not tag:
            _out({"ok": False, "error": "place the fob on the killer once to load its UID, then re-run"})
        uid_s = tag["uid"] if isinstance(tag["uid"], str) else " ".join("%02X" % b for b in tag["uid"])
        uid_hex = uid_s.replace(" ", "")
        uid_bytes = bytes.fromhex(uid_hex)
        known = _default_key_map(r, uid_bytes)
        raw = r.emulate_capture(dict(tag), seconds=a.seconds)   # TAP KILLER ON READER NOW
        em = crack_hw.crack_emulate(raw, uid_hex)
        dump = crack_hw.merge_dump(uid_hex, 16, known, em)
        path = os.path.join(_HERE, "data", "%s-crack.json" % uid_hex)
        try:
            with open(path, "w") as fh:
                json.dump(dump, fh)
        except OSError:
            path = None
        _out({"ok": True, "uid": uid_s, "captured_bytes": len(raw),
              "emulate_recovered": {"%d%s" % (s, kt): k for (s, kt), k in em.items()},
              "sectors_known": dump["sectors_known"], "sectors_total": 16,
              "unknown_sectors": [d["sector"] for d in dump["sectors"] if not d["known"]],
              "saved": path,
              "note": ("tap the KILLER on the real reader 2+ times during the window. "
                       "ReadSniffData(tag=0) format validated vs the NFC-funs doc; "
                       "needs 2 auths on a sector for mfkey32v2; records read 0xFF "
                       "(empty) until the reader actually auths the phantom")})
    finally:
        r.close()


def cmd_clone(a):
    """Write a recovered Classic dump to a gen1a magic card. Reuses reader.clone()
    (Proxmark + `hf mf cload`), which self-checks for a Proxmark, a recovered dump
    for this UID, and a magic card, returning a clear message if any is missing.
    WRITES a card, so it refuses without --yes. Own cards only."""
    if not a.yes:
        _out({"ok": False, "error": "refused: clone WRITES a gen1a magic card. Clone only a card "
              "you own: crack the original first, put the magic card in the field, re-run with --yes."})
    r = nfc.Reader(port=a.port)
    try:
        card = r.read_tag()
        if not card:
            _out({"ok": False, "error": "no card in the field: present the magic card (or the "
                  "original, to source its UID) and retry"})
        ok, msg = r.clone(card)
        _out({"ok": bool(ok), "message": msg, "backend": r.backend, "uid": card.get("uid"),
              "note": "writes the recovered dump for this UID; needs a Proxmark + a gen1a magic card"})
    finally:
        r.close()


def cmd_proxmark(a):
    """Proxmark3/5 desk-crack bridge via the installed pm3 client.
      status  : is the client installed, and which Proxmarks are attached
      read    : `hf 14a info` -> UID / ATQA / SAK
      autopwn : `hf mf autopwn` -> recover keys, write data/<uid>-crack.json
    autopwn against a real card is the ONLY part that needs hardware to confirm;
    the parsers + merge are covered by `tests/test_proxmark.py`."""
    import proxmark
    import usbdev
    if a.op == "status":
        ports = []
        try:
            ports = usbdev.proxmark_ports()
        except Exception:  # noqa: BLE001
            pass
        _out({"ok": True, "client": proxmark.available(), "bin": proxmark.client_bin(),
              "version": proxmark.version(),
              "attached": [{"dev": d, "model": m} for d, m in ports]})
    port = a.port
    if not port:
        try:
            pm = usbdev.proxmark_ports()
            port = pm[0][0] if pm else None
        except Exception:  # noqa: BLE001
            port = None
    if not port:
        _out({"ok": False, "error": "no Proxmark attached (and no --port given)"})
    if a.op == "read":
        tag = proxmark.read_tag(port)
        _out({"ok": tag is not None, "port": port, "tag": tag})
    elif a.op == "autopwn":
        res = proxmark.autopwn(port, os.path.join(_HERE, "data"))
        if not res:
            _out({"ok": False, "port": port,
                  "error": "autopwn recovered nothing / no dump written"})
        import crack_hw
        uid_hex = (res.get("uid") or "").replace(" ", "")
        dump = crack_hw.merge_dump(uid_hex, res["sectors_total"], {}, res["keymap"],
                                   recovered_source="proxmark")
        path = None
        if uid_hex:
            path = os.path.join(_HERE, "data", "%s-crack.json" % uid_hex)
            try:
                with open(path, "w") as fh:
                    json.dump(dump, fh)
            except OSError:
                path = None
        _out({"ok": True, "port": port, "uid": res.get("uid"),
              "recovered": {"%d%s" % (s, kt): v for (s, kt), v in res["keymap"].items()},
              "sectors_known": dump["sectors_known"], "sectors_total": res["sectors_total"],
              "saved": path})
    elif a.op == "mfu":
        info = proxmark.mfu_info(port)
        if info:
            info.pop("raw", None)
        _out({"ok": info is not None, "port": port, "info": info})
    elif a.op == "iso15":
        tag = proxmark.read_15(port)
        if tag:
            tag.pop("raw", None)
        _out({"ok": tag is not None, "port": port, "tag": tag})
    elif a.op == "desfire":
        info = proxmark.mfdes_info(port)
        if info:
            info.pop("raw", None)
        _out({"ok": info is not None, "port": port, "info": info})
    else:
        _out({"ok": False, "error": "unknown proxmark op: %s" % a.op})


def main():
    p = argparse.ArgumentParser(prog="cp0-tags", description="headless NFC reader (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("read", help="dump a present tag's UID / type / blocks")
    rp.add_argument("--port", default=nfc.PORT, help="PN532Killer serial port (default /dev/ttyACM0)")
    sub.add_parser("selftest", help="headless assertions (fake reader)")
    cp = sub.add_parser("crack", help="MIFARE key recovery (crapto1 solvers)")
    cp.add_argument("op", choices=["status", "selftest", "mfkey64"])
    cp.add_argument("args", nargs="*", help="mfkey64: uid nt nr ar at (hex)")
    mp = sub.add_parser("mode", help="PN532Killer work mode (reader/sniffer/emulator)")
    mp.add_argument("mode", choices=["reader", "sniffer", "emulator", "status"])
    sp = sub.add_parser("sniff", help="guided sniff->mfkey64 crack (tap fob at the reader)")
    sp.add_argument("--seconds", type=int, default=12, help="capture window")
    sp.add_argument("--selftest", action="store_true", help="verify solve/merge path, no hardware")
    ep = sub.add_parser("emulate", help="guided emulate->mfkey32 crack (tap killer on the reader)")
    ep.add_argument("--seconds", type=int, default=12, help="capture window")
    ep.add_argument("--selftest", action="store_true", help="verify solve/merge path, no hardware")
    clp = sub.add_parser("clone", help="write a recovered dump to a gen1a magic card (--yes)")
    clp.add_argument("--port", default=nfc.PORT, help="reader serial port")
    clp.add_argument("--yes", action="store_true")
    pm = sub.add_parser("proxmark", help="Proxmark3/5 desk-crack via the pm3 client")
    pm.add_argument("op", choices=["status", "read", "autopwn", "mfu", "iso15", "desfire"])
    pm.add_argument("--port", default=None, help="Proxmark ttyACM (default: autodetect)")
    a = p.parse_args()
    try:
        {"read": cmd_read, "selftest": cmd_selftest, "crack": cmd_crack,
         "mode": cmd_mode, "sniff": cmd_sniff, "emulate": cmd_emulate,
         "clone": cmd_clone, "proxmark": cmd_proxmark}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
