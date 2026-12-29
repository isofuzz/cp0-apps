#!/usr/bin/env python3
"""tigard headless CLI (cp0 JSON convention).

Reuses apps/tigard/tigard.py (FT2232H: UART on port A, SPI/I2C/JTAG/SWD on port B
via pyftdi/flashrom/openocd). The front panel is the `tigard` launcher app; this
CLI is the dry check. Run with CP0_HEADLESS=0 (reads the real USB bus).

    cp0-tool tigard state   # is a Tigard plugged in, and which tty is its UART

Reports without opening the device, so it never fights a flash in progress.
"""
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "0")
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
import tigard as tg  # noqa: E402


def cmd_state(_a):
    st = tg.detect()
    out = {"ok": bool(st.present), "present": bool(st.present),
           "product": st.product or None, "uart": st.uart, "serial": st.serial or None}
    if not st.present:
        out["note"] = ("no Tigard (0403:6010) on USB. Plug it into the right-side USB-C "
                       "(hub mode). Then the `tigard` app does UART / SPI / I2C / JTAG / SWD.")
    elif st.uart is None:
        out["note"] = ("Tigard present but no /dev/ttyUSB: replug so ftdi_sio claims port A. "
                       "SPI/I2C/JTAG still work (pyftdi claims port B directly).")
    else:
        out["note"] = "ready; drive it from the `tigard` launcher app."
    print(json.dumps(out))
    sys.exit(0 if out["ok"] else 1)


def main():
    import argparse
    ap = argparse.ArgumentParser(prog="tigard")
    sub = ap.add_subparsers(dest="cmd")
    sp = sub.add_parser("state", help="is a Tigard attached and ready (default)")
    sp.set_defaults(fn=cmd_state)
    a = ap.parse_args()
    (getattr(a, "fn", None) or cmd_state)(a)


if __name__ == "__main__":
    main()
