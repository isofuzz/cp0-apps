// CardputerZero shell: fbdev (/dev/fb_lcd), evdev keyboard (shared, not grabbed),
// miniaudio playback. No MIDI, IMU or mic input.
#include "piano.h"
#include <dirent.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <linux/input.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

int audio_start(Piano *p);
void audio_stop(void);

static Piano P;
static uint8_t grey[W * H];
static volatile sig_atomic_t stop_sig;
static void on_sig(int s) { (void)s; stop_sig = 1; }
static double now(void) { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return ts.tv_sec + ts.tv_nsec * 1e-9; }

// ---------------- framebuffer
static uint8_t *fbmem; static int fb_stride, fb_bpp, fb_xoff, fb_yoff, fb_w, fb_h; static size_t fb_size;
static int fb_open(void) {
    const char *dev = getenv("PIANO_FB");
    const char *cands[] = {dev, "/dev/fb_lcd", "/dev/fb0", "/dev/fb1"};
    for (unsigned i = 0; i < 4; i++) {
        if (!cands[i]) continue;
        int fd = open(cands[i], O_RDWR); if (fd < 0) continue;
        struct fb_var_screeninfo v; struct fb_fix_screeninfo f;
        if (ioctl(fd, FBIOGET_VSCREENINFO, &v) || ioctl(fd, FBIOGET_FSCREENINFO, &f)) { close(fd); continue; }
        if (v.xres < W || v.yres < H) { close(fd); continue; }
        fb_stride = f.line_length; fb_bpp = v.bits_per_pixel; fb_xoff = v.xoffset; fb_yoff = v.yoffset;
        fb_w = v.xres; fb_h = v.yres; fb_size = (size_t)f.line_length * v.yres_virtual;
        fbmem = mmap(NULL, fb_size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0); close(fd);
        if (fbmem == MAP_FAILED) { fbmem = NULL; continue; }
        fprintf(stderr, "piano: fb %s %dx%d %dbpp\n", cands[i], fb_w, fb_h, fb_bpp);
        return 0;
    }
    return -1;
}
static void fb_present(void) {
    for (int y = 0; y < H; y++) {
        uint8_t *row = fbmem + (size_t)(y + fb_yoff) * fb_stride;
        const uint8_t *g = grey + y * W;
        if (fb_bpp == 16) { uint16_t *d = (uint16_t *)row + fb_xoff; for (int x = 0; x < W; x++) { int c5 = g[x] >> 3; d[x] = (uint16_t)((c5 << 11) | (c5 << 6) | c5); } }
        else if (fb_bpp == 32) { uint32_t *d = (uint32_t *)row + fb_xoff; for (int x = 0; x < W; x++) { uint32_t vv = g[x]; d[x] = 0xFF000000u | (vv << 16) | (vv << 8) | vv; } }
    }
}

// ---------------- keyboard
static int kfd = -1;
static int test_bit(const unsigned long *b, int n) { return (b[n / (8 * sizeof(long))] >> (n % (8 * sizeof(long)))) & 1; }
static int kb_open(void) {
    DIR *d = opendir("/dev/input"); if (!d) return -1;
    struct dirent *e;
    while ((e = readdir(d))) {
        if (strncmp(e->d_name, "event", 5)) continue;
        char p[300]; snprintf(p, sizeof p, "/dev/input/%s", e->d_name);
        int fd = open(p, O_RDONLY | O_NONBLOCK); if (fd < 0) continue;
        unsigned long bits[KEY_MAX / (8 * sizeof(long)) + 1] = {0};
        ioctl(fd, EVIOCGBIT(EV_KEY, sizeof bits), bits);
        if (test_bit(bits, KEY_Q) && test_bit(bits, KEY_A) && test_bit(bits, KEY_SPACE)) {
            fprintf(stderr, "piano: keyboard %s\n", p); closedir(d); return kfd = fd;
        }
        close(fd);
    }
    closedir(d); return -1;
}
static void kb_wait_release(double max_s) {
    if (kfd < 0) return;
    double t0 = now();
    while (now() - t0 < max_s) {
        unsigned long st[KEY_MAX / (8 * sizeof(long)) + 1] = {0};
        if (ioctl(kfd, EVIOCGKEY(sizeof st), st) < 0) break;
        int any = 0; for (unsigned i = 0; i < sizeof st / sizeof st[0]; i++) if (st[i]) any = 1;
        if (!any) break; usleep(10000);
    }
    struct input_event ev; while (read(kfd, &ev, sizeof ev) == sizeof ev) {}
}
static int map_key(int code) {
    static const struct { int code; int key; } T_[] = {
        {KEY_UP, K_UP}, {KEY_DOWN, K_DOWN}, {KEY_LEFT, K_LEFT}, {KEY_RIGHT, K_RIGHT},
        {KEY_ESC, K_ESC}, {KEY_LEFTSHIFT, K_SHIFT}, {KEY_RIGHTSHIFT, K_SHIFT},
        {KEY_TAB, K_TAB}, {KEY_HELP, K_HELP}, {93, '?'}, {KEY_ENTER, K_ENTER}, {KEY_BACKSPACE, K_BKSP}, {KEY_SPACE, ' '},
        {KEY_MINUS, '-'}, {KEY_EQUAL, '='}, {KEY_SLASH, '/'}, {KEY_SEMICOLON, ';'}, {KEY_APOSTROPHE, '\''},
        {KEY_COMMA, ','}, {KEY_DOT, '.'}, {KEY_LEFTBRACE, '['}, {KEY_RIGHTBRACE, ']'}, {KEY_BACKSLASH, '\\'},
        {KEY_1, '1'}, {KEY_2, '2'}, {KEY_3, '3'}, {KEY_4, '4'}, {KEY_5, '5'}, {KEY_6, '6'}, {KEY_7, '7'}, {KEY_8, '8'}, {KEY_9, '9'}, {KEY_0, '0'},
        {KEY_Q, 'q'}, {KEY_W, 'w'}, {KEY_E, 'e'}, {KEY_R, 'r'}, {KEY_T, 't'}, {KEY_Y, 'y'}, {KEY_U, 'u'}, {KEY_I, 'i'}, {KEY_O, 'o'}, {KEY_P, 'p'},
        {KEY_A, 'a'}, {KEY_S, 's'}, {KEY_D, 'd'}, {KEY_F, 'f'}, {KEY_G, 'g'}, {KEY_H, 'h'}, {KEY_J, 'j'}, {KEY_K, 'k'}, {KEY_L, 'l'},
        {KEY_Z, 'z'}, {KEY_X, 'x'}, {KEY_C, 'c'}, {KEY_V, 'v'}, {KEY_B, 'b'}, {KEY_N, 'n'}, {KEY_M, 'm'},
    };
    for (unsigned i = 0; i < sizeof T_ / sizeof T_[0]; i++) if (T_[i].code == code) return T_[i].key;
    return 0;
}

// ---------------- system volume / brightness (launcher pauses its own handling while we run)
static void sh_async(const char *cmd) { if (fork() == 0) { execl("/bin/sh", "sh", "-c", cmd, (char *)NULL); _exit(127); } }
static void read_sys_volume(void) {
    FILE *p = popen("pactl get-sink-mute @DEFAULT_SINK@; pactl get-sink-volume @DEFAULT_SINK@", "r"); if (!p) return;
    char line[256];
    while (fgets(line, sizeof line, p)) {
        if (!strncmp(line, "Mute:", 5)) P.sys_muted = strstr(line, "yes") != NULL;
        char *pc = strchr(line, '%');
        if (!strncmp(line, "Volume:", 7) && pc) { char *s = pc; while (s > line && s[-1] >= '0' && s[-1] <= '9') s--; P.sys_vol = atoi(s); }
    }
    pclose(p);
}
static volatile int vol_dirty;
static void *vol_thread(void *arg) { (void)arg; int n = 0; while (!stop_sig) { if (vol_dirty || n++ % 20 == 0) { if (vol_dirty) { usleep(60000); vol_dirty = 0; } read_sys_volume(); } usleep(100000); } return NULL; }
static void volume_key(int code) {
    if (code == KEY_MUTE) sh_async("pactl set-sink-mute @DEFAULT_SINK@ toggle");
    else if (code == KEY_VOLUMEUP) sh_async("pactl set-sink-mute @DEFAULT_SINK@ 0; pactl set-sink-volume @DEFAULT_SINK@ +5%");
    else sh_async("pactl set-sink-volume @DEFAULT_SINK@ -5%");
    vol_dirty = 1; P.vol_event++;
}
static void brightness_key(int d) {
    const char *p = "/sys/class/backlight/backlight/brightness";
    FILE *f = fopen(p, "r"); int v = 50; if (f) { if (fscanf(f, "%d", &v) != 1) v = 50; fclose(f); }
    v += d; if (v < 5) v = 5; if (v > 100) v = 100;
    f = fopen(p, "w"); if (f) { fprintf(f, "%d\n", v); fclose(f); }
}
static void kb_poll(void) {
    struct input_event ev;
    while (read(kfd, &ev, sizeof ev) == sizeof ev) {
        if (ev.type != EV_KEY) continue;
        if ((ev.code == KEY_MUTE || ev.code == KEY_VOLUMEUP || ev.code == KEY_VOLUMEDOWN) && ev.value) { if (ev.code != KEY_MUTE || ev.value == 1) volume_key(ev.code); continue; }
        if ((ev.code == KEY_BRIGHTNESSUP || ev.code == KEY_BRIGHTNESSDOWN) && ev.value) { brightness_key(ev.code == KEY_BRIGHTNESSUP ? 10 : -10); continue; }
        int k = map_key(ev.code); if (!k) continue;
        ui_key(&P, k, ev.value != 0, ev.value == 2);
    }
}

static void exe_dir(char *out, size_t n) {
    ssize_t r = readlink("/proc/self/exe", out, n - 1);
    if (r <= 0) { snprintf(out, n, "."); return; }
    out[r] = 0; char *s = strrchr(out, '/'); if (s) *s = 0;
}

// The shell blanks the screen and SIGSTOPs an idle foreground app to save
// power. Notes ring and the reverb tails with no key input, so it would
// freeze mid-note. Stock-contract apps get a shell link fd; "awake 1"/"awake
// 0" over it holds sleep while sound plays and releases it when silent.
static int shell_fd = -1, awake_sent = -1;
static void shell_link_open(void) {
    const char *s = getenv("GH0ST_SHELL_FD");
    if (!s) return;
    shell_fd = atoi(s);
    if (shell_fd >= 0) fcntl(shell_fd, F_SETFL, O_NONBLOCK);
    unsetenv("GH0ST_SHELL_FD");
}
static void shell_awake(int on) {
    if (shell_fd < 0 || on == awake_sent) return;
    const char *m = on ? "awake\t1" : "awake\t0";
    if (write(shell_fd, m, strlen(m)) >= 0) awake_sent = on;
}

int main(void) {
    signal(SIGCHLD, SIG_IGN); signal(SIGINT, on_sig); signal(SIGTERM, on_sig); signal(SIGHUP, on_sig);
    shell_link_open();
    char dir[512], assets[600], data[600];
    exe_dir(dir, sizeof dir);
    snprintf(assets, sizeof assets, "%s/assets", dir);
    snprintf(data, sizeof data, "%s/data", dir); mkdir(data, 0755);
    if (ui_init(assets) != 0) return 1;
    if (fb_open() != 0) { fprintf(stderr, "piano: no framebuffer\n"); return 1; }
    piano_init(&P, assets);
    if (piano_load(&P, data) != 0) ui_show_help();
    pthread_t vt; pthread_create(&vt, NULL, vol_thread, NULL);
    if (kb_open() < 0) fprintf(stderr, "piano: no keyboard found\n");
    audio_start(&P);

    double frame = 1.0 / 30.0, next = now();
    while (!stop_sig && !ui_quit_requested()) {
        if (kfd >= 0) { struct pollfd pfd = {kfd, POLLIN, 0}; int ms = (int)((next - now()) * 1000); poll(&pfd, 1, ms > 0 ? ms : 0); kb_poll(); }
        else usleep(10000);
        {   // keep the device awake while notes ring or the reverb tails
            static double awake_until;
            double tt = now();
            if (P.out_level > 0.003f) awake_until = tt + 2.5;
            shell_awake(tt < awake_until);
        }
        double t = now();
        if (t >= next) { ui_draw(&P, grey, t); fb_present(); next += frame; if (next < t) next = t + frame; }
    }
    int by_signal = stop_sig; stop_sig = 1;
    usleep(80000);
    audio_stop();
    piano_save(&P, data);
    memset(grey, 0, sizeof grey); fb_present();
    if (!by_signal) kb_wait_release(1.0);
    if (kfd >= 0) close(kfd);
    return 0;
}
