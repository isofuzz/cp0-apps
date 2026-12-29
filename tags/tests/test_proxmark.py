#!/usr/bin/env python3
"""Offline tests for the Proxmark backend: USB classification (incl. that the
PN532Killer CH340 still classifies as the killer -- no regression), the pm3 output
parsers, and the shared crack.json merge. No hardware, no pm3 client needed.

    python3 tests/test_proxmark.py        # from apps/nfc

The ONE thing these cannot cover is a live `hf mf autopwn` against a real card; that
needs a Proxmark plugged in.
"""
import json
import os
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))

import usbdev      # noqa: E402
import proxmark    # noqa: E402
import crack_hw    # noqa: E402

_checks = []


def ck(name, cond):
    _checks.append((name, bool(cond)))
    return bool(cond)


# ---- usbdev.classify: the detection discriminator --------------------------
def test_classify():
    pm3 = {"manufacturer": "proxmark.org", "product": "proxmark3", "idVendor": "9ac4", "idProduct": "4b8f"}
    pm5 = {"manufacturer": "proxmark.org", "product": "proxmark5", "idVendor": "502d", "idProduct": "502d"}
    killer = {"manufacturer": "QinHeng Electronics", "product": "USB Serial", "idVendor": "1a86", "idProduct": "55d3"}
    # a Proxmark whose manufacturer string didn't read but VID/PID is a known pair
    pm_byid = {"manufacturer": "", "product": "", "idVendor": "2d2d", "idProduct": "504d"}
    plain = {"manufacturer": "Acme", "product": "Widget", "idVendor": "dead", "idProduct": "beef"}

    ck("pm3 -> (proxmark, pm3)", usbdev.classify(pm3) == ("proxmark", "pm3"))
    ck("pm5 -> (proxmark, pm5)", usbdev.classify(pm5) == ("proxmark", "pm5"))
    ck("CH340 killer -> (killer, None)  [NO regression]", usbdev.classify(killer) == ("killer", None))
    ck("proxmark by VID/PID fallback", usbdev.classify(pm_byid) == ("proxmark", "pm3"))
    ck("unknown serial -> (serial, None)", usbdev.classify(plain) == ("serial", None))
    # the killer must NEVER be mistaken for a proxmark
    ck("killer is not proxmark", usbdev.classify(killer)[0] != "proxmark")


# ---- usbdev sysfs walk + acm_devices on a fake /sys tree -------------------
def test_acm_devices():
    with tempfile.TemporaryDirectory() as tmp:
        devdir = os.path.join(tmp, "dev")
        ttyroot = os.path.join(tmp, "sys", "class", "tty")
        os.makedirs(devdir)
        specs = {
            "ttyACM0": {"idVendor": "9ac4", "idProduct": "4b8f",
                        "manufacturer": "proxmark.org", "product": "proxmark3", "serial": "iceman"},
            "ttyACM1": {"idVendor": "1a86", "idProduct": "55d3",
                        "manufacturer": "QinHeng Electronics", "product": "USB Serial", "serial": ""},
        }
        for name, attrs in specs.items():
            open(os.path.join(devdir, name), "w").close()          # fake /dev node
            d = os.path.join(ttyroot, name, "device")
            os.makedirs(d)
            for k, v in attrs.items():
                with open(os.path.join(d, k), "w") as f:
                    f.write(v + "\n")
        devs = usbdev.acm_devices(dev_glob=os.path.join(devdir, "ttyACM*"), tty_root=ttyroot)
        bykind = {d["dev"].split("/")[-1]: (d["kind"], d["model"]) for d in devs}
        ck("sysfs walk: ACM0 is proxmark/pm3", bykind.get("ttyACM0") == ("proxmark", "pm3"))
        ck("sysfs walk: ACM1 is killer", bykind.get("ttyACM1") == ("killer", None))
        pm = usbdev.proxmark_ports(dev_glob=os.path.join(devdir, "ttyACM*"), tty_root=ttyroot)
        ck("proxmark_ports finds exactly the proxmark", pm == [(os.path.join(devdir, "ttyACM0"), "pm3")])


# ---- proxmark.parse_14a_info ----------------------------------------------
def test_parse_14a_info():
    sample = (
        "[+]  UID: 04 A2 2B 1C\n"
        "[+] ATQA: 00 04\n"
        "[+]  SAK: 08 [2]\n"
        "[+] possible types:\n[+] MIFARE Classic 1K\n")
    info = proxmark.parse_14a_info(sample)
    ck("14a uid", info["uid"] == "04 A2 2B 1C")
    ck("14a atqa", info["atqa"] == 0x0004)
    ck("14a sak", info["sak"] == 0x08)


def test_parse_lf_search():
    em = ("[=] NOTE: some demods output possible binary\n"
          "[+] EM 410x ID 0F0368568B\n[+] EM410x ( RF/64 )\n"
          "[+] Valid EM410x ID found!\n")
    ck("lf em4100", proxmark.parse_lf_search(em) == {"fmt": "EM410x (125 kHz)", "id": "0F 03 68 56 8B"})
    hid = ("[+] [H10301  ] HID H10301 26-bit  FC: 118  CN: 1603  parity ( ok )\n"
           "[=] raw: 2006ec0c86\n[+] Valid HID Prox ID found!\n")
    ck("lf hid raw", proxmark.parse_lf_search(hid) == {"fmt": "HID Prox (125 kHz)", "id": "20 06 EC 0C 86"})
    ck("lf none", proxmark.parse_lf_search("[-] No known 125/134 kHz tags found!") is None)


# ---- proxmark.parse_dump_json + key_map_from_dump --------------------------
def test_dump_json():
    trailer = "FFFFFFFFFFFF" "FF078069" "A0A1A2A3A4A5"   # keyA=FF.., keyB=A0A1..
    blocks = {str(i): "00" * 16 for i in range(8)}
    blocks["0"] = "04A22B1CD1880400" + "46592558" + "49102302"   # 16 bytes manufacturer
    blocks["3"] = trailer
    blocks["7"] = trailer
    card = {"Card": {"UID": "04A22B1C", "ATQA": "0400", "SAK": "08"}, "blocks": blocks}
    with tempfile.NamedTemporaryFile("w", suffix="-dump.json", delete=False) as f:
        json.dump(card, f)
        path = f.name
    try:
        p = proxmark.parse_dump_json(path)
    finally:
        os.unlink(path)
    ck("dump uid", p["uid"] == "04 A2 2B 1C")
    ck("dump sak", p["sak"] == 0x08)
    ck("dump has 8 blocks", len(p["blocks"]) == 8)
    ck("dump block0 len 16", len(dict(p["blocks"])[0]) == 16)
    km = proxmark.key_map_from_dump(p["blocks"], sectors=2)
    ck("trailer keyA sec0", km.get((0, "A")) == "FFFFFFFFFFFF")
    ck("trailer keyB sec0", km.get((0, "B")) == "A0A1A2A3A4A5")
    ck("trailer keyA sec1", km.get((1, "A")) == "FFFFFFFFFFFF")


# ---- proxmark.key_map_from_keyfile (hf-mf-<uid>-key.bin layout) -------------
def test_keyfile():
    sectors = 2
    # layout: all KeyA (6B*sectors) then all KeyB (6B*sectors)
    keyA = bytes.fromhex("FFFFFFFFFFFF") + bytes.fromhex("A0A1A2A3A4A5")
    keyB = bytes.fromhex("B0B1B2B3B4B5") + bytes.fromhex("D3F7D3F7D3F7")
    with tempfile.NamedTemporaryFile("wb", suffix="-key.bin", delete=False) as f:
        f.write(keyA + keyB)
        path = f.name
    try:
        km = proxmark.key_map_from_keyfile(path, sectors)
    finally:
        os.unlink(path)
    ck("keyfile sec0 A", km.get((0, "A")) == "FFFFFFFFFFFF")
    ck("keyfile sec0 B", km.get((0, "B")) == "B0B1B2B3B4B5")
    ck("keyfile sec1 A", km.get((1, "A")) == "A0A1A2A3A4A5")
    ck("keyfile sec1 B", km.get((1, "B")) == "D3F7D3F7D3F7")


# ---- crack_hw.merge_dump with the 'proxmark' source ------------------------
def test_merge_source():
    pm_keys = {(0, "A"): "FFFFFFFFFFFF", (1, "A"): "A0A1A2A3A4A5", (1, "B"): "B0B1B2B3B4B5"}
    dump = crack_hw.merge_dump("04A22B1C", 16, {}, pm_keys, recovered_source="proxmark")
    ck("merge sectors_total", dump["sectors_total"] == 16)
    ck("merge sectors_known=2", dump["sectors_known"] == 2)
    ck("merge source labelled proxmark", dump["sectors"][0]["source"] == "proxmark")
    ck("merge unknown sector null source", dump["sectors"][2]["source"] is None)
    # default source still 'sniff' for the existing callers (no regression)
    d2 = crack_hw.merge_dump("04A22B1C", 16, {}, {(0, "A"): "FFFFFFFFFFFF"})
    ck("merge default source still sniff", d2["sectors"][0]["source"] == "sniff")


# ---- Stage 2/3 parsers: UL/NTAG, ISO15693, DESFire -------------------------
def test_mfu_parsers():
    info = (
        "[=]   TYPE: NTAG 215 504bytes (NT2H1511G0DU)\n"
        "[=]   Version..... 00 04 04 02 01 00 11 03\n"
        "[=]   Signature... 1A 2B 3C 4D 5E 6F 00 11 22 33 44 55 66 77 88 99\n"
        "[+] Password... FFFFFFFF  pack... 8080\n")
    i = proxmark.parse_mfu_info(info)
    ck("mfu type NTAG215", i["type"].startswith("NTAG 215"))
    ck("mfu version 8 bytes", i["version"] == "00 04 04 02 01 00 11 03")
    ck("mfu pwd/pack", i["pwd"] == "FFFFFFFF" and i["pack"] == "8080")
    ck("mfu signature 16B", len(i["signature"].split()) == 16)
    # GET_VERSION storage-byte mapping
    ck("ntag213 from version", proxmark.ntag_type_from_version("00 04 04 02 01 00 0F 03") == ("NTAG213", 45, 144))
    ck("ntag215 from bytes", proxmark.ntag_type_from_version(bytes.fromhex("0004040201001103")) == ("NTAG215", 135, 504))
    ck("ntag216 from version", proxmark.ntag_type_from_version("00 04 04 02 01 00 13 03") == ("NTAG216", 231, 888))
    ck("ulev1 48 from version", proxmark.ntag_type_from_version("0004030101000B03") == ("Ultralight EV1 (48B)", 20, 48))
    ck("unknown version -> None", proxmark.ntag_type_from_version("00 04 03 01 01 00 FF 03") is None)
    ck("pwdgen pairs", ("ABCDEF01", "1234") in proxmark.parse_pwdgen("algo pwd pack\nPhilips  ABCDEF01  1234\n"))


def test_iso15_desfire_parsers():
    iso = "[+]  UID: E0 04 01 50 12 34 56 78\n[+] TYPE: NXP ICODE SLIX\n[+] DSFID: 00\n[+] AFI: 00\n"
    j = proxmark.parse_15_info(iso)
    ck("15 uid 8B", j["uid"] == "E0 04 01 50 12 34 56 78")
    ck("15 type", "ICODE" in (j["type"] or ""))
    ck("15 dsfid/afi", j["dsfid"] == "00" and j["afi"] == "00")
    des = "UID: 04 11 22 33 44 55 66\nFree memory 7776 bytes\nAID: F51CD6\nAID: 000000\nMajor v1.0\n"
    d = proxmark.parse_mfdes_info(des)
    ck("mfdes uid 7B", d["uid"] == "04 11 22 33 44 55 66")
    ck("mfdes free mem", d["free_mem"] == 7776)
    ck("mfdes AIDs (skip 000000)", d["applications"] == ["F51CD6"])


def test_generic_dump_json():
    with tempfile.NamedTemporaryFile("w", suffix="-dump.json", delete=False) as f:
        json.dump({"Card": {"UID": "04A22B1C", "Version": "0004040201001103"},
                   "blocks": {"0": "04A22B1C", "1": "D1880400", "2": "46592558"}}, f)
        path = f.name
    try:
        g = proxmark.parse_generic_dump(path)
    finally:
        os.unlink(path)
    ck("generic dump uid", g["uid"] == "04 A2 2B 1C")
    ck("generic dump keeps 4B pages", len(g["blocks"]) == 3 and len(g["blocks"][0][1]) == 4)


# ---- dump() robustness: exhausted-holdout persistence ----------------------
def test_exhausted_persistence():
    with tempfile.TemporaryDirectory() as tmp:
        uid = "D4DBBC60"
        # first full pass: 1 sector recovered, sectors 7 & 11 proven key-less
        crack_hw.save_merged(tmp, uid, 16, {(0, "A"): "FFFFFFFFFFFF"}, recovered_source="dict")
        crack_hw.mark_exhausted(tmp, uid, 16, {7, 11})
        ck("exhausted loaded", crack_hw.load_exhausted(tmp, uid) == {7, 11})
        ck("known survives mark_exhausted", crack_hw.load_known(tmp, uid).get((0, "A")) == "FFFFFFFFFFFF")
        # a later sniff recovers sector 7 -> it must drop out of the exhausted set
        crack_hw.save_merged(tmp, uid, 16, {(7, "A"): "A0A1A2A3A4A5"}, recovered_source="sniff")
        ck("exhausted pruned when key found", crack_hw.load_exhausted(tmp, uid) == {11})
        ck("both keys known now", len(crack_hw.load_known(tmp, uid)) == 2)


def main():
    for t in (test_classify, test_acm_devices, test_parse_14a_info, test_parse_lf_search,
              test_dump_json, test_keyfile, test_merge_source,
              test_mfu_parsers, test_iso15_desfire_parsers,
              test_generic_dump_json, test_exhausted_persistence):
        t()
    passed = sum(1 for _n, ok in _checks if ok)
    for name, ok in _checks:
        print(("  ok   " if ok else "  FAIL ") + name)
    print("\n%d/%d checks passed" % (passed, len(_checks)))
    print(json.dumps({"ok": passed == len(_checks), "passed": passed, "total": len(_checks)}))
    sys.exit(0 if passed == len(_checks) else 1)


if __name__ == "__main__":
    main()
