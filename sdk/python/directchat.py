#!/usr/bin/env python3
"""directchat: shared runner for the direct device-to-device chat apps
(lora-chat, subghz-chat, ir-chat). One implementation; each app is a few lines
that call run() with its backend. The radio and UI live in chatradio / chatui.

A "direct" chat is a small frame broadcast over one radio: two bare
CardputerZeros on the same backend, band and channel hear each other, with no
node, no internet and no addressing. Per-backend differences are handled here by
flags:
  * bands: LoRa and sub-GHz pick a band; IR has none.
  * GPS: only the LoRa cap carries the GPS, so only lora shows it.
  * mesh pause: the LoRa / CC1101 caps share /dev/spidev0.1 with meshtasticd, so
    pause it on launch to free the cap, and restore it on exit.
"""
import json
import os

import cp0
import chatradio as rad
import chatui
import gps as gpsmod

MESH_SVC = "meshtasticd"


def _cfg_path(key):
    return os.path.expanduser("~/.config/cp0/%s.json" % key)


def _load_cfg(key, backend):
    cfg = {"mode": "direct", "backend": backend, "freq_khz": 0, "channel": 0,
           "nick": "me", "power": rad.DEFAULT_POWER.get(backend, 0), "port": ""}
    try:
        with open(_cfg_path(key)) as f:
            cfg.update(json.load(f))
    except Exception:  # noqa: BLE001
        pass
    cfg["backend"] = backend                       # pinned per app
    cfg["mode"] = "direct"
    bands = rad.BANDS.get(backend)
    if bands:
        khz = [b[2] for b in bands]
        if cfg["freq_khz"] not in khz:
            cfg["freq_khz"] = khz[0]
    else:
        cfg["freq_khz"] = 0
    cfg["power"] = rad.DEFAULT_POWER.get(backend, 0)
    cfg["channel"] = max(rad.CHAN_MIN, min(rad.CHAN_MAX, int(cfg.get("channel", 0))))
    cfg["nick"] = (cfg.get("nick") or "")[:rad.NICK_MAX]
    cfg["share_pos"] = bool(cfg.get("share_pos", False))   # GPS broadcast opt-in (lora only)
    cfg["keep_awake"] = bool(cfg.get("keep_awake", False))  # hold the screen on (Tab menu)
    cfg["log"] = bool(cfg.get("log", False))               # persist the conversation (Tab menu)
    return cfg


def _save_cfg(key, cfg):
    try:
        os.makedirs(os.path.dirname(_cfg_path(key)), exist_ok=True)
        with open(_cfg_path(key), "w") as f:
            json.dump(cfg, f)
    except Exception:  # noqa: BLE001
        pass


def _band_code(backend, freq_khz):
    for code, _lab, khz in rad.BANDS.get(backend, []):
        if khz == freq_khz:
            return code
    return ""


def _cycle(values, current):
    try:
        return values[(values.index(current) + 1) % len(values)]
    except ValueError:
        return values[0]


def _systemctl(action):
    if cp0.HEADLESS:
        return False
    import subprocess
    try:
        r = subprocess.run(["sudo", "-n", "systemctl", action, MESH_SVC], timeout=8,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _make_settings_fn(key, cfg, bands):
    def settings_fn(app):
        before = (cfg["backend"], cfg["freq_khz"])
        sel = 0
        old, app.esc_quits = app.esc_quits, False
        try:
            while app.running:
                rows = []
                if bands:
                    rows.append(("band", rad.band_label(cfg["backend"], cfg["freq_khz"])))
                rows += [("channel", str(cfg["channel"])),
                         ("nickname", cfg["nick"] or "-")]
                if cfg["backend"] == "lora":          # GPS lives on the LoRa cap
                    rows.append(("share position", "on" if cfg["share_pos"] else "off"))
                rows.append(("start chat", ""))
                app.clear()
                app.title("setup", right="enter edit")
                app.list(rows, sel)
                app.hint("up/down move  enter edit  esc back")
                app.show()
                for k in app.keys(0.5):
                    if k.name in ("up", "f", "k"):
                        sel = (sel - 1) % len(rows)
                    elif k.name in ("down", "x", "j"):
                        sel = (sel + 1) % len(rows)
                    elif k.name == "enter":
                        if _edit(app, cfg, rows[sel][0], bands):
                            _save_cfg(key, cfg)
                            return before != (cfg["backend"], cfg["freq_khz"])
                        sel = min(sel, len(rows) - 1)
                    elif k.name in ("esc", "del"):
                        _save_cfg(key, cfg)
                        return before != (cfg["backend"], cfg["freq_khz"])
        finally:
            app.esc_quits = old
        return before != (cfg["backend"], cfg["freq_khz"])
    return settings_fn


def _edit(app, cfg, field, bands):
    if field == "band" and bands:
        cfg["freq_khz"] = _cycle([b[2] for b in bands], cfg["freq_khz"])
    elif field == "channel":
        cfg["channel"] = (cfg["channel"] + 1) % (rad.CHAN_MAX + 1)
    elif field == "nickname":
        v = app.input("nickname (shown on your messages)", cfg["nick"])
        if v is not None:
            cfg["nick"] = v.strip()[:rad.NICK_MAX]
    elif field == "share position":
        cfg["share_pos"] = not cfg["share_pos"]
    elif field == "start chat":
        return True
    return False


def run(app, backend, cfg_key, title):
    """Entry point for a direct-chat app. `backend` in {lora, subghz, ir}."""
    cfg = _load_cfg(cfg_key, backend)
    bands = rad.BANDS.get(backend)
    has_gps = (backend == "lora")
    pause_rf = backend in ("lora", "subghz")      # share /dev/spidev0.1 w/ meshtasticd

    paused = False
    if pause_rf and not cp0.HEADLESS:
        app.busy("pausing mesh node…")
        paused = _systemctl("stop")

    def make_radio():
        return rad.make_radio(cfg)

    def header_tag(radio):
        # the app title already names the backend; keep the right-side tag short
        return _band_code(backend, cfg["freq_khz"]) if bands else ""

    def error_hint(radio):
        return ("radio unavailable:\n%s\n\ncheck the %s is seated, or press\n"
                "Tab -> settings." % (radio.error or "?",
                                      "cap" if backend != "ir" else "IR node"))

    gpsrx = gpsmod.Gps() if has_gps else None

    def gps_token():
        if not gpsrx:
            return None
        gpsrx.start()
        return "gps" if gpsrx.fresh() else "gps?"

    def location_body():
        if not gpsrx or not cfg["share_pos"]:     # opt-in broadcast (privacy default off)
            return None
        gpsrx.start()
        return gpsmod.fix_message(gpsrx.fix)

    def save_pref(name, value):
        cfg["keep_awake" if name == "awake" else name] = value
        _save_cfg(cfg_key, cfg)

    try:
        chatui.run(app, make_radio=make_radio, settings_fn=_make_settings_fn(cfg_key, cfg, bands),
                   header_tag=header_tag, title=title,
                   initial_channel=lambda: cfg["channel"], error_hint=error_hint,
                   gps_token=gps_token if has_gps else None,
                   location_body=location_body if has_gps else None,
                   prefs={"awake": cfg["keep_awake"], "log": cfg["log"]},
                   save_pref=save_pref, log_name=cfg_key)
    finally:
        if gpsrx:
            gpsrx.stop()
        if paused:
            _systemctl("start")
