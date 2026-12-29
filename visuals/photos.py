"""photos: a gentle Ken-Burns slideshow for the screen app.

Pulls images from ~/Pictures (which already syncs to Immich) and shows them on
the HDMI canvas with a slow pan/zoom. Efficient: each photo is scaled once when
it comes up, then panned by blitting a moving crop -- no per-frame rescale, so
it stays light on the CM0 even at 1080p.
"""
import glob
import math
import os

import pygame

PICTURES = os.path.expanduser(os.environ.get("CP0_PICTURES", "~/Pictures"))
EXTS = (".jpg", ".jpeg", ".png", ".bmp", ".gif")
HOLD = 7.0          # seconds a photo stays up before auto-advancing
OVERSCAN = 1.14     # scale past "cover" so there's room to pan


class Slideshow:
    def __init__(self, folder=PICTURES):
        self.folder = folder
        self.files = self._scan()
        self.i = 0
        self._t0 = 0.0
        self._scaled = None
        self._scaled_for = None     # (path, canvas_size) the cached scale is valid for

    def _scan(self):
        out = []
        for root, _dirs, names in os.walk(self.folder):
            for n in names:
                if os.path.splitext(n)[1].lower() in EXTS:
                    out.append(os.path.join(root, n))
        return sorted(out)

    def available(self):
        return bool(self.files)

    @property
    def count(self):
        return len(self.files)

    def rescan(self):
        cur = self.files[self.i] if self.files else None
        self.files = self._scan()
        if cur in self.files:
            self.i = self.files.index(cur)
        else:
            self.i = min(self.i, max(0, len(self.files) - 1))
        self._scaled = None

    def advance(self, step, now):
        if not self.files:
            return
        self.i = (self.i + step) % len(self.files)
        self._t0 = now
        self._scaled = None

    def _prepare(self, canvas_size, now):
        """Load + scale the current photo once (cover + overscan)."""
        path = self.files[self.i]
        if self._scaled_for == (path, canvas_size) and self._scaled is not None:
            return
        cw, ch = canvas_size
        try:
            img = pygame.image.load(path)
            img = img.convert() if pygame.display.get_init() else img
        except Exception:  # noqa: BLE001  (skip an unreadable file)
            self.files.pop(self.i)
            if self.files:
                self.i %= len(self.files)
            self._scaled = None
            return
        iw, ih = img.get_size()
        base = max(cw / iw, ch / ih) * OVERSCAN
        self._scaled = pygame.transform.smoothscale(img, (max(1, int(iw * base)), max(1, int(ih * base))))
        self._scaled_for = (path, canvas_size)
        if not self._t0:
            self._t0 = now

    def draw(self, surface, now):
        """Paint the current photo with a slow pan/zoom. Returns the 1-based
        index shown (0 when there are no photos)."""
        cw, ch = surface.get_size()
        if not self.files:
            surface.fill((8, 8, 12))
            if pygame.font.get_init() or (pygame.font.init() or True):
                f = pygame.font.SysFont(None, max(20, ch // 14))
                msg = f.render("no photos in ~/Pictures", True, (150, 150, 160))
                surface.blit(msg, msg.get_rect(center=(cw // 2, ch // 2)))
            return 0
        if not self._t0:
            self._t0 = now
        if now - self._t0 >= HOLD:
            self.advance(1, now)
        self._prepare((cw, ch), now)
        if self._scaled is None:
            surface.fill((0, 0, 0))
            return self.i + 1
        surface.fill((0, 0, 0))
        sw, sh = self._scaled.get_size()
        prog = max(0.0, min(1.0, (now - self._t0) / HOLD))
        # pan: drift horizontally, a touch of vertical ease
        dx = (sw - cw) * (0.5 + 0.4 * math.sin((prog - 0.5) * math.pi))
        dy = (sh - ch) * (0.5 + 0.1 * math.sin(prog * math.pi))
        surface.blit(self._scaled, (-int(max(0, dx)), -int(max(0, dy))))
        return self.i + 1
