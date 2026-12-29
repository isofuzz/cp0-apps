#!/usr/bin/env python3
"""meshchat: shared runner for the mesh-client chat apps (meshtastic, meshcore).
One implementation; each app calls run() with its mode. The node does the radio;
this is a companion UI over USB-serial. Channels and contacts/DM come from the
node DB and are rendered by chatui (the Radio exposes has_contacts/has_channels).

meshtastic -> meshtasticd or a Meshtastic node (official `meshtastic` lib).
meshcore   -> a MeshCore node (`meshcore` lib).
Region, preset and channels are configured on the node, not here.

The node's port defaults to "auto" (chatradio.resolve_mesh: the
MESHTASTIC_PORT / MESHCORE_PORT setting, meshtasticd on localhost:4403, a
USB board serialdev recognises, then /dev/ttyACM0). Setup takes a tty path,
"tcp" or "tcp:host:port" to pin it.
"""
import json
import os

import cp0
import chatradio as rad
import chatui

_TAG = {"meshtastic": "meshtastic", "meshcore": "meshcore"}
_DEFAULT_PORT = "auto"


def _cfg_path(key):
    return os.path.expanduser("~/.config/cp0/%s.json" % key)


def _load_cfg(key, mode):
    cfg = {"mode": mode, "nick": "me", "port": _DEFAULT_PORT, "channel": 0}
    try:
        with open(_cfg_path(key)) as f:
            cfg.update(json.load(f))
    except Exception:  # noqa: BLE001
        pass
    cfg["mode"] = mode                              # pinned per app
    cfg["port"] = cfg.get("port") or _DEFAULT_PORT
    if cfg["port"] in rad.MESH_AUTO:                # the old saved default means auto
        cfg["port"] = _DEFAULT_PORT
    cfg["nick"] = (cfg.get("nick") or "")[:rad.NICK_MAX]
    cfg["channel"] = max(rad.CHAN_MIN, min(rad.CHAN_MAX, int(cfg.get("channel", 0))))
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


def _make_settings_fn(key, cfg):
    def settings_fn(app):
        before = (cfg["port"],)
        sel = 0
        old, app.esc_quits = app.esc_quits, False
        try:
            while app.running:
                rows = [("node port", cfg["port"]),
                        ("nickname", cfg["nick"] or "-"),
                        ("start chat", "")]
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
                        field = rows[sel][0]
                        if field == "node port":
                            v = app.input("auto, /dev/ttyUSB0 or tcp:host", cfg["port"])
                            if v is not None and v.strip():
                                cfg["port"] = v.strip()
                        elif field == "nickname":
                            v = app.input("display name", cfg["nick"])
                            if v is not None:
                                cfg["nick"] = v.strip()[:rad.NICK_MAX]
                        elif field == "start chat":
                            _save_cfg(key, cfg)
                            return before != (cfg["port"],)
                        sel = min(sel, len(rows) - 1)
                    elif k.name in ("esc", "del"):
                        _save_cfg(key, cfg)
                        return before != (cfg["port"],)
        finally:
            app.esc_quits = old
        return before != (cfg["port"],)
    return settings_fn


def run(app, mode, cfg_key, title):
    """Entry point for a mesh-client app. `mode` in {meshtastic, meshcore}."""
    cfg = _load_cfg(cfg_key, mode)

    def make_radio():
        return rad.make_radio(cfg)

    def header_tag(radio):
        return ""        # the app title already names the mesh; channel shows the room

    def error_hint(radio):
        where = getattr(radio, "where", None) or cfg["port"]
        if mode == "meshtastic":
            ask = ("no meshtasticd, no node on USB" if where == "auto"
                   else "is the node on %s?" % where)
            return ("mesh node not reachable:\n%s\n(meshtasticd / Meshtastic lib)\n\n"
                    "(%s)\n\npress Tab -> settings to retry." % (ask, radio.error or "?"))
        return ("meshcore node not reachable at %s:\nconnect the node over USB and\n"
                "install the `meshcore` lib (DEPLOY.md).\n\n(%s)" % (where, radio.error or "?"))

    def save_pref(name, value):
        cfg["keep_awake" if name == "awake" else name] = value
        _save_cfg(cfg_key, cfg)

    chatui.run(app, make_radio=make_radio, settings_fn=_make_settings_fn(cfg_key, cfg),
               header_tag=header_tag, title=title, initial_channel=0, error_hint=error_hint,
               prefs={"awake": cfg["keep_awake"], "log": cfg["log"]},
               save_pref=save_pref, log_name=cfg_key)
