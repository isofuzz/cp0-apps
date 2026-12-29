#!/usr/bin/env python3
"""news: listen to your audio news briefings from Audiobookshelf.

Newest edition first, one line each ("fri 26 morning", length, new / 40% /
played). Enter plays, and audio starts as soon as the first bytes arrive. The
edition streams from Audiobookshelf while a copy downloads into RAM; once that
copy is whole, a Wi-Fi drop doesn't matter. Nothing is saved to the card, and
the RAM is freed when you stop (s), it ends, or the app quits.
Where you are is shared with Audiobookshelf, so the phone picks up there too.

Downloads happen only while the app is open. Esc while playing goes home and
keeps playing (the app runs behind; the lock screen shows it); open news again
to get back. Esc while stopped quits.

abs_api.py is the server client, player.py drives mpv, link.py talks to the shell.
Set NEWS_URL in ~/.config/cp0/settings; the API key goes in
~/.config/cp0/tokens/abs-token (or `cp0-secret set abs-token`).

`run --play` (any other arguments are ignored) starts the newest edition not
yet played as soon as the list is in: a shortcut for the agent, and how the
real-shell tests start it without a key.

Preview without a device or server (sample list, fake player):
    tools/cp0-preview apps/news
    tools/cp0-preview apps/news "wait:1 enter wait:2 c z m x s esc"
    CP0_DEMO_OFFLINE=1 tools/cp0-preview apps/news
    CP0_DEMO_SETUP=1 tools/cp0-preview apps/news
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import abs_api as absc
import link as linkmod
import player as playermod

W, H = cp0.W, cp0.H
Y0, ROW, ROWS = 29, 17, 6           # list
BAR_Y = 134                         # progress band
SYNC_EVERY = 30                     # seconds between position saves while playing
BACK, FWD = 15, 30

KEYS = [("enter", "play / pause"), ("up/down", "pick an edition"),
        ("left/right", "back 15 s / ahead 30 s"), ("n", "play the next one down"),
        ("m", "mark played / not played"), ("s", "stop and free the audio"),
        ("r", "refresh the list"), ("esc", "home, keeps playing (quits when stopped)")]
ABOUT = ("Editions come from the News Brief podcast in Audiobookshelf. The list "
         "loads only while news is open, and the last one shows right away, "
         "greyed when offline.\n\n"
         "Audio streams into RAM and is gone when you stop, when it ends or when "
         "you quit. Nothing is saved to the card.\n\n"
         "Your place is saved to Audiobookshelf every 30 s, on pause and on stop, "
         "so the phone carries on from here and the other way round. Offline, it "
         "waits on the device and goes up on the next refresh.\n\n"
         "Playing behind other apps or with the screen dark, the lock screen "
         "shows it and Fn+q pauses.\n\n"
         "Setup: NEWS_URL in ~/.config/cp0/settings is the Audiobookshelf address, "
         "and its API key goes in ~/.config/cp0/tokens/abs-token (cp0-secret set abs-token). "
         "The key is never shown.")


class NewsApp(cp0.App):
    """cp0.App that stops drawing and lets go of the keyboard while the shell
    has it running behind (link.py)."""

    def __init__(self, link):
        self.link = link
        super().__init__("news", fps=10)

    def show(self):
        if self.link.paused:
            return
        super().show()

    def keys(self, timeout=None, raw=False):
        if self.link.paused:
            if self._kfd >= 0:
                os.close(self._kfd)
                self._kfd = -1
                self._esc_down = None
                self._mods = {k: False for k in self._mods}
            self.link.changed.wait(1.0 if timeout is None else timeout)
            self.link.changed.clear()
            return []
        if self._kfd < 0 and not cp0.HEADLESS:
            self._kfd = cp0._evdev_keyboard()
            self._last_raw = None            # back in front: draw it all
        return super().keys(timeout, raw)


def mmss(s):
    s = int(max(0, s or 0))
    return "%d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60) if s >= 3600 else "%d:%02d" % (s // 60, s % 60)


def tag(ep):
    if ep.get("fin"):
        return "played"
    pos, dur = ep.get("pos") or 0, ep.get("dur") or 0
    if pos > 15 and dur:
        return "%d%%" % max(1, min(99, round(100 * pos / dur)))
    return "new"


class News:
    def __init__(self):
        self.link = linkmod.Link()
        self.app = NewsApp(self.link)
        self.app.esc_quits = False
        fake = cp0.HEADLESS or os.environ.get("CP0_NEWS_FAKE_PLAYER") == "1"
        self.player = playermod.FakePlayer() if fake else playermod.Player()
        if not fake:
            playermod.clear_copies()       # a copy left by a crash
        self.eps, _ = absc.cached()
        self.online = None                 # None = checking
        self.setup = None
        self.err = None
        self.sel = 0
        self.top = 0
        self.cur = None                    # the episode loaded in mpv
        self.st = None                     # mpv state, last poll
        self.was_paused = False
        self.last_sync = 0.0
        self.syncing = None
        self.note = None                   # (text, until)
        self.job = None
        self.autoplay = "--play" in sys.argv[1:]
        self.started = 0.0
        self.refresh()

    # ---- data
    def refresh(self):
        if self.job and not self.job["done"]:
            return
        self.online = None
        self.job = self.app.background(absc.refresh)

    def _refreshed(self):
        j, self.job = self.job, None
        if "error" in j:
            e = j["error"]
            if e.startswith("Setup:"):
                self.setup = e.split(":", 1)[1].strip()
                self.online = None
            else:
                self.online = False
                self.err = e
            return
        self.setup = None
        self.online = True
        keep = self.eps[self.sel]["id"] if self.eps and self.sel < len(self.eps) else None
        live = {self.cur["id"]: self.cur} if self.cur else {}
        eps = j["result"]["episodes"]
        for i, e in enumerate(eps):        # the one playing keeps its live position
            if e["id"] in live:
                live_ep = live[e["id"]]
                live_ep.update({k: v for k, v in e.items() if k not in ("pos", "fin", "ts")})
                eps[i] = live_ep
        self.eps = eps
        ids = [e["id"] for e in eps]
        self.sel = ids.index(keep) if keep in ids else 0
        if self.autoplay and not self.cur:
            self.autoplay = False
            todo = [i for i, e in enumerate(eps) if not e.get("fin")]
            if todo:
                self.sel = todo[0]
                self.play(eps[self.sel])

    def sync(self, ep, pos, fin=False, wait=False):
        """Save a position: locally at once, then to ABS on a thread."""
        ep["pos"], ep["fin"] = pos, fin
        self.last_sync = time.time()
        if wait:
            try:
                absc.save_position(ep, pos, fin)
            except Exception:  # noqa: BLE001  (it's in the local state either way)
                pass
            return
        if self.syncing and not self.syncing["done"]:
            absc._remember(ep, pos, fin)   # goes up with the next push
            return
        self.syncing = self.app.background(absc.save_position, ep, pos, fin)

    # ---- playback
    def play(self, ep):
        if self.cur:
            self.stop()
        if self.online is False:
            self.say("offline")
            return
        if not absc.have_key() and not absc.FAKE:
            self.say("no key")
            return
        start = 0 if ep.get("fin") or (ep.get("pos") or 0) > (ep.get("dur") or 0) - 10 else ep.get("pos") or 0
        try:
            self.player.play(absc.stream_url(ep), absc.auth_header(), "news " + absc.label(ep),
                             start=start, size=ep.get("size") or 0, dur=ep.get("dur") or 0)
        except Exception as e:  # noqa: BLE001
            self.say(str(e)[:40])
            return
        ep["fin"] = False
        ep["pos"] = start
        self.cur = ep
        self.started = time.time()
        self.was_paused = False
        self.last_sync = time.time()

    def stop(self, wait=False):
        if not self.cur:
            return
        st = self.player.state() or self.st
        if st and st.get("pos") is not None:
            self.cur["pos"] = st["pos"]
        self.sync(self.cur, self.cur.get("pos") or 0, self.cur.get("fin", False), wait=wait)
        self.player.quit()
        self.cur = None
        self.st = None

    def tick(self):
        """Poll mpv: track the position, save it, notice the end."""
        if not self.cur:
            return
        st = self.player.state()
        if st is None:                     # mpv went away
            self.cur = None
            self.say("playback stopped")
            return
        self.st = st
        if st.get("gone") or (st["idle"] and st["pos"] is None and time.time() - self.started > 4):
            # mpv gave up on the file: pruned from the server (404) or unreadable.
            self.player.quit()
            self.cur = None
            self.st = None
            self.say("gone from the server")
            self.refresh()
            return
        if st["pos"] is not None:
            self.cur["pos"] = st["pos"]
        if st["dur"]:
            self.cur["dur"] = st["dur"]
        dur = self.cur.get("dur") or 0
        if st["eof"] and dur and (self.cur.get("pos") or 0) < dur - 30:
            # Ran out of audio well before the end: the stream broke and the
            # rest wasn't cached yet. Keep the place, don't call it played.
            ep = self.cur
            self.player.quit()
            self.cur = None
            self.st = None
            self.sync(ep, ep.get("pos") or 0)
            self.say("stream lost, enter resumes")
            return
        if st["eof"]:
            ep = self.cur
            self.player.quit()
            self.cur = None
            self.st = None
            self.sync(ep, ep.get("dur") or ep["pos"], True)
            self.say("played")
            return
        paused = st["paused"]
        if paused and not self.was_paused:
            self.sync(self.cur, self.cur["pos"])
        elif not paused and time.time() - self.last_sync >= SYNC_EVERY:
            self.sync(self.cur, self.cur["pos"])
        self.was_paused = paused

    def say(self, text):
        self.note = (text, time.time() + 2.5)

    # ---- keys
    def key(self, k):
        n = k.name
        eps = self.eps
        if n in ("up", "down") and eps:
            self.sel = max(0, min(len(eps) - 1, self.sel + (1 if n == "down" else -1)))
        elif n in ("enter", "play", "space") and eps:
            ep = eps[self.sel]
            if self.cur and self.cur["id"] == ep["id"]:
                self.player.toggle()
            else:
                self.play(ep)
        elif n in ("left", "right") and self.cur:
            self.player.seek(-BACK if n == "left" else FWD)
        elif n in ("n", "next") and eps:
            i = next((j for j, e in enumerate(eps) if self.cur and e["id"] == self.cur["id"]), self.sel)
            if i + 1 < len(eps):
                self.sel = i + 1
                self.play(eps[self.sel])
            else:
                self.say("that was the oldest")
        elif n == "s":
            self.stop()
        elif n == "m" and eps:
            ep = eps[self.sel]
            fin = not ep.get("fin")
            if self.cur and self.cur["id"] == ep["id"]:
                self.player.quit()
                self.cur = None
                self.st = None
            self.sync(ep, (ep.get("dur") or 0) if fin else 0, fin)
        elif n == "r":
            self.refresh()
        elif n in ("?", "help"):
            self.app.message(ABOUT, title="news", keys=KEYS)
        elif n == "esc":
            playing = self.cur and self.st and not self.st["paused"]
            if playing and self.link.ok:
                self.sync(self.cur, self.cur["pos"])
                self.link.leave()
            else:
                self.app.quit()

    # ---- drawing
    def draw(self):
        a = self.app
        a.clear()
        if self.online is None and self.job:
            right = "..."
        elif self.online:
            right = "online"
        elif self.online is False:
            right = "offline"
        else:
            right = "setup" if self.setup else ""
        a.title("news", right=right)
        if self.setup and not self.eps:
            for s, y, sz, c in [("setup needed", 52, 17, cp0.WHITE),
                                (self.setup[:44], 78, 12, cp0.MID),
                                ("see ? for how", 98, 12, cp0.DIM)]:
                a.text(0, y, s, size=sz, color=c, align="center", width=W)
            a.hint("r retry  ? help  esc quit")
            return
        if not self.eps:
            msg = "loading..." if self.job else ("offline, nothing saved yet" if self.online is False
                                                 else "no editions yet")
            a.text(0, 70, msg, size=14, color=cp0.MID, align="center", width=W)
            a.hint("r refresh  ? help  esc quit")
            return
        self.draw_list()
        self.draw_band()
        if self.note and time.time() < self.note[1]:
            a.hint(self.note[0])
        else:
            self.note = None
            a.hint("enter play  z c skip  n next  s stop  ? keys")

    def draw_list(self):
        a, eps = self.app, self.eps
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + ROWS:
            self.top = self.sel - ROWS + 1
        self.top = max(0, min(self.top, max(0, len(eps) - ROWS)))
        dim = self.online is False
        for i in range(self.top, min(len(eps), self.top + ROWS)):
            ep = eps[i]
            y = Y0 + (i - self.top) * ROW
            on = i == self.sel
            if on:
                a.rect(4, y, W - 8, ROW - 1, fill=cp0.MID if dim else cp0.WHITE)
            fg = cp0.BLACK if on else (cp0.DIM if dim or ep.get("fin") else cp0.WHITE)
            if self.cur and self.cur["id"] == ep["id"]:
                self.mark(10, y + 4, fg, paused=bool(self.st and self.st["paused"]))
            a.text(22, y + 1, absc.label(ep), size=13, color=fg)
            t = tag(ep)
            right = "%dm  %s" % (round((ep.get("dur") or 0) / 60), t)
            tc = cp0.BLACK if on else (cp0.DIM if dim or t == "played" else (cp0.WHITE if t == "new" else cp0.MID))
            a.text(10, y + 2, right, size=12, color=tc, align="right", width=W - 20)
        if len(eps) > ROWS:
            view = ROWS * ROW
            bh = max(6, view * ROWS // len(eps))
            by = Y0 + (view - bh) * self.top // max(1, len(eps) - ROWS)
            a.rect(W - 3, by, 2, bh, fill=cp0.DIM)

    def mark(self, x, y, color, paused):
        d = self.app.draw
        if paused:
            d.rectangle((x, y, x + 2, y + 7), fill=color)
            d.rectangle((x + 5, y, x + 7, y + 7), fill=color)
        else:
            d.polygon([(x, y), (x, y + 8), (x + 7, y + 4)], fill=color)

    def draw_band(self):
        a = self.app
        ep = self.cur or (self.eps[self.sel] if self.eps else None)
        if not ep:
            return
        dur = ep.get("dur") or 0
        pos = ep.get("pos") or 0
        if ep.get("fin") and not self.cur:
            pos = dur
        x0, x1 = 8, W - 8
        a.rect(x0, BAR_Y, x1 - x0, 5, color=cp0.DIM)
        if dur:
            if self.cur and self.st and self.st.get("cached"):
                cx = x0 + int((x1 - x0) * min(1, self.st["cached"] / dur))
                a.rect(x0, BAR_Y, max(1, cx - x0), 5, fill=cp0.DIM)
            px = x0 + int((x1 - x0) * min(1, pos / dur))
            if px > x0:
                a.rect(x0, BAR_Y, px - x0, 5, fill=cp0.WHITE)
        a.text(8, BAR_Y + 7, "%s / %s" % (mmss(pos), mmss(dur)), size=12, color=cp0.WHITE if self.cur else cp0.MID)
        if self.cur and self.st:
            state = "loading" if self.st["buffering"] and not self.st["paused"] else (
                "paused" if self.st["paused"] else "playing")
        elif self.cur:
            state = "loading"
        else:
            state = ""
        if state:
            a.text(8, BAR_Y + 7, state, size=12, color=cp0.MID, align="right", width=W - 16)

    # ---- loop
    def run(self):
        a = self.app
        last_draw = 0.0
        try:
            while a.running:
                if self.job and self.job["done"]:
                    self._refreshed()
                    last_draw = 0.0
                if self.link.changed.is_set() and not self.link.paused:
                    self.link.changed.clear()
                    last_draw = 0.0              # back in front
                self.tick()
                if not self.link.paused:
                    now = time.time()
                    if now - last_draw > (0.5 if self.cur or self.job or self.note else 2.0):
                        self.draw()
                        a.show()
                        last_draw = now
                ks = a.keys(0.2 if not self.link.paused else 1.0)
                for k in ks:
                    self.key(k)
                if ks:
                    last_draw = 0.0
        finally:
            self.stop(wait=True)


def main():
    News().run()


if __name__ == "__main__":
    main()
