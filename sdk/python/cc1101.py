"""cc1101.py: driver for the M5Stack CC1101 sub-GHz cap (the one CC1101 driver).

This is the M5 cap (CC1101 on /dev/spidev0.1, hardware CS, GPIO-switched
antennas), NOT the third-party PINGEQUA "Hydra" CC1101+nRF24 combo (that one has
a bit-banged CSN on G14 and lives in apps/subghz/radio.py as Cc1101Hydra). The
full RX path -- RSSI `scan`, raw-OOK `capture`, and OOK `transmit` -- lifted into
the SDK so every app shares one driver instead of a private copy. sonify uses
only the RX/RSSI half (a listening app has no business keying a transmitter); the
subghz app uses capture/transmit too.

    r = Cc1101Raw(); r.open()
    if r.ok:
        bands = r.scan(ISM_PRESETS)          # {freq_khz: rssi_dbm}
        cap = r.capture(433920, 4.0)         # -> Capture (raw OOK timings) or None
        r.transmit(433920, cap.durations)    # replay
    r.close()

SPI /dev/spidev0.1 is shared with the LoRa cap and meshtasticd, so pause
meshtasticd and attach only one cap at a time.

Three antennas: the cap has a separate antenna path per band, chosen by the
RF_SW0 line (GPIO14) together with the GDO2/IOCFG2 line -- see _select_antenna:
315 MHz, 433 MHz, and 868/915 MHz (the top two share one path). Same wiring the
chatradio.Cc1101Radio driver uses.

UNVERIFIED ON DEVICE: the register profile (OOK AGC / RX bandwidth), the antenna
mapping and the raw-OOK capture/replay timing come straight from the subghz app's
driver, whose own header marks them a first draft to bring up on real hardware.
open() checks the chip version and sets .error (leaving .ok False) if the cap
doesn't answer, so a caller degrades gracefully. gpiod/spidev are imported inside
methods, so this module imports fine on a computer (where only a caller's FAKE
path runs).
"""
import time

# ---------------------------------------------------------------- ISM presets
ISM_PRESETS = [("315", 315000), ("433", 433920), ("868", 868350), ("915", 915000)]
# a usable noise floor / strong-signal span for mapping RSSI to a bar (dBm).
RSSI_FLOOR, RSSI_CEIL = -110, -30


def preset_label(freq_khz):
    return "%.2f MHz" % (freq_khz / 1000.0)


def preset_code(freq_khz):
    for code, khz in ISM_PRESETS:
        if khz == freq_khz:
            return code
    return "%.0f" % (freq_khz / 1000.0)


# ---------------------------------------------------------------- Capture value
# A captured burst. `durations` is a list of signed microseconds, Flipper-style:
# +N = the signal was HIGH (carrier on) for N us, -N = LOW (carrier off) for N us,
# strictly alternating and starting with a HIGH edge.
class Capture:
    def __init__(self, freq_khz, durations, preset="OOK"):
        self.freq_khz = freq_khz
        self.durations = list(durations)
        self.preset = preset

    @property
    def pulses(self):
        return len(self.durations)

    @property
    def total_us(self):
        return sum(abs(d) for d in self.durations)

    @property
    def shortest_us(self):
        return min((abs(d) for d in self.durations), default=0)

    @property
    def longest_us(self):
        return max((abs(d) for d in self.durations), default=0)

    def to_dict(self, name=None):
        d = {"freq_khz": self.freq_khz, "preset": self.preset, "durations": self.durations}
        if name is not None:
            d["name"] = name
        return d

    @classmethod
    def from_dict(cls, d):
        return cls(int(d.get("freq_khz", 433920)), [int(x) for x in d.get("durations", [])],
                   d.get("preset", "OOK"))


def _led_write(name, value):
    """Best-effort LED-class brightness write (the cap's 5V power rail)."""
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


# ---------------------------------------------------------------- GPIO helper
# Minimal libgpiod shim covering both the v1 and v2 Python APIs. Device only.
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
        req = gpiod.request_lines(self._chip_path, consumer="cc1101", config={offset: s})
        self._requests[offset] = req
        return req

    def _request_v1(self, offset, output, value=False):
        line = self._chip.get_line(offset)
        if output:
            line.request(consumer="cc1101", type=self._gpiod.LINE_REQ_DIR_OUT,
                         default_vals=[1 if value else 0])
        else:
            line.request(consumer="cc1101", type=self._gpiod.LINE_REQ_DIR_IN)
        self._requests[offset] = line
        return line

    def output(self, offset, value):
        # (Re)request the line as an output. Releasing first allows GDO0 to
        # switch between input (RX) and output (TX).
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

    def set(self, offset, value):
        req = self._requests[offset]
        if self._v2:
            v = self._gpiod.line.Value.ACTIVE if value else self._gpiod.line.Value.INACTIVE
            req.set_value(offset, v)
        else:
            req.set_value(1 if value else 0)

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
        for off in list(self._requests):
            self._release(off)
        if self._chip is not None:
            try:
                self._chip.close()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------- CC1101 raw (device)
# OOK/ASK asynchronous transparent mode. Device only; gated behind a caller's
# liveness check (open() sets .ok).
class Cc1101Raw:
    SPI_BUS, SPI_DEV = 0, 1            # /dev/spidev0.1
    SPI_HZ = 500_000
    PIN_GDO0, PIN_RF_SW0, PIN_PWR = 15, 14, 26
    XOSC_MHZ = 26.0
    TX_POWER_DBM = 10                 # own-gear replay; one of the PATABLE presets

    # command strobes / registers (same map as the chat cap)
    _CMD_SRES = 0x30
    _CMD_SRX = 0x34
    _CMD_STX = 0x35
    _CMD_SIDLE = 0x36
    _CMD_SPWD = 0x39
    _CMD_SFRX = 0x3A
    _CMD_SFTX = 0x3B
    _READ = 0x80
    _BURST = 0x40
    _REG_IOCFG2, _REG_IOCFG0 = 0x00, 0x02
    _REG_FREQ2, _REG_FREQ1, _REG_FREQ0 = 0x0D, 0x0E, 0x0F
    _REG_PATABLE = 0x3E
    _REG_VERSION, _REG_RSSI, _REG_MARCSTATE = 0x31, 0x34, 0x35

    def __init__(self):
        self.ok = False
        self.error = None
        self._spi = None
        self._gpio = None
        self._freq_khz = None
        self._gdo0_is_output = False

    # -- lifecycle -----------------------------------------------------------
    def open(self):
        import spidev  # device only
        # Route the EXT-header GPIOs (G23/G26 + the Cap's GDO0/RF_SW path) off the
        # USB mux onto plain GPIO. This defaults HIGH (=255, "USB") at boot, and
        # with it HIGH the CC1101 does not answer on spidev0.1 (VERSION reads 0x00)
        # -- same requirement the ST25R NFC driver on this cap documents. Saved so
        # close() can restore the boot default.
        self._saved_usbfun = _led_write("ext_usb_gpio_fun", 0)
        self._saved_ext = _led_write("ext_5v_out", 1)
        self._pinmux()
        self._gpio = _Gpio("/dev/gpiochip0")
        self._gpio.output(self.PIN_PWR, True)        # GPIO26 powers the cap
        self._gpio.output(self.PIN_RF_SW0, False)
        self._gpio.input(self.PIN_GDO0)              # GDO0 is the data line (RX first)
        self._gdo0_is_output = False
        time.sleep(0.1)                               # let the mux + rails settle
        self._spi = spidev.SpiDev()
        self._spi.open(self.SPI_BUS, self.SPI_DEV)
        self._spi.max_speed_hz = self.SPI_HZ
        self._spi.mode = 0
        self._spi.bits_per_word = 8
        # Defensive: this cap uses the kernel's HARDWARE CS1 (GPIO7). The Hydra
        # backend opens the same /dev/spidev0.1 with SPI_NO_CS, and spidev does NOT
        # restore that bit on close -- so a prior Hydra probe can leave SPI_NO_CS
        # latched on this spi_device, which stops CS1 asserting and makes the chip
        # read 0x00 for everyone (us, and meshtasticd/LoRa). Force it off here.
        try:
            self._spi.no_cs = False
        except (AttributeError, OSError):
            pass
        self._reset()
        self._configure_common()
        self.ok = self.error is None

    def _pinmux(self):
        import subprocess
        for args in (["14", "a5"], ["15", "a5"], ["26", "op", "dh"]):
            try:
                subprocess.run(["pinctrl", "set"] + args, timeout=2,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:  # noqa: BLE001
                pass

    def close(self):
        g = self._gpio
        try:
            if self._spi is not None:
                self._strobe(self._CMD_SIDLE)
                self._strobe(self._CMD_SPWD)
        except Exception:  # noqa: BLE001
            pass
        if self._spi is not None:
            try:
                self._spi.close()
            except Exception:  # noqa: BLE001
                pass
            self._spi = None
        if g is not None:
            try:
                g.set(self.PIN_RF_SW0, False)
            except Exception:  # noqa: BLE001
                pass
            g.close()
            self._gpio = None
        # Restore the EXT USB/GPIO mux to whatever it was before we forced it low.
        if getattr(self, "_saved_usbfun", None) is not None:
            _led_write("ext_usb_gpio_fun", int(self._saved_usbfun or 0))
            self._saved_usbfun = None
        self.ok = False

    # -- CC1101 primitives ---------------------------------------------------
    def _strobe(self, cmd):
        return self._spi.xfer2([cmd])[0]

    def _write_reg(self, reg, value):
        self._spi.xfer2([reg & 0x3F, value & 0xFF])

    def _read_reg(self, reg):
        addr = reg | self._READ
        if 0x30 <= reg <= 0x3D:               # status regs need the burst bit
            addr |= self._BURST
        return self._spi.xfer2([addr, 0x00])[1]

    def _write_burst(self, reg, data):
        self._spi.xfer2([(reg & 0x3F) | self._BURST] + list(data))

    def _reset(self):
        self._strobe(self._CMD_SRES)
        time.sleep(0.15)
        ver = self._read_reg(self._REG_VERSION)
        if ver in (0x00, 0xFF):
            self.error = "CC1101 version=0x%02X (check wiring/power)" % ver

    def _configure_common(self):
        # Base profile for ASK/OOK, asynchronous transparent mode.
        # Untested on device: the OOK AGC values and RX bandwidth are
        # the parts most likely to need SmartRF-Studio tuning for a clean slice.
        self._strobe(self._CMD_SIDLE)
        regs = {
            0x02: 0x0D,   # IOCFG0  -> GDO0 = asynchronous serial data output (RX)
            0x00: 0x2E,   # IOCFG2  -> hi-Z (antenna line set per-band later)
            0x03: 0x47,   # FIFOTHR
            0x06: 0xFF,   # PKTLEN
            0x07: 0x00,   # PKTCTRL1
            0x08: 0x32,   # PKTCTRL0 -> async serial mode (bits5:4=11), infinite len
            0x09: 0x00, 0x0A: 0x00,   # ADDR / CHANNR
            0x0B: 0x06,   # FSCTRL1
            0x0C: 0x00,   # FSCTRL0
            0x10: 0xC7,   # MDMCFG4  -> RX BW ~ 101 kHz / data-rate exponent
            0x11: 0x83,   # MDMCFG3  -> data-rate mantissa (~3.8 kBaud filter)
            0x12: 0x30,   # MDMCFG2  -> ASK/OOK (bits6:4=011), no sync (bits2:0=0)
            0x13: 0x22,   # MDMCFG1
            0x14: 0xF8,   # MDMCFG0
            0x15: 0x15,   # DEVIATN (unused for OOK)
            0x17: 0x30,   # MCSM1 -> stay in IDLE after RX/TX (we drive modes)
            0x18: 0x18,   # MCSM0 -> FS autocal when going IDLE->RX/TX
            0x19: 0x16,   # FOCCFG
            0x1B: 0x43,   # AGCCTRL2  (OOK-ish; verify on device)
            0x1C: 0x40,   # AGCCTRL1  -> OOK decision boundary
            0x1D: 0x91,   # AGCCTRL0
            0x21: 0x56,   # FREND1
            0x22: 0x11,   # FREND0 -> PA_POWER index 1 (needed for OOK on/off)
            0x23: 0xE9, 0x24: 0x2A, 0x25: 0x00, 0x26: 0x1F,   # FSCAL3..0
            0x2C: 0x81, 0x2D: 0x35, 0x2E: 0x09,               # TEST2/1/0
        }
        for reg, val in regs.items():
            self._write_reg(reg, val)
        self._strobe(self._CMD_SFRX)
        self._strobe(self._CMD_SFTX)

    def _set_frequency(self, freq_khz):
        if freq_khz == self._freq_khz:
            return
        self._strobe(self._CMD_SIDLE)
        frf = int((freq_khz / 1000.0 * 65536.0) / self.XOSC_MHZ)
        self._write_reg(self._REG_FREQ2, (frf >> 16) & 0xFF)
        self._write_reg(self._REG_FREQ1, (frf >> 8) & 0xFF)
        self._write_reg(self._REG_FREQ0, frf & 0xFF)
        self._select_antenna(freq_khz)
        self._write_reg(self._REG_PATABLE, self._pa_value(freq_khz))
        self._freq_khz = freq_khz

    def _select_antenna(self, freq_khz):
        # Route to the band's antenna path. The three paths (per the cap's three
        # antennas) are picked by RF_SW0 + the GDO2/IOCFG2 line:
        #   < 374 MHz  -> 315 antenna      (sw0 low,  iocfg2 0x6F)
        #   < 650 MHz  -> 433 antenna      (sw0 high, iocfg2 0x2F)
        #   else       -> 868/915 antenna  (sw0 high, iocfg2 0x6F)
        freq = freq_khz / 1000.0
        if freq < 374:
            sw0, iocfg2 = False, 0x6F
        elif freq < 650.5:
            sw0, iocfg2 = True, 0x2F
        else:
            sw0, iocfg2 = True, 0x6F
        self._gpio.set(self.PIN_RF_SW0, sw0)
        self._write_reg(self._REG_IOCFG2, iocfg2)

    def _pa_value(self, freq_khz):
        # OOK uses a 2-entry PATABLE (off/on). Only the on level is set here;
        # PATABLE[0] stays the register's reset default. Values from the chat
        # cap's reference table, 10 dBm column, by band.
        table = {0: 0xC0, 1: 0xC0, 2: 0xC2, 3: 0xC0}   # <374 / <650 / <891 / else
        freq = freq_khz / 1000.0
        band = 0 if freq < 374 else (1 if freq < 650.5 else (2 if freq < 891.5 else 3))
        return table[band]

    # -- analyzer ------------------------------------------------------------
    def scan(self, presets):
        """Tune each preset, settle, read the RSSI status register -> dBm."""
        out = {}
        for _code, khz in presets:
            try:
                self._set_gdo0_input()
                self._set_frequency(khz)
                self._strobe(self._CMD_SRX)
                time.sleep(0.004)                 # let RSSI settle
                raw = self._read_reg(self._REG_RSSI)
                out[khz] = (raw - 256) / 2 - 74 if raw >= 128 else raw / 2 - 74
                self._strobe(self._CMD_SIDLE)
            except Exception:  # noqa: BLE001
                out[khz] = RSSI_FLOOR
        return out

    def _set_gdo0_input(self):
        if self._gdo0_is_output:
            self._gpio.input(self.PIN_GDO0)
            self._gdo0_is_output = False

    # -- capture (RAW OOK RX) ------------------------------------------------
    def capture(self, freq_khz, timeout_s=4.0, cancel=None, min_pulses=8,
                idle_us=12000, max_pulses=2000):
        """Listen on freq and time the GDO0 edges into a signed-us list.
        Blocks up to timeout_s waiting for the first edge, then records until an
        idle gap (idle_us) or max_pulses. `cancel` is a threading.Event the UI
        sets to abort. Returns a Capture or None.
        Untested on device: Python GPIO polling is coarse (see header)."""
        self._set_gdo0_input()
        self._set_frequency(freq_khz)
        self._strobe(self._CMD_SFRX)
        self._write_reg(self._REG_IOCFG0, 0x0D)       # GDO0 = async serial data out
        self._strobe(self._CMD_SRX)
        time.sleep(0.003)
        gpio, pin = self._gpio, self.PIN_GDO0
        pc = time.perf_counter_ns
        deadline = pc() + int(timeout_s * 1e9)
        # wait for the line to go active (first mark) before timing
        while gpio.get(pin) == 0:
            if pc() > deadline or (cancel is not None and cancel.is_set()):
                self._strobe(self._CMD_SIDLE)
                return None
        durations = []
        level = 1
        edge_t = pc()
        last_activity = edge_t
        while True:
            cur = gpio.get(pin)
            now = pc()
            if cur != level:
                us = (now - edge_t) // 1000
                if us > 0:
                    durations.append(us if level else -us)
                level = cur
                edge_t = now
                last_activity = now
                if len(durations) >= max_pulses:
                    break
            elif level == 0 and (now - edge_t) > idle_us * 1000:
                break                                  # long silence -> burst done
            if (now - last_activity) > timeout_s * 1e9:
                break
            if cancel is not None and cancel.is_set():
                self._strobe(self._CMD_SIDLE)
                return None
        self._strobe(self._CMD_SIDLE)
        if len(durations) < min_pulses:
            return None
        if durations and durations[0] < 0:            # start on a HIGH edge
            durations = durations[1:]
        return Capture(freq_khz, durations, "OOK")

    # -- replay (RAW OOK TX) -------------------------------------------------
    def transmit(self, freq_khz, durations):
        """Bit-bang the saved timings back out via GDO0 in async TX mode.
        Untested on device: async-TX pin direction + bit-bang jitter."""
        if not durations:
            return False
        self._set_frequency(freq_khz)
        self._strobe(self._CMD_SIDLE)
        self._strobe(self._CMD_SFTX)
        # GDO0 becomes the modulator data INPUT; drive it from the MCU.
        self._gpio.output(self.PIN_GDO0, False)
        self._gdo0_is_output = True
        self._strobe(self._CMD_STX)
        time.sleep(0.001)
        pc = time.perf_counter_ns
        gpio, pin = self._gpio, self.PIN_GDO0
        for d in durations:
            gpio.set(pin, d > 0)
            end = pc() + abs(d) * 1000
            while pc() < end:                          # busy-wait the pulse width
                pass
        gpio.set(pin, False)
        self._strobe(self._CMD_SIDLE)
        # hand GDO0 back to the chip as an input for the next RX/scan
        self._gpio.input(self.PIN_GDO0)
        self._gdo0_is_output = False
        return True
