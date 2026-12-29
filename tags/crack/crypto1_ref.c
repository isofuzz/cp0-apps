// SPDX-License-Identifier: GPL-2.0-or-later
// GPL-2.0-or-later, NOT the MIT licence of the rest of cp0-apps (see LICENSE in
// this directory). Standalone reference harness built from Flipper's
// lib/nfc/helpers/crypto1.c (itself ported from Proxmark3). Reads op lines on
// stdin, prints results in hex. Used only to validate the Python port bit-for-bit.
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define FURI_BIT(x, n) (((x) >> (n)) & 1)
#define FURI_SWAP(x, y)      \
    do {                     \
        typeof(x) t = (x);   \
        (x) = (y);           \
        (y) = t;             \
    } while(0)
#define SWAPENDIAN(x) \
    ((x) = ((x) >> 8 & 0xff00ff) | ((x) & 0xff00ff) << 8, (x) = (x) >> 16 | (x) << 16)
#define LF_POLY_ODD  (0x29CE5C)
#define LF_POLY_EVEN (0x870804)
#define BEBIT(x, n)  FURI_BIT(x, (n) ^ 24)

typedef struct {
    uint32_t odd;
    uint32_t even;
} Crypto1;

static uint8_t even_parity32(uint32_t data) {
    return __builtin_parity(data) & 0xFF;
}
// Flipper's nfc_util_odd_parity8 uses a 256-entry table == !even_parity(byte).
static uint8_t odd_parity8(uint8_t d) { return (!__builtin_parity(d)) & 0xFF; }

static void crypto1_init(Crypto1* c, uint64_t key) {
    c->even = 0; c->odd = 0;
    for(int8_t i = 47; i > 0; i -= 2) {
        c->odd = c->odd << 1 | FURI_BIT(key, (i - 1) ^ 7);
        c->even = c->even << 1 | FURI_BIT(key, i ^ 7);
    }
}
static uint32_t crypto1_filter(uint32_t in) {
    uint32_t out = 0;
    out = 0xf22c0 >> (in & 0xf) & 16;
    out |= 0x6c9c0 >> (in >> 4 & 0xf) & 8;
    out |= 0x3c8b0 >> (in >> 8 & 0xf) & 4;
    out |= 0x1e458 >> (in >> 12 & 0xf) & 2;
    out |= 0x0d938 >> (in >> 16 & 0xf) & 1;
    return FURI_BIT(0xEC57E80A, out);
}
static uint8_t crypto1_bit(Crypto1* c, uint8_t in, int is_encrypted) {
    uint8_t out = crypto1_filter(c->odd);
    uint32_t feed = out & (!!is_encrypted);
    feed ^= !!in;
    feed ^= LF_POLY_ODD & c->odd;
    feed ^= LF_POLY_EVEN & c->even;
    c->even = c->even << 1 | (even_parity32(feed));
    FURI_SWAP(c->odd, c->even);
    return out;
}
static uint8_t crypto1_byte(Crypto1* c, uint8_t in, int is_encrypted) {
    uint8_t out = 0;
    for(uint8_t i = 0; i < 8; i++) out |= crypto1_bit(c, FURI_BIT(in, i), is_encrypted) << i;
    return out;
}
static uint32_t crypto1_word(Crypto1* c, uint32_t in, int is_encrypted) {
    uint32_t out = 0;
    for(uint8_t i = 0; i < 32; i++)
        out |= (uint32_t)crypto1_bit(c, BEBIT(in, i), is_encrypted) << (24 ^ i);
    return out;
}
static uint32_t crypto1_prng_successor(uint32_t x, uint32_t n) {
    SWAPENDIAN(x);
    while(n--) x = x >> 1 | (x >> 16 ^ x >> 18 ^ x >> 19 ^ x >> 21) << 31;
    return SWAPENDIAN(x);
}
static uint8_t lfsr_rollback_bit(Crypto1* c, uint32_t in, int fb) {
    int out; uint8_t ret; uint32_t t;
    c->odd &= 0xffffff;
    t = c->odd; c->odd = c->even; c->even = t;
    out = c->even & 1;
    out ^= LF_POLY_EVEN & (c->even >>= 1);
    out ^= LF_POLY_ODD & c->odd;
    out ^= !!in;
    out ^= (ret = crypto1_filter(c->odd)) & (!!fb);
    c->even |= (even_parity32(out)) << 23;
    return ret;
}
static uint32_t crypto1_lfsr_rollback_word(Crypto1* c, uint32_t in, int fb) {
    uint32_t ret = 0;
    for(int i = 31; i >= 0; i--) ret |= lfsr_rollback_bit(c, BEBIT(in, i), fb) << (24 ^ i);
    return ret;
}
static int is_weak_prng_nonce(uint32_t nonce) {
    if(nonce == 0) return 0;
    uint16_t x = nonce >> 16;
    x = (x & 0xff) << 8 | x >> 8;
    for(uint8_t i = 0; i < 16; i++) x = x >> 1 | (x ^ x >> 2 ^ x >> 3 ^ x >> 5) << 15;
    x = (x & 0xff) << 8 | x >> 8;
    return x == (nonce & 0xFFFF);
}
static uint32_t decrypt_nt_enc(uint32_t cuid, uint32_t nt_enc, uint64_t key) {
    Crypto1 c; crypto1_init(&c, key);
    crypto1_word(&c, nt_enc ^ cuid, 1);
    return nt_enc ^ crypto1_lfsr_rollback_word(&c, nt_enc ^ cuid, 1);
}

int main(void) {
    char op[32];
    while(scanf("%31s", op) == 1) {
        if(!strcmp(op, "succ")) {
            uint32_t x, n; scanf("%x %x", &x, &n);
            printf("%08x\n", crypto1_prng_successor(x, n));
        } else if(!strcmp(op, "weak")) {
            uint32_t x; scanf("%x", &x);
            printf("%d\n", is_weak_prng_nonce(x));
        } else if(!strcmp(op, "word")) {
            unsigned long long key; uint32_t in, enc;
            scanf("%llx %x %x", &key, &in, &enc);
            Crypto1 c; crypto1_init(&c, key);
            uint32_t out = crypto1_word(&c, in, enc);
            printf("%08x %08x %08x\n", out, c.odd, c.even);
        } else if(!strcmp(op, "roll")) {
            unsigned long long key; uint32_t pre, preenc, in, fb;
            scanf("%llx %x %x %x %x", &key, &pre, &preenc, &in, &fb);
            Crypto1 c; crypto1_init(&c, key);
            crypto1_word(&c, pre, preenc);
            uint32_t out = crypto1_lfsr_rollback_word(&c, in, fb);
            printf("%08x %08x %08x\n", out, c.odd, c.even);
        } else if(!strcmp(op, "ntenc")) {
            uint32_t cuid, ntenc; unsigned long long key;
            scanf("%x %x %llx", &cuid, &ntenc, &key);
            printf("%08x\n", decrypt_nt_enc(cuid, ntenc, key));
        } else {
            printf("ERR\n");
        }
    }
    return 0;
}
