# Building a cp0 app for a new peripheral

Read `SKILL.md` first: it has the `cp0-app` workflow (new/test/install) and the full
`import cp0` API (App, draw calls, menu/list/input/message, fetch, secrets). This file
adds what you need to stand up an app for a NEW piece of hardware without getting stuck.

The shape that always works:

```
~/apps/<name>/
  main.py       thin UI: a cp0.App loop that draws with cp0 + cp0widgets
  backend.py    all hardware I/O behind ONE small class, with a FAKE fallback
  run           (made by `cp0-app new`)
  cp0app        (made by `cp0-app new`)
```

**The golden rule for previewing without the device:** every real hardware path is gated
on `cp0.HEADLESS`. When it's set (the `cp0-preview` tool, and on-device `cp0-app test`),
there is no i2c/spi/serial/lirc/dongle, so the backend serves faithful FAKE data instead
and every screen renders. Copy that pattern from the example apps; it's why they all
preview off-device.

```python
import cp0
FAKE = cp0.HEADLESS          # True under cp0-preview and `cp0-app test`
```

---

## Visual components: `import cp0widgets`

Pre-built, house-style (pure black & white) widgets live in `cp0widgets` (same
site-packages as `cp0`, so `import cp0widgets` just works; `cp0-preview` finds it too).
Use these instead of hand-rolling charts. Each takes the `cp0.App` first.

| widget | call | from |
|---|---|---|
| big read-out | `cp0widgets.big_number(app, x, y, "24.6", unit="C", label="temp")` | sensors |
| horizontal bar/gauge | `cp0widgets.meter(app, x, y, w, frac, label=, value=)` | sensors |
| mini line chart | `cp0widgets.sparkline(app, pts, x, y, w, h)` | sensors |
| compass dial + needle | `cp0widgets.compass(app, cx, cy, r, bearing)` | sensors |
| polar/radar scope | `cp0widgets.radar(app, points, sweep=, sel=)` | wifi |
| detected-badges row | `cp0widgets.chips(app, [("ENV", True), ("GPS", False)])` | sensors |
| scrolling log/messages | `cp0widgets.log_view(app, entries, scroll)` | beam/mesh |
| centred text | `cp0widgets.ctext(app, cx, cy, s)` | (shared) |

For plain pickers/pages don't reinvent anything; `cp0` already has blocking
`app.menu()`, `app.input()`, `app.message()` and the non-blocking `app.list()`.

Render the whole set to see them: `CP0_HEADLESS=1 python3 -c "import cp0widgets; cp0widgets._demo()"`.

---

## Skeleton 1: a sensor app (I2C / Grove)

A `backend.py` that enables the Grove mux, probes an I2C address, and reads it; fake data
when headless. Mirrors `apps/sensors/`.

```python
# backend.py
import cp0
FAKE = cp0.HEADLESS
ADDR = 0x5c                                   # <-- your sensor's I2C address

def _grove_on():
    # Never write grove_fun yourself: it can put a Unit on the keyboard's bus.
    # cp0caps powers the Unit, checks it, connects it, and says which bus.
    import cp0caps
    cp0caps.grove_live()
    return cp0caps.grove_bus()

class Sensor:
    def __init__(self):
        self.present = False
        self._bus = None
        if FAKE:
            self.present = True
            return
        busnum = _grove_on()
        try:
            from smbus2 import SMBus
            self._bus = SMBus(busnum)
            self._bus.read_byte(ADDR)         # probe: raises if nothing there
            self.present = True
        except Exception:                     # noqa: BLE001  (OSError = absent)
            self._bus = None

    def read(self):
        """Return a number (or None). Fake data keeps the preview faithful."""
        if FAKE:
            return 24.6
        if not self._bus:
            return None
        try:
            hi = self._bus.read_byte_data(ADDR, 0x00)
            lo = self._bus.read_byte_data(ADDR, 0x01)
            return ((hi << 8) | lo) / 10.0
        except OSError:
            return None

    def close(self):
        if self._bus:
            self._bus.close()
```

```python
# main.py
import time, cp0, cp0widgets as w
from backend import Sensor

def main():
    app = cp0.App("mysensor", fps=10)
    s = Sensor()
    hist, last = [], 0.0
    try:
        while app.running:
            app.keys(0.1)                     # Esc quits for you
            if time.time() - last >= 0.7:     # redraw on change, not every frame
                v = s.read()
                if v is not None:
                    hist.append(v); del hist[:-48]
                last = time.time()
                app.clear()
                app.title("mysensor", right="ok" if s.present else "not found")
                w.chips(app, [("UNIT", s.present)])
                if hist:
                    w.big_number(app, 10, 44, "%.1f" % hist[-1], unit="C", label="reading")
                    w.sparkline(app, hist, 150, 50, 150, 40)
                else:
                    app.text(0, 80, "plug the unit into Grove", size=13,
                             color=cp0.MID, align="center", width=cp0.W)
                app.hint("esc quit")
                app.show()
    finally:
        s.close()

if __name__ == "__main__":
    main()
```

Build it: `cp0-app new mysensor --folder sensors --label "My Sensor"`, drop the two files
in, `cp0-app test mysensor`, then `cp0-app install mysensor`.

---

## Skeleton 2: a radio app (SPI or USB-serial device)

Radios live behind a `Radio` class with `open / close / poll / send` and a `FakeRadio` for
headless previews. Copy the real driver structure from `apps/beam/radio.py` (SX1262/CC1101
over SPI) or `apps/nfc/reader.py` (PN532 over serial). Skeleton for a **USB-serial** device:

```python
# backend.py
import cp0, os
FAKE = cp0.HEADLESS
PORT = os.environ.get("CP0_PORT", "/dev/ttyACM0")   # ADV / PN532Killer / etc.
BAUD = 115200

class Radio:
    def __init__(self):
        self.ok = False
        self.error = None
        self._ser = None

    def open(self):
        if FAKE:
            self.ok = True
            return
        try:
            import serial
            self._ser = serial.Serial(PORT, BAUD, timeout=0.2)
            self.ok = True
        except Exception as e:                       # noqa: BLE001
            self.error = "%s: %s" % (type(e).__name__, e)

    def poll(self):
        """Return a list of newly received lines/frames."""
        if FAKE:
            return []
        if not self._ser:
            return []
        try:
            line = self._ser.readline().decode("utf-8", "replace").strip()
            return [line] if line else []
        except OSError:
            return []

    def send(self, text):
        if FAKE or not self._ser:
            return FAKE
        try:
            self._ser.write((text + "\n").encode()); return True
        except OSError:
            return False

    def close(self):
        if self._ser:
            self._ser.close(); self._ser = None
```

The UI is the same loop as skeleton 1; show received items with `cp0widgets.log_view(app,
entries, scroll)` and a compose line (see `apps/sdk/python/chatui.py` for a full chat loop
you can lift). Always surface `radio.error` on screen with `app.message(...)` instead of
crashing, and always `radio.close()` in a `finally:`.

For an **SPI** cap (CC1101 / SX1262), don't start from scratch; the register/pin bring-up
is finicky. Copy `apps/beam/radio.py` or `apps/subghz/radio.py`, which already do the
spidev + gpiod + antenna-switch dance (see the recipe below), and change only the register
profile.

---

## Skeleton 3: a simple info / tool app

No hardware, only `cp0`. A menu that fetches something from a server or computes, then
shows a page. Keep network off the UI thread with `app.background`. The server address
comes from a setting, so no one's host is baked into the app (see "Settings" below).

```python
import cp0
def main():
    app = cp0.App("tool")
    url = cp0.setting("TOOL_URL")
    if not url:
        app.message("set TOOL_URL in\n~/.config/cp0/settings", title="tool")
        return
    while app.running:
        choice = app.menu(["status", "about"], title="tool")   # None on Esc -> quits
        if choice is None:
            break
        if choice == 0:
            app.busy("fetching...")
            job = app.background(lambda: cp0.fetch_json(url + "/api", token="tool"))
            while app.running and not job["done"]:
                app.keys(0.1)
            if job.get("error"):
                app.message("offline:\n" + job["error"], title="status")
            else:
                app.message(str(job["result"]), title="status")
        else:
            app.message("what this does.", title="about")
if __name__ == "__main__":
    main()
```

---

## Settings and secrets

Keep anything specific to one person out of the code.

- **Settings** are non-secret per-person values, mainly server URLs. Read them with
  `cp0.setting("NAME")` (env `CP0_NAME` first, then `NAME=value` in `~/.config/cp0/settings`).
  Use an app-prefixed UPPER_SNAKE name (`TODO_URL`, `MUSIC_URL`). Never hardcode a host. When a
  setting is unset, show `set NAME in ~/.config/cp0/settings` and return instead of crashing;
  a CLI exits 2 with that message on stderr.
- **Secrets** are tokens. Read them with `cp0.secret("NAME")`, or let `cp0.fetch(url,
  token="NAME")` attach `Authorization: Bearer <value>`. The user stores one with
  `cp0-secret set NAME` on the device. Never print, log or hardcode a secret.
- `cp0.fetch` checks TLS against the system CA store, so a private CA installed there works.

---

## Peripheral integration recipes (device gotchas)

**I2C (smbus2) + the Grove port.** Grove's two signal pins are switched by GPIO4 between
UART and **i2c-1, the keyboard's bus**. Never write `grove_fun` yourself: a Unit that isn't
powered right drags that bus down and the keyboard dies. `cp0caps.grove_live()` powers the
Unit, checks it, connects it, and `cp0caps.grove_bus()` says which bus it's on (its own
i2c-20 when loaded, else 1). `cp0caps.grove_safe()` before a Unit goes in or out. Probe
with a bare read:
```python
import cp0caps
from smbus2 import SMBus
cp0caps.grove_live()
bus = SMBus(cp0caps.grove_bus())
try: bus.read_byte(0x23); present = True      # BH1750 DLight
except OSError: present = False
# a shared address: name it before writing anything (see the table below)
import groveunits; key = groveunits.identify(bus, 0x76, {0x76})   # "bmp280", "co", ...
```
Shared bus, never write to the on-board chips: 0x10 codec, 0x32 RTC, 0x34 keyboard,
0x4F IO-expander, 0x55 fuel gauge, 0x68 IMU, 0x43 LoRa-cap expander. ENV Pro is 0x77,
DLight 0x23. BH1750: write `0x10`, wait 180 ms, read 2 bytes, lux = raw/1.2. BME688: the
`bme680` pip lib at `I2C_ADDR_SECONDARY` gives temp/humidity/pressure (pass
`i2c_device=bus`). A UART user (Grove GPS, Unit IR) takes `cp0caps.grove_claim(name, "uart")`.

**Grove / Qwiic / STEMMA sensors: identify before you write.** A bare read only proves
*something* answers. Many addresses are shared, so name the part by its ID registers
first (`groveunits.identify(bus, addr, found)`) and only then send it configuration.
Writing the MiCS-4514 wake byte to 0x76 on an ENV IV pokes its BMP280 and shows a fake
CO value; that bug is why this rule exists. Known parts, drivers and the ID table all
live in `sdk/python/groveunits.py` (`UNITS`, `IDENTIFY`, `COMBOS`); add a sensor there,
not in your app, and read it with `groveunits.read_once(bus, key, addr)`.
`python3 groveunits.py selftest` runs every identification branch against a fake bus.

| addr | could be | told apart by (datasheet values, not all checked on hardware) |
|---|---|---|
| 0x76 / 0x77 | BMP280, BME280, BME688 (ENV Pro), MiCS-4514 (0x76), DoF10's SPA06 (0x76) | reg 0xD0: 0x58 BMP280, 0x60 BME280, 0x61 BME68x; else SPA06 reg 0x0D with 0x69 present; else MiCS |
| 0x44 / 0x45 | SHT30 (ENV II/III), SHT40 (ENV IV), EXT.IO2 (0x45) | EXT.IO2 echoes 0x45 at reg 0xFF; SHT4x serial cmd 0x89 with valid CRCs; else SHT3x status 0xF32D |
| 0x70 | QMP6988 (ENV III), PaHub (PCA9548A) | QMP6988 reg 0xD1 = 0x5C; else a channel mask written and read back, then restored |
| 0x29 | VL53L0X (ToF), TCS3472 (Color), VL53L1X (ToF4M) | 0xC0 = 0xEE; command 0x92 = 0x44/0x4D; 16-bit reg 0x010F = 0xEA |
| 0x5A | STHS34PF80 (TMOS PIR), MLX90614 (NCIR), NCIR2 | WHO_AM_I 0x0F = 0xD3; SMBus word 0x07 is a plausible temperature; else NCIR2 |
| 0x57 | MAX30100 (Heart), RCWL-9620 (ultrasonic) | part ID 0xFF = 0x11 (0x15 MAX30102); else RCWL-9620 |
| 0x62 | SCD40 (CO2 Unit), SCD41 (CO2L) | get_sensor_variant 0x202F, bits 15:12 (only answers while idle) |
| 0x40 / 0x41 | INA226, INA219, 8Encoder (0x41) | INA226 0xFE = 0x5449 and 0xFF = 0x2260; 8Encoder echoes 0x41 at 0xFF; INA219 config 0x399F at power-on |
| 0x51 / 0x53 | RTC Unit (0x51), ADXL345 (0x53), AMeter/VMeter EEPROM | with an ADS1115 at 0x48/0x49 they are meter calibration EEPROMs: never write them |
| 0x69 | DoF10 (BMI270), AMG8833 | BMI270 CHIP_ID reg 0x00 = 0x24; else AMG8833 thermistor reads -20..80 C |
| 0x43 | LoRa-1262 cap expander (i2c-1), 8Angle | PI4IOE5V6408 reg 0x01 bits 7:5 = 0b101; 8Angle echoes 0x43 at 0xFF |
| 0x10 | VEML7700 | the audio codec owns 0x10 on i2c-1: separate Grove bus only |

The on-board chips (0x10 codec, 0x32 RTC, 0x34 keyboard, 0x4F power expander, 0x55
gauge, 0x68 IMU, 0x43 when the LoRa cap is fitted) are never part of a Grove scan
(`cp0caps.skip_addrs(bus)`).

**Grove VCC is 5 V.** The Grove port's power pin is the switched 5 V rail; only the
signal lines are 3.3 V logic. A passive Grove-to-Qwiic cable puts 5 V straight onto the
Qwiic 3V3 pin, which damages SparkFun Qwiic boards (most have no regulator and are
3.3 V only). Adafruit STEMMA QT boards carry a regulator and level shifting and take
5 V. For a SparkFun board use a cable or adapter that regulates to 3.3 V, or check that
board's schematic first.

**SPI (spidev) + gpiod control lines + antenna switch.** Caps use `/dev/spidev0.1` (CE1).
Never touch `spidev0.0`, which is the LCD. Enable the cap with `ext_5v_out=1`, drive its
3.3V-enable (G26) high, and keep SPI clock ≤ 10 MHz (LCD shares the bus). Control/IRQ/reset
lines use **gpiod v2**:
```python
import spidev, gpiod
from gpiod.line import Direction, Value
spi = spidev.SpiDev(); spi.open(0, 1); spi.mode = 0; spi.max_speed_hz = 2_000_000
with gpiod.request_lines("/dev/gpiochip0", consumer="mycap",
        config={26: gpiod.LineSettings(direction=Direction.OUTPUT)}) as lines:
    lines.set_value(26, Value.ACTIVE)         # power/enable the cap
    spi.xfer2([0x00])
```
**PI4IO antenna switch (LoRa-1262):** the cap has a PI4IOE5V6408 expander at I2C **0x43**;
set its P0 high (regs 0x01 OUT, 0x03 CFG) to enable the RF antenna switch. **Never
transmit without the antenna fitted.** Copy the exact sequence from `apps/beam/radio.py`.

**USB-serial (pyserial).** The Cardputer ADV and the PN532Killer enumerate on
`/dev/ttyACM0` (sometimes `/dev/ttyUSB0`) at 115200 8N1. `serial.Serial(port, 115200,
timeout=0.2)`. Make the port an env var (`CP0_PORT`) so the fake path and real path share
code. `apps/nfc/reader.py` is a full PN532-over-serial example (frame build/parse).
Don't hardcode `/dev/ttyACM0`: `serialdev.find("gps" | "meshtastic" | "meshcore-capable" |
"geiger-gmc" | "uhf" | "dev-board")` reads sysfs and `/dev/serial/by-id` (never opens a port)
and returns `{dev, baud, name, ...}` or None; `strict=True` skips bare CP210x/CH340 bridges
that only *may* be your device. New USB ids go in its `USB_IDS` table (the flasher reads it
too). A GPS goes through `gps.Gps()`, which already does gpsd → USB puck → cap UART.

**IR (ir-ctl / lirc).** TX is `/dev/lirc0` (G12), RX is `/dev/lirc1` (G13). Record a button:
`ir-ctl -r -d /dev/lirc1 > btn.ir`; replay: `ir-ctl -s btn.ir -d /dev/lirc0`. Send a known
NEC code: `ir-ctl -d /dev/lirc0 -S nec:0x20df10ef`. Shell out with `subprocess`; gate it on
`cp0.HEADLESS`. The stronger M5 Unit IR needs a boot overlay (sudo and a reboot) and takes
over the Grove UART. See `apps/ir/`.

**RTL-SDR (`import rtlsdr`).** The dongle is an RTL-SDR Blog V4L (USB, receive only),
driven by CLI tools: `rtl_power` (sweep to CSV), `rtl_fm` (audio), `rtl_sdr` (raw IQ),
`rtl_433` (ISM sensors), `rtl_adsb` (planes). Go through the shared `rtlsdr` module, do not
shell out by yourself:

```python
import rtlsdr
st = rtlsdr.status()                 # never opens the dongle
if not st["usable"]: show(st["hint"])    # "no dongle" / "busy: sdr is using it"
who = rtlsdr.claim("myapp")          # None = yours; else the app that has it
p = rtlsdr.spawn(["rtl_433", "-F", "json"], stdout=subprocess.PIPE)   # tracked, killed at exit
radio = rtlsdr.Player(); radio.set_freq(89.5); radio.play()           # fm/am/airband/noaa/ham
rtlsdr.kill_all(); rtlsdr.release()  # on mode change and exit
```

**One client at a time, strictly:** opening the dongle while another process has it once
wedged it on USB until it was replugged, so `claim()` first and never spawn while
`status()["busy"]`. `rtlsdr.classify_error(stderr)` words tool failures the same everywhere
(`busy` / `absent` / `permission` / `driver`). "PLL not locked" means the wrong librtlsdr is
loaded (cardputer repo `system/sdr/install-driver.sh`). Audio must go through
`rtlsdr.Player` / `rtlsdr.relay`: a bare `rtl_fm | pw-cat` chops on underruns. The tools
are CPU-heavy on the A53: modest bins/integration, parse in a background thread. See
`apps/sdr/`.

---

## House constraints (what the device forces)

- **Pure black & white.** Black bg, white marks, one grey for rules/hints, at most one
  accent. Use `cp0widgets` + `cp0` colours (`cp0.DIM`, `cp0.MID`, `cp0.ACCENT`); no gradients.
- **Text ≥ 11 px** (15 default, 13 for dense lists). **~6 list rows** fit the 320x170 screen.
- **350 MB RAM + slow 4×A53.** Redraw only when keys or data change (track a `need_draw`
  flag; `app.keys()` already blocks up to a frame). No busy 20 fps loop unless animating.
- **`/tmp` is a 32 MB tmpfs.** Stage large files under `~` or `~/apps/<name>/data/`.
- **Keys that exist:** letters, digits, Enter, Space, Tab, Esc, Del, and the arrows. Bare
  `f`/`x`/`z`/`c` arrive as up/down/left/right, as does Fn with them. Don't bind other actions
  to those four; an app whose letters are typed sets `letter_arrows=False` (see SKILL.md). No punctuation on the base layer, so
  don't require it. Put real keys on the `app.hint(...)` line.
- **Leave hardware as you found it:** release gpiod lines / buses (`with` blocks), close
  serial/spi, turn off any 5V/mux you switched on, kill every subprocess. No background
  process may outlive the app. Never restart `gh0st.service`.
- **Test before done:** `cp0-app test <name> <keys>` must show the screens you expect and
  exit 0 on Esc; `tools/cp0-preview apps/<name>` for the visual. Errors show a
  message on screen, never a blank/crash.
- **Only hardware and networks you own** for the radio/NFC/SDR/Wi-Fi tools; ask before anything that transmits.

## Working examples to copy from

`apps/sensors` (I2C/Grove + every readout widget) · `apps/recon` (radar + ranked list) ·
the chat apps (`lora-chat`/`subghz-chat`/`ir-chat`/`meshtastic`/`meshcore`) are thin
shells over the shared SDK `chatradio` + `chatui` + `directchat`/`meshchat` runners
(`chatui.run` also gives every chat a Tab-menu "keep awake" toggle via `awake.KeepAwake`
/ the `org.freedesktop.ScreenSaver` inhibit, and a "log chat" toggle that persists the
conversation to `~/.local/share/cp0/chatlog/<app>.jsonl` and reloads it on open; both
need the app unsandboxed) ·
`apps/subghz` (CC1101 raw OOK capture/replay) ·
`apps/nfc` (PN532Killer over serial) · `apps/ir` (lirc learn/replay) · `apps/sdr` (rtl_*).
All of them keep hardware I/O in a backend with a FAKE fallback and a thin cp0 UI.
