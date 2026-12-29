#!/usr/bin/env python3
"""The home app's talk mode: say (or type) a request, Home Assistant does it.

Space listens (a live waveform: "listening..." -> "hearing you"), space again
sends. The voice front turns the take into text -- on the speech host you pick
with shift+alt ("pc" or "compute") -- Home Assistant's own conversation agent
acts on it (no LLM: simple, local intents like "<thing> off", "what's the
<sensor>") and its answer is shown and read aloud by the voice front. t types a
request instead; shift+space is hands-free (off by default). Requests it doesn't
get point to the agent app.

The mic, speech-to-text and speech all come from the shared SDK (voice.py ->
cp0agent / voiceapi), so this feels exactly like the agent app's talk mode.
Nothing about the house is written here: the example sentences are made from
what Home Assistant lists right now.
"""
import json
import os
import sys
import time

import cp0
import ha
import voice

W, H = cp0.W, cp0.H
TOP, BOT = 30, 122                    # waveform band
STATUS_Y = 129
AGENT_HINT = "harder ones: ask the agent app"
STATE_FILE = os.path.expanduser("~/.config/cp0/home.json")

GENERIC = ["'turn off the lights'", "'what's the temperature?'"]


def examples(data):
    """Things to say, made from the entities the home app just fetched."""
    items = [it for _a, its in (data or {}).get("areas", []) for it in its]
    out = []
    tog = [it for it in items if it.get("domain") in ("light", "switch", "fan")]
    sen = [it for it in items if it.get("domain") == "sensor"
           and ((it.get("state") or {}).get("attributes") or {}).get("unit_of_measurement")]
    if tog:
        out.append("'%s off'" % tog[0].get("name", "").lower())
    if sen:
        out.append("'what's the %s?'" % sen[0].get("name", "").lower())
    if len(tog) > 1:
        out.append("'is the %s on?'" % tog[1].get("name", "").lower())
    out = [s for s in out if 4 < len(s) <= 36]
    return out or GENERIC


def _timing(msg):
    if cp0.HEADLESS:                  # scripted runs on the device log latency
        print("home talk: " + msg, file=sys.stderr, flush=True)


def _read_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state(**kw):
    if voice.FAKE:
        return
    d = _read_state()
    d.update(kw)
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE + ".tmp", "w") as f:
            json.dump(d, f)
        os.replace(STATE_FILE + ".tmp", STATE_FILE)
    except OSError:
        pass


class Talk:
    def __init__(self, app, data=None):
        self.app = app
        self.examples = examples(data)
        self.state = "idle"           # idle | rec | stt | ask
        self.said = ""
        self.reply = ""
        self.ok = True
        self.spoken = False           # was the last request spoken (then the answer is too)
        # Voice in, text out unless HOME_SPEAK (or AGENT_SPEAK) is on/auto/always; m flips it.
        self.muted = (voice.setting("SPEAK") or "off").lower() not in ("on", "auto", "always", "yes")
        self.conv = None              # HA conversation id, for follow-ups
        self.rec = None               # a cp0agent.Dictation while listening/transcribing
        self.job = None               # the ha.converse background call
        self.spk = None
        self.hist = []
        self.t = {}
        st = _read_state()
        if st.get("voice_host"):
            voice.set_speech_host(st["voice_host"])
        self.hands = bool(st.get("hands_free")) and voice.can_listen()
        self._rearm = None            # hands-free: when to open the mic again

    # ---- actions
    def speaking(self):
        return self.spk is not None and self.spk.playing

    def hush(self):
        if self.spk is not None:
            self.spk.stop()
            self.spk = None

    def listen(self):
        if not voice.can_listen():
            self.reply, self.ok, self.said = "no voice front set up (VOICE_URL / AGENT_STT_URL)", True, ""
            return
        self.hush()
        self.rec = voice.listen()
        cp0.tone(880, 40)
        self.state = "rec"

    def send_take(self):
        self.rec.stop()
        self.hist = list(self.rec.history)
        if "stop" not in self.t:
            self.t = {"stop": time.time()}
        cp0.tone(660, 40)
        self.state = "stt"

    def type_it(self):
        self.hush()
        text = self.app.input("ask Home Assistant, e.g. " + " or ".join(self.examples[:2]))
        if text and text.strip():
            self.t = {"stop": time.time()}
            self.ask(text.strip(), spoken=False)

    def ask(self, text, spoken):
        self.said, self.reply, self.spoken = text, "", spoken
        self.job = self.app.background(ha.converse, text, self.conv)
        self.state = "ask"

    def tick(self):
        if self.state == "rec":
            if self.rec.done or self.rec.seconds() >= voice.MAX_TALK:
                self.send_take()
        elif self.state == "stt" and self.rec and self.rec.done:
            rec, self.rec = self.rec, None
            self.t["text"] = time.time()
            text = (rec.text or "").strip()
            if rec.err:
                self.said, self.reply, self.ok, self.state = "", "voice: %s" % rec.err[:80], True, "idle"
            elif not text:
                self.said, self.reply, self.ok, self.state = "", "didn't catch any words", True, "idle"
            else:
                self.ask(text, spoken=True)
        elif self.state == "ask" and self.job and self.job["done"]:
            job, self.job = self.job, None
            r = job.get("result") or {"speech": job.get("error") or "no answer", "ok": False}
            self.reply, self.ok = r["speech"], r["ok"] or r.get("offline", False)
            self.conv = r.get("conversation_id") or self.conv
            self.t["ha"] = time.time()
            self.state = "idle"
            cp0.tone(1200 if r["ok"] else 320, 40)
            if self.spoken and not self.muted and voice.can_speak() and not r.get("offline"):
                self.spk = voice.Speaker(self.reply)
            self._rearm = time.time() if self.hands else None
            t = self.t
            if "text" in t:
                _timing("stt %.1fs, ha %.1fs" % (t["text"] - t["stop"], t["ha"] - t["text"]))
            else:
                _timing("ha %.1fs" % (t["ha"] - t["stop"]))
        if self.spk is not None and self.spk.t_first and "said" not in self.t and "ha" in self.t:
            self.t["said"] = self.spk.t_first
            _timing("speech starts %.1fs after the request" % (self.spk.t_first - self.t["stop"]))
        if self.spk is not None and self.spk.err and not self.spk.playing:
            _timing("tts error: " + self.spk.err)
            self.spk = None
        # Hands-free: once the answer is shown and spoken, open the mic again.
        if (self.hands and self.state == "idle" and self.rec is None and not self.speaking()
                and self._rearm and time.time() - self._rearm > 0.8):
            self._rearm = None
            self.listen()

    # ---- drawing
    def draw(self):
        app = self.app
        app.clear()
        right = "muted" if self.muted else (voice.speech_label() if voice.can_listen() else "")
        app.title("hass  talk", right=right or "")
        if self.state == "rec":
            hearing = time.time() - self.rec.heard < 0.6
            label = ("hearing you" if hearing else "listening...") if self.rec.ready else "opening mic..."
            voice.draw_wave(app, self.rec.history, TOP, BOT, label, hearing)
            secs = int(self.rec.seconds())
            app.text(8, STATUS_Y, "● %d:%02d" % (secs // 60, secs % 60), size=13, color=cp0.WHITE)
        elif self.state == "stt":
            voice.draw_wave(app, self.hist, TOP, BOT, "got it", True)
            self._status("turning your words into text...")
        elif self.state == "ask":
            y = self._said(32)
            app.text(0, max(y + 14, 70), "asking home assistant...", size=15, color=cp0.MID, align="center", width=W)
        elif not self.said and not self.reply:
            app.text(0, 44, "talk to your home", size=17, bold=True, align="center", width=W)
            y = 72
            how = "space, then say:" if voice.can_listen() else "t, then type:"
            for s in [how] + self.examples[:3]:
                app.text(0, y, s, size=13, color=cp0.MID, align="center", width=W)
                y += 18
            app.text(0, 130, AGENT_HINT, size=11, color=cp0.DIM, align="center", width=W)
        else:
            y = self._said(32)
            lines = app.wrap(self.reply, width=W - 16, size=15)
            room = max(1, (STATUS_Y - 2 - y - (0 if self.ok else 16)) // 19)
            for ln in lines[:room]:
                app.text(8, y, ln, size=15, color=cp0.WHITE)
                y += 19
            if not self.ok:
                app.text(8, STATUS_Y + 1, AGENT_HINT, size=12, color=cp0.DIM)
            if self.speaking():
                app.text(8, STATUS_Y + 2, "speaking...", size=11, color=cp0.MID, align="right", width=W - 16)
        app.hint(self.hint_text())
        app.show()

    def _said(self, y):
        if not self.said:
            return y
        for ln in self.app.wrap("said: " + self.said, width=W - 16, size=12)[:2]:
            self.app.text(8, y, ln, size=12, color=cp0.MID)
            y += 15
        return y + 6

    def _status(self, s):
        secs = "%ds" % (time.time() - self.t.get("stop", time.time()))
        self.app.text(8, STATUS_Y, s, size=13, color=cp0.MID)
        self.app.text(8, STATUS_Y + 2, secs, size=11, color=cp0.DIM, align="right", width=W - 16)

    def hint_text(self):
        if self.state == "rec":
            return "space send · esc cancel"
        if self.state in ("stt", "ask"):
            return "esc stop"
        if self.speaking():
            return "esc hush · space talk · m mute"
        parts = []
        if voice.can_listen():
            parts.append("space talk")
        parts.append("t type")
        if voice.can_speak():
            parts.append("m " + ("unmute" if self.muted else "mute"))
        return " · ".join(parts + ["esc back"])

    def keys_help(self):
        keys = []
        if voice.can_listen():
            keys.append(("space", "talk; space again sends"))
        keys.append(("t", "type a request instead"))
        if voice.can_speak():
            keys.append(("m", "mute or unmute spoken answers"))
        if voice.can_listen() and len(voice.SPEECH_HOSTS) > 1:
            keys.append(("shift+alt", "pick where speech runs (%s)"
                         % " / ".join(voice.speech_label(h) for h in voice.SPEECH_HOSTS)))
        if voice.can_listen():
            keys.append(("shift+space", "hands-free on/off (%s): it listens again after each answer"
                         % ("on" if self.hands else "off")))
        keys.append(("esc", "stop listening or talking, then back to the list"))
        return keys

    def help(self):
        self.app.message(
            "Talk to Home Assistant. Your words go to the voice front (on the host you pick with "
            "shift+alt: pc or compute), then to Home Assistant's own assistant, which does simple "
            "things fast and locally: turn something on or off, read a sensor, tell you if something "
            "is on, the weather. Its answer is read aloud when you spoke.\n\n"
            "Names come from Home Assistant (aliases count). Anything harder or open-ended: the "
            "agent app, which can also control the house.\n\n"
            "shift+space is hands-free: it opens the mic again after each answer. Recordings are "
            "deleted once they're text.",
            title="home  talk", keys=self.keys_help())

    # ---- speech-host picker (shift+alt)
    def pick_host(self):
        app = self.app
        hosts = list(voice.SPEECH_HOSTS)
        if len(hosts) < 2:
            return
        cur = hosts.index(voice.SPEECH["host"]) if voice.SPEECH["host"] in hosts else 0
        old, app.esc_quits = app.esc_quits, False
        try:
            while app.running:
                app.clear()
                app.title("hass  talk", right="voice")
                app.text(10, TOP, "where speech runs", size=11, color=cp0.DIM)
                y = TOP + 18
                for i, h in enumerate(hosts):
                    on = i == cur
                    if on:
                        app.rect(4, y, W - 8, 18, fill=cp0.WHITE)
                    fg = cp0.BLACK if on else cp0.WHITE
                    if h == voice.SPEECH["host"]:
                        app.draw.ellipse((10, y + 6, 15, y + 11), fill=fg)
                    app.text(22, y + 1, voice.speech_label(h), size=14, color=fg)
                    y += 20
                app.hint("up/down · enter pick · esc")
                app.show()
                for k in app.keys(0.3):
                    if k.name in ("up", "f", "k"):
                        cur = (cur - 1) % len(hosts)
                    elif k.name in ("down", "x", "j"):
                        cur = (cur + 1) % len(hosts)
                    elif k.name == "enter":
                        voice.set_speech_host(hosts[cur])
                        _save_state(voice_host=voice.SPEECH["host"])
                        return
                    elif k.name in ("esc", "del"):
                        return
        finally:
            app.esc_quits = old

    def set_hands(self, on):
        self.hands = on and voice.can_listen()
        _save_state(hands_free=self.hands)
        self._rearm = time.time() if self.hands and self.state == "idle" else None
        cp0.tone(1320 if self.hands else 660, 60)       # the ? page explains what it does

    # ---- loop
    def on_key(self, k):
        n = k.name
        if self.state == "rec":
            if n == "esc":
                self.rec.cancel()
                self.rec, self.state = None, "idle"
            elif n in ("space", "enter"):
                self.send_take()
            return True
        if self.state in ("stt", "ask"):
            if n == "esc":
                if self.rec is not None:
                    self.rec.cancel()
                self.job, self.rec, self.state = None, None, "idle"
            return True
        if n == "esc":
            if self.speaking():
                self.hush()
                return True
            return False
        if n == "alt" and k.shift:
            self.pick_host()
        elif n == "space" and k.shift:
            self.set_hands(not self.hands)
        elif n == "space":
            self.listen()
        elif n == "t":
            self.type_it()
        elif n == "m" and voice.can_speak():
            self.muted = not self.muted
            if self.muted:
                self.hush()
        elif k.ch == "?" or n in ("?", "help"):
            self.help()
        return True


def run(app, start="voice", data=None):
    """The talk screen. start: 'voice' listens at once, 'type' asks for text.
    data: the home app's last fetch, for example sentences."""
    voice.FAKE = ha.FAKE
    import cp0agent
    cp0agent.FAKE = cp0agent.FAKE or ha.FAKE          # fake the mic/STT in previews too
    t = Talk(app, data)
    old, app.esc_quits = app.esc_quits, False
    try:
        if start == "voice":
            t.listen()
        elif start == "type":
            t.type_it()
        while app.running:
            t.tick()
            t.draw()
            busy = t.state != "idle" or t.speaking()
            for k in app.keys(0.07 if t.state == "rec" else 0.25 if busy else 0.5):
                if not t.on_key(k):
                    return
    finally:
        t.hush()
        if t.rec is not None:
            t.rec.cancel()
        app.esc_quits = old
