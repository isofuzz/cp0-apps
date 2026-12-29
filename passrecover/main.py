#!/usr/bin/env python3
"""recover: recover the password to a file or hash you own and forgot.

Two flows, both pure black & white:
  * unlock a file: pick a protected file (zip / pdf / office / keepass /
                      ssh-key / ...), the app sniffs its type, pulls a crackable
                      hash out of it, you pick a wordlist from ~/wordlists, and it
                      runs hashcat / john on-device. The password shows big, or
                      "not found in <list>".
  * crack a hash: point at a file holding a hash, pick a hashcat mode (or let
                      it auto-detect $zip2$ / $pkzip2$), pick a wordlist, crack.

For your own gear only: files and hashes you own and forgot the password to.
What it can extract itself today: ZIP (ZipCrypto + WinZip AES, a bundled
extractor). pdf / office / keepass / ssh-key / 7z are detected but need john's
jumbo `*2john` extractors (not in Debian's john), which the app says plainly.

All real work (reading files, running hashcat / john) lives in backend.py behind
the FAKE gate, so `tools/cp0-preview apps/recover` renders every screen on a
desktop with a fake crack flow. The same backend powers the headless JSON CLI
(cli.py / cp0-recover).
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cp0
import backend as be

W, H = cp0.W, cp0.H

ABOUT = (
    "recover: for files and hashes you own and forgot the password to. your old "
    "backup zip, your own keepass, a hash you saved. Nothing here goes near a "
    "network; it only runs the local crackers (hashcat / john) against your own "
    "~/wordlists.\n\n"
    "Cracking others' files is illegal in most places. Don't.\n\n"
    "fast.txt runs in seconds; rockyou/mega take minutes to hours on this CPU, so "
    "the app warns before a slow list. Big jobs run better offline on a real machine.\n\n"
    "The defender's side is a long, random passphrase. These crackers chew "
    "through wordlists and simple passwords fast; real entropy is what stops "
    "them, here and in the handshake and nfc apps that feed hashes in."
)

# fake sample files for the preview (detect() maps any missing path to zip)
_FAKE_FILES = ["old-backup.zip", "photos-2019.zip"]

# a small set of common hashcat modes offered in the "crack a hash" flow
_MODES = [
    ("auto (from hash)", None), ("zip AES (13600)", 13600),
    ("zip legacy (17200)", 17200), ("MD5 (0)", 0), ("SHA1 (100)", 100),
    ("SHA-256 (1400)", 1400), ("NTLM (1000)", 1000), ("bcrypt (3200)", 3200),
    ("sha512crypt (1800)", 1800),
]


# ---------------------------------------------------------------- file browser
def browse(app):
    """Pick a file. Returns an absolute path, or None on Esc. FAKE serves a
    short sample listing so the preview can walk the unlock flow."""
    if be.FAKE:
        c = app.menu(_FAKE_FILES, title="pick a file", hint="enter pick  esc back")
        return None if c is None else os.path.expanduser("~/" + _FAKE_FILES[c])
    cur = os.path.expanduser("~")
    while app.running:
        try:
            names = sorted(os.listdir(cur))
        except OSError:
            names = []
        dirs = [n for n in names if os.path.isdir(os.path.join(cur, n))]
        files = [n for n in names if os.path.isfile(os.path.join(cur, n))]
        rows = [".. (up)"] + ["%s/" % d for d in dirs] + files
        short = cur if len(cur) <= 30 else "..." + cur[-27:]
        c = app.menu(rows, title=short, hint="enter open  esc back")
        if c is None:
            return None
        if c == 0:
            cur = os.path.dirname(cur) or "/"
        elif c <= len(dirs):
            cur = os.path.join(cur, dirs[c - 1])
        else:
            return os.path.join(cur, files[c - 1 - len(dirs)])
    return None


# ---------------------------------------------------------------- wordlist pick
def pick_wordlist(app, target):
    """Pick a wordlist (slow-confirm for rockyou/mega). Returns the path or None."""
    wls = be.list_wordlists()
    if not wls:
        app.message("No wordlists in ~/wordlists.\n\nAdd fast.txt / rockyou.txt / "
                    "mega.txt there, or crack offline on a real machine.",
                    title="no wordlists")
        return None
    labels = ["%s · %s" % (wl["name"], wl["size"]) for wl in wls]
    c = app.menu(labels, title="wordlist for %s" % target[:14],
                 hint="enter pick  esc back")
    if c is None:
        return None
    wl = wls[c]
    if wl.get("slow"):                              # rockyou/mega warn, fast is free
        ok = app.menu(["yes · run it on-device", "no · fast.txt / offline first"],
                      title="slow on this cpu",
                      hint="%s: minutes to hours here" % wl["name"])
        if ok != 0:
            return None
    return wl["path"]


# ---------------------------------------------------------------- crack screen
def draw_crack(app, cr, tick):
    app.title("crack", right=(cr.wl_name or "")[:16])
    app.text(8, 30, "tool", size=11, color=cp0.DIM)
    app.text(70, 28, "%s%s" % (cr.tool or "-",
                               ("  -m %s" % cr.mode) if cr.mode is not None else ""), size=12)
    app.text(8, 50, "wordlist", size=11, color=cp0.DIM)
    app.text(70, 48, (cr.wl_name or "-")[:28], size=12)
    if cr.error:
        for i, ln in enumerate(app.wrap(cr.error, width=W - 16, size=13)[:3]):
            app.text(8, 74 + i * 16, ln, size=13, color=cp0.MID)
        app.hint("esc back")
    elif cr.done and cr.found is not None:
        app.rect(8, 84, W - 16, 42, color=cp0.WHITE)
        app.text(0, 89, "password", size=11, color=cp0.MID, align="center", width=W)
        app.text(0, 102, cr.found[:28], size=18, bold=True, align="center", width=W)
        app.hint("esc back · (own gear only)")
    elif cr.done:
        app.text(8, 84, "not found in %s" % (cr.wl_name or "")[:18], size=14)
        app.text(8, 106, "try a bigger list, or crack offline", size=11, color=cp0.DIM)
        app.hint("esc back")
    else:
        spin = "|/-\\"[(tick // 3) % 4]
        app.text(8, 78, "%s cracking...  %ds" % (spin, int(cr.elapsed)), size=14)
        for i, ln in enumerate(app.wrap(cr.status, width=W - 16, size=11)[:2]):
            app.text(8, 102 + i * 14, ln, size=11, color=cp0.DIM)
        app.hint("esc stop")


def run_crack(app, cr):
    """Live crack screen; blocks (with its own loop) until Esc."""
    old, app.esc_quits = app.esc_quits, False
    tick = 0
    try:
        while app.running:
            for k in app.keys(0.08):
                if k.name in ("esc", "del"):
                    cr.stop()
                    return
            tick += 1
            app.clear()
            draw_crack(app, cr, tick)
            app.show()
    finally:
        cr.stop()
        app.esc_quits = old


# ---------------------------------------------------------------- flows
def detect_label(t):
    return {"zip": "zip archive", "office": "office document", "pdf": "pdf",
            "keepass": "keepass database", "ssh-key": "ssh private key",
            "luks": "luks volume", "7z": "7-zip archive", "gpg": "gpg file",
            "unknown": "unknown"}.get(t, t)


def flow_file(app):
    path = browse(app)
    if not path:
        return
    name = os.path.basename(path)
    app.busy("reading %s..." % name[:18])
    t = be.detect(path)
    if t == "unknown":
        app.message("Can't tell what %s is.\n\nIf it's a raw hash, use 'crack a "
                    "hash' instead." % name, title="unknown file")
        return
    job = app.background(be.extract_hash, path)
    while app.running and not job["done"]:
        app.busy("extracting hash (%s)..." % detect_label(t))
        app.keys(0.1)
    if not app.running:
        return
    ex = job.get("result") or {"ok": False, "error": job.get("error", "failed")}
    if not ex.get("ok"):
        app.message(ex.get("error", "could not extract a hash"),
                    title=detect_label(t))
        return
    wl = pick_wordlist(app, name)
    if not wl:
        return
    cr = be.crack(ex["hash"], wl, mode=ex.get("mode"))
    run_crack(app, cr)


def flow_hash(app):
    path = browse(app)
    if not path:
        return
    c = app.menu([m[0] for m in _MODES], title="hash mode",
                 hint="auto reads $zip2$/$pkzip2$")
    if c is None:
        return
    mode = _MODES[c][1]
    wl = pick_wordlist(app, os.path.basename(path))
    if not wl:
        return
    cr = be.crack(path, wl, mode=mode)
    run_crack(app, cr)


# ---------------------------------------------------------------- main
def main():
    app = cp0.App("passrecover", fps=12)
    try:
        while app.running:
            c = app.menu(["unlock a file", "crack a hash", "about / legal"],
                         title="passrecover", hint="enter pick  esc quit")
            if c is None:
                break
            if c == 0:
                flow_file(app)
            elif c == 1:
                flow_hash(app)
            else:
                app.message(ABOUT, title="own gear only")
    finally:
        be.restore_all()


if __name__ == "__main__":
    main()
