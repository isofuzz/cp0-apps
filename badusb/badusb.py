#!/usr/bin/env python3
"""badusb: type into a computer over a WIRED USB connection.

Glue between the transport-agnostic core (hidkeys.py in the SDK: parsing +
reports) and the USB HID gadget transport (usbgadget.py: configfs +
libcomposite on the CM0's dwc2 controller). The wired sibling of badbt (which
does the same thing over Bluetooth LE).

This works on the CardputerZero because its physical Host/Slave switch
("USB-SW", left edge) can route the CM0's USB straight to the right-side
USB-C port (Slave mode), presenting the device to a host computer. See
usbgadget.py for the hardware prerequisite; the switch is NOT software-
readable, so the app can only report whether a host actually enumerated us
(usbgadget.host_attached), never the switch position itself.

Layers (mirrors badbt):
  hidkeys.py (SDK)  pure core, no I/O          (shared with badbt)
  usbgadget.py      USB HID gadget             (the wired transport)
  badusb.py         this: run_payload + status (the glue main.py / cli.py call)

FAKE / CP0_REAL gate (same pattern as the other cp0 apps):
  * On the device (not headless, or CP0_REAL=1) the backend is real: it binds
    the HID gadget, waits for a host to enumerate us, and writes reports.
  * Headless with no CP0_REAL (a laptop, cp0-preview, selftest, the CLI)
    everything is simulated: no configfs, no /dev/hidg*, nothing written.
Parsing a script never needs root, a gadget, or a cable.

Only use this against computers you own or are authorised to test.
"""
import os
import time

# shared pure core (installed in the SDK / site-packages, like cp0)
from hidkeys import (  # noqa: F401
    MODIFIER_BITS, NAMED_KEYS, US_LAYOUT, char_to_keycode,
    parse_script, has_errors, steps_to_reports,
    DEMOS, demo_by_id, custom_script,
)
import usbgadget

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()

# per-report pacing so the host registers distinct key events
REPORT_GAP = 0.008

_gadget = None        # the bound gadget dict from usbgadget.gadget_setup()
_err = None           # last backend error string, for the UI


def mode():
    return "sample" if FAKE else "real"


# ---------------------------------------------------------------- backend
def backend_start():
    """Bind the HID gadget (does not require a host yet). Idempotent. Returns
    True on success (or in FAKE mode); records _err and returns False on
    failure (e.g. no configfs permission)."""
    global _gadget, _err
    if FAKE:
        return True
    if _gadget is not None:
        return True
    try:
        _gadget = usbgadget.gadget_setup()
        _err = None
        return True
    except Exception as e:  # noqa: BLE001
        _err = "gadget setup failed: %s" % e
        return False


def backend_stop():
    global _gadget
    if FAKE or _gadget is None:
        return
    try:
        usbgadget.gadget_teardown(_gadget)
    except Exception:  # noqa: BLE001
        pass
    _gadget = None


def backend_ready():
    """True once a host computer has actually enumerated us (USB-SW in Slave +
    right-side USB-C plugged into the target). FAKE pretends it is ready."""
    if FAKE:
        return True
    return usbgadget.host_attached()


def backend_status():
    """'sample' (FAKE) | 'no-udc' | 'waiting' (bound, no host yet) |
    'connected' (host enumerated us). For the status chip / confirm screen."""
    if FAKE:
        return "sample"
    if not usbgadget.gadget_available():
        return "no-udc"
    return "connected" if usbgadget.host_attached() else "waiting"


def backend_error():
    return _err


# ---------------------------------------------------------------- run
def _run_real(steps, ops, progress_cb, raw):
    """Bind the gadget, wait for a host to enumerate us, then write the
    reports. Leaves the gadget bound afterwards so a second payload goes
    without re-binding; the app tears it down on exit."""
    if not backend_start():
        return {"ok": False, "error": _err or "could not set up the USB gadget"}
    if raw is not None:
        raw.append("gadget bound: %s on %s" % (_gadget["hidg"], _gadget["udc"]))
    if not backend_ready():
        if progress_cb:
            progress_cb(0, len(steps), "flip USB-SW to Slave, plug in target…")
        if raw is not None:
            raw.append("waiting for a host (USB-SW=Slave + right USB-C to target)…")
        deadline = time.time() + 120
        while time.time() < deadline and not usbgadget.host_attached():
            time.sleep(0.3)
        if not usbgadget.host_attached():
            return {"ok": False,
                    "error": "no host detected. Set the left-edge USB-SW "
                             "switch to Slave and plug the RIGHT-side USB-C "
                             "into the target computer, then try again."}
    if raw is not None:
        raw.append("host attached; typing")
    typed = 0
    i = 0
    try:
        with open(_gadget["hidg"], "wb", buffering=0) as dev:
            for st in steps:
                if progress_cb:
                    progress_cb(i + 1, len(steps), st.get("label", ""))
                if st["kind"] == "delay":
                    time.sleep(st["ms"] / 1000.0)
                elif st["kind"] in ("combo", "string"):
                    n_ops = 2 if st["kind"] == "combo" else 2 * len(st.get("text", ""))
                    for _ in range(n_ops):
                        if not ops:
                            break
                        kind, payload = ops.pop(0)
                        if kind == "report":
                            dev.write(payload)
                            typed += 1 if payload != bytes(8) else 0
                            time.sleep(REPORT_GAP)
                i += 1
    except OSError as e:
        return {"ok": False, "simulated": False, "typed": typed,
                "error": "write failed (host disconnected?): %s" % e}
    if raw is not None:
        raw.append("done; gadget still bound (tears down on exit)")
    return {"ok": True, "simulated": False, "typed": typed}


def run_payload(steps, progress_cb=None, raw=None):
    """Type the parsed script. progress_cb(i, total, label) is called once per
    step. raw, if given, collects a short log for the 'v' raw view.

    Headless (FAKE): a dry run. No gadget, no /dev/hidg*, nothing written; it
    only walks the steps and reports progress so the running screen animates.
    On the device it binds the gadget, waits for a host, and writes reports."""
    ops = steps_to_reports(steps)
    total = len(steps)
    if FAKE:
        if raw is not None:
            raw.append("dry run: headless, no gadget, nothing sent")
        typed = 0
        for i, st in enumerate(steps):
            if progress_cb:
                progress_cb(i + 1, total, st.get("label", ""))
            if st["kind"] != "error":
                typed += 1
            time.sleep(0.01)
        return {"ok": True, "simulated": True, "typed": typed, "ops": len(ops)}
    return _run_real(steps, ops, progress_cb, raw)
