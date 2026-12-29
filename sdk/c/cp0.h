// cp0.h: single-header toolkit for fast CardputerZero apps in C (games, emulators, audio).
// For menus/network/text-heavy apps prefer the Python toolkit (import cp0).
//
//   #define CP0_IMPLEMENTATION      // in exactly one .c file
//   #include "cp0.h"
//   int main(void) {
//       if (cp0_init("demo")) return 1;
//       while (cp0_running()) {
//           int k; while ((k = cp0_key())) if (k == CP0_ENTER) ...;
//           if (cp0_held(CP0_LEFT)) x--;            // held state, for games
//           cp0_clear(CP0_BLACK);
//           cp0_text(8, 8, "hello", CP0_WHITE, 1);
//           cp0_present();
//           cp0_frame_wait(30);                     // cap at 30 fps
//       }
//       cp0_close();
//   }
//   build: cc -O2 -o app main.c -lm  (+ -lpulse-simple -lpulse for cp0_audio_*)
//
// Screen 320x170 RGB565 in cp0_fb[y][x]. Keys: ASCII for letters/digits/space and
// Sym-layer punctuation, CP0_* for the rest. Esc quits by default (cp0_esc_quits = 0 to
// handle it yourself; holding Esc 0.5 s always quits). Fn volume/mute/brightness keys
// are handled for you. The keyboard is shared, never grabbed.
//
// Headless test (no screen): CP0_HEADLESS=1 CP0_KEYS="down enter wait:1 esc" ./app
// saves the last frame to CP0_SHOT (default /tmp/cp0-<name>.ppm); CP0_TIMEOUT (s) ends it.
#pragma once
#include <stdint.h>

#define CP0_W 320
#define CP0_H 170
enum {
    CP0_ENTER = 13, CP0_DEL = 8, CP0_TAB = 9, CP0_ESC = 27, CP0_SPACE = ' ',
    CP0_UP = 256, CP0_DOWN, CP0_LEFT, CP0_RIGHT, CP0_SHIFT, CP0_CTRL, CP0_ALT,
    CP0_HOME, CP0_END, CP0_PAGEUP, CP0_PAGEDOWN, CP0_INSERT, CP0_DELETE, CP0_HELP,
    CP0_PLAY, CP0_PREV, CP0_NEXT,
    CP0_F1, CP0_F12 = CP0_F1 + 11, CP0_NKEYS
};
#define CP0_RGB(r, g, b) ((uint16_t)((((r) >> 3) << 11) | (((g) >> 2) << 5) | ((b) >> 3)))
#define CP0_BLACK 0x0000
#define CP0_WHITE 0xFFFF
#define CP0_DIM   CP0_RGB(90, 90, 90)
#define CP0_MID   CP0_RGB(160, 160, 160)
#define CP0_ACCENT CP0_RGB(255, 214, 10)

extern uint16_t cp0_fb[CP0_H][CP0_W];
extern int cp0_esc_quits;

int    cp0_init(const char *name);        // 0 ok
int    cp0_running(void);
void   cp0_quit(void);
void   cp0_close(void);                   // waits for keys to be released, restores
void   cp0_present(void);
int    cp0_key(void);                     // next key press (0 = none); also tracks held keys
int    cp0_key_shift(void);               // shift held during the last cp0_key() press
int    cp0_held(int key);
double cp0_time(void);
void   cp0_frame_wait(int fps);
void   cp0_clear(uint16_t c);
void   cp0_rect(int x, int y, int w, int h, uint16_t c);
int    cp0_text(int x, int y, const char *s, uint16_t c, int scale);   // returns width px
// Copy an RGB565 image scaled to fit the screen (nearest, aspect kept, centred).
void   cp0_blit_fit(const uint16_t *src, int sw, int sh);
void   cp0_blit(const uint16_t *src, int sw, int sh, int x, int y, int scale);
// Audio through PipeWire (link -lpulse-simple -lpulse). Interleaved float32.
int    cp0_audio_open(int rate, int channels);
int    cp0_audio_write(const float *frames, int nframes);   // blocks while the buffer is full
void   cp0_audio_close(void);

#ifdef CP0_IMPLEMENTATION
#include "cp0_font.h"
#include <dirent.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <linux/input.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

uint16_t cp0_fb[CP0_H][CP0_W];
int cp0_esc_quits = 1;
static volatile sig_atomic_t cp0__stop;
static int cp0__headless, cp0__kfd = -1, cp0__stride, cp0__bpp, cp0__xoff, cp0__yoff, cp0__shift, cp0__last_shift;
static uint8_t *cp0__mem;
static size_t cp0__size;
static char cp0__name[64];
static uint8_t cp0__held[CP0_NKEYS];
static double cp0__esc_at = -1, cp0__t0, cp0__next_frame, cp0__next_script;
static char cp0__script[1024], *cp0__scr;
static int cp0__q[64], cp0__qh, cp0__qt;

static void cp0__sig(int s) { (void)s; cp0__stop = 1; }
double cp0_time(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
int cp0_running(void) { return !cp0__stop; }
void cp0_quit(void) { cp0__stop = 1; }
int cp0_held(int k) { return k > 0 && k < CP0_NKEYS && cp0__held[k]; }
int cp0_key_shift(void) { return cp0__last_shift; }

static int cp0__map(int code) {
    static const char *row = "qwertyuiop\0\0\0\0asdfghjkl\0\0\0\0\0\0zxcvbnm";
    if (code >= KEY_Q && code <= KEY_M && row[code - KEY_Q]) return row[code - KEY_Q];
    if (code >= KEY_1 && code <= KEY_9) return '1' + code - KEY_1;
    if (code >= KEY_F1 && code <= KEY_F10) return CP0_F1 + code - KEY_F1;
    switch (code) {
    case KEY_0: return '0'; case KEY_ENTER: case KEY_KPENTER: return CP0_ENTER; case KEY_BACKSPACE: return CP0_DEL;
    case KEY_TAB: return CP0_TAB; case KEY_ESC: return CP0_ESC; case KEY_SPACE: return ' ';
    case KEY_UP: return CP0_UP; case KEY_DOWN: return CP0_DOWN; case KEY_LEFT: return CP0_LEFT; case KEY_RIGHT: return CP0_RIGHT;
    case KEY_LEFTSHIFT: case KEY_RIGHTSHIFT: return CP0_SHIFT; case KEY_LEFTCTRL: case KEY_RIGHTCTRL: return CP0_CTRL;
    case KEY_LEFTALT: case KEY_RIGHTALT: return CP0_ALT; case KEY_HOME: return CP0_HOME; case KEY_END: return CP0_END;
    case KEY_PAGEUP: return CP0_PAGEUP; case KEY_PAGEDOWN: return CP0_PAGEDOWN; case KEY_INSERT: return CP0_INSERT;
    case KEY_DELETE: return CP0_DELETE; case KEY_HELP: return CP0_HELP; case KEY_PLAYPAUSE: return CP0_PLAY;
    case KEY_PREVIOUSSONG: return CP0_PREV; case KEY_NEXTSONG: return CP0_NEXT; case KEY_F11: return CP0_F1 + 10; case KEY_F12: return CP0_F1 + 11;
    // Sym layer: the CardputerZero sends custom codes for punctuation
    case 55: return '~'; case 69: return '`'; case 70: return '_'; case 71: return '-'; case 72: return '+'; case 73: return '=';
    case 74: return '['; case 75: return ']'; case 76: return '{'; case 77: return '}'; case 79: return ';'; case 80: return ':';
    case 81: return '\''; case 82: return '"'; case 83: return '<'; case 85: return '>'; case 86: return '\\'; case 89: return '|';
    case 90: return ','; case 91: return '.'; case 92: return '/'; case 93: return '?';
    }
    return 0;
}

/* Fire-and-forget shell command. Double fork: the grandchild is adopted by init, so
   the SDK never leaves zombies and never needs SIGCHLD ignored (which would stop the
   app from waiting on its own children). */
static void cp0__sh(const char *cmd) {
    pid_t p = fork();
    if (p == 0) {
        if (fork() == 0) { execl("/bin/sh", "sh", "-c", cmd, (char *)0); _exit(127); }
        _exit(0);
    }
    if (p > 0) waitpid(p, NULL, 0);
}
static void cp0__bright(int d) {
    const char *p = "/sys/class/backlight/backlight/brightness"; FILE *f = fopen(p, "r"); int v = 50;
    if (f) { if (fscanf(f, "%d", &v) != 1) v = 50; fclose(f); }
    v += d; if (v < 5) v = 5; if (v > 100) v = 100;
    if ((f = fopen(p, "w"))) { fprintf(f, "%d\n", v); fclose(f); }
}
static void cp0__push(int k) { int n = (cp0__qt + 1) % 64; if (n != cp0__qh) { cp0__q[cp0__qt] = k; cp0__qt = n; } }

static int cp0__tb(const unsigned long *b, int n) { return (b[n / (8 * sizeof(long))] >> (n % (8 * sizeof(long)))) & 1; }
static int cp0__kb_open(void) {
    DIR *d = opendir("/dev/input"); struct dirent *e;
    if (!d) return -1;
    while ((e = readdir(d))) {
        if (strncmp(e->d_name, "event", 5)) continue;
        char p[300]; snprintf(p, sizeof p, "/dev/input/%s", e->d_name);
        int fd = open(p, O_RDONLY | O_NONBLOCK); if (fd < 0) continue;
        unsigned long bits[KEY_MAX / (8 * sizeof(long)) + 1] = {0};
        ioctl(fd, EVIOCGBIT(EV_KEY, sizeof bits), bits);
        if (cp0__tb(bits, KEY_Q) && cp0__tb(bits, KEY_A) && cp0__tb(bits, KEY_SPACE)) { closedir(d); return fd; }
        close(fd);
    }
    closedir(d); return -1;
}

int cp0_init(const char *name) {
    snprintf(cp0__name, sizeof cp0__name, "%s", name ? name : "app");
    signal(SIGTERM, cp0__sig); signal(SIGINT, cp0__sig);
    cp0__t0 = cp0_time();
    cp0__headless = getenv("CP0_HEADLESS") && !strcmp(getenv("CP0_HEADLESS"), "1");
    if (cp0__headless) {
        snprintf(cp0__script, sizeof cp0__script, "%s", getenv("CP0_KEYS") ? getenv("CP0_KEYS") : "");
        cp0__scr = cp0__script; cp0__next_script = cp0__t0 + 0.3;
        return 0;
    }
    const char *devs[] = {"/dev/fb_lcd", "/dev/fb0", "/dev/fb1"};
    for (int i = 0; i < 3 && !cp0__mem; i++) {
        int fd = open(devs[i], O_RDWR); if (fd < 0) continue;
        struct fb_var_screeninfo v; struct fb_fix_screeninfo f;
        if (!ioctl(fd, FBIOGET_VSCREENINFO, &v) && !ioctl(fd, FBIOGET_FSCREENINFO, &f) && v.xres >= CP0_W && v.yres >= CP0_H
            && (v.bits_per_pixel == 16 || v.bits_per_pixel == 32)) {   /* cp0_present draws only these */
            cp0__stride = f.line_length; cp0__bpp = v.bits_per_pixel; cp0__xoff = v.xoffset; cp0__yoff = v.yoffset;
            cp0__size = (size_t)f.line_length * v.yres_virtual;
            cp0__mem = mmap(NULL, cp0__size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
            if (cp0__mem == MAP_FAILED) cp0__mem = NULL;
        }
        close(fd);
    }
    if (!cp0__mem) { fprintf(stderr, "%s: no framebuffer\n", cp0__name); return 1; }
    cp0__kfd = cp0__kb_open();
    return 0;
}

static void cp0__script_step(void) {
    double now = cp0_time();
    const char *to = getenv("CP0_TIMEOUT");
    if (now - cp0__t0 > (to ? atof(to) : 15)) { fprintf(stderr, "cp0: CP0_TIMEOUT reached\n"); cp0__stop = 1; return; }
    if (now < cp0__next_script) return;
    while (*cp0__scr == ' ') cp0__scr++;
    if (!*cp0__scr) return;
    char tok[64]; int n = 0;
    while (*cp0__scr && *cp0__scr != ' ' && n < 63) tok[n++] = *cp0__scr++;
    tok[n] = 0;
    cp0__next_script = now + 0.15;
    if (!strncmp(tok, "wait:", 5)) { cp0__next_script = now + atof(tok + 5); return; }
    static const struct { const char *n; int k; } names[] = {
        {"enter", CP0_ENTER}, {"del", CP0_DEL}, {"tab", CP0_TAB}, {"esc", CP0_ESC}, {"space", ' '},
        {"up", CP0_UP}, {"down", CP0_DOWN}, {"left", CP0_LEFT}, {"right", CP0_RIGHT}, {"play", CP0_PLAY},
        {"prev", CP0_PREV}, {"next", CP0_NEXT}, {"home", CP0_HOME}, {"end", CP0_END}};
    int k = 0;
    if (!strncmp(tok, "text:", 5)) { for (char *c = tok + 5; *c; c++) cp0__push(*c == '_' ? ' ' : *c); return; }
    if (tok[0] == 'f' && tok[1] >= '1' && tok[1] <= '9') k = CP0_F1 + atoi(tok + 1) - 1;
    else if (!tok[1]) k = tok[0];
    else for (unsigned i = 0; i < sizeof names / sizeof names[0]; i++) if (!strcmp(tok, names[i].n)) k = names[i].k;
    if (k) cp0__push(k);
}

int cp0_key(void) {
    if (cp0__headless) cp0__script_step();
    else if (cp0__kfd >= 0) {
        struct input_event ev;
        while (read(cp0__kfd, &ev, sizeof ev) == sizeof ev) {
            if (ev.type != EV_KEY) continue;
            if (ev.value) {
                if (ev.code == KEY_MUTE) { if (ev.value == 1) cp0__sh("pactl set-sink-mute @DEFAULT_SINK@ toggle"); continue; }
                if (ev.code == KEY_VOLUMEUP) { cp0__sh("pactl set-sink-mute @DEFAULT_SINK@ 0; pactl set-sink-volume @DEFAULT_SINK@ +5%"); continue; }
                if (ev.code == KEY_VOLUMEDOWN) { cp0__sh("pactl set-sink-volume @DEFAULT_SINK@ -5%"); continue; }
                if (ev.code == KEY_BRIGHTNESSUP || ev.code == KEY_BRIGHTNESSDOWN) { cp0__bright(ev.code == KEY_BRIGHTNESSUP ? 10 : -10); continue; }
            }
            int k = cp0__map(ev.code);
            if (!k) continue;
            if (k < CP0_NKEYS) cp0__held[k] = ev.value != 0;
            if (k == CP0_SHIFT) cp0__shift = ev.value != 0;
            if (k == CP0_ESC) cp0__esc_at = ev.value == 1 ? cp0_time() : ev.value == 0 ? -1 : cp0__esc_at;
            if (ev.value == 1 || (ev.value == 2 && (k == CP0_UP || k == CP0_DOWN || k == CP0_LEFT || k == CP0_RIGHT || k == CP0_DEL))) {
                int kk = k; if (cp0__shift && kk >= 'a' && kk <= 'z') kk -= 32;
                cp0__push(kk);
            }
        }
        if (cp0__esc_at > 0 && cp0_time() - cp0__esc_at > 0.5) cp0__stop = 1;
    }
    if (cp0__qh == cp0__qt) return 0;
    int k = cp0__q[cp0__qh]; cp0__qh = (cp0__qh + 1) % 64;
    cp0__last_shift = cp0__shift || (k >= 'A' && k <= 'Z');
    if (k == CP0_ESC && cp0_esc_quits) { cp0__stop = 1; return 0; }
    return k;
}

void cp0_frame_wait(int fps) {
    double now = cp0_time(), dt = 1.0 / (fps > 0 ? fps : 30);
    if (cp0__next_frame < now - dt) cp0__next_frame = now;
    cp0__next_frame += dt;
    double s = cp0__next_frame - now;
    if (s > 0) { struct timespec t = {(time_t)s, (long)((s - (time_t)s) * 1e9)}; nanosleep(&t, NULL); }
}

void cp0_present(void) {
    if (cp0__headless || !cp0__mem) return;
    for (int y = 0; y < CP0_H; y++) {
        uint8_t *row = cp0__mem + (size_t)(y + cp0__yoff) * cp0__stride;
        if (cp0__bpp == 16) memcpy((uint16_t *)row + cp0__xoff, cp0_fb[y], CP0_W * 2);
        else if (cp0__bpp == 32) {
            uint32_t *d = (uint32_t *)row + cp0__xoff;
            for (int x = 0; x < CP0_W; x++) { uint16_t p = cp0_fb[y][x];
                d[x] = 0xFF000000u | ((uint32_t)(p >> 11 << 3) << 16) | ((uint32_t)((p >> 5 & 63) << 2) << 8) | (uint32_t)((p & 31) << 3); }
        }
    }
}

void cp0_clear(uint16_t c) { for (int y = 0; y < CP0_H; y++) for (int x = 0; x < CP0_W; x++) cp0_fb[y][x] = c; }
void cp0_rect(int x, int y, int w, int h, uint16_t c) {
    for (int j = y < 0 ? 0 : y; j < y + h && j < CP0_H; j++)
        for (int i = x < 0 ? 0 : x; i < x + w && i < CP0_W; i++) cp0_fb[j][i] = c;
}
int cp0_text(int x, int y, const char *s, uint16_t c, int scale) {
    if (scale < 1) scale = 1;
    int x0 = x;
    for (; *s; s++) {
        unsigned ch = (unsigned char)*s;
        if (ch < 32 || ch > 126) ch = '?';
        const uint8_t *g = cp0_font[ch - 32];
        for (int r = 0; r < CP0_FONT_H; r++)
            for (int b = 0; b < CP0_FONT_W; b++)
                if (g[r] & (0x80 >> b)) cp0_rect(x + b * scale, y + r * scale, scale, scale, c);
        x += CP0_FONT_W * scale;
    }
    return x - x0;
}
void cp0_blit(const uint16_t *src, int sw, int sh, int x, int y, int scale) {
    for (int j = 0; j < sh * scale; j++) {
        int yy = y + j; if (yy < 0 || yy >= CP0_H) continue;
        for (int i = 0; i < sw * scale; i++) { int xx = x + i; if (xx >= 0 && xx < CP0_W) cp0_fb[yy][xx] = src[(j / scale) * sw + i / scale]; }
    }
}
void cp0_blit_fit(const uint16_t *src, int sw, int sh) {
    int dw = CP0_W, dh = sw ? CP0_W * sh / sw : CP0_H;
    if (dh > CP0_H) { dh = CP0_H; dw = CP0_H * sw / sh; }
    int ox = (CP0_W - dw) / 2, oy = (CP0_H - dh) / 2;
    for (int j = 0; j < dh; j++) { const uint16_t *sr = src + (j * sh / dh) * sw;
        for (int i = 0; i < dw; i++) cp0_fb[oy + j][ox + i] = sr[i * sw / dw]; }
}

void cp0_close(void) {
    if (cp0__headless) {
        char path[256]; const char *e = getenv("CP0_SHOT");
        if (e) snprintf(path, sizeof path, "%s", e); else snprintf(path, sizeof path, "/tmp/cp0-%s.ppm", cp0__name);
        FILE *f = fopen(path, "wb");
        if (f) {
            fprintf(f, "P6\n%d %d\n255\n", CP0_W, CP0_H);
            for (int y = 0; y < CP0_H; y++) for (int x = 0; x < CP0_W; x++) { uint16_t p = cp0_fb[y][x];
                fputc(p >> 11 << 3, f); fputc((p >> 5 & 63) << 2, f); fputc((p & 31) << 3, f); }
            fclose(f); fprintf(stderr, "cp0: last frame saved to %s\n", path);
        }
        return;
    }
    cp0_audio_close();
    if (cp0__kfd >= 0) {
        double t = cp0_time();
        while (cp0_time() - t < 2) {
            unsigned long st[KEY_MAX / (8 * sizeof(long)) + 1] = {0}; int any = 0;
            if (ioctl(cp0__kfd, EVIOCGKEY(sizeof st), st) < 0) break;
            for (unsigned i = 0; i < sizeof st / sizeof st[0]; i++) if (st[i]) any = 1;
            if (!any) break;
            usleep(10000);
        }
        struct input_event ev; while (read(cp0__kfd, &ev, sizeof ev) == sizeof ev) {}
        close(cp0__kfd); cp0__kfd = -1;
    }
    if (cp0__mem) { cp0_clear(CP0_BLACK); cp0_present(); munmap(cp0__mem, cp0__size); cp0__mem = NULL; }
}

#ifdef CP0_AUDIO
#include <pulse/simple.h>
static pa_simple *cp0__pa; static int cp0__ch = 2;
int cp0_audio_open(int rate, int channels) {
    if (cp0__headless) return 0;
    pa_sample_spec ss = {PA_SAMPLE_FLOAT32LE, (uint32_t)rate, (uint8_t)channels};
    pa_buffer_attr ba = {(uint32_t)-1, (uint32_t)(rate * channels * 4 / 25), (uint32_t)-1, (uint32_t)-1, (uint32_t)-1};
    int err; cp0__ch = channels;
    cp0__pa = pa_simple_new(NULL, cp0__name, PA_STREAM_PLAYBACK, NULL, cp0__name, &ss, NULL, &ba, &err);
    return cp0__pa ? 0 : -1;
}
int cp0_audio_write(const float *frames, int n) {
    if (!cp0__pa) return cp0__headless ? 0 : -1;
    int err; return pa_simple_write(cp0__pa, frames, (size_t)n * cp0__ch * 4, &err);
}
void cp0_audio_close(void) { if (cp0__pa) { pa_simple_free(cp0__pa); cp0__pa = NULL; } }
#else
int cp0_audio_open(int rate, int channels) { (void)rate; (void)channels; fprintf(stderr, "cp0: build with -DCP0_AUDIO -lpulse-simple -lpulse for audio\n"); return -1; }
int cp0_audio_write(const float *frames, int n) { (void)frames; (void)n; return -1; }
void cp0_audio_close(void) {}
#endif
#endif
