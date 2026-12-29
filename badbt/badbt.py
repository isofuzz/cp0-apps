#!/usr/bin/env python3
"""badbt: type into another computer over Bluetooth.

Glue between the transport-agnostic core (hidkeys.py: parsing + reports) and
the BLE HID transport (blehid.py: a BlueZ HOGP keyboard). The wireless sibling
of badusb (which types over USB with the USB-SW switch on Slave): the Zero's own
radio (Cypress CYW43439, HCI 5.2) works as an LE peripheral, so it can be a
wireless keyboard.

Layers:
  hidkeys.py  pure core, no I/O          (shared, reusable by any backend)
  blehid.py   BlueZ GATT HID keyboard    (the transport)
  badbt.py    this: run_payload + status (the glue main.py / cli.py call)

FAKE / CP0_REAL gate (same pattern as the other cp0 apps):
  * On the device (not headless, or CP0_REAL=1) the backend is real: it
    advertises over BLE, waits for a host to pair + subscribe, and sends
    reports as notifications.
  * Headless with no CP0_REAL (a laptop, cp0-preview, selftest, the CLI)
    everything is simulated: no dbus, no radio, no blehid import at all.
Parsing a script never needs a radio, a pairing, or root.

Only use this against computers you own or are authorised to test.
"""
import os
import time

# re-export the pure core so main.py / cli.py can `import badbt as B`
from hidkeys import (  # noqa: F401
    MODIFIER_BITS, NAMED_KEYS, US_LAYOUT, char_to_keycode,
    parse_script, has_errors, steps_to_reports,
    DEMOS, demo_by_id, custom_script,
)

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

# per-report pacing: BLE notifications must respect the connection interval,
# and hosts want press/release as distinct events. ~12ms is comfortable.
REPORT_GAP = 0.012

_kb = None            # the BLEKeyboard, created lazily in real mode only
_kb_err = None        # last backend error string, for the UI


def mode():
    return "sample" if FAKE else "real"


# ---------------------------------------------------------------- backend
def _ensure_kb():
    """Create (not start) the BLE keyboard. Imports blehid lazily so headless
    hosts without dbus/gi never touch it. Returns the keyboard or None."""
    global _kb, _kb_err
    if FAKE:
        return None
    if _kb is None:
        try:
            import blehid
            _kb = blehid.BLEKeyboard(name="cardputer-zero")
        except Exception as e:  # noqa: BLE001
            _kb_err = "BLE unavailable: %s" % e
            return None
    return _kb


def backend_start():
    """Begin advertising as a BLE keyboard. Idempotent. Returns True on
    success (or in FAKE mode); records _kb_err and returns False otherwise."""
    global _kb_err
    if FAKE:
        return True
    kb = _ensure_kb()
    if kb is None:
        return False
    if kb.is_advertising():
        return True
    try:
        kb.start()
        _kb_err = None
        return True
    except Exception as e:  # noqa: BLE001
        _kb_err = "advertise failed: %s" % e
        return False


def backend_stop():
    if FAKE or _kb is None:
        return
    try:
        _kb.stop()
    except Exception:  # noqa: BLE001
        pass


def backend_ready():
    """True once a host has paired AND subscribed to the report characteristic
    (the real 'ready to type' signal). FAKE pretends it is always ready."""
    if FAKE:
        return True
    return _kb is not None and _kb.is_ready()


def backend_status():
    """One of: 'sample' (FAKE), 'off', 'advertising', 'connected'. For the
    status chip / confirm screen."""
    if FAKE:
        return "sample"
    if _kb is None or not _kb.is_advertising():
        return "off"
    return "connected" if _kb.is_ready() else "advertising"


def backend_error():
    return _kb_err


# ---------------------------------------------------------------- run
def _run_real(steps, ops, progress_cb, raw):
    """Advertise (if not already), wait for a host to pair + subscribe, then
    send the reports. Leaves the keyboard advertising afterwards so a second
    payload can go without re-pairing; the app stops it on exit."""
    if not backend_start():
        return {"ok": False, "error": _kb_err or "could not start BLE keyboard"}
    if raw is not None:
        raw.append("advertising as 'cardputer-zero' (BLE keyboard)")
    if not backend_ready():
        if progress_cb:
            progress_cb(0, len(steps), "pair from your computer…")
        if raw is not None:
            raw.append("waiting for a host to pair and subscribe (120s)…")
        if not _kb.wait_ready(120):
            return {"ok": False,
                    "error": "no host paired/subscribed in time. On your "
                             "computer, pair 'cardputer-zero' as a Bluetooth "
                             "keyboard, then try again."}
    if raw is not None:
        raw.append("host subscribed; typing")
    typed = 0
    i = 0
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
                    if not _kb.send_report(payload):
                        return {"ok": False, "simulated": False, "typed": typed,
                                "error": "host disconnected mid-type"}
                    typed += 1 if payload != bytes(8) else 0
                    time.sleep(REPORT_GAP)
        i += 1
    if raw is not None:
        raw.append("done; keyboard still paired (stops on exit)")
    return {"ok": True, "simulated": False, "typed": typed}


def run_payload(steps, progress_cb=None, raw=None):
    """Type the parsed script. progress_cb(i, total, label) is called once per
    step. raw, if given, collects a short log for the 'v' raw view.

    Headless (FAKE): a dry run. No radio, no pairing, nothing sent; it only
    walks the steps and reports progress so the running screen animates. On
    the device it advertises, waits for a paired host, and sends reports."""
    ops = steps_to_reports(steps)
    total = len(steps)
    if FAKE:
        if raw is not None:
            raw.append("dry run: headless, no BLE, nothing sent")
        typed = 0
        for i, st in enumerate(steps):
            if progress_cb:
                progress_cb(i + 1, total, st.get("label", ""))
            if st["kind"] != "error":
                typed += 1
            time.sleep(0.01)
        return {"ok": True, "simulated": True, "typed": typed, "ops": len(ops)}
    return _run_real(steps, ops, progress_cb, raw)
