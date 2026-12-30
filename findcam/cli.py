#!/usr/bin/env python3
"""findcam headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/findcam/findcam.py. Prints one JSON object per
run and exits non-zero on failure.

    cli.py state              # mode, sources (onboard/alfa = USB Wi-Fi adapter/lan/ble), tools,
                              # the stored ALPR list, the mine list
    cli.py scan [SECONDS] [--no-lan]
                              # one pass: onboard scan, SECONDS (75) of USB Wi-Fi
                              # capture if plugged in, BLE, LAN probe if joined
    cli.py fetch-alpr [--country US] [--from FILE] [--timeout 400]
                              # download every ALPR camera mapped in
                              # OpenStreetMap for a whole country (Overpass) to
                              # ~/.local/share/findcam/alpr.json. --from FILE
                              # compacts a saved Overpass answer (CSV or JSON)
                              # instead of downloading. Needs CP0_REAL=1.
    cli.py near [LAT LON] [N] # nearest known ALPRs to LAT LON (or to the GPS
                              # fix, waiting up to 20 s); reads the file only
    cli.py mine [list | add MAC [LABEL] | rm MAC]
                              # the "mine" (trust) list
    cli.py selftest           # assertions on matching, heuristics, verdicts,
                              # Flock signatures, mine, ALPR compaction, the
                              # FAKE gate and the screens; scans nothing

CP0_HEADLESS=1 is forced. Without CP0_REAL=1 the built-in sample room is used
and no tool, D-Bus call or network request runs. With it, `scan` uses the real
radios and, unless --no-lan, ARP-scans and port-probes the /24 the Zero is
joined to; `fetch-alpr` talks to the Overpass API (country name only).
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

os.environ["CP0_HEADLESS"] = "1"

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import findcam as S  # noqa: E402


def _dev(**kw):
    d = {"mac": "00:11:22:33:44:55", "kind": "sta", "ssid": "", "vendor": "",
         "channel": 6, "rssi": -60, "secure": None, "bssid": "", "ap_ssid": "", "ip": "",
         "ports": [], "sources": [], "random": False, "up": None, "probe": None, "ble": None}
    d.update(kw)
    return S.judge(d)


def _ble(name=None, mfg=None, uuids=None, addr="d3:5e:91:0a:22:7c", addr_type="random"):
    return _dev(mac=addr, kind="ble", random=addr_type == "random",
                ble={"name": name, "mfg": mfg or {}, "uuids": uuids or [],
                     "service_data": {}, "addr_type": addr_type})


def _probe(n=20, wild=20, ie=False):
    return {"n": n, "wild": wild, "ie": ie, "rssi": -70, "channel": 6, "ssids": []}


def _u16(v):
    return "0000%04x-0000-1000-8000-00805f9b34fb" % v


SAMPLE_OVERPASS_CSV = (
    "@lat\t@lon\toperator\tmanufacturer\tbrand\tdirection\tcamera:direction\n"
    "40.7434612\t-73.9881234\t\tFlock Safety\t\t331;164\t\n"
    "40.7371234\t-73.9828765\tExample PD\t\tFlock Safety\t\tNE\n"
    "40.7512\t-73.9941\t\tMotorola Solutions\t\t\t\n"
    "bad\trow\n"
    "40.7434612\t-73.9881234\t\tFlock Safety\t\t331;164\t\n")


def _up(steady=True, listened=30, bps=30000):
    return {"uploader": steady, "bps": bps, "listened": listened, "active": 1.0,
            "cv": 0.2, "recent_bps": bps, "jump": 0.0}


def _selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    # ---- vendor / SSID tables
    ck("vendor: Hikvision is a camera maker",
       S.vendor_class("Hangzhou Hikvision Digital Technology Co.,Ltd.") == ("cam", "Hikvision"))
    ck("vendor: Wyze is a camera maker", S.vendor_class("Wyze Labs Inc")[0] == "cam")
    ck("vendor: Espressif is weak only", S.vendor_class("Espressif Inc.") == ("iot", "Espressif"))
    ck("vendor: TP-Link / Apple / Google not flagged",
       S.vendor_class("TP-LINK TECHNOLOGIES CO.,LTD.")[0] is None
       and S.vendor_class("Apple, Inc.")[0] is None
       and S.vendor_class("Google, Inc.")[0] is None)
    ck("vendor: whole-word match ('Spring LLC' is not Ring)",
       S.vendor_class("Spring LLC")[0] is None and S.vendor_class("Ring LLC")[0] == "cam")
    ck("vendor_short trims the city", S.vendor_short("Shenzhen Bilian Electronic") == "Bilian")
    for name in ("IPC-8F2A61", "MV31418526", "HDWiFiCam-1234", "Smart_Camera_7",
                 "CAM_00A1", "YI_9F21", "Wansview_3", "V380_123", "XMEye-88",
                 "Tapo_Cam_7C21", "chuangmi-camera-ipc019", "IPCAM-01"):
        ck("ssid: %s is a camera setup name" % name, S.ssid_class(name)[0] == "cam")
    ck("ssid: ESP default is weak", S.ssid_class("ESP_6E019B")[0] == "iot")
    for name in ("HomeNet", "Airbnb-Guest", "CAMPUS-WIFI", "Camden Wifi", "MVP_House", ""):
        ck("ssid: %r not flagged" % name, S.ssid_class(name)[0] is None)

    # ---- OUI file parser (arp-scan format: tab, 6/7/9 hex digit blocks)
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write("# ieee-oui.txt\n4419B6\tHangzhou Hikvision Digital Technology Co.,Ltd.\n"
                "246F28\tEspressif Inc.\n70B3D5\tIEEE Registration Authority\n"
                "70B3D5123\tTiny Cam Maker Ltd\nA0 Space Separated Vendor\n")
        path = f.name
    try:
        db = S.OuiDB(path)
        got = db.lookup_many(["44:19:b6:8f:2a:61", "24:6F:28:00:00:01",
                              "70:b3:d5:12:3f:00", "70:b3:d5:99:00:00",
                              "3e:91:7a:4d:2c:0f", "08:34:56:00:00:00"])
        ck("oui: 6-digit prefix", got["44:19:b6:8f:2a:61"].startswith("Hangzhou Hikvision"))
        ck("oui: uppercase input normalised", got["24:6f:28:00:00:01"] == "Espressif Inc.")
        ck("oui: longest (MA-S 9-digit) block wins", got["70:b3:d5:12:3f:00"] == "Tiny Cam Maker Ltd")
        ck("oui: falls back to 6-digit block", got["70:b3:d5:99:00:00"] == "IEEE Registration Authority")
        ck("oui: private MAC has no vendor", got["3e:91:7a:4d:2c:0f"] == "")
        ck("oui: cached miss", "08:34:56:00:00:00" in db.cache)
    finally:
        os.unlink(path)

    # ---- uploader heuristic on synthetic traffic
    import random
    rng = random.Random(1)
    now = 1000.0
    listened = set(range(940, 1000))
    steady = {s: int(30000 * (1 + rng.uniform(-0.15, 0.15))) for s in listened}
    st = S.uploader_stats(steady, listened, now)
    ck("uploader: steady 30 kB/s stream flagged", st["uploader"] and st["cv"] < 0.2)
    bursty = {s: (0 if rng.random() < 0.7 else 150000) for s in listened}
    ck("uploader: bursty phone not flagged", not S.uploader_stats(bursty, listened, now)["uploader"])
    slow = {s: 3000 for s in listened}
    ck("uploader: steady but tiny (3 kB/s) not flagged",
       not S.uploader_stats(slow, listened, now)["uploader"])
    short = set(range(992, 1000))
    ck("uploader: too few heard seconds not flagged",
       not S.uploader_stats(steady, short, now)["uploader"])
    gappy = {s: (30000 if s % 3 else 0) for s in listened}
    ck("uploader: 1-in-3 silent seconds not flagged (activity < 80%)",
       not S.uploader_stats(gappy, listened, now)["uploader"])
    jump = {s: (800 if s < 995 else 60000) for s in listened}
    sj = S.uploader_stats(jump, listened, now)
    ck("uploader: motion jump detected", sj["jump"] >= S.JUMP_FACTOR and not sj["uploader"])

    # ---- listen log: only whole seconds on the station's channel count
    log = S.ListenLog()
    for i, t in enumerate(range(0, 60, 3)):
        log.add(float(t), S.HOP_CHANNELS[i % 3])
    on6 = log.full_seconds(6, 0, 60)
    ck("listen: hopping 1/6/11 gives ch6 a third of the time", len(on6) == 21 and 3 in on6 and 2 not in on6)
    hop_bins = {s: 30000 for s in on6}          # camera heard only while on ch6
    ck("uploader: steady cam under hopping still flagged",
       S.uploader_stats(hop_bins, on6, 60.5)["uploader"])
    ck("uploader: same cam judged over ALL seconds would look gappy",
       not S.uploader_stats(hop_bins, set(range(0, 60)), 60.5)["uploader"])
    log.add(60.0, 6)
    ck("listen: locked channel counts every second", len(log.full_seconds(6, 60, 80)) == 20)

    # ---- port verdicts
    ck("ports: RTSP 554 alone is ALERT", _dev(kind="host", ports=[554])["level"] == "ALERT")
    ck("ports: ONVIF 8899 alone is ALERT", _dev(kind="host", ports=[8899])["level"] == "ALERT")
    ck("ports: Dahua 37777 alone is SUSPECT", _dev(kind="host", ports=[37777])["level"] == "SUSPECT")
    ck("ports: Tuya 6668 alone is CLEAR (weak)", _dev(kind="host", ports=[6668])["level"] == "CLEAR")
    ck("ports: 8000 on a Hikvision host is ALERT",
       _dev(kind="host", ports=[8000], vendor="Hikvision")["level"] == "ALERT")
    ck("ports: 8000 on an unknown host is CLEAR", _dev(kind="host", ports=[8000])["level"] == "CLEAR")
    ck("ports: none -> CLEAR, no tag", _dev(kind="host")["level"] == "CLEAR" and _dev()["tag"] == "")

    # ---- combined levels
    ck("level: camera-maker AP alone is SUSPECT",
       _dev(kind="ap", vendor="Hangzhou Hikvision", ssid="Home")["level"] == "SUSPECT")
    ck("level: camera-maker AP + setup SSID is ALERT",
       _dev(kind="ap", vendor="Hangzhou Hikvision", ssid="IPC-8F2A61")["level"] == "ALERT")
    ck("level: Espressif + ESP SSID stays CLEAR (weak caps at 1)",
       _dev(kind="ap", vendor="Espressif Inc.", ssid="ESP_1A2B3C")["level"] == "CLEAR")
    ck("level: steady uploader, unknown maker is SUSPECT", _dev(up=_up())["level"] == "SUSPECT")
    ck("level: steady uploader + camera maker is ALERT",
       _dev(up=_up(), vendor="Wyze Labs Inc")["level"] == "ALERT")
    ck("level: steady uploader + Espressif is ALERT",
       _dev(up=_up(), vendor="Espressif Inc.")["level"] == "ALERT")
    ck("level: steady uploader on a private MAC is CLEAR (phone)",
       _dev(up=_up(), random=True, mac="3e:91:7a:4d:2c:0f")["level"] == "CLEAR")
    ck("level: reason text names the vendor",
       "Wyze" in _dev(up=_up(), vendor="Wyze Labs Inc")["why"])

    # ---- parsers
    rec = S.parse_tshark_line("1734700000.5\t2c:aa:8e:4b:19:07\t2c:aa:8e:4b:19:07\t"
                              "50:c7:bf:a1:b2:c3\tTrue\tFalse\t1460\t-48\t2437\n")
    ck("tshark: ToDS data frame is an upload",
       rec and rec["up"] and rec["nbytes"] == 1460 and rec["channel"] == 6 and rec["rssi"] == -48)
    rec = S.parse_tshark_line("1734700000.5\t2c:aa:8e:4b:19:07\t2c:aa:8e:4b:19:07\t"
                              "50:c7:bf:a1:b2:c3\t1\t0\t1460\t-48,-50\t2437\n")
    ck("tshark: 1/0 booleans and multi-antenna rssi", rec and rec["up"] and rec["rssi"] == -48)
    rec = S.parse_tshark_line("1734700000.5\t50:c7:bf:a1:b2:c3\t50:c7:bf:a1:b2:c3\t"
                              "50:c7:bf:a1:b2:c3\tFalse\tFalse\t220\t-40\t2437\n")
    ck("tshark: AP beacon is not an upload but carries rssi",
       rec and not rec["up"] and rec["ta"] == "50:c7:bf:a1:b2:c3")
    lan = S.sample_lan()
    ck("arp-scan + nmap: 5 hosts, cam has 554+8899",
       len(lan) == 5 and lan["a0:9f:10:9e:c3:5d"]["ports"] == [554, 8899])
    ck("route: gateway + dev", S.parse_default_route(
        "default via 192.168.8.1 dev wlan0 proto dhcp metric 600") == ("192.168.8.1", "wlan0"))
    ck("addr: ip + prefix", S.parse_ip_addr(
        "3: wlan0    inet 10.4.7.22/16 brd 10.4.255.255 scope global") == ("10.4.7.22", 16))
    ck("net: a /16 hotel is cut to our /24", S.scan_net("10.4.7.22", 16) == "10.4.7.0/24")
    ck("net: a narrower /26 is kept", S.scan_net("10.4.7.70", 26) == "10.4.7.64/26")

    # ---- merge + overall level
    devs = S.merge({}, {"a0:9f:10:9e:c3:5d": {"bssid": S.AIRBNB, "channel": 6, "rssi": -61,
                                               "up": _up()}},
                   lan, {}, own=["a4:83:e7:90:12:34"])
    cam = [d for d in devs if d["mac"] == "a0:9f:10:9e:c3:5d"]
    ck("merge: LAN host + air station with one MAC are one device",
       len(cam) == 1 and cam[0]["sources"] == ["alfa", "lan"] and cam[0]["ip"] == "192.168.8.23")
    ck("merge: own MAC excluded", not any(d["mac"] == "a4:83:e7:90:12:34" for d in devs))
    lvl, ordered = S.analyze(devs)
    ck("analyze: overall ALERT, worst first", lvl == "ALERT" and ordered[0]["level"] == "ALERT")
    ck("analyze: empty is CLEAR", S.analyze([])[0] == "CLEAR")
    ck("trend: rising signal is warmer", S.trend_of([-80] * 6 + [-60] * 4)[3] == "warmer")
    ck("trend: falling signal is colder", S.trend_of([-50] * 6 + [-70] * 4)[3] == "colder")
    ck("beep: pitch rises with signal", S.beep_freq(-40) > S.beep_freq(-80))

    # ---- Flock Safety: Wi-Fi
    ck("flock: Flock-XXXXXX hotspot matching its MAC is ALERT",
       _dev(kind="ap", mac="3c:91:80:5a:1c:07", ssid="Flock-5A1C07")["level"] == "ALERT"
       and "matches its MAC" in _dev(kind="ap", mac="3c:91:80:5a:1c:07", ssid="Flock-5A1C07")["why"])
    ck("flock: Flock-XXXXXX on another MAC is still ALERT",
       _dev(kind="ap", ssid="Flock-7F68FF")["level"] == "ALERT")
    ck("flock: SSID exactly 'Flock' is SUSPECT", _dev(kind="ap", ssid="Flock")["level"] == "SUSPECT")
    for name in ("Flockhart Family", "FlockSafetyGuest", "flock-guest", "Flock-12345G"):
        ck("flock: ssid %r not flagged" % name, _dev(kind="ap", ssid=name)["level"] == "CLEAR")
    d = _dev(kind="ap", ssid="Home", mac="b4:1e:52:00:12:34")
    ck("flock: Flock Safety OUI b4:1e:52 is ALERT, tag flock, flock flag",
       d["level"] == "ALERT" and d["tag"] == "flock" and d["flock"])
    ck("gunshot: ShotSpotter OUI d4:11:d6 is ALERT, tag gunshot",
       _dev(mac="d4:11:d6:00:00:01")["tag"] == "gunshot"
       and _dev(mac="d4:11:d6:00:00:01")["level"] == "ALERT")
    d = _dev(mac="70:c9:4e:11:22:33")
    ck("flock: module OUI alone is CLEAR, tag flock?", d["level"] == "CLEAR" and d["tag"] == "flock?"
       and not d["flock"])
    ck("flock: module OUI + wildcard probes is SUSPECT",
       _dev(mac="70:c9:4e:11:22:33", probe=_probe())["level"] == "SUSPECT")
    d = _dev(mac="70:c9:4e:11:22:33", probe=_probe(ie=True))
    ck("flock: module OUI + wildcard + IE fingerprint is ALERT", d["level"] == "ALERT"
       and d["tag"] == "flock")
    ck("flock: module OUI + directed probes only stays CLEAR",
       _dev(mac="70:c9:4e:11:22:33", probe=_probe(wild=0))["level"] == "CLEAR")
    ck("flock: locally administered 82:6b:f2 is not skipped as 'private'",
       _dev(mac="82:6b:f2:14:07:3a", random=True, probe=_probe())["level"] == "SUSPECT")
    ck("flock: IE fingerprint from a non-Flock address is weak only",
       _dev(mac="00:11:22:33:44:55", probe=_probe(ie=True))["level"] == "CLEAR")
    ck("flock: Qualcomm 00:03:7f default MAC is a module OUI",
       _dev(mac="00:03:7f:50:00:01", probe=_probe())["level"] == "SUSPECT")
    ck("flock: IE core match", S.probe_ie_match([0, 1, 50, 127, 221, 45, 191, 221],
                                                ["50:6f:9a", "00:50:f2"], [0x16, 8]))
    ck("flock: IE core needs both vendor IEs", not S.probe_ie_match(
        [0, 1, 45, 191, 221], ["50:6f:9a"], [0x16]))
    # ---- Flock Safety: BLE
    ck("ble: Penguin-########## is ALERT", _ble("Penguin-4021337705")["level"] == "ALERT")
    ck("ble: FS Ext Battery is ALERT", _ble("FS Ext Battery")["level"] == "ALERT")
    ck("ble: Penguin with 9 digits is not the battery name",
       _ble("Penguin-402133770")["level"] == "CLEAR")
    ck("ble: bare 10-digit name is SUSPECT", _ble("4021337705")["level"] == "SUSPECT")
    ck("ble: XUNTONG 0x09C8 alone is SUSPECT", _ble(mfg={0x09C8: b"x"})["level"] == "SUSPECT")
    ck("ble: 10-digit name + 0x09C8 is ALERT",
       _ble("4021337705", mfg={0x09C8: b"x"})["level"] == "ALERT")
    ck("ble: Flock accessory service is ALERT", _ble(uuids=[S.FLOCK_GATT])["level"] == "ALERT")
    ck("ble: one Raven service is SUSPECT", _ble(uuids=[_u16(0x3100)])["level"] == "SUSPECT")
    d = _ble(uuids=[_u16(0x3100), _u16(0x3400)])
    ck("ble: two Raven services are ALERT and named", d["level"] == "ALERT" and "GPS" in d["why"])
    ck("ble: 0x3600 is outside the Raven range", _ble(uuids=[_u16(0x3600)])["level"] == "CLEAR")
    ck("ble: DfuTarg alone is weak", _ble("DfuTarg")["level"] == "CLEAR"
       and _ble("DfuTarg")["tag"] == "flock?")
    ck("ble: name with Pigvision is SUSPECT", _ble("Pigvision-2")["level"] == "SUSPECT")
    ck("ble: Apple adverts are nothing", not _ble(mfg={0x004C: b"x"})["evidence"])
    ck("ble: random address never matches an OUI (c0:35:32 collision)",
       not _ble(addr="c0:35:32:aa:bb:cc")["evidence"])
    ck("uuid16 parses long and short forms", S.uuid16(_u16(0x3101)) == 0x3101
       and S.uuid16("0x3200") == 0x3200 and S.uuid16(S.FLOCK_GATT) is None)
    devs = S.merge({}, {}, {}, ble={"d3:5e:91:0a:22:7c": {"name": "Penguin-4021337705",
                                                          "addr_type": "random", "rssi": -70},
                                    "5a:21:7f:0c:99:e1": {"name": None, "addr_type": "random",
                                                          "mfg": {0x004C: b"x"}, "rssi": -50}})
    ck("merge: BLE battery kept, plain phone dropped",
       [d["name"] for d in devs] == ["Penguin-4021337705"])
    devs = S.merge({}, {}, {}, probes={"3e:91:7a:4d:2c:0f": _probe(),
                                       "70:c9:4e:11:22:33": _probe(),
                                       "82:6b:f2:14:07:3a": _probe()})
    ck("merge: private-MAC probers dropped, Flock-module probers kept (82:6b:f2 too)",
       sorted(d["mac"] for d in devs) == ["70:c9:4e:11:22:33", "82:6b:f2:14:07:3a"])
    # ---- probe-request parsing (tshark fields)
    line = "\t".join(["1734700000.5", "70:c9:4e:11:22:33", "70:c9:4e:11:22:33",
                      "ff:ff:ff:ff:ff:ff", "0", "0", "120", "-71", "2437", "0x0004",
                      "0,1,50,3,127,221,45,191,221", "50:6f:9a,00:50:f2", "22", "8", ""])
    rec = S.parse_tshark_line(line + "\n")
    ck("tshark: probe request parsed, wildcard, not an upload",
       rec and rec["probe"] and rec["wild"] and not rec["up"] and rec["channel"] == 6)
    ck("tshark: probe IEs carry the Flock core",
       rec and S.probe_ie_match(rec["tags"], rec["ouis"], rec["types"]))
    line2 = line[:line.rfind("\t")] + "\t486f6d654e6574"
    rec2 = S.parse_tshark_line(line2.replace("\t0,1,50", "\t0,1,50"))
    ck("tshark: hex SSID decoded, directed probe is not wildcard",
       rec2 and rec2["ssid"] == "HomeNet" and not rec2["wild"])
    ck("tshark: decimal OUI values understood", S._oui_str("5271450") == "50:6f:9a"
       and S._oui_str("0x0050f2") == "00:50:f2")
    ck("ssid: 'cafe' stays text", S.decode_ssid("cafe") == "cafe")
    ck("tshark: capture includes probe requests in one process",
       "probe-req" in " ".join(S.tshark_argv("wlan1")) and
       "wlan.fc.type_subtype==4" in " ".join(S.tshark_argv("wlan1", bpf=False)))
    tb = S.StationTable()
    for i in range(10):
        tb.add(S.probe_rec(100.0 + i * 0.125, "70:c9:4e:11:22:33", 6, True, True, "", -70))
    ps = tb.probe_snapshot(102.0)
    ck("table: probes counted with fingerprint and rate",
       ps["70:c9:4e:11:22:33"]["n"] == 10 and ps["70:c9:4e:11:22:33"]["ie"]
       and not tb.sta)

    # ---- ESP32
    d = _dev(kind="ap", vendor="Espressif Inc.", ssid="Kitchen")
    ck("esp32: bare Espressif device is CLEAR but tagged esp32",
       d["level"] == "CLEAR" and d["tag"] == "esp32" and d["score"] == 1)
    ck("esp32: Espressif + steady uploader is ALERT",
       _dev(up=_up(), vendor="Espressif Inc.")["level"] == "ALERT")
    for name in ("ESP32-CAM", "esp32cam", "ESP32_CAM_7F", "ESP-CAM"):
        ck("esp32: Espressif AP named %s is ALERT" % name,
           _dev(kind="ap", vendor="Espressif Inc.", ssid=name)["level"] == "ALERT")
    ck("esp32: unknown maker + ESP32-CAM name is SUSPECT",
       _dev(kind="ap", ssid="ESP32-CAM")["level"] == "SUSPECT")
    ck("esp32: Espressif + Flock module OUI (a4:cf:12) stays CLEAR, tag esp32",
       _dev(mac="a4:cf:12:6e:01:9a", vendor="Espressif Inc.")["tag"] == "esp32"
       and _dev(mac="a4:cf:12:6e:01:9a", vendor="Espressif Inc.")["level"] == "CLEAR")

    # ---- mine (trust list), in a temp dir
    tmpd = tempfile.mkdtemp(prefix="findcam-test-")
    try:
        mp = os.path.join(tmpd, "mine.json")
        m = S.Mine(mp)
        ck("mine: mark saves", m.mark("10:DA:43:5C:01:AA", "NTGR_VMB_1580305410")
           and os.path.exists(mp))
        m2 = S.Mine(mp)
        ck("mine: reload keeps the label (MAC normalised)",
           m2.labels() == {"10:da:43:5c:01:aa": "NTGR_VMB_1580305410"})
        arlo = {"10:da:43:5c:01:aa": {"ssid": "NTGR_VMB_1580305410", "channel": 11,
                                      "signal": -60, "secure": True},
                "44:19:b6:8f:2a:61": {"ssid": "IPC-8F2A61", "channel": 1, "signal": -70,
                                      "secure": False}}
        lvl, devs = S.analyze(S.merge(arlo, {}, {}, {"44:19:b6:8f:2a:61": "Hikvision"},
                                      mine=m2.labels()))
        a = next(d for d in devs if d["mac"] == "10:da:43:5c:01:aa")
        ck("mine: device drops to CLEAR with tag mine, evidence kept",
           a["level"] == "CLEAR" and a["tag"] == "mine" and a["score"] >= 2
           and a["evidence"][0]["tag"] == "mine")
        ck("mine: sorts to the bottom", devs[-1]["mac"] == "10:da:43:5c:01:aa")
        lvl2, _ = S.analyze(S.merge({k: v for k, v in arlo.items() if k.startswith("10:")},
                                    {}, {}, mine=m2.labels()))
        ck("mine: a room with only my camera is CLEAR", lvl2 == "CLEAR" and lvl == "ALERT")
        ck("mine: unmark", m2.unmark("10:da:43:5c:01:aa") and S.Mine(mp).labels() == {})
        before = sorted(os.listdir(tmpd))
        mem = S.Mine(None)
        ck("mine: path None never writes", mem.mark("aa:bb:cc:dd:ee:ff")
           and sorted(os.listdir(tmpd)) == before and mem.has("AA:BB:CC:DD:EE:FF"))

        # ---- known ALPRs (OSM): query, compaction, lookup
        q = S.overpass_query("us")
        ck("alpr: query covers a whole country (ISO area), no bbox/around",
           'area["ISO3166-1"="US"][admin_level=2]' in q and "around" not in q
           and '["surveillance:type"="ALPR"]' in q and "out:csv" in q)
        bad = False
        try:
            S.overpass_query('US"];node(1);out;')
        except ValueError:
            bad = True
        ck("alpr: country code validated", bad)
        ck("alpr: direction parsing", S.parse_direction("331;164") == 331
           and S.parse_direction("NE") == 45 and S.parse_direction("") == -1
           and S.parse_direction("350-10") == 0 and S.parse_direction("x") == -1)
        rows = list(S._alpr_rows_csv(io.StringIO(SAMPLE_OVERPASS_CSV)))
        data = S.compact_alpr(rows, "US", "2026-12-20")
        ck("alpr: CSV compacts, bad row skipped, duplicate merged", data["n"] == 3)
        ck("alpr: coordinates rounded to 5 decimals",
           sum(data["dlat"][:1]) == 4073712 and 4074346 in
           [sum(data["dlat"][:i + 1]) for i in range(3)])
        ck("alpr: brand falls back for manufacturer",
           "Flock Safety" in data["names"] and "Example PD" in data["names"])
        path, size = S.write_alpr(data, os.path.join(tmpd, "alpr.json"))
        db = S.AlprDB.load(path)
        ck("alpr: file round trip", db and db.n == 3 and db.fetched == "2026-12-20"
           and size < 1000)
        near = db.near(40.74128, -73.98902, limit=5)
        ck("alpr: nearest first", [round(x["dist"]) for x in near] ==
           sorted(round(x["dist"]) for x in near) and len(near) == 3)
        ck("alpr: bearing of a camera to the north-ish is N",
           S.cardinal(near[0]["bearing"]) in ("N", "NE") and near[0]["dir"] == 331)
        ck("alpr: radius limits results", db.near(40.74128, -73.98902, radius_m=200) == [])
        ck("alpr: haversine ~111 km per degree of latitude",
           abs(S.haversine_m(40, -74, 41, -74) - 111195) < 200)
        ck("alpr: bearing east is 90", abs(S.bearing_deg(0, 0, 0, 1) - 90) < 0.01)
        js = os.path.join(tmpd, "ov.json")
        with open(js, "w") as f:
            json.dump({"elements": [{"type": "node", "lat": 33.1, "lon": -84.2,
                                     "tags": {"manufacturer": "Flock Safety",
                                              "direction": "90"}}]}, f)
        ck("alpr: Overpass JSON accepted too", S.alpr_from_file(js)["n"] == 1)
        ck("alpr: sample list renders around the sample fix",
           S.AlprDB(S.sample_alpr()).near(S.SAMPLE_FIX["lat"], S.SAMPLE_FIX["lon"])[0]["dist"] < 300)
        bad = S.sample_alpr()
        bad["lon"] = bad["lon"][:-2]                     # truncated / damaged file
        badp = os.path.join(tmpd, "bad-db.json")
        with open(badp, "w") as f:
            json.dump(bad, f)
        ck("alpr: inconsistent array lengths rejected at load", S.AlprDB.load(badp) is None)
        bad2 = S.sample_alpr()
        bad2["op"][0] = 999
        with open(badp, "w") as f:
            json.dump(bad2, f)
        ck("alpr: out-of-range name index rejected", S.AlprDB.load(badp) is None)
        with open(badp, "w") as f:
            json.dump([1, 2], f)
        ck("alpr: non-object db rejected", S.AlprDB.load(badp) is None)
        refused = False
        try:
            S.fetch_alpr("US", path=os.path.join(tmpd, "x.json"))
        except RuntimeError as e:
            refused = "sample mode" in str(e)
        ck("alpr: fetch refuses in sample mode", refused)
        ck("units: imperial default", S.fmt_dist(150) == "490 ft" and S.fmt_dist(4828) == "3.0 mi")
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)

    # ---- FAKE gate: a whole sample session never shells out
    calls = []
    import socket
    import urllib.request
    saved = (subprocess.run, subprocess.Popen, subprocess.check_output, subprocess.call,
             os.system, os.popen, urllib.request.urlopen, socket.create_connection,
             S.blescan.Scanner.start)

    def trap(*a, **k):
        calls.append(a[0] if a else k)
        raise RuntimeError("FAKE gate broken: tried to run %r" % (a[:1],))

    subprocess.run = subprocess.Popen = subprocess.check_output = subprocess.call = trap
    os.system = os.popen = urllib.request.urlopen = socket.create_connection = trap
    S.blescan.Scanner.start = trap
    st = None
    try:
        ck("fake: mode is sample", S.mode() == "sample")
        src = S.sources()
        ck("fake: all sources present", src["onboard"] and src["alfa"] and src["lan"]
           and src["ble"])
        g = S.GpsFeed()
        g.start()
        ck("fake: GPS gives the sample fix", (g.fix() or {}).get("src") == "sample")
        g.stop()
        ck("fake: Mine stays in memory", S.Mine().path is None)
        sess = S.Session(src, mine=S.Mine(None))
        sess.start()
        sess.scan_lan()
        import time
        t_end = time.time() + 6
        while time.time() < t_end and not (sess.scans and sess.lan_state.endswith("hosts")):
            time.sleep(0.1)
        time.sleep(0.6)
        st = sess.status()
        ap = next((d for d in st["devices"] if d["kind"] == "ap" and d["level"] == "ALERT"), None)
        if ap:
            sess.locate(ap)
            time.sleep(1.2)
            rd = sess.reading(ap["mac"])
            ck("fake: locate gives a reading", rd["rssi"] is not None)
            sess.unfocus()
        arlo = next((d for d in st["devices"] if d["mac"] == "10:da:43:5c:01:aa"), None)
        if arlo:
            sess.mark_mine(arlo)
            st_m = sess.status()
            a2 = next(d for d in st_m["devices"] if d["mac"] == "10:da:43:5c:01:aa")
            ck("fake: marking the Arlo base mine -> CLEAR, last",
               a2["level"] == "CLEAR" and a2["tag"] == "mine"
               and st_m["devices"][-1]["mac"] == a2["mac"] and st_m["mine"] == 1)
            sess.unmark_mine(arlo)
        else:
            ck("fake: Arlo base in sample", False)
        raw = sess.raw_text()
        ck("fake: raw shows ble + probes", "# ble" in raw and "# probe requests" in raw)
        sess.stop()
    except Exception as e:  # noqa: BLE001
        ck("fake: session ran (%s)" % e, False)
    finally:
        (subprocess.run, subprocess.Popen, subprocess.check_output, subprocess.call,
         os.system, os.popen, urllib.request.urlopen, socket.create_connection,
         S.blescan.Scanner.start) = saved
    ck("fake: never shelled out (%d calls)" % len(calls), not calls)
    if st:
        by = {d["mac"]: d for d in st["devices"]}
        ck("sample: overall ALERT", st["level"] == "ALERT")
        ck("sample: Hikvision IPC- AP is ALERT", by["44:19:b6:8f:2a:61"]["level"] == "ALERT")
        ck("sample: V380 MV AP is SUSPECT", by["0c:8c:24:31:41:85"]["level"] == "SUSPECT")
        ck("sample: Wyze streaming cam is ALERT (maker + upload)",
           by["2c:aa:8e:4b:19:07"]["level"] == "ALERT"
           and any(e["tag"] == "uploads" for e in by["2c:aa:8e:4b:19:07"]["evidence"]))
        ck("sample: cheap cam is ALERT via RTSP", by["a0:9f:10:9e:c3:5d"]["tag"] == "rtsp")
        ck("sample: phone (private MAC) is CLEAR", by["3e:91:7a:4d:2c:0f"]["level"] == "CLEAR")
        ck("sample: rental router is CLEAR", by[S.AIRBNB]["level"] == "CLEAR")
        ck("sample: smart plug is CLEAR", by["a4:cf:12:6e:01:9a"]["level"] == "CLEAR")
        ck("sample: own MAC never listed", not any(m in by for m in S.SAMPLE_SOURCES["own"]))
        ck("sample: Flock hotspot ALERT", by["3c:91:80:5a:1c:07"]["tag"] == "flock"
           and by["3c:91:80:5a:1c:07"]["level"] == "ALERT")
        ck("sample: Flock probing pole cam ALERT",
           by.get("14:5a:fc:62:0e:31", {}).get("level") == "ALERT")
        ck("sample: Penguin battery ALERT", by["d3:5e:91:0a:22:7c"]["level"] == "ALERT")
        ck("sample: Raven sensor ALERT", by["e6:12:a0:4b:9c:11"]["level"] == "ALERT")
        ck("sample: phone BLE not listed", "5a:21:7f:0c:99:e1" not in by)
        ck("sample: ESP32-CAM ALERT", by["24:6f:28:3b:9e:41"]["level"] == "ALERT")
        ck("sample: ESP32 BLE board CLEAR esp32", by["24:6f:28:3b:9e:43"]["tag"] == "esp32")
        ck("sample: Liteon laptop CLEAR flock?", by["e8:d0:fc:11:22:33"]["tag"] == "flock?"
           and by["e8:d0:fc:11:22:33"]["level"] == "CLEAR")
        ck("sample: flock count", st["flock"] == 4)

    # ---- sample renders (needs PIL; skipped on a bare computer)
    try:
        import cp0  # noqa: F401
        import main as M
    except Exception as e:  # noqa: BLE001
        checks.append({"check": "render: skipped (%s)" % type(e).__name__, "ok": True,
                       "skipped": True})
    else:
        if st:
            _renders(ck, M, st)
    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks),
            "checks": checks}


def _renders(ck, M, st):
    import atexit
    import cp0
    app = cp0.App("findcam-selftest")
    atexit.unregister(app._close)
    flagged = [d for d in st["devices"] if d["score"] >= 1]
    sta = next(d for d in st["devices"] if d["mac"] == "2c:aa:8e:4b:19:07")
    reading = {"rssi": -52.0, "fast": -52.0, "delta": 4.0, "trend": "warmer",
               "hist": [-70, -66, -61, -58, -55, -52], "src": "alfa", "age": 0.4}
    db = S.AlprDB(S.sample_alpr())
    fix = dict(S.SAMPLE_FIX)
    mine_dev = dict(flagged[-1])
    mine_dev["mine"] = "my camera"
    S.judge(mine_dev)
    screens = [
        ("idle", lambda: M.draw_idle(app, S.SAMPLE_SOURCES)),
        ("watch", lambda: M.draw_watch(app, st, 0, False, False)),
        ("watch all", lambda: M.draw_watch(app, st, 3, True, True)),
        ("detail mine", lambda: M.draw_detail(app, mine_dev, st)),
        ("near", lambda: M.draw_near(app, db, fix, 0, "sample")),
        ("near moving", lambda: M.draw_near(app, db, dict(fix, track=90.0, speed=12.0), 2, "gpsd")),
        ("near no fix", lambda: M.draw_near(app, db, None, 0, "gpsd")),
        ("near no list", lambda: M.draw_near(app, None, fix, 0, "gpsd")),
        ("near downloading", lambda: M.draw_near(app, None, None, 0, "gpsd",
                                                 busy="downloading 2.1 MB")),
    ] + [("hand %s" % h[0], (lambda i=i: M.draw_hand(app, i, {0, i}))) for i, h in enumerate(
        S.HAND_STEPS)] + [("detail %s" % d["name"], (lambda d=d: M.draw_detail(app, d, st))) for d in flagged] + [
        ("locate", lambda: M.draw_locate(app, sta, reading, False)),
        ("locate waiting", lambda: M.draw_locate(app, flagged[0],
                                                 dict(reading, rssi=None, hist=[]), True)),
    ]
    ck("hand: every step's text fits in 4 lines",
       all(len(app.wrap(h[2], cp0.W - 16, 13)) <= 4 for h in S.HAND_STEPS))
    for name, fn in screens:
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                fn()
            warns = app._lint()
            ck("render: %s%s" % (name, (" -- " + warns[0]) if warns else ""), not warns)
        except Exception as e:  # noqa: BLE001
            ck("render: %s (%s: %s)" % (name, type(e).__name__, e), False)


def _mine_path():
    """The real list, also from the CLI in sample mode (it's a local file,
    not a radio or the network)."""
    return os.path.join(S.data_dir(), "mine.json")


def _opt(args, name, default):
    if name in args:
        i = args.index(name)
        if i + 1 < len(args):
            return args[i + 1]
    return default


def _near(rest):
    """Nearest known ALPRs to LAT LON, or to the GPS fix (up to 20 s)."""
    nums = []
    for a in rest:
        try:
            nums.append(float(a))
        except ValueError:
            pass
    db = S.AlprDB(S.sample_alpr()) if S._fake() else S.AlprDB.load()
    if not db:
        return {"ok": False, "error": "no %s: run cli.py fetch-alpr first" % S.alpr_path()}
    if len(nums) >= 2:
        fix = {"lat": nums[0], "lon": nums[1], "src": "args"}
    else:
        g = S.GpsFeed()
        g.start()
        try:
            t_end = time.time() + 20
            fix = g.fix()
            while fix is None and time.time() < t_end:
                time.sleep(0.5)
                fix = g.fix()
        finally:
            g.stop()
        if not fix:
            return {"ok": False, "error": "no GPS fix (%s %s)" % (g.source, g.error)}
    n = int(nums[2]) if len(nums) >= 3 else 10
    cams = db.near(fix["lat"], fix["lon"], limit=n)
    return {"ok": True, "mode": S.mode(), "fix_src": fix.get("src"), "list": db.country,
            "fetched": db.fetched, "total": db.n,
            "near": [{"dist": S.fmt_dist(c["dist"]), "m": round(c["dist"]),
                      "toward": S.cardinal(c["bearing"]), "bearing": round(c["bearing"]),
                      "maker": c["maker"], "operator": c["operator"],
                      "faces": c["dir"] if c["dir"] >= 0 else None,
                      "lat": c["lat"], "lon": c["lon"]} for c in cams]}


def main():
    args = sys.argv[1:]
    cmd = args[0] if args else ""
    try:
        if cmd == "state":
            src = S.sources()
            db = S.AlprDB.load()
            d = {"ok": True, "mode": S.mode(), "onboard": src["onboard"], "alfa": src["alfa"],
                 "lan": src["lan"], "ble": src.get("ble"), "tools": src["tools"],
                 "oui_db": os.path.exists(S.OUI_PATH), "data_dir": S.data_dir(),
                 "alpr": ({"n": db.n, "country": db.country, "fetched": db.fetched,
                           "bytes": os.path.getsize(S.alpr_path())} if db else None),
                 "mine": S.Mine(_mine_path()).labels(),
                 "thresholds": {"min_bps": S.UP_MIN_BPS, "min_listen_s": S.UP_MIN_LISTEN,
                                "min_active": S.UP_MIN_ACTIVE, "max_cv": S.UP_MAX_CV,
                                "window_s": S.UP_WINDOW}}
        elif cmd == "scan":
            secs = next((int(a) for a in args[1:] if a.isdigit()), 75)
            st = S.one_pass(secs, lan="--no-lan" not in args)
            d = {"ok": True, "mode": st["mode"], "level": st["level"], "counts": st["counts"],
                 "air": st["air"], "alfa": st["alfa"], "lan": st["lan"], "ble": st["ble"],
                 "flock": st["flock"],
                 "flagged": [{k: x.get(k) for k in ("mac", "kind", "name", "vendor", "ip",
                                                    "channel", "rssi", "level", "tag", "why",
                                                    "ports", "up", "flock", "mine")}
                             for x in st["devices"] if x["score"] >= 1],
                 "seen": len(st["devices"])}
        elif cmd == "fetch-alpr":
            cc = _opt(args, "--country", S.cfg("COUNTRY", "US"))
            src = _opt(args, "--from", None)
            if src:
                data = S.alpr_from_file(src, cc)
                path, size = S.write_alpr(data)
                d = {"ok": True, "path": path, "n": data["n"], "bytes": size,
                     "country": data["country"], "fetched": data["fetched"], "from": src}
            else:
                r = S.fetch_alpr(cc, timeout=int(_opt(args, "--timeout", 400)))
                d = dict(r, ok=True, country=cc.upper(), query=S.overpass_query(cc))
        elif cmd == "near":
            d = _near(args[1:])
        elif cmd == "mine":
            m = S.Mine(_mine_path())
            sub = args[1] if len(args) > 1 else "list"
            if sub == "add" and len(args) > 2:
                ok = m.mark(args[2], " ".join(args[3:]))
            elif sub == "rm" and len(args) > 2:
                ok = m.unmark(args[2])
            else:
                ok = sub == "list"
            d = {"ok": ok, "path": m.path, "mine": m.labels()}
        elif cmd == "selftest":
            d = _selftest()
        else:
            d = {"ok": False, "error": "usage: cli.py state | scan [SECONDS] [--no-lan] | "
                                       "fetch-alpr [--country US] [--from FILE] "
                                       "[--timeout S] | "
                                       "near [LAT LON] [N] | mine [list|add MAC [LABEL]|rm MAC] | "
                                       "selftest"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
