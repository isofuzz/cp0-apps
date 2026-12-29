// Desktop simulator: SDL window at 3x. Interactive play; --shot writes a UI PPM.
#include "piano.h"
#include <SDL.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

int audio_start(Piano *p);
void audio_stop(void);

static Piano P;
static uint8_t grey[W * H];

static int map_key(SDL_Keycode k) {
    switch (k) {
    case SDLK_UP: return K_UP; case SDLK_DOWN: return K_DOWN;
    case SDLK_LEFT: return K_LEFT; case SDLK_RIGHT: return K_RIGHT;
    case SDLK_ESCAPE: case SDLK_BACKQUOTE: return K_ESC;
    case SDLK_LSHIFT: case SDLK_RSHIFT: return K_SHIFT;
    case SDLK_TAB: return K_TAB; case SDLK_RETURN: return K_ENTER;
    case SDLK_BACKSPACE: return K_BKSP; case SDLK_SLASH: return K_HELP;
    default:
        if (k >= SDLK_F1 && k <= SDLK_F10) return K_F1 + (int)(k - SDLK_F1);
        if (k >= 32 && k < 127) return (int)k; return 0;
    }
}
static void write_ppm(const char *path) {
    FILE *f = fopen(path, "wb"); fprintf(f, "P5\n%d %d\n255\n", W, H); fwrite(grey, 1, W * H, f); fclose(f);
}
static void data_dir(char *out, size_t n) {
    snprintf(out, n, "%s/.local/share/piano-sim", getenv("HOME"));
    char t[512]; snprintf(t, sizeof t, "%s/.local", getenv("HOME")); mkdir(t, 0755);
    snprintf(t, sizeof t, "%s/.local/share", getenv("HOME")); mkdir(t, 0755); mkdir(out, 0755);
}

int main(int argc, char **argv) {
    const char *shot = NULL;
    for (int i = 1; i < argc; i++) if (!strcmp(argv[i], "--shot") && i + 1 < argc) shot = argv[++i];
    char assets[512];
    snprintf(assets, sizeof assets, "%s", SDL_GetBasePath());
    strncat(assets, "assets", sizeof assets - strlen(assets) - 1);
    if (ui_init(assets) != 0) return 1;
    piano_init(&P, assets);

    if (shot) { ui_show_help(); ui_draw(&P, grey, 0); write_ppm(shot); return 0; }

    char dir[512]; data_dir(dir, sizeof dir);
    if (piano_load(&P, dir) != 0) ui_show_help();
    if (SDL_Init(SDL_INIT_VIDEO) != 0) return 1;
    SDL_Window *win = SDL_CreateWindow("piano", SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED, W * 3, H * 3, 0);
    SDL_Renderer *ren = SDL_CreateRenderer(win, -1, SDL_RENDERER_ACCELERATED | SDL_RENDERER_PRESENTVSYNC);
    SDL_SetHint(SDL_HINT_RENDER_SCALE_QUALITY, "0");
    SDL_Texture *tex = SDL_CreateTexture(ren, SDL_PIXELFORMAT_RGB24, SDL_TEXTUREACCESS_STREAMING, W, H);
    audio_start(&P);
    static uint8_t rgb[W * H * 3];
    int running = 1;
    while (running && !ui_quit_requested()) {
        SDL_Event e;
        while (SDL_PollEvent(&e)) {
            if (e.type == SDL_QUIT) running = 0;
            else if (e.type == SDL_KEYDOWN || e.type == SDL_KEYUP) {
                int k = map_key(e.key.keysym.sym);
                int rep = e.type == SDL_KEYDOWN && e.key.repeat;
                if (k) ui_key(&P, k, e.type == SDL_KEYDOWN, rep);
            }
        }
        ui_draw(&P, grey, SDL_GetTicks() / 1000.0);
        for (int i = 0; i < W * H; i++) rgb[i * 3] = rgb[i * 3 + 1] = rgb[i * 3 + 2] = grey[i];
        SDL_UpdateTexture(tex, NULL, rgb, W * 3);
        SDL_RenderClear(ren); SDL_RenderCopy(ren, tex, NULL, NULL); SDL_RenderPresent(ren);
    }
    audio_stop(); piano_save(&P, dir); SDL_Quit();
    return 0;
}
