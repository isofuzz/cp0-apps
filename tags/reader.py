"""Reader backends for the nfc app: PN532Killer (USB) and the ST25R3916 NFC cap.

All hardware I/O lives here so the UI (main.py) never touches a serial port, SPI
or a subprocess. The app auto-selects a backend at startup:

  * serial: a PN532Killer v1.1 on /dev/ttyACM0. We build/parse PN532 UART frames
    with pyserial, talking to it as a plain PN532. Self-contained, no external CLI.
    (On the device the official pn532-python client at ~/.local/share/pn532killer
    is a fallback for the advanced sniff / LF modes, which use PN532Killer firmware
    commands rather than stock PN532 ones.) This path is unchanged.
  * st25r:  the M5Stack "Cap CC1101 & NFC" (U219) onboard ST25R3916, driven over
    /dev/spidev0.2 by st25r.py. Picked when there's no PN532Killer but the cap is
    plugged in and its chip answers. Recognizes and reads a Type-A tag UID; emulate,
    sniff and LF are stubbed there (see st25r.py).
  * fake:   headless preview (no reader): serves one sample MIFARE Classic tag plus
    plausible sniff / LF samples so every screen previews without hardware.

Selection priority: PN532Killer (/dev/ttyACM0) first, else the ST25R3916 cap
(/dev/spidev0.2 and a live chip), else fake. Which one is live shows in .status.

Needs on-device verification: every real-serial path below (connect, SAM config,
read_tag, read of block/page data, emulate, stop) is written best-effort from
the PN532 User Manual (NXP UM0701-02) and the PN532Killer docs. None of it has
been run against the hardware; frame timing, the InListPassiveTarget parse, the
MIFARE auth/read loop and TgInitAsTarget emulation all need bench confirmation.
On any serial error a call returns None / False so the UI never crashes.
"""
import os
import time

import st25r                                    # ST25R3916 cap backend (device-only I/O)
import usbdev                                    # classify ttyACM: proxmark vs killer vs plain
import proxmark                                  # Proxmark3/5 client driver (hf mf autopwn)

try:
    import cp0
    _HEADLESS = cp0.HEADLESS
except Exception:  # noqa: BLE001 - reader can be imported standalone
    _HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

PORT = os.environ.get("CP0_NFC_PORT", "/dev/ttyACM0")
BAUD = 115200

# ---- PN532 UART framing ----------------------------------------------------
_ACK = bytes([0x00, 0x00, 0xFF, 0x00, 0xFF, 0x00])
_WAKE = bytes([0x55, 0x55] + [0x00] * 14)   # long preamble wakes the UART HSU
_HOST = 0xD4                                 # TFI host -> PN532
_PN532 = 0xD5                                # TFI PN532 -> host


def _frame(data):
    """Wrap a command body (starting with the TFI) in a PN532 normal frame."""
    n = len(data)
    lcs = (-n) & 0xFF
    dcs = (-sum(data)) & 0xFF
    return bytes([0x00, 0x00, 0xFF, n, lcs]) + bytes(data) + bytes([dcs, 0x00])


# ---- tag typing ------------------------------------------------------------
def classify(atqa, sak):
    """Best-effort tag family + capacity from ATQA (SENS_RES) and SAK (SEL_RES).
    atqa: 2-byte int (e.g. 0x0004), sak: int. Returns (type_str, size_str)."""
    a, s = atqa & 0xFFFF, sak & 0xFF
    if s in (0x08, 0x28, 0x88):
        return "MIFARE Classic 1K", "1024 B"
    if s in (0x18,):
        return "MIFARE Classic 4K", "4096 B"
    if s in (0x09,):
        return "MIFARE Mini", "320 B"
    if s == 0x00:
        # Ultralight / NTAG family all answer ATQA 0x0044, SAK 0x00; the exact
        # part (UL / NTAG213/215/216) only shows in the capability/version page.
        return "MIFARE Ultralight / NTAG", "~ up to 888 B"
    if s == 0x20:
        return "ISO14443-4 (DESFire/JCOP)", "variable"
    if a == 0x0044 and s == 0x00:
        return "NTAG", "variable"
    return "ISO14443A tag", "unknown"


def family(type_str):
    """Coarse card family from a type string, for routing the best attack and the
    saved-dump schema: 'classic' | 'ultralight' | 'desfire' | 'iso15693' | 'unknown'."""
    t = (type_str or "").lower()
    if "classic" in t or "mini" in t:
        return "classic"
    if "ultralight" in t or "ntag" in t:
        return "ultralight"
    if "desfire" in t or "jcop" in t or "iso14443-4" in t or "iso-dep" in t:
        return "desfire"
    if "15693" in t or "icode" in t or "iso15" in t:
        return "iso15693"
    return "unknown"


def _hex(b):
    return " ".join("%02X" % x for x in b)


def id_exchange(card):
    """Reconstruct the low-level ISO14443A identification handshake for a read
    tag, as [(who, hex), ...]. Derived from the tag's own UID / ATQA / SAK (not a
    live sniff), so the raw 'v' view + the teaching text render anywhere, with no
    hardware. This is exactly the REQA -> ATQA -> anticollision -> SELECT -> SAK
    the reader ran to wake the card; the memory dump comes after it."""
    out = [("reader>tag", "26"),                       # REQA ("anyone there?")
           ("tag>reader", "%02X %02X" % (card.get("atqa", 0) & 0xFF,
                                         (card.get("atqa", 0) >> 8) & 0xFF))]
    uid = [p for p in str(card.get("uid", "")).split() if p]
    if len(uid) >= 4:
        u4 = uid[:4]
        bcc = 0
        for b in u4:
            try:
                bcc ^= int(b, 16)
            except ValueError:
                bcc = 0
        out.append(("reader>tag", "93 20"))            # anticollision
        out.append(("tag>reader", " ".join(u4) + " %02X" % bcc))   # UID + BCC
        out.append(("reader>tag", "93 70 " + " ".join(u4)))        # SELECT
        out.append(("tag>reader", "%02X  (SAK)" % (card.get("sak", 0) & 0xFF)))
    return out


# Common MIFARE Classic default keys, tried per sector (Flipper / Bruce / mfoc
# ship the same well-known set). Most access-control / transit / hotel cards
# left one or more sectors on a factory key; we report which unlocked.
DEFAULT_KEYS = [
    "FFFFFFFFFFFF", "A0A1A2A3A4A5", "D3F7D3F7D3F7", "000000000000",
    "B0B1B2B3B4B5", "4D3A99C351DD", "1A982C7E459A", "AABBCCDDEEFF",
    "714C5C886E97", "587EE5F9350F", "A0478CC39091", "533CB6C723F6",
    "8FD0A4F256E9",
]

_SECTORS = {"MIFARE Classic 1K": 16, "MIFARE Classic 4K": 40, "MIFARE Mini": 5}


def sector_count(type_str):
    return _SECTORS.get(type_str, 0)


def _sector_layout(total):
    """Yield (sector, first_block, n_blocks). Sectors 0-31 hold 4 blocks, 32+
    hold 16 (the 4K layout); 1K and Mini only reach the 4-block sectors."""
    for s in range(total):
        if s < 32:
            yield s, s * 4, 4
        else:
            yield s, 128 + (s - 32) * 16, 16


def _key_dictionary():
    """The MIFARE Classic key dictionary tried per sector: the built-in
    DEFAULT_KEYS plus any 12-hex-per-line keys in data/keys.txt (so a Proxmark /
    mfoc dictionary can be dropped in to crack more sectors)."""
    keys, seen = list(DEFAULT_KEYS), set(DEFAULT_KEYS)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "keys.txt")
    try:
        with open(path) as f:
            for line in f:
                k = line.strip().upper()
                if len(k) == 12 and all(c in "0123456789ABCDEF" for c in k) and k not in seen:
                    keys.append(k)
                    seen.add(k)
    except OSError:
        pass
    return keys


def _merge_keys_txt(data_dir, keymap):
    """Append newly recovered keys (12 hex, uppercase) to data/keys.txt, deduped, so
    the PN532Killer's dictionary attack can reuse Proxmark-recovered keys next time."""
    path = os.path.join(data_dir, "keys.txt")
    have = set()
    try:
        with open(path) as f:
            for line in f:
                k = line.strip().upper()
                if len(k) == 12:
                    have.add(k)
    except OSError:
        pass
    new = sorted(k for k in {str(v).upper() for v in keymap.values()}
                 if len(k) == 12 and all(c in "0123456789ABCDEF" for c in k) and k not in have)
    if not new:
        return
    try:
        with open(path, "a") as f:
            for k in new:
                f.write(k + "\n")
    except OSError:
        pass


# ---- the reader ------------------------------------------------------------
class Reader:
    """One handle to whatever NFC reader is attached. backend is 'serial'
    (PN532Killer over USB), 'st25r' (the onboard ST25R3916 NFC cap) or 'fake'
    (headless preview). The UI only needs: read_tag, emulate, stop_emulate, sniff,
    lf_read, close, plus .backend / .status for display."""

    # PN532Killer firmware work modes (SetWorkMode = vendor cmd 0xAC). The killer
    # has NO physical switch -- mode is firmware-only, so the app must set it.
    WORK_MODES = {"reader": 1, "emulator": 2, "sniffer": 3}
    _MODE_NAME = {1: "reader", 2: "emulator", 3: "sniffer"}

    def __init__(self, port=PORT):
        self.port = port
        self._ser = None
        self._st25r = None            # active ST25R3916 (cap SPI or unit I2C)
        self._emulating = False
        self.is_killer = False
        self.work_mode = None         # current PN532Killer work mode (reader/sniffer/emulator)
        self.backend = None
        self.pm_model = None          # 'pm3' | 'pm5' when a Proxmark is the backend
        self.pm_port = None           # the ttyACM a Proxmark enumerated on
        self._pm = None               # the usbdev classification record for it
        self._pm_sim = None           # live `hf mf sim` subprocess while emulating
        self._last_dump_json = None   # path of the most recent Proxmark dump (for sim/clone)
        self.status = "..."
        self._last_heavy = 0.0        # last SPI/I2C chip probe, to throttle retries
        self.detect(force=True)

    # -- detection / hotplug -------------------------------------------------
    def detect(self, force=False):
        """(Re)select the backend for whatever reader is attached *right now*.
        Safe to call every frame: it is cheap while a reader stays put (a path
        check), and the SPI-cap / I2C-unit chip probes are throttled so an absent
        cap/unit is not re-powered on every call. This is what makes plugging a
        reader in (or out) take effect without relaunching the app.

        Priority: PN532Killer (USB /dev/ttyACM0) -> ST25R3916 cap (SPI
        /dev/spidev0.2) -> ST25R3916 Unit (I2C 0x50) -> none. Returns True if the
        backend changed."""
        prev = self.backend
        if _HEADLESS and os.environ.get("CP0_REAL") != "1":
            want = "fake"
        else:
            want = self._classify_usb()     # 'proxmark' | 'serial' | 'chip'

        # Fast path: the desired backend is already live and still present.
        if want == "fake" and self.backend == "fake":
            return False
        if want == "proxmark" and self.backend == "proxmark" and self._pm \
                and os.path.exists(self._pm["dev"]):
            return False
        if want == "serial" and self.backend == "serial" and self._ser is not None:
            return False
        if want == "chip" and self.backend in ("st25r", "unit") and self._st25r is not None:
            if self.backend == "unit" or os.path.exists(st25r.SPI_DEV_PATH):
                return False

        # Throttle the (heavier) cap/unit probe so a board with no cap/unit is not
        # power-cycled every frame; a manual rescan passes force=True.
        if want == "chip":
            now = time.time()
            if not force and self.backend in ("none",) and (now - self._last_heavy) < 2.0:
                return False
            self._last_heavy = now

        self._teardown()
        if want == "fake":
            self.backend, self.status = "fake", "fake"
        elif want == "proxmark":
            # Driven via the pm3 client subprocess -- we do NOT open the port here
            # (the client owns it), so no _connect() and no PN532 framing ever hits
            # a Proxmark.
            self.backend = "proxmark"
            self.pm_model = (self._pm or {}).get("model") or "pm3"
            self.pm_port = (self._pm or {}).get("dev")
            self.status = "Proxmark 5" if self.pm_model == "pm5" else "Proxmark3"
        elif want == "serial":
            self.backend, self.status = "serial", os.path.basename(self.port)
            self._connect()
        else:  # chip: cap first, then the I2C unit
            if os.path.exists(st25r.SPI_DEV_PATH) and self._open_st25r():
                self.backend, self.status = "st25r", "cap st25r"
            else:
                unit = self._open_unit()
                if unit is not None:
                    self._st25r = unit
                    self.backend, self.status = "unit", "unit nfc"
                else:
                    self.backend, self.status = "none", "no reader"
        return self.backend != prev

    def _classify_usb(self):
        """Decide the USB backend from the ttyACM devices present right now, keying on
        the USB descriptor (usbdev) BEFORE any backend opens the port. A Proxmark
        (manufacturer 'proxmark.org') is driven via the pm3 client; any other ttyACM
        is the PN532Killer serial path. Sets self._pm / self.port as a side effect.
        Returns 'proxmark' | 'serial' | 'chip'. Falls back to the old path-exists test
        if sysfs enumeration ever fails, so the killer path can never regress."""
        try:
            acms = usbdev.acm_devices()
        except Exception:  # noqa: BLE001 - detection must never crash the app
            return "serial" if os.path.exists(self.port) else "chip"
        pm = next((a for a in acms if a["kind"] == "proxmark"), None)
        if pm:
            self._pm = pm
            return "proxmark"
        self._pm = None
        # No Proxmark: keep the configured port if it's still present (unchanged
        # behaviour when only a killer is attached), else fall to the first ttyACM.
        if any(a["dev"] == self.port for a in acms) or os.path.exists(self.port):
            return "serial"
        if acms:
            self.port = acms[0]["dev"]
            return "serial"
        return "chip"

    def _teardown(self):
        """Drop any open handle so detect() can switch backends cleanly."""
        self.stop_emulate()
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:  # noqa: BLE001
                pass
            self._ser = None
        if self._st25r is not None:
            try:
                self._st25r.close()
            except Exception:  # noqa: BLE001
                pass
            self._st25r = None

    def _open_unit(self):
        """An ST25R3916 NFC Unit on the I2C bus, or None. Never raises."""
        try:
            return st25r.open_unit()
        except Exception:  # noqa: BLE001
            return None

    def _open_st25r(self):
        """Bring up the ST25R3916 cap; True only if the chip answers its
        IC-identity probe. Untested on device."""
        try:
            r = st25r.St25r3916()
            if r.open() and r.present:
                self._st25r = r
                return True
            r.close()
        except Exception:  # noqa: BLE001
            pass
        return False

    # -- lifecycle ----------------------------------------------------------
    def _port_holder(self):
        """PID of another process holding self.port, or None. Lets _connect tell a
        genuinely-absent killer apart from one whose /dev/ttyACM is locked by an
        orphaned client (the exact failure that mislabelled the killer as a plain
        PN532 when an SSH `dump` timed out and leaked its serial handle). Pure
        /proc scan, read-only, never raises."""
        try:
            import glob
            target = os.path.realpath(self.port)
            me = os.getpid()
            for fd_dir in glob.glob("/proc/[0-9]*/fd/*"):
                try:
                    if os.path.realpath(fd_dir) == target:
                        pid = int(fd_dir.split("/")[2])
                        if pid != me:
                            return pid
                except (OSError, ValueError):
                    continue
        except Exception:  # noqa: BLE001
            pass
        return None

    def _connect(self):
        """Open the port and put the PN532 in normal SAM mode. Untested on
        device."""
        try:
            import serial  # pyserial; only imported on the device
            # A stale holder (orphaned client that leaked the handle) leaves the chip
            # half-driven; opening anyway misdetects it as a plain PN532. Bail with a
            # clear status instead so detect() doesn't mislabel the backend.
            holder = self._port_holder()
            if holder is not None:
                self._ser = None
                self.backend = "none"
                self.status = "port busy (pid %d)" % holder
                return
            # exclusive=True: a second opener fails fast rather than corrupting the
            # UART mid-command (so we never half-open and misread the dongle).
            try:
                self._ser = serial.Serial(self.port, BAUD, timeout=0.3, exclusive=True)
            except TypeError:                     # very old pyserial: no exclusive kw
                self._ser = serial.Serial(self.port, BAUD, timeout=0.3)
            # The PN532Killer's CH340 UART holds the chip unresponsive while DTR/RTS
            # are asserted (pyserial raises them on open). Drop both before talking.
            try:
                self._ser.dtr = False
                self._ser.rts = False
            except Exception:  # noqa: BLE001
                pass
            self._ser.write(_WAKE)
            time.sleep(0.05)
            # SAMConfiguration: normal mode, no timeout, no IRQ.
            self._cmd([0x14, 0x01, 0x00, 0x01], read=True)
            # Identify the dongle: the PN532Killer answers its vendor command 0xAA
            # with status 0x00; a plain PN532 does not. Label the UI accordingly.
            self.is_killer = False
            try:
                chk = self._cmd([0xAA], timeout=0.4)
                self.is_killer = chk is not None and len(chk) >= 1 and chk[0] == 0x00
            except Exception:  # noqa: BLE001
                pass
            self.status = "PN532Killer" if self.is_killer else "PN532"
            # Firmware-only work mode (no physical switch on the killer): force
            # READER so InListPassiveTarget actually sees tags. Without this the
            # killer may sit in sniffer/emulator mode and every scan finds nothing
            # (the exact "no tag" symptom seen 2026-12-19, fixed by this call).
            if self.is_killer:
                self.set_work_mode("reader")
        except Exception as e:  # noqa: BLE001
            self._ser = None
            self.backend = "fake"
            self.status = "serial err"

    def set_work_mode(self, mode, index=0):
        """Set the PN532Killer firmware work mode via vendor cmd 0xAC mode+type+index
        (NFC-funs command doc). mode: 'reader'/'sniffer'/'emulator'; type=01 (Mifare1K);
        index: for SNIFFER, 0=sniff-without-tag (mfkey32v2) / 1=sniff-with-tag (mfkey64);
        for EMULATOR, the slot. Reads back the status byte. (The doc notes you must pass
        through PN532/reader mode when switching between sniffer/emulator.)"""
        mval = self.WORK_MODES.get(str(mode).lower())
        if mval is None or self._ser is None or not self.is_killer:
            return False
        try:
            resp = self._cmd([0xAC, mval, 0x01, index & 0xFF], read=True)
        except Exception:  # noqa: BLE001
            return False
        ok = resp is not None and len(resp) >= 1 and resp[0] == 0x00
        if ok:
            self.work_mode = self._MODE_NAME.get(mval, str(mode).lower())
        return ok

    def read_sniff_data(self, with_tag):
        """ReadSniffData (0x20): fetch the killer's captured-nonce buffer. Param
        type=01(Mifare1K)+tag(1=with-tag/mfkey64, 0=without-tag/mfkey32v2). Returns the
        raw _cmd payload ([type][tag] + fixed-width LE records) or b'' on no reply."""
        r = self._cmd([0x20, 0x01, 0x01 if with_tag else 0x00], read=True, timeout=1.5)
        return bytes(r) if r else b""

    def set_sniff_uid(self, uid_bytes):
        """Load the sniff-tag's UID (WriteEmulator 0x1E, tagindex 0x11) so the killer
        presents it during sniff-without-tag, giving the reader a phantom to auth."""
        b0 = bytes(uid_bytes[:4]) + b"\x00" * 12
        self._cmd([0x1E, 0x01, 0x11, 0x00, 0x00] + list(b0))      # write block 0
        self._cmd([0x1E, 0x01, 0x11, 0xFF, 0xFF] + [0x00] * 16)   # commit

    def get_work_mode(self):
        """Last-set work mode ('reader'/'sniffer'/'emulator') or None. The killer
        has no reliable mode-readback command, so this reflects what we last set."""
        return self.work_mode

    def sniff_capture(self, seconds=10, poll=None):
        """SNIFF-WITH-TAG (mfkey64): put the killer in sniffer mode index=1, let the
        user tap the REAL fob at its reader for `seconds`, poll ReadSniffData, restore
        reader mode. Returns the latest non-empty ReadSniffData payload for crack_sniff.

        Capture format VALIDATED against the NFC-funs command doc (24-byte LE records);
        a live reader tap is still needed to confirm frames actually populate."""
        if self.backend != "serial" or not self.is_killer or self._ser is None:
            return b""
        self.set_work_mode("sniffer", index=1)        # sniff WITH tag
        best = b""
        end = time.time() + max(1, seconds)
        try:
            while time.time() < end:
                data = self.read_sniff_data(with_tag=True)
                if data and len(data) > len(best):
                    best = data
                if poll:
                    poll(max(0, int(end - time.time())), len(best))
                time.sleep(0.4)
            data = self.read_sniff_data(with_tag=True)  # final fetch
            if len(data) > len(best):
                best = data
        finally:
            self.set_work_mode("reader")              # PN532 mode (per the doc)
        return best

    def emulate_capture(self, card, seconds=12, poll=None):
        """SNIFF-WITHOUT-TAG (mfkey32v2): load the fob's UID as the sniff-tag so the
        killer presents a phantom, put it in sniffer mode index=0, let the user tap the
        KILLER on the REAL reader a few times for `seconds`, poll ReadSniffData, restore
        reader mode. Returns the latest non-empty payload for crack_hw.crack_emulate.

        Format VALIDATED against the NFC-funs doc (20-byte LE records); needs a live
        reader tap to confirm the reader actually auths the phantom and frames populate."""
        if self.backend != "serial" or not self.is_killer or self._ser is None:
            return b""
        uid = card.get("uid") if isinstance(card, dict) else None
        if isinstance(uid, str):
            try:
                uid = bytes.fromhex(uid.replace(" ", ""))
            except ValueError:
                uid = None
        if uid:
            self.set_sniff_uid(uid)                   # present the fob's UID as phantom
        self.set_work_mode("sniffer", index=0)        # sniff WITHOUT tag
        best = b""
        end = time.time() + max(1, seconds)
        try:
            while time.time() < end:
                data = self.read_sniff_data(with_tag=False)
                if data and len(data) > len(best):
                    best = data
                if poll:
                    poll(max(0, int(end - time.time())), len(best))
                time.sleep(0.4)
            data = self.read_sniff_data(with_tag=False)
            if len(data) > len(best):
                best = data
        finally:
            self._emulating = False
            self.set_work_mode("reader")
        return best

    def close(self):
        self._teardown()

    # -- what this backend can do, for the CLI / agent ----------------------
    def capabilities(self):
        """What the attached reader can actually do, so the agent never guesses.
        Keys: reader (human name), reads_uid, reads_type2 (NTAG/Ultralight pages),
        classic_default (read Classic sectors that still use a default key),
        classic_keys (recover non-default keys: sniff/nested), emulate, lf (125 kHz),
        libnfc (does libnfc/mfoc/nfc-list see it), note (one line)."""
        b = self.backend
        if b in ("st25r", "unit"):
            where = "the CC1101 & NFC cap (SPI)" if b == "st25r" else "the Unit NFC (Grove I2C)"
            return {
                "reader": where, "reads_uid": True, "reads_type2": True,
                "classic_default": False, "classic_keys": False, "emulate": "uid", "lf": False,
                "libnfc": False,
                "note": ("%s reads a tag's UID and dumps open NTAG/Ultralight pages. It "
                         "can't read a key-protected MIFARE Classic card's data sectors or "
                         "recover its keys, so the current setup gets the UID but not that "
                         "tag's protected data. (libnfc tools like mfoc/nfc-list don't see "
                         "this cap either.)" % where),
            }
        if b == "serial" and self.is_killer:
            return {
                "reader": "the PN532Killer (USB)", "reads_uid": True, "reads_type2": True,
                "classic_default": True, "classic_keys": "sniff/emulate", "emulate": "full", "lf": True,
                "libnfc": "configured as pn532_uart",
                "note": ("the PN532Killer reads UID + Classic default-key sectors; recover a "
                         "hardened fob's keys with `cp0-tool tags sniff` (sniffer mode, tap at the "
                         "real reader -> mfkey64) or `cp0-tool tags emulate` (-> mfkey32v2)."),
            }
        if b == "proxmark":
            return {
                "reader": "a Proxmark3 (USB)", "reads_uid": True, "reads_type2": True,
                "classic_default": True, "classic_keys": "autopwn/sniff", "emulate": "full", "lf": True,
                "libnfc": False,
                "note": "Proxmark3: `cp0-tool tags dump` (autopwn: default keys, darkside, nested).",
            }
        if b == "serial":
            return {"reader": "a PN532 (USB)", "reads_uid": True, "reads_type2": True,
                    "classic_default": True, "classic_keys": False, "emulate": "uid", "lf": False,
                    "libnfc": "configured", "note": "a plain PN532: UID + Classic default-key sectors."}
        if b == "fake":
            return {"reader": "the sample reader (no hardware)", "reads_uid": True, "reads_type2": True,
                    "classic_default": True, "classic_keys": False, "emulate": "uid", "lf": True,
                    "libnfc": False, "note": "no NFC reader attached; this is sample data."}
        return {"reader": "no NFC reader", "reads_uid": False, "reads_type2": False,
                "classic_default": False, "classic_keys": False, "emulate": False, "lf": False,
                "libnfc": False,
                "note": ("no NFC reader is attached. Plug the CC1101 & NFC cap (power off to swap "
                         "a cap) or a PN532Killer on USB.")}

    # -- low-level serial (device only) -------------------------------------
    def _cmd(self, body, read=True, timeout=1.0):
        """Send D4+body, consume the ACK, optionally return the D5 response body
        (the bytes after the response command byte). None on any error.

        Reads incrementally off `in_waiting` and returns the instant a full frame
        is parsed, so it never waits out the timeout on a short reply (a fixed
        read(64) used to stall ~300ms on every command)."""
        if self._ser is None:
            return None
        try:
            self._ser.reset_input_buffer()
            self._ser.write(_frame([_HOST] + list(body)))
            end = time.time() + timeout
            buf = b""
            got_ack = False
            while time.time() < end:
                n = self._ser.in_waiting
                chunk = self._ser.read(n if n else 1)   # read(1) returns on 1st byte
                if chunk:
                    buf += chunk
                if not got_ack:
                    i = buf.find(_ACK)
                    if i < 0:
                        continue
                    got_ack = True
                    buf = buf[i + 6:]           # keep only post-ACK bytes
                    if not read:
                        return b""
                # parse one normal frame: 00 00 FF LEN LCS <D5 cmd ...> DCS 00
                j = buf.find(b"\x00\x00\xFF")
                if j < 0 or len(buf) < j + 5:
                    continue
                ln = buf[j + 3]
                if (ln + buf[j + 4]) & 0xFF != 0:  # bad LEN/LCS: skip this prefix
                    buf = buf[j + 1:]
                    continue
                frame_end = j + 5 + ln + 2         # LEN LCS <ln> DCS POST
                if len(buf) < frame_end:
                    continue
                data = buf[j + 5:j + 5 + ln]
                if len(data) >= 2 and data[0] == _PN532:
                    return bytes(data[2:])         # drop TFI + response-cmd byte
                return None
            return None
        except Exception:  # noqa: BLE001
            return None

    # -- read (primary) -----------------------------------------------------
    def read_tag(self, timeout=0.6):
        """Poll once for a 13.56 MHz ISO14443A target. Returns a card dict or
        None if nothing is in the field. The dict:
          uid (hex str), atqa (int), sak (int), type, size, blocks [(addr,bytes)]
        """
        if self.backend == "fake":
            return _FAKE_TAG() if _fake_present() else None
        if self.backend in ("st25r", "unit"):
            return self._read_tag_st25r()
        if self.backend == "serial":
            return self._read_tag_serial(timeout)
        if self.backend == "proxmark":
            return self._read_tag_proxmark()
        return None                         # "none": no reader attached

    def _read_tag_proxmark(self):
        """`hf 14a info` via the pm3 client -> card dict (uid/atqa/sak/type/size).
        No block dump here (that is dump()/autopwn). None if no tag or no client."""
        if not self.pm_port:
            return None
        info = proxmark.read_tag(self.pm_port)
        if not info or not info.get("uid"):
            # No ISO14443A tag: fall back to an ISO15693 (iCode/vicinity) probe.
            tag15 = proxmark.read_15(self.pm_port)
            if tag15 and tag15.get("uid"):
                return {"uid": tag15["uid"], "atqa": 0, "sak": 0,
                        "type": tag15.get("type") or "ISO15693", "size": "variable",
                        "family": "iso15693", "blocks": [],
                        "dsfid": tag15.get("dsfid"), "afi": tag15.get("afi"),
                        "sectors_unlocked": 0, "sectors_total": 0, "ts": time.time()}
            return None
        atqa, sak = info.get("atqa") or 0, info.get("sak") or 0
        typ, size = classify(atqa, sak)
        return {"uid": info["uid"], "atqa": atqa, "sak": sak,
                "type": typ, "size": size, "family": family(typ), "blocks": [],
                "sectors_unlocked": 0, "sectors_total": sector_count(typ),
                "ts": time.time()}

    def _read_tag_st25r(self):
        """Poll the ST25R3916 cap once for a Type-A tag -> card dict or None.
        UID / type / size only; a full block dump is not implemented on this
        backend yet (st25r.py reads the UID, not sector data). Needs on-device
        verification: the whole SPI activation path is unrun."""
        if self._st25r is None:
            return None
        tag = self._st25r.read_tag()
        if not tag:
            return None
        atqa, sak = tag["atqa"], tag["sak"]
        typ, size = classify(atqa, sak)
        # The ST25R driver reads the UID + ATQA + SAK (the access credential most
        # fob readers use) and, for Type-2 tags (NTAG/Ultralight), the first pages.
        # MIFARE Classic sector data needs Crypto1 auth, which this backend does
        # not do; the USB PN532Killer path does.
        pages = tag.get("pages") or []
        return {"uid": _hex(tag["uid"]), "atqa": atqa, "sak": sak,
                "type": typ, "size": size, "family": family(typ), "blocks": list(pages),
                "sectors_unlocked": 0, "sectors_total": 0,
                "ts": time.time()}

    def _identify_serial(self, timeout=0.6):
        """InListPassiveTarget once -> identity-only card dict (uid/atqa/sak/type,
        no block dump), or None. dump() uses this instead of _read_tag_serial so it
        does NOT trigger the slow, non-cancellable _read_blocks dictionary pass
        before its own cancellable, known-sector-skipping grind begins."""
        r = self._cmd([0x4A, 0x01, 0x00], timeout=timeout)
        if not r or r[0] == 0:
            return None
        try:
            atqa = (r[2] << 8) | r[3]
            sak = r[4]
            idlen = r[5]
            uid = r[6:6 + idlen]
        except IndexError:
            return None
        typ, size = classify(atqa, sak)
        return {"uid": _hex(uid), "atqa": atqa, "sak": sak, "type": typ, "size": size,
                "family": family(typ), "blocks": [], "sectors_unlocked": 0,
                "sectors_total": sector_count(typ), "ts": time.time()}

    def _read_tag_serial(self, timeout):
        # InListPassiveTarget: 1 target, 106 kbps type A. Untested on device.
        r = self._cmd([0x4A, 0x01, 0x00], timeout=timeout)
        if not r or r[0] == 0:              # NbTg == 0 -> nothing present
            return None
        # per target: Tg, SENS_RES(2), SEL_RES(1), IDLen, NFCID[IDLen], ...
        try:
            atqa = (r[2] << 8) | r[3]
            sak = r[4]
            idlen = r[5]
            uid = r[6:6 + idlen]
        except IndexError:
            return None
        typ, size = classify(atqa, sak)
        fam = family(typ)
        extra = {}
        if fam == "ultralight":
            typ2, size2, pages, extra = self._read_ul_serial(uid)
            typ, size = typ2 or typ, size2 or size
            blocks, unlocked, total = pages, 0, 0
        else:
            blocks, unlocked, total = self._read_blocks(sak, typ, uid)
        card = {"uid": _hex(uid), "atqa": atqa, "sak": sak,
                "type": typ, "size": size, "family": family(typ), "blocks": blocks,
                "sectors_unlocked": unlocked, "sectors_total": total,
                "ts": time.time()}
        card.update({k: v for k, v in extra.items() if v})
        return card

    # -- raw ISO14443A transceive (serial) ----------------------------------
    @staticmethod
    def _crc16a(data):
        """ISO14443-A CRC (seed 0x6363), returned low byte first. Needed because
        InCommunicateThru sends raw bytes and does NOT append the CRC for us."""
        crc = 0x6363
        for b in data:
            b ^= crc & 0xFF
            b = (b ^ (b << 4)) & 0xFF
            crc = ((crc >> 8) ^ (b << 8) ^ (b << 3) ^ (b >> 4)) & 0xFFFF
        return bytes([crc & 0xFF, (crc >> 8) & 0xFF])

    def _thru(self, payload, timeout=0.4):
        """InCommunicateThru (0x42): send a raw ISO14443A command (+ CRC) to the
        active target and return the response data with its CRC stripped, or None on
        a NAK / no reply. Used for Type-2 commands the InDataExchange path can't frame
        (GET_VERSION 0x60, PWD_AUTH 0x1B, READ_SIG 0x3C)."""
        body = bytes(payload)
        r = self._cmd([0x42] + list(body + self._crc16a(body)), timeout=timeout)
        if not r or r[0] != 0x00:          # r[0] = InCommunicateThru status byte
            return None
        data = bytes(r[1:])
        return data[:-2] if len(data) >= 2 else data

    def _read_ul_serial(self, uid):
        """Enrich an Ultralight/NTAG read on the killer: GET_VERSION -> subtype +
        page count, the NXP signature, a default-password PWD_AUTH attempt, then READ
        every page. Returns (type_str, size_str, pages, extra) where extra carries
        version/signature/pwd/pack (whichever were obtained). Best-effort and
        non-destructive; the GET_VERSION/PWD_AUTH framing needs a real UL/NTAG to
        confirm on the hardware."""
        extra = {"version": None, "signature": None, "pwd": None, "pack": None, "subtype": None}
        typ, size, pages_total = None, None, 16
        ver = self._thru([0x60])                       # GET_VERSION
        if ver and len(ver) >= 7:
            extra["version"] = _hex(ver[:8])
            info = proxmark.ntag_type_from_version(bytes(ver[:8]))
            if info:
                name, pages_total, nbytes = info
                extra["subtype"], typ, size = name, name, "%d B" % nbytes
        sig = self._thru([0x3C, 0x00])                 # READ_SIG (ECC signature)
        if sig and len(sig) >= 16:
            extra["signature"] = _hex(sig[:32])
        # READ (0x30) returns 4 pages/call; walk the whole tag by subtype count.
        pages, last = [], min(max(pages_total, 16), 232)
        for page in range(0, last, 4):
            d = self._cmd([0x40, 0x01, 0x30, page])
            if d and len(d) >= 17 and d[0] == 0x00:
                for k in range(4):
                    pages.append((page + k, bytes(d[1 + k * 4:5 + k * 4])))
            else:
                break
        # Try the common static passwords (open tags simply NAK -> pwd stays None).
        for pwd in proxmark.MFU_DEFAULT_PWDS:
            pack = self._thru([0x1B] + list(bytes.fromhex(pwd)))
            if pack is not None and len(pack) >= 2:
                extra["pwd"], extra["pack"] = pwd, _hex(pack[:2]).replace(" ", "")
                break
        return typ, size, pages, extra

    def _read_blocks(self, sak, typ, uid):
        """Best-effort dump of readable data. Untested on device.
        Classic: for each sector try the common DEFAULT_KEYS (key A, then key B)
        until one authenticates, then read that sector's blocks; count how many
        sectors unlocked. Ultralight/NTAG: READ (0x30) returns 4 pages per call."""
        out, unlocked, total = [], 0, 0
        try:
            if sak in (0x08, 0x28, 0x88, 0x18, 0x09):       # MIFARE Classic
                total = sector_count(typ)
                for sec in range(total):
                    first = sec * 4 if sec < 32 else 128 + (sec - 32) * 16
                    nblk = 4 if sec < 32 else 16
                    if not self._auth_sector(first, uid):
                        continue
                    unlocked += 1
                    for blk in range(first, first + nblk):
                        d = self._cmd([0x40, 0x01, 0x30, blk])
                        if d and len(d) >= 17 and d[0] == 0x00:
                            out.append((blk, bytes(d[1:17])))
            else:                                            # Ultralight / NTAG
                for page in range(0, 44, 4):
                    d = self._cmd([0x40, 0x01, 0x30, page])
                    if d and len(d) >= 17 and d[0] == 0x00:
                        for k in range(4):
                            out.append((page + k, bytes(d[1 + k * 4:5 + k * 4])))
                    else:
                        break
        except Exception:  # noqa: BLE001
            pass
        return out, unlocked, total

    def _auth_sector(self, block, uid):
        """Try every default key (key A 0x60, then key B 0x61) on `block`.
        Returns True on the first that authenticates. Untested on device."""
        for kt in (0x60, 0x61):
            for kh in DEFAULT_KEYS:
                key = bytes.fromhex(kh)
                auth = [0x40, 0x01, kt, block] + list(key) + list(uid[:4])
                d = self._cmd(auth)
                if d is not None and (not d or d[0] == 0x00):
                    return True
        return False

    # -- emulate ------------------------------------------------------------
    def emulate(self, card):
        """Start acting as `card` (a saved/read dict). Returns True if the target
        was armed. Two real backends:
          * cap/unit (ST25R3916): UID-level NFC-A target mode (st25r.emulate) --
            opens UID-gated readers; a reader that authenticates a sector rejects
            it (no Crypto1 on this chip).
          * PN532Killer (serial): loads an emulation slot then switches to
            EMULATOR mode. With a full 64-block dump it emulates a complete MIFARE
            Classic (Crypto1 in the dongle firmware); with only a UID it writes
            block 0 and emulates UID-level."""
        if self.backend == "fake":
            self._emulating = True
            return True
        if self.backend in ("st25r", "unit"):
            if self._st25r is None:
                return False
            self._emulating = bool(self._st25r.emulate(card))
            return self._emulating
        if self.backend == "proxmark":
            return self._emulate_proxmark(card)
        if self.backend == "none":
            return False
        return self._emulate_serial(card)

    def _dump_json_for(self, card):
        """Locate the Iceman dump .json to feed `hf mf sim` / `hf mf cload` for
        `card`: the last autopwn result, else a hf-mf-<uid>-dump.json in data/."""
        if self._last_dump_json and os.path.exists(self._last_dump_json):
            return self._last_dump_json
        uid_hex = (card.get("uid") or "").replace(" ", "") if isinstance(card, dict) else ""
        data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
        cand = os.path.join(data_dir, "hf-mf-%s-dump.json" % uid_hex)
        return cand if uid_hex and os.path.exists(cand) else None

    def _emulate_proxmark(self, card):
        """Emulate a recovered dump on the Proxmark via `hf mf sim` (background
        client subprocess). Needs the autopwn dump .json; a bare UID can't be
        simulated as a full card. Needs a real Proxmark to confirm live."""
        dump_json = self._dump_json_for(card)
        if not dump_json:
            return False
        size = "4k" if "4k" in (card.get("type", "").lower()) else "1k"
        uid = card.get("uid")
        self._pm_sim = proxmark.sim_start(self.pm_port, dump_json, size=size, uid=uid)
        self._emulating = self._pm_sim is not None
        return self._emulating

    def clone(self, card):
        """Write a recovered Classic dump to a gen1a magic card (Proxmark only).
        Returns (ok, message). Needs a real Proxmark + magic card to confirm live."""
        if self.backend != "proxmark":
            return False, "magic-card clone needs a Proxmark"
        dump_json = self._dump_json_for(card)
        if not dump_json:
            return False, "no recovered dump to write (run a full dump first)"
        if not proxmark.is_magic(self.pm_port):
            return False, "no gen1a magic card detected (a normal card can't be rewritten)"
        return proxmark.clone_magic(self.pm_port, dump_json)

    def emulate_poll(self):
        """While emulating, report reader interaction: 'selected' once a reader
        has read us, 'field' if a reader field is present, else None. Cap/unit
        only: the PN532Killer client surfaces no interrogation event."""
        if self.backend in ("st25r", "unit") and self._st25r is not None:
            return self._st25r.emulate_poll()
        if self.backend == "fake":
            return "selected"
        return None

    # PN532Killer emulation (serial). Protocol from the maintained pn532-python
    # CLI: setEmulatorData 0x1E (per-block load + 0xFFFF commit) then SetWorkMode
    # 0xAC (EMULATOR=2, MFC=1, slot). Wire slot is 0-based.
    _PK_SLOT = 0

    def _emulate_serial(self, card):
        try:
            blocks = self._emu_blocks(card)
            if blocks is None:                      # UID-only: load just block 0
                b0 = self._emu_block0(card)
                if b0 is None:
                    return False
                if self._cmd([0x1E, 0x01, self._PK_SLOT, 0x00, 0x00] + list(b0)) is None:
                    return False
            else:                                   # full dump: load all 64 blocks
                for idx, data in enumerate(blocks):
                    body = [0x1E, 0x01, self._PK_SLOT, (idx >> 8) & 0xFF, idx & 0xFF]
                    if self._cmd(body + list(data)) is None:
                        return False
            self._cmd([0x1E, 0x01, self._PK_SLOT, 0xFF, 0xFF] + [0x00] * 16)   # commit
            self._cmd([0xAC, 0x02, 0x01, self._PK_SLOT], read=False)           # EMULATOR mode
            self._emulating = True
            return True
        except Exception:  # noqa: BLE001
            return False

    def _emu_block0(self, card):
        """16-byte MIFARE manufacturer block from a UID: UID|BCC|SAK|ATQA|pad."""
        try:
            uid = bytes(int(x, 16) for x in card["uid"].split())
        except Exception:  # noqa: BLE001
            return None
        sak = int(card.get("sak") or 0x08) & 0xFF
        atqa = int(card.get("atqa") or 0x0004)
        if len(uid) == 4:
            bcc = uid[0] ^ uid[1] ^ uid[2] ^ uid[3]
            return uid + bytes([bcc, sak, atqa & 0xFF, (atqa >> 8) & 0xFF]) + bytes(8)
        if len(uid) >= 7:
            return uid[:7] + bytes([0x7B]) + bytes(8)
        return None

    def _emu_blocks(self, card):
        """All 64 16-byte blocks for a full MIFARE 1K emulation, or None if the
        saved card is UID-only / missing sectors (falls back to UID emulation)."""
        have = {addr: bytes(data) for addr, data in (card.get("blocks") or [])
                if data is not None and len(data) == 16}
        if any(i not in have for i in range(64)):
            return None
        return [have[i] for i in range(64)]

    def stop_emulate(self):
        if not self._emulating:
            return
        self._emulating = False
        if self.backend in ("st25r", "unit") and self._st25r is not None:
            self._st25r.stop_emulate()
            return
        if self._pm_sim is not None:              # Proxmark `hf mf sim` subprocess
            try:
                self._pm_sim.terminate()
                self._pm_sim.wait(timeout=3)
            except Exception:  # noqa: BLE001
                try:
                    self._pm_sim.kill()
                except Exception:  # noqa: BLE001
                    pass
            self._pm_sim = None
            return
        if self._ser is not None:
            try:                            # SetWorkMode(READER) ends emulation
                self._cmd([0xAC, 0x01, 0x01, 0x00], read=False)
            except Exception:  # noqa: BLE001
                pass

    # -- dump / clone a MIFARE Classic (PN532Killer only) -------------------
    # The PN532Killer firmware (via its documented protocol) only authenticates
    # with a key you give it; it exposes no working darkside/nested/mfkey key
    # recovery (those are vestigial in the CLI). So this is a dictionary attack:
    # every sector is tried against the key dictionary (Key A then Key B); sectors
    # that unlock are read in full and their key is reinjected into the trailer so
    # the dump can be emulated. Sectors with unknown keys stay locked; real key
    # recovery needs a Proxmark / Flipper. The ST25R3916 cap/unit cannot do this
    # at all (no Crypto1), so dump is PN532Killer-only. Needs on-device verify.
    def can_dump(self):
        return self.backend in ("serial", "fake", "proxmark")

    def _dump_proxmark(self, progress=None):
        """Crack + dump the MIFARE Classic on the Proxmark with `hf mf autopwn`, then
        merge the recovered per-sector keys into data/<uid>-crack.json (the SAME
        key-map the killer sniff/emulate paths write, source 'proxmark') and append
        them to data/keys.txt. Returns a card dict (blocks + sectors_unlocked/total)
        so the existing GUI dump screen renders it unchanged. autopwn can take minutes
        (hardnested) and runs as one blocking subprocess, so progress() is pulsed only
        at the coarse start/end stages. This is the one path that needs a REAL
        Proxmark + card to confirm end-to-end."""
        if progress:
            progress(0, 16, 0)
        data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
        res = proxmark.autopwn(self.pm_port, data_dir)
        if not res:
            return None
        self._last_dump_json = res.get("dump_json")   # for later sim / magic clone
        atqa, sak = res.get("atqa") or 0, res.get("sak") or 0
        typ, size = classify(atqa, sak)
        total = sector_count(typ) or res.get("sectors_total") or 16
        keymap = res.get("keymap") or {}
        unlocked = len({s for (s, _kt) in keymap})
        uid_hex = (res.get("uid") or "").replace(" ", "")
        if uid_hex:
            try:
                import crack_hw
                dump = crack_hw.merge_dump(uid_hex, total, {}, keymap,
                                           recovered_source="proxmark")
                with open(os.path.join(data_dir, "%s-crack.json" % uid_hex), "w") as fh:
                    import json as _json
                    _json.dump(dump, fh)
            except Exception:  # noqa: BLE001 - still return the dump if the write fails
                pass
            _merge_keys_txt(data_dir, keymap)
        if progress:
            progress(total, total, unlocked)
        return {"uid": res.get("uid"), "atqa": atqa, "sak": sak,
                "type": typ, "size": size, "blocks": res.get("blocks") or [],
                "sectors_unlocked": unlocked, "sectors_total": total,
                "ts": time.time()}

    def dump(self, progress=None, should_stop=None, deep=False):
        """Dump the MIFARE Classic currently on the reader by key dictionary.
        Returns an enriched card dict (full blocks + sectors_unlocked/total) or
        None. progress(sector, total, unlocked) is called as it advances.

        Robustness (the slow-grind / orphaned-port failure found in validation):
          * should_stop(): an optional callable polled between sectors and between
            keys; when it returns True the dump aborts cleanly and returns what it
            has so far (so an SSH/UI timeout can't leave a wedged grind running).
          * sectors whose key is already recovered (data/<uid>-crack.json) are read
            with that key directly -- never re-ground against the ~5000-key dict.
          * sectors that a previous full pass proved have NO default key are marked
            'dict_exhausted' and skipped on later runs unless deep=True, so re-dumps
            are near-instant instead of re-grinding the holdouts every time."""
        if self.backend == "proxmark":
            return self._dump_proxmark(progress)
        if self.backend == "fake":
            if progress:
                for s in range(16):
                    progress(s, 16, s)
                progress(16, 16, 16)
            return _fake_dump()
        if self.backend != "serial":
            return None
        tag = self._identify_serial(0.6)   # identity only: the block grind is below
        if not tag:
            return None
        try:
            uid = bytes.fromhex(tag["uid"].replace(" ", ""))
        except ValueError:
            return None
        total = sector_count(tag["type"])
        if not total:                       # not a Classic: nothing to crack
            tag["sectors_unlocked"], tag["sectors_total"] = 0, 0
            return tag

        import crack_hw
        data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
        uid_hex = tag["uid"].replace(" ", "")
        known_keys = crack_hw.load_known(data_dir, uid_hex)        # {(sec,'A'/'B'):hex}
        exhausted = set() if deep else crack_hw.load_exhausted(data_dir, uid_hex)

        dict_keys = _key_dictionary()
        found_keys = []                 # keys seen on this card, tried first elsewhere
        recovered = {}                  # {(sector,'A'/'B'): keyhex} recovered this run
        blocks, unlocked, newly_exhausted = {}, 0, set()
        stopped = False
        for s, first, nblk in _sector_layout(total):
            if should_stop and should_stop():
                stopped = True
                break
            if progress:
                progress(s, total, unlocked)
            # 1) already-recovered sector: auth with the stored key, skip the grind.
            prior = known_keys.get((s, "A")) or known_keys.get((s, "B"))
            if prior:
                kt = 0x60 if (s, "A") in known_keys else 0x61
                kh = known_keys.get((s, "A")) or known_keys.get((s, "B"))
                found = (kt, kh)
            # 2) known holdout (no default key last time): skip unless deep.
            elif s in exhausted:
                continue
            # 3) grind the dictionary (found-on-this-card keys first), cancellable.
            else:
                seen = set(found_keys)
                keylist = found_keys + [k for k in dict_keys if k not in seen]
                found = self._crack_sector(first, uid, keylist, should_stop=should_stop)
                if found is None and should_stop and should_stop():
                    stopped = True
                    break
                if not found:
                    newly_exhausted.add(s)          # proven: no default key here
                    continue
            kt, kh = found
            if kh not in found_keys:
                found_keys.insert(0, kh)
            recovered[(s, "A" if kt == 0x60 else "B")] = kh.upper()
            if self._select_serial() is None or not self._auth(kt, first, kh, uid):
                continue
            unlocked += 1
            kb = bytes.fromhex(kh)
            for blk in range(first, first + nblk):
                d = self._cmd([0x40, 0x01, 0x30, blk])
                if not (d and len(d) >= 17 and d[0] == 0x00):
                    continue
                data = bytearray(d[1:17])
                if blk == first + nblk - 1:             # reinject known key into trailer
                    if kt == 0x60:
                        data[0:6] = kb
                    else:
                        data[10:16] = kb
                blocks[blk] = bytes(data)
        if progress and not stopped:
            progress(total, total, unlocked)
        # Persist recovered keys + the exhausted-holdout set so re-dumps are fast.
        try:
            if recovered:
                crack_hw.save_merged(data_dir, uid_hex, total, recovered, recovered_source="dict")
            if newly_exhausted and not stopped:
                crack_hw.mark_exhausted(data_dir, uid_hex, total, newly_exhausted)
        except Exception:  # noqa: BLE001 - persistence is best-effort
            pass
        out = dict(tag)
        out["blocks"] = [(b, blocks[b]) for b in sorted(blocks)]
        out["sectors_unlocked"] = unlocked
        out["sectors_total"] = total
        out["aborted"] = stopped
        return out

    def _data_dir(self):
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

    # -- unified "do the hardest thing this HW can" -------------------------
    def attack(self, card, progress=None, should_stop=None):
        """Run the hardest attack the CURRENT reader can do on `card`, returning
        (enriched_card, report). report = {family, backend, did, got, note, better}:
        an honest account of how far this reader x card combination got and what a
        better tool would add. Never claims an attack the hardware can't run.

        Much of the non-Classic work (mfu / 15 / mfdes) needs a Proxmark and the
        matching card type; those branches are
        wired + offline-tested but flagged NEEDS-HW until a real card confirms."""
        fam = card.get("family") or family(card.get("type", ""))
        rep = {"family": fam, "backend": self.backend, "did": "identify",
               "got": "", "note": "", "better": ""}

        if fam == "classic":
            if self.can_dump():
                rep["did"] = "autopwn" if self.backend == "proxmark" else "dictionary"
                res = self.dump(progress=progress, should_stop=should_stop)
                if res:
                    card = res
                    nk, tot = res.get("sectors_unlocked", 0), res.get("sectors_total", 0)
                    rep["got"] = "%d/%d sectors" % (nk, tot)
                    if self.backend == "serial" and tot and nk < tot:
                        rep["note"] = "holdouts need a tap at the card's own reader (sniff/emulate)"
                        rep["better"] = "a Proxmark cracks hardened sectors at the desk (hardnested)"
            else:
                rep["note"] = "identify only - crack needs a PN532Killer or Proxmark"
                rep["better"] = "PN532Killer (dictionary + tap crack) or Proxmark (autopwn)"

        elif fam == "ultralight":
            if self.backend == "proxmark":
                rep["did"] = "mfu dump"
                res = proxmark.mfu_dump(self.pm_port, self._data_dir())
                if res:
                    card["type"] = res.get("type") or card.get("type")
                    card["subtype"] = res.get("type")
                    card["blocks"] = res.get("pages") or card.get("blocks", [])
                    for k in ("version", "signature", "pwd", "pack"):
                        if res.get(k):
                            card[k] = res[k]
            else:
                rep["did"] = "read pages + pwd try" if self.backend == "serial" else "read pages"
            pages = card.get("blocks", [])
            rep["got"] = "%d pages%s" % (len(pages),
                                         ", pwd " + card["pwd"] if card.get("pwd") else "")
            if not card.get("pwd"):
                rep["note"] = "any password-protected pages stay locked without the PWD"
            rep["better"] = "Proxmark `hf mfu` (pwdgen for diversified pwds, tear-off attacks)"

        elif fam == "desfire":
            rep["did"] = "identify"
            if self.backend == "proxmark":
                info = proxmark.mfdes_info(self.pm_port)
                if info:
                    card["applications"] = info.get("applications") or []
                    card["free_mem"] = info.get("free_mem")
                    card["desfire_version"] = info.get("version")
                    rep["got"] = "%d app(s)" % len(card["applications"]) + \
                        (", %dB free" % card["free_mem"] if card.get("free_mem") else "")
            rep["note"] = "DESFire/JCOP data is AES/3DES-locked - no crack path"
            rep["better"] = "none on commodity HW; needs per-app keys / lab side-channel gear"

        elif fam == "iso15693":
            if self.backend == "proxmark":
                rep["did"] = "15 dump"
                res = proxmark.dump_15(self.pm_port, self._data_dir())
                if res:
                    card["blocks"] = res.get("blocks") or []
                    card["dsfid"], card["afi"] = res.get("dsfid"), res.get("afi")
                    rep["got"] = "%d blocks" % len(card["blocks"])
            else:
                rep["did"] = "identify"
                rep["note"] = "ISO15693 isn't readable on this reader (PN532/ST25R here are 14443)"
                rep["better"] = "a Proxmark reads/dumps ISO15693 (hf 15)"

        else:
            rep["note"] = "identified; no crack path on this type"

        card["family"] = fam
        card["report"] = rep
        return card, rep

    def _field_reset(self):
        """Power-cycle the RF field (RFConfiguration 0x32, item 0x01). A failed
        Crypto1 auth leaves the card HALTed, where it ignores REQA (which is all
        InListPassiveTarget sends); dropping the field returns it to IDLE so the
        next REQA wakes it. Without this a dictionary attack dies on the first
        wrong key."""
        self._cmd([0x32, 0x01, 0x00], read=True, timeout=0.3)   # field off
        time.sleep(0.005)
        self._cmd([0x32, 0x01, 0x01], read=True, timeout=0.3)   # field on
        time.sleep(0.005)

    def _select_serial(self, retries=2):
        """Reset the field, then InListPassiveTarget one 14443A target; return its
        UID bytes or None. The field reset makes re-selecting a just-HALTed card
        reliable, so we can try key after key against one sector."""
        for _ in range(retries + 1):
            self._field_reset()
            r = self._cmd([0x4A, 0x01, 0x00], timeout=0.5)
            if r and r[0] != 0:
                try:
                    return bytes(r[6:6 + r[5]])
                except IndexError:
                    return None
        return None

    def _auth(self, kt, block, keyhex, uid):
        d = self._cmd([0x40, 0x01, kt, block] + list(bytes.fromhex(keyhex)) + list(uid[:4]))
        return d is not None and (not d or d[0] == 0x00)

    def _crack_sector(self, first_block, uid, keylist, should_stop=None):
        """Return (key_type, key_hex) for the first dictionary key that auths this
        sector (Key A then Key B), re-selecting the card before each attempt. Polls
        should_stop() every few keys so a long grind stays cancellable (returns None
        on abort; the caller distinguishes abort from 'no key' via should_stop())."""
        for kt in (0x60, 0x61):
            for i, kh in enumerate(keylist):
                if should_stop and (i & 0x1F) == 0 and should_stop():
                    return None
                if self._select_serial() is None:
                    return None
                if self._auth(kt, first_block, kh, uid):
                    return kt, kh
        return None

    # -- sniff (advanced) ---------------------------------------------------
    def sniff(self):
        """One batch of sniffed exchanges. Returns a list of (label, hex) lines.
        Untested on device: real sniff uses PN532Killer firmware modes
        (not a stock PN532 command); drive it via the pn532killer CLI's sniff on
        the device. Here (and when unimplemented) we return fake sample traffic."""
        if self.backend == "fake":
            return list(_FAKE_SNIFF)
        return []                           # TODO(on-device): CLI sniff bridge

    # -- lf 125 kHz (advanced) ---------------------------------------------
    def lf_capable(self):
        """True when this backend can read 125 kHz at all: a Proxmark (`lf
        search`) or the fake one. The ST25R3916 is 13.56 MHz only, and the
        PN532Killer's LF commands are undocumented (not bridged yet)."""
        return self.backend in ("fake", "proxmark")

    def lf_read(self):
        """Read a 125 kHz LF tag. Returns {fmt, id} or None (no tag, or a backend
        where lf_capable() is False: the UI says which)."""
        if self.backend == "fake":
            return dict(_FAKE_LF)
        if self.backend == "proxmark" and self.pm_port:
            info = proxmark.lf_search(self.pm_port)
            return {"fmt": info["fmt"], "id": info["id"]} if info else None
        return None                         # TODO(on-device): PN532Killer LF bridge


# ---- fake backend data (headless preview) ---------------------------------
# One realistic scanned MIFARE Classic 1K: UID + sector 0/1 blocks. Block 0 is
# the manufacturer block (UID + BCC + ATQA/SAK), the rest are plausible data and
# a key/access trailer, so the dump + scroll + save + emulate flows all look real.
def _FAKE_TAG():
    blocks = [
        (0,  bytes([0x04, 0xA2, 0x2B, 0x1C, 0xD1, 0x88, 0x04, 0x00,
                    0x46, 0x59, 0x25, 0x58, 0x49, 0x10, 0x23, 0x02])),
        (1,  bytes.fromhex("000102030405060708090A0B0C0D0E0F")),
        (2,  bytes.fromhex("6E66632064656D6F206361726420202020"[:32])),
        (3,  bytes.fromhex("FFFFFFFFFFFFFF078069FFFFFFFFFFFF")),
        (4,  bytes.fromhex("48656C6C6F2043617264707574657221")),
        (5,  bytes.fromhex("00000000000000000000000000000000")),
        (6,  bytes.fromhex("13371337133713371337133713371337")),
        (7,  bytes.fromhex("FFFFFFFFFFFFFF078069FFFFFFFFFFFF")),
    ]
    return {"uid": "04 A2 2B 1C", "atqa": 0x0004, "sak": 0x08,
            "type": "MIFARE Classic 1K", "size": "1024 B",
            "blocks": blocks, "sectors_unlocked": 2, "sectors_total": 16,
            "ts": time.time()}


def _fake_dump():
    """A full (all-sectors-unlocked) sample 1K dump, so the dump + emulate flow
    renders and works end-to-end in the headless preview."""
    trailer = bytes.fromhex("FFFFFFFFFFFF" "FF078069" "FFFFFFFFFFFF")
    blocks = []
    for b in range(64):
        if b == 0:
            data = bytes([0x04, 0xA2, 0x2B, 0x1C, 0xD1, 0x88, 0x04, 0x00,
                          0x46, 0x59, 0x25, 0x58, 0x49, 0x10, 0x23, 0x02])
        elif b % 4 == 3:
            data = trailer
        else:
            data = bytes((b * 16 + i) & 0xFF for i in range(16))
        blocks.append((b, data))
    return {"uid": "04 A2 2B 1C", "atqa": 0x0004, "sak": 0x08,
            "type": "MIFARE Classic 1K", "size": "1024 B",
            "blocks": blocks, "sectors_unlocked": 16, "sectors_total": 16,
            "ts": time.time()}


_FAKE_SNIFF = [
    ("reader>tag", "26"),                                   # REQA
    ("tag>reader", "04 00"),                                # ATQA
    ("reader>tag", "93 20"),                                # anticollision
    ("tag>reader", "04 A2 2B 1C D1"),                       # UID + BCC
    ("reader>tag", "93 70 04 A2 2B 1C D1 ..."),             # SELECT
    ("tag>reader", "08 B6 DD"),                             # SAK
    ("reader>tag", "60 00 .. .."),                          # AUTH key A blk0
    ("tag>reader", "nonce 3a f2 10 9c"),
]

_FAKE_LF = {"fmt": "EM4100 (125 kHz)", "id": "1F 00 2B 4C 7A"}


def _fake_present():
    """In fake mode a tag is 'present' after a short settle, so the Read screen
    shows its 'tap a tag' prompt first, then resolves to the sample tag."""
    return True
