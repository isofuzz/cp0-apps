#!/usr/bin/env python3
"""Headless JSON CLI for the screen app (cp0 CLI convention).

  cp0-visuals state                     HDMI connected? + modes, patterns, palettes
  cp0-visuals shot [pat] [pal] [out]    render one frame to a PNG (preview w/o a monitor)
  cp0-visuals sheet [out]               render every pattern to one contact-sheet PNG
  cp0-visuals selftest                  render all patterns offscreen, verify they draw
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("SDL_VIDEODRIVER", "offscreen")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame

import cp0hdmi
import patterns
import photos

TMP = os.path.expanduser("~/tmp/screen")


def _render(name, palette, size=(640, 360), t=1.3, level=0.6, tilt=(0.1, -0.1)):
    surf = pygame.Surface(size)
    ctx = patterns.Ctx(size[0], size[1], t, level, tilt, patterns.PALETTES[palette])
    patterns.by_name(name)(surf, ctx)
    return surf


def _nonblank(surf):
    """True if the frame actually painted something (not a flat fill). Uses
    pixel variance so sparse patterns (thin lines, dots) still count."""
    try:
        import numpy as np
        arr = pygame.surfarray.array3d(surf).astype("float32")
        return float(arr.std()) > 2.0
    except Exception:  # noqa: BLE001
        raw = pygame.image.tostring(surf, "RGB")
        return len(set(raw[i:i + 3] for i in range(0, len(raw), 3))) > 8


def cmd_state():
    return {"ok": True, "connected": cp0hdmi.connected(), "modes": cp0hdmi.modes(),
            "patterns": patterns.PATTERN_NAMES, "palettes": patterns.PALETTE_ORDER,
            "render_size": list(cp0hdmi.Canvas.DEFAULT)}


def cmd_shot(args):
    pat = args[0] if len(args) > 0 else patterns.PATTERN_NAMES[0]
    pal = args[1] if len(args) > 1 else patterns.PALETTE_ORDER[0]
    out = args[2] if len(args) > 2 else os.path.join(TMP, "shot-%s-%s.png" % (pat, pal))
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    surf = _render(pat, pal, size=(1280, 720))
    pygame.image.save(surf, out)
    return {"ok": True, "pattern": pat, "palette": pal, "path": out}


def cmd_sheet(args):
    out = args[0] if args else os.path.join(TMP, "patterns-sheet.png")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    cell = (320, 180)
    cols = 2
    rows = (len(patterns.PATTERN_NAMES) + cols - 1) // cols
    sheet = pygame.Surface((cell[0] * cols, cell[1] * rows))
    sheet.fill((0, 0, 0))
    if not pygame.font.get_init():
        pygame.font.init()
    font = pygame.font.SysFont(None, 22)
    for i, name in enumerate(patterns.PATTERN_NAMES):
        pal = patterns.PALETTE_ORDER[i % len(patterns.PALETTE_ORDER)]
        surf = pygame.transform.smoothscale(_render(name, pal), cell)
        x, y = (i % cols) * cell[0], (i // cols) * cell[1]
        sheet.blit(surf, (x, y))
        sheet.blit(font.render("%s / %s" % (name, pal), True, (255, 255, 255)), (x + 6, y + 6))
    pygame.image.save(sheet, out)
    return {"ok": True, "path": out, "patterns": patterns.PATTERN_NAMES}


def cmd_photo(args):
    out = args[0] if args else os.path.join(TMP, "photo.png")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    pygame.display.init()
    show = photos.Slideshow()
    surf = pygame.Surface((1280, 720))
    n = show.draw(surf, 3.0)      # 3s in, mid pan
    pygame.image.save(surf, out)
    return {"ok": True, "path": out, "photos": show.count,
            "showing": (show.files[show.i] if show.available() else None), "index": n}


def cmd_selftest():
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})

    ck("pygame offscreen init", pygame.get_init() or (pygame.init() or True))
    ck("patterns registered", len(patterns.PATTERN_NAMES) >= 3)
    ck("palettes registered", len(patterns.PALETTE_ORDER) >= 3)
    for name in patterns.PATTERN_NAMES:
        surf = _render(name, patterns.PALETTE_ORDER[0])
        ck("pattern draws: %s" % name, _nonblank(surf))
    # palette actually changes the image
    a = pygame.image.tostring(_render("bars", "neon"), "RGB")
    b = pygame.image.tostring(_render("bars", "matrix"), "RGB")
    ck("palette changes output", a != b)
    # ramp stays in range
    cols = [patterns.ramp(patterns.PALETTES["fire"], i / 20.0) for i in range(21)]
    ck("ramp in 0..255", all(0 <= v <= 255 for c in cols for v in c))
    # presenter: no-op/safe when no monitor
    cv = cp0hdmi.Canvas(size=(320, 180))
    ck("canvas size honoured", cv.surface.get_size() == (320, 180))
    ck("present no-ops without a monitor", cv.present() is False)
    p = cv.save(os.path.join(TMP, "selftest.png"))
    ck("save writes a png", os.path.getsize(p) > 0)
    ck("clamp8 clamps", patterns and cp0hdmi.clamp8(300) == 255 and cp0hdmi.clamp8(-5) == 0)
    # slideshow draws without a monitor (empty or not), no crash
    pygame.display.init()
    show = photos.Slideshow()
    psurf = pygame.Surface((320, 180))
    try:
        show.draw(psurf, 1.0)
        ck("slideshow draws", True)
    except Exception:  # noqa: BLE001
        ck("slideshow draws", False)
    passed = sum(c["ok"] for c in checks)
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks), "checks": checks}


def main(argv):
    cmd = argv[0] if argv else "state"
    rest = argv[1:]
    try:
        if cmd == "state":
            out = cmd_state()
        elif cmd == "shot":
            out = cmd_shot(rest)
        elif cmd == "sheet":
            out = cmd_sheet(rest)
        elif cmd == "photo":
            out = cmd_photo(rest)
        elif cmd == "selftest":
            out = cmd_selftest()
        else:
            out = {"ok": False, "error": "unknown command: %s" % cmd}
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    print(json.dumps(out))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
