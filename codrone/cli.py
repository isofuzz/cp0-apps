#!/usr/bin/env python3
"""drone headless CLI, the cp0 JSON convention (apps/agents/skills/cardputer/tools.md).

Reuses the UI-free backend in drone.py (BLE connect / telemetry / commands). Prints
one JSON object and exits non-zero on failure.

    cp0-codrone status                 # connect, report link + battery + flight state
    cp0-codrone telemetry              # alias of status (one snapshot)
    cp0-codrone land --yes             # send land (motor command, needs --yes)
    cp0-codrone estop --yes            # emergency stop, cut motors (needs --yes)

There is no takeoff/arm/fly command here on purpose: flight is driven from the
GUI, hardware-in-the-loop. land and estop are motor commands, so they need --yes.

CP0_HEADLESS=1 and CP0_REAL=1 are forced (like apps/ir/cli.py), so on the device this
does real BLE even with no framebuffer. On a host with no Bluetooth adapter it reports
a connect error rather than faking.
"""
import argparse
import importlib.util
import json
import os
import sys
import time

os.environ["CP0_HEADLESS"] = "1"
os.environ["CP0_REAL"] = "1"

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)


def _load():
    spec = importlib.util.spec_from_file_location("drone_backend",
                                                  os.path.join(_HERE, "drone.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _out(obj):
    print(json.dumps(obj))
    sys.exit(0 if obj.get("ok") else 1)


def _snapshot(d, drone):
    t = d.telem()
    return {"connected": t["connected"], "status": t["status"],
            "name": t["name"], "rssi": t["rssi"], "battery": t["battery"],
            "flight_mode": t["flight_mode"], "flight_state": t["flight_name"]}


def cmd_status(_a):
    drone = _load()
    if not drone.bt_ready():
        _out({"ok": False, "error": "no Bluetooth adapter (is hci0 up?)"})
    d = drone.connect_blocking()
    try:
        t = d.telem()
        if not t["connected"]:
            _out({"ok": False, "error": t["error"] or "could not connect to the drone"})
        _out({"ok": True, **_snapshot(d, drone)})
    finally:
        d.close()


def cmd_motor(a, event):
    if not a.yes:
        _out({"ok": False, "error": "refused: this is a motor command. Re-run with --yes "
              "and only with the drone in a safe, clear space."})
    drone = _load()
    if not drone.bt_ready():
        _out({"ok": False, "error": "no Bluetooth adapter (is hci0 up?)"})
    d = drone.connect_blocking()
    try:
        t = d.telem()
        if not t["connected"]:
            _out({"ok": False, "error": t["error"] or "could not connect to the drone"})
        if event == "land":
            sent = d.cmd_land()
        else:
            sent = d.cmd_estop()
        time.sleep(0.4)       # let the write flush before we disconnect
        if not sent:
            _out({"ok": False, "error": "%s not sent: %s" % (event, d.telem().get("cmd_error")),
                  **_snapshot(d, drone)})
        _out({"ok": True, "sent": event, **_snapshot(d, drone)})
    finally:
        d.close()


def _selftest():
    """Headless assertions on the packet protocol + the fake flight state machine
    (no BLE, no adapter). The sign/byte conventions here are what goes on the wire,
    so a wrong edit should fail loudly rather than fly the drone wrong."""
    os.environ["CP0_FAKE"] = "1"
    drone = _load()
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # int8 control values: clamp to -100..100, two's-complement on the wire
    ck("i8 clamps high", drone._i8(150) == 100)
    ck("i8 zero", drone._i8(0) == 0)
    ck("i8 negative twos-complement", drone._i8(-100) == 156 and drone._i8(-150) == 156)

    # packet framing (type byte + payload)
    ck("control frame bytes", drone.pkt_control(100, -100, 0, 50) == bytes([0x10, 100, 156, 0, 50]))
    ck("control frame length", len(drone.pkt_control(0, 0, 0, 0)) == 5)
    ck("arm frame", drone.pkt_command(drone.CMD_MODE, drone.MODE_FLIGHT) == bytes([0x11, 0x10, 0x10]))
    ck("takeoff frame", drone.pkt_command(drone.CMD_FLIGHT_EVENT, drone.FE_TAKEOFF) == bytes([0x11, 0x22, 0x01]))
    ck("estop frame", drone.pkt_command(drone.CMD_FLIGHT_EVENT, drone.FE_STOP) == bytes([0x11, 0x22, 0x06]))
    ck("telem request frame", drone.pkt_request(drone.DT_STATE) == bytes([0x11, 0x90, 0x31]))

    # fake flight state machine: arm -> takeoff -> land -> estop
    ck("bt_ready in fake", drone.bt_ready() is True)
    d = drone.Drone()
    d.cmd_arm()
    ck("arm -> ready(1)", d._fake_mode == 1)
    d.cmd_takeoff()
    ck("takeoff -> flight(3)", d._fake_mode == 3)
    d.cmd_land()
    ck("land -> ready(1)", d._fake_mode == 1)
    d.cmd_estop()
    ck("estop -> grounded(0)", d._fake_mode == 0)
    d.cmd_arm()
    d.cmd_disarm()
    ck("disarm -> grounded(0)", d._fake_mode == 0)

    # commands report failure instead of pretending they went out
    ck("arm returns True", d.cmd_arm() is True)
    d.fake_fail = True
    ck("failed takeoff returns False", d.cmd_takeoff() is False and d._fake_mode == 1)
    ck("failure sets cmd_error", bool(d.telem()["cmd_error"]))
    d.fake_fail = False
    # disarm refused while the drone reports an airborne mode
    d.cmd_takeoff()
    d.flight_mode = 3
    ck("disarm refused airborne", d.cmd_disarm() is False and d._fake_mode == 3)
    d.flight_mode = 0
    # real-mode send with no BLE link fails loudly instead of silently
    ck("send without link -> False", d._send(b"\x00", wait=0.1) is False)
    ck("control without link counts failures",
       all(d._send(b"\x00", control=True) is False for _ in range(5)) and d.control_failing())
    # close() reports a worker that is still alive and keeps its reference
    import threading as _th
    ev = _th.Event()
    d2 = drone.Drone()
    d2._thread = _th.Thread(target=ev.wait, daemon=True)
    d2._thread.start()
    ck("close keeps live worker", d2.close(timeout=0.05) is False and d2._thread is not None)
    ev.set()
    ck("close after exit", d2.close() is True and d2._thread is None)

    # a failing IMU goes stale: ok False and tilt zeroed (never steers on old data)
    reads = [(30.0, -20.0, 0.0)]
    imu = drone.Imu(reader=lambda: reads[0])
    imu.poll()
    ck("imu good reading", imu.ok and imu.pitch == 30.0)
    reads[0] = None
    imu._last_ok -= drone.IMU_STALE_SECS + 0.1
    imu.poll()
    ck("imu stale -> neutral", (not imu.ok) and imu.pitch == 0.0 and imu.roll == 0.0)

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-codrone", description="headless CoDrone/PETRONE (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="connect + report link/battery/flight state")
    sub.add_parser("telemetry", help="one telemetry snapshot (alias of status)")
    sub.add_parser("selftest", help="headless assertions (no BLE)")
    sp = sub.add_parser("land", help="send land (--yes; motor command)")
    sp.add_argument("--yes", action="store_true")
    sp = sub.add_parser("estop", help="emergency stop, cut motors (--yes)")
    sp.add_argument("--yes", action="store_true")
    a = p.parse_args()
    try:
        if a.cmd in ("status", "telemetry"):
            cmd_status(a)
        elif a.cmd == "selftest":
            _out(_selftest())
        elif a.cmd == "land":
            cmd_motor(a, "land")
        elif a.cmd == "estop":
            cmd_motor(a, "estop")
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
