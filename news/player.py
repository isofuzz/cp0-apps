"""mpv as the news player: one edition at a time, no window, audio kept in RAM.

Playback starts at once on the HTTP stream (mpv, small cache), and the same file
downloads alongside into /dev/shm (RAM, 0700). Once it's all there, mpv switches
to that copy at the same spot, so a Wi-Fi drop from then on can't touch the
edition. The copy is deleted on stop, at the end and when the app quits, and
stale ones are cleared on the next start: nothing goes to the SD card.

Why not mpv's own cache: it keeps parsed packets, about 4x the file for a 24 kHz
MP3 (46 MB for a 12 MB edition, measured), so the raw file in tmpfs is far
cheaper. If RAM is short (less than FLOOR left after the file, e.g. the long
recap), it only streams, and mpv retries a dropped connection.

Control is mpv's JSON IPC socket in $XDG_RUNTIME_DIR. The ABS key goes to mpv
as an http header over that socket and to the download in memory, never in argv
or a URL (MPRIS shows the URL). With mpv-mpris, mpv is an MPRIS player: the lock
screen shows it and Fn+Q/W/E reach it.

Headless (tests, previews) uses FakePlayer, which only counts time.
"""
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

try:
    import cp0
    _setting = cp0.setting
except Exception:  # noqa: BLE001
    def _setting(name, default=None):
        return os.environ.get("CP0_" + name, default)

MPRIS = "/usr/lib/mpv-mpris/mpris.so"
FLOOR = 80 * 2**20               # RAM left free after the in-RAM copy (earlyoom acts at ~33 MB)
SHM = "/dev/shm/cp0-news-%d" % os.getuid()
CACHE = 8 * 2**20                # mpv's own cache while it streams


def mem_available():
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def clear_copies():
    shutil.rmtree(SHM, ignore_errors=True)


class Fetch:
    """Downloads one edition into SHM on a thread, resuming with Range after a
    dropped connection, for up to RETRY_FOR seconds of trying."""
    RETRY_FOR = 900

    def __init__(self, url, header, size):
        self.url, self.header, self.size = url, header, size
        os.makedirs(SHM, mode=0o700, exist_ok=True)
        self.path = os.path.join(SHM, "edition.mp3")
        self.got = 0
        self.done = False
        self.failed = None
        self._stop = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        part = self.path + ".part"
        give_up = time.time() + self.RETRY_FOR
        wait = 1
        try:
            with open(part, "wb") as out:
                while not self._stop:
                    try:
                        req = urllib.request.Request(self.url)
                        if self.header:
                            k, _, v = self.header.partition(": ")
                            req.add_header(k, v)
                        if self.got:
                            req.add_header("Range", "bytes=%d-" % self.got)
                        with urllib.request.urlopen(req, timeout=20) as r:
                            if self.got and r.status != 206:
                                out.seek(0)
                                out.truncate()
                                self.got = 0
                            while not self._stop:
                                b = r.read(65536)
                                if not b:
                                    break
                                out.write(b)
                                self.got += len(b)
                        if self.size and self.got < self.size:
                            raise OSError("short read")
                        break
                    except urllib.error.HTTPError as e:
                        if e.code < 500:
                            self.failed = "http %d" % e.code
                            return
                        err = e
                    except OSError as e:
                        err = e
                    if time.time() > give_up:
                        self.failed = str(err)[:60]
                        return
                    time.sleep(wait)
                    wait = min(wait * 2, 30)
            if not self._stop:
                os.replace(part, self.path)
                self.done = True
        finally:
            if not self.done:
                try:
                    os.unlink(part)
                except OSError:
                    pass

    def cancel(self):
        self._stop = True
        for p in (self.path, self.path + ".part"):
            try:
                os.unlink(p)
            except OSError:
                pass


class Player:
    def __init__(self, sock_name="cp0-news-mpv.sock"):
        rt = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
        self.path = os.path.join(rt, sock_name)
        self.proc = None
        self.sock = None
        self._buf = b""
        self._rid = 0
        self.fetch = None
        self.local = False
        self.dur = 0
        self.start = 0

    # ---- process
    def alive(self):
        return self.proc is not None and self.proc.poll() is None and self.sock is not None

    def _start(self):
        self.quit()
        try:
            os.unlink(self.path)
        except OSError:
            pass
        args = ["mpv", "--no-config", "--no-video", "--idle=yes", "--keep-open=yes",
                "--no-terminal", "--really-quiet", "--ao=" + (_setting("NEWS_AO") or "pulse"),
                "--cache=yes", "--cache-on-disk=no", "--cache-secs=86400",
                "--demuxer-max-bytes=%d" % CACHE, "--demuxer-max-back-bytes=%d" % (CACHE // 2),
                # a dropped connection is retried instead of read as the end
                "--stream-lavf-o=reconnect=1,reconnect_on_network_error=1,reconnect_delay_max=30",
                "--input-ipc-server=" + self.path]
        vol = _setting("NEWS_VOLUME")       # NEWS_AO=null / NEWS_VOLUME=0: silent tests
        if vol:
            args.append("--volume=" + vol)
        if os.path.exists(MPRIS):
            args.append("--script=" + MPRIS)
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, close_fds=True)
        end = time.time() + 10            # a cold start reads mpv off the SD card
        while time.time() < end and not os.path.exists(self.path) and self.proc.poll() is None:
            time.sleep(0.03)
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(self.path)
            s.settimeout(1.0)
            self.sock = s
        except OSError:
            self.quit()
            raise RuntimeError("mpv did not start")

    def quit(self):
        if self.fetch:
            self.fetch.cancel()              # the RAM copy goes with the player
            self.fetch = None
        self.local = False
        if self.sock:
            try:
                self._send({"command": ["quit"]})
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc = None
        self._buf = b""
        try:
            os.unlink(self.path)
        except OSError:
            pass

    # ---- ipc
    def _send(self, msg):
        self.sock.sendall((json.dumps(msg) + "\n").encode())

    def cmd(self, *args):
        """Run a command; returns its data, or None on error / no mpv."""
        if not self.sock:
            return None
        self._rid += 1
        rid = self._rid
        try:
            self._send({"command": list(args), "request_id": rid})
            end = time.time() + 1.0
            while time.time() < end:
                while b"\n" in self._buf:
                    line, self._buf = self._buf.split(b"\n", 1)
                    try:
                        m = json.loads(line)
                    except ValueError:
                        continue
                    if m.get("request_id") == rid:
                        return m.get("data") if m.get("error") == "success" else None
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                self._buf += chunk
        except (OSError, ValueError):
            self.sock = None
        return None

    def prop(self, name):
        return self.cmd("get_property", name)

    # ---- playback
    def play(self, url, header, title, start=0, size=0, dur=0):
        self._start()
        self.dur, self.start = dur, start
        if size and mem_available() - size >= FLOOR:
            self.fetch = Fetch(url, header, size)
        if header:
            self.cmd("set_property", "http-header-fields", [header])
        self.cmd("set_property", "force-media-title", title)
        if start > 1:                       # one file per mpv, so a global start is fine
            self.cmd("set_property", "start", "%d" % int(start))
        self.cmd("loadfile", url, "replace")
        self.cmd("set_property", "pause", False)

    def toggle(self):
        """Play/pause; returns True when now paused."""
        p = self.prop("pause")
        self.cmd("set_property", "pause", not bool(p))
        return not bool(p)

    def set_pause(self, on):
        self.cmd("set_property", "pause", bool(on))

    def seek(self, s):
        self.cmd("seek", s, "relative+exact")

    def _go_local(self):
        """The whole edition is in RAM: carry on from that copy, same spot."""
        pos, paused = self.prop("time-pos"), self.prop("pause")
        if pos is None:                      # still opening the stream
            pos = self.start
        self.cmd("set_property", "start", "%.2f" % pos)
        self.cmd("set_property", "pause", bool(paused))
        self.cmd("loadfile", self.fetch.path, "replace")
        self.local = True

    def state(self):
        """{'pos', 'dur', 'paused', 'eof', 'idle', 'buffering', 'cached', 'ram'}
        or None. idle: mpv has no file (the load failed: gone from the server).
        cached: seconds that are safe from a Wi-Fi drop. ram: all of it is."""
        if not self.alive():
            return None
        if self.fetch and self.fetch.done and not self.local:
            self._go_local()
        pos = self.prop("time-pos")
        return {
            "pos": float(pos) if pos is not None else None,
            "dur": self.prop("duration"),
            "paused": bool(self.prop("pause")),
            "eof": bool(self.prop("eof-reached")),
            "idle": bool(self.prop("idle-active")),
            "buffering": bool(self.prop("paused-for-cache")) or pos is None,
            "cached": self._cached(),
            "ram": self.local,
            "gone": bool(self.fetch and (self.fetch.failed or "").startswith("http 4")),
        }

    def _cached(self):
        f = self.fetch
        if f and f.size and self.dur:
            return self.dur * min(1.0, f.got / f.size)
        return (self.prop("demuxer-cache-state") or {}).get("cache-end")


class FakePlayer:
    """Same calls, no audio: time runs while 'playing'."""

    def __init__(self, *a):
        self.on = False
        self.paused = False
        self.pos = 0.0
        self.dur = 0.0
        self._t = None
        self.gone = False

    def alive(self):
        return self.on

    def _tick(self):
        if self.on and not self.paused and self._t is not None:
            now = time.time()
            self.pos = min(self.dur, self.pos + (now - self._t) * 30)   # 30x, so tests see it move
            self._t = now

    def play(self, url, header, title, start=0, size=0, dur=0):
        self.gone = url.endswith("/gone")            # sample data: an edition already pruned
        self.on, self.paused, self.pos, self._t = True, False, float(start), time.time()
        self.dur = float(dur or 1560)

    def toggle(self):
        self._tick()
        self.paused = not self.paused
        self._t = time.time()
        return not self.paused

    def set_pause(self, on):
        self._tick()
        self.paused = bool(on)
        self._t = time.time()

    def seek(self, s):
        self._tick()
        self.pos = max(0.0, min(self.dur, self.pos + s))

    def state(self):
        if not self.on:
            return None
        if self.gone:
            return {"pos": None, "dur": None, "paused": False, "eof": False, "idle": True,
                    "buffering": True, "cached": None, "ram": False, "gone": True}
        self._tick()
        return {"pos": self.pos, "dur": self.dur, "paused": self.paused,
                "eof": self.pos >= self.dur, "idle": self.gone, "buffering": False, "cached": self.dur,
                "ram": True, "gone": False}

    def quit(self):
        self.on = False
