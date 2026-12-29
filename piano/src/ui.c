// piano UI: a monochrome keyboard. Letter keys play notes (Ableton
// "musical typing" layout), Space is the sustain pedal, arrows shift octave /
// reverb. Drawing is 8-bit grey into the shared framebuffer.
#include "piano.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define STB_TRUETYPE_IMPLEMENTATION
#include "../third_party/stb_truetype.h"

static uint8_t *cv;                       // current draw target (the grey framebuffer)

// ---------------------------------------------------------------- fonts
typedef struct { uint8_t *bmp; int w, h, xo, yo, adv; } Glyph;
typedef struct { Glyph g[96]; int ascent; } Font;
enum { F_LABEL, F_VAL, F_BIG, F_COUNT };
static Font fonts[F_COUNT];

static int bake(Font *f, const unsigned char *ttf, float px_h) {
    stbtt_fontinfo info;
    if (!stbtt_InitFont(&info, ttf, stbtt_GetFontOffsetForIndex(ttf, 0))) return -1;
    float sc = stbtt_ScaleForPixelHeight(&info, px_h);
    int asc, desc, gap; stbtt_GetFontVMetrics(&info, &asc, &desc, &gap);
    f->ascent = (int)lroundf(asc * sc);
    for (int c = 32; c < 128; c++) {
        Glyph *g = &f->g[c - 32];
        int adv, lsb; stbtt_GetCodepointHMetrics(&info, c, &adv, &lsb);
        g->adv = (int)lroundf(adv * sc);
        g->bmp = stbtt_GetCodepointBitmap(&info, sc, sc, c, &g->w, &g->h, &g->xo, &g->yo);
    }
    return 0;
}
static unsigned char *slurp(const char *path) {
    FILE *f = fopen(path, "rb"); if (!f) return NULL;
    fseek(f, 0, SEEK_END); long n = ftell(f); fseek(f, 0, SEEK_SET);
    unsigned char *b = malloc(n);
    if (fread(b, 1, n, f) != (size_t)n) { free(b); b = NULL; }
    fclose(f); return b;
}
static int text(int font, int x, int y, const char *s, int v) {
    Font *f = &fonts[font]; int x0 = x;
    for (; *s; s++) {
        int c = (unsigned char)*s; if (c < 32 || c > 127) c = '?';
        Glyph *g = &f->g[c - 32];
        for (int j = 0; j < g->h; j++) for (int i = 0; i < g->w; i++) {
            int a = g->bmp[j * g->w + i]; if (!a) continue;
            int X = x + g->xo + i, Y = y + f->ascent + g->yo + j;
            if ((unsigned)X >= W || (unsigned)Y >= H) continue;
            uint8_t *d = &cv[Y * W + X];
            *d = (uint8_t)(*d + ((v - *d) * a) / 255);
        }
        x += g->adv;
    }
    return x - x0;
}
static int text_w(int font, const char *s) {
    int w = 0; for (; *s; s++) { int c = (unsigned char)*s; if (c < 32 || c > 127) c = '?'; w += fonts[font].g[c - 32].adv; } return w;
}

// ---------------------------------------------------------------- draw prims
static void fill(int x, int y, int w, int h, int v) {
    if (x < 0) { w += x; x = 0; } if (y < 0) { h += y; y = 0; }
    if (x + w > W) w = W - x; if (y + h > H) h = H - y;
    for (int j = 0; j < h; j++) { uint8_t *d = cv + (y + j) * W + x; for (int i = 0; i < w; i++) d[i] = (uint8_t)v; }
}
static void frame(int x, int y, int w, int h, int v) {
    fill(x, y, w, 1, v); fill(x, y + h - 1, w, 1, v);
    fill(x, y, 1, h, v); fill(x + w - 1, y, 1, h, v);
}

// ---------------------------------------------------------------- keys -> notes
// Ableton "musical typing": home row = white keys, row above = black keys.
static int semi_of(int key) {
    switch (key) {
    case 'a': return 0;  case 'w': return 1;  case 's': return 2;  case 'e': return 3;
    case 'd': return 4;  case 'f': return 5;  case 't': return 6;  case 'g': return 7;
    case 'y': return 8;  case 'h': return 9;  case 'u': return 10; case 'j': return 11;
    case 'k': return 12; case 'o': return 13; case 'l': return 14; case 'p': return 15;
    case ';': return 16;
    }
    return -1;
}
#define BASE0 60                              // 'a' with octave 0 = middle C
static int quit, help, first = 1;
static uint8_t held[128];                     // notes the UI currently holds (for highlight)
static int16_t key_note[256];                 // note each physical key started, +1 (0 = none)

int ui_quit_requested(void) { return quit; }
void ui_show_help(void) { help = 1; first = 1; }

void ui_key(Piano *p, int key, int down, int repeat) {
    if (key == K_ESC) {                       // act on the press only: the release must not
        if (!down || repeat) return;          // quit right after esc closed the help
        if (help) { help = 0; return; }
        quit = 1; return;
    }
    if (key == K_HELP || key == '?' || key == '/') { if (down && !repeat) help = !help; return; }
    if (help && down && !repeat) { help = 0; }    // any key dismisses help

    if (key == ' ') { p->sustain = down ? 1 : 0; return; }   // sustain pedal

    if (key == K_LEFT)  { if (down) { if (p->octave > -3) p->octave--; } return; }
    if (key == K_RIGHT) { if (down) { if (p->octave <  3) p->octave++; } return; }
    if (key == K_DOWN)  { if (down) { p->reverb -= 0.05f; if (p->reverb < 0) p->reverb = 0; } return; }
    if (key == K_UP)    { if (down) { p->reverb += 0.05f; if (p->reverb > 0.6f) p->reverb = 0.6f; } return; }

    int semi = semi_of(key);
    if (semi < 0 || key < 0 || key > 255) return;
    if (down) {
        if (repeat || key_note[key]) return;      // ignore autorepeat / key already down
        int note = BASE0 + 12 * p->octave + semi;
        if (note < 0 || note > 127 || held[note]) return;   // another key holds this note
        held[note] = 1; key_note[key] = (int16_t)(note + 1);
        piano_note(p, note, 1, 100);
    } else {
        // release the note this key started, even if the octave changed since
        int note = key_note[key] - 1;
        if (note < 0) return;
        key_note[key] = 0; held[note] = 0;
        piano_note(p, note, 0, 0);
    }
}

// ---------------------------------------------------------------- keyboard graphic
static const int WHITE_SEMI[7] = {0, 2, 4, 5, 7, 9, 11};
static int is_sounding(Piano *p, int note) {
    for (int v = 0; v < NVOICE; v++) if (p->voice_note[v] == note && p->voice_env[v] > 0.06f) return 1;
    return 0;
}

#define NWHITE 15                              // just over two octaves on screen
static void draw_keyboard(Piano *p) {
    int x0 = 6, y0 = 58, kw = (W - 12) / NWHITE, kh = H - y0 - 8;
    int base = BASE0 + 12 * p->octave;
    // white keys
    for (int i = 0; i < NWHITE; i++) {
        int oct = i / 7, deg = i % 7;
        int note = base + oct * 12 + WHITE_SEMI[deg];
        int x = x0 + i * kw;
        int on = is_sounding(p, note);
        fill(x, y0, kw - 1, kh, on ? 230 : 18);
        frame(x, y0, kw - 1, kh, 110);
        if (deg == 0) {                                   // mark each C
            char lab[8]; snprintf(lab, sizeof lab, "C%d", 4 + p->octave + oct);
            text(F_LABEL, x + 3, y0 + kh - 14, lab, on ? 20 : 90);
        }
    }
    // black keys (between whites, not after E or B)
    for (int i = 0; i < NWHITE; i++) {
        int deg = i % 7;
        if (deg == 2 || deg == 6) continue;               // no black after E(deg2) or B(deg6)
        int oct = i / 7;
        int semi = WHITE_SEMI[deg] + 1;
        int note = base + oct * 12 + semi;
        int x = x0 + i * kw + (kw * 2 / 3);
        int bw = kw * 2 / 3, bh = kh * 3 / 5;
        int on = is_sounding(p, note);
        fill(x, y0, bw, bh, on ? 255 : 0);
        frame(x, y0, bw, bh, on ? 255 : 150);
    }
}

// ---------------------------------------------------------------- help overlay
static void draw_help(void) {
    fill(0, 0, W, H, 0);
    int y = 10;
    text(F_BIG, 10, y, "piano", 230); y += 36;
    const char *lines[] = {
        "letter keys = notes (home row + row above)",
        "a s d f g h j k l ;   white keys  (C D E ...)",
        "w e  t y u  o p       black keys  (sharps)",
        "SPACE  sustain pedal (hold)",
        "left / right  octave down / up",
        "up / down     more / less room",
        "?  this help      esc  quit",
    };
    for (unsigned i = 0; i < sizeof lines / sizeof *lines; i++) { text(F_VAL, 12, y, lines[i], 170); y += 16; }
}

// ---------------------------------------------------------------- top bar
static void draw_header(Piano *p) {
    text(F_LABEL, 6, 4, "piano", 220);
    char s[64];
    int nv = 0; for (int v = 0; v < NVOICE; v++) if (p->voice_note[v] >= 0) nv++;
    snprintf(s, sizeof s, "oct %+d", p->octave); text(F_LABEL, 120, 4, s, 150);
    snprintf(s, sizeof s, "room %d%%", (int)(p->reverb / 0.6f * 100)); text(F_LABEL, 185, 4, s, 150);
    snprintf(s, sizeof s, "%s", p->sustain ? "PEDAL" : ""); text(F_LABEL, W - 6 - text_w(F_LABEL, "PEDAL"), 4, s, p->sustain ? 230 : 0);
    (void)nv;
    // a thin level meter
    int lw = (int)(p->out_level * 6.f * 140); if (lw > 140) lw = 140;
    fill(6, 20, 140, 2, 40); fill(6, 20, lw, 2, 180);
    fill(0, 26, W, 1, 60);
}

int ui_init(const char *asset_dir) {
    char p[600];
    snprintf(p, sizeof p, "%s/JetBrainsMono-Regular.ttf", asset_dir); unsigned char *reg = slurp(p);
    snprintf(p, sizeof p, "%s/JetBrainsMono-Bold.ttf", asset_dir); unsigned char *bold = slurp(p);
    if (!reg || !bold) { fprintf(stderr, "piano: fonts not found in %s\n", asset_dir); return -1; }
    bake(&fonts[F_LABEL], bold, 12.f);
    bake(&fonts[F_VAL], reg, 13.f);
    bake(&fonts[F_BIG], bold, 30.f);
    return 0;
}

void ui_draw(Piano *p, uint8_t *grey, double now) {
    (void)now; cv = grey;
    memset(grey, 0, W * H);
    if (help) { draw_help(); return; }
    draw_header(p);
    draw_keyboard(p);
}
