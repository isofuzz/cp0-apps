# add -DCP0_AUDIO and -lpulse-simple -lpulse to use cp0_audio_*
CFLAGS ?= -O2 -Wall -mcpu=cortex-a53
app: main.c cp0.h cp0_font.h
	$(CC) $(CFLAGS) -o app main.c -lm
