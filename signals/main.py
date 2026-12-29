#!/usr/bin/env python3
"""signals: a Flipper-style sub-GHz capture / replay / analyze tool.

Find a remote's frequency, capture its raw OOK burst, save it and replay it,
using a CC1101 sub-GHz cap. Menu-driven screens:

  * frequency analyzer: sweeps the ISM presets (315 / 433.92 / 868.35 / 915 MHz)
    and shows an activity bar per band. Hold a remote's button and its band
    lights up. Enter jumps to capture on that band.
  * read / capture: listens on a band and records the OOK burst as raw edge
    timings (Flipper RAW .sub style), then shows a waveform and summary and
    saves it under a name.
  * saved signals: name, replay or delete captures.
  * replay: sends a saved burst back out with CC1101 raw TX after an on-screen
    confirm. Rolling-code fobs can't be replayed (see below).
  * decode (sdr) and scope (sdr): receive-only extras when an RTL-SDR dongle is
    plugged in. Decode names the device that is transmitting (rtl_433); scope
    is a live spectrum around a preset (rtl_power). They work without the
    CC1101 cap. The dongle cannot transmit: replay is always the CC1101.

Legal: transmit only on radio equipment you own or are authorised to test.
Rolling-code devices (modern car key fobs, many newer garage doors) change their
code on every press, so a replayed capture won't work on them, and probing other
people's devices is illegal in most places.

The radio code is in radio.py. In headless mode it uses FakeSubGhz (a sample
scan with one active band, a sample waveform, seeded saved signals), so every
screen previews without hardware. Real CC1101 raw-mode paths are marked
"untested on device" in radio.py.

Preview on a computer (no device):
    tools/cp0-preview apps/subghz
    tools/cp0-preview apps/subghz wait:1 enter wait:2 enter wait:1 esc esc
"""
import json
import os
import re
import sys
import threading
import time

# make radio.py importable whether launched by the preview, test harness or launcher
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import cp0widgets as w
import radio as rad
import sdr_rx as sdr

W, H = cp0.W, cp0.H
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
FAKE = cp0.HEADLESS
CAPTURE_TIMEOUT = 4.0           # seconds to wait for a burst before giving up


# ---------------------------------------------------------------- store
def _safe(name):
    name = re.sub(r"\s+", " ", (name or "").strip())
    return name.replace("/", "-").lstrip(".")[:24]


class Store:
    """Saved captures. On the device: data/<name>.json. Headless: an in-memory
    dict seeded with a couple of sample signals so the list + replay preview."""

    def __init__(self):
        self.fake = FAKE
        self._db = {}
        if self.fake:
            self._db["garage"] = rad.Capture(433920, rad._sample_burst(), "OOK")
            self._db["doorbell"] = rad.Capture(315000,
                                               [320, -320, 320, -980, 980, -320, 320, -980,
                                                320, -320, 980, -320, 320, -4200], "OOK")

    def names(self):
        if self.fake:
            return sorted(self._db)
        try:
            return sorted(f[:-5] for f in os.listdir(DATA_DIR) if f.endswith(".json"))
        except OSError:
            return []

    def _path(self, name):
        return os.path.join(DATA_DIR, _safe(name) + ".json")

    def get(self, name):
        if self.fake:
            return self._db.get(name)
        try:
            with open(self._path(name)) as f:
                return rad.Capture.from_dict(json.load(f))
        except Exception:  # noqa: BLE001
            return None

    def save(self, name, capture):
        name = _safe(name)
        if not name:
            return None
        if self.fake:
            self._db[name] = capture
            return name
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(self._path(name), "w") as f:
                json.dump(capture.to_dict(name), f)
            return name
        except OSError:
            return None

    def rename(self, old, new):
        new = _safe(new)
        if not new or new == old:
            return old
        if self.fake:
            if old in self._db:
                self._db[new] = self._db.pop(old)
        else:
            try:
                os.replace(self._path(old), self._path(new))
            except OSError:
                return old
        return new

    def delete(self, name):
        if self.fake:
            self._db.pop(name, None)
        else:
            try:
                os.remove(self._path(name))
            except OSError:
                pass


# ---------------------------------------------------------------- shared UI
def confirm(app, question, detail="", yhint="y yes · n no"):
    """A y/n page. Returns True only on `y`."""
    old, app.esc_quits = app.esc_quits, False
    try:
        while app.running:
            app.clear()
            app.title("signals")
            for i, ln in enumerate(app.wrap(question, size=15, bold=True)[:2]):
                app.text(8, 38 + i * 20, ln, size=15, bold=True)
            if detail:
                for i, ln in enumerate(app.wrap(detail, size=12)[:4]):
                    app.text(8, 82 + i * 15, ln, size=12, color=cp0.MID)
            app.hint(yhint)
            app.show()
            for k in app.keys(0.5):
                if k.name == "y":
                    return True
                if k.name in ("n", "esc", "del"):
                    return False
    finally:
        app.esc_quits = old
    return False


def rssi_frac(dbm):
    return max(0.0, min(1.0, (dbm - rad.RSSI_FLOOR) / float(rad.RSSI_CEIL - rad.RSSI_FLOOR)))


def draw_waveform(app, durations, x, y, w, h):
    """A simple B/W square wave of the signed-us timings, scaled to fit w."""
    total = sum(abs(d) for d in durations) or 1
    hi, lo = y, y + h
    app.rect(x, y - 2, w + 2, h + 4, color=cp0.DIM)       # frame
    px = x
    cur_y = None
    for d in durations:
        seg = abs(d) / total * w
        lvl_y = hi if d > 0 else lo
        if cur_y is not None:
            app.line(px, cur_y, px, lvl_y, cp0.WHITE)
        app.line(px, lvl_y, min(x + w, px + seg), lvl_y, cp0.WHITE)
        cur_y = lvl_y
        px += seg


def fmt_ms(us):
    return "%.1f ms" % (us / 1000.0) if us >= 1000 else "%d us" % us


# ---------------------------------------------------------------- home
LEGAL_LINE = "own gear only · rolling codes won't replay"
ABOUT_TEXT = (
    "signals captures and replays OOK/ASK sub-GHz remotes with the CC1101 cap.\n\n"
    "1) Frequency analyzer sweeps the ISM presets (315 / 433.92 / 868.35 / "
    "915 MHz) and shows an activity bar per band. Hold a remote's button and the "
    "band it uses lights up. Enter captures on the strongest band.\n\n"
    "2) Read / capture listens on a band and records the raw burst as pulse "
    "timings (like a Flipper RAW .sub). Save it with a name.\n\n"
    "3) Saved lets you replay, rename or delete captures. Replay transmits the "
    "burst and always asks first.\n\n"
    "Legal: transmit only on devices you own or are authorised to test. Probing "
    "other people's devices is illegal in most places. Rolling-code devices "
    "(modern car fobs, many newer garage doors) change code on every press, so a "
    "replayed capture won't open them. Use this with static-code remotes.\n\n"
    "The defender's side is bugsweep, which sweeps for a transmitter that "
    "should not be there; and the lesson of replay itself is that a static-code "
    "remote is the weak one, so rolling code is the fix.\n\n"
    "With an RTL-SDR dongle plugged in there are two receive-only extras. "
    "Decode (sdr) names what is transmitting: the model, id and reading of "
    "sensors and remotes it recognises. Scope (sdr) is a live spectrum around "
    "a band. The dongle cannot transmit, so replay always uses the CC1101.\n\n"
    "Captures are stored in apps/subghz/data and are not committed. Raw CC1101 "
    "OOK mode is still marked for on-device verification in radio.py.")

KEYS_HOME = [("enter", "open the selected entry"), ("up/down", "pick an entry"),
             ("r", "rescan for the CC1101 cap and the dongle")]
KEYS_ANALYZER = [("up/down", "pick a band"), ("enter", "capture on that band"),
                 ("r", "clear the peaks")]
KEYS_CAPTURE = [("enter", "name and save the capture"), ("left/right", "change band"),
                ("r", "listen again"), ("v", "raw pulse timings")]
KEYS_SAVED = [("enter", "replay (asks first)"), ("up/down", "pick a capture"),
              ("r", "rename"), ("d", "delete"), ("v", "raw pulse timings")]
KEYS_DECODE = [("enter", "every field of the last packet"), ("up/down", "pick a device"),
               ("left/right", "change band"), ("r", "retry after an error")]
KEYS_SCOPE = [("left/right", "change band"), ("up/down", "change the width"),
              ("enter", "decode this band"), ("r", "restart the sweep")]

ANALYZER_HELP = (
    "The frequency analyzer helps you find a remote's band. It hops the four ISM "
    "presets and measures the current level on each.\n\n"
    "The waterfall on the left scrolls downward, one row per scan with the newest "
    "on top, so a band in use shows as a bright streak. The panel on the right "
    "has a bar per band: the number is the live level in dBm (less negative is "
    "stronger), the tick is the peak so far, and * marks a band that is clearly "
    "active.\n\n"
    "Hold a remote's button and watch which band jumps.")

CAPTURE_HELP = (
    "Read / capture records a remote's burst. Point the remote at the cap and "
    "hold the button. When the band goes active it times the on/off pulses and "
    "shows the waveform.\n\n"
    "'pulses' is how many on/off edges it caught, 'length' is the duration of "
    "the whole burst and 'shortest' is the briefest pulse. Very short pulses are "
    "harder to capture cleanly on this hardware.\n\n"
    "Rolling codes (modern car fobs, newer garages) change on "
    "every press, so a saved capture won't reopen them. Static codes only.")

SAVED_HELP = (
    "Saved holds the bursts you've captured. Replay asks first, then "
    "transmits the same pulse timings.\n\n"
    "Replay only works on static-code devices (the same burst on every press). "
    "Rolling-code devices change their code each press and ignore a replay. "
    "Transmit only on devices you own or are authorised to test.")


DECODE_HELP = (
    "Decode listens with the RTL-SDR dongle and names what it hears: weather "
    "sensors, tyre pressure sensors, door contacts and many simple remotes. "
    "Each row is one device: model, id and its latest reading, newest on top.\n\n"
    "Press the remote or wait for a sensor to report (some only send once a "
    "minute). Band: "
    "most sensors are on 433.92, US tyre sensors and remotes on 315, EU gear "
    "on 868, US gear on 915.\n\n"
    "A device that is not in the decoder's list shows nothing here even though "
    "it transmits: use the scope to see it and read / capture to record it. "
    "This is receive only.")

SCOPE_HELP = (
    "Scope is a live spectrum from the RTL-SDR dongle, centred on the band. "
    "The top row is the latest sweep, the waterfall below scrolls down with "
    "the newest on top, about one sweep a second. A remote shows as a streak "
    "at its exact frequency; 'pk' is the strongest point right now.\n\n"
    "The width is 1, 2 or 6 MHz; the widest is slower. Levels are relative "
    "dB, not dBm. This is receive only.")


def raw_capture_text(cap):
    """The 'v' raw view: the captured burst as Flipper-style RAW_Data (signed us,
    + = carrier on, - = off), plus what it is and how to work it by hand."""
    lines = ["%s · OOK raw · %d pulses · %s"
             % (rad.preset_label(cap.freq_khz), cap.pulses, fmt_ms(cap.total_us)),
             "", "RAW_Data (us, + carrier on / - off):",
             " ".join(str(d) for d in cap.durations), "",
             "each number is one pulse width in microseconds; the sign is carrier "
             "on (+) or off (-). This is the Flipper .sub RAW format. Replay "
             "bit-bangs these timings back out.",
             "", "work raw captures by hand: gh0st kali  (or cp0-signals)"]
    return "\n".join(lines)


def reopen_radio(radio):
    """Close and re-open the radio. Used for hotplug re-probe (the loop retries a
    missing cap) and the manual 'r' rescan, so seating the CC1101 cap takes effect
    without relaunching. On the fake backend this only toggles ok."""
    try:
        radio.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        radio.open()
    except Exception as e:  # noqa: BLE001
        radio.ok = False
        radio.error = "%s" % e
    return radio


def screen_home(app, store, radio):
    app.esc_quits = True
    sel = 0
    items = ["frequency analyzer", "read / capture", "saved signals",
             "decode (sdr)", "scope (sdr)", "about + legal"]
    sdr_at, sdr_st = 0.0, (True, "", "")
    while app.running:
        if time.time() - sdr_at > 2.0:          # is the RTL-SDR dongle there?
            sdr_at, sdr_st = time.time(), sdr.state()
        app.clear()
        app.title("signals", right="CC1101" if radio.ok else "no radio")
        rows = [(items[0],), (items[1],), ("saved signals", "%d" % len(store.names())),
                (items[3], sdr_st[1] or "rx"), (items[4], sdr_st[1] or "rx"), (items[5],)]
        app.list(rows, sel, y=30, row_h=16, bottom=126, size=13)   # all six in view
        app.text(0, 130, LEGAL_LINE, size=11, color=cp0.DIM, align="center", width=W)
        if sel in (3, 4) and not sdr_st[0]:     # say why the sdr entry is dead
            app.hint(sdr_st[2].split(". ")[0].rstrip(".")[:40])
        else:
            app.hint("enter open · r rescan · ? help · esc quit")
        app.show()
        for k in app.keys(0.4):
            if k.name in ("down", "x", "j"):
                sel = (sel + 1) % len(items)
            elif k.name in ("up", "f", "k"):
                sel = (sel - 1) % len(items)
            elif k.name == "r":
                reopen_radio(radio)             # rescan for the CC1101 cap
                sdr_at = 0.0                    # ... and for the dongle
            elif k.name in ("?", "help"):
                app.message(ABOUT_TEXT, title="signals · about", keys=KEYS_HOME)
            elif k.name == "enter":
                return ["analyzer", "capture", "saved", "decode", "scope", "about"][sel]
    return "quit"


# ---------------------------------------------------------------- analyzer
def screen_analyzer(app, store, radio):
    app.esc_quits = False
    sel = 0
    peak = {khz: rad.RSSI_FLOOR for _c, khz in rad.ISM_PRESETS}
    cur = dict(peak)
    # Shared RF waterfall, one wide column per ISM band, dBm mapped through
    # RSSI_FLOOR..RSSI_CEIL. Band read-outs sit to its right.
    wf = w.Waterfall(8, 30, 150, 116, spec_h=20, axis_h=11,
                     floor=rad.RSSI_FLOOR, ceil=rad.RSSI_CEIL)
    bands = rad.ISM_PRESETS
    while app.running:
        try:
            cur = radio.scan(bands)
        except Exception as e:  # noqa: BLE001
            radio.error = "%s" % e
        for khz, v in cur.items():
            peak[khz] = max(peak[khz], v)
        app.clear()
        app.title("signals · analyzer", right="no radio" if radio.error else "scanning")
        if radio.error:
            app.text(0, 54, "sub-GHz radio not found", size=16, bold=True,
                     align="center", width=W)
            app.text(0, 82, "check the CC1101 cap is seated, then retry", size=12,
                     color=cp0.MID, align="center", width=W)
            app.text(0, 100, radio.error[:44], size=11, color=cp0.DIM,
                     align="center", width=W)
            app.hint("r retry · esc back")
            app.show()
            for k in app.keys(0.3):
                if k.name == "r":
                    reopen_radio(radio)                 # re-open; clear error on success
                    if radio.ok:
                        radio.error = ""
                elif k.name in ("esc", "del"):
                    return ("home", None)
            continue
        # scroll the four-band activity into the waterfall (bands left->right)
        wf.push([cur.get(khz, rad.RSSI_FLOOR) for _c, khz in bands])
        hot = max(bands, key=lambda ck: cur.get(ck[1], rad.RSSI_FLOOR))
        wf.draw(app, axis=(rad.preset_code(bands[0][1]), rad.preset_code(bands[-1][1])),
                peak=rad.preset_code(hot[1]))
        # mark the selected band's column on the waterfall
        wtop, wh = wf.wf_rect[1], wf.wf_rect[3]
        mx = wf.col_x(sel, len(bands)) + wf.w // (2 * len(bands))
        app.line(mx, wf.spec_rect[1], mx, wtop + wh - 1, color=cp0.WHITE)
        # per-band read-out panel on the right
        rx, rw = 164, W - 172
        for i, (code, khz) in enumerate(bands):
            ry = 32 + i * 28
            on = i == sel
            active = peak[khz] > -80
            app.text(rx, ry, rad.preset_code(khz), size=13, bold=on,
                     color=cp0.WHITE if on else cp0.MID)
            app.text(rx, ry, "%d%s" % (int(cur.get(khz, rad.RSSI_FLOOR)), " *" if active else ""),
                     size=11, color=cp0.WHITE if active else cp0.DIM, bold=active,
                     align="right", width=rw)
            by, bh = ry + 15, 8
            app.rect(rx, by, rw, bh, color=cp0.DIM)
            f = rssi_frac(cur.get(khz, rad.RSSI_FLOOR))
            if f > 0:
                app.rect(rx + 1, by + 1, max(1, int((rw - 2) * f)), bh - 2, fill=cp0.WHITE)
            pf = rssi_frac(peak[khz])                       # peak-hold tick
            app.line(rx + int((rw - 2) * pf) + 1, by, rx + int((rw - 2) * pf) + 1, by + bh - 1, cp0.WHITE)
        app.hint("up/dn band · enter cap · r reset · ? · esc")
        app.show()
        for k in app.keys(0.15):
            if k.name in ("down", "x", "j"):
                sel = (sel + 1) % len(bands)
            elif k.name in ("up", "f", "k"):
                sel = (sel - 1) % len(bands)
            elif k.name == "r":
                peak = {khz: rad.RSSI_FLOOR for _c, khz in bands}
                wf.clear()
            elif k.name in ("?", "help"):
                app.message(ANALYZER_HELP, title="signals · analyzer", keys=KEYS_ANALYZER)
                app.esc_quits = False
            elif k.name == "enter":
                return ("capture", bands[sel][1])
            elif k.name in ("esc", "del"):
                return ("home", None)
    return ("quit", None)


# ---------------------------------------------------------------- capture
def _do_capture(radio, freq, cancel):
    return radio.capture(freq, CAPTURE_TIMEOUT, cancel=cancel)


def screen_capture(app, store, radio, start_freq):
    app.esc_quits = False
    freqs = [khz for _c, khz in rad.ISM_PRESETS]
    fi = freqs.index(start_freq) if start_freq in freqs else 1
    mode = "listening"
    job = None
    cancel = threading.Event()
    result = None
    dot = 0

    def arm():
        nonlocal job, cancel, mode, result
        cancel = threading.Event()
        result = None
        mode = "listening"
        job = app.background(_do_capture, radio, freqs[fi], cancel)

    arm()
    while app.running:
        if mode == "listening" and job is not None and job["done"]:
            result = job.get("result")
            job = None
            mode = "result" if result else "empty"
        app.clear()
        freq = freqs[fi]
        app.title("signals · capture", right=rad.preset_label(freq))
        if mode == "listening":
            dots = "." * (1 + dot % 3)
            app.text(0, 58, "listening" + dots, size=20, bold=True, align="center", width=W)
            app.text(0, 92, "point the remote and hold a button", size=12,
                     color=cp0.MID, align="center", width=W)
            app.hint("? help · esc cancel")
        elif mode == "empty":
            app.text(0, 64, "nothing heard", size=18, bold=True, align="center", width=W)
            app.text(0, 92, "try another band or move closer", size=12,
                     color=cp0.MID, align="center", width=W)
            app.hint("r retry · < > band · ? · esc")
        else:  # result
            draw_waveform(app, result.durations, 10, 36, W - 22, 26)
            app.text(8, 74, "pulses", size=11, color=cp0.DIM)
            app.text(8, 88, "%d" % result.pulses, size=15)
            app.text(96, 74, "length", size=11, color=cp0.DIM)
            app.text(96, 88, fmt_ms(result.total_us), size=15)
            app.text(196, 74, "shortest", size=11, color=cp0.DIM)
            app.text(196, 88, fmt_ms(result.shortest_us), size=15)
            app.text(8, 112, "%s  ·  OOK raw" % rad.preset_label(freq), size=12, color=cp0.MID)
            app.hint("enter save · r again · <> band · v · ?")
        app.show()
        for k in app.keys(0.25):
            if k.name in ("esc", "del"):
                cancel.set()
                return ("home", None)
            if k.name in ("?", "help"):
                app.message(CAPTURE_HELP, title="signals · capture", keys=KEYS_CAPTURE)
                app.esc_quits = False
                continue
            if mode == "result" and k.name == "v":
                app.message(raw_capture_text(result), title="raw capture")
                app.esc_quits = False
                continue
            if mode == "listening":
                continue
            if k.name in ("left",):
                fi = (fi - 1) % len(freqs)
                arm()
            elif k.name in ("right",):
                fi = (fi + 1) % len(freqs)
                arm()
            elif k.name == "r":
                arm()
            elif k.name == "enter" and mode == "result":
                name = app.input("name this signal  (e.g. garage, gate)")
                saved = store.save(name, result) if name else None
                if saved:
                    return ("saved", None)
        dot += 1
    return ("quit", None)


# ---------------------------------------------------------------- replay
def replay_flow(app, store, radio, name):
    cap = store.get(name)
    if cap is None:
        return
    ok = confirm(
        app, "transmit '%s'?" % name[:18],
        "%s · %d pulses · %s. your own devices only. rolling-code fobs (car "
        "keys, newer garages) change every press and won't replay."
        % (rad.preset_label(cap.freq_khz), cap.pulses, fmt_ms(cap.total_us)),
        yhint="y transmit · n cancel")
    if not ok:
        return
    app.clear()
    app.title("signals · replay")
    app.text(0, 70, "transmitting...", size=18, bold=True, align="center", width=W)
    app.show()
    sent = False
    try:
        sent = radio.transmit(cap.freq_khz, cap.durations)
    except Exception as e:  # noqa: BLE001
        radio.error = "%s" % e
    cp0.tone(1200 if sent else 320, 60)
    app.clear()
    app.title("signals · replay")
    app.text(0, 70, "sent" if sent else "tx failed", size=20, bold=True,
             align="center", width=W)
    app.show()
    end = time.time() + 0.8
    while app.running and time.time() < end:
        app.keys(0.1)


# ---------------------------------------------------------------- saved list
def screen_saved(app, store, radio):
    app.esc_quits = False
    sel = 0
    while app.running:
        names = store.names()
        sel = min(sel, max(0, len(names) - 1))
        app.clear()
        app.title("signals · saved", right="%d" % len(names))
        if not names:
            app.text(0, 64, "no saved signals", size=16, color=cp0.MID, align="center", width=W)
            app.text(0, 88, "capture one first", size=12, color=cp0.DIM, align="center", width=W)
            app.hint("esc back")
        else:
            rows = []
            for n in names:
                cap = store.get(n)
                meta = "%s · %dp" % (rad.preset_code(cap.freq_khz), cap.pulses) if cap else "?"
                rows.append((n[:22], meta))
            app.list(rows, sel)
            app.hint("enter replay · r rename · d del · v · ?")
        app.show()
        for k in app.keys(0.4):
            if k.name in ("?", "help"):
                app.message(SAVED_HELP, title="signals · saved", keys=KEYS_SAVED)
                app.esc_quits = False
                continue
            if k.name in ("esc", "del") and not names:
                return ("home", None)
            if k.name in ("down", "x", "j"):
                sel = min(len(names) - 1, sel + 1) if names else 0
            elif k.name in ("up", "f", "k"):
                sel = max(0, sel - 1)
            elif k.name in ("esc",):
                return ("home", None)
            elif not names:
                continue
            elif k.name == "v":
                cap = store.get(names[sel])
                if cap is not None:
                    app.message(raw_capture_text(cap), title="raw capture")
                    app.esc_quits = False
            elif k.name == "enter":
                replay_flow(app, store, radio, names[sel])
            elif k.name == "r":
                new = app.input("rename signal", default=names[sel])
                if new:
                    store.rename(names[sel], new)
            elif k.name == "d":
                if confirm(app, "delete '%s'?" % names[sel][:18], "this capture will be lost.",
                           yhint="y delete · n cancel"):
                    store.delete(names[sel])
                    sel = max(0, sel - 1)
    return ("quit", None)


# ---------------------------------------------------------------- sdr (receive only)
def sdr_gate(app, name):
    """Claim the RTL-SDR dongle for an sdr screen. Shows why not (no dongle,
    busy) and keeps retrying so plugging it in is enough. True once it is ours,
    False if the user backs out. The caller must sdr.leave() afterwards."""
    while app.running:
        why = sdr.enter()
        if why is None:
            return True
        app.clear()
        app.title("signals · " + name, right="no sdr")
        app.text(0, 50, "rtl-sdr not available", size=16, bold=True, align="center", width=W)
        for i, ln in enumerate(app.wrap(why, size=12)[:3]):
            app.text(0, 80 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
        app.hint("r retry · esc back")
        app.show()
        end = time.time() + 2.0                 # then look again on its own
        while app.running and time.time() < end:
            keys = [k.name for k in app.keys(0.3)]
            if "esc" in keys or "del" in keys:
                return False
            if "r" in keys:
                break
    return False


def sdr_error(app, tool, err):
    app.text(0, 54, "%s stopped" % tool, size=16, bold=True, align="center", width=W)
    for i, ln in enumerate(app.wrap(sdr.ERRORS.get(err, err), size=12)[:2]):
        app.text(0, 82 + i * 15, ln, size=12, color=cp0.MID, align="center", width=W)
    app.hint("r retry · < > band · esc back")


def device_text(d):
    """The decode detail page: every field of a device's last packet."""
    lines = ["model: %s" % d["name"], "id: %s" % (d["id"] or "-"),
             "reading: %s" % (d.get("reading") or "-"),
             "heard: %d times, last %ds ago" % (d.get("count", 0),
                                                max(0, int(time.time() - d.get("last", 0)))),
             "", "raw fields:"]
    for key, val in (d.get("raw") or {}).items():
        lines.append("%s: %s" % (key, val))
    return "\n".join(lines)


def screen_decode(app, start_freq):
    """What is transmitting? rtl_433 on one ISM preset, newest device first."""
    app.esc_quits = False
    if not sdr_gate(app, "decode"):
        sdr.leave()
        return ("home", None)
    freqs = [khz for _c, khz in rad.ISM_PRESETS]
    fi = freqs.index(start_freq) if start_freq in freqs else 1
    sens = None
    cur = None                                  # (model, id) under the cursor

    def tune():
        nonlocal sens, cur
        if sens is not None:
            sens.stop()
        sens = sdr.rtlsdr.Sensors(extra=["-f", sdr.freq_arg(freqs[fi])])
        sens.start()
        cur = None

    try:
        tune()
        while app.running:
            devs = sorted(sens.devices(), key=lambda d: -d.get("last", 0))
            keys = [(d["name"], d["id"]) for d in devs]
            sel = keys.index(cur) if cur in keys else 0
            app.clear()
            app.title("signals · decode", right=rad.preset_label(freqs[fi]))
            if sens.error:
                sdr_error(app, "rtl_433", sens.error)
            elif not devs:
                app.text(0, 58, "listening...", size=18, bold=True, align="center", width=W)
                app.text(0, 88, "press the remote or wait for a sensor", size=12,
                         color=cp0.MID, align="center", width=W)
                app.hint("< > band · ? help · esc back")
            else:
                rows = [(("%s %s" % (d["name"][:17], d["id"][:8])).strip(),
                         d.get("reading") or "") for d in devs]
                app.list(rows, sel, y=30, row_h=17, size=12)
                app.hint("enter detail · < > band · ? · esc back")
            app.show()
            for k in app.keys(0.4):
                if k.name in ("esc", "del"):
                    return ("home", None)
                if k.name in ("?", "help"):
                    app.message(DECODE_HELP, title="signals · decode", keys=KEYS_DECODE)
                    app.esc_quits = False
                elif k.name in ("left", "right"):
                    fi = (fi + (1 if k.name == "right" else -1)) % len(freqs)
                    tune()
                elif k.name == "r" and sens.error:
                    tune()
                elif not devs:
                    continue
                elif k.name in ("down", "x", "j"):
                    sel = min(len(devs) - 1, sel + 1)
                    cur = keys[sel]
                elif k.name in ("up", "f", "k"):
                    sel = max(0, sel - 1)
                    cur = keys[sel]
                elif k.name == "enter":
                    cur = keys[sel]
                    app.message(device_text(devs[sel]), title=devs[sel]["name"][:22])
                    app.esc_quits = False
    finally:
        if sens is not None:
            sens.stop()
        sdr.leave()
    return ("quit", None)


def screen_scope(app, start_freq):
    """Wideband live spectrum around one ISM preset, from rtl_power."""
    app.esc_quits = False
    if not sdr_gate(app, "scope"):
        sdr.leave()
        return ("home", None)
    freqs = [khz for _c, khz in rad.ISM_PRESETS]
    fi = freqs.index(start_freq) if start_freq in freqs else 1
    si = 1
    sc = None
    wf = w.Waterfall(8, 28, sdr.COLS, 118, spec_h=22, axis_h=11)
    floor = None                                # tracked noise floor, dB
    peak = ""

    def tune():
        nonlocal sc, floor, peak
        if sc is not None:
            sc.stop()
        sc = sdr.Scope(freqs[fi], sdr.SPANS[si])
        sc.start()
        wf.clear()
        floor, peak = None, ""

    try:
        tune()
        while app.running:
            for db in sc.poll():
                med = sorted(db)[len(db) // 2]
                floor = med if floor is None else floor * 0.8 + med * 0.2
                # floor-3 .. floor+35 dB fills the scale (window is a guess)
                wf.push([(v - floor + 3.0) / 38.0 for v in db])
                top = max(range(len(db)), key=db.__getitem__)
                peak = "pk %.3f  %+ddB" % ((sc.f0 + (top + 0.5) / len(db) * (sc.f1 - sc.f0)) / 1e6,
                                           round(db[top] - floor))
            app.clear()
            app.title("signals · scope", right="%s · %g MHz wide"
                      % (rad.preset_code(freqs[fi]), sdr.SPANS[si]))
            if sc.error:
                sdr_error(app, "rtl_power", sc.error)
            else:
                wf.draw(app, axis=("%.2f" % (sc.f0 / 1e6), "%.2f" % (sc.f1 / 1e6)), peak=peak)
                if wf.last is None:
                    app.text(0, 80, "first sweep...", size=12, color=cp0.MID,
                             align="center", width=W)
                app.hint("<> band · up/dn width · enter decode · ?")
            app.show()
            for k in app.keys(0.15):
                if k.name in ("esc", "del"):
                    return ("home", None)
                if k.name in ("?", "help"):
                    app.message(SCOPE_HELP, title="signals · scope", keys=KEYS_SCOPE)
                    app.esc_quits = False
                elif k.name in ("left", "right"):
                    fi = (fi + (1 if k.name == "right" else -1)) % len(freqs)
                    tune()
                elif k.name in ("up", "f", "k", "down", "x", "j"):
                    si = (si + (1 if k.name in ("up", "f", "k") else -1)) % len(sdr.SPANS)
                    tune()
                elif k.name == "r":
                    tune()
                elif k.name == "enter" and not sc.error:
                    return ("decode", freqs[fi])
    finally:
        if sc is not None:
            sc.stop()
        sdr.leave()
    return ("quit", None)


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("signals", fps=20)
    store = Store()
    radio = rad.make_radio()
    try:
        radio.open()
    except Exception as e:  # noqa: BLE001
        radio.error = "%s" % e
    screen = "home"
    arg = None
    last_probe = time.time()
    try:
        while app.running:
            # hotplug: while the radio is missing, retry opening it periodically
            if not radio.ok and time.time() - last_probe > 3.0:
                reopen_radio(radio)
                last_probe = time.time()
            if screen == "home":
                screen = screen_home(app, store, radio)
                arg = None
            elif screen == "analyzer":
                screen, arg = screen_analyzer(app, store, radio)
            elif screen == "capture":
                screen, arg = screen_capture(app, store, radio, arg or 433920)
            elif screen == "saved":
                screen, arg = screen_saved(app, store, radio)
            elif screen == "decode":
                screen, arg = screen_decode(app, arg or 433920)
            elif screen == "scope":
                screen, arg = screen_scope(app, arg or 433920)
            elif screen == "about":
                app.esc_quits = False
                app.message(ABOUT_TEXT, title="signals · about")
                screen = "home"
            elif screen == "quit":
                break
            else:
                screen = "home"
    finally:
        sdr.leave()                             # never leave an rtl_* tool running
        try:
            radio.close()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    main()
