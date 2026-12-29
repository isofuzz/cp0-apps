---
name: cardputer
description: This device's hardware and its common add-ons (M5 Units on Grove, Caps, Cardputer ADV, PN532Killer): GPIO, Grove port, the EXT header and Caps (CC1101, NFC, LoRa, GPS), I2C/SPI/UART, IMU, magnetometer, battery, RTC, IR, audio, camera, LEDs, backlight. Use for any physical computing, sensor, wiring or hardware question, or code that touches pins and buses.
---

# CardputerZero hardware

M5Stack CardputerZero (C154), hw id 0x06. It's a Raspberry Pi CM0: BCM2837, 4x A53, 512 MB with about 350 MB usable, 2.4 GHz Wi-Fi, Debian 13 arm64.
- Full pin and bus reference: `hardware.md`. Read it before touching pins.
- Add-ons (Grove Units, Caps, Cardputer ADV, PN532Killer, USB drives) and how each connects: `gear.md`. If the `site` skill is installed, it says which of these the user owns.
- Operating the device: the Gh0st OS home screen (`.desktop` files and config), the apps, reaching each peripheral, Meshtastic and the SPI bus it holds, servers and secrets, and the syncs. See `os.md`. Read it to use the device, not only to wire it. To build or change an app, use the `cp0-app` skill.
- To RUN an app's headless JSON CLI (scans, status, sensors, radios): the `tools` skill (`cp0-tool APP CMD`). How such a CLI is written: `tools.md`.
- All four files are next to this one. Facts in them were checked on a device unless marked (docs) or (unverified).

## Fast facts
- **Logic level:** GPIO is 3.3 V and not 5 V tolerant. The Grove port and the EXT header pin 6 output 5 V (switchable).
- **Permissions:** the login user is in gpio, i2c, spi, dialout, video and input, so no sudo is needed. Tools: `gpioinfo`/`gpioget`/`gpioset`/`gpiomon` (libgpiod v2), `pinctrl`, `i2cdetect -y 1`, python3 `gpiod`, `smbus2`, `spidev`, `serial`, `ir-ctl`, `rpicam-still`, `v4l2-ctl`.
- **GPIO:** `/dev/gpiochip0`, lines = BCM numbers. Free for you: G2/G3 (I2C1), G14/G15 (UART), G9/G10/G11 (SPI0), G22, G23, G26. Don't drive the system pins listed in the reference (LCD, audio, IR, keyboard).
- **Power switches** (write `1`/`0` to `/sys/class/leds/<name>/brightness`):
  - `grove_5v_out`: Grove 5 V, under 500 mA.
  - `ext_5v_out`: EXT/Cap 5 V.
  - `grove_fun`: Grove mux, 0 = UART on G14/G15, 1 = I2C1 on G2/G3. Never write `grove_fun` yourself: with it at 1 the Grove pins sit on i2c-1, the keyboard's bus, and an unpowered or bad Unit there freezes the keyboard. Use `cp0-tool devices grove live|safe` (or `python3 -m cp0caps grove live`); it powers the Unit, checks it, and only then connects it.
  - `ext_usb_gpio_fun`: EXT pins 1/3, 0 = GPIO G26/G23, 1 = USB.
  - Turn power you switched on back off when your app exits, unless the user wants it left on.
- **Buses:**
  - `/dev/i2c-1` is shared with on-board chips: keyboard 0x34, IMU 0x68, RTC 0x32, codec 0x10, fuel gauge 0x55, IO expander 0x4F. Never write to those addresses.
  - `/dev/spidev0.1` is SPI0 CE1, for Caps and your own SPI parts. SPI0 CE0 is the LCD: never use spidev0.0.
  - `/dev/ttyS0` is the UART on G14/G15, with no console on it. Grove (in UART mode), EXT and the GPS Cap share it.
- **What's plugged in / is X connected / read my sensor:** run `cp0-tool devices` first (one call, ~1 s: USB with port and /dev node, Grove Units, caps, built-ins; `summary` is the answer, each item's `use` is the command that drives it). Don't probe buses by hand for this. Grove hot-plug: `cp0-tool devices grove safe|live`. Before driving gear (or when a `use` action fails), `cp0-tool devices doctor` runs each attached thing's action dry and says what blocks it and how to unblock.
- **Just a reading** ("which way am I facing", tilt, temperature, light): run `cp0-tool sensors read` (2 s, calibrated bearing + cardinal, pitch/roll; `tools` skill) instead of raw sysfs math.
- **Sensors:**
  - IMU: IIO `/sys/bus/iio/devices/iio:device1` (bmi270): `in_accel_{x,y,z}_raw` × `in_accel_scale` = m/s², `in_anglvel_*`, `in_steps_input`.
  - Magnetometer: `iio:device2` (bmm150): `in_magn_*_raw`.
  - ADC/temperature: `iio:device0` (m5ioe1).
  - Battery: `/sys/class/power_supply/bq27220-0/` (`capacity`, `status`, `voltage_now`, `current_now`).
  - RTC: `/dev/rtc0` (rx8130).
- **IR:** transmit is `/dev/lirc0` (G12), receive is `/dev/lirc1` (G13).
  - Send: `ir-ctl -d /dev/lirc0 -S nec:0x...`.
  - Receive: `ir-ctl -d /dev/lirc1 -r`.
- **Audio:** ALSA card 0 `ES8389Audio` (speaker, 3.5 mm TRRS, mic); use PipeWire (`pw-play`, `pw-record`). Headphone detect is G17.
- **Camera:** IMX219 on CSI, `rpicam-still -o x.jpg --width 640 --height 480 -n`; via V4L2 it's `/dev/video0`.
- **Backlight:** `/sys/class/backlight/backlight/brightness` (5-100). The red activity LED is `/sys/class/leds/ACT`.
- **Caps** plug into the EXT header (power off first, no hot-swapping):
  - CC1101 sub-GHz + NFC, and LoRa SX1262 + GPS. Their pins and drivers are in the reference.
  - Official apps already exist (radio/ folder). Don't transmit on the LoRa Cap without the antenna fitted.
- **Sounds:** everything lives in `~/sounds/` (WAV, any bit depth). `field/` is where the Rec app records, `mote/` holds mote takes and imports, `tick/` holds tick mic takes, and `kits/<name>/0..7.wav` holds tick kits. mote and tick browse it with Shift+Tab. Sound apps you make should read and write here too.

## Rules
- Read before you write. Check a line's current owner with `gpioinfo` and never take a line that has a consumer.
- Release lines and buses when you're done (the `with` blocks in python gpiod do this). Apps must leave hardware as they found it.
- Ask the user before anything that transmits on radio bands (sub-GHz, LoRa) or drives external hardware they haven't described.
- For an app around hardware, combine this skill with `cp0-app`. Test the hardware parts on their own first, with a small script.
