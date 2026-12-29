// Nested-attack key-recovery solver: wraps Proxmark3's crapto1.
// Reads commands on stdin, prints candidate keys. Used by the recovery engine.
//
//   rec <uid8> <nt8> <ntenc8>
//       All candidate keys for one (nt, ntenc) nonce, then "END <count>".
//
//   isect <uid8>                         (then, one per line:)
//     a <nt8> <ntenc8>   ...             session-A parity-valid probes
//     b <nt8> <ntenc8>   ...             session-B parity-valid probes
//     go
//       Keys consistent with both sessions (set-A and set-B), then "END <count>".
//       Each session's set is the union of lfsr_recovery32 candidates over its
//       probes (the real nt is one of them); the intersection isolates the key.
//       Generation, sort, dedup and intersect all happen here in C, so Python
//       only ships the handful of nonces and reads back a tiny result.
//
// The math mirrors mfoc.c: Ks1 = ntenc ^ nt ; lfsr_recovery32(Ks1, nt^uid) ;
// rollback(nt^uid) ; crypto1_get_lfsr -> candidate key.
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "crapto1.h"

typedef struct { uint32_t nt, ntenc; } probe_t;

static int cmp64(const void *a, const void *b) {
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return (x > y) - (x < y);
}

// All candidate keys over a group of probes, as a sorted, de-duplicated array.
static uint64_t *gen_set(uint32_t uid, probe_t *pr, int n, size_t *out_len) {
    uint64_t *buf = NULL;
    size_t cap = 0, len = 0;
    for (int i = 0; i < n; i++) {
        uint32_t ks1 = pr[i].ntenc ^ pr[i].nt;
        uint32_t in = pr[i].nt ^ uid;
        struct Crypto1State *s = lfsr_recovery32(ks1, in), *t;
        for (t = s; t->odd | t->even; ++t) {
            lfsr_rollback_word(t, in, 0);
            uint64_t key = 0;
            crypto1_get_lfsr(t, &key);
            if (len == cap) {
                cap = cap ? cap * 2 : 1 << 16;
                buf = (uint64_t *)realloc(buf, cap * sizeof(uint64_t));
                if (!buf) { perror("realloc"); exit(1); }
            }
            buf[len++] = key;
        }
        free(s);
    }
    if (len > 1) {
        qsort(buf, len, sizeof(uint64_t), cmp64);
        size_t w = 1;
        for (size_t r = 1; r < len; r++)
            if (buf[r] != buf[w - 1]) buf[w++] = buf[r];
        len = w;
    }
    *out_len = len;
    return buf;
}

int main(void) {
    char op[16];
    while (scanf("%15s", op) == 1) {
        if (!strcmp(op, "rec")) {
            uint32_t uid, nt, ntenc;
            if (scanf("%x %x %x", &uid, &nt, &ntenc) != 3) break;
            probe_t p = { nt, ntenc };
            size_t len = 0;
            uint64_t *set = gen_set(uid, &p, 1, &len);
            for (size_t i = 0; i < len; i++)
                printf("%012llx\n", (unsigned long long)set[i]);
            free(set);
            printf("END %zu\n", len);
            fflush(stdout);
        } else if (!strcmp(op, "isect")) {
            uint32_t uid;
            if (scanf("%x", &uid) != 1) break;
            probe_t *a = NULL, *b = NULL;
            int na = 0, nb = 0, ca = 0, cb = 0;
            char tok[16];
            while (scanf("%15s", tok) == 1 && strcmp(tok, "go")) {
                uint32_t nt, ntenc;
                if (scanf("%x %x", &nt, &ntenc) != 2) break;
                if (!strcmp(tok, "a")) {
                    if (na == ca) { ca = ca ? ca * 2 : 8; a = realloc(a, ca * sizeof(probe_t)); }
                    a[na].nt = nt; a[na].ntenc = ntenc; na++;
                } else if (!strcmp(tok, "b")) {
                    if (nb == cb) { cb = cb ? cb * 2 : 8; b = realloc(b, cb * sizeof(probe_t)); }
                    b[nb].nt = nt; b[nb].ntenc = ntenc; nb++;
                }
            }
            size_t la = 0, lb = 0;
            uint64_t *sa = gen_set(uid, a, na, &la);
            uint64_t *sb = gen_set(uid, b, nb, &lb);
            // intersect two sorted arrays
            size_t i = 0, j = 0, cnt = 0;
            while (i < la && j < lb) {
                if (sa[i] < sb[j]) i++;
                else if (sa[i] > sb[j]) j++;
                else { printf("%012llx\n", (unsigned long long)sa[i]); i++; j++; cnt++; }
            }
            free(sa); free(sb); free(a); free(b);
            printf("END %zu\n", cnt);
            fflush(stdout);
        } else {
            printf("ERR\n");
            fflush(stdout);
        }
    }
    return 0;
}
