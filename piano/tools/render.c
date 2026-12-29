// Offline render: play a short musical phrase and write a stereo 48k WAV so the
// piano can be auditioned without the device.
//   cc -O2 -std=gnu11 tools/render.c src/engine.c -o build/prender -lm
//   build/prender out.wav
#include "../src/piano.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static Piano P;

typedef struct { double t; int note, on; } Ev;
static Ev evs[256]; static int nev;
static void add(double t, int note, int on) { evs[nev++] = (Ev){t, note, on}; }
static void chord(double t, double dur, const int *n, int c) { for (int i = 0; i < c; i++) { add(t, n[i], 1); add(t + dur, n[i], 0); } }

int main(int argc, char **argv) {
    const char *out = argc > 1 ? argv[1] : "build/prender.wav";
    piano_init(&P, "assets");
    P.reverb = argc > 2 ? (float)atof(argv[2]) : 0.25f; P.sustain = 1;

    // rising arpeggio that accumulates into a chord (pedal down)
    int arp[] = {48, 55, 60, 64, 67, 72, 76, 79};
    for (int i = 0; i < 8; i++) add(0.12 + i * 0.16, arp[i], 1);
    for (int i = 0; i < 8; i++) add(2.2, arp[i], 0);           // lift together
    // a simple progression: C  Am  F  G  (triads with octave bass)
    int C[] = {48, 60, 64, 67}, Am[] = {45, 57, 60, 64}, F[] = {41, 60, 65, 69}, G[] = {43, 59, 62, 67};
    chord(2.6, 1.3, C, 4); chord(3.9, 1.3, Am, 4); chord(5.2, 1.3, F, 4); chord(6.5, 1.8, G, 4);

    double total = 9.0;
    int frames = (int)(total * SR);
    float *lr = calloc(frames * 2, sizeof *lr);
    int block = 480, ei = 0;
    for (int off = 0; off < frames; off += block) {
        double t = (double)off / SR;
        while (ei < nev && evs[ei].t <= t) { piano_note(&P, evs[ei].note, evs[ei].on, 100); ei++; }
        int n = off + block <= frames ? block : frames - off;
        piano_audio(&P, NULL, lr + off * 2, n);
    }
    // write wav
    FILE *f = fopen(out, "wb");
    uint32_t data = frames * 2 * 2, riff = 36 + data;
    uint8_t h[44] = {'R','I','F','F',0,0,0,0,'W','A','V','E','f','m','t',' ',16,0,0,0,1,0,2,0,
        SR&255,(SR>>8)&255,(SR>>16)&255,0,(SR*4)&255,((SR*4)>>8)&255,((SR*4)>>16)&255,0,4,0,16,0,'d','a','t','a'};
    for (int i = 0; i < 4; i++) { h[4+i] = (riff>>(8*i))&255; h[40+i] = (data>>(8*i))&255; }
    fwrite(h, 1, 44, f);
    for (int i = 0; i < frames * 2; i++) { float v = lr[i] * 32767.f; int16_t s = v > 32767 ? 32767 : v < -32768 ? -32768 : (int16_t)v; fwrite(&s, 2, 1, f); }
    fclose(f);
    fprintf(stderr, "wrote %s (%.1fs, %d zones)\n", out, total, P.nzone);
    return 0;
}
