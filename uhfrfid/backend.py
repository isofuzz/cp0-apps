"""UHF RFID reader backend for the MTools UHF Expansion cap (the UCM601 module,
EPC Gen2 / ISO 18000-6C, 840-960 MHz, UART @115200 8N1).

All hardware I/O lives here so the UI (main.py) never touches a serial port or a
thread directly. One `UhfReader` picks its source at startup:

  * serial: the UCM601 module on a tty: the UHF_PORT setting (env CP0_UHF_PORT),
    else a USB UHF reader whose USB strings serialdev recognises (untested on
    hardware), else /dev/ttyS1. A
    reader thread polls the inventory command and services one-shot tag
    commands (read / write / lock / kill / select), keeping serial single-owner.
  * fake:   headless preview / no module: a plausible stream of random 96-bit
    EPCs with varying RSSI, plus simulated memory banks and command replies, so
    every screen (inventory, radar, tag detail, hunt, write/lock/kill) renders
    off-device. Auto-selected under cp0.HEADLESS or when the port is absent.
    Force the real path on-device with CP0_UHF_REAL=1.

PROTOCOL -- the "A0" command protocol of the UCM601 module, ported from MTools'
own open-source drivers:
  * the Cardputer-ADV firmware  github.com/mtoolstec/cardputer-adv-uhf-expansion
    (src/main.cpp)  -- inventory + BB-frame receive.
  * the Flipper Zero driver     github.com/mtoolstec/fz-uhf-expansion
    (uhf_protocol.c, uhf_expansion.c, uhf_tag.c) -- the full command set below.

  Frame (host -> module):  A0 LEN 00 CMD <payload...> CHK
    LEN = len(payload)+3; total bytes = LEN+2; CHK = two's-complement so the
    whole-frame byte sum is 0 (uhf_protocol_build_ucm601_frame).
  Commands used here (uhf_expansion.c #defines):
    0x72 get version · 0x76 set power(dBm) · 0x89 {0x01} start inventory ·
    0x8C stop inventory · 0x81 read memory · 0x82 write memory · 0x83 lock ·
    0x85 set/clear EPC-match (tag select) · 0x84 kill (see note below).
  Wire memory-bank codes (standard EPC Gen2): 0=Reserved 1=EPC 2=TID 3=User.
  BB tag-notify frames (BB 00 CMD LENhi LENlo <RSSI PC EPC CRC> CHK 7E) are also
  parsed, as the ADV firmware does.

NOT in MTools' code / NEEDS ON-DEVICE VERIFICATION:
  * KILL (0x84): MTools' drivers do not implement kill, so it is ported as the
    standard EPC Gen2 kill opcode with a 4-byte kill password -- UNVERIFIED. It
    is gated behind advanced mode + a typed confirmation in the UI.
  * the serial tty the cap enumerates as; the realtime-inventory field offsets
    (three layouts are tried, as the ADV firmware does); and RSSI units/scale
    (the dBm mapping for the radar/hunt meter is a calibrated guess, see
    rssi_strength). The read/write/lock payload layouts are ported verbatim from
    uhf_expansion.c but have not been run against hardware.
"""
import os
import queue
import random
import threading
import time

try:
    import cp0
    _HEADLESS = cp0.HEADLESS
except Exception:  # noqa: BLE001 - backend is importable standalone (tests)
    _HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

try:                                 # SDK USB id table (site-packages, or the repo copy)
    import serialdev
except Exception:  # noqa: BLE001
    import sys as _sys
    _sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python"))
    try:
        import serialdev
    except Exception:  # noqa: BLE001
        serialdev = None

DEFAULT_PORT = "/dev/ttyS1"          # the Grove/EXT UART; see pick_port()
BAUD = 115200
INVENTORY_PERIOD = 0.25              # firmware polls single-inventory every 250 ms

A0, BB, BB_END = 0xA0, 0xBB, 0x7E

# Commands (uhf_expansion.c)
CMD_VERSION, CMD_SET_POWER = 0x72, 0x76
CMD_START_INV, CMD_STOP_INV = 0x89, 0x8C
CMD_READ, CMD_WRITE, CMD_LOCK, CMD_KILL, CMD_SELECT = 0x81, 0x82, 0x83, 0x84, 0x85

# Wire memory-bank codes (standard EPC Gen2; matches uhf_expansion.c write path)
BANK_RESERVED, BANK_EPC, BANK_TID, BANK_USER = 0, 1, 2, 3
BANK_NAME = {BANK_RESERVED: "RSVD", BANK_EPC: "EPC", BANK_TID: "TID", BANK_USER: "User"}
# Lock-target codes used by the 0x83 payload (uhf_lock_selected_bank)
LOCK_BANK = {BANK_USER: 0x01, BANK_TID: 0x02, BANK_EPC: 0x03}
ZERO_KEY = b"\x00\x00\x00\x00"

# Tag-operation result codes (uhf_protocol_tag_error_text)
TAG_ERRORS = {
    0x10: "ok", 0x11: "operation failed", 0x20: "no tag", 0x22: "wrong password",
    0x23: "memory overrun", 0x24: "memory locked", 0x31: "access failed",
    0x32: "read failed", 0x33: "write failed", 0x36: "no tag",
    0x37: "tag access failed", 0x40: "access/password error",
    0x41: "invalid parameter", 0x42: "word count too long", 0x43: "word count too long",
}


# Pseudo status codes (never sent by the module) for failures on our side.
SELECT_FAILED = -1          # couldn't confirm the target tag: op aborted, nothing sent
NO_REPLY = -2               # module didn't answer (timeout / disconnected)
TAG_ERRORS[SELECT_FAILED] = "select failed, tag not confirmed (nothing written)"
TAG_ERRORS[NO_REPLY] = "no reply from module"

# Consecutive serial read errors before the reader is declared disconnected.
SERIAL_FAIL_LIMIT = 10


def tag_error(code):
    if code is None:
        code = NO_REPLY
    return TAG_ERRORS.get(code, "tag op failed")


# RSSI -> radar/hunt strength mapping. Units unconfirmed on the real module (see
# the note at the top); these dBm bounds give a sensible near/far spread and are
# what the fake source emits, so the preview behaves like the real thing will.
RSSI_FLOOR, RSSI_CEIL = -75.0, -35.0


# ---------------------------------------------------------------- framing (pure)
def a0_frame(cmd, payload=b""):
    """Build an A0 host command frame (uhf_protocol_build_ucm601_frame). Pure."""
    payload = bytes(payload)
    length = len(payload) + 3
    frame = bytes([A0, length, 0x00, cmd]) + payload
    return frame + bytes([(-sum(frame)) & 0xFF])


def bb_frame(cmd, payload=b""):
    """Build a BB frame. Pure / testable."""
    payload = bytes(payload)
    n = len(payload)
    frame = bytes([BB, 0x00, cmd, (n >> 8) & 0xFF, n & 0xFF]) + payload
    chk = sum(frame[1:]) & 0xFF
    return frame + bytes([chk, BB_END])


def extract_frames(buf):
    """Consume whole A0/BB frames from the front of bytearray `buf`, returning a
    list of (proto, cmd, payload). Mirrors the firmware's processUart() resync."""
    out = []
    while buf:
        i = 0
        while i < len(buf) and buf[i] not in (A0, BB):
            i += 1
        if i:
            del buf[:i]
        if len(buf) < 2:
            break
        if buf[0] == A0:
            flen = buf[1] + 2
            if flen < 5:
                del buf[0]
                continue
            if len(buf) < flen:
                break
            frame = bytes(buf[:flen])
            del buf[:flen]
            if sum(frame) & 0xFF == 0:               # checksum: whole frame -> 0
                out.append(("a0", frame[3], frame[4:flen - 1]))
        else:  # BB
            if len(buf) < 5:
                break
            flen = (buf[3] << 8) + buf[4] + 7
            if flen < 7 or flen > 512:
                del buf[0]
                continue
            if len(buf) < flen:
                break
            frame = bytes(buf[:flen])
            del buf[:flen]
            if frame[-1] == BB_END:
                out.append(("bb", frame[2], frame[5:flen - 2]))
    return out


# ---------------------------------------------------------------- tag parsing (pure)
def valid_epc(epc):
    """The firmware's acceptance test: 8..96 hex chars, even length, hex, not all
    zero, and not the module's own default-tag prefix E280690000."""
    if len(epc) < 8 or len(epc) > 96 or len(epc) & 1:
        return False
    if any(c not in "0123456789ABCDEF" for c in epc):
        return False
    if all(c == "0" for c in epc):
        return False
    return not epc.startswith("E280690000")


def _pc_epc(data, pc_off, epc_off):
    """EPC from a PC (protocol control) word: the EPC byte length is 2x the top 5
    bits of PC. Returns (epc_hex, metadata_offset) or None."""
    if len(data) < pc_off + 2:
        return None
    pc = (data[pc_off] << 8) | data[pc_off + 1]
    epc_len = ((pc >> 11) & 0x1F) * 2
    if epc_len == 0 or epc_len > 62 or epc_off + epc_len > len(data):
        return None
    epc = data[epc_off:epc_off + epc_len].hex().upper()
    if not valid_epc(epc):
        return None
    return epc, epc_off + epc_len


def parse_a0_realtime(data):
    """A0 CMD 0x89 realtime inventory. Three field layouts tried, as the ADV
    firmware does. Returns (epc, rssi|None)."""
    for pc_off, epc_off in ((1, 3), (0, 2), (2, 4)):
        r = _pc_epc(data, pc_off, epc_off)
        if r:
            epc, meta = r
            rssi = None
            if len(data) >= meta + 4:
                rssi = int.from_bytes(data[meta:meta + 4], "big", signed=True)
            return epc, rssi
    return None


def parse_bb_inventory(payload):
    """BB tag-notify payload: RSSI(int8) PC(2) EPC(n) CRC(2). Returns (epc, rssi)."""
    if len(payload) < 4:
        return None
    for pc_off in (1, 0):
        r = _pc_epc(payload, pc_off, pc_off + 2)
        if r:
            epc, _meta = r
            rssi = None
            if pc_off > 0:
                b = payload[0]
                rssi = b - 256 if b > 127 else b
            return epc, rssi
    return None


def reply_status(reply):
    """The tag-op status byte from a 0x82/0x83/0x84 reply (uhf_tag_reply_status):
    a 1-byte reply is the status; a record reply carries it after the record."""
    if reply is None:
        return None
    if len(reply) == 1:
        return reply[0]
    if len(reply) >= 6:
        rec_end = 3 + reply[2]
        if rec_end < len(reply):
            return reply[rec_end]
    return 0xFF


def parse_read_reply(reply):
    """Parse a 0x81 read reply (uhf_read_selected_bank_words_with_key). Returns a
    dict: {ok, pc, epc, data} on success, or {ok:False, err, code?}."""
    if reply is None:
        return {"ok": False, "err": "timeout"}
    if len(reply) == 1:
        return {"ok": False, "err": tag_error(reply[0]), "code": reply[0]}
    if len(reply) < 6:
        return {"ok": False, "err": "malformed"}
    record_len = reply[2]
    record_end = 3 + record_len
    if record_end >= len(reply):
        return {"ok": False, "err": "malformed"}
    read_len = reply[record_end]
    if record_end + 2 <= len(reply):                 # extended 16-bit ReadLen
        ext = (reply[record_end] << 8) | reply[record_end + 1]
        if 0 < ext <= record_len:
            read_len = ext
    if read_len == 0 or read_len & 1 or read_len > record_len or record_end - read_len < 5:
        return {"ok": False, "err": "bad length"}
    pc = (reply[3] << 8) | reply[4]
    data = reply[record_end - read_len:record_end]
    epc = reply[5:record_end - read_len]
    return {"ok": True, "pc": pc, "epc": epc.hex().upper(), "data": data.hex().upper()}


# ---------------------------------------------------------------- radar mapping (pure)
def rssi_strength(rssi):
    """Map an RSSI reading to a 0..1 strength (1 = near centre = strongest).
    Units unconfirmed on the real module; see the module note at the top."""
    if rssi is None:
        return 0.4
    v = (float(rssi) - RSSI_FLOOR) / (RSSI_CEIL - RSSI_FLOOR)
    return max(0.0, min(1.0, v))


def epc_bearing(epc):
    """A stable 0..359 bearing per EPC (FNV-1a hash), so a tag keeps its spot on
    the radar as the population changes -- as the firmware does for its blips."""
    h = 2166136261
    for c in epc.encode():
        h ^= c
        h = (h * 16777619) & 0xFFFFFFFF
    return (h >> 8) % 360


def fake_tid(epc_hex):
    """A deterministic, plausible 12-byte (96-bit) TID for a fake tag: an Impinj
    Monza-style header (E2 80 11 60) + an XTID word + a per-EPC 48-bit serial."""
    h = 2166136261
    for c in epc_hex.encode():
        h ^= c
        h = (h * 16777619) & 0xFFFFFFFF
    serial = bytes((h >> (8 * (i % 4))) & 0xFF for i in range(6))
    return bytes([0xE2, 0x80, 0x11, 0x60, 0x20, 0x00]) + serial


# ---------------------------------------------------------------- tag table
class TagTable:
    """Unique EPCs seen, with per-tag read count and last RSSI. UI-side state,
    touched only by the main thread (the reader thread hands it raw events)."""

    def __init__(self, cap=64):
        self.cap = cap
        self.tags = {}            # epc -> {epc, rssi, count, first, last}
        self.order = []           # epcs, insertion order
        self.total_reads = 0
        self._mark = set()        # epcs present at the last stats mark

    def update(self, epc, rssi):
        """Record one read. Returns True if this EPC is newly seen."""
        now = time.time()
        self.total_reads += 1
        t = self.tags.get(epc)
        if t is None:
            if len(self.order) >= self.cap:          # evict oldest-seen
                old = min(self.order, key=lambda e: self.tags[e]["last"])
                self.order.remove(old)
                del self.tags[old]
            self.tags[epc] = {"epc": epc, "rssi": rssi, "count": 1,
                              "first": now, "last": now}
            self.order.append(epc)
            return True
        t["count"] += 1
        t["last"] = now
        if rssi is not None:
            t["rssi"] = rssi
        return False

    def rows(self):
        return [self.tags[e] for e in self.order]

    def unique(self):
        return len(self.order)

    def mark(self):
        """Snapshot the current population; new_since() counts arrivals after it."""
        self._mark = set(self.order)

    def new_since(self):
        return sum(1 for e in self.order if e not in self._mark)

    def clear(self):
        self.tags.clear()
        self.order.clear()
        self.total_reads = 0
        self._mark = set()

    def csv(self):
        """Inventory / evidence CSV text: one row per unique tag."""
        lines = ["epc,count,rssi,first_seen,last_seen"]
        for t in self.rows():
            rssi = "" if t["rssi"] is None else str(t["rssi"])
            lines.append("%s,%d,%s,%.0f,%.0f" % (t["epc"], t["count"], rssi,
                                                 t["first"], t["last"]))
        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- which port
def _setting_port():
    if "cp0" in globals():
        return cp0.setting("UHF_PORT")
    return os.environ.get("CP0_UHF_PORT")


def _usb_uhf():
    """A USB UHF reader serialdev is sure about (its USB strings say UHF), or None.
    strict: a bare CH340/CP210x may be a mesh node, so it is never guessed."""
    if serialdev is None:
        return None
    try:
        p = serialdev.find("uhf", strict=True)
    except Exception:  # noqa: BLE001
        return None
    return p["dev"] if p else None


def pick_port(setting=_setting_port, usb=_usb_uhf):
    """UHF_PORT setting, else a USB UHF reader serialdev recognises, else the
    cap's UART (DEFAULT_PORT)."""
    return setting() or usb() or DEFAULT_PORT


# ---------------------------------------------------------------- the reader
class UhfReader:
    """One handle to the UHF module (or the fake source). The UI needs: open,
    start/stop/toggle (inventory), drain (new reads), the tag ops (read_bank,
    write_bank, lock_bank, kill, select/clear_filter, set_power), close, and
    .connected / .scanning / .version / .fake / .error / .status for display."""

    def __init__(self, port=None):
        self.port = port or pick_port()
        if _HEADLESS and os.environ.get("CP0_UHF_REAL") != "1":
            self.fake = True
        else:
            self.fake = not (self.port and os.path.exists(self.port))
        self.connected = False
        self.scanning = False
        self.version = None
        self.error = None
        self._ser = None
        self._buf = bytearray()
        self._q = queue.Queue()            # inventory tag events (epc, rssi)
        self._cmd_q = queue.Queue()        # one-shot command requests
        self._stop = threading.Event()
        self._thread = None
        self._fake_pool = []
        self._fake_rssi = {}
        self._filter_epc = None            # bytes: active tag select (hw + fake)
        self._req_lock = threading.Lock()  # guards a request's started/cancelled
        self._read_fails = 0               # consecutive serial read errors
        self._hunt_rssi = -60.0            # fake random-walk state for hunt

    @property
    def status(self):
        if self.error:
            return "serial err"
        if self.fake:
            return "fake"
        if not self.connected:
            return "no module"
        return ("v" + self.version) if self.version else "module"

    # -- lifecycle ----------------------------------------------------------
    def open(self):
        if self.fake:
            self.connected = True
            self.version = "fake"
            self._make_fake_pool()
            self._spawn(self._fake_loop)
            return
        try:
            import serial  # pyserial; device only. pip install --user pyserial if absent.
            self._ser = serial.Serial(self.port, BAUD, timeout=0.1)
            self.connected = True
            self._ser.write(a0_frame(CMD_VERSION))   # ask for the firmware version
            self._spawn(self._serial_loop)
        except Exception as e:  # noqa: BLE001
            # Stay disconnected: no simulated tags behind a real port that failed,
            # the title shows "serial err" and every command returns no reply.
            self.error = "%s: %s" % (type(e).__name__, e)
            self.connected = False
            self._ser = None

    def _spawn(self, target):
        self._stop.clear()
        self._thread = threading.Thread(target=target, daemon=True)
        self._thread.start()

    def start(self):
        self.scanning = True

    def stop(self):
        self.scanning = False
        if not self.fake and self._ser is not None:
            self._safe_write(a0_frame(CMD_STOP_INV))
            self._safe_write(bb_frame(CMD_STOP_INV))

    def toggle(self):
        self.stop() if self.scanning else self.start()

    def drain(self):
        """All tag reads seen since the last call: list of (epc, rssi)."""
        out = []
        try:
            while True:
                out.append(self._q.get_nowait())
        except queue.Empty:
            pass
        return out

    def close(self):
        self.scanning = False
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None
        if self._ser is not None:
            self._safe_write(a0_frame(CMD_STOP_INV))  # leave the module not scanning
            try:
                self._ser.close()
            except Exception:  # noqa: BLE001
                pass
            self._ser = None

    # -- command / reply (request-response over the reader thread) -----------
    def command(self, cmd, payload=b"", timeout=2.8):
        """Send one command and return its reply payload bytes (or None). In fake
        mode a simulated reply is returned. Blocks the caller; the serial write
        runs on the reader thread so the port stays single-owner."""
        if self.fake:
            return self._fake_command(cmd, bytes(payload))
        if self._ser is None or not self.connected:
            return None
        ev = threading.Event()
        wait = timeout + 0.6
        req = {"cmd": cmd, "payload": bytes(payload), "ev": ev, "reply": None,
               "timeout": timeout, "expires": time.time() + wait,
               "started": False, "cancelled": False}
        self._cmd_q.put(req)
        if not ev.wait(wait):
            with self._req_lock:
                if not req["started"]:
                    req["cancelled"] = True       # never sent: the worker drops it
        return req["reply"]

    # -- high-level tag operations (ports of uhf_expansion.c) ----------------
    def select(self, epc_hex):
        """Set the module's EPC-match filter so only this tag answers (0x85).
        Also used to point the fake source at a hunt/target tag. Returns True
        only on an acknowledged select."""
        epc = bytes.fromhex(epc_hex)
        self._filter_epc = epc
        reply = self.command(CMD_SELECT, bytes([0x00, len(epc)]) + epc, timeout=1.2)
        return reply is not None and len(reply) >= 1 and reply[0] == 0x10

    def clear_filter(self):
        self._filter_epc = None
        reply = self.command(CMD_SELECT, b"\x01", timeout=0.8)
        return reply is not None and len(reply) >= 1 and reply[0] == 0x10

    def read_bank(self, bank, word_addr=0, word_count=4, key=ZERO_KEY, epc=None):
        """Read `word_count` 16-bit words from `bank` (0x81). If `epc` is given,
        select that tag first. Returns parse_read_reply()'s dict."""
        self.scanning = False
        if epc and not self.select(epc):
            return {"ok": False, "err": tag_error(SELECT_FAILED), "code": SELECT_FAILED}
        payload = bytes([bank, 0, 0, 0, word_addr & 0xFF, 0, word_count, 0]) + bytes(key)
        return parse_read_reply(self.command(CMD_READ, payload, timeout=2.8))

    def write_bank(self, bank, data_hex, word_addr=0, key=ZERO_KEY, epc=None):
        """Write `data_hex` (whole words) into `bank` (0x82). Returns the status
        byte (0x10 == ok), SELECT_FAILED if the target tag couldn't be selected
        (nothing is written), or None on timeout."""
        self.scanning = False
        if epc and not self.select(epc):
            return SELECT_FAILED
        data = bytes.fromhex(data_hex)
        wc = len(data) // 2
        payload = bytes(key) + bytes([bank, 0, 0, 0, word_addr & 0xFF, 0, wc]) + data
        return reply_status(self.command(CMD_WRITE, payload, timeout=3.2))

    def write_epc(self, new_epc_hex, old_epc=None, key=ZERO_KEY):
        """Clone: overwrite the EPC bank with a new EPC (word 2 onward, after the
        CRC+PC words). Returns the status byte."""
        return self.write_bank(BANK_EPC, new_epc_hex, word_addr=2, key=key, epc=old_epc)

    def lock_bank(self, bank, lock=True, key=ZERO_KEY, epc=None):
        """Lock/unlock a memory bank (0x83). Returns the status byte, or
        SELECT_FAILED (nothing sent) if the target tag couldn't be selected."""
        self.scanning = False
        if epc and not self.select(epc):
            return SELECT_FAILED
        payload = bytes(key) + bytes([LOCK_BANK.get(bank, 0x03), 0x01 if lock else 0x00])
        return reply_status(self.command(CMD_LOCK, payload, timeout=3.2))

    def kill(self, kill_key, epc=None):
        """Permanently kill a tag (0x84 kill password). UNVERIFIED -- not in
        MTools' drivers; standard EPC Gen2 opcode. Returns the status byte, or
        SELECT_FAILED (nothing sent) if the target tag couldn't be selected."""
        self.scanning = False
        if epc and not self.select(epc):
            return SELECT_FAILED
        return reply_status(self.command(CMD_KILL, bytes(kill_key), timeout=3.0))

    def set_power(self, dbm):
        """Set RF output power in dBm (0x76). Lower power shrinks read range --
        handy in hunt mode. Returns True on an acknowledged reply."""
        return self.command(CMD_SET_POWER, bytes([dbm & 0xFF]), timeout=1.0) is not None

    # -- serial path (device only) ------------------------------------------
    def _safe_write(self, frame):
        try:
            self._ser.write(frame)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _read(self, n):
        """One serial read. Persistent errors mark the reader disconnected
        (status "serial err") and fail any queued commands; a later good read
        recovers."""
        try:
            data = self._ser.read(n)
        except Exception as e:  # noqa: BLE001
            self._read_fails += 1
            if self._read_fails >= SERIAL_FAIL_LIMIT and self.connected:
                self.connected = False
                self.error = "serial read: %s: %s" % (type(e).__name__, e)
                self._fail_pending()
            time.sleep(0.05)
            return b""
        if self._read_fails >= SERIAL_FAIL_LIMIT:
            self.connected = True
            self.error = None
        self._read_fails = 0
        return data or b""

    def _fail_pending(self):
        """Release every queued caller with no reply (the module is gone)."""
        while True:
            try:
                req = self._cmd_q.get_nowait()
            except queue.Empty:
                return
            req["ev"].set()

    def _serial_loop(self):
        last_cmd = 0.0
        while not self._stop.is_set():
            try:
                req = self._cmd_q.get_nowait()
            except queue.Empty:
                req = None
            if req is not None:
                self._run_serial_command(req)
                continue
            now = time.time()
            if self.scanning and self.connected and now - last_cmd >= INVENTORY_PERIOD:
                last_cmd = now
                self._safe_write(a0_frame(CMD_START_INV, b"\x01"))
            data = self._read(256)
            if data:
                self._buf.extend(data)
                if len(self._buf) > 2048:
                    del self._buf[:len(self._buf) - 1024]
                for proto, cmd, payload in extract_frames(self._buf):
                    self._handle(proto, cmd, payload)
            else:
                time.sleep(0.01)

    def _run_serial_command(self, req):
        """Send a one-shot command and collect its reply, feeding any stray
        inventory frames that arrive to the tag queue meanwhile. A request whose
        caller already gave up (or would give up before the reply window ends)
        is dropped unsent, so a timed-out write can't land on a tag later."""
        now = time.time()
        with self._req_lock:
            if req["cancelled"] or not self.connected or now + req["timeout"] > req["expires"]:
                req["cancelled"] = True
                req["ev"].set()
                return
            req["started"] = True
        if self.scanning:
            self._safe_write(a0_frame(CMD_STOP_INV))  # tag ops need inventory paused
        if not self._safe_write(a0_frame(req["cmd"], req["payload"])):
            req["ev"].set()
            return
        deadline = time.time() + req["timeout"]
        while time.time() < deadline and not self._stop.is_set() and self.connected:
            data = self._read(128)
            if data:
                self._buf.extend(data)
                for proto, cmd, payload in extract_frames(self._buf):
                    if proto == "a0" and cmd == req["cmd"]:
                        req["reply"] = payload
                    else:
                        self._handle(proto, cmd, payload)
                if req["reply"] is not None:
                    break
            else:
                time.sleep(0.01)
        req["ev"].set()

    def _handle(self, proto, cmd, payload):
        if proto == "a0":
            if cmd == CMD_VERSION and len(payload) >= 3:
                self.version = "%d.%d.%d" % (payload[0], payload[1], payload[2])
            elif cmd == CMD_START_INV:
                r = parse_a0_realtime(payload)
                if r:
                    self._q.put(r)
        else:  # bb notify
            r = parse_bb_inventory(payload)
            if r:
                self._q.put(r)

    # -- fake path ----------------------------------------------------------
    def _make_fake_pool(self, n=7):
        self._fake_pool, self._fake_rssi = [], {}
        while len(self._fake_pool) < n:
            epc = bytes(random.randint(0, 255) for _ in range(12)).hex().upper()
            if valid_epc(epc) and epc not in self._fake_rssi:
                self._fake_pool.append(epc)
                self._fake_rssi[epc] = random.uniform(RSSI_FLOOR + 3, RSSI_CEIL - 3)

    def _fake_loop(self):
        while not self._stop.is_set():
            if self.scanning:
                if self._filter_epc is not None:      # hunt: emit only the target,
                    epc = self._filter_epc.hex().upper()
                    self._hunt_rssi = max(RSSI_FLOOR, min(  # with a wandering RSSI
                        RSSI_CEIL, self._hunt_rssi + random.uniform(-6, 6)))
                    self._q.put((epc, int(self._hunt_rssi)))
                elif self._fake_pool:
                    for epc in random.sample(self._fake_pool,
                                             random.randint(1, min(4, len(self._fake_pool)))):
                        self._q.put((epc, int(self._fake_rssi[epc] + random.uniform(-4, 4))))
                time.sleep(INVENTORY_PERIOD)
            else:
                time.sleep(0.05)

    def _fake_command(self, cmd, payload):
        """Simulate a module reply so every command screen previews off-device."""
        if cmd == CMD_SELECT:
            if payload[:1] == b"\x00" and len(payload) >= 2:
                self._filter_epc = payload[2:2 + payload[1]]
            else:
                self._filter_epc = None
            return b"\x10"
        if cmd in (CMD_SET_POWER,):
            return b"\x10"
        if cmd == CMD_READ:
            return self._fake_read_reply(payload)
        if cmd == CMD_WRITE:
            # Reflect an EPC clone in the inventory so the write is visible.
            bank = payload[4]
            data = payload[11:]
            if bank == BANK_EPC and valid_epc(data.hex().upper()):
                new = data.hex().upper()
                self._fake_rssi[new] = self._fake_rssi.get(new, -50.0)
                if new not in self._fake_pool:
                    self._fake_pool.append(new)
            return b"\x10"
        if cmd == CMD_LOCK:
            return b"\x10"
        if cmd == CMD_KILL:
            if self._filter_epc is not None:          # a killed tag goes silent
                e = self._filter_epc.hex().upper()
                if e in self._fake_pool:
                    self._fake_pool.remove(e)
            return b"\x10"
        if cmd == CMD_VERSION:
            return bytes([1, 0, 0])
        return b"\x10"

    def _fake_read_reply(self, payload):
        """Build a realistic 0x81 read reply for the selected/fake tag so
        parse_read_reply() returns believable bank data."""
        bank, word_count = payload[0], payload[6]
        epc_hex = (self._filter_epc.hex().upper() if self._filter_epc
                   else (self._fake_pool[0] if self._fake_pool else "E20000112233445566778899"))
        epc = bytes.fromhex(epc_hex)
        want = (word_count or 6) * 2
        if bank == BANK_TID:
            data = fake_tid(epc_hex)[:want] or fake_tid(epc_hex)
        elif bank == BANK_USER:
            data = bytes(((i * 7 + 3) & 0xFF) for i in range(want))
        elif bank == BANK_RESERVED:
            data = bytes(want)                        # kill + access passwords (zero)
        else:                                         # EPC bank
            data = (epc + bytes(want))[:want]
        read_len = len(data)
        pc = (len(epc) // 2) << 11
        record = bytes([pc >> 8, pc & 0xFF]) + epc + data
        return bytes([0x01, 0x00, len(record)]) + record + bytes([read_len])
