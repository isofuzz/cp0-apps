#!/usr/bin/env python3
"""Headless JSON CLI for the ir app, following the cp0 CLI convention.

Reuses the UI-free parts of apps/ir/main.py (the universal code DB, the learned
`Store`, send_button and blast over ir-ctl) without running its main(). Prints
one JSON object and exits non-zero on failure.

    cp0-remote list                              # universal + learned remotes and their buttons
    cp0-remote learn <remote> <button> [--seconds S]  # record a button via the built-in IR receiver (RX)
    cp0-remote send <remote> <button> --yes      # transmit one button (fires IR)
    cp0-remote expose <remote> <button>          # publish a learned code to HA as a button
    cp0-remote unexpose <remote> <button>        # remove it from HA

A universal remote name is tv / ac / audio (its button blasts every brand code).
`learn` RECEIVES (built-in IR receiver /dev/lirc1), so it is passive -- no --yes;
point the remote at the Zero's IR window and press the button in the window.
`send` emits infrared, so it requires --yes. Only aim it at equipment you own.
CP0_HEADLESS defaults to 1 (no framebuffer), which fakes ir-ctl. To send real
IR or record a real button on the device, run with CP0_HEADLESS=0.
"""
import argparse
import importlib.util
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)


def _load_app():
    spec = importlib.util.spec_from_file_location("ir_main", os.path.join(_HERE, "main.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _out(obj):
    print(json.dumps(obj))
    sys.exit(0 if obj.get("ok") else 1)


def cmd_list(_a):
    app = _load_app()
    store = app.Store()
    universal = [{"name": k, "kind": "universal", "label": app.UNIVERSAL[k]["label"],
                  "buttons": list(app.UNIVERSAL[k]["buttons"].keys())}
                 for k in app.UNIVERSAL_ORDER]
    exposed = app.ha_load()
    custom = [{"name": r, "kind": "custom", "buttons": store.buttons(r),
               "exposed": sorted(app.ha_exposed_set(exposed, r))}
              for r in store.remotes()]
    tx = app.tx_candidates()[0]
    _out({"ok": True, "tx": tx, "emitter": app.tx_label(tx),
          "ha_available": app.hapush.available(),
          "universal": universal, "custom": custom})


def cmd_learn(a):
    """Record one button into a (new or existing) remote via the built-in IR
    receiver. Reuses main.LearnSession (ir-ctl -r on /dev/lirc1). RX only -- it
    does not transmit, so no --yes. Headless (CP0_HEADLESS=1) fakes a capture; on
    the device it waits for a real button press in the window."""
    import time
    app = _load_app()
    store = app.Store()
    remote = a.remote
    if remote not in store.remotes():
        store.add_remote(remote)
    rx = a.rx or app.RX_DEFAULT
    button = app._safe(a.button)
    sess = app.LearnSession(store, rx, remote, button)
    sess.start()
    if sess.error:
        _out({"ok": False, "error": "ir-ctl: %s" % sess.error,
              "note": "needs the built-in IR receiver at %s (run on the device)" % rx})
    t0 = time.time()
    while time.time() - t0 < a.seconds:
        sess.poll()
        if sess.idle_done():
            break
        time.sleep(0.1)
    got = sess.finish(save=True)
    _out({"ok": bool(got), "remote": remote, "button": button, "rx": rx, "captured": bool(got),
          "note": ("saved; replay with `cp0-tool remote send %s %s --yes`" % (remote, button)) if got else
                  ("no code captured: aim the remote at the Zero's IR window and press the "
                   "button during the ~%gs window, then retry" % a.seconds)})


def cmd_send(a):
    if not a.yes:
        _out({"ok": False, "error": "refused: this emits infrared. aim it only at "
              "equipment you own and re-run with --yes."})
    app = _load_app()
    store = app.Store()
    tx = app.tx_candidates()[0]
    remote, button = a.remote, a.button
    if remote in app.UNIVERSAL:
        buttons = app.UNIVERSAL[remote]["buttons"]
        if button not in buttons:
            _out({"ok": False, "error": "no button '%s' in universal '%s'" % (button, remote)})
        sent = app.blast(tx, buttons[button])
        _out({"ok": sent > 0, "kind": "universal", "remote": remote, "button": button,
              "codes_sent": sent, "tx": tx})
    if remote not in store.remotes():
        _out({"ok": False, "error": "no remote '%s' (see: cp0-remote list)" % remote})
    if not store.has_button(remote, button):
        _out({"ok": False, "error": "no button '%s' on remote '%s'" % (button, remote)})
    ok = app.send_button(store, tx, remote, button)
    _out({"ok": bool(ok), "kind": "custom", "remote": remote, "button": button, "tx": tx})


def _expose(a, on):
    app = _load_app()
    store = app.Store()
    if a.remote not in store.remotes():
        _out({"ok": False, "error": "no learned remote '%s' (universal codes aren't exposed)" % a.remote})
    if not store.has_button(a.remote, a.button):
        _out({"ok": False, "error": "no button '%s' on '%s'" % (a.button, a.remote)})
    data = app.ha_load()
    is_on = app.ha_find(data, a.remote, a.button) is not None
    if on == is_on:
        _out({"ok": True, "remote": a.remote, "button": a.button, "exposed": on, "unchanged": True})
    now, pushed, saved = app.ha_toggle(data, a.remote, a.button)
    if not saved:
        _out({"ok": False, "error": "could not write %s; nothing changed" % app.HA_EXPOSE_PATH})
    c = app.ha_find(data, a.remote, a.button)
    _out({"ok": True, "remote": a.remote, "button": a.button, "exposed": now,
          "pushed_to_ha": pushed, "fake": bool(app.FAKE),
          "slug": c["slug"] if c else app.ha_slug(a.remote, a.button)})


def cmd_expose(a):
    _expose(a, True)


def cmd_unexpose(a):
    _expose(a, False)


def cmd_selftest(_a):
    """Checks the parts the GUI and this CLI share: the universal code DB, the
    FAKE store, the emitter picker, HA-expose bookkeeping and the raw-codes view.
    Runs in FAKE mode (no ir-ctl, disk or broker)."""
    # Force FAKE before main.py is loaded: an inherited CP0_REAL=1 or
    # CP0_HEADLESS=0 must never let the selftest fire real IR or touch HA.
    os.environ["CP0_FAKE"] = "1"
    app = _load_app()
    if not app.FAKE:
        _out({"ok": False, "error": "selftest refused: app is not in FAKE mode"})
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # --- universal DB: the three categories, each button a list of (proto, code)
    ck("universal has tv/ac/audio", set(app.UNIVERSAL) == {"tv", "ac", "audio"})
    tvp = app.UNIVERSAL["tv"]["buttons"]["power"]
    ck("tv power blasts >=3 brands", len(tvp) >= 3)
    ck("codes are (proto, scancode)",
       all(isinstance(c, tuple) and len(c) == 2 for c in tvp))
    # kernel scancode format (rc-map.h): bytes LSB-first, packed by NEC type
    ck("nec LG power -> nec:0x0408", app.nec_code(0x20df10ef) == ("nec", "0x0408"))
    ck("nec Samsung power -> necx:0x070702", app.nec_code(0xe0e040bf) == ("necx", "0x070702"))
    ck("nec no check byte -> nec32", app.nec_code(0x20df10ee) == ("nec32", "0xfb047708"))
    ck("sony12 TV power -> 0x010015", app.sony12_code(0xa90) == ("sony12", "0x010015"))
    ck("sony12 audio power -> 0x100015", app.sony12_code(0xa81) == ("sony12", "0x100015"))

    # --- slug: HA-safe, collapses punctuation, never empty
    ck("ha_slug normal", app.ha_slug("My TV", "vol+") == "my_tv_vol")
    ck("ha_slug never empty", app.ha_slug("", "") == "code")

    # --- FAKE store: seeded sample remote + its buttons, no disk
    store = app.Store()
    ck("store is fake", store.fake)
    ck("store seeds 'my tv'", "my tv" in store.remotes())
    ck("seeded buttons present", set(store.buttons("my tv")) >= {"power", "vol+"})
    r = store.add_remote("bench")
    ck("add_remote works", r == "bench" and "bench" in store.remotes())

    # --- emitter: built-in by default, labelled for display
    txs = app.tx_candidates()
    ck("tx_candidates has built-in", app.TX_DEFAULT in txs)
    ck("tx_label built-in", app.tx_label(app.TX_DEFAULT) == "built-in")

    # --- send is a no-op success in FAKE (never calls ir-ctl)
    ck("send_scancode fake ok", app.send_scancode(app.TX_DEFAULT, "nec", "0x1") is True)
    ck("blast counts every code", app.blast(app.TX_DEFAULT, tvp) == len(tvp))
    ck("send_button fake ok", app.send_button(store, app.TX_DEFAULT, "my tv", "power") is True)

    # --- HA bookkeeping (in memory: no save, no broker)
    data = {"codes": [{"remote": "my tv", "button": "power",
                       "slug": "my_tv_power", "name": "My Tv power"}]}
    ck("ha_find hit", app.ha_find(data, "my tv", "power") is not None)
    ck("ha_find miss", app.ha_find(data, "my tv", "mute") is None)
    ck("ha_exposed_set", app.ha_exposed_set(data, "my tv") == {"power"})
    # FAKE never reads/writes the real exposure file or talks to the broker
    real_path, app.HA_EXPOSE_PATH = app.HA_EXPOSE_PATH, "/nonexistent/cp0-ir-selftest.json"
    called = []
    real_pub = app.hapush.publish_button
    app.hapush.publish_button = lambda *a_, **k_: called.append(a_) or True
    try:
        mem = app.ha_load()
        now, pushed, saved = app.ha_toggle(mem, "my tv", "vol+")
        ck("fake ha_toggle saves in memory, no broker",
           now and saved and pushed is None and not called)
        ck("fake ha store round-trips", app.ha_find(app.ha_load(), "my tv", "vol+") is not None)
        ck("fake ha never touched disk", not os.path.exists(app.HA_EXPOSE_PATH))
        # vol+ and vol- get distinct slugs
        now2, _, _ = app.ha_toggle(mem, "my tv", "vol-")
        slugs = [c["slug"] for c in mem["codes"]]
        ck("ha slugs unique (vol+ vs vol-)", now2 and len(slugs) == len(set(slugs)))
    finally:
        app.hapush.publish_button = real_pub
        app.HA_EXPOSE_PATH = real_path

    # rename never overwrites an existing recording
    st2 = app.Store()
    ck("rename to existing button refused",
       st2.rename_button("my tv", "vol+", "power") == "vol+"
       and set(st2.buttons("my tv")) >= {"vol+", "power"})
    ck("rename to new name works", st2.rename_button("my tv", "input", "source") == "source")
    st2.add_remote("other")
    ck("rename remote onto existing refused", st2.rename_remote("other", "my tv") == "other")

    # --- raw 'v' view: universal shows the ir-ctl commands, learned the capture
    raw_u = app.raw_lines("universal", "tv", "power", store)
    ck("raw universal lists ir-ctl -S", "ir-ctl -S" in raw_u and "nec:" in raw_u)
    raw_c = app.raw_lines("custom", "my tv", "power", store)
    ck("raw learned shows replay cmd", "ir-ctl -s" in raw_c)

    passed = sum(1 for c in checks if c["ok"])
    _out({"ok": passed == len(checks), "passed": passed,
          "total": len(checks), "checks": checks})


def main():
    p = argparse.ArgumentParser(prog="cp0-remote", description="headless IR remote (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="universal + learned remotes and buttons")
    sub.add_parser("selftest", help="headless assertions (fake; no ir-ctl)")
    lp = sub.add_parser("learn", help="record a button via the built-in IR receiver (RX)")
    lp.add_argument("remote", help="remote name to save under (created if new)")
    lp.add_argument("button", help="button name (e.g. power, vol+)")
    lp.add_argument("--seconds", type=float, default=8.0, help="capture window (default 8s)")
    lp.add_argument("--rx", default=None, help="receiver device (default /dev/lirc1)")
    sp = sub.add_parser("send", help="transmit one button (--yes; fires IR)")
    sp.add_argument("remote", help="a universal name (tv/ac/audio) or a learned remote")
    sp.add_argument("button", help="the button to fire")
    sp.add_argument("--yes", action="store_true")
    for cmd, helptext in (("expose", "publish a learned code to HA as a button"),
                          ("unexpose", "remove a learned code from HA")):
        sp = sub.add_parser(cmd, help=helptext)
        sp.add_argument("remote", help="a learned remote")
        sp.add_argument("button", help="the button")
    a = p.parse_args()
    try:
        {"list": cmd_list, "learn": cmd_learn, "send": cmd_send, "selftest": cmd_selftest,
         "expose": cmd_expose, "unexpose": cmd_unexpose}[a.cmd](a)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
