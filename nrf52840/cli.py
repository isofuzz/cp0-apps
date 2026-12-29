#!/usr/bin/env python3
"""nrf52840 headless CLI (cp0 JSON convention).

Reuses the shared driver (sdk/python/nrf52840.py) and this app's firmware map
(firmware.py). The mode picker + flasher is the `nrf52840` launcher app; this CLI
is the dry check: which dongle, in what mode, bootloader or not.
Run with CP0_HEADLESS=0 (reads the real USB bus).

    cp0-tool nrf52840 state   # dongle present? port, VID/PID, DFU, current mode

Reports without flashing or opening LOGITacker, so it's safe to run anytime.
"""
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "0")
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)
import nrf52840 as nrf  # noqa: E402

try:
    import firmware
except Exception:  # noqa: BLE001
    firmware = None


def cmd_state(_a):
    st = nrf.detect()
    out = {"ok": bool(st.present), "present": bool(st.present), "port": st.port,
           "in_dfu": bool(getattr(st, "in_dfu", False)), "mode": getattr(st, "mode", None)}
    if not st.present:
        out["note"] = ("no nRF52840 dongle on USB (Nordic 0x1915, or a ttyACM in DFU). "
                       "Plug it in; the `nrf52840` app flashes a mode (one firmware at a time).")
    elif out["in_dfu"]:
        out["note"] = ("in bootloader/DFU: pick a mode in the `nrf52840` app to flash "
                       "(BLE sniff, Mousejack/LOGITacker, 802.15.4).")
    else:
        out["note"] = ("ready on %s running the '%s' firmware; change modes in the "
                        "`nrf52840` app (reflash)." % (st.port, out["mode"]))
    print(json.dumps(out))
    sys.exit(0 if out["ok"] else 1)


def main():
    import argparse
    ap = argparse.ArgumentParser(prog="nrf52840")
    sub = ap.add_subparsers(dest="cmd")
    sp = sub.add_parser("state", help="dongle present, mode, DFU (default)")
    sp.set_defaults(fn=cmd_state)
    a = ap.parse_args()
    (getattr(a, "fn", None) or cmd_state)(a)


if __name__ == "__main__":
    main()
