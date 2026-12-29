"""cp0hdmi: put pixels on the Cardputer's HDMI output.

The Zero drives HDMI through DRM/KMS on the vc4 GPU (/dev/dri/card0), a
*separate* display from the little SPI LCD (card1) that Gh0st owns. So an app
can keep the LCD as its control surface and use the TV/monitor as a second,
big canvas at the same time -- they don't fight over one framebuffer.

This is the shared, UI-free layer. You draw onto a `Canvas` (a pygame Surface,
so any pygame drawing works) and call `present()`:

    import cp0hdmi
    c = cp0hdmi.Canvas(1280, 720)
    c.surface.fill((10, 10, 30))
    c.present()            # -> the TV, if one is plugged (KMSDRM)

With no monitor plugged (or CP0_HDMI_FAKE=1 / headless), `present()` is a no-op
and you render offscreen; `save(path)` writes a PNG so the frame can still be
previewed. `connected()` tells you whether a monitor is actually there.

Reusable by any app: a VJ loop, a slideshow, a clock, camera-to-TV, a dashboard.
Nothing here writes to the SD card.
"""
import os
import glob

# The HDMI connector in sysfs (vc4). A second one (Writeback) is not a monitor.
_CONNECTOR_GLOB = "/sys/class/drm/card0-HDMI-A-*/status"


def _fake():
    return os.environ.get("CP0_HDMI_FAKE") == "1" or os.environ.get("CP0_HEADLESS") == "1"


def connected():
    """True when a monitor is plugged into HDMI (a connector reads 'connected')."""
    if _fake():
        return os.environ.get("CP0_HDMI_FAKE_CONNECTED") == "1"
    for p in glob.glob(_CONNECTOR_GLOB):
        try:
            with open(p) as f:
                if f.read().strip() == "connected":
                    return True
        except OSError:
            pass
    return False


def modes():
    """Mode strings the plugged monitor reports (e.g. '1920x1080'), best first."""
    out = []
    for p in glob.glob("/sys/class/drm/card0-HDMI-A-*/modes"):
        try:
            with open(p) as f:
                out += [ln.strip() for ln in f if ln.strip()]
        except OSError:
            pass
    return out


def _vc4_card_index():
    """Index of the HDMI (vc4) DRM card, so KMSDRM never grabs the SPI LCD
    (card1), which Gh0st owns -- touching it could lock the screen. HDMI is the
    card whose driver is vc4 and that exposes an HDMI connector."""
    for i in range(8):
        base = "/sys/class/drm/card%d" % i
        if not os.path.exists(base):
            continue
        if glob.glob("/sys/class/drm/card%d-HDMI-A-*" % i):
            return i
    return 0


def _import_pygame(video_driver):
    # Pick the SDL video driver before pygame initialises video. 'offscreen'
    # renders to memory with no display (headless / no monitor); 'KMSDRM' drives
    # the real HDMI output. Audio/other subsystems are never touched here.
    os.environ.setdefault("SDL_VIDEODRIVER", video_driver)
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    if video_driver == "KMSDRM":
        # Pin the HDMI card explicitly; both the minor-number order and this hint
        # keep SDL off the LCD. CP0_HDMI_CARD overrides if the mapping ever shifts.
        idx = os.environ.get("CP0_HDMI_CARD") or str(_vc4_card_index())
        os.environ.setdefault("SDL_KMSDRM_DEVICE_INDEX", idx)
    import pygame
    return pygame


class Canvas:
    """A drawable surface sized to the output. `surface` is a pygame.Surface;
    draw on it with any pygame call, then `present()` (to HDMI) or `save()` (PNG).

    size=None picks the monitor's native mode when one is plugged, else a default.
    The live display is opened lazily on the first present(), so creating a Canvas
    is cheap and safe with no monitor attached."""

    DEFAULT = (1280, 720)   # render resolution; present() scales it to the panel

    def __init__(self, width=None, height=None, size=None):
        import pygame  # noqa: F401  (ensure it imports; real handle set lazily)
        if size is not None:
            width, height = size
        if not width or not height:
            width, height = self.DEFAULT
        self.width, self.height = int(width), int(height)
        self.last_error = ""
        self._pygame = None
        self._screen = None          # live KMSDRM display, when presenting
        self._live = False
        self.surface = self._new_surface()

    # -- internals ---------------------------------------------------------
    def _native_size(self):
        for m in modes():
            if "x" in m:
                try:
                    w, h = m.split("+")[0].split("x")
                    return int(w), int(h)
                except ValueError:
                    continue
        return None

    def _ensure_pygame(self, driver):
        if self._pygame is None:
            self._pygame = _import_pygame(driver)
            if not self._pygame.get_init():
                self._pygame.display.init()
        return self._pygame

    def _new_surface(self):
        pg = self._ensure_pygame("offscreen")
        return pg.Surface((self.width, self.height))

    # -- output ------------------------------------------------------------
    def present(self):
        """Blit the canvas to the HDMI display. No-op (returns False) when no
        monitor is plugged or we're in fake/headless mode -- render and save()
        instead. Returns True when a frame actually went to the screen."""
        if _fake() or not connected():
            return False
        try:
            if not self._live:
                pg = self._pygame = _import_pygame("KMSDRM")
                if not pg.display.get_init():
                    pg.display.init()
                # 0,0 lets SDL/KMSDRM choose the monitor's current mode.
                self._screen = pg.display.set_mode((0, 0))
                self._live = True
            # Render res stays fixed (self.surface); scale-blit to the monitor's
            # real size so the loop's cost doesn't grow with a 1080p/4K panel.
            scr = self._screen.get_size()
            if self.surface.get_size() == scr:
                self._screen.blit(self.surface, (0, 0))
            else:
                self._screen.blit(self._pygame.transform.scale(self.surface, scr), (0, 0))
            self._pygame.display.flip()
            return True
        except Exception as e:  # noqa: BLE001  (missing monitor / permission -> degrade)
            self._live = False
            self.last_error = str(e)[:120]
            return False

    def save(self, path):
        """Write the current frame to a PNG (for preview without a monitor)."""
        pg = self._ensure_pygame("offscreen")
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        pg.image.save(self.surface, path)
        return path

    def close(self):
        if self._pygame and self._live:
            try:
                self._pygame.display.quit()
            except Exception:  # noqa: BLE001
                pass
        self._live = False


def clamp8(v):
    """Clamp a number to a valid 0-255 colour channel (handy for generated colours)."""
    return 0 if v < 0 else 255 if v > 255 else int(v)


def rgb(r, g, b):
    return (clamp8(r), clamp8(g), clamp8(b))
