// __LABEL__: a CardputerZero app in C. See cp0.h for the API.
#define CP0_IMPLEMENTATION
#include "cp0.h"
#include <stdio.h>

int main(void) {
    if (cp0_init("__NAME__")) return 1;
    int x = CP0_W / 2, y = CP0_H / 2;
    while (cp0_running()) {
        int k;
        while ((k = cp0_key())) {                 // drain presses (also updates held keys)
            if (k == CP0_ENTER) { x = CP0_W / 2; y = CP0_H / 2; }
        }
        if (cp0_held(CP0_LEFT)) x -= 2;
        if (cp0_held(CP0_RIGHT)) x += 2;
        if (cp0_held(CP0_UP)) y -= 2;
        if (cp0_held(CP0_DOWN)) y += 2;
        cp0_clear(CP0_BLACK);
        cp0_text(8, 4, "__LABEL__", CP0_WHITE, 1);
        cp0_rect(x - 4, y - 4, 8, 8, CP0_ACCENT);
        cp0_text(8, CP0_H - 18, "fn+f/z/x/c move  enter centre  esc quit", CP0_DIM, 1);
        cp0_present();
        cp0_frame_wait(30);
    }
    cp0_close();
    return 0;
}
