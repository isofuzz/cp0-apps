#!/usr/bin/env python3
"""Headless unit tests for the UHF A0/BB protocol port. No hardware, no cp0:

    python3 apps/uhf/tests/test_protocol.py

Checks frame build round-trips and that known-good tag frames parse to the right
EPC/RSSI, against the layouts the MTools firmware uses.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import backend as b


def test_a0_frame_checksum():
    f = b.a0_frame(0x72)
    assert f[0] == 0xA0 and f[2] == 0x00 and f[3] == 0x72
    assert f[1] == 3                              # len = payload(0)+3
    assert sum(f) & 0xFF == 0                     # whole-frame checksum -> 0
    f2 = b.a0_frame(0x89, b"\x01")
    assert f2[1] == 4 and sum(f2) & 0xFF == 0


def test_bb_frame_checksum():
    f = b.bb_frame(0x8C)
    assert f[0] == 0xBB and f[1] == 0x00 and f[2] == 0x8C
    assert f[-1] == 0x7E
    assert f[-2] == sum(f[1:-2]) & 0xFF


def test_valid_epc():
    assert b.valid_epc("E20000123456789012345678")
    assert not b.valid_epc("000000000000")        # all zero
    assert not b.valid_epc("ABC")                  # odd / too short
    assert not b.valid_epc("E280690000ABCDEF")     # module default prefix


def test_a0_realtime_roundtrip():
    # realtime 0x89, layout (pc_off=1, epc_off=3): antenna, PC(2), EPC(12), RSSI(4)
    epc = bytes(range(0x10, 0x1C))                 # 12 bytes
    pc = (6 << 11).to_bytes(2, "big")              # 6 words => 12-byte EPC
    rssi = (-47).to_bytes(4, "big", signed=True)
    data = b"\x34" + pc + epc + rssi
    frame = b.a0_frame(0x89, data)
    got = b.extract_frames(bytearray(frame))
    assert got == [("a0", 0x89, data)], got
    r = b.parse_a0_realtime(data)
    assert r == (epc.hex().upper(), -47), r


def test_bb_inventory_roundtrip():
    # BB notify payload: RSSI(int8) PC(2) EPC(12) CRC(2)
    epc = bytes(range(0x20, 0x2C))
    pc = (6 << 11).to_bytes(2, "big")
    payload = bytes([256 - 50]) + pc + epc + b"\xAA\xBB"   # rssi = -50
    frame = b.bb_frame(0x02, payload)
    got = b.extract_frames(bytearray(frame))
    assert got == [("bb", 0x02, payload)], got
    r = b.parse_bb_inventory(payload)
    assert r == (epc.hex().upper(), -50), r


def test_version_parse():
    data = bytes([1, 2, 3])
    frame = b.a0_frame(0x72, data)
    proto, cmd, payload = b.extract_frames(bytearray(frame))[0]
    assert proto == "a0" and cmd == 0x72 and payload == data


def test_resync_on_garbage():
    epc = bytes(range(0x10, 0x1C))
    pc = (6 << 11).to_bytes(2, "big")
    good = b.a0_frame(0x89, b"\x34" + pc + epc + (-40).to_bytes(4, "big", signed=True))
    buf = bytearray(b"\xDE\xAD" + good)            # junk before a valid frame
    got = b.extract_frames(buf)
    assert len(got) == 1 and got[0][1] == 0x89


def test_tag_table():
    t = b.TagTable()
    assert t.update("AABBCCDD", -40) is True
    assert t.update("AABBCCDD", -42) is False
    assert t.unique() == 1 and t.total_reads == 2
    assert t.rows()[0]["count"] == 2 and t.rows()[0]["rssi"] == -42


def test_radar_mapping():
    assert b.rssi_strength(-35) == 1.0 and b.rssi_strength(-75) == 0.0
    assert 0.0 <= b.rssi_strength(-55) <= 1.0
    assert b.epc_bearing("AABB") == b.epc_bearing("AABB")   # stable
    assert 0 <= b.epc_bearing("AABB") < 360


def test_read_reply_roundtrip():
    # build a read reply the way the module does, parse it back (uhf read path)
    epc = bytes(range(0x30, 0x3C))                 # 12-byte EPC
    data = b.fake_tid(epc.hex().upper())           # 12-byte TID
    pc = (len(epc) // 2) << 11
    record = bytes([pc >> 8, pc & 0xFF]) + epc + data
    reply = bytes([0x01, 0x00, len(record)]) + record + bytes([len(data)])
    r = b.parse_read_reply(reply)
    assert r["ok"] and r["epc"] == epc.hex().upper() and r["data"] == data.hex().upper(), r


def test_reply_status_and_errors():
    assert b.reply_status(b"\x10") == 0x10
    assert b.reply_status(None) is None
    assert b.tag_error(0x24) == "memory locked"
    assert b.parse_read_reply(b"\x22")["err"] == "wrong password"


def test_command_frames():
    # read 0x81 payload shape: bank, 3x0, addr, 0, wc, 0, key(4) = 11 bytes
    rdr = b.UhfReader(port="/nonexistent-uhf-port")
    assert rdr.fake                                 # no port -> fake
    rdr.open()
    try:
        assert rdr.select("E20000112233445566778899")
        rd = rdr.read_bank(b.BANK_TID, word_count=6, epc="E20000112233445566778899")
        assert rd["ok"] and rd["data"].startswith("E2801160"), rd   # Impinj-style TID
        assert rdr.write_epc("E20000ABCDEF0011AABBCCDD") == 0x10
        assert rdr.lock_bank(b.BANK_EPC, lock=True) == 0x10
        assert rdr.kill(b"\x00\x00\x00\x00") == 0x10
        assert rdr.set_power(20) is True
    finally:
        rdr.close()


def test_tag_table_stats_and_csv():
    t = b.TagTable()
    t.update("AABBCCDD", -40)
    t.mark()
    assert t.new_since() == 0
    t.update("EEFF0011", -50)
    assert t.new_since() == 1 and t.unique() == 2
    csv = t.csv()
    assert csv.startswith("epc,count,rssi,first_seen,last_seen")
    assert "AABBCCDD," in csv and "EEFF0011," in csv


class _NakSerial:
    """A stand-in serial port: NAKs every select (0x85 -> 0x11), records writes."""

    def __init__(self, fail_reads=False):
        self.writes, self._out, self.fail_reads = [], bytearray(), fail_reads

    def write(self, frame):
        self.writes.append(bytes(frame))
        if frame[3] == b.CMD_SELECT:
            self._out += b.a0_frame(b.CMD_SELECT, b"\x11")

    def read(self, n):
        if self.fail_reads:
            raise OSError("device unplugged")
        out = bytes(self._out[:n])
        del self._out[:n]
        return out

    def close(self):
        pass


def _real_reader(ser):
    rdr = b.UhfReader(port="/nonexistent-uhf-port")
    rdr.fake, rdr._ser, rdr.connected = False, ser, True
    rdr._spawn(rdr._serial_loop)
    return rdr


def test_modifying_ops_abort_when_select_fails():
    ser = _NakSerial()
    rdr = _real_reader(ser)
    try:
        epc = "E20000112233445566778899"
        assert rdr.write_epc("E20000ABCDEF0011AABBCCDD", old_epc=epc) == b.SELECT_FAILED
        assert rdr.lock_bank(b.BANK_EPC, lock=True, epc=epc) == b.SELECT_FAILED
        assert rdr.kill(b"\x00\x00\x00\x00", epc=epc) == b.SELECT_FAILED
        assert not rdr.read_bank(b.BANK_TID, epc=epc)["ok"]
        sent = {f[3] for f in ser.writes}
        assert sent & {b.CMD_WRITE, b.CMD_LOCK, b.CMD_KILL, b.CMD_READ} == set(), sent
        assert "select failed" in b.tag_error(b.SELECT_FAILED)
        assert b.tag_error(None) == "no reply from module"
    finally:
        rdr.close()


def test_expired_request_is_never_sent():
    ser = _NakSerial()
    rdr = b.UhfReader(port="/nonexistent-uhf-port")
    rdr.fake, rdr._ser, rdr.connected = False, ser, True
    import threading, time
    req = {"cmd": b.CMD_WRITE, "payload": b"", "ev": threading.Event(), "reply": None,
           "timeout": 3.2, "expires": time.time() - 1, "started": False, "cancelled": False}
    rdr._run_serial_command(req)
    assert req["ev"].is_set() and req["cancelled"] and not ser.writes


def test_persistent_read_errors_mark_disconnected():
    rdr = b.UhfReader(port="/nonexistent-uhf-port")
    rdr.fake, rdr._ser, rdr.connected = False, _NakSerial(fail_reads=True), True
    for _ in range(b.SERIAL_FAIL_LIMIT):
        rdr._read(16)
    assert not rdr.connected and rdr.status == "serial err"
    assert rdr.command(b.CMD_VERSION) is None
    rdr._ser.fail_reads = False
    rdr._read(16)
    assert rdr.connected and rdr.error is None


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print("all %d protocol tests passed" % len(fns))
