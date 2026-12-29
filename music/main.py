#!/usr/bin/env python3
"""music: stream music from a Navidrome or other Subsonic-compatible server.

Browse, pick, then a now-playing screen with a progress bar. Audio is played
by mpv with no window, controlled over its JSON IPC socket. Tracks are
streamed, not downloaded, so nothing is written to /tmp or the disk, and mpv
is stopped when the app exits.

Settings (~/.config/cp0/settings, or env CP0_<NAME>):
    MUSIC_URL         the server, e.g. https://music.example.com
    MUSIC_VERIFY_TLS  set to 0 for a server with a self-signed or private-CA
                      certificate (default: verify)
Login, set once on the device:
    cp0-secret set NAVIDROME_USER
    cp0-secret set NAVIDROME_PASS

Preview without a device:  tools/cp0-preview apps/jukebox --no-net
"""
import hashlib
import json
import os
import random
import re
import shutil
import socket
import string
import subprocess
import tempfile
import time
import urllib.parse

import cp0

try:
    import requests
    import urllib3
    urllib3.disable_warnings()
except ImportError:
    requests = None

CLIENT = "cp0jukebox"
API = "1.16.1"
# tools/cp0-preview --no-net sets this: sample data, no network.
NO_NET = os.environ.get("CP0_NO_NET") == "1"
# preview-only: exercise the empty-library and server-error screens.
DEMO_EMPTY = os.environ.get("CP0_DEMO_EMPTY") == "1"
DEMO_ERROR = os.environ.get("CP0_DEMO_ERROR") == "1"


def _setting(name):
    if hasattr(cp0, "setting"):
        return cp0.setting(name)
    return os.environ.get("CP0_" + name)


URL_KEY = "MUSIC_URL"


def cfg():
    # older installs kept the URL in the secret NAVIDROME_URL
    url = (_setting(URL_KEY) or cp0.secret("NAVIDROME_URL") or "").rstrip("/")
    user, pw = cp0.secret("NAVIDROME_USER"), cp0.secret("NAVIDROME_PASS")
    if NO_NET and not (user and pw):
        user = pw = "demo"
    return url, user, pw


def _verify_for(url):
    """Verify TLS unless MUSIC_VERIFY_TLS=0. Verifying by default keeps the
    password from going to an impostor server."""
    return _setting("MUSIC_VERIFY_TLS") != "0"


def _demo(view):
    if DEMO_EMPTY:
        albums = songs = []
    else:
        albums = [{"id": "a1", "name": "Selected Ambient Works", "artist": "Aphex Twin"},
                  {"id": "a2", "name": "Discovery", "artist": "Daft Punk"},
                  {"id": "a3", "name": "In Rainbows", "artist": "Radiohead"}]
        songs = [{"id": "s1", "title": "Xtal", "artist": "Aphex Twin", "duration": 293},
                 {"id": "s2", "title": "Digeridoo", "artist": "Aphex Twin", "duration": 350}]
    return {
        "ping": {},
        "getAlbumList2": {"albumList2": {"album": albums}},
        "search3": {"searchResult3": {"album": albums, "song": songs}},
        "getAlbum": {"album": {"song": songs}},
        "getArtists": {"artists": {"index": [] if DEMO_EMPTY else [{"artist": [{"id": "ar1", "name": "Aphex Twin"}]}]}},
        "getArtist": {"artist": {"name": "Aphex Twin", "album": albums}},
        "getPlaylists": {"playlists": {"playlist": [] if DEMO_EMPTY else [{"id": "p1", "name": "Focus", "songCount": 12}]}},
        "getPlaylist": {"playlist": {"entry": songs}},
    }.get(view, {})


# ---------------------------------------------------------------- Subsonic

def _auth():
    url, user, pw = cfg()
    salt = "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(8))
    token = hashlib.md5((pw + salt).encode()).hexdigest()
    return url, {"u": user, "t": token, "s": salt, "v": API, "c": CLIENT, "f": "json"}


_QUERY = re.compile(r"(https?://[^\s?#'\"]*)[?#][^\s'\"]*")
_AUTHP = re.compile(r"\b(u|t|s|p)=[^&\s'\"]+")


def scrub(msg):
    """An error message with every URL's query string cut off: Subsonic sends the
    user, token and salt in the query, and errors get shown on screen."""
    msg = _QUERY.sub(r"\1?...", str(msg))
    return _AUTHP.sub(r"\1=...", msg)


def sub(view, **params):
    if NO_NET:
        if DEMO_ERROR and view != "ping":
            raise RuntimeError("connection refused")
        return _demo(view)
    url, base = _auth()
    base.update(params)
    try:
        r = requests.get("%s/rest/%s.view" % (url, view), params=base, timeout=15, verify=_verify_for(url))
        r.raise_for_status()
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        # `from None`: the original exception (and its URL) stays out of tracebacks
        raise RuntimeError(scrub("%s: %s" % (type(e).__name__, e))) from None
    resp = data.get("subsonic-response", {}) if isinstance(data, dict) else {}
    if resp.get("status") != "ok":
        raise RuntimeError(resp.get("error", {}).get("message", "server error"))
    return resp


def stream_url(song_id, max_bitrate=0):
    url, base = _auth()
    base["id"] = song_id
    if max_bitrate:
        base["maxBitRate"] = max_bitrate
        base["format"] = "mp3"
    return "%s/rest/stream.view?%s" % (url, urllib.parse.urlencode(base))


# ---------------------------------------------------------------- mpv backend

def _sock_path():
    """mpv's IPC socket: in XDG_RUNTIME_DIR (private to the user), else in a fresh
    0700 temp dir, never a guessable name in shared /tmp."""
    rd = os.environ.get("XDG_RUNTIME_DIR")
    if rd and os.path.isdir(rd):
        return os.path.join(rd, "jukebox-mpv.sock"), None
    d = tempfile.mkdtemp(prefix="jukebox-")
    return os.path.join(d, "mpv.sock"), d


class Player:
    def __init__(self):
        self.proc = None
        self.sock = None
        self.path = self.tmpdir = None
        self._buf = b""
        self._rid = 0

    def _connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(1.5)
            s.connect(self.path)
        except OSError:
            s.close()
            self.sock = None
            return False
        self.sock, self._buf = s, b""
        return True

    def _drop_sock(self):
        try:
            if self.sock and self.sock != "fake":
                self.sock.close()
        except OSError:
            pass
        self.sock, self._buf = None, b""

    def start(self):
        if cp0.HEADLESS:
            self.sock = "fake"
            self._t0 = time.time()
            return
        if self.proc and self.proc.poll() is None:
            if self.sock or self._connect():
                return
            self.stop()                 # mpv alive but its socket is gone: restart it
        if self.path is None:
            self.path, self.tmpdir = _sock_path()
        try:
            os.unlink(self.path)
        except OSError:
            pass
        self.proc = subprocess.Popen(
            ["mpv", "--no-video", "--no-config", "--idle=yes", "--no-terminal",
             "--really-quiet", "--ao=pulse", "--cache=yes", "--cache-secs=30",
             "--demuxer-max-bytes=16MiB", "--input-ipc-server=" + self.path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
            if os.path.exists(self.path):
                break
            time.sleep(0.05)
        self._connect()

    def _cmd(self, *args):
        if cp0.HEADLESS:
            if args[:2] == ("get_property", "time-pos"):
                return time.time() - getattr(self, "_t0", time.time())
            if args[:2] == ("get_property", "duration"):
                return 293
            if args[:2] == ("get_property", "playlist-pos"):
                return 0
            if args[:2] == ("get_property", "pause"):
                return False
            return None
        if not self.sock:
            return None
        # mpv also sends unsolicited event lines, and a reply that timed out may
        # still arrive later: keep one buffer across calls and only take the line
        # whose request_id is ours.
        self._rid += 1
        rid = self._rid
        try:
            self.sock.sendall((json.dumps({"command": list(args), "request_id": rid}) + "\n").encode())
        except OSError:                 # can't even send (incl. timeout): the link is dead
            self._drop_sock()           # start() reconnects or restarts mpv
            return None
        try:
            deadline = time.time() + 1.5
            while True:
                while b"\n" in self._buf:
                    line, self._buf = self._buf.split(b"\n", 1)
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(msg, dict) and msg.get("request_id") == rid:
                        return msg.get("data")
                if time.time() >= deadline:
                    return None
                chunk = self.sock.recv(4096)
                if not chunk:
                    raise OSError("mpv closed the socket")
                self._buf += chunk
        except socket.timeout:
            return None
        except OSError:
            self._drop_sock()           # start() reconnects or restarts mpv
            return None

    def play(self, urls):
        if not urls:
            return
        self._cmd("loadfile", urls[0], "replace")
        for u in urls[1:]:
            self._cmd("loadfile", u, "append")
        self._cmd("set_property", "pause", False)

    def prop(self, name):
        return self._cmd("get_property", name)

    def toggle(self):
        self._cmd("set_property", "pause", not bool(self.prop("pause")))

    def next(self):
        self._cmd("playlist-next")

    def prev(self):
        self._cmd("playlist-prev")

    def seek(self, s):
        self._cmd("seek", s, "relative")

    def stop(self):
        try:
            if self.proc and self.proc.poll() is None:
                self._cmd("quit")
                self.proc.wait(timeout=2)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        self._drop_sock()
        self.proc = None
        if self.path:
            try:
                os.unlink(self.path)
            except OSError:
                pass
        if self.tmpdir:
            shutil.rmtree(self.tmpdir, ignore_errors=True)
            self.path = self.tmpdir = None


# ---------------------------------------------------------------- UI helpers

def load(app, label, fn):
    """Run a slow network call without freezing the UI. Returns the result, or
    None after showing the error (or on Esc)."""
    app.busy(label)
    job = app.background(fn)
    while app.running and not job["done"]:
        app.keys(0.1)
    if not app.running:
        return None
    if "error" in job:
        app.message("could not reach the server:\n\n" + scrub(job["error"]), "music")
        return None
    return job.get("result")


def fit(s, n=32):
    """Trim a list label to fit a 320 px row."""
    s = str(s)
    return s if len(s) <= n else s[:n]


def mmss(s):
    try:
        s = int(s)
        return "%d:%02d" % (s // 60, s % 60)
    except (TypeError, ValueError):
        return "0:00"


NOW_KEYS = [("space", "play / pause"), ("n/right", "next track"),
            ("b", "previous track"), ("up", "seek forward 15s"),
            ("down", "seek back 15s"), ("left/del", "back to the list")]
NOW_ABOUT = "plays through mpv on the device; the queue is the list you opened."


def now_playing(app, player, queue):
    """Now-playing screen: title, artist, progress bar, transport keys."""
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            for k in app.keys(0.25):
                if k.name in ("esc", "del", "left"):
                    return
                elif k.name == "space":
                    player.toggle()
                elif k.name in ("n", "next", "right"):
                    player.next()
                elif k.name in ("b", "prev"):
                    player.prev()
                elif k.name in ("f", "up"):
                    player.seek(15)
                elif k.name in ("d", "down"):
                    player.seek(-15)
                elif k.name in ("?", "help"):
                    app.message(NOW_ABOUT, title="music  help", keys=NOW_KEYS)
            ended = bool(player.prop("idle-active"))
            pos = player.prop("playlist-pos")
            idx = int(pos) if isinstance(pos, (int, float)) and pos >= 0 else 0
            idx = max(0, min(idx, len(queue) - 1))
            song = queue[idx]
            t = player.prop("time-pos") or 0
            dur = player.prop("duration") or song.get("dur") or 0
            paused = bool(player.prop("pause"))
            app.clear()
            app.title("music", "%d/%d" % (idx + 1, len(queue)))
            app.text(8, 36, song["title"][:34], size=17, bold=True)
            app.text(8, 58, song["artist"][:36], size=13, color=cp0.MID)
            frac = 1.0 if ended else ((t / dur) if dur else 0)
            app.rect(8, 92, cp0.W - 16, 8, color=cp0.DIM)
            fillw = int((cp0.W - 16) * max(0, min(1, frac)))
            if fillw >= 1:
                app.rect(8, 92, fillw, 8, fill=cp0.WHITE)
            app.text(8, 104, mmss(t), size=12, color=cp0.MID)
            app.text(8, 104, mmss(dur), size=12, color=cp0.MID, align="right", width=cp0.W - 16)
            state = "ended" if ended else ("paused" if paused else "playing")
            app.text(0, 122, state, size=13,
                     color=cp0.DIM if (ended or paused) else cp0.WHITE,
                     align="center", width=cp0.W)
            app.hint("space play · n/b skip · f/d seek · ? help")
            app.show()
            if player.proc and player.proc.poll() is not None:
                return
    finally:
        app.esc_quits = old


def play_songs(app, player, songs, start=0):
    if not songs:
        app.message("no tracks here", "music")
        return
    songs = songs[start:] + songs[:start]
    player.start()
    if not player.sock:
        app.message("mpv did not start.\nIs it installed? (sudo apt install mpv)", "music")
        return
    player.play([stream_url(s["id"]) for s in songs])
    queue = [{"title": s.get("title", "?"), "artist": s.get("artist", ""),
              "dur": s.get("duration", 0)} for s in songs]
    now_playing(app, player, queue)


# ---------------------------------------------------------------- browse flows

def album_screen(app, player, album_id, name):
    resp = load(app, "opening album...", lambda: sub("getAlbum", id=album_id))
    if not resp:
        return
    songs = resp.get("album", {}).get("song", [])
    if not songs:
        app.message("this album has no tracks", "music")
        return
    labels = ["play all (%d)" % len(songs)] + [fit(s.get("title", "?")) for s in songs]
    sel = 0
    while app.running:
        i = app.menu(labels, name[:30], selected=sel, hint="enter play  esc back")
        if i is None:
            return
        sel = i
        play_songs(app, player, songs, 0 if i == 0 else i - 1)


def album_list(app, player, listtype, title):
    resp = load(app, "loading...", lambda: sub("getAlbumList2", type=listtype, size=100))
    if not resp:
        return
    albums = resp.get("albumList2", {}).get("album", [])
    if not albums:
        app.message("nothing here yet", title)
        return
    labels = [fit("%s - %s" % (a.get("artist", "?"), a.get("name", "?"))) for a in albums]
    sel = 0
    while app.running:
        i = app.menu(labels, title, selected=sel, hint="enter open  esc back")
        if i is None:
            return
        sel = i
        album_screen(app, player, albums[i]["id"], labels[i])


def artists_flow(app, player):
    resp = load(app, "loading artists...", lambda: sub("getArtists"))
    if not resp:
        return
    artists = [a for grp in resp.get("artists", {}).get("index", []) for a in grp.get("artist", [])]
    if not artists:
        app.message("no artists in the library", "music")
        return
    labels = [fit(a.get("name", "?")) for a in artists]
    sel = 0
    while app.running:
        i = app.menu(labels, "artists", selected=sel, hint="enter open  esc back")
        if i is None:
            return
        sel = i
        ar = load(app, labels[i] + "...", lambda aid=artists[i]["id"]: sub("getArtist", id=aid))
        if not ar:
            continue
        albums = ar.get("artist", {}).get("album", [])
        if not albums:
            app.message("no albums for this artist", "music")
            continue
        al = [fit(a.get("name", "?")) for a in albums]
        asel = 0
        while app.running:
            j = app.menu(al, labels[i][:30], selected=asel, hint="enter open  esc back")
            if j is None:
                break
            asel = j
            album_screen(app, player, albums[j]["id"], al[j])


def search_flow(app, player):
    q = app.input("search artist, album or song", secret=False)
    if not q:
        return
    resp = load(app, "searching...", lambda: sub("search3", query=q, songCount=50, albumCount=30, artistCount=0))
    if not resp:
        return
    sr = resp.get("searchResult3", {})
    albums = sr.get("album", [])
    songs = sr.get("song", [])
    if not albums and not songs:
        app.message("no matches for '%s'" % q, "music")
        return
    labels = [fit("[album] %s - %s" % (a.get("artist", "?"), a.get("name", "?"))) for a in albums]
    labels += [fit("%s - %s" % (s.get("artist", "?"), s.get("title", "?"))) for s in songs]
    sel = 0
    while app.running:
        i = app.menu(labels, "'%s'" % q[:20], selected=sel, hint="enter play  esc back")
        if i is None:
            return
        sel = i
        if i < len(albums):
            album_screen(app, player, albums[i]["id"], labels[i])
        else:
            play_songs(app, player, songs, i - len(albums))


def playlists_flow(app, player):
    resp = load(app, "loading playlists...", lambda: sub("getPlaylists"))
    if not resp:
        return
    pls = resp.get("playlists", {}).get("playlist", [])
    if not pls:
        app.message("no playlists yet", "music")
        return
    labels = [fit("%s (%d)" % (p.get("name", "?"), p.get("songCount", 0))) for p in pls]
    sel = 0
    while app.running:
        i = app.menu(labels, "playlists", selected=sel, hint="enter play  esc back")
        if i is None:
            return
        sel = i
        pl = load(app, labels[i] + "...", lambda pid=pls[i]["id"]: sub("getPlaylist", id=pid))
        if pl:
            play_songs(app, player, pl.get("playlist", {}).get("entry", []), 0)


# ---------------------------------------------------------------- main

def main():
    app = cp0.App("music", fps=8)
    if requests is None:
        app.message("python 'requests' is missing on this device.", "music")
        return
    url, user, pw = cfg()
    if not url and not NO_NET:
        app.message("No music server set.\n\nSet %s in\n~/.config/cp0/settings" % URL_KEY,
                    "music")
        return
    if not (user and pw):
        app.message("No Navidrome login set.\n\nIn a terminal on the device:\n"
                    "  cp0-secret set NAVIDROME_USER\n  cp0-secret set NAVIDROME_PASS",
                    "music")
        return
    # check the server first so a failure shows a message, not a blank screen
    while load(app, "connecting...", lambda: sub("ping")) is None:
        if not app.running or app.menu(["retry", "quit"], "music",
                                       hint="couldn't reach the server") != 0:
            return
    player = Player()
    home = ["search", "recently added", "most played", "random albums", "starred", "artists", "playlists"]
    sel = 0
    try:
        while app.running:
            i = app.menu(home, "music", selected=sel, hint="enter open  esc quit")
            if i is None:
                return
            sel = i
            try:
                if i == 0:
                    search_flow(app, player)
                elif i == 1:
                    album_list(app, player, "newest", "recently added")
                elif i == 2:
                    album_list(app, player, "frequent", "most played")
                elif i == 3:
                    album_list(app, player, "random", "random albums")
                elif i == 4:
                    album_list(app, player, "starred", "starred")
                elif i == 5:
                    artists_flow(app, player)
                elif i == 6:
                    playlists_flow(app, player)
            except Exception as e:  # noqa: BLE001
                app.message("error:\n\n%s" % scrub(e), "music")
    finally:
        player.stop()


if __name__ == "__main__":
    main()
