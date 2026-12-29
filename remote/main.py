#!/usr/bin/env python3
"""ir: a universal remote for the CardputerZero. Learn buttons, then send them.

A "remote" is a named set of buttons. You learn a button by pointing a real
remote at the built-in IR receiver and pressing it; the raw capture is stored
and can be replayed later. The send screen shows a remote's buttons as a grid.
Move the cursor and press Enter to send; the key flashes and the speaker clicks.

Hardware (on the device only):
  * Built-in IR:  /dev/lirc0 = TX (GPIO12),  /dev/lirc1 = RX (GPIO13).
  * Tool `ir-ctl`:  record  `ir-ctl -r -d /dev/lirc1 > file.ir`
                    replay  `ir-ctl -s file.ir -d /dev/lirc0`
  * The stronger M5 Unit IR (gpio-ir on GPIO14/15) needs a boot overlay and a
    reboot, after which it appears as another /dev/lircN. This app doesn't
    change the overlay, but `t` switches the TX device once the Unit's node
    exists. The default TX is /dev/lirc0.

Captures live under apps/ir/data/<remote>/<button>.ir (gitignored).

Headless (no lirc, cp0.HEADLESS set), every ir-ctl call is faked and a sample
remote "my tv" (power, vol+, vol-, input) is served so all screens preview. Real
ir-ctl paths that haven't been checked on hardware are marked "untested on device".

Headless preview:
    tools/cp0-preview apps/ir
    tools/cp0-preview apps/ir wait:1 enter wait:1 right enter wait:1 esc esc
"""
import glob
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import hapush

# FAKE serves the in-memory sample remote and never touches lirc or disk. It is on
# when headless without CP0_REAL (the preview), or when CP0_FAKE=1. The device GUI
# and the JSON CLI (which sets CP0_REAL=1) use the learned codes on disk and
# ir-ctl. Keeping FAKE separate from HEADLESS lets `cp0-remote` send real stored
# codes without a screen.
FAKE = (os.environ.get("CP0_FAKE") == "1"
        or (cp0.HEADLESS and os.environ.get("CP0_REAL") != "1"))

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
RX_DEFAULT = "/dev/lirc1"          # built-in receiver (GPIO13)
TX_DEFAULT = "/dev/lirc0"          # built-in transmitter (GPIO12)

FAKE_SEED = {"my tv": ["power", "vol+", "vol-", "input"]}


# ---------------------------------------------------------------- HA expose
# Which learned codes are published to Home Assistant as MQTT-discovery buttons.
# A future bridge service will read this file to fire codes from HA. The GUI edits
# it, and when a broker is reachable hapush adds or removes the HA button at once.
HA_EXPOSE_PATH = os.path.expanduser("~/.config/cp0/ha-ir.json")
# FAKE (preview/selftest) keeps the exposure list in memory and never talks to
# the broker, so a preview can't edit the real file or publish to HA.
_HA_MEM = {"codes": []}


def _ha_push():
    """True when changes should go to the MQTT broker (never in FAKE)."""
    return not FAKE and hapush.available()


def ha_slug(remote, button):
    return re.sub(r"[^a-z0-9]+", "_", ("%s %s" % (remote, button)).lower()).strip("_") or "code"


def ha_slug_unique(data, remote, button, skip=None):
    """ha_slug, plus a short stable hash suffix when another exposed code
    already uses that slug (vol+ and vol- both slug to ..._vol). Existing
    entries keep their stored slugs."""
    base = ha_slug(remote, button)
    taken = {c.get("slug") for c in data["codes"] if c is not skip}
    if base not in taken:
        return base
    import hashlib
    h = hashlib.sha1(("%s\0%s" % (remote, button)).encode()).hexdigest()[:6]
    return "%s_%s" % (base, h)


def ha_load():
    if FAKE:
        return json.loads(json.dumps(_HA_MEM))
    try:
        with open(HA_EXPOSE_PATH) as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("codes"), list):
            return d
    except (OSError, ValueError):
        pass
    return {"codes": []}


def ha_save(data):
    """Persist the exposure list. Returns True when it reached disk (FAKE:
    memory). On False callers must not publish to HA."""
    global _HA_MEM
    if FAKE:
        _HA_MEM = json.loads(json.dumps(data))
        return True
    try:
        os.makedirs(os.path.dirname(HA_EXPOSE_PATH), exist_ok=True)
        tmp = HA_EXPOSE_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, HA_EXPOSE_PATH)
        return True
    except OSError:
        return False


def ha_find(data, remote, button):
    for c in data["codes"]:
        if c.get("remote") == remote and c.get("button") == button:
            return c
    return None


def ha_exposed_set(data, remote):
    return {c["button"] for c in data["codes"] if c.get("remote") == remote}


def ha_toggle(data, remote, button):
    """Expose or un-expose one code (updates the file + pushes to HA if reachable).
    Returns (now_exposed, pushed, saved); pushed is None when no broker is
    configured. If the file can't be written nothing changes (saved False,
    now_exposed = the unchanged state) and nothing is published."""
    c = ha_find(data, remote, button)
    if c:
        data["codes"].remove(c)
        if not ha_save(data):
            data["codes"].append(c)
            return True, None, False
        return False, (hapush.remove_button(c["slug"]) if _ha_push() else None), True
    slug, name = ha_slug_unique(data, remote, button), "%s %s" % (remote.title(), button)
    c = {"remote": remote, "button": button, "slug": slug, "name": name}
    data["codes"].append(c)
    if not ha_save(data):
        data["codes"].remove(c)
        return False, None, False
    return True, (hapush.publish_button(slug, name) if _ha_push() else None), True


def ha_rename(data, remote, old, new):
    c = ha_find(data, remote, old)
    if not c:
        return
    if _ha_push():
        hapush.remove_button(c["slug"])
    c["button"], c["slug"] = new, ha_slug_unique(data, remote, new, skip=c)
    c["name"] = "%s %s" % (remote.title(), new)
    ha_save(data)
    if _ha_push():
        hapush.publish_button(c["slug"], c["name"])


def ha_remove(data, remote, button=None):
    """Drop one code, or all codes for a remote (button=None), from HA + the file."""
    gone = [c for c in data["codes"]
            if c.get("remote") == remote and (button is None or c.get("button") == button)]
    for c in gone:
        data["codes"].remove(c)
        if _ha_push():
            hapush.remove_button(c["slug"])
    if gone:
        ha_save(data)


def ha_rename_remote(data, old, new):
    changed = False
    for c in data["codes"]:
        if c.get("remote") != old:
            continue
        if _ha_push():
            hapush.remove_button(c["slug"])
        c["remote"], c["slug"] = new, ha_slug_unique(data, new, c["button"], skip=c)
        c["name"] = "%s %s" % (new.title(), c["button"])
        if _ha_push():
            hapush.publish_button(c["slug"], c["name"])
        changed = True
    if changed:
        ha_save(data)


# ---------------------------------------------------------------- universal db
# Bundled codes in the style of Flipper and Bruce. Each built-in remote is a
# category (TV, AC, Audio) and each button is a list of (protocol, scancode) pairs
# for common brands. One press sends every code in the list, so it usually works
# on whatever is in the room without learning. TV "power" acts as a TV-B-Gone.
#
# Codes go out with `ir-ctl -S <protocol>:<scancode>` (the kernel encoders). The
# table below writes each code the way remote databases (LIRC, IRremote, most
# web lists) print it: the frame's bits MSB-first in the order they are sent.
# The kernel wants something else (include/media/rc-map.h): every NEC byte is
# sent LSB-first, so a byte reads bit-reversed in that notation, and the
# scancode packs the decoded bytes by type:
#   nec    addr<<8 | cmd                      (addr, ~addr, cmd, ~cmd on air)
#   necx   addr<<16 | addr2<<8 | cmd          (16-bit address, ~cmd on air)
#   nec32  ~addr<<24 | addr<<16 | ~cmd<<8 | cmd   (no check byte holds)
#   sony12 device<<16 | function              (7-bit function, then 5-bit device)
# nec_code() / sony12_code() do that conversion, picking nec/necx/nec32 the same
# way the kernel decoder does, so what goes out is the frame the database means.
# Sending a raw frame as nec:0x20df10ef (ir-ctl warns "will be decoded as
# nec:0x2010") or as nec32:0x20df10ef (no warning, wrong bytes) gets this wrong.
# The TV set covers LG (address 0x04), Samsung (0x0707, necx; Samsung's own
# frames start with a 4.5 ms pulse, the kernel's NEC encoder sends 9 ms: untested
# whether their sets mind) and Sony (SIRC 12-bit, device 1). The AC and Audio sets are small
# starting points.
#
# Untested on real equipment: whether each code works on a given set. To add
# codes, append pairs to a button's list or add a category to UNIVERSAL.
def _rev(v, n):
    """v's low n bits in reverse order."""
    return int(format(v, "0%db" % n)[::-1], 2)


def nec_code(frame):
    """A 32-bit NEC frame, MSB-first as databases print it (0x20df10ef)
    -> ("nec" | "necx" | "nec32", kernel scancode as "0x..")."""
    a, na, c, nc = (_rev((frame >> s) & 0xFF, 8) for s in (24, 16, 8, 0))
    if c ^ nc != 0xFF:
        return "nec32", "0x%08x" % (na << 24 | a << 16 | nc << 8 | c)
    if a ^ na != 0xFF:
        return "necx", "0x%06x" % (a << 16 | na << 8 | c)
    return "nec", "0x%04x" % (a << 8 | c)


def sony12_code(frame):
    """A 12-bit SIRC frame, MSB-first in send order (0xa90 = TV power)
    -> ("sony12", kernel scancode device<<16 | function)."""
    return "sony12", "0x%06x" % (_rev(frame & 0x1F, 5) << 16 | _rev(frame >> 5, 7))


_N, _S = nec_code, sony12_code
UNIVERSAL = {
    "tv": {
        "label": "TV", "note": "TV: power sends every brand's power code.",
        "buttons": {           # LG nec, Samsung necx, Sony sony12
            "power": [_N(0x20df10ef), _N(0xe0e040bf), _S(0xa90)],
            "vol+":  [_N(0x20df40bf), _N(0xe0e0e01f), _S(0x490)],
            "vol-":  [_N(0x20dfc03f), _N(0xe0e0d02f), _S(0xc90)],
            "ch+":   [_N(0x20df00ff), _N(0xe0e048b7), _S(0x090)],
            "ch-":   [_N(0x20df807f), _N(0xe0e008f7), _S(0x890)],
            "mute":  [_N(0x20df906f), _N(0xe0e0f00f), _S(0x290)],
            "input": [_N(0x20dfd02f), _N(0xe0e0807f), _S(0xa50)],
        },
    },
    "ac": {
        "label": "AC", "note": "AC codes are long and brand-specific; add your own.",
        "buttons": {
            "power":  [_N(0x10af8877)],
            "temp+":  [_N(0x10af0ff0)],
            "temp-":  [_N(0x10af8f70)],
            "mode":   [_N(0x10af708f)],
        },
    },
    "audio": {
        "label": "Audio", "note": "Soundbar and amp basics (Sony SIRC, device 16).",
        "buttons": {
            "power": [_S(0xa81), _N(0xe0e040bf)],
            "vol+":  [_S(0x481)],
            "vol-":  [_S(0xc81)],
            "mute":  [_S(0x281)],
        },
    },
}
UNIVERSAL_ORDER = ["tv", "ac", "audio"]


# ---------------------------------------------------------------- subprocess
# Every Popen is tracked and killed on exit so no process outlives the app.
_PROCS = []


def _spawn(args, **kw):
    p = subprocess.Popen(args, **kw)
    _PROCS.append(p)
    return p


def kill_all():
    for p in _PROCS:
        try:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=0.5)
                except Exception:  # noqa: BLE001
                    p.kill()
        except Exception:  # noqa: BLE001
            pass
    _PROCS.clear()


def _safe(name):
    """A filesystem-safe remote/button name: trim, collapse spaces, drop slashes."""
    name = re.sub(r"\s+", " ", (name or "").strip())
    return name.replace("/", "-").lstrip(".")


# ---------------------------------------------------------------- store
class Store:
    """Remotes and their buttons. On the device this is directories of .ir files
    under DATA_DIR; headless it is an in-memory dict seeded with the sample."""

    def __init__(self):
        self.fake = FAKE
        self._db = {}
        if self.fake:
            for r, btns in FAKE_SEED.items():
                self._db[r] = {b: b"fake" for b in btns}

    # -- remotes
    def remotes(self):
        if self.fake:
            return sorted(self._db)
        try:
            return sorted(d for d in os.listdir(DATA_DIR)
                          if os.path.isdir(os.path.join(DATA_DIR, d)))
        except OSError:
            return []

    def add_remote(self, name):
        name = _safe(name)
        if not name:
            return None
        if self.fake:
            self._db.setdefault(name, {})
        else:
            os.makedirs(os.path.join(DATA_DIR, name), exist_ok=True)
        return name

    def rename_remote(self, old, new):
        """Returns the new name, or old if the rename was refused (empty,
        unchanged, or a remote with that name already exists) or failed."""
        new = _safe(new)
        if not new or new == old or new in self.remotes():
            return old
        if self.fake:
            if old in self._db:
                self._db[new] = self._db.pop(old)
        else:
            if os.path.exists(os.path.join(DATA_DIR, new)):
                return old
            try:
                os.rename(os.path.join(DATA_DIR, old), os.path.join(DATA_DIR, new))
            except OSError:
                return old
        return new

    def delete_remote(self, name):
        if self.fake:
            self._db.pop(name, None)
            return
        d = os.path.join(DATA_DIR, name)
        try:
            for f in os.listdir(d):
                os.remove(os.path.join(d, f))
            os.rmdir(d)
        except OSError:
            pass

    # -- buttons
    def buttons(self, remote):
        if self.fake:
            return sorted(self._db.get(remote, {}))
        d = os.path.join(DATA_DIR, remote)
        try:
            return sorted(f[:-3] for f in os.listdir(d) if f.endswith(".ir"))
        except OSError:
            return []

    def button_path(self, remote, button):
        return os.path.join(DATA_DIR, remote, _safe(button) + ".ir")

    def has_button(self, remote, button):
        if self.fake:
            return _safe(button) in self._db.get(remote, {})
        return os.path.exists(self.button_path(remote, _safe(button)))

    def delete_button(self, remote, button):
        if self.fake:
            self._db.get(remote, {}).pop(button, None)
            return
        try:
            os.remove(self.button_path(remote, button))
        except OSError:
            pass

    def rename_button(self, remote, old, new):
        """Returns the new name, or old if refused/failed. Never replaces an
        existing recording (os.rename would silently overwrite it)."""
        new = _safe(new)
        if not new or new == old or self.has_button(remote, new):
            return old
        if self.fake:
            btns = self._db.get(remote, {})
            if old in btns:
                btns[new] = btns.pop(old)
        else:
            src, dst = self.button_path(remote, old), self.button_path(remote, new)
            try:
                # link() fails if the target exists (no silent overwrite race)
                os.link(src, dst)
                os.remove(src)
            except FileExistsError:
                return old
            except OSError:
                # filesystem without hard links: plain rename, target re-checked
                try:
                    if os.path.exists(dst):
                        return old
                    os.rename(src, dst)
                except OSError:
                    return old
        return new

    def _commit_fake(self, remote, button):
        self._db.setdefault(remote, {})[_safe(button)] = b"fake"


# ---------------------------------------------------------------- ir devices
def tx_candidates():
    """TX device choices, built-in first. The M5 Unit IR appears as a higher
    /dev/lircN once its overlay is enabled. Headless offers only the built-in.

    lirc1 is the built-in receiver (GPIO13), so it is never offered for TX."""
    if FAKE:
        return [TX_DEFAULT]
    devs = [d for d in sorted(glob.glob("/dev/lirc*")) if d != RX_DEFAULT]
    devs = ([TX_DEFAULT] if TX_DEFAULT in devs else []) + [d for d in devs if d != TX_DEFAULT]
    return devs or [TX_DEFAULT]


def tx_label(dev):
    """Display name for the emitter: the built-in LED or the M5 Unit IR on Grove.
    The built-in TX is /dev/lirc0. Other lirc nodes only appear once the Unit's
    overlay is enabled, so anything else is taken to be the Unit.
    Untested on device: that the Unit enumerates as a higher lircN."""
    if dev == TX_DEFAULT:
        return "built-in"
    if dev == RX_DEFAULT:
        return "built-in rx"
    return "M5 Unit"


def send_button(store, tx, remote, button):
    """Replay a captured button on the TX device. Returns True on success.
    Untested on device: `ir-ctl -s <file> -d <tx>`."""
    if FAKE:
        return True
    path = store.button_path(remote, button)
    if not os.path.exists(path):
        return False
    try:
        r = subprocess.run(["ir-ctl", "-s", path, "-d", tx],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def send_scancode(tx, proto, code):
    """Send one bundled code through the kernel encoders. Returns True on success.
    Untested on device: `ir-ctl -d <tx> -S <proto>:<code>`; the protocol tokens
    and codes are best-effort."""
    if FAKE:
        return True
    try:
        r = subprocess.run(["ir-ctl", "-d", tx, "-S", "%s:%s" % (proto, code)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def blast(tx, codes):
    """Send a list of (proto, code) in sequence (the universal sweep).
    Returns how many went out. The short gap keeps receivers from merging frames."""
    sent = 0
    for proto, code in codes:
        if send_scancode(tx, proto, code):
            sent += 1
        if not FAKE:
            time.sleep(0.12)
    return sent


class LearnSession:
    """One button capture. On the device it runs `ir-ctl -r -d <rx>` into a temp
    file, watching it grow; once a code lands and the file stops growing it is
    saved. Headless, it fakes a capture after about a second.
    Untested on device: the ir-ctl receive and idle detection below."""

    def __init__(self, store, rx, remote, button):
        self.store, self.rx, self.remote, self.button = store, rx, remote, button
        self.proc = None
        self.fh = None
        self.tmp = None
        self.captured = False
        self.error = None
        self._size = 0
        self._grow = time.time()
        self._fake_at = time.time() + 1.1

    def start(self):
        if FAKE:
            return
        try:
            os.makedirs(os.path.join(DATA_DIR, self.remote), exist_ok=True)
            self.tmp = self.store.button_path(self.remote, self.button) + ".part"
            self.fh = open(self.tmp, "wb")
            self.proc = _spawn(["ir-ctl", "-r", "-d", self.rx],
                               stdout=self.fh, stderr=subprocess.DEVNULL)
        except Exception as e:  # noqa: BLE001
            self.error = "%s" % e

    def poll(self):
        if FAKE:
            if time.time() >= self._fake_at:
                self.captured = True
            return
        if self.proc is None:
            return
        try:
            sz = os.path.getsize(self.tmp)
        except OSError:
            sz = 0
        if sz > self._size:
            self._size, self._grow = sz, time.time()
            self.captured = True

    def idle_done(self):
        """True once a capture arrived and the file has stopped growing."""
        return self.captured and not FAKE and (time.time() - self._grow) > 0.6

    def finish(self, save=True):
        """Stop the recorder and move the capture into place if there is one."""
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=1.0)
            except Exception:  # noqa: BLE001
                try:
                    self.proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        if self.fh is not None:
            try:
                self.fh.close()
            except Exception:  # noqa: BLE001
                pass
        if FAKE:
            if save and self.captured:
                self.store._commit_fake(self.remote, self.button)
            return save and self.captured
        got = False
        try:
            if save and self.captured and os.path.getsize(self.tmp) > 0:
                os.replace(self.tmp, self.store.button_path(self.remote, self.button))
                got = True
            elif self.tmp and os.path.exists(self.tmp):
                os.remove(self.tmp)
        except OSError:
            pass
        return got


# ---------------------------------------------------------------- UI helpers
W = cp0.W


def confirm(app, question, detail=""):
    """A y/n page. Returns True only on `y`. Used before any delete."""
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("remote")
            app.text(8, 44, question, size=15, bold=True)
            if detail:
                for i, ln in enumerate(app.wrap(detail, size=13)[:3]):
                    app.text(8, 74 + i * 17, ln, size=13, color=cp0.MID)
            app.hint("y delete · n cancel")
            app.show()
            for k in app.keys(0.5):
                if k.name == "y":
                    return True
                if k.name in ("n", "esc", "del"):
                    return False
    finally:
        app.esc_quits = old
    return False


def learn(app, store, rx, remote):
    """Prompt for a name, then capture a button into `remote`.
    Returns the button name on success, else None."""
    name = app.input("button name  (e.g. power, vol+, input)")
    name = _safe(name) if name else ""
    if not name:
        return None
    sess = LearnSession(store, rx, remote, name)
    sess.start()
    old, app.esc_quits = app.esc_quits, False
    dot = 0
    try:
        while app.running:
            sess.poll()
            if sess.idle_done():
                break
            app.clear()
            app.title("remote · learn", right=remote)
            app.text(0, 40, name, size=22, bold=True, align="center", width=W)
            if sess.error:
                app.text(0, 80, "ir-ctl error", size=13, color=cp0.MID, align="center", width=W)
                for i, ln in enumerate(app.wrap(sess.error, size=11)[:2]):
                    app.text(0, 98 + i * 14, ln, size=11, color=cp0.DIM, align="center", width=W)
            elif sess.captured:
                app.text(0, 84, "got it", size=15, align="center", width=W)
            else:
                dots = "." * (1 + dot % 3)
                app.text(0, 80, "point the remote at the receiver", size=13,
                         color=cp0.MID, align="center", width=W)
                app.text(0, 100, "press the button" + dots, size=13,
                         color=cp0.DIM, align="center", width=W)
            app.hint("enter save · esc cancel")
            app.show()
            dot += 1
            for k in app.keys(0.25):
                if k.name == "enter":
                    if sess.finish(save=True):
                        return name
                    return None
                if k.name in ("esc", "del"):
                    sess.finish(save=False)
                    return None
    finally:
        app.esc_quits = old
    # app quitting mid-capture: don't leave ir-ctl running
    sess.finish(save=False)
    return None


KEYS_REMOTES = [
    ("enter", "open the remote"),
    ("n", "new custom remote"),
    ("r", "rename a learned remote"),
    ("d", "delete a learned remote"),
    ("t", "switch emitter (with two)"),
]
KEYS_BUTTONS = [
    ("enter", "send the button"),
    ("l", "learn a button (learned remote)"),
    ("v", "raw codes and ir-ctl command"),
    ("h", "publish to Home Assistant"),
    ("r", "rename the button"),
    ("d", "delete the button"),
    ("arrows", "move around the grid"),
    ("del", "back to the remotes"),
]


def info(app, in_remote=False):
    app.message(
        "ir learns and replays infrared remote codes. The receiver window "
        "listens and the emitter sends codes back.\n\n"
        "Universal remotes (TV, AC, Audio) are built in and need no learning. "
        "Each button sends the codes for several brands in turn, so one press "
        "usually works on whatever is in the room. TV power sends every TV power "
        "code, like a TV-B-Gone.\n\n"
        "Custom remotes: make one, open it, learn a button (point a real remote "
        "at the receiver and press the button), then send it. A learned button "
        "stores the exact pulse pattern it saw. Learn, rename, delete and HA "
        "only work on learned remotes.\n\n"
        "Emitter: the top right of the home screen shows which one will send, "
        "'built-in' (the weak on-board LED, GPIO12) or 'M5 Unit' (the stronger "
        "Grove IR unit).\n\n"
        "The built-in receiver (GPIO13) does the learning. The M5 Unit IR "
        "(GPIO14/15) needs a boot overlay and a reboot, after which it shows "
        "up as the 'M5 Unit' emitter.\n\n"
        "Home Assistant: a published key gets a white H and the remote list "
        "shows '+N HA'. You can rename it and use it in automations, but "
        "pressing it in HA doesn't send IR yet; that needs a bridge service "
        "that isn't written.\n\n"
        "For ir-ctl by hand, open a terminal (gh0st kali), or run `cp0-remote` for "
        "JSON output. Only point IR at equipment you own.",
        title="ir · about",
        keys=KEYS_BUTTONS if in_remote else KEYS_REMOTES)


def raw_lines(kind, name, button, store):
    """Text for the 'v' view. Universal: the ir-ctl scancode commands it sends,
    one per brand. Learned: the capture file, how it replays, and a pulse preview
    when the file exists."""
    out = []
    if kind == "universal":
        codes = UNIVERSAL[name]["buttons"].get(button, [])
        out.append("%s / %s: sends %d code%s in turn:"
                   % (UNIVERSAL[name]["label"], button, len(codes),
                      "" if len(codes) == 1 else "s"))
        out.append("")
        for proto, code in codes:
            out.append("ir-ctl -S %s:%s" % (proto, code))
        out.append("")
        out.append("each line is one brand's code. the kernel IR encoder turns "
                   "<protocol>:<scancode> into on/off pulses. the button sends "
                   "all of them, one after another.")
    else:
        path = store.button_path(name, button)
        out.append("%s / %s: learned capture" % (name, button))
        out.append("")
        out.append("replayed with:")
        out.append("ir-ctl -s %s -d <tx>" % path)
        out.append("")
        pulses = _ir_file_preview(path)
        if pulses:
            out.append("raw pulse timings (us, on/off):")
            out.append(pulses)
        else:
            out.append("the capture is a list of on/off pulse times in "
                       "microseconds, like a Flipper raw dump. there is no "
                       "file to preview here.")
    out.append("")
    out.append("type ir-ctl yourself in a terminal: gh0st kali")
    return "\n".join(out)


def _ir_file_preview(path, limit=24):
    """First few pulse/space values from an ir-ctl text capture, as 'N N N ...'.
    Empty string if the file is missing or unreadable (e.g. in FAKE mode)."""
    try:
        nums = []
        with open(path) as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2 and parts[1].isdigit():
                    nums.append(parts[1])
                    if len(nums) >= limit:
                        nums.append("...")
                        break
        return " ".join(nums)
    except OSError:
        return ""


# ---------------------------------------------------------------- grid draw
COLS = 3
GX, GY = 8, 30                 # grid origin
CW, CH = 96, 34               # cell size
GAPX, GAPY = 8, 6             # gaps
ROWS_VIS = 3                  # rows that fit above the hint line


def draw_grid(app, kind, disp, buttons, sel, flash, tx, exposed=frozenset()):
    universal = kind == "universal"
    app.title("remote · " + disp, right=tx_label(tx))
    if not buttons:
        app.text(0, 68, "no buttons yet", size=15, color=cp0.MID, align="center", width=W)
        app.text(0, 92, "press l to learn one", size=13, color=cp0.DIM, align="center", width=W)
        app.text(0, 112, "point a remote at the IR receiver", size=11,
                 color=cp0.DIM, align="center", width=W)
        app.hint("l learn · esc back")
        return
    cur_row = sel // COLS
    top = getattr(app, "_grid_top", 0)
    top = min(max(top, cur_row - ROWS_VIS + 1), cur_row)
    top = max(0, min(top, max(0, (len(buttons) - 1) // COLS - ROWS_VIS + 1)))
    app._grid_top = top
    for i, name in enumerate(buttons):
        r, c = divmod(i, COLS)
        if r < top or r >= top + ROWS_VIS:
            continue
        x = GX + c * (CW + GAPX)
        y = GY + (r - top) * (CH + GAPY)
        # Unselected keys are plain grey labels without a box. The cursor is a
        # thin white outline; a press briefly fills the key.
        on = i == sel
        hot = flash is not None and flash[0] == i
        label = name
        cy = y + (CH - 15) // 2 - 1
        if hot:
            app.draw.rounded_rectangle([x, y, x + CW, y + CH], 5, fill=cp0.WHITE)
            label = "sent" if flash[1] else "no code"
            app.text(x, cy, label, size=15, color=cp0.BLACK, bold=True, align="center", width=CW)
        elif on:
            app.draw.rounded_rectangle([x, y, x + CW, y + CH], 5, outline=cp0.WHITE)
            app.text(x, cy, label[:12], size=15, color=cp0.WHITE, bold=True, align="center", width=CW)
        else:
            app.text(x, cy, label[:12], size=15, color=cp0.MID, align="center", width=CW)
        # a small white "H" top-left marks a key that's published to Home Assistant
        if not hot and name in exposed:
            app.text(x + 4, y + 2, "H", size=10, bold=True, color=cp0.WHITE)
    if (len(buttons) - 1) // COLS + 1 > ROWS_VIS:                 # scroll bar
        total = (len(buttons) - 1) // COLS + 1
        bar_h = max(8, GY_H() * ROWS_VIS // total)
        bar_y = GY + (GY_H() - bar_h) * top // max(1, total - ROWS_VIS)
        app.rect(W - 3, bar_y, 2, bar_h, fill=cp0.DIM)
    if universal:
        app.hint("enter send (all brands) · v raw · ? · esc")
    else:
        app.hint("enter send · l learn · v raw · h HA · d del")


def GY_H():
    return ROWS_VIS * CH + (ROWS_VIS - 1) * GAPY


# ---------------------------------------------------------------- remotes draw
def remote_entries(store):
    """Combined list: built-in universal remotes first, then learned ones.
    Each entry is (kind, name): kind is 'universal' or 'custom'."""
    return ([("universal", k) for k in UNIVERSAL_ORDER]
            + [("custom", r) for r in store.remotes()])


def buttons_for(store, kind, name):
    if kind == "universal":
        return list(UNIVERSAL[name]["buttons"].keys())
    return store.buttons(name)


def draw_remotes(app, store, entries, sel, tx, multi, exposed=None):
    # The header names the active emitter before you open a remote.
    app.title("remote", right="emitter: " + tx_label(tx))
    rows = []
    for kind, name in entries:
        if kind == "universal":
            rows.append((UNIVERSAL[name]["label"], "universal"))
        else:
            # count of this remote's keys, plus how many are live in HA ("+N HA")
            n_ha = len(ha_exposed_set(exposed, name)) if exposed else 0
            tag = "%d keys" % len(store.buttons(name))
            rows.append((name, tag + ("  +%d HA" % n_ha if n_ha else "")))
    app.list(rows, sel)
    # `t` only matters with more than one emitter, so hide it otherwise.
    emit = " · t emitter" if multi else ""
    # Built-in universal remotes can't be renamed or deleted.
    if entries and entries[sel][0] == "custom":
        app.hint("enter open · r rename · d del" + emit + " · esc")
    else:
        app.hint("enter open · n new" + emit + " · ? help · esc")


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("remote", fps=20)
    store = Store()
    exposed = ha_load()      # learned codes published to Home Assistant
    txs = tx_candidates()
    tx_i = 0

    remote = None            # None = remotes list; else (kind, name) of the open one
    sel_r = 0                # selected remote (index into entries)
    sel_b = 0                # selected button
    flash = None             # (button_index, ok_bool, until_time)
    need_draw = True

    while app.running:
        tx = txs[tx_i]
        entries = remote_entries(store)
        sel_r = min(sel_r, max(0, len(entries) - 1))

        # esc quits only at the top level; inside a remote it goes back
        app.esc_quits = remote is None

        if flash is not None and time.time() >= flash[2]:
            flash = None
            need_draw = True

        if need_draw and app.running:
            app.clear()
            if remote is None:
                draw_remotes(app, store, entries, sel_r, tx, len(txs) > 1, exposed)
            else:
                kind, name = remote
                disp = UNIVERSAL[name]["label"] if kind == "universal" else name
                buttons = buttons_for(store, kind, name)
                sel_b = min(sel_b, max(0, len(buttons) - 1))
                exp = ha_exposed_set(exposed, name) if kind == "custom" else frozenset()
                draw_grid(app, kind, disp, buttons, sel_b, flash, tx, exp)
            app.show()
            need_draw = False

        for k in app.keys(0.1 if flash else 0.5):
            need_draw = True
            if remote is None:
                if k.name in ("down", "x", "j"):
                    sel_r = min(len(entries) - 1, sel_r + 1) if entries else 0
                elif k.name in ("up", "f", "k"):
                    sel_r = max(0, sel_r - 1)
                elif k.name == "enter" and entries:
                    remote = entries[sel_r]
                    sel_b = 0
                    app._grid_top = 0
                elif k.name == "n":
                    name = store.add_remote(app.input("new remote name  (e.g. my tv, soundbar)") or "")
                    if name:
                        es = remote_entries(store)
                        if ("custom", name) in es:
                            sel_r = es.index(("custom", name))
                elif k.name == "r" and entries and entries[sel_r][0] == "custom":
                    old = entries[sel_r][1]
                    new = app.input("rename remote", default=old)
                    if new:
                        want = _safe(new)
                        new = store.rename_remote(old, new)
                        if new != old:
                            ha_rename_remote(exposed, old, new)
                        elif want and want != old:
                            app.message("A remote named '%s' already exists (or the "
                                        "rename failed). Nothing changed." % want[:24],
                                        title="rename")
                elif k.name == "d" and entries and entries[sel_r][0] == "custom":
                    r = entries[sel_r][1]
                    if confirm(app, "delete remote '%s'?" % r[:18],
                               "%d buttons will be lost." % len(store.buttons(r))):
                        store.delete_remote(r)
                        ha_remove(exposed, r)
                        sel_r = max(0, sel_r - 1)
                elif k.name == "t":
                    tx_i = (tx_i + 1) % len(txs)
                elif k.name in ("?", "help"):
                    info(app)
            else:
                kind, name = remote
                custom = kind == "custom"
                buttons = buttons_for(store, kind, name)
                if k.name in ("right",):
                    sel_b = min(len(buttons) - 1, sel_b + 1) if buttons else 0
                elif k.name in ("left",):
                    sel_b = max(0, sel_b - 1)
                elif k.name in ("down", "x", "j"):
                    sel_b = min(len(buttons) - 1, sel_b + COLS) if buttons else 0
                elif k.name in ("up", "f", "k"):
                    sel_b = max(0, sel_b - COLS)
                elif k.name == "enter" and buttons:
                    btn = buttons[sel_b]
                    if custom:
                        ok = send_button(store, tx, name, btn)
                    else:
                        ok = blast(tx, UNIVERSAL[name]["buttons"][btn]) > 0
                    cp0.tone(1200 if ok else 320, 45)
                    flash = (sel_b, ok, time.time() + 0.28)
                elif k.name == "v" and buttons:
                    app.message(raw_lines(kind, name, buttons[sel_b], store),
                                title="raw codes")
                elif k.name in ("?", "help"):
                    info(app, True)
                elif k.name == "l" and custom:
                    got = learn(app, store, RX_DEFAULT, name)
                    if got:
                        bs = store.buttons(name)
                        if got in bs:
                            sel_b = bs.index(got)
                elif k.name == "h" and custom and buttons:
                    now, pushed, saved = ha_toggle(exposed, name, buttons[sel_b])
                    # High tone: exposed. Lower tone: removed. 440 Hz: saved
                    # locally but the broker couldn't be reached.
                    if not saved:
                        cp0.tone(320, 80)
                        app.message("Could not write %s, so nothing was changed "
                                    "or sent to Home Assistant." % HA_EXPOSE_PATH,
                                    title="HA: not saved")
                    elif now and pushed is False:
                        cp0.tone(440, 60)
                    else:
                        cp0.tone(1200 if now else 700, 35)
                elif k.name == "r" and custom and buttons:
                    old_b = buttons[sel_b]
                    want = _safe(app.input("rename button", default=old_b) or old_b)
                    if want != old_b and store.has_button(name, want):
                        app.message("'%s' already has a button named '%s'. Delete "
                                    "or rename that one first." % (name[:16], want[:16]),
                                    title="rename")
                        continue
                    new_b = store.rename_button(name, old_b, want)
                    if new_b != old_b:
                        ha_rename(exposed, name, old_b, new_b)
                elif k.name == "d" and custom and buttons:
                    b = buttons[sel_b]
                    if confirm(app, "delete button '%s'?" % b[:18]):
                        store.delete_button(name, b)
                        ha_remove(exposed, name, b)
                        sel_b = max(0, sel_b - 1)
                elif k.name in ("esc", "del"):
                    remote = None
                    flash = None

    kill_all()


if __name__ == "__main__":
    main()
