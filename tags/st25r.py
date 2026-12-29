"""st25r.py: ST25R3916 NFC reader on the M5Stack "Cap CC1101 & NFC" (U219)
and the M5Stack "Unit NFC" (Grove I2C), which carry the same ST25R3916 chip.

This is a faithful Python port of the official CardputerZero NFC driver for this
exact hardware:

    github.com/CardputerZero/Cap-CC1101-NFC
        src/nfc/st25r3916_driver.cpp      (ST25R3916Driver, NFC-A path)
        src/hal/linux_spi_device.cpp      (SPI: mode 1, 1 MHz, CS2/GPIO22)
        src/hal/cardputerzero_cap_power.cpp (ext_5v_out / ext_usb_gpio_fun / G26)

which itself derives from the M5Stack M5Unit-NFC library (MIT). The register map,
init order, oscillator/field bring-up, WUPA + anticollision + SELECT activation,
the interrupt-register layout (MAIN 0x1A + TIMER 0x1B + ERROR 0x1C + PASSIVE 0x1D
packed into one 32-bit word) and the FIFO/transmit-length framing all follow that
driver line-for-line. Interrupt waits are done by polling the interrupt registers
(the reference explicitly supports polling as a fallback to the G23 IRQ edge), so
this does not depend on the IRQ line being wired.

reader.py selects between this (cap on /dev/spidev0.2, or Unit on I2C 0x50), the
USB PN532Killer and a fake backend; the UI never imports this module directly.

The public surface reader.py uses:
    St25r3916().open() -> bool     (.present, .ok, .error, .identity)
    St25r3916().read_tag() -> dict | None   {uid: bytes, atqa: int, sak: int,
                                             type: str, pages: [(n, bytes)]}
    St25r3916().close()
    St25r3916I2C().open(busnum)    (same, over SMBus at 0x50)
    i2c_bus_numbers(), open_unit()

Power sequencing matches the reference: on close() the G26 power line is *released*
(its level is retained by the BSP) rather than driven low. Driving G26 low gates
the Cap's 3.3 V rail, which also feeds the shared LCD SPI and can freeze the panel.
"""
import os
import time

try:
    import cp0
    _HEADLESS = cp0.HEADLESS
except Exception:  # noqa: BLE001 - importable standalone
    _HEADLESS = os.environ.get("CP0_HEADLESS") == "1"

SPI_DEV_PATH = "/dev/spidev0.2"


def _hw_blocked():
    """True when we should not touch real hardware: headless (no device)
    unless CP0_REAL=1 explicitly asks for a live probe (how the device CLIs run)."""
    return _HEADLESS and os.environ.get("CP0_REAL") != "1"


# ---------------------------------------------------------------- GPIO helper
# Minimal libgpiod shim covering the v1 and v2 Python APIs, device only. Same
# helper as apps/subghz/radio.py (consumer renamed to "nfc").
class _Gpio:
    def __init__(self, chip_path="/dev/gpiochip0"):
        import gpiod  # device only
        self._gpiod = gpiod
        self._chip_path = chip_path
        self._v2 = hasattr(gpiod, "LineSettings") or hasattr(gpiod, "request_lines")
        self._requests = {}
        self._chip = None
        if not self._v2:
            self._chip = gpiod.Chip(chip_path)

    def _request_v2(self, offset, output, value=False):
        gpiod = self._gpiod
        s = gpiod.LineSettings()
        if output:
            s.direction = gpiod.line.Direction.OUTPUT
            s.output_value = gpiod.line.Value.ACTIVE if value else gpiod.line.Value.INACTIVE
        else:
            s.direction = gpiod.line.Direction.INPUT
        req = gpiod.request_lines(self._chip_path, consumer="nfc", config={offset: s})
        self._requests[offset] = req
        return req

    def _request_v1(self, offset, output, value=False):
        line = self._chip.get_line(offset)
        if output:
            line.request(consumer="nfc", type=self._gpiod.LINE_REQ_DIR_OUT,
                         default_vals=[1 if value else 0])
        else:
            line.request(consumer="nfc", type=self._gpiod.LINE_REQ_DIR_IN)
        self._requests[offset] = line
        return line

    def output(self, offset, value):
        if offset in self._requests:
            self._release(offset)
        if self._v2:
            self._request_v2(offset, True, value)
        else:
            self._request_v1(offset, True, value)

    def input(self, offset):
        if offset in self._requests:
            self._release(offset)
        if self._v2:
            self._request_v2(offset, False)
        else:
            self._request_v1(offset, False)

    def get(self, offset):
        req = self._requests[offset]
        if self._v2:
            return 1 if req.get_value(offset) == self._gpiod.line.Value.ACTIVE else 0
        return int(req.get_value())

    def _release(self, offset):
        req = self._requests.pop(offset, None)
        if req is not None:
            try:
                req.release()
            except Exception:  # noqa: BLE001
                pass

    def close(self):
        # Release every line WITHOUT driving it: releasing retains the output
        # level on this BSP, and driving G26 low would gate the shared LCD rail.
        for off in list(self._requests):
            self._release(off)
        if self._chip is not None:
            try:
                self._chip.close()
            except Exception:  # noqa: BLE001
                pass


def _led_write(name, value):
    """Best-effort LED-class brightness write (the M5IOE1 power rails: ext_5v_out,
    ext_usb_gpio_fun). Returns the previous value string (to restore on close)."""
    path = "/sys/class/leds/%s/brightness" % name
    prev = None
    try:
        with open(path) as f:
            prev = f.read().strip()
    except OSError:
        pass
    try:
        with open(path, "w") as f:
            f.write("%d\n" % value)
    except OSError:
        pass
    return prev


# ================================================================ constants
# Space-A registers
_REG_IO_CONF1          = 0x00
_REG_OP_CONTROL        = 0x02
_REG_MODE_DEF          = 0x03
_REG_BITRATE           = 0x04
_REG_ISO14443A         = 0x05
_REG_NFCIP1            = 0x08
_REG_AUX_DEF           = 0x0A
_REG_RX_CONF1          = 0x0B   # 0x0C/0x0D/0x0E = RX_CONF2/3/4
_REG_RX_CONF2          = 0x0C
_REG_RX_CONF3          = 0x0D
_REG_RX_CONF4          = 0x0E
_REG_NRT1              = 0x10   # no-response timer (0x10 hi, 0x11 lo)
_REG_TIMER_EMV         = 0x12
_REG_FIELD_ON_GUARD    = 0x15   # space B
_REG_MASK_MAIN_INT     = 0x16   # 4-byte mask (0x16..0x19)
_REG_MAIN_INT          = 0x1A   # 0x1A main, 0x1B timer, 0x1C error, 0x1D passive
_REG_ERR_WUP_INT       = 0x1C
_REG_PT_INT            = 0x1D
_REG_FIFO_STATUS1      = 0x1E   # 0x1E count low, 0x1F status (high bits)
_REG_NUM_TX_BYTES1     = 0x22   # 0x22 hi, 0x23 lo  ((nbytes<<3)|bits)
_REG_COLLISION         = 0x20
_REG_AD_OUTPUT         = 0x25
_REG_ANT_TUNE1         = 0x26
_REG_ANT_TUNE2         = 0x27
_REG_TX_DRIVER         = 0x28
_REG_PT_MOD            = 0x29
_REG_EXT_FIELD_ON      = 0x2A
_REG_EXT_FIELD_OFF     = 0x2B
_REG_AUX_DISPLAY       = 0x31
_REG_IC_IDENTITY       = 0x3F

# Space-B registers (0xFB prefix)
_REGB_EMD_SUPPRESS     = 0x05
_REGB_CORRELATOR1      = 0x0C
_REGB_CORRELATOR2      = 0x0D
_REGB_RESISTIVE_AM     = 0x2A
_REGB_REGULATOR_DISP   = 0x2C
_REGB_OVERSHOOT1       = 0x30
_REGB_OVERSHOOT2       = 0x31
_REGB_UNDERSHOOT1      = 0x32
_REGB_UNDERSHOOT2      = 0x33

# Direct commands
_CMD_SET_DEFAULT       = 0xC1
_CMD_STOP              = 0xC2
_CMD_TX_WITH_CRC       = 0xC4
_CMD_TX_NO_CRC         = 0xC5
_CMD_TX_WUPA           = 0xC7
_CMD_INITIAL_FIELD_ON  = 0xC8
_CMD_GOTO_SENSE        = 0xCD   # passive-target logic -> Sense/Idle (arm listen)
_CMD_GOTO_SLEEP        = 0xCE   # passive-target logic -> Sleep/Halt
_CMD_RESET_RXGAIN      = 0xD5
_CMD_ADJUST_REGS       = 0xD6
_CMD_CLEAR_FIFO        = 0xDB
_CMD_MEASURE_VDD       = 0xDF
_CMD_SPACE_B           = 0xFB
_CMD_TEST_ACCESS       = 0xFC

# OPERATION_CONTROL (0x02) bits
_OP_OSC                = 0x80
_OP_RX                 = 0x40
_OP_TX                 = 0x08
_OP_WAKEUP             = 0x04
_OP_FIELD_DETECTOR     = 0x03
_OP_FIELD_DET_CA       = 0x01

# AUX_DEF (0x0A) bits
_AUX_NO_CRC_RX         = 0x80
_AUX_DISABLE_CORR      = 0x04
_AUX_NFCID_MASK        = 0x30   # nfc_id length bits (5:4)
_AUX_NFCID_4B          = 0x00
_AUX_NFCID_7B          = 0x10
# AUX_DISPLAY (0x31) bits
_AUXD_TX_ON            = 0x20
_AUXD_OSC_OK           = 0x10
_TIMER_NRT_EMV         = 0x02

# Card-emulation / passive-target registers (listen mode), values ported from
# Flipper's furi_hal_nfc_iso14443a listener path (ST25R3916, same silicon).
_REG_MASK_RX_TIMER     = 0x0F
_MODE_TARG             = 0x80   # MODE_DEF: target (vs initiator)
_MODE_OM_TARG_NFCA     = 0x08   # MODE_DEF om = targ NFC-A (0x1 << 3)
_PT_LISTEN             = 0x5C   # NFCIP1/PASSIVE_TARGET: fdel=5 | d_ac_ap2p | d_212_424_1r
_PT_D_106_AC_A         = 0x01   # cleared = auto anticollision enabled
_REGB_AUX_MOD          = 0x28   # space-B Aux Modulation
_AUXMOD_LM_EXT         = 0x20   # external load modulation
_AUXMOD_LM_DRI         = 0x10   # internal load modulation
_PT_MOD_LISTEN         = 0x0F   # reduced RFO resistance while modulating
_FIELD_THRESH_ACTV_LM  = 0x11   # 105 mV activation (trg|rfe) for listen
_FIELD_THRESH_DEACTV_LM = 0x00  # 75 mV deactivation
_OP_LOAD_PT_A          = 0xA0   # load Passive-Target Memory A (15 cfg bytes)

# SPI/I2C operation-mode prefixes
_OP_READ_REG           = 0x40
_OP_LOAD_FIFO          = 0x80
_OP_READ_FIFO          = 0x9F

# IC identity
_IDENTITY_MASK         = 0xF8
_ST25R3916_IDENTITY    = 0x28

# Interrupt flags, packed as (main<<24)|(timer<<16)|(error<<8)|passive to match
# the reference readInterrupts(): readRegister16(0x1A) gives main<<8|timer, then
# <<16; error (0x1C) <<8; passive (0x1D) <<0.
_INT_OSC               = 0x80000000   # MAIN bit 7
_INT_RX_START          = 0x20000000   # MAIN bit 5
_INT_RX_END            = 0x10000000   # MAIN bit 4
_INT_TX_END            = 0x08000000   # MAIN bit 3
_INT_COLLISION         = 0x04000000   # MAIN bit 2
_INT_NO_RESPONSE       = 0x00400000   # TIMER bit 6
_INT_FIELD_COLLISION   = 0x00040000   # TIMER bit 2
_INT_FIELD_GUARD_DONE  = 0x00020000   # TIMER bit 1
_INT_CRC_ERROR         = 0x00008000   # ERROR bit 7
_INT_PARITY_ERROR      = 0x00004000   # ERROR bit 6
_INT_HARD_ERROR        = 0x00003000   # ERROR bits 4,5
_INT_RX_ERRORS         = _INT_CRC_ERROR | _INT_PARITY_ERROR | _INT_HARD_ERROR
# Passive-target (listen) interrupts live in the PASSIVE register (0x1D = our low
# byte). WU_A/WU_A_X fire once a reader has run anticollision+SELECT on us.
_INT_WU_A              = 0x00000001   # PASSIVE bit 0 (106k target now Active)
_INT_WU_A_X            = 0x00000002   # PASSIVE bit 1 (target Active*)
_INT_EXT_FIELD_ON      = 0x00100000   # TIMER bit 4 (external field detected / EON)
_INT_TARGET_SELECTED   = _INT_WU_A | _INT_WU_A_X


class St25rError(Exception):
    pass


def _nrt_value(timeout_ms, slow_step):
    """No-response-timer register value for a timeout, matching the reference."""
    carrier = 13_560_000
    step = 4096 if slow_step else 64
    numerator = max(1, int(timeout_ms)) * carrier
    denominator = step * 1000
    v = (numerator + denominator - 1) // denominator
    return max(1, min(0xFFFF, v))


def _select_command(level):
    return (0x91 + level * 2) & 0xFF        # L1=0x93, L2=0x95, L3=0x97


def _type_name_for_sak(sak):
    if sak == 0x00:
        return "NFC Forum Type 2 / Ultralight-compatible"
    if sak in (0x08, 0x28):
        return "MIFARE Classic 1K-compatible"
    if sak == 0x09:
        return "MIFARE Classic Mini-compatible"
    if sak in (0x18, 0x38):
        return "MIFARE Classic 4K-compatible"
    if sak & 0x20:
        return "NFC-A / ISO-DEP (Type 4-compatible)"
    return "NFC-A tag"


# ================================================================ ST25R3916
class St25r3916:
    """One handle to the cap's ST25R3916 on /dev/spidev0.2. open() powers the cap,
    brings the chip up and leaves the NFC-A field ON (as the reference driver does
    after initialize()); read_tag() polls once for a Type-A tag; close() turns the
    field off and releases power."""

    SPI_BUS, SPI_DEV = 0, 2            # /dev/spidev0.2 (needs the G22 overlay)
    SPI_HZ = 1_000_000                 # reference default; LCD shares SPI0
    SPI_MODE = 1                       # mode 1 (linux_nfc_backend.cpp)
    PIN_PWR = 26                       # G26 high = cap 3.3 V enable
    PIN_IRQ = 23                       # G23 = ST25R3916 IRQ (rising); polled hint

    def __init__(self):
        self.ok = False
        self.present = False
        self.error = None
        self.identity = None
        self._spi = None
        self._gpio = None
        self._saved_ext5v = None
        self._saved_usbfun = None
        self._stored_ints = 0
        self._ready = False
        self._emulating = False
        self._emu_selected = False

    # -- transport primitives (overridden by the I2C subclass) --------------
    def _is_open(self):
        return self._spi is not None

    def _txn_write(self, data):
        """Write a byte sequence (operation byte first), discard the read-back."""
        self._spi.xfer2([b & 0xFF for b in data])

    def _txn_read(self, cmd_bytes, n):
        """Write cmd_bytes, clock n more bytes, return those n bytes. On SPI this
        is one full-duplex transfer: the read bytes land after the command bytes."""
        rx = self._spi.xfer2([b & 0xFF for b in cmd_bytes] + [0x00] * n)
        return bytes(rx[len(cmd_bytes):len(cmd_bytes) + n])

    # -- register / command layer (shared by both transports) --------------
    def _read_regs(self, reg, n):
        return self._txn_read([_OP_READ_REG | (reg & 0x3F)], n)

    def _read_reg(self, reg):
        return self._read_regs(reg, 1)[0]

    def _read_reg16(self, reg):
        b = self._read_regs(reg, 2)
        return (b[0] << 8) | b[1]

    def _write_regs(self, reg, values):
        self._txn_write([reg & 0x3F] + [v & 0xFF for v in values])

    def _write_reg(self, reg, value):
        self._write_regs(reg, [value])

    def _write_reg16(self, reg, value):
        self._write_regs(reg, [(value >> 8) & 0xFF, value & 0xFF])

    def _write_reg32(self, reg, value):
        self._write_regs(reg, [(value >> 24) & 0xFF, (value >> 16) & 0xFF,
                               (value >> 8) & 0xFF, value & 0xFF])

    def _read_reg_b(self, reg):
        return self._txn_read([_CMD_SPACE_B, _OP_READ_REG | (reg & 0x3F)], 1)[0]

    def _write_reg_b(self, reg, value):
        self._txn_write([_CMD_SPACE_B, reg & 0x3F, value & 0xFF])

    def _cmd(self, command, data=None):
        self._txn_write([command] + list(data or []))

    def _modify(self, reg, set_mask, clear_mask):
        cur = self._read_reg(reg)
        new = (cur & ~clear_mask) | set_mask
        if new != cur:
            self._write_reg(reg, new & 0xFF)

    def _fifo_write(self, values):
        self._txn_write([_OP_LOAD_FIFO] + [v & 0xFF for v in values])

    def _fifo_size(self):
        status = self._read_reg16(_REG_FIFO_STATUS1)   # (0x1E<<8)|0x1F
        return (status >> 8) | ((status & 0x00C0) << 2)

    def _fifo_read(self, capacity):
        avail = self._fifo_size()
        if avail == 0:
            return b""
        n = min(avail, capacity)
        return self._txn_read([_OP_READ_FIFO], n)

    def _set_tx_len(self, nbytes, bits=0):
        self._write_reg16(_REG_NUM_TX_BYTES1, ((nbytes & 0x1FF) << 3) | (bits & 0x07))

    # -- interrupts (polled) ------------------------------------------------
    def _read_ints(self):
        error = self._read_reg(_REG_ERR_WUP_INT)
        main_timer = self._read_reg16(_REG_MAIN_INT)    # main<<8 | timer
        passive = self._read_reg(_REG_PT_INT)
        return (main_timer << 16) | (error << 8) | passive

    def _clear_ints(self):
        self._stored_ints = 0
        for _ in range(4):
            self._read_ints()

    def _wait_int(self, flags, timeout_ms):
        deadline = time.time() + timeout_ms / 1000.0
        while True:
            self._stored_ints |= self._read_ints()
            matched = self._stored_ints & flags
            if matched:
                self._stored_ints &= ~matched
                return matched
            if time.time() >= deadline:
                return 0
            time.sleep(0.001)

    # -- lifecycle ----------------------------------------------------------
    def open(self):
        """Power the cap, open SPI, run the full ST25R3916 bring-up, leave the
        NFC-A field on. Sets .present / .ok / .error / .identity."""
        if _hw_blocked():
            self.error = "headless"
            return False
        if not os.path.exists(SPI_DEV_PATH):
            self.error = "no %s (overlay not loaded?)" % SPI_DEV_PATH
            return False
        try:
            import spidev  # device only
        except Exception as e:  # noqa: BLE001
            self.error = "spidev import: %s" % e
            return False
        try:
            self._power_on()
            self._spi = spidev.SpiDev()
            self._spi.open(self.SPI_BUS, self.SPI_DEV)
            self._spi.max_speed_hz = self.SPI_HZ
            self._spi.mode = self.SPI_MODE
            self._spi.bits_per_word = 8
            self._initialize()
            self.ok = self.present and self._ready and self.error is None
            if not self.ok:
                self.close()
            return self.ok
        except St25rError as e:
            self.error = str(e)
            self.close()
            return False
        except Exception as e:  # noqa: BLE001
            self.error = "open: %s" % e
            self.close()
            return False

    def _power_on(self):
        """Reference power sequence: route G23/G26 off the USB mux (ext_usb_gpio_fun
        = 0), drive G26 high (pinctrl + gpiod), enable the 5 V rail (ext_5v_out)."""
        self._saved_usbfun = _led_write("ext_usb_gpio_fun", 0)
        self._pinctrl("26", "op", "dh")
        self._gpio = _Gpio("/dev/gpiochip0")
        self._gpio.output(self.PIN_PWR, True)        # G26 = cap 3.3 V enable
        try:
            self._gpio.input(self.PIN_IRQ)           # G23 = IRQ (polled hint)
        except Exception:  # noqa: BLE001
            pass
        self._saved_ext5v = _led_write("ext_5v_out", 1)
        time.sleep(0.05)

    def _pinctrl(self, *args):
        import subprocess
        try:
            subprocess.run(["pinctrl", "set"] + list(args), timeout=2,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        try:
            if self._is_open() and self._ready:
                self._stop_field()
        except Exception:  # noqa: BLE001
            pass
        self._ready = False
        if self._spi is not None:
            try:
                self._spi.close()
            except Exception:  # noqa: BLE001
                pass
            self._spi = None
        # Release G26 WITHOUT driving it low (releasing retains the level; driving
        # it low gates the Cap 3.3 V rail that also feeds the shared LCD SPI).
        if self._gpio is not None:
            self._gpio.close()
            self._gpio = None
        if self._saved_usbfun is not None:
            _led_write("ext_usb_gpio_fun", int(self._saved_usbfun or 0))
            self._saved_usbfun = None
        # Leave ext_5v_out as the reference does (it keeps the shared rail up).
        self._saved_ext5v = None
        self.ok = False

    # -- bring-up (faithful port of St25r3916Driver::initialize) ------------
    def _initialize(self):
        self._stop_field()
        time.sleep(0.05)

        # IC-identity probe (5 attempts).
        for _ in range(5):
            self.identity = self._read_reg(_REG_IC_IDENTITY)
            if (self.identity & _IDENTITY_MASK) == _ST25R3916_IDENTITY:
                self.present = True
                break
            time.sleep(0.02)
        if not self.present:
            self.error = "ST25R3916 id=0x%02X (no cap? wrong SPI mode?)" % (self.identity or 0)
            return

        self._cmd(_CMD_STOP)
        self._modify(_REG_OP_CONTROL, 0, _OP_TX | _OP_RX)
        time.sleep(0.002)

        # Set Default + ST overheat-protection errata frame.
        self._cmd(_CMD_SET_DEFAULT)
        self._cmd(_CMD_TEST_ACCESS, [0x04, 0x10])

        # IO config: both MISO pull-downs on (0x08 | 0x10), as M5's Cap driver uses.
        self._write_regs(_REG_IO_CONF1, [0x07, 0x24 | 0x08 | 0x10])
        self._write_reg(_REG_TX_DRIVER, 0xD0)

        self._write_reg_b(_REGB_RESISTIVE_AM, 0x80)
        self._write_reg_b(_REGB_RESISTIVE_AM, 0x00)
        self._write_reg(_REG_EXT_FIELD_ON, 0x13)
        self._write_reg(_REG_EXT_FIELD_OFF, 0x02)
        self._modify(_REG_NFCIP1, 0x50, 0xF0)
        self._write_reg(_REG_PT_MOD, 0x5F)
        self._write_reg_b(_REGB_EMD_SUPPRESS, 0x40)
        self._write_reg(_REG_ANT_TUNE1, 0x82)
        self._write_reg(_REG_ANT_TUNE2, 0x82)
        self._cmd(_CMD_CLEAR_FIFO)

        self._write_reg32(_REG_MASK_MAIN_INT, 0xFFFFFFFF)
        self._clear_ints()
        self._enable_oscillator()
        self._write_reg32(_REG_MASK_MAIN_INT, 0)

        self._cmd(_CMD_MEASURE_VDD)
        time.sleep(0.001)
        self._read_reg(_REG_AD_OUTPUT)                 # measured supply (ignored)
        self._cmd(_CMD_ADJUST_REGS)
        time.sleep(0.005)
        self._read_reg_b(_REGB_REGULATOR_DISP)         # regulator display (ignored)

        self._configure_nfca()
        self._ready = True

    def _enable_oscillator(self):
        self._modify(_REG_MASK_MAIN_INT, 0, 0x80)      # unmask osc interrupt
        self._clear_ints()
        self._modify(_REG_OP_CONTROL, _OP_OSC, 0)
        self._wait_int(_INT_OSC, 50)
        for _ in range(10):
            if self._read_reg(_REG_AUX_DISPLAY) & _AUXD_OSC_OK:
                return
            time.sleep(0.001)
        raise St25rError("oscillator did not report stable")

    def _configure_nfca(self):
        self._cmd(_CMD_STOP)
        self._modify(_REG_OP_CONTROL, 0, _OP_WAKEUP)
        self._write_reg(_REG_MODE_DEF, 0x08)           # ISO14443A, initiator
        self._write_reg(_REG_BITRATE, 0x00)            # 106 kbps both ways
        self._write_reg(_REG_ISO14443A, 0x00)
        self._modify(_REG_TIMER_EMV, 0, _TIMER_NRT_EMV)
        self._modify(_REG_AUX_DEF, 0, _AUX_DISABLE_CORR)
        self._write_reg_b(_REGB_OVERSHOOT1, 0x40)
        self._write_reg_b(_REGB_OVERSHOOT2, 0x03)
        self._write_reg_b(_REGB_UNDERSHOOT1, 0x40)
        self._write_reg_b(_REGB_UNDERSHOOT2, 0x03)
        self._write_reg_b(_REGB_CORRELATOR1, 0x47)
        self._write_reg_b(_REGB_CORRELATOR2, 0x00)
        self._write_reg(_REG_RX_CONF1, 0x08)
        self._write_reg(_REG_RX_CONF2, 0x2D)
        self._write_reg(_REG_RX_CONF3, 0xD8)
        self._write_reg(_REG_RX_CONF4, 0x22)
        self._cmd(_CMD_RESET_RXGAIN)
        self._write_reg32(_REG_MASK_MAIN_INT, 0)
        self._clear_ints()
        self._enable_field()

    def _enable_field(self):
        self._cmd(_CMD_STOP)
        self._modify(_REG_OP_CONTROL, 0, _OP_TX | _OP_RX | _OP_WAKEUP | _OP_FIELD_DETECTOR)
        self._modify(_REG_OP_CONTROL, _OP_FIELD_DET_CA, _OP_FIELD_DETECTOR)
        self._write_reg_b(_REG_FIELD_ON_GUARD, 33)     # ~5 ms guard
        self._clear_ints()
        self._cmd(_CMD_INITIAL_FIELD_ON)
        flags = self._wait_int(_INT_FIELD_GUARD_DONE | _INT_FIELD_COLLISION, 15)
        if flags & _INT_FIELD_COLLISION:
            raise St25rError("external RF field detected during collision avoidance")
        if not (flags & _INT_FIELD_GUARD_DONE):
            raise St25rError("NFC field-on guard timer did not complete")
        self._modify(_REG_OP_CONTROL, _OP_RX, _OP_WAKEUP)
        if not (self._read_reg(_REG_OP_CONTROL) & _OP_TX):
            raise St25rError("RF transmitter not retained after field-on")

    def _stop_field(self):
        self._cmd(_CMD_STOP)
        self._modify(_REG_OP_CONTROL, 0, _OP_TX | _OP_RX)

    def _reset_field(self):
        self._cmd(_CMD_STOP)
        self._write_reg(_REG_OP_CONTROL, _OP_OSC)
        time.sleep(0.006)
        self._configure_nfca()

    def _prepare_transceive(self):
        self._cmd(_CMD_STOP)
        self._cmd(_CMD_RESET_RXGAIN)

    def _set_nrt(self, timeout_ms):
        slow = (self._read_reg(_REG_TIMER_EMV) & 0x01) != 0
        self._write_reg16(_REG_NRT1, _nrt_value(timeout_ms, slow))

    # -- ISO14443A activation ----------------------------------------------
    def _request_wakeup(self):
        """WUPA -> ATQA. Returns ('response', atqa_bytes) / ('notag', None) /
        ('inconclusive', None)."""
        self._ensure_field()
        self._prepare_transceive()
        self._set_nrt(4)
        self._write_reg(_REG_ISO14443A, 0x00)
        self._modify(_REG_AUX_DEF, _AUX_NO_CRC_RX, 0)
        self._clear_ints()
        self._cmd(_CMD_CLEAR_FIFO)
        self._set_tx_len(0)
        self._cmd(_CMD_TX_WUPA)
        flags = self._wait_int(_INT_RX_END | _INT_COLLISION | _INT_NO_RESPONSE | _INT_RX_ERRORS, 6)
        rx_activity = (flags & (_INT_RX_START | _INT_RX_END | _INT_COLLISION | _INT_RX_ERRORS)) != 0
        if (flags & _INT_RX_ERRORS) or not (flags & (_INT_RX_END | _INT_COLLISION)):
            if (flags & _INT_NO_RESPONSE) and not rx_activity:
                return ("notag", None)
            return ("inconclusive", None)
        for _ in range(3):
            if self._fifo_size() >= 2:
                break
            time.sleep(0.001)
        atqa = self._fifo_read(2)
        if len(atqa) < 2:
            return ("inconclusive", None)
        return ("response", atqa)

    def _ensure_field(self):
        """Light version of the reference ensureNfcAField: if the field/profile has
        drifted off, reconfigure NFC-A."""
        op = self._read_reg(_REG_OP_CONTROL)
        want = _OP_OSC | _OP_RX | _OP_TX
        if (op & want) != want:
            if not (op & _OP_OSC):
                self._enable_oscillator()
            self._configure_nfca()

    def _anticollision_level(self, level):
        """Bit-frame anticollision for one cascade level. Returns the 5-byte
        response (CT/UID.. + BCC) or None. Handles collisions as the reference."""
        self._set_nrt(8)
        self._write_reg(_REG_ISO14443A, 0x01)
        self._modify(_REG_AUX_DEF, 0, _AUX_NO_CRC_RX)

        frame = bytearray([_select_command(level), 0x20, 0, 0, 0, 0, 0])
        sent_bytes = 2
        sent_bits = 0
        resp_offset = 0
        response = bytearray(5)

        for _ in range(32):
            self._prepare_transceive()
            self._clear_ints()
            self._cmd(_CMD_CLEAR_FIFO)
            self._fifo_write(frame[:sent_bytes + (1 if sent_bits else 0)])
            self._set_tx_len(sent_bytes, sent_bits)
            self._cmd(_CMD_TX_NO_CRC)
            flags = self._wait_int(_INT_RX_END | _INT_COLLISION | _INT_NO_RESPONSE | _INT_RX_ERRORS, 10)
            collision = (flags & _INT_COLLISION) != 0
            if not collision and not (flags & _INT_RX_END):
                return None
            if resp_offset >= len(response):
                return None
            chunk = self._fifo_read(len(response) - resp_offset)
            actual = len(chunk)
            if actual == 0:
                return None
            response[resp_offset:resp_offset + actual] = chunk
            if not collision:
                return bytes(response)
            # Collision recovery (multiple tags in field).
            cd = self._read_reg(_REG_COLLISION)
            coll_bytes = (cd >> 4) & 0x0F
            coll_bits = (cd >> 1) & 0x07
            if resp_offset + actual > len(response) or coll_bytes < 2 or coll_bytes > 6:
                return None
            coll_byte = response[resp_offset + actual - 1] | (1 << coll_bits)
            sent_bytes = coll_bytes + (1 if coll_bits == 7 else 0)
            sent_bits = (coll_bits + 1) & 0x07
            if sent_bytes >= len(frame):
                return None
            frame[1] = (sent_bytes << 4) | sent_bits
            frame[2:2 + actual] = response[resp_offset:resp_offset + actual]
            frame[sent_bytes] = coll_byte & 0xFF
            resp_offset = actual - 1
            if sent_bits:
                v = (response[resp_offset] >> sent_bits) << sent_bits
                response[resp_offset] = (v | coll_byte) & 0xFF
        return None

    def _select_level(self, level, anticollision):
        """SELECT with the 5 anticollision bytes -> SAK byte, or None."""
        frame = bytes([_select_command(level), 0x70]) + bytes(anticollision)
        resp = self._transceive(frame, with_crc=True, want=3, timeout_ms=8, minimum=3)
        if len(resp) != 3:
            return None
        return resp[0]

    def _halt(self):
        self._prepare_transceive()
        self._write_reg(_REG_ISO14443A, 0x00)
        self._modify(_REG_AUX_DEF, 0, _AUX_NO_CRC_RX)
        self._clear_ints()
        self._cmd(_CMD_CLEAR_FIFO)
        self._fifo_write([0x50, 0x00])
        self._set_tx_len(2)
        self._cmd(_CMD_TX_WITH_CRC)
        self._wait_int(_INT_TX_END, 3)
        time.sleep(0.001)

    def _transceive(self, frame, with_crc, want, timeout_ms, minimum):
        self._prepare_transceive()
        self._set_nrt(timeout_ms)
        self._write_reg(_REG_ISO14443A, 0x00)
        self._modify(_REG_AUX_DEF, 0, _AUX_NO_CRC_RX)
        self._clear_ints()
        self._cmd(_CMD_CLEAR_FIFO)
        self._fifo_write(frame)
        self._set_tx_len(len(frame))
        self._cmd(_CMD_TX_WITH_CRC if with_crc else _CMD_TX_NO_CRC)
        flags = self._wait_int(_INT_RX_END | _INT_NO_RESPONSE | _INT_RX_ERRORS, timeout_ms + 2)
        if (flags & (_INT_NO_RESPONSE | _INT_RX_ERRORS)) or not (flags & _INT_RX_END):
            return b""
        for _ in range(3):
            if self._fifo_size() >= minimum:
                break
            time.sleep(0.001)
        resp = self._fifo_read(want)
        if len(resp) < minimum:
            return b""
        return resp

    def _read_type2_block(self, page):
        """Type-2 READ (0x30): returns 16 bytes (4 pages) or None."""
        resp = self._transceive(bytes([0x30, page & 0xFF]), with_crc=True,
                                want=16, timeout_ms=12, minimum=16)
        return resp if len(resp) == 16 else None

    # -- the UI entry point -------------------------------------------------
    # Coupling through a plastic fob is intermittent: a single WUPA answers only
    # some of the time (bench-measured ~10-50 %), so one wakeup per call misses a
    # steadily-held tag. Retry the wakeup a few times inside one read_tag() call;
    # this stays cheap when no tag is present (each miss is a ~4 ms NRT timeout).
    WUPA_TRIES = 6

    def read_tag(self):
        """Poll for an ISO14443A tag, retrying the wakeup to ride out intermittent
        coupling. Returns a dict with uid (bytes), atqa (int), sak (int), type (str)
        and pages ([(n, 4-byte), ...] for Type 2), or None if no tag answered."""
        if not self._is_open() or not self.present or not self._ready:
            return None
        try:
            for _ in range(self.WUPA_TRIES):
                kind, atqa = self._request_wakeup()
                if kind != "response":
                    continue                       # notag / inconclusive -> retry
                tag = self._activate(atqa)
                if tag is not None:
                    self._halt()
                    return tag
                # Woke the tag but the activation stalled mid-chain; drop the
                # field and try a fresh wakeup.
                self._reset_field()
            return None
        except St25rError:
            try:
                self._reset_field()
            except Exception:  # noqa: BLE001
                pass
            return None
        except Exception:  # noqa: BLE001
            return None

    def _activate(self, atqa):
        """Run anticollision + SELECT across cascade levels to build the UID, then
        (for Type-2 tags) read the first pages. Returns the tag dict or None if the
        chain did not complete."""
        uid = bytearray()
        sak = 0
        for level in range(1, 4):
            ac = self._anticollision_level(level)
            if ac is None or len(ac) != 5:
                return None
            bcc = 0
            for b in ac:
                bcc ^= b
            if bcc != 0:
                return None
            cascade = ac[0] == 0x88
            uid += bytes(ac[1:4]) if cascade else bytes(ac[0:4])
            s = self._select_level(level, ac)
            if s is None:
                return None
            sak = s
            more = (sak & 0x04) != 0
            if cascade != more:
                return None
            if not more:
                break
        else:
            return None

        atqa_int = (atqa[1] << 8) | atqa[0]
        pages = []
        if sak == 0x00:
            for base in range(0, 16, 4):
                blk = self._read_type2_block(base)
                if blk is None:
                    break
                for k in range(4):
                    pages.append((base + k, blk[k * 4:k * 4 + 4]))
        return {"uid": bytes(uid), "atqa": atqa_int, "sak": sak,
                "type": _type_name_for_sak(sak), "pages": pages}

    # -- card emulation (NFC-A passive target / listen mode) ----------------
    # Ported from Flipper's furi_hal_nfc_iso14443a listener path (same silicon):
    #   targets/f7/furi_hal/furi_hal_nfc_iso14443a.c  (listener_init / col_res_data)
    #   targets/f7/furi_hal/furi_hal_nfc.c            (load-modulation setup)
    # The chip auto-answers REQA/WUPA + anticollision + SELECT from Passive-Target
    # Memory A; we only arm it and load the UID/ATQA/SAK. This is UID-LEVEL ONLY:
    # a reader command after SELECT (e.g. MIFARE auth 0x60/0x61) goes unanswered,
    # because the ST25R3916 has no Crypto1 engine. It opens UID-gated readers; a
    # reader that authenticates a sector will reject it (expected, not a bug).
    def emulate(self, card):
        """Arm passive-target emulation presenting `card`'s UID/ATQA/SAK.
        Returns True once armed (the chip then responds on its own)."""
        if not self._is_open() or not self.present or not self._ready:
            return False
        uid = card.get("uid")
        if isinstance(uid, str):
            try:
                uid = bytes(int(x, 16) for x in uid.split())
            except ValueError:
                return False
        if not isinstance(uid, (bytes, bytearray)) or len(uid) not in (4, 7):
            return False
        uid = bytes(uid)
        atqa_int = int(card.get("atqa") or 0x0004)
        atqa = [atqa_int & 0xFF, (atqa_int >> 8) & 0xFF]
        sak = int(card.get("sak") or 0x08) & 0xFF
        try:
            self._configure_target()
            self._load_pt_memory(uid, atqa, sak)
            self._arm_target()
            self._stored_ints = 0
            self._emulating = True
            self._emu_selected = False
            return True
        except Exception:  # noqa: BLE001
            try:
                self._reset_field()
            except Exception:  # noqa: BLE001
                pass
            self._emulating = False
            return False

    def _configure_target(self):
        """Emulation-specific analog setup the reader bring-up does not do: turn on
        load modulation, drop RFO resistance while modulating, and set the external
        field-detector thresholds so we notice a reader's field."""
        self._cmd(_CMD_STOP)
        self._modify(_REG_OP_CONTROL, 0, _OP_TX)        # we never drive our own field
        cur = self._read_reg_b(_REGB_AUX_MOD)
        self._write_reg_b(_REGB_AUX_MOD, cur | _AUXMOD_LM_EXT | _AUXMOD_LM_DRI)
        self._write_reg(_REG_PT_MOD, _PT_MOD_LISTEN)
        self._write_reg(_REG_EXT_FIELD_ON, _FIELD_THRESH_ACTV_LM)
        self._write_reg(_REG_EXT_FIELD_OFF, _FIELD_THRESH_DEACTV_LM)

    def _load_pt_memory(self, uid, atqa, sak):
        """Build the 15-byte Passive-Target Memory A image and load it (opcode
        0xA0). Layout: UID[0..9], ATQA[10..11], SAK cascade levels [12..14]."""
        if len(uid) == 4:
            self._modify(_REG_AUX_DEF, _AUX_NFCID_4B, _AUX_NFCID_MASK)
        else:
            self._modify(_REG_AUX_DEF, _AUX_NFCID_7B, _AUX_NFCID_MASK)
        pt = bytearray(15)
        pt[0:len(uid)] = uid
        pt[10] = atqa[0]
        pt[11] = atqa[1]
        if len(uid) == 4:
            pt[12] = sak & ~0x04
        else:
            pt[12] = 0x04                               # CL1 cascade bit for 7-byte UID
        pt[13] = sak & ~0x04
        pt[14] = sak & ~0x04
        self._txn_write([_OP_LOAD_PT_A] + list(pt))

    def _arm_target(self):
        """Enter NFC-A target mode and arm the passive-target logic (GOTO_SENSE),
        line-for-line with the Flipper listener_init."""
        self._write_reg(_REG_OP_CONTROL, _OP_OSC | _OP_RX | _OP_FIELD_DETECTOR)  # 0xC3
        self._write_reg(_REG_MODE_DEF, _MODE_TARG | _MODE_OM_TARG_NFCA)          # 0x88
        self._write_reg(_REG_NFCIP1, _PT_LISTEN)                                 # 0x5C
        self._write_reg(_REG_MASK_RX_TIMER, 0x02)
        self._cmd(_CMD_STOP)
        self._write_reg32(_REG_MASK_MAIN_INT, 0)        # poll-based: unmask everything
        self._clear_ints()
        self._modify(_REG_NFCIP1, 0, _PT_D_106_AC_A)    # enable auto anticollision
        self._cmd(_CMD_GOTO_SENSE)

    def emulate_poll(self):
        """Non-blocking. While emulating, report reader interaction:
        'selected' once a reader has run anticollision+SELECT (sticky),
        'field' if an external field is present, else None."""
        if not self._emulating:
            return None
        try:
            self._stored_ints |= self._read_ints()
        except Exception:  # noqa: BLE001
            return "selected" if self._emu_selected else None
        if self._stored_ints & _INT_TARGET_SELECTED:
            self._emu_selected = True
        if self._emu_selected:
            return "selected"
        if self._stored_ints & _INT_EXT_FIELD_ON:
            return "field"
        return None

    def stop_emulate(self):
        """Leave target mode, turn load modulation back off, and restore the
        reader-mode NFC-A field so a subsequent read_tag() still works."""
        self._emulating = False
        self._emu_selected = False
        if not self._is_open():
            return
        try:
            self._cmd(_CMD_STOP)
            cur = self._read_reg_b(_REGB_AUX_MOD)
            self._write_reg_b(_REGB_AUX_MOD, cur & ~(_AUXMOD_LM_EXT | _AUXMOD_LM_DRI))
            self._write_reg(_REG_PT_MOD, 0x5F)              # reader default
            self._write_reg(_REG_EXT_FIELD_ON, 0x13)
            self._write_reg(_REG_EXT_FIELD_OFF, 0x02)
            self._reset_field()
        except Exception:  # noqa: BLE001
            pass

    def sniff(self):
        return []


# ===================================================== ST25R3916 NFC UNIT (I2C)
class St25r3916I2C(St25r3916):
    """The M5Stack "Unit NFC": the SAME ST25R3916 chip on the Grove I2C bus at the
    fixed address 0x50 (gear.md, authoritative). Only the transport changes, so all
    of the register map and ISO14443A activation above is reused verbatim; only the
    two I2C transaction primitives and the power-free lifecycle differ. The ST25R3916
    I2C framing sends the same operation byte (0x40/0x80/0x9F/0xFB/command) as the
    first data byte, and a register read is write-then-repeated-start-read."""

    I2C_ADDR = 0x50

    def __init__(self):
        super().__init__()
        self._bus = None
        self._busnum = None

    def open(self, busnum):
        if _hw_blocked():
            self.error = "headless"
            return False
        try:
            from smbus2 import SMBus  # device only
        except Exception as e:  # noqa: BLE001
            self.error = "smbus2 import: %s" % e
            return False
        try:
            self._bus = SMBus(busnum)
            self._busnum = busnum
            self._initialize()
            self.ok = self.present and self._ready and self.error is None
            if not self.ok:
                self.close()
            return self.ok
        except St25rError as e:
            self.error = str(e)
            self.close()
            return False
        except Exception as e:  # noqa: BLE001
            self.error = "open i2c-%s: %s" % (busnum, e)
            self.close()
            return False

    def close(self):
        try:
            if self._is_open() and self._ready:
                self._stop_field()
        except Exception:  # noqa: BLE001
            pass
        self._ready = False
        if self._bus is not None:
            try:
                self._bus.close()
            except Exception:  # noqa: BLE001
                pass
            self._bus = None
        self.ok = False

    def _is_open(self):
        return self._bus is not None

    # -- I2C transport (overrides the SPI primitives) -----------------------
    def _txn_write(self, data):
        from smbus2 import i2c_msg
        self._bus.i2c_rdwr(i2c_msg.write(self.I2C_ADDR, [b & 0xFF for b in data]))

    def _txn_read(self, cmd_bytes, n):
        from smbus2 import i2c_msg
        w = i2c_msg.write(self.I2C_ADDR, [b & 0xFF for b in cmd_bytes])
        r = i2c_msg.read(self.I2C_ADDR, n)
        self._bus.i2c_rdwr(w, r)
        return bytes(r)


def i2c_bus_numbers():
    """Every /dev/i2c-N bus number present, ascending. Device-only."""
    import glob
    nums = []
    for p in glob.glob("/dev/i2c-*"):
        try:
            nums.append(int(p.rsplit("-", 1)[1]))
        except ValueError:
            pass
    return sorted(nums)


def open_unit():
    """Scan the I2C buses for an M5 Unit NFC (ST25R3916 at 0x50) and return an
    opened St25r3916I2C, or None. Only a real ST25R3916 passes the IC-identity
    probe, so a plain EEPROM sharing 0x50 is rejected. Device-only."""
    if _hw_blocked():
        return None
    for b in i2c_bus_numbers():
        r = St25r3916I2C()
        try:
            if r.open(b) and r.present:
                return r
        except Exception:  # noqa: BLE001
            pass
        r.close()
    return None
