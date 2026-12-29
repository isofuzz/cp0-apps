#!/usr/bin/env python3
"""UI-free BLE backend for the CoDrone Pro / Byrobot PETRONE.

main.py (the GUI) and cli.py (the agent JSON CLI) both import this; no BLE or
asyncio ever touches the UI layer. All packet bytes follow PROTOCOL.md (the
reference project at ../drone): packets over GATT are unframed, [dtype][payload].

BLE facts (verified in PROTOCOL.md):
  * Advertises as "PETRONE <4-digit>" (the 4 digits are the drone's serial).
  * Service C320DF00-7891-11E5-8BCF-FEFF819CDC9F
  * Write  char (host->drone) C320DF02-...   Notify char (drone->host) C320DF01-...
  * Control: 0x10 RR PP YY TT  (roll, pitch, yaw, throttle; each int8 -100..100)
  * Mode->Flight 11 10 10 . Takeoff 11 22 01 . Land 11 22 07 . E-STOP 11 22 06 .
  * Battery request 11 90 54 ; State request 11 90 31 (reply parsed below).

FAKE vs REAL (same split as recover/backend.py):
  FAKE = (CP0_FAKE==1) or (HEADLESS and CP0_REAL!=1)
  In FAKE a drone is simulated (fake battery/state, commands accepted, no BLE) so
  the preview renders every screen. Real BLE runs only when not FAKE.

Every real BLE path below is marked "NEEDS ON-DEVICE VERIFICATION": the device
(BlueZ 5.82, hci0, bleak + dbus-fast) was brought up and a non-root BLE scan was
confirmed, but no packet has been exchanged with the actual drone yet.
"""
import math
import os
import struct
import threading
import time

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001  (cli may import before cp0 is on the path)
    HEADLESS = True

FAKE = (os.environ.get("CP0_FAKE") == "1"
        or (HEADLESS and os.environ.get("CP0_REAL") != "1"))

# ---------------------------------------------------------------- protocol
SERVICE = "c320df00-7891-11e5-8bcf-feff819cdc9f"
NOTIFY = "c320df01-7891-11e5-8bcf-feff819cdc9f"
WRITE = "c320df02-7891-11e5-8bcf-feff819cdc9f"
NAME_HINTS = ("petrone", "codrone", "co-drone")

DT_CONTROL = 0x10
DT_COMMAND = 0x11
DT_STATE = 0x31
DT_BATTERY = 0x54
CMD_MODE = 0x10
CMD_FLIGHT_EVENT = 0x22
CMD_REQUEST = 0x90
MODE_FLIGHT = 0x10
FE_TAKEOFF = 0x01
FE_STOP = 0x06           # emergency stop: motors cut immediately
FE_LANDING = 0x07

FLIGHT_MODE_NAMES = {0: "none", 1: "ready", 2: "takeoff", 3: "flight", 4: "flip",
                     5: "stop", 6: "landing", 7: "reverse", 8: "accident", 9: "error"}

SCAN_SECS = 10.0
CMD_TIMEOUT = 1.0        # seconds to wait for a motor command write to be accepted
AIRBORNE_MODES = (2, 3, 4, 7)   # takeoff, flight, flip, reverse
IMU_STALE_SECS = 0.5     # tilt readings older than this are dropped (sticks go neutral)


def _i8(v):
    return struct.pack("b", max(-100, min(100, int(v))))[0]


def pkt_control(roll, pitch, yaw, throttle):
    """0x10 RR PP YY TT, each int8 -100..100."""
    return bytes([DT_CONTROL, _i8(roll), _i8(pitch), _i8(yaw), _i8(throttle)])


def pkt_command(cmd, option):
    """0x11 <command> <option>."""
    return bytes([DT_COMMAND, cmd, option])


def pkt_request(dtype):
    """0x11 0x90 <dtype>: ask the drone to send a data type back."""
    return bytes([DT_COMMAND, CMD_REQUEST, dtype])


# ---------------------------------------------------------------- availability
def bt_ready():
    """True if a Bluetooth adapter looks present/usable. FAKE is always ready.
    NEEDS ON-DEVICE VERIFICATION: reads /sys/class/bluetooth (hci0 must be UP)."""
    if FAKE:
        return True
    try:
        import glob
        return bool(glob.glob("/sys/class/bluetooth/hci*"))
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- the drone
class Drone:
    """Connect to the drone and command it. Thread-safe: the GUI reads telem()
    every frame and calls the cmd_* / control() methods on key presses, while a
    background thread owns the BLE (real) or the simulation (fake). All motor
    commands are plain packet writes; the safety gating lives in the UI."""

    def __init__(self):
        self.status = "idle"      # idle|scanning|connecting|connected|disconnected|error
        self.error = None
        self.name = None
        self.rssi = None
        self.connected = False
        self.battery = None       # percent (int) or None
        self.flight_mode = 0      # State[2] raw
        self.flight_name = "none"
        self._lock = threading.Lock()
        self._stop = False
        self._thread = None
        # real-BLE handles
        self._loop = None
        self._client = None
        self._wchar = None
        # last command failure (None = the last write went out); the GUI shows it
        self.cmd_error = None
        self._ctl_fail = 0        # consecutive failed control writes
        # fake sim
        self._fake_mode = 0
        self.fake_fail = False    # selftest hook: make every FAKE command fail

    # ---- lifecycle ------------------------------------------------
    def start(self):
        self._stop = False
        if FAKE:
            self._start_fake()
        else:
            self._start_real()

    def close(self, timeout=3.0):
        """Stop streaming, disconnect the BLE client, leave nothing running.
        Returns True once the worker has exited. If it is still alive after the
        timed join the thread reference is kept, so a later close() can wait on
        it again and callers can avoid starting an overlapping connection."""
        self._stop = True
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=timeout)
        if t is not None and t.is_alive():
            return False
        self._thread = None
        return True

    def busy(self):
        """True while the worker thread is still running (even after close())."""
        t = self._thread
        return bool(t and t.is_alive())

    def _set(self, **kw):
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def telem(self):
        """A snapshot for the UI (never exposes the BLE objects)."""
        with self._lock:
            return {
                "status": self.status, "error": self.error, "name": self.name,
                "rssi": self.rssi, "connected": self.connected,
                "battery": None if self.battery is None else int(self.battery),
                "flight_mode": self.flight_mode, "flight_name": self.flight_name,
                "cmd_error": self.cmd_error,
            }

    # ---- commands (shared surface) --------------------------------
    # Every motor command returns True only when the write was accepted by the
    # BLE stack (FAKE: always, unless fake_fail). On False, cmd_error says why
    # and the GUI must NOT assume the drone changed state.
    def _fake_cmd(self, mode):
        if self.fake_fail:
            self._set(cmd_error="simulated write failure")
            return False
        self._fake_mode = mode
        self._set(cmd_error=None)
        return True

    def cmd_arm(self):
        """Put the drone in Flight mode (ready to take off). 11 10 10."""
        if FAKE:
            return self._fake_cmd(1)
        return self._send(pkt_command(CMD_MODE, MODE_FLIGHT), wait=CMD_TIMEOUT)

    def cmd_disarm(self):
        """Leave Flight mode (ground only). There is no protocol packet, so this
        only clears local state: it refuses (returns False) while the drone
        reports an airborne mode. The GUI also refuses while it is flying."""
        with self._lock:
            airborne = self.flight_mode in AIRBORNE_MODES
        if airborne:
            self._set(cmd_error="airborne: land first")
            return False
        if FAKE:
            return self._fake_cmd(0)
        return True

    def cmd_takeoff(self):
        """11 22 01: the drone self-stabilises and climbs."""
        if FAKE:
            return self._fake_cmd(3)
        return self._send(pkt_command(CMD_FLIGHT_EVENT, FE_TAKEOFF), wait=CMD_TIMEOUT)

    def cmd_land(self):
        """11 22 07: auto-descend, motors off near the floor."""
        if FAKE:
            return self._fake_cmd(1)
        return self._send(pkt_command(CMD_FLIGHT_EVENT, FE_LANDING), wait=CMD_TIMEOUT)

    def cmd_estop(self):
        """11 22 06: emergency stop, motors cut immediately. Retried a few times
        on a failed write (sending it twice is harmless)."""
        if FAKE:
            return self._fake_cmd(0)
        pkt = pkt_command(CMD_FLIGHT_EVENT, FE_STOP)
        for _ in range(3):
            if self._send(pkt, wait=CMD_TIMEOUT / 2):
                return True
        return False

    def control(self, roll, pitch, yaw, throttle):
        """Stream one control packet (call ~20 Hz while flying). 0x10 RR PP YY TT.
        Fire-and-forget so the GUI loop never stalls; a failed write is counted
        and surfaced through cmd_error / control_failing()."""
        if FAKE:
            return True
        return self._send(pkt_control(roll, pitch, yaw, throttle), control=True)

    def control_failing(self):
        """True after several control writes in a row failed."""
        return self._ctl_fail >= 5

    def request_telem(self):
        """Ask for a fresh State + Battery (the real loop also does this itself)."""
        if FAKE:
            return True
        a = self._send(pkt_request(DT_STATE))
        b = self._send(pkt_request(DT_BATTERY))
        return a and b

    # ---- FAKE simulator -------------------------------------------
    def _start_fake(self):
        self._set(status="connected", connected=True, name="PETRONE 1234 (fake)",
                  rssi=-62, battery=82, flight_mode=0, flight_name="none")
        self._fake_mode = 0
        self._thread = threading.Thread(target=self._fake_run, daemon=True)
        self._thread.start()

    def _fake_run(self):
        while not self._stop:
            time.sleep(0.5)
            with self._lock:
                if self.battery is not None:
                    # drains faster while airborne
                    drain = 0.06 if self._fake_mode in (2, 3) else 0.01
                    self.battery = max(0.0, self.battery - drain)
                self.flight_mode = self._fake_mode
                self.flight_name = FLIGHT_MODE_NAMES.get(self._fake_mode, "?")

    # ---- real BLE (bleak + dbus-fast on BlueZ) --------------------
    # NEEDS ON-DEVICE VERIFICATION: the whole async path below. Confirmed so far:
    # hci0 UP, bleak 0.22.3 imports, non-root scan works. No drone packet yet.
    def _start_real(self):
        self._set(status="scanning")
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def _run_loop(self):
        import asyncio
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except Exception as e:  # noqa: BLE001
            self._set(status="error", error="%s: %s" % (type(e).__name__, e))
        finally:
            try:
                self._loop.close()
            except Exception:  # noqa: BLE001
                pass
            self._loop = None

    async def _main(self):
        import asyncio
        from bleak import BleakScanner, BleakClient

        found = {}

        def _cb(d, ad):
            nm = (ad.local_name or "")
            svcs = [u.lower() for u in (ad.service_uuids or [])]
            if any(h in nm.lower() for h in NAME_HINTS) or SERVICE in svcs:
                found[d.address] = (d, ad)

        self._set(status="scanning", error=None)
        scanner = BleakScanner(detection_callback=_cb)
        await scanner.start()
        deadline = time.monotonic() + SCAN_SECS
        while time.monotonic() < deadline and not found and not self._stop:
            await asyncio.sleep(0.2)
        await scanner.stop()
        if self._stop:
            return
        if not found:
            self._set(status="error",
                      error="no PETRONE/CoDrone found. turn the drone on, then retry")
            return

        dev, ad = max(found.values(), key=lambda kv: kv[1].rssi or -999)
        self._set(name=ad.local_name, rssi=ad.rssi, status="connecting")

        client = BleakClient(dev, disconnect_callback=self._on_disconnect)
        try:
            await client.connect()
        except Exception as e:  # noqa: BLE001
            self._set(status="error", error="connect failed: %s" % e)
            return
        self._client = client

        svc = client.services.get_service(SERVICE)
        if svc is None:
            self._set(status="error", error="not a PETRONE (service missing)")
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            return
        self._wchar = svc.get_characteristic(WRITE)
        nchar = svc.get_characteristic(NOTIFY)
        if self._wchar is None:
            self._set(status="error", error="no write characteristic")
            await client.disconnect()
            return
        if nchar is not None:
            try:
                await client.start_notify(nchar, self._on_notify)
            except Exception:  # noqa: BLE001
                pass
        self._set(status="connected", connected=True, error=None)

        try:
            while not self._stop and client.is_connected:
                try:
                    await client.write_gatt_char(self._wchar, pkt_request(DT_STATE), response=False)
                    await client.write_gatt_char(self._wchar, pkt_request(DT_BATTERY), response=False)
                except Exception:  # noqa: BLE001
                    break
                await asyncio.sleep(1.0)
        finally:
            self._wchar = None
            self._client = None
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass

    def _on_disconnect(self, _client):
        self._set(connected=False)
        if not self._stop:
            self._set(status="disconnected")

    def _on_notify(self, _char, data):
        if not data:
            return
        dt = data[0]
        p = data[1:]
        try:
            if dt == DT_STATE and len(p) >= 7:
                self._set(flight_mode=p[2],
                          flight_name=FLIGHT_MODE_NAMES.get(p[2], str(p[2])),
                          battery=p[6])
            elif dt == DT_BATTERY and len(p) >= 14:
                self._set(battery=p[13])
        except Exception:  # noqa: BLE001
            pass

    def _send(self, data, wait=None, control=False):
        """Schedule one GATT write onto the BLE loop.

        wait=None: fire-and-forget; returns True if it was scheduled, and a
        failed write is recorded in cmd_error when it completes.
        wait=secs: block up to secs for the write to finish; returns True only
        if it completed without error. Failures never raise."""
        import asyncio
        loop = self._loop
        client, wchar = self._client, self._wchar
        if loop is None or client is None or wchar is None:
            self._set(cmd_error="not connected")
            if control:
                self._ctl_fail += 1
            return False

        async def _w():
            await client.write_gatt_char(wchar, data, response=False)

        def _done(fut):
            try:
                fut.result()
            except Exception as e:  # noqa: BLE001
                if control:
                    self._ctl_fail += 1
                self._set(cmd_error="write failed: %s" % (e or type(e).__name__))
            else:
                if control:
                    self._ctl_fail = 0
        try:
            fut = asyncio.run_coroutine_threadsafe(_w(), loop)
        except Exception as e:  # noqa: BLE001
            self._set(cmd_error="could not schedule write: %s" % e)
            if control:
                self._ctl_fail += 1
            return False
        if wait is None:
            fut.add_done_callback(_done)
            return True
        try:
            fut.result(timeout=wait)
        except Exception as e:  # noqa: BLE001  (TimeoutError included)
            fut.cancel()
            self._set(cmd_error="write failed: %s" % (e or type(e).__name__))
            return False
        self._set(cmd_error=None)
        return True


# ---------------------------------------------------------------- IMU tilt steering
# The Cardputer's built-in BMI270 accel (+ BMM150 magn) over Linux IIO, read the
# same way the sensors app does. Used for "tilt to fly": pitch/roll come from
# gravity so tilting the device steers pitch/roll. The drone has no compass, so
# bearing is shown for reference only; it does not couple to absolute heading.
# NEEDS ON-DEVICE VERIFICATION: the iio:deviceN names, axis order and sign/
# orientation on this board (copied from apps/sensors; same caveat applies).
TILT_DEADZONE = 7.0      # degrees around level that map to 0 (ignore hand jitter)
TILT_FULL = 35.0         # degrees that map to full +-100


def _iio_find(kind):
    base = "/sys/bus/iio/devices"
    try:
        devs = os.listdir(base)
    except OSError:
        return None
    for d in sorted(devs):
        p = os.path.join(base, d)
        if not d.startswith("iio:device"):
            continue
        try:
            name = open(os.path.join(p, "name")).read().strip().lower()
        except OSError:
            name = ""
        try:
            chans = os.listdir(p)
        except OSError:
            chans = []
        want = "accel" if kind == "accel" else "magn"
        if (kind in name) or any(c.startswith("in_%s_" % want) for c in chans):
            return p
    return None


def _iio_axis(path, chan, axis):
    def rd(fname):
        return float(open(os.path.join(path, fname)).read().strip())
    raw = rd("in_%s_%s_raw" % (chan, axis))
    try:
        scale = rd("in_%s_scale" % chan)
    except OSError:
        scale = 1.0
    return raw * scale


def _read_motion():
    """(pitch, roll, bearing) in degrees, or None. bearing = compass heading."""
    try:
        ap = _iio_find("accel")
        if not ap:
            return None
        ax = _iio_axis(ap, "accel", "x")
        ay = _iio_axis(ap, "accel", "y")
        az = _iio_axis(ap, "accel", "z")
        pitch = math.degrees(math.atan2(ax, math.sqrt(ay * ay + az * az) or 1e-9))
        roll = math.degrees(math.atan2(ay, az or 1e-9))
        bearing = 0.0
        mp = _iio_find("magn")
        if mp:
            mx = _iio_axis(mp, "magn", "x")
            my = _iio_axis(mp, "magn", "y")
            bearing = (math.degrees(math.atan2(my, mx))) % 360.0
        return pitch, roll, bearing
    except Exception:  # noqa: BLE001
        return None


def tilt_to_axis(angle):
    """Map a tilt angle (deg) to a control value -100..100, with a deadzone at
    level and a clamp. Returns a float."""
    sign = 1.0 if angle >= 0 else -1.0
    mag = abs(angle)
    if mag <= TILT_DEADZONE:
        return 0.0
    v = (mag - TILT_DEADZONE) / (TILT_FULL - TILT_DEADZONE) * 100.0
    return sign * max(0.0, min(100.0, v))


class Imu:
    """Built-in tilt sensor for tilt-steering. poll() refreshes pitch/roll/bearing.
    FAKE simulates a gentle wobble so tilt mode renders headlessly.

    ok is False when the last good reading is older than IMU_STALE_SECS; pitch
    and roll are then zeroed so a failed sensor can never keep steering with a
    stale tilt. The GUI drops out of tilt mode when ok goes False."""

    def __init__(self, reader=None):
        self.present = False
        self.ok = False
        self.pitch = 0.0
        self.roll = 0.0
        self.bearing = 0.0
        self._fake = FAKE and reader is None
        self._reader = reader or _read_motion
        self._t0 = time.time()
        self._last_ok = 0.0
        if self._fake:
            self.present = True
        elif reader is not None:
            self.present = True
        else:
            self.present = _iio_find("accel") is not None

    def poll(self):
        now = time.monotonic()
        if self._fake:
            dt = time.time() - self._t0
            self.pitch = 20.0 * math.sin(dt * 0.9)
            self.roll = 16.0 * math.sin(dt * 0.6 + 1.0)
            self.bearing = (63.0 + 12.0 * math.sin(dt * 0.3)) % 360.0
            self.ok = True
            self._last_ok = now
            return
        m = self._reader()
        if m and all(isinstance(v, (int, float)) and math.isfinite(v) for v in m):
            self.pitch, self.roll, self.bearing = m
            self.ok = True
            self._last_ok = now
        elif now - self._last_ok > IMU_STALE_SECS:
            self.ok = False
            self.pitch = 0.0
            self.roll = 0.0


# ---------------------------------------------------------------- blocking helper (for the CLI)
def connect_blocking(timeout=14.0):
    """Start a Drone and wait until connected or failed. Returns the Drone.
    The caller must close() it. Used by the headless JSON CLI."""
    d = Drone()
    d.start()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        t = d.telem()
        if t["connected"] or t["status"] in ("error", "disconnected"):
            break
        time.sleep(0.2)
    return d
