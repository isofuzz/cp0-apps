# SPDX-License-Identifier: GPL-2.0-or-later
# Part of the GPL crapto1/Crypto1 component of the tags app (see LICENSE in this
# directory). Imports the GPL crypto1 cipher, so it is GPL-2.0-or-later, NOT the
# MIT licence of the rest of cp0-apps. No MIT-licensed file imports it
# in-process; MIT code reaches the key-recovery solvers only as a subprocess
# (see ../crack_hw.py).
"""Nested-attack nonce collection on our own PN532 I/O (no libnfc).

This is the last piece of the MIFARE Classic recovery engine: for a sector whose
key is not in the dictionary, recover it from a sector we do know, using the
Crypto1 weak-PRNG nested attack. The cipher and the key-recovery solver are
already validated offline (crypto1.py, nested_solver); this module does the
on-card half, the part libnfc's pn53x_initiator_transceive_bits and mfoc's
mf_enhanced_auth do, reimplemented on top of reader.Reader's _cmd() transport so
it lives inside our tool and drives the PN532Killer's CH340 (which libnfc cannot).

Flow (mirrors mfoc mf_enhanced_auth):
  1. first_auth(known_block, known_key): 3-pass manual MIFARE auth done entirely in
     software crypto: plaintext nonce via InCommunicateThru (chip parity, no CRC),
     then {nr,ar} via register-level bit framing (manual parity). Leaves an
     authenticated Crypto1 session whose keystream we control.
  2. get_distances(): repeat a nested auth to the known sector, fully decrypt each
     nonce (we have the key), measure the PRNG step distance; take the median. This
     calibrates for our serial timing so we know roughly where the target nonce sits.
  3. nested_nonce(target_block): one nested auth to the *unknown* sector -> its
     encrypted nonce {nt} + 3 parity bits (we can't decrypt it; that's the point).
  4. recover(): feed (uid, nt-probe-window, {nt}) to the solver for candidate keys;
     intersect two independent sessions -> the key; verify by real auth.

Register map + framing transcribed from libnfc pn53x.c (wrap_frame/unwrap_frame,
set_property_bool CRC/parity, transceive_bits) and the CIU addresses it uses.
"""
import os
import subprocess
import time

from crypto1 import Crypto1, prng_successor, _filter, M32

# ---- PN532 CIU registers (from libnfc pn53x-internal.h) --------------------
REG_TxMode     = 0x6302
REG_RxMode     = 0x6303
REG_ManualRCV  = 0x630D
REG_Control    = 0x633C
REG_BitFraming = 0x633D
SYM_CRC        = 0x80    # SYMBOL_TX_CRC_ENABLE / SYMBOL_RX_CRC_ENABLE
SYM_PARITY_DIS = 0x10    # SYMBOL_PARITY_DISABLE (CIU_ManualRCV)
SYM_TX_LAST    = 0x07    # SYMBOL_TX_LAST_BITS (CIU_BitFraming)
SYM_RX_LAST    = 0x07    # SYMBOL_RX_LAST_BITS (CIU_Control)

MC_AUTH_A = 0x60
MC_AUTH_B = 0x61

_SOLVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nested_solver")


# ---- bit helpers -----------------------------------------------------------
def mirror(b):
    """Reverse the 8 bits of a byte (MSB<->LSB)."""
    b = ((b & 0xF0) >> 4) | ((b & 0x0F) << 4)
    b = ((b & 0xCC) >> 2) | ((b & 0x33) << 2)
    b = ((b & 0xAA) >> 1) | ((b & 0x55) << 1)
    return b & 0xFF


def oddparity(bt):
    """ISO14443A per-byte parity bit (mfoc nfc-utils oddparity)."""
    return (0x9669 >> ((bt ^ (bt >> 4)) & 0xF)) & 1


def crc16a(data):
    """ISO14443-A CRC_A (init 0x6363), little-endian 2-byte append."""
    crc = 0x6363
    for b in data:
        b ^= crc & 0xFF
        b = (b ^ (b << 4)) & 0xFF
        crc = ((crc >> 8) ^ (b << 8) ^ (b << 3) ^ (b >> 4)) & 0xFFFF
    return bytes([crc & 0xFF, (crc >> 8) & 0xFF])


# ---- weak-PRNG nonce distance (crapto1 nonce_distance) ---------------------
_DIST = None


def _build_dist():
    global _DIST
    _DIST = [0] * 65536
    x = 1
    for i in range(1, 65536):                 # C: for(x=i=1; i; ++i) -> i=1..65535
        _DIST[((x & 0xFF) << 8) | (x >> 8)] = i
        fb = (x ^ (x >> 2) ^ (x >> 3) ^ (x >> 5)) & 1
        x = ((x >> 1) | (fb << 15)) & 0xFFFF


def nonce_distance(frm, to):
    if _DIST is None:
        _build_dist()
    return (65535 + _DIST[(to >> 16) & 0xFFFF] - _DIST[(frm >> 16) & 0xFFFF]) % 65535


def validate_prng_nonce(nonce):
    if _DIST is None:
        _build_dist()
    return ((65535 - _DIST[(nonce >> 16) & 0xFFFF] + _DIST[nonce & 0xFFFF]) % 65535) == 16


def valid_nonce(nt, ntenc, ks1, parity):
    """mfoc valid_nonce: 3-bit parity consistency check on a candidate nt."""
    def bit(x, n):
        return (x >> n) & 1
    return (oddparity((nt >> 24) & 0xFF) == (parity[0] ^ oddparity((ntenc >> 24) & 0xFF) ^ bit(ks1, 16)) and
            oddparity((nt >> 16) & 0xFF) == (parity[1] ^ oddparity((ntenc >> 16) & 0xFF) ^ bit(ks1, 8)) and
            oddparity((nt >> 8) & 0xFF) == (parity[2] ^ oddparity((ntenc >> 8) & 0xFF) ^ bit(ks1, 0)))


# ---- frame wrap/unwrap (libnfc pn53x_wrap_frame / pn53x_unwrap_frame) ------
def wrap_frame(tx, nbits, par):
    """Interleave manual parity into a bit frame the PN532 sends verbatim.
    Faithful port of pn53x_wrap_frame. Returns (frame_bytes, frame_bits)."""
    if nbits == 0:
        return b"", 0
    if nbits < 9:
        return bytes([tx[0]]), nbits
    frame_bits = nbits + nbits // 8
    out = bytearray((frame_bits + 7) // 8 + 2)
    p = 0
    pos = 0
    left = nbits
    btFrame = 0
    while True:
        done = False
        for bitpos in range(8):
            d = mirror(tx[pos])
            btFrame |= (d >> bitpos)
            out[p] = mirror(btFrame & 0xFF)
            btFrame = (d << (8 - bitpos)) & 0xFF
            btFrame |= ((par[pos] & 1) << (7 - bitpos)) & 0xFF
            p += 1
            out[p] = mirror(btFrame & 0xFF)
            pos += 1
            if left < 9:
                done = True
                break
            left -= 8
        if done:
            break
        p += 1
        btFrame = 0
    nbytes = (frame_bits + 7) // 8
    return bytes(out[:nbytes]), frame_bits


def unwrap_frame(frame, nbits):
    """Reverse of wrap_frame: split a received bit frame into (data, parity[])."""
    if nbits == 0:
        return b"", []
    if nbits < 9:
        return bytes([frame[0]]), [0]
    rx_bits = nbits - nbits // 9
    nout = (rx_bits + 7) // 8
    # libnfc reads into a large fixed buffer and runs one extra (ignored)
    # iteration; pad the frame and size the output with slack so we match it,
    # then hand back exactly nout bytes/parities.
    frame = bytes(frame) + b"\x00\x00\x00"
    rx = bytearray(nout + 3)
    par = [0] * (nout + 3)
    base = 0
    pos = 0
    left = nbits
    while True:
        done = False
        for bitpos in range(8):
            f0 = mirror(frame[base + pos])
            d = (f0 << bitpos) & 0xFF
            f1 = mirror(frame[base + pos + 1])
            d |= (f1 >> (8 - bitpos)) if bitpos else 0
            rx[pos] = mirror(d & 0xFF)
            par[pos] = (f1 >> (7 - bitpos)) & 1
            pos += 1
            if left < 9:
                done = True
                break
            left -= 9
        if done:
            break
        base += 1
    return bytes(rx[:nout]), par[:nout]


# ---- the collector ---------------------------------------------------------
class NestedCracker:
    """Drives the nested attack over a reader.Reader's serial transport."""

    def __init__(self, rdr):
        self.rdr = rdr
        self._par = True
        self._crc = True

    # -- raw register access via PN532 Read/WriteRegister --------------------
    def _read_reg(self, addr):
        r = self.rdr._cmd([0x06, (addr >> 8) & 0xFF, addr & 0xFF])
        return r[0] if r and len(r) >= 1 else None

    def _write_reg(self, addr, val):
        self.rdr._cmd([0x08, (addr >> 8) & 0xFF, addr & 0xFF, val & 0xFF], read=True, timeout=0.4)

    def _write_masked(self, addr, mask, val):
        if mask == 0xFF:
            self._write_reg(addr, val)
            return
        cur = self._read_reg(addr)
        if cur is None:
            return
        new = (val & mask) | (cur & (~mask & 0xFF))
        if new != cur:
            self._write_reg(addr, new)

    def set_crc(self, on):
        if on == self._crc:
            return
        v = SYM_CRC if on else 0x00
        self._write_masked(REG_TxMode, SYM_CRC, v)
        self._write_masked(REG_RxMode, SYM_CRC, v)
        self._crc = on

    def set_parity(self, on):
        if on == self._par:
            return
        v = 0x00 if on else SYM_PARITY_DIS
        self._write_masked(REG_ManualRCV, SYM_PARITY_DIS, v)
        self._par = on

    def _set_tx_bits(self, bits):
        self._write_masked(REG_BitFraming, SYM_TX_LAST, bits & SYM_TX_LAST)

    def restore(self):
        """Put the chip back to chip-parity + chip-CRC for the normal reader."""
        self.set_parity(True)
        self.set_crc(True)
        self._set_tx_bits(0)

    # -- InCommunicateThru transceive ---------------------------------------
    def _thru(self, body, timeout=0.6):
        """InCommunicateThru (0x42); returns (status, response_bytes) or (None, b'')."""
        r = self.rdr._cmd([0x42] + list(body), timeout=timeout)
        if r is None or len(r) < 1:
            return None, b""
        return r[0], bytes(r[1:])

    def transceive_bytes(self, tx, timeout=0.6):
        """Send bytes with chip parity (CRC must be pre-appended). -> response bytes."""
        self._set_tx_bits(0)
        st, rx = self._thru(tx, timeout)
        return rx if st == 0x00 else (rx if rx else None)

    def transceive_bits(self, tx, nbits, par, timeout=0.6):
        """Send nbits with manual parity, receive data+parity. -> (data, parity[])."""
        if not self._par:
            frame, fbits = wrap_frame(tx, nbits, par)
        else:
            frame, fbits = bytes(tx), nbits
        ui8 = fbits % 8
        nbytes = (fbits // 8) + (1 if ui8 else 0)
        self._set_tx_bits(ui8)
        st, rx = self._thru(frame[:nbytes], timeout)
        if rx is None:
            return None, None
        rcc = self._read_reg(REG_Control)
        rxbits = (rcc or 0) & SYM_RX_LAST
        rx_framebits = ((len(rx) - (1 if rxbits else 0)) * 8) + rxbits if rx else 0
        if not self._par:
            data, rpar = unwrap_frame(rx, rx_framebits)
            return data, rpar
        return rx, None

    # -- phase 1: full software 3-pass auth to a known sector ----------------
    def first_auth(self, block, key_int, uid_int, kt=MC_AUTH_A):
        """Authenticate to `block` with `key_int` entirely in software crypto.
        Returns (pcs, nt_running, nt0) on success (pcs = live session), else None."""
        self.set_crc(False)
        self.set_parity(True)
        auth = bytearray([kt, block])
        auth += crc16a(auth)
        rx = self.transceive_bytes(bytes(auth))
        if not rx or len(rx) < 4:
            return None
        nt0 = int.from_bytes(rx[:4], "big")
        pcs = Crypto1(key_int)
        pcs.word((nt0 ^ uid_int) & M32, 0)
        nr = [0, 0, 0, 0]
        ar_enc = [0] * 8
        ar_par = [0] * 8
        for i in range(4):
            ks = pcs.byte(nr[i], 0)
            ar_enc[i] = ks ^ nr[i]
            ar_par[i] = _filter(pcs.odd) ^ oddparity(nr[i])
        nt = prng_successor(nt0, 32)
        for i in range(4, 8):
            nt = prng_successor(nt, 8)
            ks = pcs.byte(0x00, 0)
            ar_enc[i] = ks ^ (nt & 0xFF)
            ar_par[i] = _filter(pcs.odd) ^ oddparity(nt & 0xFF)
        self.set_parity(False)
        data, _ = self.transceive_bits(bytes(ar_enc), 64, ar_par)
        if not data or len(data) < 4:
            return None
        nt = prng_successor(nt, 32)
        at = int.from_bytes(data[:4], "big")
        chk = (pcs.word(0x00, 0) ^ at) & M32
        if chk != (nt & M32):
            return None
        return pcs, nt, nt0

    # -- phase 2: measure PRNG distance via nested auth to the known sector,
    def get_distances(self, block, key_int, uid_int, kt=MC_AUTH_A, probes=8, tolerance=20):
        """(median, tolerance) PRNG distance for this session's timing, or None."""
        res = self.first_auth(block, key_int, uid_int, kt)
        if res is None:
            return None
        pcs, nt, _ = res
        auth = bytearray([kt, block])
        auth += crc16a(auth)
        dists = []
        for _ in range(probes):
            auth_enc = [0] * 4
            auth_par = [0] * 4
            for i in range(4):
                ks = pcs.byte(0x00, 0)
                auth_enc[i] = ks ^ auth[i]
                auth_par[i] = _filter(pcs.odd) ^ oddparity(auth[i])
            self.set_parity(False)
            data, _p = self.transceive_bits(bytes(auth_enc), 32, auth_par)
            if not data or len(data) < 4:
                break
            enc = int.from_bytes(data[:4], "big")
            pcs = Crypto1(key_int)
            nt_last = (enc ^ pcs.word((enc ^ uid_int) & M32, 1)) & M32
            if not validate_prng_nonce(nt_last):
                return None                       # card not weak-PRNG: nested N/A
            dists.append(nonce_distance(nt, nt_last))
            # re-complete the auth so the session continues
            nr = [0, 0, 0, 0]
            ar_enc = [0] * 8
            ar_par = [0] * 8
            for i in range(4):
                ks = pcs.byte(nr[i], 0)
                ar_enc[i] = ks ^ nr[i]
                ar_par[i] = _filter(pcs.odd) ^ oddparity(nr[i])
            nt = prng_successor(nt_last, 32)
            for i in range(4, 8):
                nt = prng_successor(nt, 8)
                ks = pcs.byte(0x00, 0)
                ar_enc[i] = ks ^ (nt & 0xFF)
                ar_par[i] = _filter(pcs.odd) ^ oddparity(nt & 0xFF)
            self.set_parity(False)
            data, _ = self.transceive_bits(bytes(ar_enc), 64, ar_par)
            if not data or len(data) < 4:
                break
            nt = prng_successor(nt, 32)
        if not dists:
            return None
        dists.sort()
        median = dists[len(dists) // 2]
        return median, tolerance

    # -- phase 3: one nested auth to the target sector -> encrypted nonce ----
    def nested_nonce(self, known_block, key_int, uid_int, target_block, kt=MC_AUTH_A):
        """Authenticate the known sector, then nested-auth the target; return
        (nt_running, ntenc, parity3): the running known-nonce reference, the
        target's encrypted nonce, and its 3 leaked parity bits. None on failure."""
        res = self.first_auth(known_block, key_int, uid_int, kt)
        if res is None:
            return None
        pcs, nt, _ = res
        auth = bytearray([kt, target_block])
        auth += crc16a(auth)
        auth_enc = [0] * 4
        auth_par = [0] * 4
        for i in range(4):
            ks = pcs.byte(0x00, 0)
            auth_enc[i] = ks ^ auth[i]
            auth_par[i] = _filter(pcs.odd) ^ oddparity(auth[i])
        self.set_parity(False)
        data, rpar = self.transceive_bits(bytes(auth_enc), 32, auth_par)
        if not data or len(data) < 4 or rpar is None or len(rpar) < 3:
            return None
        ntenc = int.from_bytes(data[:4], "big")
        parity = [oddparity(data[i]) ^ rpar[i] for i in range(3)]
        return nt, ntenc, parity

    # -- collect one session's parity-valid nonce probes ---------------------
    def collect_probes(self, known_block, key_int, uid_int, target_block, median, tol, kt=MC_AUTH_A):
        """One nested-auth session -> the (nt, ntenc) probes over the PRNG window
        whose 3 leaked parity bits are self-consistent. The real target nonce is
        one of these; the C solver's intersection across sessions isolates it.
        Returns a list of (nt, ntenc) or None if the nested auth failed."""
        got = self.nested_nonce(known_block, key_int, uid_int, target_block, kt)
        if got is None:
            return None
        nt, ntenc, parity = got
        probes = []
        probe = prng_successor(nt, median - tol)
        m = median - tol
        while m <= median + tol:
            if valid_nonce(probe, ntenc, (ntenc ^ probe) & M32, parity):
                probes.append((probe, ntenc))
            probe = prng_successor(probe, 2)
            m += 2
        return probes


def solve_intersection(uid_int, probes_a, probes_b, timeout=120):
    """Keys consistent with BOTH sessions' probes, via the C solver's isect mode.
    All candidate generation + sort + intersect runs in C; returns a small set."""
    if not probes_a or not probes_b:
        return set()
    lines = ["isect %08x" % uid_int]
    lines += ["a %08x %08x" % (nt, ne) for nt, ne in probes_a]
    lines += ["b %08x %08x" % (nt, ne) for nt, ne in probes_b]
    lines.append("go")
    try:
        p = subprocess.run([_SOLVER], input="\n".join(lines) + "\n",
                           capture_output=True, text=True, timeout=timeout)
    except Exception:
        return set()
    keys = set()
    for line in p.stdout.splitlines():
        line = line.strip()
        if len(line) == 12 and all(c in "0123456789abcdef" for c in line):
            keys.add(line)
    return keys
