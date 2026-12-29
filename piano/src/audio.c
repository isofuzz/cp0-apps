// miniaudio playback device shared by both shells (piano needs no input).
#define MINIAUDIO_IMPLEMENTATION
#define MA_NO_ENCODING
#define MA_NO_DECODING
#define MA_NO_GENERATION
#define MA_NO_RESOURCE_MANAGER
#define MA_NO_NODE_GRAPH
#define MA_NO_ENGINE
#include "../third_party/miniaudio.h"
#include "piano.h"
#include <stdio.h>

static ma_device dev;
static int dev_ok;

static void cb(ma_device *d, void *out, const void *in, ma_uint32 frames) {
    piano_audio((Piano *)d->pUserData, (const float *)in, (float *)out, (int)frames);
}

int audio_start(Piano *p) {
    ma_device_config c = ma_device_config_init(ma_device_type_playback);
    c.sampleRate = SR;
    c.playback.format = ma_format_f32;
    c.playback.channels = 2;
    c.periodSizeInFrames = 384;
    c.performanceProfile = ma_performance_profile_low_latency;
    c.dataCallback = cb;
    c.pUserData = p;
    if (ma_device_init(NULL, &c, &dev) != MA_SUCCESS) { fprintf(stderr, "piano: no audio device\n"); return -1; }
    fprintf(stderr, "piano: audio %s, %u Hz, period %u\n", ma_get_backend_name(dev.pContext->backend),
            dev.sampleRate, dev.playback.internalPeriodSizeInFrames);
    dev_ok = 1;
    return ma_device_start(&dev) == MA_SUCCESS ? 0 : -1;
}

void audio_stop(void) { if (dev_ok) ma_device_uninit(&dev); dev_ok = 0; }
