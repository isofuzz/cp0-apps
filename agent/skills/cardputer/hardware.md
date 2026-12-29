# CardputerZero hardware reference

Facts from a device, the M5Stack docs (https://docs.m5stack.com/en/CardputerZero; the zh_CN page has the EXT and M5IOE1 tables; schematic V0.6.1: https://m5stack-doc.oss-cn-shenzhen.aliyuncs.com/1243/C154-CardputerZERO_SCH_V0.6.1_20260702.pdf, page 7 = HAT.PORT/EXT) and the official CardputerZero GitHub apps (FactoryTest is the best example of every peripheral; also Cap-CC1101-*, Cap-LoRa-1262*, IR-*, Compass, Recorder, Camera). Marks: **(docs)** = from docs/code, not tested here; **(unverified)** = unclear.

## SoC GPIO (`/dev/gpiochip0`, BCM numbering)
| GPIO | Use | Free? |
|---|---|---|
| G2 / G3 | I2C1 SDA / SCL (`/dev/i2c-1`), EXT pins 8/10, Grove when grove_fun=1 | bus only |
| G4 | Grove mux select (owned by `grove_fun` LED) | no |
| G5 | LCD TE | no |
| G6 | power switch detect (irq) | no |
| G7 | SPI0 CE1 → `/dev/spidev0.1`, EXT pin 13 | bus only |
| G8 | SPI0 CE0 = LCD | no |
| G9 / G10 / G11 | SPI0 MISO / MOSI / SCLK (shared with LCD), EXT 11/9/7 | bus only |
| G12 | IR transmit (`/dev/lirc0`) | no |
| G13 | IR receive (`/dev/lirc1`) | no |
| G14 / G15 | UART TXD / RXD (`/dev/ttyS0`), EXT 12/14, Grove yellow/white when grove_fun=0 | yes |
| G16 | M5IOE1 reset **(docs)** | no |
| G17 | headphone detect | no |
| G18-G21 | I2S audio | no |
| G22 | EXT pin 5; optional SPI CS2 (`dtoverlay=spi0-spidev2-gpio22-overlay` in config.txt + reboot → `/dev/spidev0.2`) | yes |
| G23 | EXT pin 3 (when ext_usb_gpio_fun=0) | yes |
| G24 | speaker amp enable | no |
| G25 | LCD DC | no |
| G26 | EXT pin 1 (when ext_usb_gpio_fun=0) | yes |
| G27 | keyboard interrupt **(docs)** | no |

## M5IOE1 IO expander (I2C 0x4F, `/dev/gpiochip2` on this image)
Use these through the LED-class files, not the raw lines.
- Line 0 `ext_usb_gpio_fun`, line 3 `grove_5v_out`, line 12 `ext_5v_out`. Line 9 is probably the backlight.
- Also on the expander: LCD reset, keyboard/hub reset, mic CTIA/OMTP switch, keyboard LEDs **(docs; exact lines unverified)**.
- It's also an ADC: `iio:device0`, channels in_voltage0..5 and in_temp4. in_voltage0 = board revision **(docs)**.

## Grove port (HY2.0-4P)
The mux only changes through `cp0-tool devices grove live|safe|uart` (never `grove_fun` by hand: 1 puts the Grove pins on the keyboard's bus).

| wire | grove_fun=0 (default) | grove_fun=1 |
|---|---|---|
| black | GND | GND |
| red | 5 V via `grove_5v_out` (<500 mA) | same |
| yellow | G14 UART TX | G2 I2C1 SDA |
| white | G15 UART RX | G3 I2C1 SCL |
- I2C devices on Grove join the on-board `/dev/i2c-1`. Avoid the addresses 0x10, 0x32, 0x34, 0x43 (LoRa Cap), 0x4F, 0x55 and 0x68.
- Signals are 3.3 V.
- Python: `smbus2.SMBus(1)` for I2C, `serial.Serial("/dev/ttyS0", 115200)` for UART.

## EXT header (2.54 mm, 14 pins, top edge; the Cap connector)
| pin | signal | pin | signal |
|---|---|---|---|
| 1 | G26 / USB D+ (ext_usb_gpio_fun) | 2 | 5 V in |
| 3 | G23 / USB D- | 4 | GND |
| 5 | G22 | 6 | 5 V out (`ext_5v_out`) |
| 7 | SPI0 SCLK G11 | 8 | I2C1 SDA G2 |
| 9 | SPI0 MOSI G10 | 10 | I2C1 SCL G3 |
| 11 | SPI0 MISO G9 | 12 | UART TX G14 |
| 13 | SPI0 CE1 G7 | 14 | UART RX G15 |
- Pins 12/14 checked against the schematic (JP3 pin 9 = HAT_UART_TXD, pin 8 = HAT_UART_RXD; JP3 numbers 1-7 down one side and 14-8 down the other, so JP3 9/8 = EXT 12/14). Earlier copies of this file had them swapped.
- SPI, I2C and UART reach the header through level translators (TXB0104 / AW39112) powered by EXT_3V3, an LDO fed from `ext_5v_out`. With `ext_5v_out=0` those pins are dead. G22 is wired straight through (33 Ω only); G26/G23 go through a USB/GPIO switch **(docs, from the schematic)**.
- There's no 3.3 V pin listed. Power sensors from 5 V through a regulator, or use the Grove 5 V **(docs)**.
- Keep SPI clocks ≤ 10 MHz: the LCD shares the bus, so don't hold it for long transfers.

## Caps
- **Power:** off before plugging in. Enable with `ext_5v_out=1`.
- **Cap CC1101** (sub-GHz 315/433/868/915 + ST25R3916 NFC) **(docs)**:
  - G26 = Cap 3.3 V enable; drive it high.
  - CC1101: `/dev/spidev0.1`, mode 0, ~500 kHz. GDO0 = G15, RF switch SW0 = G14. Band select SW0/SW1: 0/1 = 315, 1/0 = 433, 1/1 = 868/915 (SW1 location unverified).
  - NFC: `/dev/spidev0.2` (needs the G22 overlay), mode 1, IRQ = G23 rising, ext_usb_gpio_fun=0.
- **Cap LoRa-1262** (SX1262 868-923 MHz, GPS, PI4IOE5V6408 expander at I2C 0x43) **(docs)**:
  - SX1262: `/dev/spidev0.1`, RST = G26, DIO1/IRQ = G23, BUSY = G22. TCXO 3.0 V. Set expander P0 high to enable the antenna switch (registers 0x01 OUT, 0x03 CFG). Never transmit without the antenna.
  - GPS: `/dev/ttyS0` 115200 8N1, NMEA.
- The official apps (radio/ folder: subg chat, nfc, lora, gps) and their sources on github.com/CardputerZero are the reference drivers.

## On-board devices
| device | where | notes |
|---|---|---|
| keyboard TCA8418 | I2C 0x34, evdev | see the cp0-app skill for keys |
| IMU BMI270 | I2C 0x68, `iio:device1` | accel scale 0.002394 m/s²/LSB (z ≈ 4008 flat = 9.6 m/s²), gyro, step counter |
| magnetometer BMM150 | IMU aux bus, `iio:device2` | compass app uses it |
| RTC RX8130 | I2C 0x32, `/dev/rtc0` | `hwclock -r` (needs sudo to set) |
| fuel gauge BQ27220 | I2C 0x55, `/sys/class/power_supply/bq27220-0` | 1750 mAh Li-ion |
| codec ES8389 | I2C 0x10, ALSA card 0 | speaker amp AW8737A 1 W, 3.5 mm TRRS, MEMS mic |
| LCD ST7789 | SPI0 CE0, `/dev/fb_lcd` | 320x170 RGB565 |
| camera IMX219 | CSI, `/dev/video0`, `rpicam-*` | 8 MP |
| IR | `/dev/lirc0` tx, `/dev/lirc1` rx | 38 kHz, NEC etc. via `ir-ctl` |
| USB | GL852G hub: 1x USB-A, left USB-C, SR9900A Ethernet; right USB-C = charging, and the device port when USB-SW is on Slave | USB MIDI shows up as `/dev/snd/midiC*D0` |
| HDMI-ish A/V out | card 1 vc4hdmi | 1080p30 **(docs)** |

## Python snippets
```python
import gpiod                                   # libgpiod v2
from gpiod.line import Direction, Value
with gpiod.request_lines("/dev/gpiochip0", consumer="myapp",
        config={22: gpiod.LineSettings(direction=Direction.OUTPUT)}) as req:
    req.set_value(22, Value.ACTIVE)

def iio(dev, ch): return float(open(f"/sys/bus/iio/devices/iio:device{dev}/{ch}").read())
ax = iio(1, "in_accel_x_raw") * iio(1, "in_accel_scale")       # m/s^2

def power(name, on): open(f"/sys/class/leds/{name}/brightness", "w").write("1" if on else "0")
power("grove_5v_out", True)

from smbus2 import SMBus
with SMBus(1) as bus: print(bus.read_byte_data(0x5c, 0x0f))    # a Grove I2C sensor
```

## USB-SW switch (left side)
Host/Slave. **Host** (normal) = the hub, the USB-A, the left USB-C and Ethernet all work. **Slave** = the hub is cut off and the right USB-C becomes a *device* port (badusb, adb), so no dongles, boards, SDR or Ethernet (Wi-Fi/mesh survive). Software can't read the switch, and flipping it only takes effect **after a reboot**. Tell-tale: hub `05e3:0610` missing from `lsusb` = Slave. `cp0-fw detect` reports it as `usb_mode`, and flasher shows a warning.
If a USB device doesn't show up, check this first.
