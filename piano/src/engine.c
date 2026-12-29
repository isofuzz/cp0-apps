// piano engine: multisample bank, pitch-shifting voices with a natural release,
// a Freeverb-style stereo plate, and a soft bus limiter.
#include "piano.h"
#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// ---------------------------------------------------------------- wav load (16-bit mono/stereo -> mono)
static int16_t *load_wav(const char *path, int *len) {
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    uint8_t hdr[12]; int16_t *out = NULL; int ch = 1, bits = 16;
    if (fread(hdr, 1, 12, f) != 12 || memcmp(hdr, "RIFF", 4) || memcmp(hdr + 8, "WAVE", 4)) { fclose(f); return NULL; }
    for (;;) {
        uint8_t c[8];
        if (fread(c, 1, 8, f) != 8) break;
        uint32_t n = c[4] | c[5] << 8 | c[6] << 16 | (uint32_t)c[7] << 24;
        if (!memcmp(c, "fmt ", 4)) {
            uint8_t b[16];
            if (n < 16 || fread(b, 1, 16, f) != 16) break;
            ch = b[2] | b[3] << 8; bits = b[14] | b[15] << 8;
            fseek(f, n - 16 + (n & 1), SEEK_CUR);
        } else if (!memcmp(c, "data", 4)) {
            if (bits != 16 || ch < 1 || ch > 2) break;
            int frames = n / (2 * ch);
            int16_t *raw = malloc(n);
            if (!raw || fread(raw, 1, n, f) != n) { free(raw); break; }
            out = malloc(sizeof(int16_t) * (frames + 2));
            if (!out) { free(raw); break; }        // out of memory: skip this zone
            for (int i = 0; i < frames; i++) out[i] = ch == 1 ? raw[i] : (int16_t)((raw[2 * i] + raw[2 * i + 1]) / 2);
            out[frames] = out[frames + 1] = 0;
            free(raw);
            *len = frames;
            break;
        } else fseek(f, n + (n & 1), SEEK_CUR);
    }
    fclose(f);
    return out;
}

// ---------------------------------------------------------------- voices
typedef struct {
    int active, note;
    const Zone *z;
    double pos; float rate;
    float env; int state;          // 0 attack, 1 held, 2 release
    float gain;
    uint64_t age;
} Voice;
static Voice vc[NVOICE];
static uint64_t vclock;

static const Zone *nearest_zone(Piano *p, int note) {
    const Zone *best = NULL; int bd = 1 << 30;
    for (int i = 0; i < p->nzone; i++) {
        int d = abs(p->zone[i].root - note);
        if (d < bd) { bd = d; best = &p->zone[i]; }
    }
    return best;
}

static void note_on(Piano *p, int note, int vel) {
    const Zone *z = nearest_zone(p, note);
    if (!z || !z->pcm || z->len < 4) return;
    int slot = -1; uint64_t oldest = (uint64_t)-1;
    for (int i = 0; i < NVOICE; i++) if (!vc[i].active) { slot = i; break; }
    if (slot < 0) {                                   // steal the quietest, then oldest
        float lo = 1e9f;
        for (int i = 0; i < NVOICE; i++) {
            float s = vc[i].env - (float)(vclock - vc[i].age) * 1e-7f;
            if (s < lo) { lo = s; slot = i; }
        }
        (void)oldest;
    }
    Voice *x = &vc[slot];
    memset(x, 0, sizeof *x);
    x->active = 1; x->note = note; x->z = z;
    x->pos = 0; x->rate = powf(2.f, (note - z->root) / 12.f);
    x->env = 0.f; x->state = 0;
    x->gain = (0.35f + 0.65f * (vel / 127.f)) * 0.9f;
    x->age = ++vclock;
}

static void note_off(Piano *p, int note) {
    if (p->sustain) return;                            // pedal: let it ring, released on pedal-up
    for (int i = 0; i < NVOICE; i++)
        if (vc[i].active && vc[i].note == note && vc[i].state < 2) vc[i].state = 2;
}

static void sustain_up(void) {                         // pedal released: everything still held goes to release
    for (int i = 0; i < NVOICE; i++) if (vc[i].active && vc[i].state < 2) vc[i].state = 2;
}

void piano_note(Piano *p, int note, int on, int vel) {
    if (note < 0 || note > 127) return;
    Nev e = {(uint8_t)(on ? 1 : 0), (int8_t)note, (uint8_t)vel};
    if (!ring_push(&p->ev, e))                         // ring full: a lost note-off would
        __atomic_store_n(&p->ev_overflow, 1, __ATOMIC_RELEASE);   // ring forever, so recover
}

// After an event-ring overflow some note-off may be lost: release every voice
// that's still held (the pedal is honoured on the next pedal-up as usual).
static void overflow_recover(Piano *p) {
    if (!__atomic_exchange_n(&p->ev_overflow, 0, __ATOMIC_ACQ_REL)) return;
    for (int i = 0; i < NVOICE; i++) if (vc[i].active && vc[i].state < 2) vc[i].state = 2;
}

// ---------------------------------------------------------------- Freeverb-style stereo reverb
// 8 parallel combs + 4 series allpasses per channel (right channel detuned).
static const int CT[8] = {1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617};
static const int AT[4] = {556, 441, 341, 225};
#define SPREAD 23
#define RVSCALE 1.08843537f     // 48000 / 44100
typedef struct { float *buf; int len, p; float store; } Comb;
typedef struct { float *buf; int len, p; } Allp;
static Comb combL[8], combR[8];
static Allp apL[4], apR[4];
static float rv_feedback = 0.86f, rv_damp = 0.22f;

static void mkcomb(Comb *c, int len) { c->len = len; c->buf = calloc(len, sizeof(float)); c->p = 0; c->store = 0; }
static void mkallp(Allp *a, int len) { a->len = len; a->buf = calloc(len, sizeof(float)); a->p = 0; }
static inline float comb_run(Comb *c, float in, float fb, float damp) {
    float y = c->buf[c->p];
    c->store = y * (1.f - damp) + c->store * damp;
    c->buf[c->p] = in + c->store * fb;
    if (++c->p >= c->len) c->p = 0;
    return y;
}
static inline float allp_run(Allp *a, float in) {
    float y = a->buf[a->p];
    float out = -in + y;
    a->buf[a->p] = in + y * 0.5f;
    if (++a->p >= a->len) a->p = 0;
    return out;
}
static void reverb_init(void) {
    for (int i = 0; i < 8; i++) { mkcomb(&combL[i], (int)(CT[i] * RVSCALE)); mkcomb(&combR[i], (int)((CT[i] + SPREAD) * RVSCALE)); }
    for (int i = 0; i < 4; i++) { mkallp(&apL[i], (int)(AT[i] * RVSCALE)); mkallp(&apR[i], (int)((AT[i] + SPREAD) * RVSCALE)); }
}
static void reverb(float in, float *outL, float *outR) {
    float in2 = in * 0.13f;                            // input gain (Freeverb fixed gain)
    float l = 0, r = 0;
    for (int i = 0; i < 8; i++) { l += comb_run(&combL[i], in2, rv_feedback, rv_damp); r += comb_run(&combR[i], in2, rv_feedback, rv_damp); }
    for (int i = 0; i < 4; i++) { l = allp_run(&apL[i], l); r = allp_run(&apR[i], r); }
    *outL = l; *outR = r;
}

// ---------------------------------------------------------------- bus limiter (lookahead, from tick)
static float lk_env, lk_g = 1.f, lk_bufL[96], lk_bufR[96]; static int lk_w;
static float dcx, dcy;
static inline float fast_tanh(float x) { float x2 = x * x; return x * (27.f + x2) / (27.f + 9.f * x2); }

// ---------------------------------------------------------------- init
void piano_init(Piano *p, const char *asset_dir) {
    memset(p, 0, sizeof *p);
    p->reverb = 0.22f; p->octave = 0; p->sustain = 0;
    memset(vc, 0, sizeof vc);
    reverb_init();
    char dir[600];
    snprintf(dir, sizeof dir, "%s/piano", asset_dir);
    DIR *d = opendir(dir);
    if (d) {
        struct dirent *e;
        while ((e = readdir(d)) && p->nzone < NSAMP) {
            int root; char *dot = strrchr(e->d_name, '.');
            if (!dot || strcmp(dot, ".wav")) continue;
            if (sscanf(e->d_name, "%d", &root) != 1) continue;
            char path[800]; snprintf(path, sizeof path, "%s/%s", dir, e->d_name);
            int len = 0; int16_t *pcm = load_wav(path, &len);
            if (pcm && len > 3) { p->zone[p->nzone].pcm = pcm; p->zone[p->nzone].len = len; p->zone[p->nzone].root = root; p->nzone++; }
            else free(pcm);
        }
        closedir(d);
    }
    if (!p->nzone) fprintf(stderr, "piano: no samples in %s (run tools/make_piano.py)\n", dir);
    else fprintf(stderr, "piano: %d sample zones loaded\n", p->nzone);
}

// ---------------------------------------------------------------- audio
void piano_audio(Piano *p, const float *in, float *out, int frames) {
    (void)in;
    Nev e;
    while (ring_pop(&p->ev, &e)) {
        if (e.on) note_on(p, e.note, e.vel ? e.vel : 100);
        else note_off(p, e.note);
    }
    overflow_recover(p);
    static int last_sus = 0;
    if (!p->sustain && last_sus) sustain_up();
    last_sus = p->sustain;

    const float atk_inc = 1.f / (0.004f * SR);          // ~4 ms attack (click-free)
    const float rel_coef = expf(-6.9078f / (0.30f * SR)); // ~300 ms release t60
    float wet = p->reverb;

    for (int i = 0; i < frames; i++) {
        float mix = 0.f;
        for (int v = 0; v < NVOICE; v++) {
            Voice *x = &vc[v];
            if (!x->active) continue;
            int idx = (int)x->pos;
            if (idx + 1 >= x->z->len) { x->active = 0; continue; }
            float fr = (float)(x->pos - idx);
            float s = (x->z->pcm[idx] + (x->z->pcm[idx + 1] - x->z->pcm[idx]) * fr) * (1.f / 32768.f);
            if (x->state == 0) { x->env += atk_inc; if (x->env >= 1.f) { x->env = 1.f; x->state = 1; } }
            else if (x->state == 2) { x->env *= rel_coef; if (x->env < 1e-4f) { x->active = 0; continue; } }
            mix += s * x->env * x->gain;
            x->pos += x->rate;
        }
        float rl, rr; reverb(mix, &rl, &rr);
        float l = mix + wet * rl, r = mix + wet * rr;
        // dc block (mono component) + gentle drive
        float m = (l + r) * 0.5f;
        float y = m - dcx + 0.9995f * dcy; dcx = m; dcy = y;
        float corr = y - m; l += corr; r += corr;
        l = fast_tanh(l * 0.9f); r = fast_tanh(r * 0.9f);
        // lookahead limiter
        const float ceil = 0.9f;
        float a = fmaxf(fabsf(l), fabsf(r));
        lk_env = a > lk_env ? a : lk_env * 0.99974f;
        float gt = lk_env > ceil ? ceil / lk_env : 1.f;
        lk_g += (gt - lk_g) * (gt < lk_g ? 0.06f : 0.0006f);
        float dL = lk_bufL[lk_w], dR = lk_bufR[lk_w];
        lk_bufL[lk_w] = l; lk_bufR[lk_w] = r; lk_w = (lk_w + 1) % 96;
        l = dL * lk_g; r = dR * lk_g;
        if (!isfinite(l) || !isfinite(r)) { l = r = 0; lk_env = 0; lk_g = 1; memset(lk_bufL, 0, sizeof lk_bufL); memset(lk_bufR, 0, sizeof lk_bufR); for (int v = 0; v < NVOICE; v++) vc[v].active = 0; }
        out[i * 2] = l; out[i * 2 + 1] = r;
        p->out_level = p->out_level * 0.999f + fabsf(l) * 0.001f;
    }
    for (int v = 0; v < NVOICE; v++) {
        p->voice_env[v] = vc[v].active ? vc[v].env : 0.f;
        p->voice_note[v] = vc[v].active ? (int8_t)vc[v].note : -1;
    }
}

// ---------------------------------------------------------------- persistence (octave + reverb)
int piano_save(Piano *p, const char *dir) {
    char path[600]; snprintf(path, sizeof path, "%s/state", dir);
    FILE *f = fopen(path, "w"); if (!f) return -1;
    fprintf(f, "octave %d\nreverb %.3f\n", p->octave, p->reverb);
    fclose(f); return 0;
}
int piano_load(Piano *p, const char *dir) {
    char path[600]; snprintf(path, sizeof path, "%s/state", dir);
    FILE *f = fopen(path, "r"); if (!f) return -1;
    char k[32]; float v;
    while (fscanf(f, "%31s %f", k, &v) == 2) {
        if (!strcmp(k, "octave")) p->octave = (int)v;
        else if (!strcmp(k, "reverb")) p->reverb = v;
    }
    fclose(f); return 0;
}
