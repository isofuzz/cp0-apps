# SPDX-License-Identifier: GPL-2.0-or-later
# Part of the GPL crapto1/Crypto1 component of the tags app (see LICENSE in this
# directory). Derived from the crapto1 / Proxmark3 Crypto1 sources, so it is
# GPL-2.0-or-later, NOT the MIT licence of the rest of cp0-apps. No MIT-licensed
# file imports it in-process; MIT code reaches the key-recovery solvers only as
# a separate subprocess (see ../crack_hw.py).
"""Crypto1 cipher for MIFARE Classic, a pure-software port of Flipper's
lib/nfc/helpers/crypto1.c (itself from Proxmark3). No hardware dependency; this
is the shared core both the ST25R3916 cap and the PN532Killer paths build on
(frame crypto, nonce handling, and the nested/mfkey key-recovery solvers).

Validated bit-for-bit against the original C over random vectors (see the c1
test harness). Python ints are unbounded, so every C uint32_t step is masked &M32.
"""

M32 = 0xFFFFFFFF
M24 = 0xFFFFFF
LF_POLY_ODD = 0x29CE5C
LF_POLY_EVEN = 0x870804


def _bit(x, n):
    return (x >> n) & 1


def _bebit(x, n):
    return _bit(x, n ^ 24)


def _parity32(x):
    return bin(x & M32).count("1") & 1


def _swapendian(x):
    x = ((x >> 8) & 0xFF00FF) | ((x & 0xFF00FF) << 8)
    x &= M32
    x = (x >> 16) | (x << 16)
    return x & M32


def _filter(x):
    out = (0xF22C0 >> (x & 0xF)) & 16
    out |= (0x6C9C0 >> ((x >> 4) & 0xF)) & 8
    out |= (0x3C8B0 >> ((x >> 8) & 0xF)) & 4
    out |= (0x1E458 >> ((x >> 12) & 0xF)) & 2
    out |= (0x0D938 >> ((x >> 16) & 0xF)) & 1
    return _bit(0xEC57E80A, out)


class Crypto1:
    __slots__ = ("odd", "even")

    def __init__(self, key=None):
        self.odd = 0
        self.even = 0
        if key is not None:
            self.init(key)

    def init(self, key):
        self.odd = 0
        self.even = 0
        i = 47
        while i > 0:
            self.odd = ((self.odd << 1) | _bit(key, (i - 1) ^ 7)) & M32
            self.even = ((self.even << 1) | _bit(key, i ^ 7)) & M32
            i -= 2

    def bit(self, inp, is_encrypted):
        out = _filter(self.odd)
        feed = out & (1 if is_encrypted else 0)
        feed ^= 1 if inp else 0
        feed ^= LF_POLY_ODD & self.odd
        feed ^= LF_POLY_EVEN & self.even
        self.even = ((self.even << 1) | _parity32(feed)) & M32
        self.odd, self.even = self.even, self.odd
        return out

    def byte(self, inp, is_encrypted):
        out = 0
        for i in range(8):
            out |= self.bit(_bit(inp, i), is_encrypted) << i
        return out

    def word(self, inp, is_encrypted):
        out = 0
        for i in range(32):
            out |= self.bit(_bebit(inp, i), is_encrypted) << (24 ^ i)
        return out & M32

    def _rollback_bit(self, inp, fb):
        self.odd &= M24
        self.odd, self.even = self.even, self.odd
        out = self.even & 1
        self.even >>= 1
        out ^= LF_POLY_EVEN & self.even
        out ^= LF_POLY_ODD & self.odd
        out ^= 1 if inp else 0
        ret = _filter(self.odd)
        out ^= ret & (1 if fb else 0)
        self.even |= _parity32(out) << 23
        self.even &= M32
        return ret

    def rollback_word(self, inp, fb):
        ret = 0
        for i in range(31, -1, -1):
            ret |= self._rollback_bit(_bebit(inp, i), fb) << (24 ^ i)
        return ret & M32


def prng_successor(x, n):
    x = _swapendian(x)
    for _ in range(n):
        x = ((x >> 1) | (((x >> 16) ^ (x >> 18) ^ (x >> 19) ^ (x >> 21)) << 31)) & M32
    return _swapendian(x)


def is_weak_prng_nonce(nonce):
    if nonce == 0:
        return False
    x = (nonce >> 16) & 0xFFFF
    x = ((x & 0xFF) << 8) | (x >> 8)
    for _ in range(16):
        x = ((x >> 1) | (((x ^ (x >> 2) ^ (x >> 3) ^ (x >> 5)) << 15))) & 0xFFFF
    x = ((x & 0xFF) << 8) | (x >> 8)
    return x == (nonce & 0xFFFF)


def decrypt_nt_enc(cuid, nt_enc, key):
    c = Crypto1(key)
    c.word(nt_enc ^ cuid, 1)
    return (nt_enc ^ c.rollback_word(nt_enc ^ cuid, 1)) & M32
