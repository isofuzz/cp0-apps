"""nrf52840 backend: a clean, UI-free driver for the nRF52840 USB dongle.

This module imports NO cp0 / UI code. It detects the dongle, tracks which
firmware (mode) is currently flashed, parses each tool's USB-serial output into
plain data objects, yields capture events, AND (for the firmwares that can TX)
drives their active/attack side -- all with a FAKE source so everything previews
with no hardware. It is deliberately importable from other apps.

Each mode exposes the FULL capability its firmware gives, not just capture:

    mode "esb"    LOGITacker   -> capture_esb() (sniff) + EsbTool/inject() (TX:
                                  keystroke injection, active/passive enum,
                                  forced pairing, device store, CLI escape hatch)
    mode "ble"    Sniffle      -> capture_ble() only -- Sniffle is a *sniffer*,
                                  RX-only BY FIRMWARE; BLE injection/hijack is a
                                  separate firmware (InjectaBLE, mode "ble_hijack")
    mode "zigbee" nRF Sniffer  -> capture_dot15() only -- also a sniffer, RX-only
                                  BY FIRMWARE; TX/coordinator is "zigbee_coord"
    mode "ble_hijack"  InjectaBLE    -> genuine future-firmware stub (not built)
    mode "zigbee_coord" zigpy/ZBOSS  -> genuine future-firmware stub (not built)

So "RX-only" on ble/zigbee is a property of that firmware, not a cap we impose;
the active counterparts are separate modes that are honestly not-yet-implemented.

=============================================================================
The concept: one firmware at a time
=============================================================================
The nRF52840 USB dongle is a *flashable* multi-tool. It runs exactly ONE
firmware image at a time, and which tool you can use depends on what is flashed:

    mode "esb"    -> LOGITacker firmware   -> ESB / MouseJack (kbd/mouse sniff + inject)
    mode "ble"    -> Sniffle firmware      -> BLE advert/connection sniffing
    mode "zigbee" -> nRF Sniffer 802.15.4  -> Zigbee/802.15.4 capture -> pcap
    mode "ble_hijack"   -> InjectaBLE       (future / stub)
    mode "zigbee_coord" -> zigpy / ZBOSS    (future / stub)

So the flashed mode is a *mode of the whole dongle*, persisted in state.json
(we record what we flashed; the dongle can't be reliably re-probed for it).

=============================================================================
Consumer pattern (why this is UI-free and importable)
=============================================================================
This now lives in the shared SDK dir (apps/sdk/python/nrf52840.py, beside
cc1101.py) so any app can consume the capture without owning the dongle UI.
Import it the way subghz imports cc1101 (path-insert apps/sdk/python, then
`import nrf52840`). The intended shape:

    import nrf52840 as nrf
    st = nrf.detect()
    if st.present and nrf.mode() == "ble":
        for adv in nrf.capture_ble(cancel=ev):      # BleAdv objects
            ...                                       # e.g. wardrive GPS-tags each

  * wardrive  -> GPS-tag capture_ble() / capture_dot15() events
  * btradar   -> consume capture_ble() as another BLE source
  * jacker    -> consume capture_esb() (the USB-dongle sibling of its nRF24 SPI
                 path) AND inject() (prefers LOGITacker over the nRF24 cap for TX)

Each capture generator yields the SAME data shape whether real or FAKE, so a
consumer never branches on hardware presence beyond detect()/mode().

=============================================================================
HARDWARE / FIRMWARE dependent (needs the dongle to verify) -- flagged inline:
=============================================================================
  * detection     (which /dev/ttyACM*, which VID/PID, the DFU volume mount path)
  * every real serial parse below (the FAKE samples are faithful to the sourced
    formats, but the live byte alignment / extra log lines must be confirmed)
  * ESB/LOGITacker active side (EsbTool / inject()): the real write of each CLI
    command to the dongle, and parsing each command's reply, are UNVERIFIED --
    the command tokens are sourced from LOGITacker's README, the live effect and
    reply framing need the dongle. The FAKE path simulates a plausible result.
  * flashing itself lives in firmware.py and is entirely unverified
"""
import glob
import os
import re
import struct
import time

# --- FAKE gate (no cp0 import; matches the other apps' env contract) ---------
# Headless preview / `cp0-app test` set CP0_HEADLESS=1. CP0_REAL=1 forces the
# real paths on-device even when headless (CLI use); CP0_NRF_FAKE=1 forces fake.
HEADLESS = os.environ.get("CP0_HEADLESS") == "1"
FAKE = (HEADLESS and os.environ.get("CP0_REAL") != "1") or os.environ.get("CP0_NRF_FAKE") == "1"

# Testability hook (consumers' fallback path): CP0_NRF_ABSENT=1 forces detect()
# to report the dongle as NOT present, even under FAKE. This exists so a consumer
# app's "no dongle -> use my own source" branch is reachable headlessly (FAKE
# otherwise always reports a present sample dongle). It never fabricates hardware;
# it only hides it.
ABSENT = os.environ.get("CP0_NRF_ABSENT") == "1"

# nRF52840 USB dongle identifiers (Nordic). The nRF Sniffer firmware enumerates
# as Nordic's VID/PID; LOGITacker / Sniffle builds differ per board, so detection
# also accepts any ttyACM. NEEDS ON-DEVICE VERIFICATION per board.
NORDIC_VID = 0x1915
SNIFFER_PID = 0x154B             # nRF Sniffer 802.15.4 app (sourced from Nordic script)
PORT_GLOBS = ("/dev/ttyACM*", "/dev/ttyUSB*")

# DFU / bootloader removable volume carries an INFO_UF2.TXT (UF2 bootloaders) or
# is the Open DFU serial bootloader port. Mount roots differ by OS/distro.
UF2_MARKERS = ("INFO_UF2.TXT",)
VOLUME_ROOTS = ("/media", "/run/media", "/mnt", "/Volumes")

DATA_DIR = os.path.expanduser(os.environ.get("CP0_NRF52840_DATA", "~/apps/nrf52840/data"))
STATE_PATH = os.path.join(DATA_DIR, "state.json")

# 802.15.4 2.4 GHz channels and the standard frequency map (2405 + 5*(ch-11)).
DOT15_CHANNELS = list(range(11, 27))
def dot15_mhz(ch):
    return 2405 + 5 * (ch - 11)


# ================================================================ mode registry
# One entry per selectable dongle mode. tool/repo are what gets flashed; viewer
# is the UI screen key; ready=False means stretch/stub (no viewer logic yet).
MODES = [
    {"key": "esb", "label": "ESB / MouseJack", "tool": "LOGITacker",
     "repo": "RoganDawes/LOGITacker", "viewer": "esb", "ready": True,
     "blurb": "sniff wireless kbd/mouse dongles + inject keystrokes"},
    {"key": "ble", "label": "BLE sniff", "tool": "Sniffle",
     "repo": "nccgroup/Sniffle", "viewer": "ble", "ready": True,
     "blurb": "sniff BLE adverts + connections"},
    {"key": "zigbee", "label": "Zigbee / 802.15.4", "tool": "nRF Sniffer 802.15.4",
     "repo": "NordicSemiconductor/nRF-Sniffer-for-802.15.4", "viewer": "zigbee",
     "ready": True, "blurb": "capture 802.15.4 -> pcap for Wireshark"},
    {"key": "ble_hijack", "label": "BLE hijack", "tool": "InjectaBLE",
     "repo": "decoded-fr/InjectaBLE", "viewer": "stub", "ready": False,
     "blurb": "hijack an active BLE connection (future)"},
    {"key": "zigbee_coord", "label": "Zigbee coordinator", "tool": "zigpy / ZBOSS",
     "repo": "zigpy/zigpy", "viewer": "stub", "ready": False,
     "blurb": "act as a Zigbee coordinator (future)"},
]
MODE_BY_KEY = {m["key"]: m for m in MODES}


def mode_info(key):
    return MODE_BY_KEY.get(key)


# ================================================================ persisted mode
def _read_state():
    try:
        import json
        with open(STATE_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_state(d):
    try:
        import json
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(d, f)
        os.replace(tmp, STATE_PATH)
    except OSError:
        pass


def mode():
    """The currently-flashed mode key, or None if never flashed / unknown.

    This is what we recorded at flash time; the dongle is not re-probed (the
    different firmwares have no common identity query we trust). In FAKE mode a
    sample mode is returned so the viewers preview."""
    st = _read_state()
    m = st.get("mode")
    if m in MODE_BY_KEY:
        return m
    return "ble" if FAKE else None


def set_mode(key, extra=None):
    """Record that `key` is now flashed (called by the flash step)."""
    if key not in MODE_BY_KEY:
        return
    st = _read_state()
    st["mode"] = key
    st["flashed_at"] = time.time()
    if extra:
        st.update(extra)
    _write_state(st)


def flashed_at():
    return _read_state().get("flashed_at")


# ================================================================ detection
class Status:
    """A snapshot of the dongle's physical state (not its capabilities)."""
    __slots__ = ("present", "port", "vid", "pid", "dfu_volume", "in_dfu", "mode", "error")

    def __init__(self, present=False, port=None, vid=None, pid=None,
                 dfu_volume=None, in_dfu=False, mode=None, error=None):
        self.present = present
        self.port = port
        self.vid = vid
        self.pid = pid
        self.dfu_volume = dfu_volume
        self.in_dfu = in_dfu
        self.mode = mode
        self.error = error

    def summary(self):
        if self.in_dfu:
            return "DFU bootloader"
        if self.present:
            return (self.port or "serial").replace("/dev/", "")
        return "absent"


def _find_dfu_volume():
    """A mounted UF2 bootloader volume, or None. NEEDS ON-DEVICE VERIFICATION
    (mount root + label vary by board/OS)."""
    for root in VOLUME_ROOTS:
        try:
            for entry in glob.glob(os.path.join(root, "*")) + glob.glob(os.path.join(root, "*", "*")):
                if not os.path.isdir(entry):
                    continue
                for marker in UF2_MARKERS:
                    if os.path.exists(os.path.join(entry, marker)):
                        return entry
        except OSError:
            pass
    return None


def _list_serial():
    """(port, vid, pid) for each candidate serial device. Uses pyserial's
    list_ports when available for VID/PID, else a bare glob."""
    out = []
    try:
        from serial.tools import list_ports
        for p in list_ports.comports():
            if p.device and (p.device.startswith("/dev/ttyACM") or p.device.startswith("/dev/ttyUSB")):
                out.append((p.device, p.vid, p.pid))
        if out:
            return sorted(out)
    except Exception:  # noqa: BLE001 - pyserial missing or no ports
        pass
    for pat in PORT_GLOBS:
        for dev in glob.glob(pat):
            out.append((dev, None, None))
    return sorted(set(out))


def detect():
    """Detect the dongle. Returns a Status. In FAKE mode a present sample dongle
    on the persisted mode is returned so every screen previews.

    HARDWARE-DEPENDENT: the real detection (serial enumeration, VID/PID match,
    DFU volume discovery) can only be confirmed with the dongle in hand."""
    if ABSENT:                                  # testability: force "no dongle"
        return Status(present=False, mode=mode())
    if FAKE:
        return Status(present=True, port="/dev/ttyACM0", vid=NORDIC_VID,
                      pid=SNIFFER_PID, dfu_volume=None, in_dfu=False, mode=mode())
    dfu = _find_dfu_volume()
    ports = _list_serial()
    if not ports and dfu is None:
        return Status(present=False, mode=mode())
    port = vid = pid = None
    for dev, v, p in ports:
        if v == NORDIC_VID:                     # prefer a Nordic-identified port
            port, vid, pid = dev, v, p
            break
    if port is None and ports:
        port, vid, pid = ports[0]
    return Status(present=bool(port), port=port, vid=vid, pid=pid,
                  dfu_volume=dfu, in_dfu=dfu is not None, mode=mode())


def present():
    """Quick presence check for consumers."""
    return detect().present


# ================================================================ data objects
class EsbDevice:
    """One ESB device discovered by LOGITacker (a kbd/mouse dongle etc.)."""
    __slots__ = ("address", "vendor", "keyboard", "mouse", "encrypted", "key_known", "channel")

    def __init__(self, address, vendor="unknown", keyboard=False, mouse=False,
                 encrypted=False, key_known=False, channel=0):
        self.address = address
        self.vendor = vendor
        self.keyboard = keyboard
        self.mouse = mouse
        self.encrypted = encrypted
        self.key_known = key_known
        self.channel = channel

    @property
    def vulnerable(self):
        # MouseJack-injectable: an unencrypted keyboard link, or one whose key
        # LOGITacker already recovered. (Heuristic; confirm with live frames.)
        return self.keyboard and (not self.encrypted or self.key_known)

    def to_row(self):
        tags = []
        if self.keyboard:
            tags.append("kbd")
        if self.mouse:
            tags.append("mouse")
        if self.encrypted:
            tags.append("enc" + ("*" if self.key_known else ""))
        tag = "/".join(tags) or self.vendor[:9]
        return (self.address, tag + (" !" if self.vulnerable else ""))


class BleAdv:
    """One BLE advertisement / scan response seen by Sniffle."""
    __slots__ = ("addr", "addr_type", "name", "rssi", "channel", "adv_type", "data")

    def __init__(self, addr, addr_type="public", name="", rssi=None, channel=None,
                 adv_type="", data=""):
        self.addr = addr
        self.addr_type = addr_type
        self.name = name
        self.rssi = rssi
        self.channel = channel
        self.adv_type = adv_type
        self.data = data

    def to_row(self):
        left = self.name or self.addr
        right = ("%d" % self.rssi) if self.rssi is not None else "--"
        return (left, "%s dBm" % right)


class Dot15Packet:
    """One captured 802.15.4 frame from the nRF Sniffer firmware."""
    __slots__ = ("data", "rssi", "lqi", "time", "channel")

    def __init__(self, data=b"", rssi=None, lqi=None, time=None, channel=None):
        self.data = data
        self.rssi = rssi
        self.lqi = lqi
        self.time = time
        self.channel = channel

    @property
    def frame_type(self):
        # 802.15.4 FCF bits 0-2: 0 beacon, 1 data, 2 ack, 3 mac-cmd.
        if not self.data:
            return "?"
        return {0: "beacon", 1: "data", 2: "ack", 3: "cmd"}.get(self.data[0] & 0x07, "?")

    def to_row(self):
        right = ("%d dBm" % self.rssi) if self.rssi is not None else ""
        return ("%-5s %2dB" % (self.frame_type, len(self.data)), right)


# ================================================================ serial parsers
# Pure, header-less functions so they unit-test headlessly (see _selftest). Each
# is faithful to the format sourced from the tool's repo; the exact live framing
# still NEEDS ON-DEVICE VERIFICATION.

# --- LOGITacker CLI ('devices' output) ---------------------------------------
# Sourced from github.com/RoganDawes/LOGITacker. The CLI runs on the CDC-ACM
# port (prompt "LOGITacker (<mode>) $ "). A 'devices' row looks like:
#   AE:C7:93:48:36 Logitech device, keyboard: yes (encrypted, key known), mouse: yes
# Interleaved log lines start with "<info> LOGITACKER_...:" and are skipped.
_LOGI_ADDR = re.compile(r"^\s*([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){4})\s+(.*)$")


def parse_logitacker_device(line):
    """Parse one LOGITacker 'devices' row into an EsbDevice, or None."""
    if not line:
        return None
    s = line.strip()
    if not s or s.startswith("<") or s.startswith("LOGITacker"):
        return None                              # log line / prompt echo
    m = _LOGI_ADDR.match(s)
    if not m:
        return None
    addr = m.group(1).upper()
    rest = m.group(2)
    low = rest.lower()
    vendor = rest.split(" ", 1)[0].strip(",") or "unknown"
    return EsbDevice(
        addr, vendor=vendor,
        keyboard="keyboard: yes" in low,
        mouse="mouse: yes" in low,
        encrypted="encrypted" in low,
        key_known=("key known" in low) or ("key ḱnown" in low),  # README typo tolerance
    )


# --- Sniffle advertisement block ---------------------------------------------
# Sourced from github.com/nccgroup/Sniffle (python_cli/sniff_receiver.py ->
# packet_decoder.py). print_packet() emits str_header() + str_decode() + a
# hexdump per packet, separated by a blank line. The fields below (AdvA,
# AdvType, RSSI, Channel) are the sourced field names; the exact column layout
# lives in packet_decoder.py and NEEDS ON-DEVICE VERIFICATION. Example block:
#   Timestamp: 1619.123   Length: 40   RSSI: -43   Channel: 38
#   AdvA: 4e:6f:72:64:69:63 (public)   AdvType: ADV_IND
#   AdvData: 02 01 06 03 03 0f 18 ...
_BLE_ADVA = re.compile(r"AdvA:\s*([0-9a-fA-F:]{17})\s*(?:\((\w+)\))?")
_BLE_RSSI = re.compile(r"RSSI:\s*(-?\d+)")
_BLE_CHAN = re.compile(r"Channel:\s*(\d+)")
_BLE_TYPE = re.compile(r"AdvType:\s*(\w+)")
_BLE_NAME = re.compile(r"(?:Complete|Shortened) Name:\s*(.+)")
_BLE_DATA = re.compile(r"AdvData:\s*([0-9a-fA-F ]+)")


def parse_sniffle_block(block):
    """Parse one Sniffle packet block (str or list of lines) into a BleAdv, or
    None if it carries no advertising address."""
    text = block if isinstance(block, str) else "\n".join(block)
    ma = _BLE_ADVA.search(text)
    if not ma:
        return None
    rssi = _BLE_RSSI.search(text)
    chan = _BLE_CHAN.search(text)
    typ = _BLE_TYPE.search(text)
    name = _BLE_NAME.search(text)
    data = _BLE_DATA.search(text)
    return BleAdv(
        addr=ma.group(1).lower(),
        addr_type=(ma.group(2) or "public").lower(),
        name=name.group(1).strip() if name else "",
        rssi=int(rssi.group(1)) if rssi else None,
        channel=int(chan.group(1)) if chan else None,
        adv_type=typ.group(1) if typ else "",
        data=(data.group(1).strip() if data else ""),
    )


# --- nRF Sniffer 802.15.4 serial line ----------------------------------------
# Sourced VERBATIM from github.com/NordicSemiconductor/nRF-Sniffer-for-802.15.4
# (nrf802154_sniffer.py): the firmware emits one ASCII line per frame and the
# host matches it with this exact regex. The host then drops the last 2 bytes
# (4 hex chars = the 802.15.4 FCS) before writing the frame.
RCV_REGEX = re.compile(
    r"received:\s+([0-9a-fA-F]+)\s+power:\s+(-?\d+)\s+lqi:\s+(\d+)\s+time:\s+(-?\d+)")


def parse_dot15_line(line, channel=None):
    """Parse one nRF Sniffer 'received: ...' serial line into a Dot15Packet."""
    if not line:
        return None
    m = RCV_REGEX.search(line)
    if not m:
        return None
    hexstr = m.group(1)
    body = hexstr[:-4] if len(hexstr) > 4 else ""   # drop the 2-byte FCS
    try:
        data = bytes.fromhex(body)
    except ValueError:
        return None
    return Dot15Packet(data=data, rssi=int(m.group(2)), lqi=int(m.group(3)),
                       time=int(m.group(4)), channel=channel)


# ================================================================ pcap writer
class PcapWriter:
    """Minimal libpcap writer. Header + record layout sourced VERBATIM from the
    nRF Sniffer host script: magic 0xa1b2c3d4, v2.4, snaplen 255, DLT. Default
    DLT is DLT_IEEE802_15_4_NOFCS (230, FCS already stripped)."""
    DLT_IEEE802_15_4_NOFCS = 230
    DLT_IEEE802_15_4_TAP = 283

    def __init__(self, path, dlt=DLT_IEEE802_15_4_NOFCS):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        self.n = 0
        self.f = open(path, "wb")
        self.f.write(struct.pack("<IHHiIII", 0xa1b2c3d4, 2, 4, 0, 0, 255, dlt))
        self.f.flush()

    def write(self, data, ts=None):
        ts = time.time() if ts is None else ts
        sec = int(ts)
        usec = int((ts - sec) * 1_000_000)
        self.f.write(struct.pack("<IIII", sec, usec, len(data), len(data)))
        self.f.write(data)
        self.f.flush()
        self.n += 1

    def close(self):
        try:
            self.f.close()
        except OSError:
            pass


# ================================================================ serial helper
def _open_serial(port, baud):
    """Open a pyserial port, or raise. Real paths only (import is lazy)."""
    import serial
    return serial.Serial(port, baud, timeout=0.2)


# ================================================================ capture: FAKE
def _fake_esb():
    return [
        EsbDevice("AE:C7:93:48:36", "Logitech", keyboard=True, mouse=True,
                  encrypted=True, key_known=True, channel=62),
        EsbDevice("CD:11:9A:44:02", "Microsoft", keyboard=True, mouse=False,
                  encrypted=False, channel=44),
        EsbDevice("2B:8F:00:71:AA", "Unifying", mouse=True, channel=20),
    ]


def _fake_ble():
    return [
        BleAdv("4e:6f:72:64:69:63", "public", "Nordic_Blinky", -43, 38, "ADV_IND",
               "02 01 06 03 03 0f 18"),
        BleAdv("f4:12:fa:52:9c:01", "random", "", -67, 37, "ADV_NONCONN_IND",
               "02 01 1a 1a ff 4c 00 02 15"),
        BleAdv("c8:1b:99:3a:77:20", "public", "Flic", -55, 39, "SCAN_RSP", ""),
        BleAdv("de:ad:be:ef:00:11", "random", "Tile", -72, 38, "ADV_IND",
               "02 01 06 03 03 ed fe"),
    ]


def _fake_dot15(channel):
    # A believable beacon / data / ack mix (first byte = FCF; type in low 3 bits).
    samples = [
        (bytes.fromhex("0100") + bytes.fromhex("23cdab0700"), -52, 240),      # data
        (bytes.fromhex("0200") + bytes.fromhex("8f"), -48, 255),              # ack
        (bytes.fromhex("0080") + bytes.fromhex("ffffffff0700503a"), -61, 200),  # beacon
    ]
    out = []
    for i, (d, rssi, lqi) in enumerate(samples):
        out.append(Dot15Packet(d, rssi, lqi, int(time.time() * 1e6) + i, channel))
    return out


# ================================================================ capture: API
# Each generator yields the SAME object type whether real or FAKE. Pass a
# threading.Event as `cancel` to stop early; `duration` bounds a real run.

def capture_esb(cancel=None, duration=20.0, port=None):
    """Yield EsbDevice objects (LOGITacker, PASSIVE discovery). Consumers: jacker.

    This is only the sniff/enumerate half of LOGITacker. Its ACTIVE side (keystroke
    injection, active enum, forced pairing, device store) is the EsbTool class /
    inject() below -- LOGITacker is the one firmware here with real TX capability.

    REAL PATH IS UNVERIFIED (no dongle): it drives LOGITacker's CLI
    (`pair sniff run`, periodic `devices`) and parses rows. FAKE yields samples."""
    if FAKE:
        for d in _fake_esb():
            if cancel is not None and cancel.is_set():
                return
            time.sleep(0.5)
            yield d
        return
    st = detect()
    ser = _open_serial(port or st.port, 115200)
    try:
        ser.write(b"pair sniff run\r\n")          # start passive discovery
        end = time.time() + duration
        seen = set()
        while time.time() < end and not (cancel is not None and cancel.is_set()):
            ser.write(b"devices\r\n")
            time.sleep(0.5)
            for raw in ser.read(4096).split(b"\n"):
                d = parse_logitacker_device(raw.decode("utf-8", "replace"))
                if d and d.address not in seen:
                    seen.add(d.address)
                    yield d
    finally:
        try:
            ser.close()
        except Exception:  # noqa: BLE001
            pass


def capture_ble(cancel=None, duration=20.0, port=None, channel=None):
    """Yield BleAdv objects (Sniffle). Consumers: btradar, wardrive.

    Sniffle is a SNIFFER: it is RX-only BY FIRMWARE, so capture IS its full
    capability -- there is deliberately no TX/inject here (faking one would be a
    lie about the hardware). BLE injection / connection hijack is a separate
    firmware, InjectaBLE (mode "ble_hijack"), still a genuine future stub.

    REAL PATH IS UNVERIFIED: it shells out to Sniffle's sniff_receiver.py
    (`-s <port> -a`) and parses its console blocks. Needs Sniffle's python_cli
    installed, and the nRF52840 port passed explicitly (its auto-detect only
    knows TI/Sonoff VID/PIDs). FAKE yields samples."""
    if FAKE:
        for a in _fake_ble():
            if cancel is not None and cancel.is_set():
                return
            time.sleep(0.4)
            yield a
        return
    import subprocess
    st = detect()
    args = ["sniff_receiver.py", "-s", port or st.port, "-a", "-d"]
    if channel in (37, 38, 39):
        args += ["-c", str(channel)]
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, bufsize=1)
    block = []
    end = time.time() + duration
    try:
        for line in iter(proc.stdout.readline, ""):
            if cancel is not None and cancel.is_set():
                break
            if time.time() > end:
                break
            if line.strip() == "":
                adv = parse_sniffle_block(block)
                block = []
                if adv:
                    yield adv
            else:
                block.append(line.rstrip())
    finally:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def capture_dot15(channel=11, cancel=None, duration=30.0, port=None):
    """Yield Dot15Packet objects (nRF Sniffer 802.15.4). Consumers: wardrive.

    Like Sniffle, the nRF Sniffer is a SNIFFER: RX-only BY FIRMWARE, so capture
    is its full capability -- no TX here. Acting as a Zigbee coordinator / joining
    a network is a separate firmware (mode "zigbee_coord"), a genuine future stub.

    REAL PATH is implemented to the sourced protocol but UNVERIFIED (no dongle):
    it writes the exact command sequence `sleep` / `shell echo off` /
    `channel <N>` / `receive` and parses `received:` lines. FAKE yields
    samples."""
    if FAKE:
        for p in _fake_dot15(channel):
            if cancel is not None and cancel.is_set():
                return
            time.sleep(0.3)
            yield p
        return
    st = detect()
    ser = _open_serial(port or st.port, 115200)   # CDC-ACM; host script sets no baud
    try:
        ser.write(b"sleep\r\n")
        ser.write(b"shell echo off\r\n")
        ser.write(b"channel " + str(channel).encode() + b"\r\n")
        ser.write(b"receive\r\n")
        end = time.time() + duration
        buf = b""
        while time.time() < end and not (cancel is not None and cancel.is_set()):
            buf += ser.read(512)
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                pkt = parse_dot15_line(raw.decode("utf-8", "replace"), channel)
                if pkt:
                    yield pkt
    finally:
        try:
            ser.write(b"\r\n")
            ser.write(b"sleep\r\n")
            ser.close()
        except Exception:  # noqa: BLE001
            pass


# ================================================================ ESB active ops
# LOGITacker (mode "esb") is the one firmware here with real TX / active
# capability, so we expose its FULL practical CLI, not just passive capture.
# Everything below drives LOGITacker's CDC-ACM command line (prompt
# "LOGITacker (<mode>) $ "). The command tokens are sourced from
# github.com/RoganDawes/LOGITacker's README (master); the live replies, the exact
# 5- vs 6-byte address form, and the per-command effect still NEED ON-DEVICE
# VERIFICATION. The FAKE path simulates a plausible success so it previews.
#
# Sourced command vocabulary (LOGITacker README):
#   inject target <addr>              enter injection mode for <addr>
#   inject execute                    run the active injection script at the target
#   script clear | show               reset / print the active injection script
#   script string "<text>"            type text (selected keyboard layout)
#   script altstring "<text>"         type text via ALT+NUMPAD (Windows only)
#   script press <KEY [KEY ...]>      a key / combo (GUI, CTRL, ALT, SHIFT, RETURN,
#                                     F1.., A..Z, KP*)
#   script delay <ms>                 pause
#   script store|load <name>          persist / recall a script in flash
#   pair sniff run                    passive pairing sniff (also capture_esb's path)
#   pair device [<addr>]              forced / active pairing (virtual device)
#   active_enum <addr> / passive_enum <addr>   active / passive enumeration
#       (README spells these with an underscore in sec. 4.2; the prompt shows
#        "(active enum)" -- confirm the exact token via the firmware's tab-complete)
#   devices                           list discovered devices (parsed by
#                                     parse_logitacker_device above)
#   devices storage save|load|list <addr>     device store
#   options inject language us|de ... ; options store   (persist option changes)

class EsbResult:
    """Outcome of one EsbTool operation: the ok flag, the exact CLI line(s) issued
    (so the UI can show precisely what ran / would run), the device's reply lines,
    and a short human detail. In FAKE mode reply/detail are simulated; on hardware
    they are the parsed serial reply (UNVERIFIED)."""
    __slots__ = ("ok", "commands", "reply", "detail")

    def __init__(self, ok=True, commands=None, reply=None, detail=""):
        self.ok = ok
        self.commands = list(commands or [])
        self.reply = list(reply or [])
        self.detail = detail

    def __repr__(self):
        return "EsbResult(ok=%r, detail=%r, commands=%r)" % (
            self.ok, self.detail, self.commands)


def _fake_logi_reply(cmd):
    """A plausible LOGITacker CLI reply for FAKE/preview, keyed off the command
    verb. Faithful in spirit to the README's example output; the EXACT lines are
    HARDWARE-DEPENDENT and only confirmable with the dongle."""
    c = cmd.strip()
    if c.startswith("inject target"):
        return ["parameter count 2", "injection target set"]
    if c == "inject execute":
        return ["injecting ...", "Injection succeeded"]
    if c.startswith("script string") or c.startswith("script altstring"):
        return ["added string to injection script"]
    if c.startswith("script press"):
        return ["added key press to injection script"]
    if c.startswith("script delay"):
        return ["added delay to injection script"]
    if c.startswith("script"):
        return ["ok"]
    if c.startswith("active_enum"):
        return ["active enumeration started", "device accepts plain injection"]
    if c.startswith("passive_enum"):
        return ["passive enumeration started"]
    if c.startswith("pair"):
        return ["pairing mode entered", "device paired"]
    if c.startswith("devices storage"):
        return ["ok"]
    if c == "devices":
        return ["AE:C7:93:48:36 Logitech device, keyboard: yes (encrypted, key known), mouse: yes",
                "CD:11:9A:44:02 Microsoft device, keyboard: yes, mouse: no"]
    if c.startswith("options"):
        return ["ok"]
    return ["ok"]


class EsbTool:
    """The active/TX side of LOGITacker (ESB mode). Holds one CDC-ACM connection
    and exposes LOGITacker's practical CLI as methods -- inject(), enumerate(),
    pair(), the device store, set_option() -- plus a generic command() escape
    hatch so the app is never capped below the firmware. Easy to extend: add a
    method that composes CLI lines and hands them to _run().

    UI-free. Construct via esb_tool() or directly; use as a context manager or
    call close(). ACTIVE ops (inject/enumerate/pair) TRANSMIT -- callers gate them
    behind an on-screen confirm. REAL PATHS UNVERIFIED; FAKE simulates."""

    def __init__(self, port=None, fake=None, open_now=True):
        self._port = port
        self._fake = FAKE if fake is None else fake
        self._ser = None
        if open_now and not self._fake:
            self.open()

    # -- lifecycle -----------------------------------------------------------
    def open(self):
        if self._fake:
            return
        st = detect()
        self._ser = _open_serial(self._port or st.port, 115200)  # UNVERIFIED baud

    def close(self):
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:  # noqa: BLE001
                pass
            self._ser = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- transport -----------------------------------------------------------
    def _run(self, cmds, settle=0.3):
        """Send a sequence of CLI lines; return (ok, reply_lines). FAKE simulates.
        REAL PATH UNVERIFIED -- per-command reply parsing is HARDWARE-DEPENDENT
        (here we just collect non-blank lines; real success detection per command
        needs the dongle)."""
        if self._fake:
            reply = []
            for c in cmds:
                reply += _fake_logi_reply(c)
            return True, reply
        if self._ser is None:
            self.open()
        reply = []
        for c in cmds:
            self._ser.write(c.encode() + b"\r\n")
            time.sleep(settle)
            raw = self._ser.read(8192).decode("utf-8", "replace")
            reply += [ln for ln in raw.splitlines() if ln.strip()]
        return True, reply

    def command(self, cmd):
        """Generic escape hatch: send one raw LOGITacker CLI line, return its
        EsbResult. The whole firmware CLI is reachable through this, even commands
        without a dedicated method here."""
        ok, reply = self._run([cmd])
        return EsbResult(ok, [cmd], reply, "")

    # -- injection script ----------------------------------------------------
    @staticmethod
    def build_script(text=None, altstring=None, press=None, delay_ms=None,
                     lines=None, clear=True):
        """Compose LOGITacker `script ...` lines for an injection:
          text      -> script string "<text>"      (types text via the layout)
          altstring -> script altstring "<text>"   (ALT+NUMPAD, Windows only)
          press     -> script press <combo>        (str "GUI R", or a list of them)
          delay_ms  -> script delay <ms>
          lines     -> raw extra subcommands appended verbatim (full power)
        Returns the full `script ...` CLI lines (prefixed with `script clear`
        unless clear=False)."""
        out = []
        if clear:
            out.append("script clear")
        if text is not None:
            out.append('script string "%s"' % text)
        if altstring is not None:
            out.append('script altstring "%s"' % altstring)
        if press:
            for combo in ([press] if isinstance(press, str) else list(press)):
                out.append("script press %s" % combo)
        if delay_ms is not None:
            out.append("script delay %d" % int(delay_ms))
        if lines:
            for ln in lines:
                out.append(ln if ln.startswith("script ") else "script %s" % ln)
        return out

    def inject(self, target_addr, text=None, altstring=None, press=None,
               delay_ms=None, script=None, language=None, execute=True):
        """Inject keystrokes into target_addr via LOGITacker: build the active
        script, `inject target <addr>`, `inject execute`.

        text/altstring/press/delay_ms compose the script via build_script();
        `script` passes a prebuilt list of `script ...` lines instead; language
        sets the keyboard layout first. ACTIVE ATTACK -- gate behind a confirm.
        REAL PATH UNVERIFIED; FAKE returns a plausible 'sent' result."""
        cmds = []
        if language:
            cmds.append("options inject language %s" % language)
        if script is not None:
            cmds += list(script)
        else:
            cmds += self.build_script(text=text, altstring=altstring,
                                      press=press, delay_ms=delay_ms)
        cmds.append("inject target %s" % target_addr)
        if execute:
            cmds.append("inject execute")
        ok, reply = self._run(cmds)
        typed = text if text is not None else (altstring or "")
        if not execute:
            detail = "loaded script + target (not executed)"
        elif typed:
            detail = "sent keys: %s" % typed
        else:
            detail = "ran injection script -> %s" % target_addr
        return EsbResult(ok, cmds, reply, detail)

    # -- other active ops ----------------------------------------------------
    def enumerate(self, target_addr, active=True):
        """Enumerate a device. active=True = LOGITacker active enumeration
        (TRANSMITS probe frames to test for plain injection + discover other
        addresses); active=False = passive_enum (listen only). REAL PATH
        UNVERIFIED."""
        cmd = ("active_enum %s" if active else "passive_enum %s") % target_addr
        ok, reply = self._run([cmd])
        return EsbResult(ok, [cmd], reply,
                         ("active" if active else "passive") + " enum " + target_addr)

    def pair(self, target_addr=None, mode="device"):
        """Forced / active pairing. mode="device" -> `pair device [<addr>]` (pair
        a virtual device to a receiver in pairing mode, or to an explicit RF
        address); mode="sniff" -> `pair sniff run` (passive). REAL PATH
        UNVERIFIED."""
        if mode == "sniff":
            cmds = ["pair sniff run"]
        else:
            cmds = ["pair device" + ((" %s" % target_addr) if target_addr else "")]
        ok, reply = self._run(cmds)
        return EsbResult(ok, cmds, reply, ("pair %s %s" % (mode, target_addr or "")).strip())

    def store_save(self, addr):
        """Persist a discovered device into the dongle's flash store."""
        cmd = "devices storage save %s" % addr
        ok, reply = self._run([cmd])
        return EsbResult(ok, [cmd], reply, "stored " + addr)

    def store_load(self, addr):
        """Load a device back out of the flash store."""
        cmd = "devices storage load %s" % addr
        ok, reply = self._run([cmd])
        return EsbResult(ok, [cmd], reply, "loaded " + addr)

    def store_list(self):
        """List the devices in the flash store."""
        cmd = "devices storage list"
        ok, reply = self._run([cmd])
        return EsbResult(ok, [cmd], reply, "store list")

    def select(self, addr):
        """Select a device as the injection target (LOGITacker selects via
        `inject target <addr>`; there is no separate `select` command)."""
        cmd = "inject target %s" % addr
        ok, reply = self._run([cmd])
        return EsbResult(ok, [cmd], reply, "selected " + addr)

    def devices(self):
        """Query `devices` and parse the rows into EsbDevice objects (reusing the
        same parser the passive capture uses)."""
        _ok, reply = self._run(["devices"])
        return [d for d in (parse_logitacker_device(ln) for ln in reply) if d]

    def set_option(self, path, value=None):
        """Set a LOGITacker option (e.g. set_option("inject language", "us")) and
        persist it with `options store`."""
        cmd = ("options %s %s" % (path, value)).strip() if value is not None \
            else "options %s" % path
        ok, reply = self._run([cmd, "options store"])
        return EsbResult(ok, [cmd, "options store"], reply, cmd)


def esb_tool(port=None, fake=None):
    """Construct an EsbTool (LOGITacker active/TX ops). Caller closes it, or uses
    it as a context manager: `with esb_tool() as t: t.inject(...)`."""
    return EsbTool(port=port, fake=fake)


def inject(target_addr, text=None, port=None, **kw):
    """One-shot LOGITacker keystroke injection into target_addr (opens the tool,
    injects, closes). `text` is the string to type; pass press=/script=/language=/
    delay_ms= through for richer injections (see EsbTool.inject). Returns an
    EsbResult. ACTIVE ATTACK -- gate behind a confirm. REAL PATH UNVERIFIED; FAKE
    simulates a sent result.

    Consumers: jacker (preferred injector when the dongle is present + ESB) and
    the nrf52840 app's ESB viewer, so both share ONE injector implementation."""
    tool = EsbTool(port=port)
    try:
        return tool.inject(target_addr, text=text, **kw)
    finally:
        tool.close()


def new_pcap_path(prefix="capture"):
    """A timestamped pcap path under DATA_DIR."""
    os.makedirs(DATA_DIR, exist_ok=True)
    return os.path.join(DATA_DIR, "%s-%s.pcap" % (prefix, time.strftime("%Y%m%d-%H%M%S")))


# ================================================================ selftest
def _selftest():
    """Headless assertions for the sourced parsers + pcap writer. Run:
        CP0_HEADLESS=1 python3 apps/sdk/python/nrf52840.py selftest"""
    # --- LOGITacker 'devices' row (the repo's sample line, verbatim) ----------
    d = parse_logitacker_device(
        "AE:C7:93:48:36 Logitech device, keyboard: yes (encrypted, key known), mouse: yes")
    assert d and d.address == "AE:C7:93:48:36", d
    assert d.vendor == "Logitech" and d.keyboard and d.mouse, vars_of(d)
    assert d.encrypted and d.key_known and d.vulnerable, vars_of(d)
    # an unencrypted keyboard is vulnerable; a mouse-only device is not
    d2 = parse_logitacker_device("CD:11:9A:44:02 Microsoft device, keyboard: yes, mouse: no")
    assert d2.keyboard and not d2.encrypted and d2.vulnerable, vars_of(d2)
    d3 = parse_logitacker_device("2B:8F:00:71:AA Unifying device, keyboard: no, mouse: yes")
    assert not d3.vulnerable, vars_of(d3)
    # log lines / prompt / junk are ignored
    assert parse_logitacker_device("<info> LOGITACKER_PROCESSOR_PAIR_SNIFF: hi") is None
    assert parse_logitacker_device("LOGITacker (passive enum) $ devices") is None
    assert parse_logitacker_device("") is None
    assert parse_logitacker_device("nonsense") is None

    # --- Sniffle advertisement block -----------------------------------------
    block = ("Timestamp: 1619.123   Length: 40   RSSI: -43   Channel: 38\n"
             "AdvA: 4e:6f:72:64:69:63 (public)   AdvType: ADV_IND\n"
             "Complete Name: Nordic_Blinky\n"
             "AdvData: 02 01 06 03 03 0f 18\n")
    a = parse_sniffle_block(block)
    assert a and a.addr == "4e:6f:72:64:69:63", a
    assert a.addr_type == "public" and a.rssi == -43 and a.channel == 38, vars_of(a)
    assert a.adv_type == "ADV_IND" and a.name == "Nordic_Blinky", vars_of(a)
    # a block with no AdvA (e.g. a data packet) is skipped
    assert parse_sniffle_block("Timestamp: 1.0  RSSI: -50  Channel: 12") is None

    # --- nRF Sniffer 802.15.4 line (the host regex, verbatim sample) ----------
    p = parse_dot15_line(
        "received: 6188abcd01020304aabb power: -52 lqi: 240 time: 123456", channel=15)
    assert p and p.rssi == -52 and p.lqi == 240 and p.time == 123456, vars_of(p)
    assert p.channel == 15, p.channel
    # FCS (last 2 bytes / 4 hex) was stripped: 20 hex in -> 16 hex -> 8 bytes
    assert len(p.data) == 8, len(p.data)
    assert p.data[0] == 0x61, p.data[0]
    assert parse_dot15_line("nothing here") is None
    assert parse_dot15_line("received: zz power: 1 lqi: 1 time: 1") is None

    # --- channel map ----------------------------------------------------------
    assert dot15_mhz(11) == 2405 and dot15_mhz(26) == 2480, dot15_mhz(26)

    # --- pcap writer round-trips a readable libpcap header --------------------
    import tempfile
    path = os.path.join(tempfile.mkdtemp(), "t.pcap")
    pw = PcapWriter(path)
    pw.write(b"\x01\x02\x03\x04")
    pw.write(p.data)
    pw.close()
    with open(path, "rb") as f:
        hdr = f.read(24)
    magic, vmaj, vmin, _, _, snap, dlt = struct.unpack("<IHHiIII", hdr)
    assert magic == 0xa1b2c3d4 and vmaj == 2 and vmin == 4, (magic, vmaj, vmin)
    assert snap == 255 and dlt == 230, (snap, dlt)
    assert pw.n == 2

    # --- mode registry + persisted mode round-trip ----------------------------
    assert MODE_BY_KEY["esb"]["tool"] == "LOGITacker"
    assert MODE_BY_KEY["zigbee"]["ready"] and not MODE_BY_KEY["ble_hijack"]["ready"]

    # --- FAKE capture generators yield the right shapes -----------------------
    assert FAKE, "selftest expects CP0_HEADLESS=1"
    esb = list(capture_esb())
    assert esb and all(isinstance(x, EsbDevice) for x in esb), esb
    ble = list(capture_ble())
    assert ble and all(isinstance(x, BleAdv) for x in ble), ble
    d15 = list(capture_dot15(15))
    assert d15 and all(isinstance(x, Dot15Packet) for x in d15), d15
    st = detect()
    assert st.present and st.mode in MODE_BY_KEY, (st.present, st.mode)

    # --- ESB active ops (LOGITacker TX) are exposed + FAKE-simulate ------------
    tool = esb_tool(fake=True)
    r = tool.inject("AE:C7:93:48:36", text="hi")
    assert r.ok and "inject target AE:C7:93:48:36" in r.commands, r.commands
    assert "inject execute" in r.commands and 'script string "hi"' in r.commands, r.commands
    assert r.detail == "sent keys: hi" and r.reply, (r.detail, r.reply)
    # build_script composes the documented subcommands in order
    s = EsbTool.build_script(press=["GUI R"], delay_ms=200, text="cmd.exe")
    assert s[0] == "script clear" and 'script string "cmd.exe"' in s, s
    assert "script press GUI R" in s and "script delay 200" in s, s
    # a prebuilt script bypasses the helper, and language is set first
    r = tool.inject("AE:C7:93:48:36", script=s, language="us")
    assert r.commands[0] == "options inject language us", r.commands
    assert r.commands[-2:] == ["inject target AE:C7:93:48:36", "inject execute"], r.commands
    # the other practical LOGITacker ops are each reachable
    assert tool.enumerate("AE:C7:93:48:36", active=True).commands == ["active_enum AE:C7:93:48:36"]
    assert tool.enumerate("AE:C7:93:48:36", active=False).commands == ["passive_enum AE:C7:93:48:36"]
    assert tool.pair("AE:C7:93:48:36").commands == ["pair device AE:C7:93:48:36"]
    assert tool.pair(mode="sniff").commands == ["pair sniff run"]
    assert tool.store_save("AE:C7:93:48:36").ok and tool.store_list().ok
    assert tool.select("AE:C7:93:48:36").commands == ["inject target AE:C7:93:48:36"]
    # devices() parses the store list into EsbDevice objects
    devs = tool.devices()
    assert devs and all(isinstance(x, EsbDevice) for x in devs), devs
    # generic escape hatch reaches any CLI command the methods don't wrap
    assert tool.command("options show").ok
    tool.close()
    # module-level one-shot inject() (what jacker / the app call)
    r2 = inject("CD:11:9A:44:02", text="hello", language="us")
    assert r2.ok and "options inject language us" in r2.commands, r2.commands
    assert isinstance(r2, EsbResult) and r2.detail == "sent keys: hello", r2.detail

    print("backend selftest: OK")
    return 0


def vars_of(o):
    return {s: getattr(o, s) for s in o.__slots__}


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        os.environ.setdefault("CP0_HEADLESS", "1")
        # re-evaluate the gate if invoked directly
        FAKE = True
        sys.exit(_selftest())
