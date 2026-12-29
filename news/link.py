"""The gh0st shell link, just the part a player needs.

The shell hands every app one end of a socketpair in GH0ST_SHELL_FD
(gh0st docs/apps.md, "Shell link"). An app that says `hello` is linked, and a
linked app whose .desktop has X-Gh0st-Background=true runs on behind other apps
and with the screen dark instead of being frozen: the shell sends `pause`, the
app stops drawing and closes the keyboard, answers `paused`, and gets `resume`
when it's back in front. `leave` steps back home without closing.

cp0.py doesn't speak the link, so news does it here. Without a shell (ssh,
headless tests) `Link.ok` is False and every call is a no-op.
"""
import fcntl
import os
import socket
import threading


class Link:
    def __init__(self):
        self.ok = False
        self.paused = False
        self.changed = threading.Event()     # set on pause/resume, for the main loop
        self._sock = None
        fd = os.environ.get("GH0ST_SHELL_FD", "")
        if not fd.isdigit():
            return
        try:
            n = int(fd)
            fcntl.fcntl(n, fcntl.F_SETFD, fcntl.fcntl(n, fcntl.F_GETFD) | fcntl.FD_CLOEXEC)
            self._sock = socket.socket(fileno=n)     # family/type read from the fd
        except (OSError, ValueError):
            self._sock = None
            return
        os.environ.pop("GH0ST_SHELL_FD", None)   # children (mpv) don't get it
        self.ok = True
        self.send("hello", "5")
        threading.Thread(target=self._read, daemon=True).start()

    def send(self, *fields):
        if not self._sock:
            return
        try:
            self._sock.send("\t".join(fields).encode(), socket.MSG_NOSIGNAL)
        except OSError:
            pass

    def leave(self):
        """Back to home (or the opener); we keep running behind."""
        self.send("leave")

    def toast(self, text):
        self.send("toast", text)

    def _read(self):
        while True:
            try:
                msg = self._sock.recv(8192)
            except OSError:
                return
            if not msg:
                return                          # shell gone: keep running
            verb = msg.decode("utf-8", "replace").split("\t", 1)[0]
            if verb == "pause":
                self.paused = True
                self.send("paused")
                self.changed.set()
            elif verb == "resume":
                self.paused = False
                self.changed.set()
