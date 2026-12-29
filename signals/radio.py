"""CC1101 in raw OOK/ASK mode for the subghz app.

The subghz UI only ever talks to a `SubGhz` object:

    r = make_radio()
    r.open()
    bands = r.scan(ISM_PRESETS)          # {freq_khz: rssi_dbm} for the analyzer
    caught = r.capture(433920, 4.0)      # -> Capture (raw OOK timings) or None
    r.transmit(433920, caught.durations) # replay the burst
    r.close()

On the device this drives the M5 CC1101 sub-GHz cap (/dev/spidev0.1) in the
CC1101's *asynchronous transparent* mode: the chip demodulates OOK/ASK and puts
the raw sliced signal on GDO0 (GPIO15). Timing the GDO0 edges gives a list of
pulse durations, the same as a Flipper RAW .sub capture. Replay drives
GDO0 as the modulator input and bit-bangs the saved timings back out.

The M5 CC1101 driver (Cc1101Raw), the Capture value, the ISM presets and the
_Gpio/_led_write helpers now live in the shared SDK module
apps/sdk/python/cc1101.py, so this app and sonify share ONE driver. This file
keeps only what's specific to subghz: the headless FakeSubGhz backend, and the
Hydra (G14-CSN) backend for the third-party combo cap.

===============================================================
Untested on device (needs one CC1101 cap and a real OOK remote)
===============================================================
In headless mode there is no SPI/GPIO, so every real-radio path is replaced by
FakeSubGhz. The raw OOK paths are untested on hardware -- see cc1101.py's header
for the known-unknowns (async-mode register profile, GPIO edge-timing jitter,
TX pin direction, antenna switch). Treat all radio I/O as a first draft to bring
up on real hardware.
"""
import os
import threading  # noqa: F401  (kept: the UI passes a threading.Event cancel)
import time

import cp0

# The M5 CC1101 driver, its Capture value, the ISM presets and the _Gpio/
# _led_write helpers live in the shared SDK module so the subghz app and sonify
# share one driver. Re-exported here for the UI's imports.
from cc1101 import (Capture, Cc1101Raw, ISM_PRESETS, RSSI_CEIL,  # noqa: F401
                    RSSI_FLOOR, _Gpio, _led_write, preset_code, preset_label)


# ================================================================ fake (headless)
# Sample data so every screen previews without hardware.
def _sample_burst():
    """A plausible OOK remote frame: a sync header, then 24 PT2262-style bits
    (short HIGH + long LOW = '0', long HIGH + short LOW = '1'), ~400/1200 us."""
    SH, LO = 380, 1180  # short / long pulse (us)
    bits = "100110100011110000101011"
    out = [SH, -(LO * 10)]  # a lead-in mark then the long preamble gap
    for b in bits:
        if b == "0":
            out += [SH, -LO]
        else:
            out += [LO, -SH]
    out += [SH, -(LO * 12)]  # trailing gap
    return out


class FakeSubGhz:
    """Headless/preview backend: no I/O. One band 'active', a sample captured
    waveform, and the saved list is seeded by the Store (see main.py)."""

    def __init__(self):
        self.ok = False
        self.error = None
        self._t0 = 0.0

    def open(self):
        self.ok = True
        self._t0 = time.time()

    def close(self):
        self.ok = False

    def scan(self, presets):
        # 433.92 MHz looks active (as if a remote button is held nearby); the
        # other bands sit near the noise floor with some random variation.
        now = time.time() - self._t0
        out = {}
        import math
        for code, khz in presets:
            if khz == 433920:
                out[khz] = -42 + int(3 * math.sin(now * 3))
            else:
                base = {315000: -98, 868350: -104, 915000: -101}.get(khz, -100)
                out[khz] = base + int(2 * math.sin(now * 2 + khz))
        return out

    def capture(self, freq_khz, timeout_s=4.0, cancel=None):
        # pretend to listen, then "hear" the sample remote (unless cancelled)
        end = time.time() + min(0.8, timeout_s)
        while time.time() < end:
            if cancel is not None and cancel.is_set():
                return None
            time.sleep(0.05)
        return Capture(freq_khz, _sample_burst(), "OOK")

    def transmit(self, freq_khz, durations):
        time.sleep(0.3)
        return True


# ================================================================ CC1101 Hydra (device)
# A third-party CC1101+nRF24 combo cap (sold as PINGEQUA "Hydra"). Unlike the M5
# Cap above, its CC1101 is not on the kernel's hardware CS1: chip-select is a
# bit-banged CSN on G14, GDO0 is G7, and the bus is /dev/spidev0.1 opened with
# SPI_NO_CS. The nRF24 half of the same cap uses that pattern on G22 (see
# apps/jacker/nrf.py and system/peripherals/{nrf24,cc1101}). This backend is a
# self-contained copy of system/peripherals/cc1101/cc1101.py's logic, trimmed to
# the SubGhz contract, so the app stays standalone (same convention as nrf24.py
# being an extract of jacker's nrf.py).
#
# Works on the Hydra: the frequency analyzer (scan), which reads per-band carrier
# RSSI from a status register and needs no GDO line.
#
# Not available on the Hydra: raw-OOK capture/replay. Those need bit-level edges
# on GDO0, and on the Hydra GDO0 is G7, which the kernel holds as "spi0 CS1"
# while spi0 is up (gpiod returns EBUSY; gpioinfo shows consumer="spi0 CS1").
# Freeing G7 needs a custom no-hardware-CS devicetree overlay + reboot (see
# system/peripherals/cc1101/README.md). Until then capture()/transmit() report the
# reason and no-op, so the app stays usable on its live analyzer screen.
class Cc1101Hydra:
    SPI_BUS, SPI_DEV = 0, 1            # /dev/spidev0.1
    SPI_HZ = 500_000
    PIN_CSN, PIN_PWR = 14, 26         # bit-banged CSN on G14, cap power on G26
    XOSC_MHZ = 26.0

    _CMD_SRES, _CMD_SCAL = 0x30, 0x33
    _CMD_SRX, _CMD_STX, _CMD_SIDLE, _CMD_SPWD = 0x34, 0x35, 0x36, 0x39
    _CMD_SFRX, _CMD_SFTX = 0x3A, 0x3B
    _WRITE_BURST, _READ_SINGLE, _READ_BURST = 0x40, 0x80, 0xC0
    _REG_FREQ2, _REG_FREQ1, _REG_FREQ0 = 0x0D, 0x0E, 0x0F
    _REG_PATABLE = 0x3E
    _REG_VERSION, _REG_RSSI, _REG_MARCSTATE, _REG_PKTSTATUS = 0x31, 0x34, 0x35, 0x38
    _MARC_IDLE, _MARC_RX = 0x01, 0x0D

    def __init__(self):
        self.ok = False
        self.error = None
        self._spi = None
        self._gpio = None
        self._muxed_g14 = False
        self._freq_khz = None

    # -- lifecycle -----------------------------------------------------------
    def open(self):
        import spidev  # device only
        self._saved_ext = _led_write("ext_5v_out", 1)
        self._saved_grove = _led_write("grove_5v_out", 1)
        self._muxed_g14 = self._pinctrl(self.PIN_CSN, ["op"])   # free G14 from the mini-UART
        self._gpio = _Gpio("/dev/gpiochip0")
        self._gpio.output(self.PIN_PWR, True)        # G26 cap enable high
        self._gpio.output(self.PIN_CSN, True)        # CSN idle high (deselected)
        time.sleep(0.05)
        self._spi = spidev.SpiDev()
        self._spi.open(self.SPI_BUS, self.SPI_DEV)
        self._spi.max_speed_hz = self.SPI_HZ
        self._spi.mode = 0
        self._spi.bits_per_word = 8
        try:
            self._spi.no_cs = True                   # kernel must not drive its CS (G7 = GDO0)
        except (AttributeError, OSError):
            pass
        self._reset()
        if self.error is None:
            self._configure()
        self.ok = self.error is None

    @staticmethod
    def _pinctrl(pin, func):
        import subprocess
        try:
            subprocess.run(["pinctrl", "set", str(pin)] + list(func), timeout=3,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            return True
        except Exception:  # noqa: BLE001
            return False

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
                # Leave the shared /dev/spidev0.1 with hardware-CS restored: this
                # backend set SPI_NO_CS, and spidev does NOT reset that bit on
                # close, so without this the next opener (Cc1101Raw, or meshtasticd
                # for LoRa) finds CS1 disabled and reads 0x00. Clear it ourselves.
                self._spi.no_cs = False
            except (AttributeError, OSError):
                pass
            try:
                self._spi.close()
            except Exception:  # noqa: BLE001
                pass
            self._spi = None
        if g is not None:
            try:
                g.set(self.PIN_PWR, False)
            except Exception:  # noqa: BLE001
                pass
            g.close()
            self._gpio = None
        if self._muxed_g14:
            self._pinctrl(self.PIN_CSN, ["a5"])       # restore G14 -> mini-UART
            self._muxed_g14 = False
        self.ok = False

    # -- SPI primitives (manual CSN wraps every transfer) --------------------
    def _xfer(self, data):
        self._gpio.set(self.PIN_CSN, False)
        out = self._spi.xfer2(list(data))
        self._gpio.set(self.PIN_CSN, True)
        return out

    def _strobe(self, cmd):
        return self._xfer([cmd & 0x3F])[0]

    def _write_reg(self, reg, value):
        self._xfer([reg & 0x3F, value & 0xFF])

    def _read_reg(self, reg):
        addr = (reg & 0x3F) | (self._READ_BURST if 0x30 <= reg <= 0x3D else self._READ_SINGLE)
        return self._xfer([addr, 0x00])[1]

    def _reset(self):
        self._strobe(self._CMD_SRES)
        time.sleep(0.02)
        ver = self._read_reg(self._REG_VERSION)
        if ver in (0x00, 0xFF):
            self.error = "CC1101 version=0x%02X (not the Hydra on G14-CSN)" % ver

    def _configure(self):
        # Minimal RX profile for an RSSI analyzer: wide-ish RX BW, no sync needed.
        # (The full packet/TX profile lives in system/peripherals/cc1101/cc1101.py.)
        self._strobe(self._CMD_SIDLE)
        regs = {
            0x00: 0x2E, 0x02: 0x2E,   # IOCFG2/0 -> 3-state (we never read a GDO line)
            0x0B: 0x06, 0x0C: 0x00,   # FSCTRL1/0
            0x10: 0x5B, 0x11: 0x83, 0x12: 0x03, 0x13: 0x22, 0x14: 0xF8,  # modem: wide RX BW
            0x18: 0x18,               # MCSM0 -> auto-cal IDLE->RX
            0x19: 0x16, 0x1B: 0x43, 0x1C: 0x40, 0x1D: 0x91,  # FOC + AGC
            0x23: 0xE9, 0x24: 0x2A, 0x25: 0x00, 0x26: 0x1F,  # FSCAL
            0x2C: 0x81, 0x2D: 0x35, 0x2E: 0x09,              # TEST
        }
        for reg, val in regs.items():
            self._write_reg(reg, val)
        self._strobe(self._CMD_SFRX)
        self._strobe(self._CMD_SFTX)

    def _wait_marc(self, want, timeout_s):
        end = time.perf_counter() + timeout_s
        while time.perf_counter() < end:
            if (self._read_reg(self._REG_MARCSTATE) & 0x1F) == want:
                return True
        return False

    def _set_frequency(self, freq_khz):
        if freq_khz == self._freq_khz:
            return
        self._strobe(self._CMD_SIDLE)
        self._wait_marc(self._MARC_IDLE, 0.05)
        frf = int(round((freq_khz / 1000.0) * 65536.0 / self.XOSC_MHZ))
        self._write_reg(self._REG_FREQ2, (frf >> 16) & 0xFF)
        self._write_reg(self._REG_FREQ1, (frf >> 8) & 0xFF)
        self._write_reg(self._REG_FREQ0, frf & 0xFF)
        self._strobe(self._CMD_SCAL)
        time.sleep(0.004)
        self._wait_marc(self._MARC_IDLE, 0.05)
        self._freq_khz = freq_khz

    # -- analyzer (works on the Hydra) -------------------------------------
    def scan(self, presets):
        """Tune each preset, enter RX, read the RSSI status register -> dBm.
        Status-polled; no GDO line, so this works on the Hydra as-is."""
        out = {}
        for _code, khz in presets:
            try:
                self._set_frequency(khz)
                self._strobe(self._CMD_SRX)
                self._wait_marc(self._MARC_RX, 0.02)
                time.sleep(0.004)
                raw = self._read_reg(self._REG_RSSI)
                out[khz] = (raw - 256) / 2.0 - 74 if raw >= 128 else raw / 2.0 - 74
                self._strobe(self._CMD_SIDLE)
            except Exception:  # noqa: BLE001
                out[khz] = RSSI_FLOOR
        return out

    # -- capture / replay: blocked on the Hydra (GDO0 is G7, kernel spi0 CS1) --
    def capture(self, freq_khz, timeout_s=4.0, cancel=None):
        self.error = ("raw-OOK capture needs GDO0, which on the Hydra is G7, held "
                      "by the kernel as spi0 CS1. Free it with a no-HW-CS DT overlay "
                      "+ reboot (see system/peripherals/cc1101/README.md).")
        return None

    def transmit(self, freq_khz, durations):
        self.error = ("raw-OOK replay needs GDO0 (G7), held by the kernel as spi0 "
                      "CS1 on the Hydra; free it per the cc1101 README first.")
        return False


# ================================================================ factory
def _backend_answers(cls):
    """Open a probe instance of a device backend, keep the result of its liveness
    check, and close it again (freeing pins/SPI). Returns True if the cap answered.
    This only probes: the UI expects an unopened radio and calls open() itself."""
    r = cls()
    try:
        r.open()
        return bool(getattr(r, "ok", False))
    except Exception:  # noqa: BLE001
        return False
    finally:
        try:
            r.close()
        except Exception:  # noqa: BLE001
            pass


def make_radio():
    """The one entry point the UI uses. Headless, always a FakeSubGhz so every
    screen previews without hardware. On the device, detect which sub-GHz cap is
    present and return a live but unopened backend:
      * Hydra  (CC1101 CSN bit-banged on G14)  -> Cc1101Hydra  (live RSSI analyzer)
      * M5 Cap (CC1101 on hardware CS1 / G7)    -> Cc1101Raw    (full raw OOK)
    falling back to FakeSubGhz if neither answers so the app still runs."""
    if cp0.HEADLESS or os.environ.get("CP0_FAKE_RADIO") == "1":
        return FakeSubGhz()
    # Probe the M5 Cap's HARDWARE-CS path (Cc1101Raw) FIRST: it is non-destructive
    # (uses the kernel's CS1/G7). Only if it doesn't answer do we try the Hydra's
    # bit-banged SPI_NO_CS path -- which, if probed first, latches SPI_NO_CS on the
    # shared spidev0.1 and makes the M5 cap read 0x00. (Cc1101Raw also clears that
    # bit defensively, and Cc1101Hydra.close() restores it, so either order is now
    # safe; Raw-first just avoids the churn on the common M5 cap.)
    for cls in (Cc1101Raw, Cc1101Hydra):
        if _backend_answers(cls):
            return cls()
    return FakeSubGhz()
