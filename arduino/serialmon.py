"""serialmon: read (and write) a board's serial port. UI-free.

Monitor survives the board re-enumerating after a flash: if the port vanishes
it waits for a serial port on the same board to come back. Everything received
is appended to <project>/build/serial.log when a log path is given.

capture(port, seconds) is the one-shot used by the CLI / agent.
"""
import os
import re
import time

import boards

MAX_PARTIAL = 4096      # a stream with no newline is cut into lines this long

_FAKE_LINES = ["", "ESP-ROM:esp32c6-20220919", "boot: chip revision v0.1",
               "hello from blink_demo", "hello from blink_demo", "hello from blink_demo"]


def _clean(s):
    s = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", s)
    return "".join(c if c.isprintable() else "." for c in s)


class Monitor:
    def __init__(self, device, baud=115200, log_path=None, reset=False):
        self.device = device
        self.port = device.port if device else None
        self.baud = int(baud)
        self.log_path = log_path
        self.reset = reset              # pulse the board's reset on open (catch boot / self-test output)
        self.error = None
        self.status = ""
        self.rx = 0
        self._ser = None
        self._log = None
        self._partial = ""
        self._t0 = time.time()
        self._fi = 0
        self._did_reset = False

    def open(self):
        if self.log_path:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            self._log = open(self.log_path, "ab")
        if boards.fake():
            return True
        return self._connect()

    def _connect(self):
        if not self.port:
            d = boards.refind(self.device)
            self.port = d.port if d else None
        if not self.port:
            self.status = "waiting for the board's serial port"
            return False
        try:
            import serial
            self._ser = serial.Serial(self.port, self.baud, timeout=0)
            if self.reset and not self._did_reset:
                try:                                    # DTR low = normal boot (not download); pulse RTS = reset
                    self._ser.dtr = False
                    self._ser.rts = True
                    time.sleep(0.15)
                    self._ser.rts = False
                except Exception:                       # noqa: BLE001 (not all adapters wire the lines)
                    pass
                self._did_reset = True
            self.status = ""
            return True
        except Exception as e:                          # noqa: BLE001
            self.status = "can't open %s: %s" % (self.port, str(e)[:60])
            self._ser = None
            self.port = None
            return False

    def _read(self):
        if boards.fake():
            out = b""
            while self._fi < len(_FAKE_LINES) and time.time() - self._t0 > 0.3 * self._fi:
                out += _FAKE_LINES[self._fi].encode() + b"\r\n"
                self._fi += 1
            return out
        if not self._ser:
            self._connect()
            return b""
        try:
            return self._ser.read(4096)
        except Exception:                               # noqa: BLE001
            try:
                self._ser.close()
            except Exception:                           # noqa: BLE001
                pass
            self._ser, self.port = None, None           # unplugged / rebooting
            self.status = "board went away, waiting"
            return b""

    def poll(self):
        """(new complete lines, current partial line)."""
        data = self._read()
        if not data:
            return [], self._partial
        self.rx += len(data)
        if self._log:
            self._log.write(data)
            self._log.flush()
        text = (self._partial + data.decode("utf-8", "replace")).replace("\r\n", "\n").replace("\r", "\n")
        parts = text.split("\n")
        self._partial = parts.pop()
        while len(self._partial) > MAX_PARTIAL:         # no newline coming: don't grow forever
            parts.append(self._partial[:MAX_PARTIAL])
            self._partial = self._partial[MAX_PARTIAL:]
        return [_clean(p) for p in parts], _clean(self._partial)

    def send(self, s, eol="\n"):
        if boards.fake() or not self._ser:
            return bool(boards.fake())
        try:
            self._ser.write((s + eol).encode())
            return True
        except Exception:                               # noqa: BLE001
            return False

    def close(self):
        for h in (self._ser, self._log):
            try:
                if h:
                    h.close()
            except Exception:                           # noqa: BLE001
                pass
        self._ser = self._log = None


def capture(device, baud=115200, seconds=6.0, send=None, log_path=None, reset=False):
    """Read for `seconds` (optionally sending a line first). `reset` pulses the
    board on open so you catch its boot / self-test output. Returns text."""
    m = Monitor(device, baud, log_path, reset=reset)
    lines = []
    try:
        m.open()
        end = time.time() + seconds
        sent = False
        while time.time() < end:
            if send and not sent and (m._ser or boards.fake()):
                m.send(send)
                sent = True
            new, _ = m.poll()
            lines.extend(new)
            time.sleep(0.05)
        tail = m._partial
    finally:
        m.close()
    if tail:
        lines.append(tail)
    return "\n".join(lines), m.status
