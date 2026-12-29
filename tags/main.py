#!/usr/bin/env python3
"""nfc: a GUI for the PN532Killer v1.1 (13.56 MHz + optional 125 kHz LF).

Home picks a mode:
  * read     tap a tag -> UID, type, size and a scrollable hex dump (the star).
  * emulate  replay a previously-read / saved card (confirms first; own cards).
  * sniff    watch reader<->tag traffic (advanced).
  * lf 125k  read a low-frequency tag with the optional antenna (advanced).

Read cards are saved under apps/nfc/data/ (gitignored) so they can be emulated
later. All hardware I/O is isolated in reader.py. In the headless preview there
is no serial port, so a fake backend serves one sample MIFARE tag and every
screen renders. Pure black/white house style, no colour.

Preview (no device):
    tools/cp0-preview apps/nfc
    tools/cp0-preview apps/nfc wait:1 enter wait:2 down down down enter esc esc
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # find reader.py

import cp0
import reader as nfc

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

MODES = [
    ("scan", "scan & do its best"),
    ("read", "tap & dump a tag"),
    ("map", "sector key map"),
    ("dump", "clone a classic (killer)"),
    ("emulate", "replay a saved card"),
    ("sniff", "crack at your reader"),
    ("lf 125k", "low-freq tag  (adv)"),
]


# ---------------------------------------------------------------- saved cards
def saved_cards():
    """List saved cards, newest first: [(name, dict), ...]."""
    out = []
    try:
        for fn in sorted(os.listdir(DATA_DIR)):
            if not fn.endswith(".json"):
                continue
            try:
                with open(os.path.join(DATA_DIR, fn)) as f:
                    c = json.load(f)
                c["blocks"] = [(a, bytes.fromhex(h)) for a, h in c.get("blocks", [])]
                out.append((c.get("name", fn[:-5]), c))
            except (OSError, ValueError):
                pass
    except OSError:
        pass
    out.sort(key=lambda t: t[1].get("ts", 0), reverse=True)
    return out


def save_card(card, name):
    """Write a saved card to data/<slug>.json. Schema v2 (card-type expansion):
    the Classic fields stay as-is for back-compat; `family` + the type-specific
    fields below are added so a non-Classic dump round-trips and the archive sibling
    can index by family. Absent fields are simply omitted.

      common : schema, name, uid, atqa, sak, type, size, family, ts,
               blocks [[addr, HEXSTR], ...]   (16B Classic blocks OR 4B UL/NTAG
               pages OR ISO15693 blocks -- length tells them apart)
      classic: sectors_unlocked, sectors_total
      ul/ntag: subtype, version (GET_VERSION, spaced hex), signature, pwd, pack
      desfire: applications [AID,...], free_mem, desfire_version   (identify-only)
      iso15693: dsfid, afi
    """
    os.makedirs(DATA_DIR, exist_ok=True)
    fam = card.get("family") or nfc.family(card.get("type", ""))
    rec = {"schema": 2, "name": name, "uid": card["uid"], "atqa": card.get("atqa", 0),
           "sak": card.get("sak", 0), "type": card.get("type"), "size": card.get("size"),
           "family": fam, "ts": card.get("ts", time.time()),
           "sectors_unlocked": card.get("sectors_unlocked", 0),
           "sectors_total": card.get("sectors_total", 0),
           "blocks": [(a, d.hex().upper()) for a, d in card.get("blocks", [])]}
    for k in ("subtype", "version", "signature", "pwd", "pack",
              "applications", "free_mem", "desfire_version", "dsfid", "afi"):
        if card.get(k) is not None:
            rec[k] = card[k]
    slug = "".join(c if c.isalnum() else "-" for c in name).strip("-") or "card"
    with open(os.path.join(DATA_DIR, slug + ".json"), "w") as f:
        json.dump(rec, f)


# ---------------------------------------------------------------- teaching
ABOUT = (
    "nfc reads the little 13.56 MHz chips in access cards, transit passes, hotel "
    "keys, pet tags and phone-tap stickers. The reader powers the tag over the "
    "air and asks it to talk.\n\n"
    "read taps a tag and shows what it is. Every tag answers with a UID (its "
    "serial number), an ATQA and SAK (two codes that say which family it is: "
    "MIFARE Classic, Ultralight/NTAG, DESFire), and, if the keys are known, its "
    "memory as a hex dump. Classic cards are split into sectors locked by keys; "
    "'2/16 unlocked' means two sectors opened with common factory keys.\n\n"
    "emulate makes the reader pretend to be a card you read or saved, so holding "
    "it to a reader replies with that UID. Your own cards only.\n\n"
    "sniff watches a real reader<->tag conversation. lf 125k reads the older "
    "low-frequency tags (both need extra on-device setup).\n\n"
    "raw: press v on a read tag to see the actual reader<->tag handshake behind "
    "the pretty header. To poke a tag by hand, use a terminal (gh0st kali) or "
    "`cp0-tags read` for JSON.\n\n"
    "ethics: read or clone only cards you own or are authorised to test. A UID "
    "alone is rarely the whole secret; most systems check more than the serial.\n\n"
    "the defender's side is skimmer, which spots the reader side of this, a "
    "hidden NFC reader quietly tapping cards that come near it.\n\n"
    "--- MIFARE Classic keys ---\n"
    "Each sector is locked by a key A and a key B; access bits in the sector "
    "trailer say which key reads/writes what. Key kinds you meet:\n"
    "- default/factory (FFFFFFFFFFFF, A0A1.., etc) - open instantly by dictionary.\n"
    "- diversified - derived per-card from the UID; not in a dictionary.\n"
    "- hardened (EV1 / Plus-SL1) - the chip's nonce is unpredictable; the classic "
    "math fails, you need 'hardnested'.\n"
    "- static-nonce (some Fudan) - needs the staticnested variant.\n\n"
    "--- cracking ladder (what this app can do) ---\n"
    "1. dictionary: tap the fob on the cap/killer; read tries thousands of known "
    "keys. Most cards give up several sectors this way (your fob: 11/16).\n"
    "2. nested: from ONE known key, recover the rest - but reliable nested needs "
    "tight timing (a Proxmark). On the killer-over-USB it is too jittery, so the "
    "Cardputer does NOT crack the holdouts at the desk.\n"
    "3. at YOUR reader (the reliable Cardputer path for the holdouts):\n"
    "   - sniff: `cp0-tags sniff`, killer in sniffer mode between fob and reader; "
    "mfkey64 recovers the key from one real unlock.\n"
    "   - emulate: `cp0-tags emulate`, killer pretends to be the fob; tap it on the "
    "reader twice; mfkey32 recovers that sector's key.\n"
    "4. hardnested / Proxmark: for fully hardened cards with no default keys.\n\n"
    "--- other card types (scan does the most each reader allows) ---\n"
    "- Ultralight / NTAG: page-based, no sectors. scan reads every page, detects the "
    "exact part (NTAG213/215/216, UL EV1) from GET_VERSION, and tries the default "
    "password; a Proxmark adds pwdgen for diversified (Amiibo/transit) passwords.\n"
    "- DESFire / JCOP (ISO14443-4): identify only - the data is AES/3DES-locked with "
    "per-app keys, so there is no crack path on this hardware (a Proxmark just lists "
    "the applications and card version).\n"
    "- ISO15693 / iCode (vicinity tags): a Proxmark reads and dumps them (hf 15); the "
    "PN532Killer and the ST25R cap here are 13.56 MHz ISO14443 only, so scan says so "
    "rather than pretend.\n\n"
    "hardware honesty: the CardputerZero + PN532Killer read, sniff, emulate and "
    "clone, and crack default-key sectors; the holdouts come from sniffing or "
    "emulating at the card's own reader. The app never shows a key it did not "
    "actually recover.")

DETAIL_HELP = (
    "what this tag is telling you:\n\n"
    "uid: the tag's serial number. Sometimes the only thing a cheap system "
    "checks; often not the real secret.\n\n"
    "type: the chip family, worked out from ATQA and SAK (two short codes the "
    "tag sends when it wakes up).\n\n"
    "sectors n/m: MIFARE Classic memory is split into m locked sectors; n opened "
    "with well-known factory keys. Fewer unlocked means better protected.\n\n"
    "the dump: each row is one memory block in hex, with its text on the right. "
    "Block 0 is the maker block (UID and type); sector trailers hold the keys and "
    "access bits.\n\n"
    "v shows the raw reader<->tag handshake. Own cards only.")

HOME_KEYS = [("up/down", "pick a mode"), ("enter", "open it"), ("r", "rescan for a reader")]
DETAIL_KEYS = [("up/down", "scroll the dump"), ("left/right", "page up / down"),
               ("s", "save this card"), ("e", "emulate it now"),
               ("v", "raw reader<->tag handshake")]


def help_overlay(app, topic="home", keys=None):
    """The `?` teaching overlay: plain-language, what it does, what the numbers
    mean, and the ethics line. `topic` picks the home primer or the read-detail one."""
    app.esc_quits = False
    try:
        app.message(DETAIL_HELP if topic == "detail" else ABOUT,
                    title="nfc · help" if topic == "home" else "what's on this tag",
                    keys=keys)
    finally:
        app.esc_quits = True


def raw_view(app, card):
    """The `v` escape hatch on a read tag: the real ISO14443A handshake the reader
    ran (REQA/ATQA/anticollision/SELECT/SAK), plus where the memory dump came from
    and how to poke a tag by hand. Pure B/W, scrollable."""
    lines = ["identification handshake (reader <-> tag):", ""]
    for who, hx in nfc.id_exchange(card):
        arrow = "->" if who.startswith("reader") else "<-"
        lines.append("%s %s" % (arrow, hx))
    nblk = len(card.get("blocks", []))
    lines += ["",
              "26 = REQA (wake). ATQA + SAK name the family. 93 20/70 =",
              "anticollision + SELECT (pick this UID). Then the reader",
              "read %d memory block%s, the hex dump on the read screen."
              % (nblk, "" if nblk == 1 else "s"),
              "",
              "poke a tag by hand: gh0st kali  (or cp0-tags read)"]
    app.esc_quits = False
    try:
        app.message("\n".join(lines), title="raw exchange")
    finally:
        app.esc_quits = True


# ---------------------------------------------------------------- helpers
def _ascii(b):
    return "".join(chr(x) if 32 <= x < 127 else "." for x in b)


def dump_rows(blocks):
    """Flatten blocks into display rows: (label, hex8, ascii8). 8 bytes a row,
    the block address on the first sub-row."""
    rows = []
    for addr, data in blocks:
        for off in (0, 8):
            chunk = data[off:off + 8]
            if not chunk:
                continue
            lbl = "%02X" % addr if off == 0 else "  "
            rows.append((lbl, " ".join("%02X" % x for x in chunk), _ascii(chunk)))
    return rows


# ---------------------------------------------------------------- scan (do-its-best)
_READER_LABEL = {"proxmark": "Proxmark", "serial": "PN532Killer", "st25r": "ST25R cap",
                 "unit": "NFC unit", "fake": "demo", "none": "no reader"}


def _reader_label(rdr):
    return rdr.status if rdr.backend == "proxmark" else _READER_LABEL.get(rdr.backend, rdr.status)


def screen_scan(app, rdr):
    """The one guided flow: detect the reader AND the presented card, run the hardest
    attack that hardware can do on that card, show it live on the sector map, then
    offer to save and emulate (clone). Calm + minimal keys; auto-picks per backend."""
    app.esc_quits = False
    try:
        rdr.detect(force=True)
        if rdr.backend in (None, "none"):
            app.message("No reader found. Plug in the NFC cap, a PN532Killer, or a "
                        "Proxmark, then try again.", title="scan")
            return

        card = None
        while app.running and card is None:
            app.clear(); app.title("scan", right=_reader_label(rdr))
            app.text(0, 54, "Tap a card on the reader", size=15, color=cp0.WHITE,
                     align="center", width=cp0.W)
            app.hint("enter scan - esc back")
            app.show()
            go = False
            for k in app.keys(0.4):
                if k.name in ("esc", "del"):
                    return
                if k.name == "enter":
                    go = True
            if not go:
                continue
            app.clear(); app.title("scan")
            app.text(0, 70, "reading...", size=15, color=cp0.WHITE, align="center", width=cp0.W)
            app.show()
            for _ in range(8):
                card = rdr.read_tag()
                if card:
                    break
                time.sleep(0.2)
            if not card:
                app.clear(); app.title("scan", right=_reader_label(rdr))
                app.text(0, 64, "no card - hold it flat and retry", size=13,
                         color=cp0.MID, align="center", width=cp0.W)
                app.hint("enter retry - esc back")
                app.show()
                _settle(app, 0.8)
        if not card:
            return

        uid = card.get("uid")
        uid_hex = (uid if isinstance(uid, str) else " ".join("%02X" % b for b in uid)).replace(" ", "")
        fam = card.get("family") or nfc.family(card.get("type", ""))

        # --- do the hardest attack this reader can run, on a background thread so
        #     esc aborts (a long dictionary grind no longer wedges the UI/port) ---
        abort = {"stop": False}
        state = {"did": "working", "unlocked": 0, "tot": _classic_total(card.get("type", ""))}

        def progress(sec, tot, unlocked):
            state["tot"] = tot or state["tot"]
            state["unlocked"] = unlocked

        def work():
            return rdr.attack(card, progress=progress, should_stop=lambda: abort["stop"])

        box = app.background(work)
        sp = 0
        while app.running and not box["done"]:
            app.clear(); app.title("scan", right=_reader_label(rdr))
            app.text(0, 20, card.get("type", "?"), size=13, color=cp0.WHITE,
                     align="center", width=cp0.W)
            if fam == "classic":
                _draw_sector_map(app, card, uid_hex, y_top=44)
            else:
                app.text(0, 70, "%s %s" % (_SPIN[sp % 4], state["did"]), size=13,
                         color=cp0.MID, align="center", width=cp0.W)
            app.text(0, cp0.H - 30, "working... (esc to stop)", size=10, color=cp0.DIM,
                     align="center", width=cp0.W)
            app.hint("esc stop")
            app.show(); sp += 1
            for k in app.keys(0.25):
                if k.name in ("esc", "del"):
                    abort["stop"] = True
        if box.get("error"):
            app.message("attack error: " + str(box["error"])[:60], title="scan")
            return
        card, rep = box.get("result") or (card, card.get("report", {}))
        fam = card.get("family") or fam

        # --- result: inline map / summary + honest how-far + save / emulate / clone ---
        while app.running:
            app.clear(); app.title("scan", right=_reader_label(rdr))
            app.text(0, 18, card.get("type", "?"), size=14, bold=True, color=cp0.WHITE,
                     align="center", width=cp0.W)
            nk, tot = (0, 0)
            if fam == "classic":
                nk, tot = _draw_sector_map(app, card, uid_hex, y_top=38)
            else:
                _draw_noclassic(app, card, uid_hex, y_top=40)
            # honest coverage lines: what it did/got, and what a better tool adds.
            yb = cp0.H - 54
            got = ("%s: %s" % (rep.get("did"), rep.get("got"))) if rep.get("got") else rep.get("did", "")
            if got:
                app.text(0, yb, got, size=10, color=cp0.MID, align="center", width=cp0.W)
            if rep.get("note"):
                app.text(0, yb + 12, rep["note"][:52], size=9, color=cp0.DIM, align="center", width=cp0.W)
            if rep.get("better"):
                app.text(0, yb + 23, "better: " + rep["better"][:44], size=9, color=cp0.DIM,
                         align="center", width=cp0.W)
            holdout = bool(fam == "classic" and tot and nk < tot and rdr.backend == "serial")
            can_clone = rdr.backend == "proxmark" and fam == "classic" and tot and nk > 0
            can_emulate = rdr.backend != "none" and fam == "classic"
            parts = ["s save"]
            if can_emulate:
                parts.append("e emulate")
            if can_clone:
                parts.append("w write-magic")
            if holdout:
                parts.append("c crack")
            app.hint(" - ".join(parts) + " - esc")
            app.show()
            for k in app.keys(0.4):
                if k.name in ("esc", "del"):
                    return
                elif k.name == "s":
                    _save_flow(app, card)
                elif k.name == "e" and can_emulate:
                    _save_flow(app, card)
                    screen_emulate_run(app, rdr, card)
                elif k.name == "w" and can_clone:
                    _write_magic(app, rdr, card)
                elif k.name == "c" and holdout:
                    _door_crack(app, rdr)
                    fresh = rdr.read_tag()
                    if fresh:
                        card = fresh
    finally:
        app.esc_quits = True


def _draw_noclassic(app, card, uid_hex, y_top=40):
    """Summary block for a non-Classic card on the Scan result (UID + the family's
    headline facts). Line-based so it renders on the ~40x9 element GUI."""
    app.text(0, y_top, "UID " + uid_hex, size=13, color=cp0.WHITE, align="center", width=cp0.W)
    y = y_top + 20
    lines = []
    if card.get("subtype"):
        lines.append(card["subtype"])
    if card.get("blocks"):
        lines.append("%d pages/blocks read" % len(card["blocks"]))
    if card.get("pwd"):
        lines.append("pwd %s  pack %s" % (card["pwd"], card.get("pack", "?")))
    if card.get("applications"):
        lines.append("apps: " + " ".join(card["applications"][:3]))
    if card.get("free_mem"):
        lines.append("%d B free" % card["free_mem"])
    if card.get("dsfid") is not None or card.get("afi") is not None:
        lines.append("DSFID %s  AFI %s" % (card.get("dsfid", "?"), card.get("afi", "?")))
    for ln in lines[:4]:
        app.text(0, y, ln, size=11, color=cp0.MID, align="center", width=cp0.W)
        y += 15


def _write_magic(app, rdr, card):
    """Clone a recovered Classic dump onto a gen1a magic card (Proxmark). Confirms
    first, then reports the real outcome -- never claims success the HW didn't give."""
    app.esc_quits = False
    try:
        if not confirm(app, "write to a magic card?",
                       ["uid " + str(card.get("uid")), "overwrites the gen1a card on the reader",
                        "your own / authorized cards only."]):
            return
        app.clear(); app.title("clone")
        app.text(0, 70, "writing magic card...", size=14, color=cp0.WHITE,
                 align="center", width=cp0.W)
        app.show()
        ok, msg = rdr.clone(card)
        app.message(("wrote the clone to the magic card." if ok else "clone failed:\n\n" + str(msg)[:120]),
                    title="clone" + (" ok" if ok else ""))
    finally:
        app.esc_quits = True


# ---------------------------------------------------------------- read mode
def screen_read(app, rdr):
    """Wait for a tag, then hand off to the detail screen. Returns to home."""
    app.esc_quits = False
    t0 = time.time()
    pulse = 0
    card = None
    try:
        while app.running and card is None:
            for k in app.keys(0.1):
                if k.name in ("esc", "del"):
                    return
                if k.name == "r":
                    rdr.detect(force=True)     # manual rescan for a reader
                    t0 = time.time()
                if k.name in ("?", "help"):
                    help_overlay(app, "home", keys=[("r", "rescan for a reader")])
                    app.esc_quits = False
                    t0 = time.time()           # re-arm the settle before polling
            rdr.detect()                       # hotplug: notice a reader (un)plugged
            have_reader = rdr.backend not in ("none",)
            # let the 'tap a tag' prompt show briefly before the first poll
            if have_reader and time.time() - t0 > 0.8:
                card = rdr.read_tag()
                if card:
                    cp0.tone(1320, 70)         # success chirp on a read
            pulse = (pulse + 1) % 60
            app.clear()
            app.title("read", right=rdr.status)
            r = 16 + (pulse % 10)
            cx, cy = cp0.W // 2, 82
            app.draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=cp0.DIM)
            app.draw.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=cp0.WHITE)
            if have_reader:
                app.text(0, 118, "tap a tag on the reader", size=15, color=cp0.WHITE,
                         align="center", width=cp0.W)
                app.text(0, 138, str(rdr.status), size=11, color=cp0.DIM,
                         align="center", width=cp0.W)
                app.hint("? what's nfc · esc back")
            else:
                app.text(0, 116, "no reader detected", size=15, color=cp0.WHITE,
                         align="center", width=cp0.W)
                app.text(0, 136, "plug in a reader · r rescan", size=11,
                         color=cp0.DIM, align="center", width=cp0.W)
                app.hint("r rescan · ? help · esc back")
            app.show()
    finally:
        app.esc_quits = True
    if card:
        screen_detail(app, rdr, card)


def screen_detail(app, rdr, card, saved_name=None):
    """UID / type / size header + scrollable hex dump. s save, e emulate."""
    rows = dump_rows(card.get("blocks", []))
    top = 0
    row_h, y0 = 12, 78
    vis = max(1, (cp0.H - 18 - y0) // row_h)
    app.esc_quits = False
    try:
        while app.running:
            app.clear()
            app.title("tag read", right=card["type"][:16])
            app.text(8, 28, "uid", size=11, color=cp0.DIM)
            app.text(44, 26, card["uid"], size=15, bold=True)
            app.text(8, 46, "type", size=11, color=cp0.DIM)
            app.text(44, 45, card["type"], size=13)
            app.text(170, 45, "atqa %04X  sak %02X" % (card["atqa"], card["sak"]),
                     size=11, color=cp0.MID, align="right", width=cp0.W - 176)
            app.text(8, 61, "size", size=11, color=cp0.DIM)
            app.text(44, 60, card["size"], size=13)
            if card.get("sectors_total"):
                app.text(170, 60, "sectors %d/%d unlocked"
                         % (card.get("sectors_unlocked", 0), card["sectors_total"]),
                         size=11, color=cp0.MID, align="right", width=cp0.W - 176)
            app.line(8, 74, cp0.W - 8, 74, cp0.DIM)
            if rows:
                for i in range(vis):
                    j = top + i
                    if j >= len(rows):
                        break
                    lbl, hx, asc = rows[j]
                    yy = y0 + i * row_h
                    app.text(8, yy, lbl, size=11, color=cp0.MID)
                    app.text(30, yy, hx, size=11, color=cp0.WHITE)
                    app.text(236, yy, asc, size=11, color=cp0.DIM)
                if len(rows) > vis:                      # scroll bar
                    bh = max(6, (cp0.H - 18 - y0) * vis // len(rows))
                    by = y0 + (cp0.H - 18 - y0 - bh) * top // max(1, len(rows) - vis)
                    app.rect(cp0.W - 3, by, 2, bh, fill=cp0.DIM)
            else:
                sak = card.get("sak", 0)
                classic = sak in (0x08, 0x28, 0x88, 0x18, 0x38, 0x09)
                # A UID read is a successful scan, so lead with that or it looks
                # like a failure. Classic sector data is Crypto1-locked and the
                # cap/unit don't do key auth (the PN532Killer does).
                app.text(0, 88, "scan complete", size=15, bold=True, color=cp0.WHITE,
                         align="center", width=cp0.W)
                if classic and rdr.backend in ("st25r", "unit"):
                    app.text(0, 110, "UID captured above. Classic sector", size=11,
                             color=cp0.MID, align="center", width=cp0.W)
                    app.text(0, 124, "data is key-locked (not a failure).", size=11,
                             color=cp0.MID, align="center", width=cp0.W)
                    app.text(0, 140, "dump sectors with the PN532Killer", size=10,
                             color=cp0.DIM, align="center", width=cp0.W)
                else:
                    app.text(0, 114, "UID captured above; no data pages", size=11,
                             color=cp0.MID, align="center", width=cp0.W)
            app.hint("f/x scroll · s save · e emulate · v raw · ?")
            app.show()
            for k in app.keys(0.3):
                if k.name in ("down", "x"):
                    top = min(max(0, len(rows) - vis), top + 1)
                elif k.name in ("up", "f"):
                    top = max(0, top - 1)
                elif k.name in ("pagedown", "right", "space"):
                    top = min(max(0, len(rows) - vis), top + vis)
                elif k.name in ("pageup", "left"):
                    top = max(0, top - vis)
                elif k.name in ("?", "help"):
                    help_overlay(app, "detail", keys=DETAIL_KEYS)
                    app.esc_quits = False
                elif k.name == "v":
                    raw_view(app, card)
                    app.esc_quits = False
                elif k.name == "s":
                    _save_flow(app, card)
                elif k.name == "e":
                    if confirm(app, "emulate this card?",
                               ["uid " + card["uid"], card["type"],
                                "the reader will act as this card.",
                                "authorized cards only."]):
                        screen_emulate_run(app, rdr, card)
                    app.esc_quits = False
                elif k.name in ("esc", "del"):
                    return
    finally:
        app.esc_quits = True


def _save_flow(app, card):
    default = (card["type"].split()[0].lower() + "-" + card["uid"].replace(" ", "")[:8])
    name = app.input("save card as", default=default)
    app.esc_quits = False
    if name:
        save_card(card, name)
        _toast(app, "saved to data/")


# ---------------------------------------------------------------- emulate mode
def screen_emulate(app, rdr):
    """Pick a saved card to emulate. Confirms before acting."""
    cards = saved_cards()
    if not cards:
        app.esc_quits = False
        app.message("no saved cards yet.\n\nread a tag first, then press s to save "
                    "it. saved cards appear here to emulate.", title="emulate")
        app.esc_quits = True
        return
    sel = 0
    app.esc_quits = False
    try:
        while app.running:
            app.clear()
            app.title("emulate", right="%d saved" % len(cards))
            rows = [(nm[:20], c["uid"]) for nm, c in cards]
            app.list(rows, sel)
            app.hint("enter emulate · ? help · esc back")
            app.show()
            for k in app.keys(0.3):
                if k.name in ("down", "x"):
                    sel = min(len(cards) - 1, sel + 1)
                elif k.name in ("up", "f"):
                    sel = max(0, sel - 1)
                elif k.name in ("?", "help"):
                    help_overlay(app, "home", keys=[("up/down", "pick a card"),
                                                    ("enter", "emulate it")])
                    app.esc_quits = False
                elif k.name == "enter":
                    nm, c = cards[sel]
                    if confirm(app, "emulate %s?" % nm[:16],
                               ["uid " + c["uid"], c["type"],
                                "the reader will act as this card.",
                                "authorized cards only."]):
                        screen_emulate_run(app, rdr, c)
                    app.esc_quits = False
                elif k.name in ("esc", "del"):
                    return
    finally:
        app.esc_quits = True


def screen_emulate_run(app, rdr, card):
    ok = rdr.emulate(card)
    seen = False
    try:
        cp0.tone(1320, 70) if ok else cp0.tone(220, 120)
    except Exception:  # noqa: BLE001
        pass
    app.esc_quits = False
    try:
        while app.running:
            if ok and not seen and rdr.emulate_poll() == "selected":
                seen = True
                try:
                    cp0.tone(1760, 90)
                except Exception:  # noqa: BLE001
                    pass
            app.clear()
            app.title("emulate", right=rdr.status)
            if ok:
                app.text(0, 40, "reader read it" if seen else "emulating",
                         size=15, color=cp0.WHITE if seen else cp0.MID,
                         align="center", width=cp0.W)
                app.text(0, 66, card["uid"], size=22, bold=True,
                         align="center", width=cp0.W)
                app.text(0, 96, card["type"], size=13, color=cp0.MID,
                         align="center", width=cp0.W)
                app.text(0, 120, "hold against the reader", size=11, color=cp0.DIM,
                         align="center", width=cp0.W)
            else:
                app.text(0, 40, "can't emulate on this backend", size=13,
                         color=cp0.WHITE, align="center", width=cp0.W)
                app.text(0, 70, "the cap/unit do UID-level only;", size=11,
                         color=cp0.MID, align="center", width=cp0.W)
                app.text(0, 86, "a full clone needs a PN532Killer", size=11,
                         color=cp0.MID, align="center", width=cp0.W)
                app.text(0, 108, "backend: " + str(rdr.status), size=11,
                         color=cp0.DIM, align="center", width=cp0.W)
            app.hint("esc stop")
            app.show()
            for k in app.keys(0.3):
                if k.name in ("esc", "del", "enter"):
                    rdr.stop_emulate()
                    return
    finally:
        rdr.stop_emulate()


# ---------------------------------------------------------------- dump / clone
def screen_dump(app, rdr):
    """Dictionary-dump a MIFARE Classic on the PN532Killer, then offer to save +
    emulate it. The on-board cap/unit can't do this (no Crypto1 engine)."""
    if not rdr.can_dump():
        app.esc_quits = False
        app.message("dump needs the PN532Killer (USB).\n\n"
                    "the on-board NFC cap reads a card's UID but can't "
                    "authenticate MIFARE Classic sectors, which needs the "
                    "killer. plug it in, then press r to rescan.", title="dump")
        app.esc_quits = True
        return
    state = {"sec": 0, "total": 16, "unlocked": 0}
    is_pm = rdr.backend == "proxmark"
    reader_noun = "Proxmark" if is_pm else "killer"
    crack_label = "autopwn - may take minutes..." if is_pm else "cracking sectors..."

    def draw(status, hint):
        app.clear()
        app.title("dump", right=rdr.status)
        app.text(0, 32, status, size=14, color=cp0.WHITE, align="center", width=cp0.W)
        total = max(1, state["total"])
        w = cp0.W - 40
        app.rect(20, 74, w, 12, color=cp0.MID)
        fill = int(w * min(state["sec"], total) / total)
        if fill > 0:
            app.rect(20, 74, fill, 12, fill=cp0.WHITE)
        app.text(0, 96, "sector %d/%d  -  %d unlocked"
                 % (min(state["sec"], total), total, state["unlocked"]),
                 size=12, color=cp0.MID, align="center", width=cp0.W)
        app.hint(hint)
        app.show()

    def progress(sec, total, unlocked):
        state.update(sec=sec, total=total, unlocked=unlocked)
        draw(crack_label, "working...")

    app.esc_quits = False
    try:
        while app.running:
            draw("put the card on the %s" % reader_noun, "enter dump - esc back")
            go = False
            for k in app.keys(0.3):
                if k.name == "enter":
                    go = True
                elif k.name in ("esc", "del"):
                    return
            if not go:
                continue
            draw("selecting card...", "working...")
            # Run the (possibly long) dictionary/autopwn grind on a background thread
            # so esc aborts cleanly -- never a wedged grind holding the port.
            abort = {"stop": False}
            box = app.background(lambda: rdr.dump(progress=progress,
                                                  should_stop=lambda: abort["stop"], deep=True))
            while app.running and not box["done"]:
                draw(crack_label, "esc stop")
                for k in app.keys(0.2):
                    if k.name in ("esc", "del"):
                        abort["stop"] = True
            card = None if box.get("error") else box.get("result")
            try:
                cp0.tone(1320, 70) if card else cp0.tone(220, 140)
            except Exception:  # noqa: BLE001
                pass
            if not card:
                draw("no card found - try again", "enter retry - esc back")
                _settle(app, 0.9)
                continue
            _dump_result(app, rdr, card)
            return
    finally:
        app.esc_quits = True


def _dump_result(app, rdr, card):
    total = card.get("sectors_total", 0)
    unlocked = card.get("sectors_unlocked", 0)
    full = total > 0 and unlocked >= total
    app.esc_quits = False
    while app.running:
        app.clear()
        app.title("dump", right=("%d/%d" % (unlocked, total)) if total else rdr.status)
        if not total:
            app.text(0, 44, card["uid"], size=20, bold=True, align="center", width=cp0.W)
            app.text(0, 76, "not a Classic - UID only", size=12, color=cp0.MID,
                     align="center", width=cp0.W)
        elif full:
            app.text(0, 34, "full dump", size=17, bold=True, color=cp0.WHITE,
                     align="center", width=cp0.W)
            app.text(0, 62, "%d/%d sectors unlocked" % (unlocked, total), size=13,
                     color=cp0.MID, align="center", width=cp0.W)
            app.text(0, 88, "this clone can be emulated", size=11, color=cp0.DIM,
                     align="center", width=cp0.W)
        else:
            app.text(0, 28, "%d/%d sectors unlocked" % (unlocked, total), size=14,
                     color=cp0.WHITE, align="center", width=cp0.W)
            app.text(0, 54, "rest use non-default keys.", size=11, color=cp0.MID,
                     align="center", width=cp0.W)
            app.text(0, 70, "recover at YOUR reader:", size=11, color=cp0.MID,
                     align="center", width=cp0.W)
            app.text(0, 86, "cp0-tags sniff / emulate", size=11, color=cp0.MID,
                     align="center", width=cp0.W)
        is_pm = rdr.backend == "proxmark"
        can_emulate = full or is_pm            # killer needs a full dump; PM sims from emu mem
        can_clone = is_pm and total and unlocked > 0
        parts = ["s save"]
        if can_emulate:
            parts.append("e emulate")
        if can_clone:
            parts.append("w write-magic")
        app.hint(" - ".join(parts) + " - esc back")
        app.show()
        for k in app.keys(0.3):
            if k.name == "s":
                _save_flow(app, card)
                app.esc_quits = False
            elif k.name == "e" and can_emulate:
                if confirm(app, "emulate this dump?",
                           ["uid " + card["uid"], "%d/%d sectors" % (unlocked, total),
                            "the reader acts as this card.", "authorized cards only."]):
                    screen_emulate_run(app, rdr, card)
                app.esc_quits = False
            elif k.name == "w" and can_clone:
                _write_magic(app, rdr, card)
                app.esc_quits = False
            elif k.name in ("esc", "del"):
                return


def _settle(app, secs):
    end = time.time() + secs
    while app.running and time.time() < end:
        app.keys(0.1)


# ---------------------------------------------------------------- sniff mode
_SPIN = "|/-\\"


def _door_crack(app, rdr):
    """In-app door crack: pick Sniff (fob at the reader -> mfkey64) or Emulate (killer
    at the reader -> mfkey32), run reader.<kind>_capture + crack_hw on a BACKGROUND
    thread (UI stays live, esc aborts), merge recovered keys into data/<uid>-crack.json,
    then jump to the map. PN532Killer only -- Proxmark cracks via Dump (autopwn)."""
    import crack_hw
    app.esc_quits = False
    try:
        if rdr.backend == "proxmark":
            app.message("This is a Proxmark. Use Dump -> autopwn to crack.", title="crack")
            return
        if rdr.backend != "serial" or not getattr(rdr, "is_killer", False):
            app.message("Door crack needs a PN532Killer on USB (/dev/ttyACM0).", title="crack")
            return
        app.clear(); app.title("crack")
        app.text(0, 70, "reading fob...", size=15, color=cp0.WHITE, align="center", width=cp0.W)
        app.show()
        card = None
        for _ in range(6):
            card = rdr.read_tag()
            if card:
                break
            time.sleep(0.2)
        if not card:
            app.message("No fob on the killer. Place it, then try again.", title="crack")
            return
        uid = card.get("uid")
        uid_hex = (uid if isinstance(uid, str) else " ".join("%02X" % b for b in uid)).replace(" ", "")
        total = _classic_total(card.get("type", "")) or 16
        methods = [("emulate", "Tap THIS at reader", "device acts as the fob · best"),
                   ("sniff", "Tap your FOB at reader", "listen to a real unlock")]
        sel = 0
        while app.running:
            app.clear(); app.title("crack", right=uid_hex)
            app.text(0, 26, "recover holdout keys at the card's real reader",
                     size=11, color=cp0.DIM, align="center", width=cp0.W)
            app.list([(nm, d) for _, nm, d in methods], sel, y=52, row_h=26)
            app.hint("enter start · esc back")
            app.show()
            go = None
            for k in app.keys(0.4):
                if k.name in ("down", "x", "j"):
                    sel = (sel + 1) % len(methods)
                elif k.name in ("up", "f", "k"):
                    sel = (sel - 1) % len(methods)
                elif k.name in ("esc", "del"):
                    return
                elif k.name == "enter":
                    go = methods[sel][0]
            if not go:
                continue

            state = {"stage": "arming...", "bytes": 0}

            def work(kind=go):
                def poll(rem, n):
                    state["stage"] = "tap now - %ds left" % rem
                    state["bytes"] = n
                if kind == "sniff":
                    raw = rdr.sniff_capture(seconds=12, poll=poll)
                    found = crack_hw.crack_sniff(raw, uid_hex)
                else:
                    raw = rdr.emulate_capture(dict(card), seconds=12, poll=poll)
                    found = crack_hw.crack_emulate(raw, uid_hex)
                dump = crack_hw.save_merged(DATA_DIR, uid_hex, total, found)
                return {"found": found, "bytes": len(raw), "known": dump["sectors_known"]}

            # One guided screen: the TAP prompt + live byte count + the sector map,
            # which fills in as keys are recovered (no separate map navigation).
            box = app.background(work)
            sp = 0
            while app.running:
                done = box["done"]
                app.clear(); app.title("crack", right=uid_hex)
                if not done:
                    app.text(0, 18, "Tap at the reader", size=15, bold=True,
                             color=cp0.WHITE, align="center", width=cp0.W)
                    app.text(0, 37, "%s %s - %dB" % (_SPIN[sp % 4], state.get("stage", ""),
                             state.get("bytes", 0)), size=11, color=cp0.MID,
                             align="center", width=cp0.W)
                else:
                    err = box.get("error"); res = box.get("result") or {}
                    if err:
                        app.text(0, 20, "error: " + str(err)[:30], size=12,
                                 color=cp0.WHITE, align="center", width=cp0.W)
                    else:
                        nf = len(res.get("found", {}))
                        app.text(0, 18, "done - %d new key%s" % (nf, "" if nf == 1 else "s"),
                                 size=15, bold=True, color=cp0.WHITE, align="center", width=cp0.W)
                        if res.get("bytes", 0) == 0:
                            app.text(0, 37, "0 bytes - reader didn't auth, re-tap",
                                     size=10, color=cp0.DIM, align="center", width=cp0.W)
                _draw_sector_map(app, card, uid_hex, y_top=56)
                app.hint("esc abort" if not done else "enter re-tap - esc back")
                app.show(); sp += 1
                act = None
                for k in app.keys(0.25):
                    if k.name in ("esc", "del"):
                        act = "back"
                    elif done and k.name == "enter":
                        act = "again"
                if act == "back":
                    return
                if act == "again":
                    break
    finally:
        app.esc_quits = True


def screen_sniff(app, rdr):
    """Menu entry: the in-app door crack (sniff/emulate -> mfkey)."""
    _door_crack(app, rdr)


# ---------------------------------------------------------------- lf mode
def screen_lf(app, rdr):
    tag = rdr.lf_read()
    app.esc_quits = False
    try:
        while app.running:
            app.clear()
            app.title("lf 125k", right=rdr.status)
            if tag:
                app.text(0, 44, "id read", size=13, color=cp0.MID,
                         align="center", width=cp0.W)
                app.text(0, 66, tag["id"], size=22, bold=True,
                         align="center", width=cp0.W)
                app.text(0, 98, tag["fmt"], size=13, color=cp0.MID,
                         align="center", width=cp0.W)
            else:
                can = rdr.lf_capable()
                app.text(0, 60, "no lf tag" if can else "can't read 125 kHz", size=15,
                         color=cp0.MID, align="center", width=cp0.W)
                if can:
                    l1, l2 = "hold the tag flat on the proxmark's", "lf antenna, then r"
                elif rdr.backend in ("st25r", "unit"):
                    l1, l2 = "the ST25R3916 is 13.56 MHz only", "(no 125 kHz on ST25R3916)"
                else:
                    l1, l2 = "lf on this reader isn't supported yet", "a proxmark reads 125 kHz tags"
                app.text(0, 84, l1, size=11, color=cp0.DIM, align="center", width=cp0.W)
                app.text(0, 100, l2, size=11, color=cp0.DIM, align="center", width=cp0.W)
            app.hint("r reread · esc back")
            app.show()
            for k in app.keys(0.3):
                if k.name == "r":
                    tag = rdr.lf_read()
                elif k.name in ("esc", "del"):
                    return
    finally:
        app.esc_quits = True


# ---------------------------------------------------------------- shared ui
def confirm(app, question, lines):
    """A yes/no gate for state-changing actions. Returns True on enter."""
    app.esc_quits = False
    try:
        while app.running:
            app.clear()
            app.title("confirm")
            app.text(0, 34, question, size=15, bold=True, align="center", width=cp0.W)
            y = 62
            for ln in lines:
                app.text(0, y, ln, size=12, color=cp0.MID, align="center", width=cp0.W)
                y += 18
            app.hint("enter yes · esc no")
            app.show()
            for k in app.keys(0.3):
                if k.name == "enter":
                    return True
                if k.name in ("esc", "del"):
                    return False
    finally:
        app.esc_quits = True
    return False


def _toast(app, msg):
    app.clear()
    app.title("tags")
    app.text(0, 80, msg, size=15, align="center", width=cp0.W)
    app.show()
    end = time.time() + 0.8
    while app.running and time.time() < end:
        app.keys(0.1)


# ---------------------------------------------------------------- home
def _classic_total(card_type):
    """Sector count for the grid, from the detected type. 0 = no sector grid."""
    t = (card_type or "").lower()
    if "4k" in t:
        return 40                      # 32 x 4-block + 8 x 16-block
    if "classic" in t or "1k" in t:
        return 16
    return 0


def _block_addr(b):
    """A read's block may be a dict {addr,data} (CLI/JSON) or an (addr, data)
    tuple (reader.read_tag raw). Return the block address either way."""
    if isinstance(b, dict):
        return b.get("addr", 0)
    try:
        return b[0]
    except Exception:  # noqa: BLE001
        return 0


def _blk_to_sector(addr):
    """MIFARE Classic block address -> sector (1K/4K layout)."""
    return addr // 4 if addr < 128 else 32 + (addr - 128) // 16


def _merged_known_sectors(uid_hex):
    """Sectors with a recovered key from data/<uid>-crack.json (sniff/emulate),
    plus their source. {} if no crack file yet."""
    try:
        with open(os.path.join(DATA_DIR, "%s-crack.json" % uid_hex)) as f:
            d = json.load(f)
    except Exception:  # noqa: BLE001
        return {}
    return {s["sector"]: s for s in d.get("sectors", []) if s.get("known")}


def _draw_sector_map(app, card, uid_hex, y_top=44):
    """Draw the progress bar + sector grid for `card` from y_top down, shared by the
    map screen and the live crack screen. Known = the read's dict-dump blocks UNION
    recovered keys in data/<uid>-crack.json (re-read each call, so it fills live).
    Returns (known_count, total); (0,0) if the type has no sector grid."""
    total = _classic_total(card.get("type", ""))
    if total == 0:
        return 0, 0
    known = {_blk_to_sector(_block_addr(b)) for b in card.get("blocks", [])}
    known |= set(_merged_known_sectors(uid_hex).keys())
    known = {s for s in known if 0 <= s < total}
    nk = len(known)
    bw = cp0.W - 28
    app.rect(14, y_top, bw, 8, color=cp0.DIM)
    if nk:
        app.rect(14, y_top, int(bw * nk / total), 8, fill=cp0.WHITE)
    app.text(0, y_top + 10, "%d/%d sectors cracked" % (nk, total), size=11,
             color=cp0.MID, align="center", width=cp0.W)
    cols = 8
    rows = (total + cols - 1) // cols
    gx, gy = 16, y_top + 26
    cellw = (cp0.W - 32) // cols
    cellh = min(18, max(9, (cp0.H - gy - 18) // rows))
    side = max(7, min(cellw, cellh) - 3)
    for s in range(total):
        rr, cc = divmod(s, cols)
        x = gx + cc * cellw
        y = gy + rr * cellh
        if s in known:
            app.rect(x, y, side, side, fill=cp0.WHITE)
        else:
            app.rect(x, y, side, side, color=cp0.DIM)
    return nk, total


def screen_map(app, rdr):
    """Live key map: tap a tag, show each sector cracked (filled) vs locked (outline),
    a progress bar and the card type + reader mode. Layout adapts to the type (Classic
    1K=16, 4K=40, Ultralight/NTAG=pages, else type-only). Refreshes from the read's
    own dictionary dump AND data/<uid>-crack.json, so sniff/emulate recoveries show up
    on 'r'. View only -- never marks a sector cracked without a real key."""
    app.esc_quits = False
    card = None

    def _read():
        app.clear(); app.title("map")
        app.text(0, 70, "reading...", size=15, color=cp0.WHITE, align="center", width=cp0.W)
        app.show()
        for _ in range(6):
            c = rdr.read_tag()
            if c:
                return c
            time.sleep(0.2)
        return None

    try:
        while app.running:
            app.clear()
            app.title("map", right=rdr.status)
            if card is None:
                app.text(0, 60, "tap a tag to map it", size=15, color=cp0.WHITE,
                         align="center", width=cp0.W)
                app.hint("enter read · esc back")
                app.show()
                for k in app.keys(0.4):
                    if k.name in ("esc", "del"):
                        return
                    if k.name == "enter":
                        card = _read()
                continue

            ctype = card.get("type", "?")
            uid = card.get("uid")
            uid_hex = (uid if isinstance(uid, str)
                       else " ".join("%02X" % b for b in uid)).replace(" ", "")
            total = _classic_total(ctype)
            app.text(0, 26, ctype, size=13, color=cp0.WHITE, align="center", width=cp0.W)

            if total == 0:
                t = ctype.lower()
                if "ultralight" in t or "ntag" in t:
                    npages = len(card.get("pages", []) or card.get("blocks", []))
                    app.text(0, 66, "%d pages read" % npages, size=15, color=cp0.MID,
                             align="center", width=cp0.W)
                    app.text(0, 92, "page tags have no sector keys", size=11,
                             color=cp0.DIM, align="center", width=cp0.W)
                else:
                    app.text(0, 66, "no key-crack path here", size=14, color=cp0.MID,
                             align="center", width=cp0.W)
                    app.text(0, 92, "UID " + uid_hex, size=11, color=cp0.DIM,
                             align="center", width=cp0.W)
                app.hint("r re-read · esc back")
                app.show()
            else:
                nk, _total = _draw_sector_map(app, card, uid_hex, y_top=44)
                mode = rdr.get_work_mode() or "reader"
                app.text(0, cp0.H - 40, "mode:%s  filled=cracked  box=locked" % mode,
                         size=10, color=cp0.DIM, align="center", width=cp0.W)
                if nk < total:
                    app.text(0, cp0.H - 28, "holdouts: use Sniff (crack at reader)",
                             size=10, color=cp0.DIM, align="center", width=cp0.W)
                app.hint("r re-read · esc back")
                app.show()

            for k in app.keys(0.5):
                if k.name in ("esc", "del"):
                    return
                if k.name == "r":
                    c = _read()
                    if c:
                        card = c
                elif k.name in ("?", "help"):
                    help_overlay(app, "home", keys=[("r", "read the tag again")])
    finally:
        app.esc_quits = True


def main():
    app = cp0.App("tags", fps=15)
    rdr = nfc.Reader()
    sel = 0
    try:
        while app.running:
            rdr.detect()                    # hotplug: pick up a reader plugged in now
            app.clear()
            app.title("tags", right=rdr.status)
            rows = [(nm, desc) for nm, desc in MODES]
            app.list(rows, sel, y=32, row_h=24)
            app.hint("enter open · r rescan · ? help · esc quit")
            app.show()
            for k in app.keys(0.4):
                if k.name in ("down", "x", "j"):
                    sel = (sel + 1) % len(MODES)
                elif k.name in ("up", "f", "k"):
                    sel = (sel - 1) % len(MODES)
                elif k.name in ("?", "help"):
                    help_overlay(app, "home", keys=HOME_KEYS)
                elif k.name == "r":
                    rdr.detect(force=True)      # manual rescan for a reader
                elif k.name == "enter":
                    mode = MODES[sel][0]
                    if mode == "scan":
                        screen_scan(app, rdr)
                    elif mode == "read":
                        screen_read(app, rdr)
                    elif mode == "map":
                        screen_map(app, rdr)
                    elif mode == "dump":
                        screen_dump(app, rdr)
                    elif mode == "emulate":
                        screen_emulate(app, rdr)
                    elif mode == "sniff":
                        screen_sniff(app, rdr)
                    elif mode == "lf 125k":
                        screen_lf(app, rdr)
    finally:
        rdr.close()


if __name__ == "__main__":
    main()
