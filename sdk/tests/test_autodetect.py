#!/usr/bin/env python3
"""Serial auto-detect: the serialdev table and the port each app picks.
No hardware, no network beyond a throwaway localhost listener:

    python3 sdk/tests/test_autodetect.py

Covers serialdev (classification + a fake sysfs/by-id tree), gps.py's source
order (fake gpsd socket, fake serial), chatradio.resolve_mesh (setup port >
setting > meshtasticd on :4403 > serialdev board > /dev/ttyACM0), uhf's
pick_port, and wardrive's serial GPS fallback.
"""
import os
import socket
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "sdk", "python"))
os.environ.setdefault("CP0_HEADLESS", "1")

try:
    import cp0  # noqa: F401  needs PIL; a stub is enough for these modules
except Exception:  # noqa: BLE001
    stub = types.ModuleType("cp0")
    stub.HEADLESS = True
    stub.setting = lambda name, default=None: os.environ.get("CP0_" + name, default)
    sys.modules["cp0"] = stub

import serialdev  # noqa: E402
import gps  # noqa: E402
import chatradio as rad  # noqa: E402

FAILS = []


def ck(name, cond):
    print("%s  %s" % ("ok  " if cond else "FAIL", name))
    if not cond:
        FAILS.append(name)


def test_serialdev_selftest():
    ck("serialdev selftest", serialdev.selftest() == 0)


def test_gps_selftest():
    ck("gps selftest", gps.selftest() == 0)


def _tree(tmp):
    return serialdev._fake_tree(tmp, {
        "ttyACM0": {"vid": "303a", "pid": "1001", "product": "USB JTAG/serial debug unit"},
        "ttyACM1": {"vid": "1546", "pid": "01a7", "manufacturer": "u-blox AG",
                    "product": "u-blox 7 - GPS/GNSS Receiver"},
        "ttyUSB0": {"vid": "10c4", "pid": "ea60", "product": "CP2102 USB to UART Bridge Controller"},
        "ttyUSB1": {"vid": "1a86", "pid": "7523", "product": "USB Serial"},
    })


def test_gps_skips_mesh_bridges():
    with tempfile.TemporaryDirectory() as tmp:
        ports = serialdev.list_ports(*_tree(tmp))
        hits = serialdev.find_all("gps", ports=ports)
        ck("gps candidates: only the u-blox (no CP210x/CH340/ESP32)",
           [os.path.basename(p["dev"]) for p in hits] == ["ttyACM1"])
        steps = gps.plan(None, hits)
        ck("gps plan with gpsd down: u-blox at 9600 first, then ttyS0",
           [(k, os.path.basename(p or ""), b[0] if b else None) for k, p, b in steps]
           == [("serial", "ttyACM1", 9600), ("serial", "ttyS0", 115200)])
        ck("gps plan with gpsd holding the u-blox: gpsd only, ttyS0 still a fallback",
           [k for k, _, _ in gps.plan([hits[0]["dev"]], hits)] == ["gpsd", "serial"])


def test_mesh_order():
    board = {"dev": "/dev/ttyUSB1", "name": "RAK4631 (WisBlock)"}
    up = lambda addr: True                   # noqa: E731  meshtasticd answers
    down = lambda addr: False                # noqa: E731
    found = lambda kind: board               # noqa: E731
    none = lambda kind: None                 # noqa: E731

    t, why = rad.resolve_mesh("meshtastic", "/dev/ttyUSB7", setting="", tcp_probe=up, find=found)
    ck("mesh: a port typed in setup wins", t == ("serial", "/dev/ttyUSB7") and why == "setup")
    t, why = rad.resolve_mesh("meshtastic", "auto", setting="tcp:10.0.0.5", tcp_probe=up, find=found)
    ck("mesh: then the MESHTASTIC_PORT setting", t == ("tcp", "10.0.0.5", 4403) and why == "setting")
    t, why = rad.resolve_mesh("meshtastic", "auto", setting="", tcp_probe=up, find=found)
    ck("mesh: then meshtasticd on localhost:4403", t == ("tcp", "127.0.0.1", 4403) and why == "meshtasticd")
    t, why = rad.resolve_mesh("meshtastic", "auto", setting="", tcp_probe=down, find=found)
    ck("mesh: then the serialdev board", t == ("serial", "/dev/ttyUSB1") and why.startswith("RAK"))
    t, why = rad.resolve_mesh("meshtastic", "auto", setting="", tcp_probe=down, find=none)
    ck("mesh: else /dev/ttyACM0", t == ("serial", "/dev/ttyACM0") and why == "default")
    t, _ = rad.resolve_mesh("meshtastic", "/dev/ttyACM0", setting="", tcp_probe=up, find=found)
    ck("mesh: the old saved default /dev/ttyACM0 counts as auto", t[0] == "tcp")
    t, _ = rad.resolve_mesh("meshtastic", "", setting="/dev/ttyACM0", tcp_probe=up, find=found)
    ck("mesh: ttyACM0 set on purpose in settings is kept", t == ("serial", "/dev/ttyACM0"))

    probed = []
    t, _ = rad.resolve_mesh("meshcore", "auto", setting="",
                            tcp_probe=lambda a: probed.append(a) or True, find=found)
    ck("meshcore: never probes meshtasticd's port", probed == [] and t == ("serial", "/dev/ttyUSB1"))
    kinds = []
    rad.resolve_mesh("meshcore", "auto", setting="", tcp_probe=down,
                     find=lambda k: kinds.append(k) or None)
    ck("meshcore: asks serialdev for meshcore-capable", kinds == ["meshcore-capable"])
    t, _ = rad.resolve_mesh("meshcore", "tcp:192.168.4.1", setting="", tcp_probe=down, find=none)
    ck("meshcore: tcp:host uses port 5000", t == ("tcp", "192.168.4.1", 5000))

    ck("parse: tcp", rad.parse_mesh_target("tcp", "meshtastic") == ("tcp", "127.0.0.1", 4403))
    ck("parse: host:port", rad.parse_mesh_target("node.lan:4404", "meshtastic") == ("tcp", "node.lan", 4404))
    ck("parse: bare ttyUSB0", rad.parse_mesh_target("ttyUSB0", "meshtastic") == ("serial", "/dev/ttyUSB0"))
    ck("parse: by-id path", rad.parse_mesh_target("/dev/serial/by-id/usb-x", "meshtastic")[0] == "serial")
    ck("parse: auto", rad.parse_mesh_target("auto", "meshtastic") is None)
    ck("where: tcp text", rad.mesh_where(("tcp", "127.0.0.1", 4403)) == "tcp 127.0.0.1:4403")


def test_mesh_with_serialdev_tree():
    with tempfile.TemporaryDirectory() as tmp:
        ports = serialdev.list_ports(*_tree(tmp))
        t, why = rad.resolve_mesh("meshtastic", "auto", setting="", tcp_probe=lambda a: False,
                                  find=lambda k: serialdev.find(k, ports=ports))
        ck("mesh via serialdev: ESP32 native USB before CP210x/CH340",
           os.path.basename(t[1]) == "ttyACM0", )


def test_tcp_answers_fake_socket():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    addr = srv.getsockname()
    try:
        ck("tcp_answers: a listener answers", rad.tcp_answers(addr))
    finally:
        srv.close()
    ck("tcp_answers: a closed port doesn't", not rad.tcp_answers(addr))


def test_mesh_radio_label():
    r = rad.MeshtasticRadio("auto")
    ck("radio: where is 'auto' before the worker runs", r.where == "auto")
    r.target = ("tcp", "127.0.0.1", 4403)
    ck("radio: tcp label", r.label == "mesh.t tcp")
    r.target = ("serial", "/dev/ttyUSB0")
    ck("radio: serial label", r.label == "mesh.t ttyUSB0")


def test_uhf_pick_port():
    sys.path.insert(0, os.path.join(ROOT, "uhfrfid"))
    import backend as uhf
    ck("uhf: UHF_PORT setting wins", uhf.pick_port(lambda: "/dev/ttyUSB4", lambda: "/dev/ttyUSB9")
       == "/dev/ttyUSB4")
    ck("uhf: then a serialdev UHF reader", uhf.pick_port(lambda: None, lambda: "/dev/ttyUSB9")
       == "/dev/ttyUSB9")
    ck("uhf: else /dev/ttyS1", uhf.pick_port(lambda: None, lambda: None) == "/dev/ttyS1")
    with tempfile.TemporaryDirectory() as tmp:
        ports = serialdev.list_ports(*serialdev._fake_tree(tmp, {
            "ttyUSB0": {"vid": "10c4", "pid": "ea60", "product": "CP2102 USB to UART Bridge Controller"},
            "ttyUSB1": {"vid": "1a86", "pid": "7523", "product": "UHF RFID Reader"}}))
        p = serialdev.find("uhf", strict=True, ports=ports)
        ck("uhf: strict find skips the bare CP210x, takes the UHF-named one",
           p and os.path.basename(p["dev"]) == "ttyUSB1")


def test_wardrive_serial_candidates():
    sys.path.insert(0, os.path.join(ROOT, "wardrive"))
    import wardrive as wd
    with tempfile.TemporaryDirectory() as tmp:
        ports = serialdev.list_ports(*_tree(tmp))
        real = serialdev.find_all
        wd.serialdev.find_all = lambda kind, strict=False, _p=None: real(kind, strict, ports)
        try:
            c = wd._serial_candidates()
        finally:
            wd.serialdev.find_all = real
        ck("wardrive: serial fallback is the u-blox at 9600, not the first port",
           len(c) == 1 and os.path.realpath(c[0][0]).endswith("ttyACM1") and c[0][1] == 9600)
        ck("wardrive: it prefers the stable by-id path", "/by-id/" in (c[0][0] if c else ""))


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("\n%s" % ("all autodetect tests passed" if not FAILS else "FAILED: %s" % FAILS))
    sys.exit(1 if FAILS else 0)
