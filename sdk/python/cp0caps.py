"""cp0caps.py -- shared peripheral detection / conflict registry for the CardputerZero.

One place that answers "what is attached right now, and does anything collide?" so
every app does plug-and-play the same way instead of re-probing privately (and so
the UI can refuse the GPIO14/15 brown-out *before* it happens). Pure detection: it
powers the Cap rails, probes, restores, and holds nothing open. Reuses the shared
SDK drivers (cc1101.Cc1101Raw, st25r.St25r3916) so detection can never drift from
the drivers the apps actually use.

    import cp0caps
    caps = cp0caps.detect()          # dict, see below
    if caps["cc1101"]: ...           # CC1101 sub-GHz cap answered on spidev0.1
    if caps["conflicts"]: warn(caps["conflicts"][0])

detect() keys:
  cc1101      bool   CC1101 answered VERSION 0x14 on /dev/spidev0.1
  st25r       bool   ST25R3916 NFC answered (spidev0.2 cap, or I2C-0x50 Unit)
  lora        bool   LoRa-1262 cap present: its PI4IOE5V6408 expander at I2C-1 0x43,
                     identified by its device-ID register (an M5 8Angle Unit also
                     sits at 0x43 and is not mistaken for it)
  spidev2     bool   the CS2/GPIO22 overlay is live -> /dev/spidev0.2 exists
  cap_mode    str    "nfc" (spidev0.2 up) | "lora" (GPIO22 free) -- current boot mode
  grove_mux   str    "uart" (G14/G15 on the Grove port) | "i2c" (G2/G3)
  unit_ir     bool   a gpio-ir overlay is bound to G14/G15 (Grove Unit IR enabled)
  conflicts   [str]  human-readable, highest-impact first

Grove I2C (grove_scan / grove_live / grove_safe / grove_bus): the Units the gear
and sensors apps name, by address (GROVE_UNITS) and, where parts share an
address, by their ID registers (groveunits.IDENTIFY, cached per address while it
keeps answering). Read the Grove notes below before
touching the port: the Grove mux can put a Unit on the keyboard's bus.

The GPIO14/15 story (why the brown-out happens): the CC1101 cap on the EXT header
uses G14 (RF_SW0) and G15 (GDO0); the Grove port's two signal pins ARE G14/G15 when
grove_mux is "uart". So a Grove UART/Unit-IR unit and the CC1101 cap fight over the
same two physical pins -- a hardware conflict no driver can fix. A Grove *I2C* sensor
is fine *if* grove_mux is flipped to "i2c" (G2/G3), which also frees G14/G15 for the
CC1101. The registry surfaces exactly this.
"""
import glob
import os
import time

_LED = "/sys/class/leds/%s/brightness"


def _led_read(name):
    try:
        return open(_LED % name).read().strip()
    except OSError:
        return None


def grove_mux():
    """'uart' (grove_fun LOW -> G14/G15 on the Grove connector) or 'i2c' (HIGH ->
    G2/G3). GPIO4 is the physical switch; the grove_fun LED owns it."""
    v = _led_read("grove_fun")
    if v is None:
        return "unknown"
    return "i2c" if v not in ("", "0") else "uart"


def _led_write(name, on):
    try:
        with open(_LED % name, "w") as f:
            f.write("1\n" if on else "0\n")
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- Grove I2C
# How the board wires the Grove port (schematic C154 V0.6.1, page "GROVE"):
#   * U34, a 2:1 analog switch, connects the two Grove signal pins either to
#     G15/G14 (UART, SEL low) or to G3/G2 = i2c-1 (SEL high). SEL is GPIO4 (the
#     grove_fun LED node, 100k pull-down). i2c-1 is THE board bus: keyboard 0x34,
#     power expander 0x4F, gauge 0x55, IMU, RTC, codec.
#   * The switch conducts whenever the GROVE_5V node is high (a FET on /EN fed
#     from that node), and the 5 V load switch has no output discharge: after
#     grove_5v_out=0 the node stays charged, so the switch stays ON. "5 V off"
#     therefore does NOT take a Unit off i2c-1; only SEL low does.
#   * An unpowered Unit (its pull-ups go to its own dead 3.3 V) on i2c-1 drags
#     SDA/SCL down: every board chip NACKs, the keyboard dies, and if it's there
#     at boot the expander and keyboard never probe.
#
# So the rules here:
#   1. SEL rests LOW. Nothing raises it except _sel_up(), which runs the full live
#      sequence: 5 V on, wait for the Unit to boot, precheck the Grove side, raise
#      SEL, verify the board chips still answer, drop SEL again if not.
#   2. "safe" = SEL low FIRST, then 5 V off.
#   3. If a separate Grove bus exists (i2c-gpio on G14/G15, the cp0_grove_i2c
#      overlay in the cardputer repo, system/grove/), Grove I2C uses that bus and
#      SEL never goes high at all: a Unit can't reach the keyboard bus in any
#      state. The route is "gpio" then, else "i2c1".
#   4. A root watchdog (cp0-grove-guard) drops SEL the moment the kernel logs an
#      i2c-1 error from a board chip. GPIO4 is a SoC pin, so that still works
#      while i2c-1 is dead.
#
# Modes (one owner at a time, like the SDR dongle): live (5 V + I2C on the
# active route), uart (5 V, G14/G15 as a UART: Grove GPS, Unit IR), safe (SEL
# low, 5 V off: the rest state). Apps that need uart (or want the port held)
# call grove_claim(owner, "uart") and grove_release() when done.
try:
    import groveunits as _gu
except Exception:  # noqa: BLE001 - an old SDK copy without it
    _gu = None

I2C1 = 1
GROVE_BUS = I2C1                                    # legacy name: the board bus
# The board's own chips on i2c-1 and the driver each binds (a missing one at
# boot = that chip didn't start).
ONBOARD_I2C = {0x10: "audio codec", 0x32: "RTC", 0x34: "keyboard controller", 0x4F: "power expander",
               0x55: "battery gauge", 0x68: "IMU"}
CAP_I2C = {0x43: "LoRa-1262 cap (IO expander)"}      # EXT cap chips on the same bus
# PI4IOE5V6408 reg 0x01 "Device ID & Control": bits 7:5 = manufacturer 0b101
# (datasheet; Zephyr's gpio_pi4ioe5v6408 checks the same field). Unverified on
# our cap. An M5 8Angle (MCU) at 0x43 answers reg 0xFF with its own address.
PI4IO_ID_REG, PI4IO_ID_MASK, PI4IO_ID_VAL = 0x01, 0xE0, 0xA0
PI4IO_NOT_IF_FF = 0x43
GROVE_UNITS = _gu.by_addr() if _gu else {}
ENV_ADDR, CO2_ADDR, LIGHT_ADDR = 0x77, 0x62, 0x23
CO_ADDRS = (0x75, 0x76, 0x78)
IDLE_MIN_BATT = 15                                  # % below which the idle 5 V stays off
UNIT_BOOT_S = 0.25                                  # 5 V on -> Unit ready
GROVE_OF_NAME = "cp0_grove_i2c"                     # the overlay's i2c-gpio node
_CLAIM_PATH = os.path.expanduser("~/.cache/cp0/grove.lock")
_CONF_PATH = os.path.expanduser("~/.config/cp0/grove.conf")
_claim = {"fd": None, "was": None}


def _conf(key, default=""):
    """grove.conf is key = value lines; CP0_GROVE_<KEY> in the env wins."""
    env = os.environ.get("CP0_GROVE_" + key.upper())
    if env is not None:
        return env
    try:
        for ln in open(_CONF_PATH):
            k, _, v = ln.partition("=")
            if k.strip() == key:
                return v.split("#", 1)[0].strip()
    except OSError:
        pass
    return default


def gpio_bus():
    """The bus number of the separate Grove bus (i2c-gpio on G14/G15), or None."""
    for p in glob.glob("/sys/bus/i2c/devices/i2c-*"):
        try:
            node = os.path.realpath(os.path.join(p, "of_node"))
        except OSError:
            continue
        if GROVE_OF_NAME in os.path.basename(node):
            try:
                return int(p.rsplit("-", 1)[1])
            except ValueError:
                pass
    return None


_EXT_CACHE = {"t": 0.0, "v": ""}


def _ext_uart_in_use():
    """An EXT cap that drives G14/G15 is powered (LoRa-1262 GPS, CC1101 RF_SW0/
    GDO0): then G14/G15 can't carry a Grove bus. Cheap: the ext 5 V bit plus the
    LoRa cap's expander or the gear cap cache (kept 10 s)."""
    if _led_read("ext_5v_out") in (None, "", "0"):
        return ""
    if time.time() - _EXT_CACHE["t"] < 10:
        return _EXT_CACHE["v"]
    _EXT_CACHE["v"], _EXT_CACHE["t"] = _ext_uart_probe(), time.time()
    return _EXT_CACHE["v"]


def _ext_uart_probe():
    if lora_cap_present():
        return "the LoRa cap (its GPS uses G14/G15)"
    try:
        import json
        rt = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid()
        c = json.load(open(os.path.join(rt, "cp0-gear-caps.json")))
        if (c.get("caps") or c).get("cc1101"):
            return "the CC1101 cap (it uses G14/G15)"
    except (OSError, ValueError, AttributeError):
        pass
    return ""


def grove_route():
    """("gpio", bus, "") when the separate Grove bus exists and G14/G15 are free,
    else ("i2c1", 1, why). grove.conf `route = auto|gpio|i2c1` overrides."""
    want = _conf("route", "auto")
    gb = gpio_bus()
    if want == "i2c1" or gb is None:
        return "i2c1", I2C1, ("route = i2c1 in grove.conf" if want == "i2c1" else "no separate Grove bus loaded")
    busy = _ext_uart_in_use()
    if busy and want != "gpio":
        return "i2c1", I2C1, busy
    return "gpio", gb, ""


def grove_bus():
    """The bus number Grove Units are on right now (for SMBus(...))."""
    return grove_route()[1]


def grove_state():
    """{"mux": "i2c"|"uart"|"unknown", "power": True|False|None, "route", "bus"}."""
    p = _led_read("grove_5v_out")
    route, bus, _ = grove_route()
    return {"mux": grove_mux(), "power": None if p is None else p not in ("", "0"),
            "route": route, "bus": bus}


def grove_mode():
    """'i2c' (live: Units powered and on a bus) | 'uart' | 'safe' (5 V off) |
    'missing' (no switch nodes)."""
    st = grove_state()
    if st["mux"] == "unknown" or st["power"] is None:
        return "missing"
    if not st["power"]:
        return "safe"
    if st["mux"] == "i2c" or (st["route"] == "gpio" and not grove_holder_mode("uart")):
        return "i2c"
    return "uart"


def _sel_down():
    return _led_write("grove_fun", False)


def _pins(pins):
    """{pin: (func, pull, level)} from `pinctrl get`, or {}."""
    import re
    import subprocess
    try:
        out = subprocess.run(["pinctrl", "get", ",".join(map(str, pins))],
                             capture_output=True, text=True, timeout=2).stdout
    except Exception:  # noqa: BLE001
        return {}
    res = {}
    for ln in out.splitlines():               # "14: op -- -- | lo // ..." / " 2: a0    pu | hi"
        m = re.match(r"\s*(\d+):\s*(\S+)\s+(?:(d[hl]|--)\s+)?(\S+)?\s*\|\s*(hi|lo)", ln)
        if m:
            res[int(m.group(1))] = (m.group(2), m.group(4) or "--", m.group(5))
    return res


def _pinctrl(*args):
    import subprocess
    try:
        subprocess.run(["pinctrl", "set"] + [str(a) for a in args], capture_output=True, timeout=2)
    except Exception:  # noqa: BLE001
        pass


def _board_bus_ok():
    """i2c-1 is not wedged: SDA and SCL high. A bad or unpowered Grove Unit on the
    bus holds them low -- the freeze condition we guard against. Read from pinctrl
    (the pin-state registers), NEVER a bus transaction: a register read of the
    kernel-owned keyboard chip races the IMU's continuous i2c-1 sampling and fails
    intermittently (that false "unhealthy" is what dropped the Grove and read
    null). pinctrl touches no bus, so there is no race. None (can't read) = ok."""
    ln = i2c_lines()
    if ln is None:
        return True
    return bool(ln["sda"] and ln["scl"])


def _sel_up():
    """The ONLY way SEL goes high (Grove on i2c-1). 5 V on first so a Unit is
    powered, then raise SEL and immediately check i2c-1 isn't held low. A bad or
    unpowered Unit that drags the bus down is caught in a few ms (SEL back down,
    bus unstuck). Returns "" or why it backed out (SEL low again). No G14/G15
    precheck: a powered I2C Unit only pulls one of those lines high through the
    mux, so "both high" wrongly rejected it; the post-SEL line check plus the
    kmsg guard are the real safety, and they never race the bus."""
    if grove_mux() != "i2c":
        _led_write("grove_5v_out", True)
        time.sleep(UNIT_BOOT_S)
        _led_write("grove_fun", True)
        time.sleep(0.01)
    if not _board_bus_ok():
        _sel_down()
        time.sleep(0.02)
        i2c_unstick()
        return "the Grove Unit pulled the keyboard bus down: Grove taken off the bus, unplug it"
    return ""


def grove_set(mux=None, power=None):
    """Compatibility: mux "i2c" goes through grove_live() (the safe sequence),
    "uart" drops SEL; power False = grove_safe(). Returns grove_state()."""
    if mux == "i2c":
        grove_live()
    elif mux == "uart":
        _sel_down()
        if power:
            _led_write("grove_5v_out", True)
    if power is False:
        grove_safe()
    elif power and mux is None:
        _led_write("grove_5v_out", True)
    return grove_state()


def grove_live():
    """Units powered and readable on the active route. -> {"ok", "route", "bus",
    "note"}. gpio route: SEL stays low, 5 V on. i2c1 route: _sel_up()."""
    route, bus, why = grove_route()
    if route == "gpio":
        _sel_down()
        if _led_read("grove_5v_out") in ("", "0"):
            _led_write("grove_5v_out", True)
            time.sleep(UNIT_BOOT_S)
        return {"ok": True, "route": route, "bus": bus, "note": ""}
    note = _sel_up()
    return {"ok": not note, "route": route, "bus": bus, "note": note}


def grove_safe():
    """Safe to plug: SEL low first (Grove off i2c-1), then 5 V off."""
    _sel_down()
    time.sleep(0.005)
    _led_write("grove_5v_out", False)
    return grove_state()


def grove_uart():
    """G14/G15 as a UART on the Grove pins, 5 V on (Grove GPS, Unit IR). Hands
    the pins back to ttyS0 if the Grove bus had them."""
    _sel_down()
    _led_write("grove_5v_out", True)
    if gpio_bus() is not None:
        _pinctrl("14,15", "a5", "pn")                 # mini-UART TXD1/RXD1
    return grove_state()


def grove_holder():
    """Who holds the Grove claim, or None."""
    import fcntl
    try:
        fd = os.open(_CLAIM_PATH, os.O_RDWR)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return None
    except OSError:
        return os.read(fd, 64).decode(errors="replace").strip() or "another app"
    finally:
        os.close(fd)


def grove_holder_mode(mode):
    """True if someone else holds the claim in `mode`."""
    h = grove_holder()
    return bool(h) and h.endswith("(%s)" % mode)


def grove_claim(owner, mode="uart"):
    """Take the Grove port for `owner` in `mode` ("uart", "i2c" or "safe").
    None when it's yours, else the holder's name. Held until grove_release() or
    until this process exits (a crashed app never keeps it); release() puts the
    rest state back. Fails open if the lock file can't be made."""
    import fcntl
    if _claim["fd"] is not None:
        _apply(mode)
        return None
    try:
        os.makedirs(os.path.dirname(_CLAIM_PATH), exist_ok=True)
        fd = os.open(_CLAIM_PATH, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        _apply(mode)
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            return os.read(fd, 64).decode(errors="replace").strip() or "another app"
        finally:
            os.close(fd)
    name = ("%s (%s)" % (owner, mode)).encode()[:64]
    os.pwrite(fd, name, 0)
    os.ftruncate(fd, len(name))
    _claim["fd"], _claim["was"] = fd, grove_state()
    _apply(mode)
    return None


def grove_release():
    """Give the port back and put the rest state back (grove_idle)."""
    fd = _claim["fd"]
    if fd is None:
        return
    try:
        os.ftruncate(fd, 0)
        os.close(fd)
    except OSError:
        pass
    _claim["fd"] = None
    grove_idle()


def _apply(mode):
    if mode == "uart":
        grove_uart()
    elif mode == "safe":
        grove_safe()
    else:
        grove_live()


def _battery_ok():
    """(ok, why). Charging, or at least IDLE_MIN_BATT %; unreadable = not ok."""
    b = "/sys/class/power_supply/bq27220-0/"
    try:
        cap = int(open(b + "capacity").read().strip())
        st = open(b + "status").read().strip()
    except (OSError, ValueError):
        return False, "battery gauge not answering"
    lim = int(os.environ.get("CP0_GROVE_IDLE_MIN_BATT", IDLE_MIN_BATT))
    if st == "Charging" or cap >= lim:
        return True, ""
    return False, "battery %d%% (< %d%%)" % (cap, lim)


def grove_idle():
    """The rest state when nobody holds the port. With the separate Grove bus it
    is live (5 V on, SEL low: plug a Unit in any time) if the board booted fine
    and the battery is OK. Without it, it is safe (SEL low, 5 V off): Units are
    only put on i2c-1 by an explicit grove_live(). -> {"mode", "why"}."""
    holder = grove_holder()
    if holder:
        return {"mode": grove_mode(), "why": "held by " + holder}
    route, _, rwhy = grove_route()
    if route != "gpio":
        grove_safe()
        return {"mode": grove_mode(), "why": rwhy}
    bad = i2c_selfcheck()
    if bad["missing"]:
        grove_safe()
        return {"mode": grove_mode(), "why": bad["message"]}
    ok, why = _battery_ok()
    if not ok:
        grove_safe()
        return {"mode": grove_mode(), "why": why}
    if unit_ir_active():
        return {"mode": grove_mode(), "why": "a Unit IR overlay uses the Grove pins"}
    grove_live()
    return {"mode": grove_mode(), "why": ""}


# ---------------------------------------------------------------- i2c-1 health
def i2c_selfcheck(bus=I2C1):
    """Did the board's own I2C chips start? {"missing": [names], "message": str}.
    The keyboard controller (0x34) and the power expander (0x4F, it owns the
    rail switches) missing at boot means the bus was held or browned out while
    they probed: usually an add-on on the shared lines."""
    bound = {a for a in _bound_addrs(bus)
             if os.path.exists("/sys/bus/i2c/devices/%d-%04x/driver" % (bus, a))}
    missing = [n for a, n in ONBOARD_I2C.items() if a not in bound]
    msg = ""
    if {0x34, 0x4F} - bound:
        msg = ("keyboard controller and power expander didn't start: unplug Grove/cap and power-cycle"
               if not ({0x34, 0x4F} & bound) else
               "%s didn't start: unplug Grove/cap and power-cycle" % ", ".join(
                   ONBOARD_I2C[a] for a in (0x34, 0x4F) if a not in bound))
    elif missing:
        msg = "%s didn't start" % ", ".join(missing)
    return {"missing": missing, "message": msg}


def i2c_lines(pins=(2, 3)):
    """{"sda": 0|1, "scl": 0|1} of a bus's pins (default i2c-1: GPIO2/3), or
    None. Idle I2C lines sit high; one held low = a stuck bus."""
    lv = _pins(pins)
    if len(lv) < 2:
        return None
    return {"sda": int(lv[pins[0]][2] == "hi"), "scl": int(lv[pins[1]][2] == "hi")}


def i2c_stuck(lines=None):
    """'' if i2c-1 looks free, else a plain hint naming the likely add-on."""
    ln = lines if lines is not None else i2c_lines()
    if not ln or (ln["sda"] and ln["scl"]):
        return ""
    held = " and ".join(n.upper() for n in ("sda", "scl") if not ln[n])
    who = "the Grove Unit" if grove_mux() == "i2c" else "the EXT cap"
    return "i2c-1 %s held low: probably %s; unplug it" % (held, who)


def i2c_unstick():
    """SDA held low after the Grove came off = a board chip stuck mid-byte. Clock
    SCL nine times and send a STOP by hand (GPIO2/3), then hand the pins back to
    the I2C controller. True if the lines are high afterwards."""
    ln = i2c_lines()
    if not ln or (ln["sda"] and ln["scl"]):
        return True
    if not ln["scl"]:
        return False                                  # SCL held: nothing a master can do
    _pinctrl(2, "ip", "pn")
    _pinctrl(3, "op", "dh")
    for _ in range(9):
        _pinctrl(3, "dl")
        _pinctrl(3, "dh")
    _pinctrl(2, "op", "dl")                           # STOP: SDA low -> high while SCL high
    _pinctrl(2, "dh")
    _pinctrl("2,3", "a0", "pn")
    ln = i2c_lines()
    return bool(ln and ln["sda"] and ln["scl"])


def grove_recover():
    """A Grove Unit hung its bus. i2c1 route: SEL low (Grove off the board bus),
    unstick i2c-1, power-cycle the Unit, run the live sequence again (which backs
    out by itself if it's still bad). gpio route: power-cycle the Unit only.
    -> {"ok", "note"}."""
    route, _, _ = grove_route()
    _sel_down()
    time.sleep(0.02)
    if route == "i2c1" and i2c_stuck():
        if not i2c_unstick():
            return {"ok": False, "note": i2c_stuck() + " (not the Grove Unit: it's off the bus)"}
    _led_write("grove_5v_out", False)
    time.sleep(0.4)
    r = grove_live()
    if not r["ok"]:
        grove_safe()
        return {"ok": False, "note": r["note"] or "the Grove Unit holds the bus: Grove switched off, unplug it"}
    return {"ok": True, "note": ""}


def _bound_addrs(bus):
    out = set()
    for p in glob.glob("/sys/bus/i2c/devices/%d-00*" % bus):
        try:
            out.add(int(p.rsplit("-", 1)[1], 16))
        except ValueError:
            pass
    return out


def _skip(bus):
    """Addresses a Grove scan never touches: kernel-bound ones and, on i2c-1,
    the board's chips plus the LoRa cap's expander (0x43 stays in when it
    isn't the expander, so an 8Angle Unit there can still be found)."""
    s = _bound_addrs(bus)
    if bus == I2C1:
        s |= set(ONBOARD_I2C)
        if 0x43 in s or lora_cap_present():
            s |= set(CAP_I2C)
    return s


skip_addrs = _skip


# Identification cache: {addr: key or None} for the addresses that answered on
# the last scan/poll of `bus`. An address is identified once when it appears
# and forgotten when it stops answering, so the ID reads (and the PaHub mask
# check) don't run on every cheap poll.
_IDS = {"bus": None, "ids": {}}


def _identify(b, bus, found):
    """Refresh _IDS for `found` on the open SMBus `b`. -> {addr: key}."""
    if _gu is None:
        return {}
    if _IDS["bus"] != bus:
        _IDS["bus"], _IDS["ids"] = bus, {}
    ids = _IDS["ids"]
    for a in list(ids):
        if a not in found:
            del ids[a]
    for a in sorted(found):
        if a not in ids:
            try:
                ids[a] = _gu.identify(b, a, found)
            except Exception:  # noqa: BLE001 - a probe must never kill a scan
                ids[a] = GROVE_UNITS.get(a, (None,))[0]
    return dict(ids)


# ---------------------------------------------------------------- Grove scans
def grove_poll(bus=None):
    """The cheap look for open apps: one read per KNOWN Grove address, no mux
    or power changes, nothing unless the port is live. -> {addr, ...}"""
    if grove_mode() != "i2c":
        return set()
    bus = grove_bus() if bus is None else bus
    if bus == I2C1 and grove_mux() != "i2c":
        return set()
    try:
        from smbus2 import SMBus
    except Exception:  # noqa: BLE001
        return set()
    found = set()
    skip = _skip(bus)
    try:
        with SMBus(bus) as b:
            for a in GROVE_UNITS:
                if a in skip:
                    continue
                try:
                    b.read_byte(a)
                    found.add(a)
                except OSError:
                    pass
            _identify(b, bus, found)
    except Exception:  # noqa: BLE001
        pass
    return found


def units_for(found, ids=None):
    """[{"addr","key","unit","what","use"}] for a set of answering addresses,
    one line per Unit. Shared addresses are named by `ids` ({addr: key} from
    groveunits.identify_all), else by the last scan/poll's identification,
    else by address. Unknown addresses -> "unknown device at 0x..", an address
    whose ID registers matched nothing -> "unidentified device at 0x..". """
    out, fs = [], set(found)
    ids = dict(_IDS["ids"]) if ids is None else ids
    combos = _gu.combo_names(ids) if _gu else {}
    for a in sorted(fs):
        u = GROVE_UNITS.get(a)
        if a in ids:
            e = _gu.entry(ids[a]) if (_gu and ids[a]) else None
            if e is None:
                out.append({"addr": "0x%02x" % a, "key": "unknown", "unit": "unidentified device at 0x%02x" % a,
                            "what": "could be: " + ", ".join(_gu.candidates(a) if _gu else []), "use": ""})
                continue
            key, unit, what, use = e["key"], e["unit"], e["what"], e["use"]
        elif u:
            key, unit, what, use = u
        else:
            out.append({"addr": "0x%02x" % a, "key": "unknown", "unit": "unknown device at 0x%02x" % a,
                        "what": "no entry in groveunits.py", "use": ""})
            continue
        if key == "meter_eeprom" and a in combos:
            continue                                          # part of the AMeter/VMeter line
        if a in combos:
            unit = "%s: %s" % (combos[a], unit)
        if any(x["key"] == key for x in out):
            continue                                          # one line per Unit
        out.append({"addr": "0x%02x" % a, "key": key, "unit": unit, "what": what, "use": use})
    return out


def grove_scan(bus=None, restore=True):
    """Which Grove I2C Units answer right now. Makes the port live for the scan
    (grove_live: the safe sequence) if it wasn't and, with restore=True, puts
    the rest state back after. Leaves the port alone while another app holds it
    in UART mode or a Unit IR overlay owns the pins. Reads one byte per address
    (0x08-0x77), skipping kernel-bound, on-board and cap addresses. A hung bus
    is recovered once (grove_recover).

    -> {"units": [{"addr","key","unit","what","use"}] (unknown addresses
        included as "unknown device at 0x.."), "unknown": ["0x5a"],
        "was": grove_state() before, "route", "bus", "skipped": reason or "",
        "note": ""}"""
    out = {"units": [], "unknown": [], "was": grove_state(), "skipped": "", "note": ""}
    out["route"], out["bus"] = out["was"]["route"], out["was"]["bus"]
    if out["was"]["mux"] == "unknown":
        out["skipped"] = "the Grove switches are missing (power expander not answering)"
        return out
    holder = grove_holder()
    if holder and grove_mode() != "i2c":
        out["skipped"] = "Grove is in use by " + holder
        return out
    if unit_ir_active():
        out["skipped"] = "Grove is in UART mode for a Unit IR"
        return out
    try:
        from smbus2 import SMBus
    except Exception:  # noqa: BLE001
        out["skipped"] = "no smbus2"
        return out
    was = out["was"]
    changed = grove_mode() != "i2c"
    if changed:
        r = grove_live()
        if not r["ok"]:
            grove_safe()
            out["note"] = r["note"]
            if "nothing powered" in r["note"]:
                out["note"] = ""                      # the normal empty port
            return out
    bus = grove_bus() if bus is None else bus
    skip = _skip(bus)

    low = sorted(a for a in GROVE_UNITS if a < 0x08)  # below the usual sweep: AS3935 at 0x03

    def sweep():
        hits, timeouts = [], 0
        with SMBus(bus) as b:
            for a in low + list(range(0x08, 0x78)):
                if a in skip:
                    continue
                try:
                    b.read_byte(a)
                    hits.append(a)
                except OSError as e:
                    if e.errno == 110:                # ETIMEDOUT: the bus, not a NACK
                        timeouts += 1
                        if timeouts >= 3:
                            break
            if not timeouts:
                _identify(b, bus, set(hits))
        return hits, timeouts

    found = []
    try:
        found, timeouts = sweep()
        if timeouts or (bus == I2C1 and i2c_stuck()):
            r = grove_recover()
            if r["ok"]:
                found, timeouts = sweep()
                out["note"] = "the Grove bus hung and was reset"
            else:
                out["note"] = r["note"]
                found = []
                restore = False                       # recover() left it safe on purpose
    except Exception as e:  # noqa: BLE001
        out["skipped"] = "i2c-%d: %s" % (bus, e)
    finally:
        if changed and restore:
            if was["power"]:
                _sel_down()                           # back to 5 V on, SEL low
            else:
                grove_safe()
    out["units"] = units_for(found)
    out["unknown"] = [u["addr"] for u in out["units"] if u["key"] == "unknown"]
    return out


def _gpio_consumers():
    """Map BCM offset -> consumer label from libgpiod, best-effort. Used to spot a
    gpio-ir overlay holding G14/G15 and the spi CS lines."""
    out = {}
    try:
        import gpiod
        try:
            lines = gpiod.request_lines  # v2 presence check
            chip = "/dev/gpiochip0"
            info = gpiod.Chip(chip)
            for off in range(info.get_info().num_lines):
                li = info.get_line_info(off)
                out[off] = li.consumer or ""
            info.close()
        except Exception:  # noqa: BLE001 - fall through to v1
            c = gpiod.Chip("/dev/gpiochip0")
            for off in range(c.num_lines()):
                out[off] = (c.get_line(off).consumer() or "")
            c.close()
    except Exception:  # noqa: BLE001
        pass
    return out


def unit_ir_active(consumers=None):
    """True if a gpio-ir / gpio-ir-tx overlay is bound to G14 or G15 (the Grove
    Unit IR). Detected by lirc rc-core nodes reporting GPIO14/15, or by a gpio-ir
    consumer on those lines."""
    # rc-core path: /sys/class/rc/rc*/device/of_node/... exposes gpios; cheap proxy
    # is the gpio consumer label from the overlay.
    cons = consumers if consumers is not None else _gpio_consumers()
    for off in (14, 15):
        if "ir" in (cons.get(off, "") or "").lower():
            return True
    return False


def _i2c_present(busnum, addr):
    try:
        from smbus2 import SMBus
        with SMBus(busnum) as bus:
            bus.read_byte(addr)
        return True
    except Exception:  # noqa: BLE001
        return False


def cc1101_present():
    """Open the shared CC1101 driver, keep its liveness result, close. True iff the
    chip answered VERSION 0x14 on spidev0.1 (the driver sets ext_usb_gpio_fun=0 and
    clears SPI_NO_CS itself, so this is the authoritative probe)."""
    if os.environ.get("CP0_HEADLESS") == "1" and os.environ.get("CP0_REAL") != "1":
        return False
    try:
        import cc1101
    except Exception:  # noqa: BLE001
        return False
    r = cc1101.Cc1101Raw()
    try:
        r.open()
        return bool(r.ok)
    except Exception:  # noqa: BLE001
        return False
    finally:
        try:
            r.close()
        except Exception:  # noqa: BLE001
            pass


def st25r_present():
    """True iff the ST25R3916 NFC reader answers -- on the SPI cap (spidev0.2) or
    the I2C Unit (0x50). Uses the shared st25r driver."""
    if os.environ.get("CP0_HEADLESS") == "1" and os.environ.get("CP0_REAL") != "1":
        return False
    try:
        import st25r
    except Exception:  # noqa: BLE001
        return False
    # SPI cap first (the combo cap), then the Grove/USB I2C Unit.
    if os.path.exists(getattr(st25r, "SPI_DEV_PATH", "/dev/spidev0.2")):
        r = st25r.St25r3916()
        try:
            if r.open():
                return True
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                r.close()
            except Exception:  # noqa: BLE001
                pass
    try:
        u = st25r.open_unit()
        if u:
            u.close()
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


_LORA_CACHE = {"t": 0.0, "v": False}


def _is_pi4io(b, addr=0x43):
    """Reads only: the PI4IOE5V6408 device-ID field, and reg 0xFF must not
    echo 0x43 the way an 8Angle's MCU does."""
    try:
        if (b.read_byte_data(addr, PI4IO_ID_REG) & PI4IO_ID_MASK) != PI4IO_ID_VAL:
            return False
    except OSError:
        return False
    try:
        return b.read_byte_data(addr, 0xFF) != PI4IO_NOT_IF_FF
    except OSError:
        return True                                   # the expander may NAK past its register map


def lora_cap_present(bus=None):
    """The LoRa-1262 cap: its PI4IOE5V6408 at i2c-1 0x43, by device ID, not an
    M5 8Angle Unit at the same address. A kernel driver bound to 1-0043 counts
    as the cap. Cached 10 s. `bus` = an open SMBus (tests); None = i2c-1."""
    if bus is not None:
        return _is_pi4io(bus)
    if os.path.exists("/sys/bus/i2c/devices/1-0043/driver"):
        return True
    if time.time() - _LORA_CACHE["t"] < 10:
        return _LORA_CACHE["v"]
    v = False
    try:
        from smbus2 import SMBus
        with SMBus(I2C1) as b:
            v = _is_pi4io(b)
    except Exception:  # noqa: BLE001
        v = False
    _LORA_CACHE["v"], _LORA_CACHE["t"] = v, time.time()
    return v


def detect(probe_radios=True):
    """Full snapshot. Set probe_radios=False to skip the SPI chip probes (just the
    cheap sysfs/i2c/gpio facts) when you only need the mode/conflict view."""
    spidev2 = os.path.exists("/dev/spidev0.2")
    mux = grove_mux()
    cons = _gpio_consumers()
    unit_ir = unit_ir_active(cons)
    lora = lora_cap_present()
    caps = {
        "spidev2": spidev2,
        "cap_mode": "nfc" if spidev2 else "lora",
        "grove_mux": mux,
        "unit_ir": unit_ir,
        "lora": lora,
        "cc1101": cc1101_present() if probe_radios else None,
        "st25r": (st25r_present() if (probe_radios and spidev2) else (False if probe_radios else None)),
    }
    caps["conflicts"] = _conflicts(caps)
    return caps


def _conflicts(caps):
    out = []
    # The brown-out: EXT cap wants G14/G15; a Grove UART/Unit-IR unit also sits on
    # G14/G15 when the mux is UART. If a CC1101 cap is detected (or the Unit-IR
    # overlay is loaded) with the mux in UART, warn.
    cc = caps.get("cc1101")
    if caps.get("unit_ir"):
        out.append("Grove Unit IR holds GPIO14/15 -- CC1101 GDO0(G15)/RF_SW0(G14) are "
                   "blocked: sub-GHz capture/replay and antenna-select cannot run. "
                   "These two cannot work at once (shared pins); use the built-in IR "
                   "(G12/G13) to keep the CC1101.")
    elif cc and caps.get("grove_mux") == "uart":
        out.append("CC1101 cap is live and the Grove mux is UART (G14/G15). Do NOT "
                   "attach a Grove UART/IR unit -- it collides with CC1101 GDO0/RF_SW0 "
                   "(the brown-out). A Grove I2C sensor is OK only with grove_fun=1.")
    if caps.get("lora") and caps.get("spidev2"):
        out.append("LoRa cap detected but spidev0.2 (NFC/GPIO22) is enabled -- GPIO22 "
                   "is taken by SPI CS2; run `cp0-cap-mode lora` to free it.")
    return out


def _main(argv):
    """python3 -m cp0caps                      detect() as JSON
       python3 -m cp0caps grove [state|live|safe|uart|idle|scan]
    The one entry point for scripts that need the Grove port: never write
    grove_fun yourself (see the Grove notes above)."""
    import json
    if argv[:1] == ["grove"]:
        cmd = (argv[1:] or ["state"])[0]
        fn = {"live": grove_live, "safe": grove_safe, "uart": grove_uart, "idle": grove_idle,
              "scan": grove_scan, "state": grove_state}.get(cmd)
        if fn is None:
            print(_main.__doc__)
            return 2
        r = fn()
        print(json.dumps(r if isinstance(r, dict) else {"result": r}))
        return 0 if not isinstance(r, dict) or r.get("ok", True) else 1
    print(json.dumps(detect(probe_radios=os.environ.get("CP0_REAL") == "1"), indent=2))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_main(sys.argv[1:]))
