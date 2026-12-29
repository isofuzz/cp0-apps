# piano: a sampled grand for the CardputerZero
#   make sim        desktop simulator (SDL2)  -> build/piano-sim
#   make cp0        device binary (run inside cp0-builder) -> build/piano
CFLAGS ?= -O2 -Wall -Wextra -Wno-unused-parameter -std=gnu11
SRC = src/engine.c src/ui.c src/audio.c

sim: build/piano-sim
build/piano-sim: $(SRC) src/main_sdl.c src/piano.h
	@mkdir -p build && rm -rf build/assets && cp -R assets build/assets
	cc $(CFLAGS) $(shell sdl2-config --cflags) $(SRC) src/main_sdl.c -o $@ $(shell sdl2-config --libs) -lm

cp0: build/piano
build/piano: $(SRC) src/main_cp0.c src/piano.h
	@mkdir -p build
	cc $(CFLAGS) -mcpu=cortex-a53 $(SRC) src/main_cp0.c -o $@ -lm -lpthread -ldl

clean:
	rm -rf build
.PHONY: sim cp0 clean
