"""awake.py: hold the screen on while an app wants it (keep-awake).

gh0st blanks the display after its idle `dark_time` (~120s), and the foreground
app stops getting input until a key wakes it, which is awkward mid-conversation
and can miss incoming traffic. gh0st owns `org.freedesktop.ScreenSaver` on the
user bus (it exports Inhibit/UnInhibit), the standard freedesktop contract an
app uses to say "don't go dark right now".

A screensaver inhibit is tied to the DBus connection, so this keeps one
`dbus.SessionBus()` alive for the app's lifetime. The inhibit holds until
UnInhibit, or until the process exits (which releases it automatically, so
closing the app always lets the screen sleep again).

Everything degrades to a no-op that never raises: when headless (a preview or
`cp0-app test`), with no python-dbus, or with no reachable bus, `on` stays
False. The app reaches the bus only on the device, where the bindings exist.
"""
import cp0


class KeepAwake:
    _NAME = "org.freedesktop.ScreenSaver"
    _PATH = "/org/freedesktop/ScreenSaver"

    def __init__(self, app_name="cp0-chat", reason="active conversation"):
        self._app, self._why = app_name, reason
        self._bus = None
        self._iface = None
        self._cookie = None

    @property
    def on(self):
        return self._cookie is not None

    def _connect(self):
        if self._iface is not None or cp0.HEADLESS:
            return self._iface
        try:
            import dbus
            self._bus = dbus.SessionBus()              # held: inhibit lives with it
            obj = self._bus.get_object(self._NAME, self._PATH)
            self._iface = dbus.Interface(obj, self._NAME)
        except Exception:  # noqa: BLE001  (no bus/bindings -> stay a no-op)
            self._iface = None
        return self._iface

    def enable(self):
        """Request keep-awake. Returns True if the inhibit is actually held."""
        if self._cookie is not None:
            return True
        iface = self._connect()
        if iface is None:
            return False
        try:
            self._cookie = int(iface.Inhibit(self._app, self._why))
        except Exception:  # noqa: BLE001
            self._cookie = None
        return self._cookie is not None

    def disable(self):
        """Release the inhibit; the screen may sleep again. Safe if never held."""
        if self._cookie is None:
            return
        try:
            self._iface.UnInhibit(self._cookie)
        except Exception:  # noqa: BLE001
            pass
        self._cookie = None

    def set(self, want):
        """Apply a desired on/off; returns the state actually reached."""
        if want:
            self.enable()
        else:
            self.disable()
        return self.on

    def close(self):
        self.disable()
