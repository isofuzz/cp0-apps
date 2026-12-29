// piano: a sampled grand for the CardputerZero.
//
// A compact multisample (one note every 3 semitones, A0..C8, from a real grand)
// is pitch-shifted by resampling to any played note. Up to NVOICE notes sound
// at once, each with a release tail. Space is the sustain pedal. A stereo plate
// reverb adds room sound.
//
// engine.c: sample bank, voices, resampler, reverb, limiter, piano_audio
// ui.c:     keyboard drawing + key mapping   main_sdl.c / main_cp0.c: shells
// audio.c:  miniaudio playback
#pragma once
#include <stdint.h>
#include <math.h>

#define SR      48000
#define W       320
#define H       170
#define NVOICE  16
#define NSAMP   48          // max loaded multisample zones

// UI -> engine note events
typedef struct { uint8_t on; int8_t note; uint8_t vel; } Nev;
typedef struct { Nev ev[64]; volatile unsigned head, tail; } NRing;
static inline int ring_push(NRing *r, Nev e) {     // 0 if the ring is full
    unsigned h = r->head;
    if (h - __atomic_load_n(&r->tail, __ATOMIC_ACQUIRE) >= 64) return 0;
    r->ev[h & 63] = e;
    __atomic_store_n(&r->head, h + 1, __ATOMIC_RELEASE);
    return 1;
}
static inline int ring_pop(NRing *r, Nev *e) {
    unsigned t = r->tail;
    if (t == __atomic_load_n(&r->head, __ATOMIC_ACQUIRE)) return 0;
    *e = r->ev[t & 63];
    __atomic_store_n(&r->tail, t + 1, __ATOMIC_RELEASE);
    return 1;
}

typedef struct { int16_t *pcm; int len; int root; } Zone;   // root = MIDI note it was recorded at

typedef struct Piano {
    // ---- UI -> engine ----
    NRing ev;
    int ev_overflow;                 // set by the UI when the ring was full (atomic)
    volatile int sustain;            // Space: pedal down
    volatile float reverb;           // 0..1 room amount
    volatile int octave;             // octave transpose, applied by the UI when sending notes

    // ---- sample bank (loaded at init, read-only after) ----
    Zone zone[NSAMP];
    int nzone;

    // ---- engine -> UI (display) ----
    volatile float voice_env[NVOICE];
    volatile int8_t voice_note[NVOICE];
    volatile float out_level;

    // ---- platform ----
    volatile int sys_muted, sys_vol, vol_event;
} Piano;

void piano_init(Piano *p, const char *asset_dir);
void piano_audio(Piano *p, const float *in, float *out, int frames);
void piano_note(Piano *p, int note, int on, int vel);   // thread-safe; from the UI

// ---- keys (shared with the shells) ----
enum { K_UP = 256, K_DOWN, K_LEFT, K_RIGHT, K_ESC, K_SHIFT, K_CTRL, K_ALT, K_HELP,
       K_PLAY, K_PREV, K_NEXT, K_F1, K_F10 = K_F1 + 9,
       K_TAB = 9, K_ENTER = 13, K_BKSP = 8 };

int  ui_init(const char *asset_dir);
void ui_key(Piano *p, int key, int down, int repeat);
void ui_draw(Piano *p, uint8_t *grey, double now);
int  ui_quit_requested(void);
void ui_show_help(void);
int  piano_save(Piano *p, const char *dir);
int  piano_load(Piano *p, const char *dir);
