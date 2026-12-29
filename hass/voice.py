#!/usr/bin/env python3
"""Mic in, speech out, for the home app's talk mode. No Home Assistant code.

This is a thin front over the shared SDK so the home app and the agent app hear
and speak exactly the same way (one voice front, one speech-host pick):

  * listening + speech-to-text  -> cp0agent.Dictation (streams the take to the
    voice front's /v1/device/transcribe while you talk, falls back to a Whisper
    server if the front is down). Nothing here re-implements the mic.
  * where speech runs ("pc", "compute")  -> voiceapi.SPEECH / speech_label /
    set_speech_host, sent as X-Voice-Host on every request.
  * speaking the answer  -> Speaker below, the voice front's /v1/device/speak.

The voice front (its base URL and token file) and the speech hosts come from the
[voice] table of ~/.config/cp0/agent-providers.toml (cp0providers), the same one
the agent app reads; the token is read inside this process per request and never
logged, shown or put in argv.

HOME_SPEAK=on|auto|always (or AGENT_SPEAK) reads answers aloud by default; m in
talk mode flips it. HOME_MUTE=1 / AGENT_MUTE=1 plays into a null sink (silent
tests on the device).
"""
import io
import json
import os
import subprocess
import threading
import time
import wave

import cp0
import cp0agent
import voiceapi

W = cp0.W
MAX_TALK = 30                                        # seconds; then the take stops by itself
# A waveform bar is drawn "loud" above this level (Dictation's own "heard"
# threshold, in its 0..1 scale): -58 dBFS between a -80..-20 floor and top.
HEARD = 0.37
FAKE = False                                         # set by the app (ha.FAKE)
MUTE = os.environ.get("HOME_MUTE") == "1" or os.environ.get("AGENT_MUTE") == "1"


def setting(name):
    return cp0.setting("HOME_" + name) or cp0.setting("AGENT_" + name)


# ---------------------------------------------------------------- capabilities
def can_listen():
    """Can this device turn speech into text (the voice front, or a Whisper server)?"""
    return FAKE or cp0agent.voice_ok()


def can_speak():
    """Can the voice front read an answer aloud?"""
    return FAKE or voiceapi.usable()


# ---------------------------------------------------------------- where speech runs
SPEECH_HOSTS = voiceapi.SPEECH_HOSTS      # e.g. ("pc", "gpu-box"); first is the default
SPEECH = voiceapi.SPEECH                  # {"host": <name>}; shared with the agent app


def set_speech_host(host):
    voiceapi.set_speech_host(host)


def speech_label(host=None):
    """What the user calls a speech host ("pc", "compute")."""
    return voiceapi.speech_label(host)


# ---------------------------------------------------------------- waveform
def draw_wave(app, hist, top, bot, label, strong):
    """Live waveform: the newest sound on the right, mirrored round a centre line."""
    mid = (top + bot) // 2 + 8
    amp = (bot - mid) - 2
    app.text(0, top + 4, label, size=15, bold=strong, color=cp0.WHITE if strong else cp0.MID,
             align="center", width=W)
    step = 3
    n = (W - 16) // step
    bars = hist[-n:]
    x = W - 8 - len(bars) * step
    for lv in bars:
        h = max(1, int(amp * lv))
        app.rect(x, mid - h, 2, 2 * h, fill=cp0.WHITE if lv >= HEARD else cp0.DIM)
        x += step
    if not bars:
        app.line(8, mid, W - 8, mid, cp0.DIM)


# ---------------------------------------------------------------- listening
def listen(max_secs=MAX_TALK):
    """Open the mic and start a take -> cp0agent.Dictation. Draw d.level / d.history /
    d.heard, call d.stop() on the second space, then wait for d.done: d.text or d.err.
    d.cancel() throws it away. The recording never touches the card."""
    if FAKE:
        os.environ.setdefault("AGENT_FAKE_SAID", "what's the humidity")
    return cp0agent.Dictation(max_secs=max_secs)


# ---------------------------------------------------------------- speech out
class Speaker:
    """Reads one reply aloud through the voice front's /v1/device/speak, on the
    speech host the user picked. The whole (short) reply is synthesised once as
    16 kHz WAV and played gaplessly through pw-cat; HOME_MUTE plays it into a
    null sink for silent tests. .playing is True until the sound ends; .stop()
    cuts it off."""

    def __init__(self, text):
        self.stopped = False
        self.playing = True
        self.err = None
        self.t_first = None       # when the first audio started (for latency logs)
        self._p = None
        threading.Thread(target=self._run, args=(text,), daemon=True).start()

    def _fetch(self, text):
        """The reply as (rate, channels, pcm bytes) from /v1/device/speak, or None."""
        if FAKE or not text.strip():
            return None
        import requests
        body = {"text": text, "audio": "wav16", "format": "raw"}
        r = requests.post(voiceapi.base_url() + "/v1/device/speak", json=body,
                          headers=voiceapi.headers(), timeout=(3, 60))
        r.raise_for_status()
        if r.status_code == 204 or not r.content or r.headers.get("X-Voice-Audio-Error"):
            return None
        with wave.open(io.BytesIO(r.content)) as w:
            if w.getsampwidth() != 2:
                return None
            return w.getframerate(), w.getnchannels(), w.readframes(w.getnframes())

    def _run(self, text):
        try:
            got = self._fetch(text)
        except Exception as e:  # noqa: BLE001
            self.err = "%s: %s" % (type(e).__name__, str(e)[:80])
            self.playing = False
            return
        if self.stopped or got is None:
            if FAKE and not self.stopped:
                self.t_first = time.time()
                time.sleep(0.6)                      # pretend to talk, for previews
            self.playing = False
            return
        rate, ch, pcm = got
        if MUTE:
            cmd = ["aplay", "-q", "-D", "null", "-t", "raw", "-f", "S16_LE", "-r", str(rate),
                   "-c", str(ch), "-"]
        else:
            cmd = ["pw-cat", "--playback", "--raw", "--format", "s16", "--rate", str(rate),
                   "--channels", str(ch), "-"]
        try:
            self._p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
            self.t_first = time.time()
            for i in range(0, len(pcm), 9600):       # small writes: stop() cuts in quickly
                if self.stopped:
                    break
                self._p.stdin.write(pcm[i:i + 9600])
            self._p.stdin.close()
            self._p.wait(timeout=120)
        except Exception as e:  # noqa: BLE001
            self.err = "%s: %s" % (type(e).__name__, str(e)[:80])
        finally:
            if self._p is not None and self._p.poll() is None:
                self._p.kill()
            self.playing = False

    def stop(self):
        self.stopped = True
        if self._p is not None and self._p.poll() is None:
            self._p.terminate()
        self.playing = False
