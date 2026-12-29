#!/usr/bin/env python3
"""chatradio: one Radio interface, three protocol modes, for the chat apps.

The chat UI (chatui) only ever talks to a `Radio`. Three modes implement it:

  * direct: a small frame over a LoRa (SX1262) or sub-GHz (CC1101) cap plugged
            straight into the CardputerZero. No setup, two bare Cardputers talk.
            Backends: Sx1262Radio / Cc1101Radio.
  * meshtastic: a companion client for a Meshtastic node (the Cardputer ADV
            reflashed as the official M5 "Mesh Kit") over USB-serial, or for
            meshtasticd on this Zero over TCP localhost:4403, via the official
            `meshtastic` pip library. MeshtasticRadio. resolve_mesh() picks the
            node: setup port, setting, meshtasticd, a serialdev-known board.
  * meshcore: a companion client for a MeshCore node over USB-serial, via the
            official `meshcore_py` (`pip install meshcore`). MeshCoreRadio.

All of them expose the same surface, so one chat/contacts/channels UI drives any
of them:

    r = make_radio(cfg)
    r.open()
    r.send_text("hi", channel=0)            # or dm_peer="<id>" on mesh modes
    for m in r.poll():                      # list[RxMsg]  (drained each UI tick)
        ...
    r.channels()  -> list[Channel] | None   # rooms / channel slots
    r.contacts()  -> list[Contact] | None   # node DB / heard nicknames
    r.close()

The mesh libraries are pub/sub (meshtastic) or asyncio (meshcore); both ride the
existing `_ThreadedRadio` worker thread and push RxMsg into the same RX queue, so
the UI stays fully synchronous.

Needs on-device verification. There is no SPI/GPIO/serial when headless and
cp0.HEADLESS is set, so every real path here is gated and untested; a headless
run always gets a Fake* backend.
  * direct (SX1262 / CC1101): a two-device LoRa-to-LoRa and CC1101-to-CC1101
    bench test of the command/register sequences, GPIO offsets, antenna
    switching, and that two units decode each other. Getting two M5 LoRa caps to
    interoperate is the payoff.
  * meshtastic / meshcore: reflash the Cardputer ADV to Meshtastic/MeshCore,
    move the Cap LoRa-1262 onto the ADV, and verify CardputerZero-to-ADV
    USB-serial enumeration and the exact `meshtastic` / `meshcore_py` call shapes
    used below. See apps/meshtastic/DEPLOY.md (and apps/meshcore/DEPLOY.md) for
    the reflash and pip steps and the TCP-daemon vs serial connection models.
Treat all radio I/O below as a first draft to debug against real hardware.
"""
import os
import queue
import threading
import time

import cp0

# ---------------------------------------------------------------- framing (direct)
# A small, backend-independent frame so the same bytes work over LoRa and CC1101
# and two direct-mode chat devices interoperate:
#     [chan header][nick marker][nick bytes...][utf-8 text...]
# chan header = 0xA0 | (channel & 0x0F): a Meshtastic-style channel, so two
#               devices only have to agree on a small number to hear each other.
# nick marker = 0x80 | len(nick)  (1..NICK_MAX).
# Missing/garbled headers degrade gracefully (unknown channel -> accepted;
# missing nick -> anonymous). Never crashes.
NICK_MAX = 10
TEXT_MAX = 120
CHAN_MIN, CHAN_MAX = 0, 7


def encode_frame(text, nick, channel=0):
    t = text.encode("utf-8", "replace")[:TEXT_MAX]
    n = (nick or "").encode("ascii", "ignore")[:NICK_MAX]
    head = bytes([0xA0 | (channel & 0x0F)])
    if n:
        return head + bytes([0x80 | len(n)]) + n + t
    return head + t


def decode_frame(data):
    """-> (channel, nick, text). channel None if no channel header (legacy)."""
    channel = None
    if data and 0xA0 <= data[0] <= 0xAF:
        channel = data[0] & 0x0F
        data = data[1:]
    if data:
        marker = data[0]
        nlen = marker & 0x7F
        if (marker & 0x80) and 0 < nlen <= NICK_MAX and len(data) > 1 + nlen:
            nick_bytes = data[1:1 + nlen]
            if all(0x20 <= b <= 0x7E for b in nick_bytes):
                nick = nick_bytes.decode("ascii", "replace")
                text = data[1 + nlen:].decode("utf-8", "replace")
                return channel, nick, text
    return channel, "", data.decode("utf-8", "replace")


# ---------------------------------------------------------------- band presets (direct)
LORA_BANDS = [("433", "433 MHz", 433000), ("868", "868 MHz", 868000), ("915", "915 MHz", 915000)]
CC1101_BANDS = [("315", "315 MHz", 315000), ("433", "433 MHz", 433920),
                ("868", "868 MHz", 868000), ("915", "915 MHz", 915000)]
BANDS = {"lora": LORA_BANDS, "subghz": CC1101_BANDS}
BACKEND_LABEL = {"lora": "lora", "subghz": "subghz"}
DEFAULT_POWER = {"lora": 14, "subghz": 10}
MODES = ["direct", "meshtastic", "meshcore"]


def band_label(backend, freq_khz):
    for _code, lab, khz in BANDS.get(backend, []):
        if khz == freq_khz:
            return lab
    return "%.3f MHz" % (freq_khz / 1000.0)


# ---------------------------------------------------------------- value types
class RxMsg:
    """A received message, backend-independent, as handed to the UI by poll()."""
    __slots__ = ("text", "nick", "rssi", "snr", "channel", "is_dm", "peer")

    def __init__(self, text, nick="", rssi=None, snr=None, channel=None, is_dm=False, peer=None):
        self.text, self.nick, self.rssi, self.snr = text, nick, rssi, snr
        self.channel, self.is_dm, self.peer = channel, is_dm, peer


class Contact:
    """A peer in the node DB (mesh) or a heard nickname (direct)."""
    __slots__ = ("name", "peer", "last_heard", "rssi", "snr")

    def __init__(self, name, peer=None, last_heard=None, rssi=None, snr=None):
        self.name, self.peer, self.last_heard = name, peer, last_heard
        self.rssi, self.snr = rssi, snr


class Channel:
    __slots__ = ("index", "name")

    def __init__(self, index, name):
        self.index, self.name = index, name


# ================================================================ base
class Radio:
    has_contacts = False
    has_channels = True
    supports_dm = False
    mode = "direct"

    def __init__(self, backend="mesh", freq_khz=0, power_dbm=0):
        self.backend = backend
        self.freq_khz = freq_khz
        self.power_dbm = power_dbm
        self.ok = False
        self.error = None
        self.last_rssi = None
        self.last_snr = None
        self.last_rx_at = None

    @property
    def label(self):
        return "%s %.1f" % (BACKEND_LABEL.get(self.backend, self.backend), self.freq_khz / 1000.0)

    def open(self):
        self.ok = True

    def close(self):
        pass

    def send_text(self, text, channel=0, dm_peer=None):
        return False

    def poll(self):
        """-> list[RxMsg]."""
        return []

    def contacts(self):
        return None

    def channels(self):
        return None


def _direct_channels():
    return [Channel(i, "channel %d" % i) for i in range(CHAN_MIN, CHAN_MAX + 1)]


# ================================================================ fakes (headless)
class FakeRadio(Radio):
    """Headless direct-mode backend: injects a couple of incoming messages and
    tracks heard nicknames so chat, contacts and channels all render."""
    has_contacts = True
    has_channels = True
    mode = "direct"

    def __init__(self, backend, freq_khz, power_dbm, channel=0, nick="me"):
        super().__init__(backend, freq_khz, power_dbm)
        self.channel = channel
        self.nick = nick
        self._t0 = None
        self._heard = {}
        self._queued = [
            (0.8, RxMsg("hey, got you loud and clear", "iso", -74, 9, channel)),
            (2.0, RxMsg("rssi looks solid from the bench", "nova", -91, 4, channel)),
        ]

    def open(self):
        self._t0 = time.time()
        self.ok = True

    def poll(self):
        if self._t0 is None:
            return []
        now = time.time() - self._t0
        out = []
        while self._queued and self._queued[0][0] <= now:
            _, m = self._queued.pop(0)
            if m.nick:
                self._heard[m.nick] = (time.time(), m.rssi, m.snr)
            self.last_rssi, self.last_snr, self.last_rx_at = m.rssi, m.snr, time.time()
            out.append(m)
        return out

    def send_text(self, text, channel=0, dm_peer=None):
        return True

    def contacts(self):
        items = sorted(self._heard.items(), key=lambda kv: -kv[1][0])
        return [Contact(n, n, t, r, s) for n, (t, r, s) in items]

    def channels(self):
        return _direct_channels()


class FakeMeshRadio(Radio):
    """Headless meshtastic/meshcore backend: sample contacts, channels/rooms and
    incoming channel + DM messages so every mesh screen previews fully."""
    has_contacts = True
    has_channels = True
    supports_dm = True

    def __init__(self, mode, channel=0):
        super().__init__("mesh", 0, 0)
        self.mode = mode
        self.channel = channel
        self._t0 = None
        if mode == "meshtastic":
            self._chans = [Channel(0, "#LongFast"), Channel(1, "#private")]
            nodes = [("Nomad-7a", "!a1b2c3", -72, 8), ("BaseCamp", "!d4e5f6", -95, 3),
                     ("Relay-N", "!090807", -108, -2)]
        else:
            self._chans = [Channel(0, "#public"), Channel(1, "#field-ops")]
            nodes = [("iso-core", "1f9c3a", -70, None), ("nova", "4a2b10", -99, None),
                     ("beacon", "7d1055", -114, None)]
        now = time.time()
        self._contacts = [Contact(n, p, now - i * 40, r, s) for i, (n, p, r, s) in enumerate(nodes)]
        first, second = nodes[0], nodes[1]
        self._queued = [
            (0.8, RxMsg("anyone on tonight?", first[0], first[2], first[3], 0, False, first[1])),
            (1.8, RxMsg("copy, good signal here", second[0], second[2], second[3], 0, False, second[1])),
            (2.8, RxMsg("pinging you directly", first[0], first[2], first[3], None, True, first[1])),
        ]

    def open(self):
        self._t0 = time.time()
        self.ok = True

    def poll(self):
        if self._t0 is None:
            return []
        now = time.time() - self._t0
        out = []
        while self._queued and self._queued[0][0] <= now:
            _, m = self._queued.pop(0)
            self.last_rssi, self.last_snr, self.last_rx_at = m.rssi, m.snr, time.time()
            out.append(m)
        return out

    def send_text(self, text, channel=0, dm_peer=None):
        return True

    def contacts(self):
        return list(self._contacts)

    def channels(self):
        return list(self._chans)

    @property
    def label(self):
        return self.mode


# ================================================================ threaded base
class _ThreadedRadio(Radio):
    """Worker-thread plumbing shared by every real backend. The worker owns the
    hardware/library and feeds an RX queue the UI drains each tick; TX requests
    go through a second queue so the UI never blocks on the slow A53."""
    RX_POLL_MS = 120

    def __init__(self, backend, freq_khz, power_dbm):
        super().__init__(backend, freq_khz, power_dbm)
        self._rxq = queue.Queue()
        self._txq = queue.Queue()
        self._stop = threading.Event()
        self._thread = None

    def open(self):
        self._thread = threading.Thread(target=self._run, name="chat-radio", daemon=True)
        self._thread.start()

    def poll(self):
        out = []
        try:
            while True:
                out.append(self._rxq.get_nowait())
        except queue.Empty:
            pass
        return out

    def close(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    # default worker: hardware (direct) radios. Mesh radios override _run.
    def _run(self):
        try:
            self._hw_open()
            self._hw_start_rx()
            self.ok = True
        except Exception as e:  # noqa: BLE001
            self.error = "%s: %s" % (type(e).__name__, e)
            self._safe_close()
            return
        try:
            while not self._stop.is_set():
                sent_any = False
                try:
                    while True:
                        payload = self._txq.get_nowait()
                        self._hw_transmit(payload)
                        sent_any = True
                except queue.Empty:
                    pass
                if sent_any:
                    self._hw_start_rx()
                pkt = self._hw_receive(self.RX_POLL_MS)
                if pkt is not None:
                    data, rssi, snr = pkt
                    msg = self._to_rxmsg(data, rssi, snr)
                    if msg is not None:
                        self.last_rssi, self.last_snr, self.last_rx_at = rssi, snr, time.time()
                        self._rxq.put(msg)
        except Exception as e:  # noqa: BLE001
            self.error = "%s: %s" % (type(e).__name__, e)
        finally:
            self._safe_close()

    def _safe_close(self):
        try:
            self._hw_close()
        except Exception:  # noqa: BLE001
            pass

    def _to_rxmsg(self, data, rssi, snr):
        text = bytes(data).decode("utf-8", "replace")
        return RxMsg(text, rssi=rssi, snr=snr, channel=0) if text else None

    # hooks (device only)
    def _hw_open(self):
        raise NotImplementedError

    def _hw_start_rx(self):
        raise NotImplementedError

    def _hw_transmit(self, payload):
        raise NotImplementedError

    def _hw_receive(self, timeout_ms):
        raise NotImplementedError

    def _hw_close(self):
        pass


class _DirectRadio(_ThreadedRadio):
    """Direct-mode shared behaviour: our frame, heard-nickname contacts, 0..7
    channels. Sx1262Radio and Cc1101Radio add the hardware hooks."""
    has_contacts = True
    has_channels = True
    mode = "direct"

    def __init__(self, backend, freq_khz, power_dbm, nick="me", channel=0):
        super().__init__(backend, freq_khz, power_dbm)
        self.nick = nick
        self.channel = channel
        self._heard = {}
        self._heard_lock = threading.Lock()

    def send_text(self, text, channel=0, dm_peer=None):
        if self._stop.is_set():
            return False
        self._txq.put(encode_frame(text, self.nick, channel))
        return True

    def _to_rxmsg(self, data, rssi, snr):
        ch, nick, text = decode_frame(bytes(data))
        if not text:
            return None
        if nick:
            with self._heard_lock:
                self._heard[nick] = (time.time(), rssi, snr)
        return RxMsg(text, nick=nick, rssi=rssi, snr=snr, channel=(ch if ch is not None else 0))

    def contacts(self):
        with self._heard_lock:
            items = list(self._heard.items())
        items.sort(key=lambda kv: -kv[1][0])
        return [Contact(n, n, t, r, s) for n, (t, r, s) in items]

    def channels(self):
        return _direct_channels()


# ---------------------------------------------------------------- GPIO helper
# Minimal libgpiod shim covering both the v1 and v2 Python APIs. Device only.
# Needs on-device verification: the exact gpiod version and line offsets.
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

    def _request_v2(self, offset, output, value=False, edge=False):
        gpiod = self._gpiod
        s = gpiod.LineSettings()
        if output:
            s.direction = gpiod.line.Direction.OUTPUT
            s.output_value = gpiod.line.Value.ACTIVE if value else gpiod.line.Value.INACTIVE
        else:
            s.direction = gpiod.line.Direction.INPUT
            if edge:
                s.edge_detection = gpiod.line.Edge.RISING
        req = gpiod.request_lines(self._chip_path, consumer="chat", config={offset: s})
        self._requests[offset] = req
        return req

    def _request_v1(self, offset, output, value=False):
        line = self._chip.get_line(offset)
        if output:
            line.request(consumer="chat", type=self._gpiod.LINE_REQ_DIR_OUT,
                         default_vals=[1 if value else 0])
        else:
            line.request(consumer="chat", type=self._gpiod.LINE_REQ_DIR_IN)
        self._requests[offset] = line
        return line

    def output(self, offset, value):
        if offset in self._requests:
            self.set(offset, value)
            return
        (self._request_v2 if self._v2 else self._request_v1)(offset, True, value)

    def input(self, offset, edge=False):
        if offset in self._requests:
            return
        if self._v2:
            self._request_v2(offset, False, edge=edge)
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

    def close(self):
        for req in self._requests.values():
            try:
                req.release()
            except Exception:  # noqa: BLE001
                pass
        self._requests.clear()
        if self._chip is not None:
            try:
                self._chip.close()
            except Exception:  # noqa: BLE001
                pass


def _led_write(name, value):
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


# ================================================================ SX1262 (LoRa)
# Ported from Cap-LoRa-1262 (RadioLib SX1262). Device only.
class Sx1262Radio(_DirectRadio):
    SPI_BUS, SPI_DEV = 0, 1
    SPI_HZ = 1_000_000
    PIN_RST, PIN_DIO1, PIN_BUSY = 26, 23, 22
    PI4IO_ADDR = 0x43
    SF, BW_KHZ, CR = 12, 125, 5
    PREAMBLE = 20
    SYNC_HI, SYNC_LO = 0x34, 0x44     # 0x3444 public network
    TCXO_V = 3.0

    _SET_STANDBY = 0x80
    _SET_PACKET_TYPE = 0x8A
    _SET_RF_FREQ = 0x86
    _SET_PA_CONFIG = 0x95
    _SET_TX_PARAMS = 0x8E
    _SET_MOD_PARAMS = 0x8B
    _SET_PKT_PARAMS = 0x8C
    _SET_BUF_BASE = 0x8F
    _SET_DIO_IRQ = 0x08
    _SET_DIO2_RF = 0x9D
    _SET_DIO3_TCXO = 0x97
    _SET_REGULATOR = 0x96
    _CALIBRATE = 0x89
    _WRITE_REG = 0x0D
    _WRITE_BUF = 0x0E
    _READ_BUF = 0x1E
    _SET_RX = 0x82
    _SET_TX = 0x83
    _GET_IRQ = 0x12
    _CLR_IRQ = 0x02
    _GET_RXBUF_STATUS = 0x13
    _GET_PKT_STATUS = 0x14
    _IRQ_TX_DONE = 0x0001
    _IRQ_RX_DONE = 0x0002
    _IRQ_CRC_ERR = 0x0040
    _IRQ_TIMEOUT = 0x0200

    @property
    def label(self):
        return "lora %.1f" % (self.freq_khz / 1000.0)

    def _hw_open(self):
        import spidev
        self._saved_ext = _led_write("ext_5v_out", 1)
        self._saved_grove = _led_write("grove_5v_out", 1)
        time.sleep(0.15)
        self._enable_antenna()
        self._gpio = _Gpio("/dev/gpiochip0")
        self._gpio.output(self.PIN_RST, True)
        self._gpio.input(self.PIN_BUSY)
        self._gpio.input(self.PIN_DIO1)
        self._spi = spidev.SpiDev()
        self._spi.open(self.SPI_BUS, self.SPI_DEV)
        self._spi.max_speed_hz = self.SPI_HZ
        self._spi.mode = 0
        self._spi.bits_per_word = 8
        self._reset()
        self._configure()

    def _enable_antenna(self):
        try:
            from smbus2 import SMBus
        except Exception:  # noqa: BLE001
            self._bus = None
            return
        try:
            self._bus = SMBus(1)
            if not self._bus.read_byte_data(self.PI4IO_ADDR, 0x01):
                return
            for reg, bit, on in ((0x05, 0x01, True), (0x03, 0x01, True), (0x07, 0x01, False)):
                cur = self._bus.read_byte_data(self.PI4IO_ADDR, reg)
                new = (cur | bit) if on else (cur & ~bit)
                if new != cur:
                    self._bus.write_byte_data(self.PI4IO_ADDR, reg, new & 0xFF)
        except Exception:  # noqa: BLE001
            pass

    def _wait_busy(self, timeout=0.1):
        end = time.time() + timeout
        while time.time() < end:
            if self._gpio.get(self.PIN_BUSY) == 0:
                return
            time.sleep(0.0005)

    def _cmd(self, opcode, data=b""):
        self._wait_busy()
        self._spi.xfer2([opcode] + list(data))

    def _cmd_read(self, opcode, nread, skip=1):
        self._wait_busy()
        rx = self._spi.xfer2([opcode] + [0x00] * (skip + nread))
        return rx[1 + skip:]

    def _write_reg(self, addr, values):
        self._cmd(self._WRITE_REG, bytes([(addr >> 8) & 0xFF, addr & 0xFF]) + bytes(values))

    def _reset(self):
        self._gpio.output(self.PIN_RST, False)
        time.sleep(0.002)
        self._gpio.set(self.PIN_RST, True)
        time.sleep(0.01)
        self._wait_busy()

    def _configure(self):
        self._cmd(self._SET_STANDBY, b"\x00")
        volt = {1.6: 0x00, 1.7: 0x01, 1.8: 0x02, 2.2: 0x03, 2.4: 0x04,
                2.7: 0x05, 3.0: 0x06, 3.3: 0x07}.get(self.TCXO_V, 0x06)
        self._cmd(self._SET_DIO3_TCXO, bytes([volt, 0x00, 0x01, 0x40]))
        self._cmd(self._SET_REGULATOR, b"\x01")
        self._cmd(self._CALIBRATE, b"\x7F")
        time.sleep(0.005)
        self._wait_busy()
        self._cmd(self._SET_STANDBY, b"\x00")
        self._cmd(self._SET_PACKET_TYPE, b"\x01")
        self._cmd(self._SET_DIO2_RF, b"\x01")
        self._set_frequency(self.freq_khz)
        self._cmd(self._SET_PA_CONFIG, bytes([0x04, 0x07, 0x00, 0x01]))
        pwr = max(-9, min(22, int(self.power_dbm)))
        self._cmd(self._SET_TX_PARAMS, bytes([pwr & 0xFF, 0x04]))
        self._write_reg(0x08E7, [0x38])          # OCP = 140mA
        bw = {125: 0x04, 250: 0x05, 500: 0x06, 62: 0x03}.get(self.BW_KHZ, 0x04)
        cr = {5: 0x01, 6: 0x02, 7: 0x03, 8: 0x04}.get(self.CR, 0x01)
        ldro = 0x01 if self.SF >= 11 and self.BW_KHZ <= 125 else 0x00
        self._cmd(self._SET_MOD_PARAMS, bytes([self.SF & 0xFF, bw, cr, ldro]))
        self._cmd(self._SET_BUF_BASE, b"\x00\x00")
        self._set_packet_params(0xFF)
        self._write_reg(0x0740, [self.SYNC_HI, self.SYNC_LO])
        mask = self._IRQ_TX_DONE | self._IRQ_RX_DONE | self._IRQ_TIMEOUT | self._IRQ_CRC_ERR
        self._cmd(self._SET_DIO_IRQ, bytes([(mask >> 8) & 0xFF, mask & 0xFF,
                                            (mask >> 8) & 0xFF, mask & 0xFF, 0, 0, 0, 0]))

    def _set_frequency(self, freq_khz):
        frf = int((freq_khz * 1000) * (1 << 25) / 32_000_000)
        self._cmd(self._SET_RF_FREQ, bytes([(frf >> 24) & 0xFF, (frf >> 16) & 0xFF,
                                            (frf >> 8) & 0xFF, frf & 0xFF]))

    def _set_packet_params(self, payload_len):
        self._cmd(self._SET_PKT_PARAMS, bytes([
            (self.PREAMBLE >> 8) & 0xFF, self.PREAMBLE & 0xFF,
            0x00, payload_len & 0xFF, 0x01, 0x00]))

    def _clear_irq(self):
        self._cmd(self._CLR_IRQ, b"\xFF\xFF")

    def _irq_status(self):
        b = self._cmd_read(self._GET_IRQ, 2)
        return (b[0] << 8) | b[1]

    def _hw_start_rx(self):
        self._clear_irq()
        self._cmd(self._SET_RX, b"\xFF\xFF\xFF")

    def _hw_transmit(self, payload):
        payload = payload[:255]
        self._cmd(self._SET_STANDBY, b"\x00")
        self._set_packet_params(len(payload))
        self._cmd(self._WRITE_BUF, bytes([0x00]) + payload)
        self._clear_irq()
        self._cmd(self._SET_TX, b"\x00\x00\x00")
        end = time.time() + 8.0
        while time.time() < end:
            if self._gpio.get(self.PIN_DIO1):
                irq = self._irq_status()
                self._clear_irq()
                if irq & (self._IRQ_TX_DONE | self._IRQ_TIMEOUT):
                    break
            time.sleep(0.005)

    def _hw_receive(self, timeout_ms):
        end = time.time() + timeout_ms / 1000.0
        while time.time() < end:
            if self._gpio.get(self.PIN_DIO1):
                irq = self._irq_status()
                self._clear_irq()
                if irq & self._IRQ_CRC_ERR:
                    self._hw_start_rx()
                    return None
                if irq & self._IRQ_RX_DONE:
                    st = self._cmd_read(self._GET_RXBUF_STATUS, 2)
                    length, start = st[0], st[1]
                    data = self._read_buffer(start, length)
                    rssi, snr = self._packet_status()
                    return (data, rssi, snr)
            time.sleep(0.005)
        return None

    def _read_buffer(self, offset, length):
        self._wait_busy()
        rx = self._spi.xfer2([self._READ_BUF, offset & 0xFF, 0x00] + [0x00] * length)
        return bytes(rx[3:3 + length])

    def _packet_status(self):
        st = self._cmd_read(self._GET_PKT_STATUS, 3)
        rssi = -st[0] // 2
        snr = st[1] - 256 if st[1] > 127 else st[1]
        return rssi, snr // 4

    def _hw_close(self):
        try:
            self._cmd(self._SET_STANDBY, b"\x00")
        except Exception:  # noqa: BLE001
            pass
        obj = getattr(self, "_spi", None)
        if obj is not None:
            try:
                obj.close()
            except Exception:  # noqa: BLE001
                pass
        g = getattr(self, "_gpio", None)
        if g is not None:
            g.close()
        bus = getattr(self, "_bus", None)
        if bus is not None:
            try:
                bus.close()
            except Exception:  # noqa: BLE001
                pass
        _led_write("ext_5v_out", 1 if (getattr(self, "_saved_ext", "0") or "0").strip() not in ("", "0") else 0)
        _led_write("grove_5v_out", 1 if (getattr(self, "_saved_grove", "0") or "0").strip() not in ("", "0") else 0)


# ================================================================ CC1101 (sub-GHz)
# Ported from Cap-CC1101-SubG-Chat. 2-FSK, variable-length, CRC, sync 0x12AD.
class Cc1101Radio(_DirectRadio):
    SPI_BUS, SPI_DEV = 0, 1
    SPI_HZ = 500_000
    PIN_GDO0, PIN_RF_SW0, PIN_PWR = 15, 14, 26
    XOSC_MHZ = 26.0
    BITRATE_KBPS = 2.4
    DEV_KHZ = 25.4
    RXBW_KHZ = 58.0
    SYNC1, SYNC0 = 0x12, 0xAD

    _CMD_SRES = 0x30
    _CMD_SRX = 0x34
    _CMD_STX = 0x35
    _CMD_SIDLE = 0x36
    _CMD_SPWD = 0x39
    _CMD_SFRX = 0x3A
    _CMD_SFTX = 0x3B
    _READ = 0x80
    _BURST = 0x40
    _REG_FREQ2, _REG_FREQ1, _REG_FREQ0 = 0x0D, 0x0E, 0x0F
    _REG_PATABLE, _REG_FIFO = 0x3E, 0x3F
    _REG_RXBYTES, _REG_VERSION = 0x3B, 0x31
    _REG_IOCFG2, _REG_IOCFG0 = 0x00, 0x02

    @property
    def label(self):
        return "subghz %.1f" % (self.freq_khz / 1000.0)

    def _hw_open(self):
        import spidev
        self._saved_ext = _led_write("ext_5v_out", 1)
        self._pinmux()
        self._gpio = _Gpio("/dev/gpiochip0")
        self._gpio.output(self.PIN_PWR, True)
        self._gpio.output(self.PIN_RF_SW0, False)
        self._gpio.input(self.PIN_GDO0)
        time.sleep(0.1)
        self._spi = spidev.SpiDev()
        self._spi.open(self.SPI_BUS, self.SPI_DEV)
        self._spi.max_speed_hz = self.SPI_HZ
        self._spi.mode = 0
        self._spi.bits_per_word = 8
        self._reset()
        self._configure()

    def _pinmux(self):
        import subprocess
        for args in (["14", "a5"], ["15", "a5"], ["26", "op", "dh"]):
            try:
                subprocess.run(["pinctrl", "set"] + args, timeout=2,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:  # noqa: BLE001
                pass

    def _strobe(self, cmd):
        return self._spi.xfer2([cmd])[0]

    def _write_reg(self, reg, value):
        self._spi.xfer2([reg & 0x3F, value & 0xFF])

    def _read_reg(self, reg):
        addr = reg | self._READ
        if 0x30 <= reg <= 0x3D:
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

    def _configure(self):
        self._strobe(self._CMD_SIDLE)
        regs = {
            0x02: 0x2E, 0x00: 0x2E, 0x03: 0x07, 0x04: self.SYNC1, 0x05: self.SYNC0,
            0x06: 0xFF, 0x07: 0x04, 0x08: 0x05, 0x09: 0x00, 0x0A: 0x00,
            0x0B: 0x0F, 0x0C: 0x00, 0x13: 0x02, 0x14: 0xF8, 0x16: 0x07, 0x17: 0x0C,
            0x18: 0x14, 0x19: 0x76, 0x1A: 0x6C, 0x1B: 0x03, 0x1C: 0x40, 0x1D: 0x91,
            0x21: 0x56, 0x22: 0x10, 0x23: 0xA9, 0x24: 0x0A, 0x25: 0x20, 0x26: 0x0D,
            0x29: 0x59, 0x2C: 0x88, 0x2D: 0x31, 0x2E: 0x0B,
        }
        for reg, val in regs.items():
            self._write_reg(reg, val)
        self._set_bitrate(self.BITRATE_KBPS)
        self._set_rxbw(self.RXBW_KHZ)
        self._set_deviation(self.DEV_KHZ)
        self._set_modem_2fsk()
        self._set_frequency(self.freq_khz / 1000.0)
        self._write_reg(self._REG_PATABLE, self._pa_value(self.freq_khz / 1000.0, self.power_dbm))
        self._strobe(self._CMD_SFRX)
        self._strobe(self._CMD_SFTX)
        self._select_antenna()

    def _set_modem_2fsk(self):
        cur = self._read_reg(0x12)
        self._write_reg(0x12, (cur & ~0x73) | 0x02)

    def _set_frequency(self, freq_mhz):
        self._strobe(self._CMD_SIDLE)
        frf = int((freq_mhz * 65536.0) / self.XOSC_MHZ)
        self._write_reg(self._REG_FREQ2, (frf >> 16) & 0xFF)
        self._write_reg(self._REG_FREQ1, (frf >> 8) & 0xFF)
        self._write_reg(self._REG_FREQ0, frf & 0xFF)

    def _set_bitrate(self, br_kbps):
        e, m = self._exp_mant(br_kbps * 1000.0, 256, 28, 14)
        cur = self._read_reg(0x10)
        self._write_reg(0x10, (cur & 0xF0) | (e & 0x0F))
        self._write_reg(0x11, m)

    def _set_rxbw(self, bw_khz):
        for e in range(3, -1, -1):
            for m in range(3, -1, -1):
                point = (self.XOSC_MHZ * 1e6) / (8.0 * (m + 4) * (1 << e))
                if abs(bw_khz * 1000.0 - point) <= 1000.0:
                    cur = self._read_reg(0x10)
                    self._write_reg(0x10, (cur & 0x0F) | ((e << 6) | (m << 4)))
                    return

    def _set_deviation(self, dev_khz):
        e, m = self._exp_mant(dev_khz * 1000.0, 8, 17, 7)
        self._write_reg(0x15, ((e & 0x07) << 4) | (m & 0x07))

    def _exp_mant(self, target, mant_offset, div_exp, exp_max):
        origin = (mant_offset * self.XOSC_MHZ * 1e6) / float(1 << div_exp)
        for e in range(exp_max, -1, -1):
            start = (1 << e) * origin
            if target >= start:
                step = start / float(mant_offset)
                return e, int((target - start) / step) & 0xFF
        return 0, 0

    def _pa_value(self, freq_mhz, power_dbm):
        table = [
            [0x12, 0x12, 0x03, 0x03], [0x0D, 0x0E, 0x0F, 0x0E], [0x1C, 0x1D, 0x1E, 0x1E],
            [0x34, 0x34, 0x27, 0x27], [0x51, 0x60, 0x50, 0x8E], [0x85, 0x84, 0x81, 0xCD],
            [0xCB, 0xC8, 0xCB, 0xC7], [0xC2, 0xC0, 0xC2, 0xC0],
        ]
        powers = [-30, -20, -15, -10, 0, 5, 7, 10]
        idx = powers.index(power_dbm) if power_dbm in powers else 7
        band = 0 if freq_mhz < 374 else (1 if freq_mhz < 650.5 else (2 if freq_mhz < 891.5 else 3))
        return table[idx][band]

    def _select_antenna(self):
        freq = self.freq_khz / 1000.0
        if freq < 374:
            sw0, iocfg2 = False, 0x6F
        elif freq < 650.5:
            sw0, iocfg2 = True, 0x2F
        else:
            sw0, iocfg2 = True, 0x6F
        self._gpio.set(self.PIN_RF_SW0, sw0)
        self._write_reg(self._REG_IOCFG2, iocfg2)

    def _hw_start_rx(self):
        self._strobe(self._CMD_SIDLE)
        self._strobe(self._CMD_SFRX)
        self._write_reg(self._REG_IOCFG0, 0x01)
        self._select_antenna()
        self._strobe(self._CMD_SRX)
        time.sleep(0.002)

    def _hw_transmit(self, payload):
        payload = payload[:61]
        self._strobe(self._CMD_SIDLE)
        self._strobe(self._CMD_SFTX)
        self._select_antenna()
        self._write_reg(self._REG_FIFO, len(payload))
        if payload:
            self._write_burst(self._REG_FIFO, payload)
        self._strobe(self._CMD_STX)
        ms = 150 + int(((len(payload) + 24) * 8) / self.BITRATE_KBPS)
        time.sleep(ms / 1000.0)
        self._strobe(self._CMD_SIDLE)
        self._strobe(self._CMD_SFTX)

    def _hw_receive(self, timeout_ms):
        end = time.time() + timeout_ms / 1000.0
        while time.time() < end:
            rxbytes = self._read_reg(self._REG_RXBYTES)
            if rxbytes & 0x80:
                self._hw_start_rx()
                return None
            if (rxbytes & 0x7F) > 0:
                length = self._read_reg(self._REG_FIFO)
                if length == 0 or length > 61:
                    self._strobe(self._CMD_SFRX)
                    self._hw_start_rx()
                    return None
                t2 = time.time() + 1.0
                while (self._read_reg(self._REG_RXBYTES) & 0x7F) < length + 2 and time.time() < t2:
                    time.sleep(0.005)
                data = bytes(self._read_reg(self._REG_FIFO) for _ in range(length))
                raw_rssi = self._read_reg(self._REG_FIFO)
                lqi_crc = self._read_reg(self._REG_FIFO)
                rssi = (raw_rssi - 256) / 2 - 74 if raw_rssi >= 128 else raw_rssi / 2 - 74
                if not (lqi_crc & 0x80):
                    return None
                return (data, int(rssi), None)
            time.sleep(0.005)
        return None

    def _hw_close(self):
        try:
            self._strobe(self._CMD_SIDLE)
            self._strobe(self._CMD_SPWD)
        except Exception:  # noqa: BLE001
            pass
        obj = getattr(self, "_spi", None)
        if obj is not None:
            try:
                obj.close()
            except Exception:  # noqa: BLE001
                pass
        g = getattr(self, "_gpio", None)
        if g is not None:
            try:
                g.set(self.PIN_RF_SW0, False)
            except Exception:  # noqa: BLE001
                pass
            g.close()


# ================================================================ IR (built-in)
# Direct device-to-device chat over the built-in IR transceiver: optical,
# line-of-sight, a few metres. Reuses the direct-mode frame/contacts/channels;
# only the wire is different. TX = /dev/lirc0 (GPIO12), RX = /dev/lirc1 (GPIO13),
# driven by `ir-ctl` (v4l-utils), the same tool the `ir` app uses.
#
# Byte<->pulse codec (pulse-distance, NEC-ish, 38 kHz carrier): a long AGC
# header, then each bit = a ~560us mark + a space (short=0, long=1), LSB-first
# per byte; a 2-byte 0x7E7E preamble + 1-byte length frames the payload so the
# receiver can find a frame in the raw pulse stream.
# Needs on-device verification: ir-ctl send/receive file formats, the exact
# timings a second CardputerZero decodes cleanly, and lirc node numbering.
_IR_CARRIER = 38000
_IR_HDR_MARK, _IR_HDR_SPACE = 9000, 4500
_IR_MARK = 560
_IR_ZERO, _IR_ONE = 560, 1690          # space length encodes the bit
_IR_GAP = 20000                        # inter-frame gap (space) the RX splits on
_IR_PREAMBLE = b"\x7e\x7e"


def _ir_bytes_to_pulses(data):
    """Encode bytes -> a list of ir-ctl pulse/space durations (us)."""
    payload = _IR_PREAMBLE + bytes([len(data) & 0xFF]) + bytes(data)
    out = [_IR_HDR_MARK, _IR_HDR_SPACE]
    for byte in payload:
        for i in range(8):                      # LSB-first
            out.append(_IR_MARK)
            out.append(_IR_ONE if (byte >> i) & 1 else _IR_ZERO)
    out.append(_IR_MARK)
    out.append(_IR_GAP)
    return out


def _ir_pulses_to_bytes(durs):
    """Decode a pulse/space duration list (one frame) back to the payload bytes,
    or None. Tolerant: classifies each space as 0/1 by a midpoint threshold."""
    # drop the AGC header (first mark+space) if present
    i = 0
    if len(durs) >= 2 and durs[0] > 3000:
        i = 2
    bits = []
    thresh = (_IR_ZERO + _IR_ONE) / 2
    while i + 1 < len(durs):
        space = durs[i + 1]
        if space > _IR_GAP / 2:                 # trailing gap -> end of frame
            break
        bits.append(1 if space > thresh else 0)
        i += 2
    out = bytearray()
    for b in range(0, len(bits) - 7, 8):
        val = 0
        for k in range(8):
            val |= bits[b + k] << k
        out.append(val)
    if len(out) < 3 or bytes(out[:2]) != _IR_PREAMBLE:
        return None
    n = out[2]
    body = out[3:3 + n]
    return bytes(body) if len(body) == n else None


class IrRadio(_DirectRadio):
    """Built-in IR transceiver backend. No band/power; a channel still rides in
    the frame so 0..7 behave like the other direct backends."""
    TX_NODE = "/dev/lirc0"
    RX_NODE = "/dev/lirc1"
    RX_POLL_MS = 150

    def label(self):
        return "ir"

    def _hw_open(self):
        import shutil
        if not shutil.which("ir-ctl"):
            raise RuntimeError("ir-ctl not installed")
        if not (os.path.exists(self.TX_NODE) and os.path.exists(self.RX_NODE)):
            raise RuntimeError("no /dev/lirc TX+RX nodes")
        self._rx_proc = None

    def _hw_start_rx(self):
        # a long-running `ir-ctl -r` whose stdout we read frame-by-frame
        import subprocess
        if getattr(self, "_rx_proc", None) is not None:
            return
        self._rx_proc = subprocess.Popen(
            ["ir-ctl", "-r", "-d", self.RX_NODE, "--mode2"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self._rx_buf = []

    def _hw_transmit(self, payload):
        import subprocess, tempfile
        durs = _ir_bytes_to_pulses(payload)
        lines = ["carrier %d" % _IR_CARRIER]
        for j, d in enumerate(durs):
            lines.append(("pulse %d" if j % 2 == 0 else "space %d") % d)
        with tempfile.NamedTemporaryFile("w", suffix=".ir", delete=False) as f:
            f.write("\n".join(lines) + "\n")
            path = f.name
        try:
            subprocess.run(["ir-ctl", "-d", self.TX_NODE, "--send", path],
                           timeout=4, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def _hw_receive(self, timeout_ms):
        # read mode2 lines ("pulse N" / "space N" / "timeout N") until a gap,
        # then decode one frame. Non-blocking-ish: ir-ctl streams continuously.
        import select
        p = getattr(self, "_rx_proc", None)
        if p is None or p.stdout is None:
            return None
        r, _, _ = select.select([p.stdout], [], [], timeout_ms / 1000.0)
        if not r:
            return None
        line = p.stdout.readline().strip()
        if not line:
            return None
        parts = line.split()
        if len(parts) != 2:
            return None
        kind, val = parts[0], parts[1]
        try:
            dur = int(val)
        except ValueError:
            return None
        if kind in ("timeout", "space") and dur > _IR_GAP / 2:
            frame, self._rx_buf = self._rx_buf, []
            if len(frame) > 8:
                data = _ir_pulses_to_bytes(frame)
                if data:
                    return (data, None, None)
            return None
        if kind in ("pulse", "space"):
            self._rx_buf.append(dur)
        return None

    def _hw_close(self):
        p = getattr(self, "_rx_proc", None)
        if p is not None:
            try:
                p.terminate()
                p.wait(timeout=1.0)
            except Exception:  # noqa: BLE001
                pass
            self._rx_proc = None


# ================================================================ where the mesh node is
# Order (first that works): the port typed in the app's setup, the
# MESHTASTIC_PORT / MESHCORE_PORT setting, then auto: meshtasticd on this
# Zero (TCP localhost:4403, meshtastic only), a USB board serialdev knows
# (sure matches like a RAK4631 before bare CP210x/CH9102 bridges), and last
# /dev/ttyACM0. A port value can be a tty path, "tcp" or "tcp:host[:port]".
# MeshCore has no local daemon to probe; give it "tcp:host:port" for a
# Wi-Fi companion node (meshcore_py's create_tcp).
MESHTASTICD = ("127.0.0.1", 4403)
MESH_FALLBACK_PORT = "/dev/ttyACM0"
MESH_AUTO = ("", "auto", MESH_FALLBACK_PORT)      # old meshchat saved ttyACM0 as its default
MESH_KIND = {"meshtastic": "meshtastic", "meshcore": "meshcore-capable"}   # serialdev kinds
MESH_SETTING = {"meshtastic": "MESHTASTIC_PORT", "meshcore": "MESHCORE_PORT"}
MESH_TCP_PORT = {"meshtastic": 4403, "meshcore": 5000}


def tcp_answers(addr, timeout=0.3):
    """True if something accepts a TCP connection at addr (host, port)."""
    import socket
    try:
        with socket.create_connection(addr, timeout=timeout):
            return True
    except OSError:
        return False


def parse_mesh_target(value, mode):
    """A port value -> ("tcp", host, port) | ("serial", path) | None (= auto)."""
    v = (value or "").strip()
    if v.lower() in ("", "auto"):
        return None
    if v.lower() == "tcp":
        return ("tcp", "127.0.0.1", MESH_TCP_PORT[mode])
    if v.lower().startswith("tcp:"):
        v = v[4:]
    elif v.startswith("/") or v.startswith("tty"):
        return ("serial", v if v.startswith("/") else "/dev/" + v)
    host, _, port = v.partition(":")
    try:
        return ("tcp", host or "127.0.0.1", int(port) if port else MESH_TCP_PORT[mode])
    except ValueError:
        return None


def _mesh_find(kind):
    try:
        import serialdev
        return serialdev.find(kind)
    except Exception:  # noqa: BLE001
        return None


def resolve_mesh(mode, port=None, setting=None, tcp_probe=tcp_answers, find=_mesh_find):
    """-> (target, why). target as parse_mesh_target; why names the rule that
    won ("setup", "setting", "meshtasticd", the board's name, "default")."""
    if (port or "").strip() not in MESH_AUTO:
        t = parse_mesh_target(port, mode)
        if t:
            return t, "setup"
    if setting is None:
        try:
            setting = cp0.setting(MESH_SETTING[mode])
        except Exception:  # noqa: BLE001
            setting = None
    t = parse_mesh_target(setting, mode)
    if t:
        return t, "setting"
    if mode == "meshtastic" and tcp_probe(MESHTASTICD):
        return ("tcp",) + MESHTASTICD, "meshtasticd"
    p = find(MESH_KIND[mode])
    if p:
        return ("serial", p["dev"]), p.get("name") or "usb"
    return ("serial", MESH_FALLBACK_PORT), "default"


def mesh_where(target):
    """A target -> short text for headers and errors."""
    if not target:
        return "?"
    if target[0] == "tcp":
        return "tcp %s:%d" % (target[1], target[2])
    return target[1]


# ================================================================ Meshtastic (companion)
# Companion client driving a Meshtastic node over USB-serial via the official
# `meshtastic` pip library (protobuf). Device only; see DEPLOY.md.
# Needs on-device verification: serial enumeration and exact library call shapes.
class MeshtasticRadio(_ThreadedRadio):
    has_contacts = True
    has_channels = True
    supports_dm = True
    mode = "meshtastic"

    def __init__(self, port, channel=0):
        super().__init__("meshtastic", 0, 0)
        self.port = port                # as configured ("auto", a tty, "tcp:...")
        self.target = None              # what resolve_mesh picked, once the worker runs
        self.where = port or "auto"
        self.channel = channel
        self._iface = None
        self._lock = threading.Lock()
        self._contacts = []
        self._chans = [Channel(0, "primary")]

    @property
    def label(self):
        if self.target and self.target[0] == "tcp":
            return "mesh.t tcp"
        return "mesh.t %s" % os.path.basename(self.target[1] if self.target else self.port or "")

    def send_text(self, text, channel=0, dm_peer=None):
        if self._stop.is_set():
            return False
        self._txq.put((text, channel, dm_peer))
        return True

    def _run(self):
        try:
            self.target, _why = resolve_mesh("meshtastic", self.port)
            self.where = mesh_where(self.target)
            import meshtastic
            from pubsub import pub
            if self.target[0] == "tcp":                 # meshtasticd (or a Wi-Fi node)
                import meshtastic.tcp_interface
                self._iface = meshtastic.tcp_interface.TCPInterface(
                    hostname=self.target[1], portNumber=self.target[2])
            else:
                import meshtastic.serial_interface
                self._iface = meshtastic.serial_interface.SerialInterface(devPath=self.target[1])

            def on_recv(packet=None, interface=None):      # pub/sub callback (worker thread)
                try:
                    self._rxq.put(self._packet_to_msg(packet))
                    self.last_rx_at = time.time()
                except Exception:  # noqa: BLE001
                    pass

            pub.subscribe(on_recv, "meshtastic.receive.text")
            self.ok = True
            self._refresh_db()
            while not self._stop.is_set():
                try:
                    while True:
                        text, ch, dm = self._txq.get_nowait()
                        if dm:
                            self._iface.sendText(text, destinationId=dm)
                        else:
                            self._iface.sendText(text, channelIndex=ch)
                except queue.Empty:
                    pass
                self._refresh_db()
                self._stop.wait(1.0)
        except Exception as e:  # noqa: BLE001
            self.error = "%s: %s" % (type(e).__name__, e)
        finally:
            if self._iface is not None:
                try:
                    self._iface.close()
                except Exception:  # noqa: BLE001
                    pass

    def _packet_to_msg(self, packet):
        dec = (packet or {}).get("decoded", {}) or {}
        text = dec.get("text") or ""
        ch = packet.get("channel", 0) if packet else 0
        frm = packet.get("fromId") or str(packet.get("from", "")) if packet else ""
        to = packet.get("toId") if packet else None
        rssi = packet.get("rxRssi") if packet else None
        snr = packet.get("rxSnr") if packet else None
        is_dm = to not in (None, "^all", "!ffffffff", 0xFFFFFFFF)
        if rssi is not None:
            self.last_rssi = rssi
        if snr is not None:
            self.last_snr = snr
        return RxMsg(text, nick=self._name_for(frm), rssi=rssi, snr=snr,
                     channel=ch, is_dm=is_dm, peer=frm)

    def _name_for(self, node_id):
        with self._lock:
            for c in self._contacts:
                if c.peer == node_id:
                    return c.name
        return node_id

    def _refresh_db(self):
        try:
            nodes = getattr(self._iface, "nodes", None) or {}
            contacts = []
            for nid, n in nodes.items():
                user = n.get("user", {}) or {}
                name = user.get("shortName") or user.get("longName") or nid
                contacts.append(Contact(name, nid, n.get("lastHeard"), None, n.get("snr")))  # node db has snr only
            chans = []
            try:
                for i, ch in enumerate(getattr(self._iface.localNode, "channels", []) or []):
                    settings = getattr(ch, "settings", None)
                    name = getattr(settings, "name", "") if settings else ""
                    role = getattr(ch, "role", 0)
                    if role == 0:                      # DISABLED
                        continue
                    chans.append(Channel(i, name or ("primary" if i == 0 else "ch %d" % i)))
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                self._contacts = contacts
                if chans:
                    self._chans = chans
        except Exception:  # noqa: BLE001
            pass

    def contacts(self):
        with self._lock:
            return list(self._contacts)

    def channels(self):
        with self._lock:
            return list(self._chans)


# ================================================================ MeshCore (companion)
# Companion client driving a MeshCore node over USB-serial via the official
# async `meshcore_py` (`pip install meshcore`). Device only; see DEPLOY.md.
# Needs on-device verification: serial enumeration and exact library call shapes.
class MeshCoreRadio(_ThreadedRadio):
    has_contacts = True
    has_channels = True
    supports_dm = True
    mode = "meshcore"

    def __init__(self, port, channel=0):
        super().__init__("meshcore", 0, 0)
        self.port = port                # as configured ("auto", a tty, "tcp:host:port")
        self.target = None
        self.where = port or "auto"
        self.channel = channel
        self._mc = None
        self._lock = threading.Lock()
        self._contacts = []
        self._chans = [Channel(0, "#public")]

    @property
    def label(self):
        if self.target and self.target[0] == "tcp":
            return "mesh.c tcp"
        return "mesh.c %s" % os.path.basename(self.target[1] if self.target else self.port or "")

    def send_text(self, text, channel=0, dm_peer=None):
        if self._stop.is_set():
            return False
        self._txq.put((text, channel, dm_peer))
        return True

    def _run(self):
        import asyncio
        try:
            asyncio.run(self._amain())
        except Exception as e:  # noqa: BLE001
            self.error = "%s: %s" % (type(e).__name__, e)

    async def _amain(self):
        self.target, _why = resolve_mesh("meshcore", self.port)
        self.where = mesh_where(self.target)
        from meshcore import MeshCore, EventType
        if self.target[0] == "tcp":
            self._mc = await MeshCore.create_tcp(self.target[1], self.target[2])
        else:
            self._mc = await MeshCore.create_serial(self.target[1], 115200)
        if self._mc is None:
            raise ConnectionError("no MeshCore node at %s" % self.where)

        def on_contact_msg(event):
            self._push_event(event, is_dm=True)

        def on_chan_msg(event):
            self._push_event(event, is_dm=False)

        self._mc.subscribe(EventType.CONTACT_MSG_RECV, on_contact_msg)
        self._mc.subscribe(EventType.CHANNEL_MSG_RECV, on_chan_msg)
        await self._mc.start_auto_message_fetching()
        self.ok = True
        await self._refresh_db()
        while not self._stop.is_set():
            try:
                while True:
                    text, ch, dm = self._txq.get_nowait()
                    if dm:
                        await self._mc.commands.send_msg(dm, text)
                    else:
                        await self._mc.commands.send_chan_msg(ch, text)
            except queue.Empty:
                pass
            await self._refresh_db()
            await asyncio.sleep(1.0)
        try:
            await self._mc.disconnect()
        except Exception:  # noqa: BLE001
            pass

    def _push_event(self, event, is_dm):
        try:
            p = getattr(event, "payload", {}) or {}
            text = p.get("text") or p.get("msg") or ""
            sender = p.get("sender_name") or p.get("name") or p.get("pubkey_prefix") or ""
            snr = p.get("snr")
            ch = p.get("channel_idx", 0)
            self.last_snr = snr if snr is not None else self.last_snr
            self.last_rx_at = time.time()
            self._rxq.put(RxMsg(text, nick=sender, rssi=None, snr=snr,
                                channel=(None if is_dm else ch), is_dm=is_dm, peer=sender))
        except Exception:  # noqa: BLE001
            pass

    async def _refresh_db(self):
        try:
            res = await self._mc.commands.get_contacts()
            data = getattr(res, "payload", res) or {}
            contacts = []
            for name, c in (data.items() if isinstance(data, dict) else []):
                c = c or {}
                contacts.append(Contact(c.get("adv_name") or name, c.get("public_key") or name,
                                        c.get("last_advert"), None, None))
            with self._lock:
                if contacts:
                    self._contacts = contacts
        except Exception:  # noqa: BLE001
            pass

    def contacts(self):
        with self._lock:
            return list(self._contacts)

    def channels(self):
        with self._lock:
            return list(self._chans)


# ================================================================ factory
def make_radio(cfg):
    """The one entry point the UI uses. When headless, always a Fake* backend so
    every screen renders without hardware."""
    mode = cfg.get("mode", "direct")
    # CP0_CHAT_REAL_MESH=1 forces the real mesh backend even when headless, so the
    # "lib/node missing" fallback can be exercised off-device.
    force_real = os.environ.get("CP0_CHAT_REAL_MESH") == "1" and mode in ("meshtastic", "meshcore")
    if (cp0.HEADLESS or os.environ.get("CP0_FAKE_RADIO") == "1") and not force_real:
        if mode == "direct":
            return FakeRadio(cfg["backend"], cfg["freq_khz"], cfg["power"], cfg["channel"], cfg["nick"])
        return FakeMeshRadio(mode, cfg["channel"])
    if mode == "meshtastic":
        return MeshtasticRadio(cfg["port"], cfg["channel"])
    if mode == "meshcore":
        return MeshCoreRadio(cfg["port"], cfg["channel"])
    if cfg["backend"] == "ir":
        return IrRadio(cfg["backend"], 0, 0, cfg["nick"], cfg["channel"])
    if cfg["backend"] == "subghz":
        return Cc1101Radio(cfg["backend"], cfg["freq_khz"], cfg["power"], cfg["nick"], cfg["channel"])
    return Sx1262Radio(cfg["backend"], cfg["freq_khz"], cfg["power"], cfg["nick"], cfg["channel"])
