"""cp0: small app toolkit for the M5Stack CardputerZero (320x170 screen, built-in keyboard).

    import cp0
    app = cp0.App("dice")
    n = 1
    while app.running:
        for k in app.keys():                 # waits up to 1/fps s for keys
            if k.name == "enter": n = random.randint(1, 6)
        app.clear()
        app.title("dice")
        app.text(140, 60, str(n), size=40, bold=True)
        app.hint("enter roll  esc quit")
        app.show()

Rules the toolkit enforces so apps behave like the built-in ones:
  * Esc quits (set app.esc_quits = False to handle Esc yourself; holding Esc 0.5 s always quits).
  * The keyboard is shared, never grabbed; on exit it waits for keys to be released.
  * Fn volume / mute / brightness keys work inside every app.
  * SIGTERM / SIGINT quit cleanly; nothing keeps running after the app exits.

Testing without the screen (the launcher owns it while you develop):
    CP0_HEADLESS=1 CP0_KEYS="down down enter wait:1 esc" python3 app.py
  prints every text drawn on each shown frame and saves the last frame to
  CP0_SHOT (default /tmp/cp0-<name>.png). CP0_TIMEOUT (default 15 s) ends it.
"""
import math
import mmap
import os
import queue
import select
import signal
import struct
import subprocess
import sys
import threading
import time
import fcntl

from PIL import Image, ImageDraw, ImageFont

import cp0conf

W, H = 320, 170
BLACK, WHITE, DIM, MID = (0, 0, 0), (255, 255, 255), (90, 90, 90), (160, 160, 160)
ACCENT, GOOD, BAD, WARN = (255, 214, 10), (80, 220, 120), (255, 80, 80), (255, 160, 40)
# Installed fonts first, then the repo's own copy (so headless tests on any machine measure
# text with the device's font), then DejaVu.
FONT_DIRS = [os.path.expanduser("~/.local/share/cp0/fonts"),
             os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fonts"),
             "/usr/share/fonts/truetype/dejavu"]
HEADLESS = os.environ.get("CP0_HEADLESS") == "1"
SECRETS, SETTINGS = cp0conf.SECRETS, cp0conf.SETTINGS

# The one authorized-use line every active security tool shows, so the wording
# is identical everywhere. Active apps (anything that transmits, injects, jams,
# spoofs, or cracks on real hardware) put this in their ? help page and run
# App.authorize() before the step that reaches out and touches another device.
AUTHORIZED_USE = (
    "Use this only on equipment you own or have written permission to test. "
    "Pointing it at networks, devices, or people you are not authorised to "
    "test is illegal in most places and is not what this tool is for. These "
    "tools exist to demonstrate an attack so you can detect and defend against "
    "it; each one pairs with a defensive app that shows the other side."
)

# ---------------------------------------------------------------- keys
# Linux key codes the CardputerZero keyboard sends. Base layer has only letters,
# digits 2-0 (plus a separate 1), Del (backspace), Enter, Space, Tab, Esc, Shift,
# Ctrl, Alt. Punctuation comes from the Sym layer as custom codes (SYM below).
# Fn layer: Fn+1..0 = F1..F10, Fn+o/p = F11/F12, Fn+q play/pause, Fn+w/e prev/next,
# Fn+f/z/x/c = up/left/down/right, Fn+k home, Fn+n end, Fn+l/m page up/down,
# Fn+b insert, Fn+Del delete, Fn+h help; Fn+a/s/d and Fn+u/i (volume, brightness)
# are handled by the toolkit.
_NAMES = {
    1: "esc", 14: "del", 15: "tab", 28: "enter", 96: "enter", 57: "space",
    29: "ctrl", 97: "ctrl", 56: "alt", 100: "alt", 42: "shift", 54: "shift",
    103: "up", 108: "down", 105: "left", 106: "right",
    102: "home", 107: "end", 104: "pageup", 109: "pagedown", 110: "insert", 111: "delete",
    138: "help", 164: "play", 165: "prev", 163: "next", 99: "sysrq",
    87: "f11", 88: "f12",
}
for _i in range(10):
    _NAMES[59 + _i] = "f%d" % (_i + 1)
_LETTERS = "qwertyuiop" + "asdfghjkl" + "zxcvbnm"
for _c, _code in zip(_LETTERS, list(range(16, 26)) + list(range(30, 39)) + list(range(44, 51))):
    _NAMES[_code] = _c
for _i, _c in enumerate("1234567890"):
    _NAMES[2 + _i] = _c
SYM = {55: "~", 69: "`", 70: "_", 71: "-", 72: "+", 73: "=", 74: "[", 75: "]", 76: "{", 77: "}",
       79: ";", 80: ":", 81: "'", 82: '"', 83: "<", 85: ">", 86: "\\", 89: "|", 90: ",", 91: ".",
       92: "/", 93: "?",
       12: "-", 13: "=", 39: ";", 40: "'", 51: ",", 52: ".", 53: "/", 26: "[", 27: "]", 43: "\\"}
_HEADLESS_NAMES = {v: k for k, v in _NAMES.items()}

# Bare f/x/z/c are the arrows, as on the home screen, so Fn isn't needed.
LETTER_ARROWS = {"f": "up", "x": "down", "z": "left", "c": "right"}


class Key:
    """name: 'a', '5', 'enter', 'del', 'space', 'up', 'f3', 'play', '?'...
    ch:   the character it types ('' for non-printing keys; Shift gives capitals)
    shift / ctrl / alt: modifiers held. repeat: True for autorepeat (arrows, del)."""
    __slots__ = ("name", "ch", "shift", "ctrl", "alt", "repeat")

    def __init__(self, name, ch="", shift=False, ctrl=False, alt=False, repeat=False):
        self.name, self.ch, self.shift, self.ctrl, self.alt, self.repeat = name, ch, shift, ctrl, alt, repeat

    def __repr__(self):
        return "Key(%r)" % self.name


def _evdev_keyboard():
    """The built-in keyboard: the event device with Q, A and Space."""
    EVIOCGBIT_KEY = 0x80604521  # EVIOCGBIT(EV_KEY, 96 bytes)
    for n in sorted(os.listdir("/dev/input")):
        if not n.startswith("event"):
            continue
        try:
            fd = os.open("/dev/input/" + n, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            continue
        buf = bytearray(96)
        try:
            fcntl.ioctl(fd, EVIOCGBIT_KEY, buf)
        except OSError:
            os.close(fd)
            continue
        bit = lambda c: buf[c // 8] >> (c % 8) & 1
        if bit(16) and bit(30) and bit(57):
            return fd
        os.close(fd)
    return -1


def _keys_held(fd):
    buf = bytearray(96)
    try:
        fcntl.ioctl(fd, 0x80604518, buf)  # EVIOCGKEY(96)
    except OSError:
        return False
    return any(buf)


# ---------------------------------------------------------------- system keys
def _sh(cmd):
    subprocess.Popen(cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _brightness(d):
    p = "/sys/class/backlight/backlight/brightness"
    try:
        v = int(open(p).read().strip())
        open(p, "w").write("%d\n" % max(5, min(100, v + d)))
    except (OSError, ValueError):
        pass


_SYSTEM = {113: lambda: _sh("pactl set-sink-mute @DEFAULT_SINK@ toggle"),
           114: lambda: _sh("pactl set-sink-volume @DEFAULT_SINK@ -5%"),
           115: lambda: _sh("pactl set-sink-mute @DEFAULT_SINK@ 0; pactl set-sink-volume @DEFAULT_SINK@ +5%"),
           224: lambda: _brightness(-10), 225: lambda: _brightness(10)}


# ---------------------------------------------------------------- helpers
# Tools that can eat all of the Zero's ~414 MB and freeze it (a hashcat benchmark did,
# 2026-12-22). Apps start them through capped() so the worst case is the tool dying.
HEAVY = {"hashcat", "john", "aircrack-ng"}


def capped(args, high="160M", hard="220M", swap="32M"):
    """Wrap a memory-hungry command in its own systemd scope with a memory ceiling
    and low CPU priority. Without a user systemd it is only niced. Returns argv."""
    import shutil
    run = "/run/user/%d" % os.getuid()
    os.environ.setdefault("XDG_RUNTIME_DIR", run)          # launcher apps may lack these
    os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS", "unix:path=%s/bus" % run)
    pre = ["nice", "-n", "10"]
    if not HEADLESS and shutil.which("systemd-run") and os.path.exists(run + "/bus"):
        pre = ["systemd-run", "--user", "--scope", "--quiet", "--collect",
               "-p", "MemoryHigh=" + high, "-p", "MemoryMax=" + hard,
               "-p", "MemorySwapMax=" + swap] + pre
    return pre + list(args)


def secret(name, default=None):
    """A token saved with `cp0-secret set NAME` or as ~/.config/cp0/tokens/NAME
    (typed on the device, never in code). See cp0conf for the lookup order."""
    return cp0conf.secret(name, default)


def setting(name, default=None):
    """A plain, non-secret setting such as a server URL; default when unset.

    Declare it in your app's settings.toml. Read from the environment as CP0_NAME,
    then ~/.config/cp0/settings, then ~/.config/cp0/settings.d/*.conf (cp0conf).
    Apps that talk to a server take its address from here instead of hardcoding it."""
    return cp0conf.setting(name, default)


def location(*legacy):
    """Where the device is when there is no GPS fix: the LOCATION setting
    ("lat,lon" or "lat,lon,alt_m", env CP0_LOCATION or ~/.config/cp0/settings).
    Extra names are older per-app settings checked after it (e.g. "WEATHER_HOME").
    Returns {"lat", "lon", "alt"} (alt None when not given) or None. There is no
    built-in default on purpose: apps say "no location" instead of guessing."""
    for name in ("LOCATION",) + legacy:
        parts = (setting(name) or "").replace(",", " ").split()
        try:
            vals = [float(p) for p in parts]
        except ValueError:
            continue
        if len(vals) in (2, 3) and -90 <= vals[0] <= 90 and -180 <= vals[1] <= 180:
            return {"lat": vals[0], "lon": vals[1], "alt": vals[2] if len(vals) == 3 else None}
    return None


def tls_context(url=None):
    """ssl.SSLContext for an HTTPS request to `url` (None for plain http://).
    Certificates are always checked against the system CA store (install a private CA
    there, e.g. /usr/local/share/ca-certificates/, and it is trusted). Two settings:
      TLS_CA_FILE         one more CA bundle to trust (PEM path), for a private CA you
                          don't want system-wide
      TLS_INSECURE_HOSTS  comma list of hosts (a host also covers its subdomains; ".lan"
                          covers every *.lan) whose certificate is NOT checked. Only for
                          self-signed boxes on a network you trust: a token sent there can
                          be read by anyone who can sit in the middle."""
    import ssl
    import urllib.parse
    if url is not None and not str(url).lower().startswith("https://"):
        return None
    ctx = ssl.create_default_context()
    host = ((urllib.parse.urlsplit(str(url)).hostname or "") if url else "").lower()
    for h in (setting("TLS_INSECURE_HOSTS") or "").split(","):
        h = h.strip().lower().lstrip("*").lstrip(".")
        if h and host and (host == h or host.endswith("." + h)):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return ctx
    ca = setting("TLS_CA_FILE")
    if ca:
        ctx.load_verify_locations(os.path.expanduser(ca))
    return ctx


def fetch(url, token=None, method="GET", json=None, timeout=10, headers=None, auth_header="Authorization",
          auth_scheme="Bearer"):
    """HTTP request. token: a secret NAME (see secret()) or None.
    Certificates are checked against the system CA store, so a private CA
    installed there is trusted. Returns requests.Response; raises on network errors."""
    import requests
    h = dict(headers or {})
    if token:
        val = secret(token)
        if val is None:
            raise RuntimeError("no secret '%s': run cp0-secret set %s" % (token, token))
        h[auth_header] = (auth_scheme + " " + val).strip() if auth_scheme else val
    return requests.request(method, url, json=json, headers=h, timeout=timeout)


def fetch_json(url, **kw):
    r = fetch(url, **kw)
    r.raise_for_status()
    return r.json()


_players = []


def play(path, volume=1.0):
    """Play a sound file (wav/flac/ogg) without blocking. Returns the process."""
    if HEADLESS:
        print("cp0: play", path)
        return None
    p = subprocess.Popen(["pw-play", "--volume", "%.2f" % volume, path],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _players.append(p)
    return p


def tone(freq=880, ms=80, volume=0.3):
    """A short beep, non-blocking."""
    if HEADLESS:
        return None
    n = int(48000 * ms / 1000)
    data = b"".join(struct.pack("<f", volume * math.sin(2 * math.pi * freq * i / 48000) *
                                min(1, i / 200, (n - i) / 200)) for i in range(n))
    p = subprocess.Popen(["pw-cat", "--playback", "--raw", "--format", "f32", "--rate", "48000",
                          "--channels", "1", "-"],
                         stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        p.stdin.write(data)
        p.stdin.close()
    except OSError:
        pass
    _players.append(p)
    return p


def stop_sounds():
    for p in _players:
        if p.poll() is None:
            p.terminate()
    _players.clear()


# ---------------------------------------------------------------- app
ESC_HOLD = 0.5      # seconds Esc must be held to quit from anywhere (a tap is ~0.1 s)


def _home_label(name):
    """What the home screen calls this app: the label in the cp0app manifest
    next to the running script, when that manifest is this app's. Default
    titles use it, so renaming an app on home renames its screens too."""
    try:
        meta = {}
        here = os.path.dirname(os.path.abspath(sys.argv[0]))
        for line in open(os.path.join(here, "cp0app")):
            k, _, v = line.strip().partition("=")
            meta[k.strip()] = v.strip()
        if meta.get("name") == name and meta.get("label"):
            return meta["label"]
    except (OSError, IndexError):
        pass
    return name


class App:
    def __init__(self, name, fps=20, letter_arrows=True):
        self.name = name
        self.label = _home_label(name)   # shown in default titles
        self.fps = fps
        # Bare f/x/z/c act as arrows unless the app types or plays letters
        # (a calculator, a piano); then all four stay letters and Fn gives arrows.
        self.letter_arrows = bool(letter_arrows)
        self.running = True
        self.esc_quits = True
        self.img = Image.new("RGB", (W, H), BLACK)
        self.draw = ImageDraw.Draw(self.img)       # plain PIL drawing also works
        self._fonts = {}
        self._texts = []
        self._boxes = []
        self._q = queue.Queue()
        self._mods = {"shift": False, "ctrl": False, "alt": False}
        self._down = set()                         # keys physically held right now
        self._esc_down = None
        self._frame = 0
        self._t0 = time.time()
        self._fb = None
        self._kfd = -1
        self._scrlock_fd = -1
        self._script = []
        if HEADLESS:
            self._script = os.environ.get("CP0_KEYS", "").split()
            self._timeout = float(os.environ.get("CP0_TIMEOUT", "15"))
            self._shot = os.environ.get("CP0_SHOT", "/tmp/cp0-%s.png" % name)
            self._next_key_at = time.time() + 0.3
        else:
            self._open_fb()
            self._take_screen_lock()
            self._kfd = _evdev_keyboard()
        signal.signal(signal.SIGTERM, lambda *a: self.quit())
        signal.signal(signal.SIGINT, lambda *a: self.quit())
        import atexit
        atexit.register(self._close)

    # ---- screen
    def _open_fb(self):
        FBIOGET_VSCREENINFO, FBIOGET_FSCREENINFO = 0x4600, 0x4602
        for dev in ("/dev/fb_lcd", "/dev/fb0", "/dev/fb1"):
            try:
                fd = os.open(dev, os.O_RDWR)
            except OSError:
                continue
            try:                                   # one bad device must not stop the search
                v = bytearray(160)
                f = bytearray(80)
                fcntl.ioctl(fd, FBIOGET_VSCREENINFO, v)
                fcntl.ioctl(fd, FBIOGET_FSCREENINFO, f)
                xres, yres, _, vyres, xoff, yoff, bpp = struct.unpack_from("<7I", v, 0)
                line_len = struct.unpack_from("<I", f, 48)[0]
                if xres < W or yres < H or bpp not in (16, 32):   # present() draws only these
                    continue
                self._fb = mmap.mmap(fd, line_len * vyres)
            except (OSError, ValueError):
                continue
            finally:
                os.close(fd)                       # the mapping stays valid after close
            self._fb_geom = (line_len, bpp, xoff, yoff)
            return
        raise RuntimeError("no framebuffer")

    # ---- M5 APPLaunch panel token (stock-M5 only; a no-op on doodad)
    def _screen_lock_path(self):
        """Where the M5 APPLaunch launcher keeps its framebuffer token, by the
        launcher's own resolution rules: $XDG_RUNTIME_DIR, else /run/user/<uid>,
        else legacy /tmp. We never create it; if it isn't there we skip."""
        name = "M5CardputerZero-APPLaunch_fcntl.lock"
        xrd = os.environ.get("XDG_RUNTIME_DIR")
        if xrd and os.path.isabs(xrd) and os.path.isdir(xrd) and os.access(xrd, os.W_OK):
            return os.path.join(xrd, name)
        run = "/run/user/%d" % os.geteuid()
        if os.path.isdir(run) and os.access(run, os.W_OK):
            return os.path.join(run, name)
        return os.path.join("/tmp", name)

    def _take_screen_lock(self):
        """Hold the M5 APPLaunch panel token while this app owns the screen, so
        on stock M5 the launcher and the app never write the framebuffer at once
        (the launcher's documented protocol: whoever draws holds flock(LOCK_EX)
        on the token for as long as it owns the screen).

        Best-effort and strictly startup-only. Acquired once here, released in
        _close. The acquire is non-blocking and silent: if the token file isn't
        there (doodad never runs APPLaunch, so this is a no-op there) or another
        holder has it, we simply draw without it, which the launcher protocol
        explicitly allows. Never call this per frame -- show() must stay lock
        free so the 30fps HDMI path isn't stalled. O_CLOEXEC keeps a spawned
        child (a cracker, a subprocess) from inheriting the screen token."""
        try:
            fd = os.open(self._screen_lock_path(),
                         os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
        except OSError:
            return                              # no token file -> nothing to do
        try:
            import stat as _stat
            if not _stat.S_ISREG(os.fstat(fd).st_mode):
                os.close(fd)
                return
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)                        # held elsewhere -> draw unlocked
            return
        self._scrlock_fd = fd

    def _release_screen_lock(self):
        if self._scrlock_fd < 0:
            return
        try:
            fcntl.flock(self._scrlock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(self._scrlock_fd)
        except OSError:
            pass
        self._scrlock_fd = -1

    def font(self, size=15, bold=False):
        key = (size, bold)
        if key not in self._fonts:
            names = ["JetBrainsMono-Bold.ttf" if bold else "JetBrainsMono-Regular.ttf",
                     "DejaVuSansMono-Bold.ttf" if bold else "DejaVuSansMono.ttf"]
            for d in FONT_DIRS:
                for n in names:
                    p = os.path.join(d, n)
                    if os.path.exists(p):
                        self._fonts[key] = ImageFont.truetype(p, size)
                        break
                if key in self._fonts:
                    break
            else:
                self._fonts[key] = ImageFont.load_default()
        return self._fonts[key]

    def clear(self, color=BLACK):
        self.draw.rectangle((0, 0, W, H), fill=color)
        self._texts = []
        self._boxes = []

    def text(self, x, y, s, size=15, color=WHITE, bold=False, align="left", width=None):
        """Draw one line. align 'center'/'right' uses width (default: to the screen edge).
        Returns the text width in pixels."""
        s = str(s)
        f = self.font(size, bold)
        w = self.text_width(s, size, bold)
        if align != "left":
            box = width if width is not None else W - x
            x = x + (box - w) // 2 if align == "center" else x + box - w
        if HEADLESS:                                # remember box + contrast for the test report
            box = self.draw.textbbox((x, y), s, font=f)
            bx = (max(0, box[0]), max(0, box[1]), min(W, box[2]), min(H, box[3]))
            bg = self.img.crop(bx).resize((1, 1), Image.BOX).getpixel((0, 0)) if bx[2] > bx[0] and bx[3] > bx[1] else BLACK
            lum = lambda c: 0.3 * c[0] + 0.59 * c[1] + 0.11 * c[2]
            self._boxes.append((box, s, abs(lum(color) - lum(bg)) if s.strip() else 255))
        self.draw.text((x, y), s, font=f, fill=color)
        self._texts.append((int(x), int(y), s))
        return w

    def text_width(self, s, size=15, bold=False):
        return int(self.draw.textlength(str(s), font=self.font(size, bold)))

    def wrap(self, s, width=W - 16, size=15, bold=False):
        """Split text into lines that fit width pixels."""
        out = []
        for para in str(s).split("\n"):
            line = ""
            for word in para.split(" "):
                cand = (line + " " + word) if line else word
                if self.text_width(cand, size, bold) <= width:
                    line = cand
                else:
                    if line:
                        out.append(line)
                    while self.text_width(word, size, bold) > width and len(word) > 1:
                        cut = len(word)
                        while cut > 1 and self.text_width(word[:cut], size, bold) > width:
                            cut -= 1
                        out.append(word[:cut])
                        word = word[cut:]
                    line = word
            out.append(line)
        return out

    def rect(self, x, y, w, h, color=WHITE, fill=None):
        self.draw.rectangle((x, y, x + w - 1, y + h - 1), outline=None if fill else color, fill=fill)

    def line(self, x0, y0, x1, y1, color=WHITE, width=1):
        self.draw.line((x0, y0, x1, y1), fill=color, width=width)

    def title(self, s, right=""):
        """Header line in the house style: name left, optional status right, rule below."""
        self.text(8, 4, s, size=15, bold=True)
        if right:
            self.text(8, 6, right, size=12, color=MID, align="right", width=W - 16)
        self.line(8, 24, W - 8, 24, DIM)

    def hint(self, s):
        """Key help on the bottom line."""
        self.text(8, H - 16, s, size=11, color=DIM)

    def _lint(self):
        out = []
        b = self._boxes
        for (box, s, contrast) in b:
            if box[0] < 0 or box[1] < 0 or box[2] > W or box[3] > H:
                out.append("%r at (%d,%d) goes off the 320x170 screen" % (s, box[0], box[1]))
            if contrast < 60:
                out.append("%r at (%d,%d) is hard to read: text colour is close to what's behind it" % (s, box[0], box[1]))
        for i in range(len(b)):
            for j in range(i + 1, len(b)):
                (a, sa, _), (c, sc, _) = b[i], b[j]
                ix = min(a[2], c[2]) - max(a[0], c[0])
                iy = min(a[3], c[3]) - max(a[1], c[1])
                if ix > 1 and iy > 2:
                    out.append("%r at (%d,%d) overlaps %r at (%d,%d)" % (sa, a[0], a[1], sc, c[0], c[1]))
        return out[:8]

    def list(self, rows, sel, y=30, bottom=H - 20, row_h=20, size=15):
        """Draw a scrolling selectable list (non-blocking; call every frame).
        rows: strings, or (left, right) / (left, right, right_colour) tuples.
        Scrolls to keep `sel` visible. Returns (first_visible, visible_count)."""
        n = max(1, (bottom - y) // row_h)
        top = getattr(self, "_list_top", 0)
        top = min(max(top, sel - n + 1), max(0, sel))
        top = max(0, min(top, max(0, len(rows) - n)))
        self._list_top = top
        for i in range(n):
            j = top + i
            if j >= len(rows):
                break
            r = rows[j] if isinstance(rows[j], tuple) else (rows[j],)
            yy = y + i * row_h
            on = j == sel
            if on:
                self.rect(4, yy, W - 8, row_h - 1, fill=WHITE)
            ty = yy + (row_h - 1 - size) // 2 - 1
            self.text(10, ty, r[0], size=size, color=BLACK if on else WHITE)
            if len(r) > 1:
                rc = BLACK if on else (r[2] if len(r) > 2 else MID)
                self.text(10, ty, r[1], size=size - 2, color=rc, align="right", width=W - 20)
        if len(rows) > n:                           # scroll bar
            h = max(6, (bottom - y) * n // len(rows))
            yy = y + (bottom - y - h) * top // max(1, len(rows) - n)
            self.rect(W - 3, yy, 2, h, fill=DIM)
        return top, n

    def image(self, im, x=0, y=0):
        """Paste a PIL image (or a path)."""
        if isinstance(im, str):
            im = Image.open(im)
        self.img.paste(im.convert("RGB"), (x, y))

    def show(self):
        self._frame += 1
        if HEADLESS:                                # print a frame only when it changed
            snap = sorted(self._texts, key=lambda t: (t[1], t[0]))
            if snap != getattr(self, "_last_snap", None):
                self._last_snap = snap
                print("cp0: frame %d (t=%.1fs)" % (self._frame, time.time() - self._t0))
                for x, y, s in snap:
                    print("  (%3d,%3d) %s" % (x, y, s))
                for w in self._lint():
                    print("  WARN " + w)
            return
        # Skip frames identical to the last one pushed. Every framebuffer write
        # makes the panel driver flush the screen over SPI; an app idling at
        # 15 fps kept that bus busy nonstop, which costs CPU and radiates into
        # nearby receivers (the sdr app's FM audio pulsed while it was open).
        # A repaint at least once a second covers anything else drawing on top.
        raw = self.img.tobytes()
        now = time.time()
        if raw == getattr(self, "_last_raw", None) and now - getattr(self, "_last_push", 0) < 1.0:
            return
        self._last_raw, self._last_push = raw, now
        import numpy as np
        a = np.asarray(self.img, dtype=np.uint16)
        px = ((a[:, :, 0] >> 3) << 11) | ((a[:, :, 1] >> 2) << 5) | (a[:, :, 2] >> 3)
        line_len, bpp, xoff, yoff = self._fb_geom
        if bpp == 16:
            data = px.astype("<u2")
            if line_len == W * 2 and xoff == 0:
                self._fb[yoff * line_len: yoff * line_len + W * H * 2] = data.tobytes()
            else:
                for y in range(H):
                    o = (y + yoff) * line_len + xoff * 2
                    self._fb[o:o + W * 2] = data[y].tobytes()
        else:
            rgba = np.dstack([a[:, :, 2], a[:, :, 1], a[:, :, 0], np.full((H, W), 255)]).astype(np.uint8)
            for y in range(H):
                o = (y + yoff) * line_len + xoff * 4
                self._fb[o:o + W * 4] = rgba[y].tobytes()

    # ---- input
    def _read_events(self, timeout):
        if HEADLESS:
            now = time.time()
            if now - self._t0 > self._timeout:
                print("cp0: CP0_TIMEOUT reached, quitting")
                self.quit()
                return
            if self._script and now >= self._next_key_at:
                tok = self._script.pop(0)
                self._next_key_at = now + 0.15
                if tok.startswith("wait:"):
                    self._next_key_at = now + float(tok[5:])
                elif tok.startswith("text:"):
                    for c in tok[5:].replace("_", " "):
                        self._q.put(Key("space" if c == " " else c.lower(), c, shift=c.isupper()))
                else:
                    shift = tok.startswith("S-")
                    name = tok[2:] if shift else tok
                    ch = {"space": " "}.get(name, name if len(name) == 1 else "")
                    self._q.put(Key(name, ch.upper() if shift else ch, shift=shift))
            else:
                time.sleep(min(timeout, 0.05))
            return
        if self._kfd < 0:
            time.sleep(timeout)
            return
        r, _, _ = select.select([self._kfd], [], [], timeout)
        if not r:
            self._check_long_esc()
            return
        while True:
            try:
                data = os.read(self._kfd, 24 * 64)
            except BlockingIOError:
                break
            if not data:
                break
            for i in range(0, len(data) - 23, 24):
                _, _, typ, code, val = struct.unpack_from("<qqHHi", data, i)
                if typ == 1:
                    self._key_event(code, val)
        self._check_long_esc()

    def _check_long_esc(self):
        if self._esc_down and time.time() - self._esc_down > ESC_HOLD:
            self.quit()

    def _key_event(self, code, val):
        if code in _SYSTEM:
            if val == 1 or (val == 2 and code != 113):
                _SYSTEM[code]()
            return
        name = _NAMES.get(code)
        if code in SYM and code not in _NAMES:
            name = SYM[code]
        if name is None:
            return
        if name in self._mods:
            self._mods[name] = val != 0
        if name == "esc":
            self._esc_down = time.time() if val == 1 else (self._esc_down if val == 2 else None)
        if val == 0:
            self._down.discard(name)
            return
        self._down.add(name)
        if val == 2 and name not in ("up", "down", "left", "right", "del", "pageup", "pagedown") \
                and name not in LETTER_ARROWS:
            return
        shift = self._mods["shift"]
        if len(name) == 1:
            ch = name.upper() if shift and name.isalpha() else name
        else:
            ch = " " if name == "space" else ""
        self._q.put(Key(name, ch, shift, self._mods["ctrl"], self._mods["alt"], val == 2))

    def _as_arrows(self, out, raw):
        """Bare f/x/z/c become up/down/left/right unless the app keeps letters
        or the screen takes text (raw). A held letter only repeats as an arrow."""
        arrows = self.letter_arrows and not raw
        keys = []
        for k in out:
            if k.name in LETTER_ARROWS and not (k.ctrl or k.alt):
                if arrows:
                    k = Key(LETTER_ARROWS[k.name], "", k.shift, k.ctrl, k.alt, k.repeat)
                elif k.repeat:
                    continue
            keys.append(k)
        return keys

    def keys(self, timeout=None, raw=False):
        """Key presses since the last call. Waits up to `timeout` (default 1/fps)
        for the first one, so a `while app.running` loop runs at about fps.
        Bare f/x/z/c arrive as arrows (see letter_arrows); raw=True gives the
        letters themselves, for screens that take typed text."""
        if timeout is None:
            timeout = 1.0 / self.fps
        out = []
        end = time.time() + timeout
        while self.running:
            try:
                while True:
                    out.append(self._q.get_nowait())
            except queue.Empty:
                pass
            if out or time.time() >= end:
                break
            self._read_events(max(0.0, min(0.05, end - time.time())))
        out = self._as_arrows(out, raw)
        if self.esc_quits and any(k.name == "esc" for k in out):
            self.quit()
            return []
        return out

    def held(self, name):
        """True while key `name` is physically held down right now, for
        press-and-hold gestures (e.g. hold space to record). Device only: in
        headless/script mode there are no key-release events, so it is always
        False and a press reads as a plain tap."""
        return name in self._down

    def wait_key(self):
        while self.running:
            ks = self.keys(0.2)
            if ks:
                return ks[0]
        return None

    # ---- ready-made screens
    def menu(self, items, title="", selected=0, hint="enter select  esc back"):
        """Scrolling list. Returns the chosen index, or None on Esc."""
        items = [str(i) for i in items]
        if not items:
            return None
        sel, top, rows = max(0, min(selected, len(items) - 1)), 0, 6
        old, self.esc_quits = self.esc_quits, False
        try:
            while self.running:
                self.clear()
                self.title(title or self.label, "%d/%d" % (sel + 1, len(items)))
                self.list([i[:40] for i in items], sel)
                self.hint(hint)
                self.show()
                for k in self.keys(0.5):
                    if k.name in ("up", "f", "k"):
                        sel = (sel - 1) % len(items)
                    elif k.name in ("down", "x", "j"):
                        sel = (sel + 1) % len(items)
                    elif k.name in ("pageup", "left"):
                        sel = max(0, sel - rows)
                    elif k.name in ("pagedown", "right"):
                        sel = min(len(items) - 1, sel + rows)
                    elif k.name == "enter":
                        return sel
                    elif k.name in ("esc", "del"):
                        return None
        finally:
            self.esc_quits = old
        return None

    def authorize(self, action, pair=""):
        """Authorized-use gate for active security tools. Show this before any
        step that transmits, injects, jams, spoofs, or cracks on real hardware,
        i.e. anything that reaches out and touches another device.

        action: a short description of what is about to happen, e.g.
            "transmit deauth frames at this network".
        pair:   the defensive counterpart app, e.g. "sentry" — named here so the
            operator is reminded how the other side detects this.

        Returns True only when the operator deliberately picks yes; the choice
        defaults to cancel, so a stray Enter does nothing. This gate is about
        intent and authorisation only. The real no-transmit-when-headless safety
        belongs in each app's radio driver (gated on cp0.HEADLESS), so previews
        and `cp0-app test` still render every screen without acting.
        """
        body = [action.strip(), "", AUTHORIZED_USE]
        if pair:
            body.append("Detect and defend against it with: %s." % pair)
        opts = ["cancel", "yes - I own this or am authorised to test it"]
        sel = 0
        old, self.esc_quits = self.esc_quits, False
        try:
            while self.running:
                self.clear()
                self.title(self.name, "authorised use")
                y = 28
                wrapped = []
                for para in body:
                    wrapped += self.wrap(para, size=12) if para else [""]
                for ln in wrapped[:6]:
                    self.text(8, y, ln, size=12, color=MID)
                    y += 15
                y = H - 44
                for i, o in enumerate(opts):
                    on = i == sel
                    self.text(8, y, ("> " if on else "  ") + o, size=13,
                              bold=on, color=(WHITE if on else DIM))
                    y += 17
                self.hint("up/down choose  enter ok  esc cancel")
                self.show()
                for k in self.keys(0.5):
                    if k.name in ("up", "down", "f", "x", "j", "k"):
                        sel ^= 1
                    elif k.name == "enter":
                        return sel == 1
                    elif k.name in ("esc", "del"):
                        return False
        finally:
            self.esc_quits = old
        return False

    def input(self, prompt, default="", secret=False):
        """One line of text. Returns the string, or None on Esc."""
        buf = list(default)
        old, self.esc_quits = self.esc_quits, False
        try:
            while self.running:
                self.clear()
                self.title(self.label)
                y = 34
                for ln in self.wrap(prompt, size=13)[:3]:
                    self.text(8, y, ln, size=13, color=MID)
                    y += 17
                shown = "*" * len(buf) if secret else "".join(buf)
                lines = self.wrap(shown + "_", size=15) or ["_"]
                for ln in lines[-3:]:
                    self.text(8, y + 6, ln)
                    y += 19
                self.hint("enter ok  esc cancel  sym = punctuation")
                self.show()
                for k in self.keys(0.5, raw=True):
                    if k.name == "enter":
                        return "".join(buf)
                    if k.name == "esc":
                        return None
                    if k.name == "del":
                        if buf:
                            buf.pop()
                    elif k.ch:
                        buf.append(k.ch)
        finally:
            self.esc_quits = old
        return None

    def message(self, text, title="", hint="esc back", keys=None):
        """Scrollable text page (up/down). Returns when Esc/Enter is pressed.

        keys: [(key, what it does)] for ? help pages. The house style puts an
        app's hotkeys first, as a two-column block (key bold on the left, what
        it does beside it), then a blank line, then the explanation in text.
        Name keys as the hint line does: up/down, left/right, enter, space,
        del, tab, or the letter; join pairs with a slash ("l/r" is fine).
        Leave out ? and esc (every app has them) unless they do more."""
        rows_ = []                                 # (key or None, line)
        if keys:
            kw = min(110, max(self.text_width(k, 13, True) for k, _ in keys) + 12)
            for k, what in keys:
                for j, ln in enumerate(self.wrap(what, width=W - 16 - kw, size=13)):
                    rows_.append((k if j == 0 else "", ln, kw))
            if text:
                rows_.append((None, "", 0))
        if text:
            rows_ += [(None, ln, 0) for ln in self.wrap(text, size=13)]
        top, rows = 0, 7
        old, self.esc_quits = self.esc_quits, False
        try:
            while self.running:
                self.clear()
                n = len(rows_)
                self.title(title or self.label, "%d%%" % (100 * min(1, (top + rows) / max(1, n))) if n > rows else "")
                for i, (k, ln, kw) in enumerate(rows_[top:top + rows]):
                    y = 30 + i * 17
                    if k is None:
                        self.text(8, y, ln, size=13)
                    else:
                        if k:
                            self.text(8, y, k, size=13, bold=True)
                        self.text(8 + kw, y, ln, size=13, color=MID)
                self.hint(hint)
                self.show()
                for k in self.keys(0.5):
                    if k.name in ("up", "f"):
                        top = max(0, top - 1)
                    elif k.name in ("down", "x", "space"):
                        top = min(max(0, len(rows_) - rows), top + 1)
                    elif k.name in ("esc", "enter", "del"):
                        return
        finally:
            self.esc_quits = old

    def busy(self, text="loading..."):
        """Draw a one-line 'working' screen right away."""
        self.clear()
        self.title(self.label)
        self.text(0, 75, text, size=15, color=MID, align="center", width=W)
        self.show()

    def background(self, fn, *args):
        """Run fn(*args) in a thread (network calls etc.) so keys stay responsive.
        Returns a dict that gets 'result' or 'error' and 'done' = True."""
        box = {"done": False}

        def run():
            try:
                box["result"] = fn(*args)
            except Exception as e:  # noqa: BLE001
                box["error"] = "%s: %s" % (type(e).__name__, e)
            box["done"] = True
        threading.Thread(target=run, daemon=True).start()
        return box

    def run(self, on_key=None, on_frame=None):
        """Simple loop: on_key(Key) per press, on_frame() draws (then show() is called)."""
        while self.running:
            for k in self.keys():
                if on_key:
                    on_key(k)
            if not self.running:
                break
            if on_frame:
                on_frame()
                self.show()

    # ---- exit
    def quit(self):
        self.running = False

    def _close(self):
        stop_sounds()
        if HEADLESS:
            try:
                self.img.save(self._shot)
                print("cp0: last frame saved to", self._shot)
            except OSError:
                pass
            return
        if self._kfd >= 0:                         # hand the keyboard back cleanly
            t = time.time()
            while _keys_held(self._kfd) and time.time() - t < 2:
                time.sleep(0.01)
            try:
                while os.read(self._kfd, 4096):
                    pass
            except OSError:
                pass
            os.close(self._kfd)
            self._kfd = -1
        if self._fb is not None:
            self.clear()
            self.show()
        self._release_screen_lock()
