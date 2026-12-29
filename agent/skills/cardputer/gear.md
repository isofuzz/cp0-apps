# Add-on hardware

**What is attached right now: `cp0-tool devices`** (one call, ~1 s). It names every USB device (hub port, /dev node, usbguard block), the Grove I2C Units (it turns the mux and 5 V on for the scan and puts them back), the caps on the EXT header and the built-ins, with a `use` command per item. Run it before anything below; don't run i2cdetect or lsusb yourself for that. `cp0-tool devices grove safe` turns the Grove 5 V off so a Unit can be plugged in, `grove live` powers it again and rescans. `cp0-tool devices gps` reads the LoRa cap's GPS.

Common add-ons for this CardputerZero and how each one connects. If the `site` skill is installed, it lists which of these the user owns. Facts are from M5Stack docs unless marked **(unverified)**. For a raw look: `/usr/sbin/i2cdetect -y -r 1` (only with `grove_fun=1`), `lsusb`.

## M5Stack Units (white, two LEGO holes, Grove HY2.0-4P cable)
All plug into the Grove port, with the port in safe (`cp0-tool devices grove safe`). Then `cp0-tool devices grove live`: the Unit is powered, checked, and put on the Grove bus (its own i2c-20 if loaded, else `/dev/i2c-1` with the on-board chips: 0x10 0x32 0x34 0x4F 0x55 0x68 are taken). Never write `grove_fun` yourself: with it at 1 the Grove pins sit on i2c-1, the keyboard's bus, and an unpowered or bad Unit there freezes the keyboard. Use `cp0-tool devices grove live|safe` (or `python3 -m cp0caps grove live`); it powers the Unit, checks it, and only then connects it.

| unit | chip | interface / address | notes |
|---|---|---|---|
| Grove Hub (1 → 3) | passive | splits the Grove port | All devices share one bus, so addresses must be unique. Total 5 V draw under 500 mA. |
| Unit DLight | BH1750FVI | I2C 0x23 | ambient light in lux: send 0x10 (continuous high-res), wait 180 ms, read 2 bytes, divide by 1.2 |
| Unit ENV Pro | BME688 | I2C 0x77 | temperature, humidity, pressure, gas/VOC. The gas/IAQ maths needs Bosch BSEC; temperature, humidity and pressure work with a plain BME68x driver (`pip install --user bme680` speaks to 0x77) |
| Unit DoF10 (U230) | BMI270 + BMM350 + SPA06-003 | I2C: BMI270 **0x68 or 0x69 (switch)**, BMM350 0x14, SPA06 0x76 | **Set its switch to 0x69.** At 0x68 it collides with the built-in IMU. The BMM350 and SPA06 have no Debian drivers, so read their registers with smbus2. |
| Unit NFC | ST25R3916 | I2C 0x50 (fixed) | reads/writes NFC-A/B/F/V tags. M5 drivers are Arduino/MicroPython (M5Unit-NFC); on Linux you drive the ST25R3916 registers over I2C yourself (no ready library) **(unverified)**. Largely redundant with the CC1101 Cap's NFC and the PN532Killer. |
| Unit IR | IR LED + 38 kHz receiver | Grove digital: yellow = TX, white = RX | Stronger than the built-in IR. In UART mode (`grove_fun=0`) yellow is G14 and white is G15. To use it with `ir-ctl`, add `dtoverlay=gpio-ir-tx,gpio_pin=14` and `dtoverlay=gpio-ir,gpio_pin=15` to /boot/firmware/config.txt and reboot. That needs sudo and a reboot, so ask the user first. It also takes the UART away from the Grove port and the GPS Cap. |

## Caps (EXT header; power off before swapping)
- **Cap CC1101 & NFC** (ONE cap, two chips: CC1101 sub-GHz on spidev0.1, ST25R3916 NFC 13.56 MHz on spidev0.2). `gear` reports it as one item "CC1101 & NFC cap". Sub-GHz: `cp0-tool signals scan`. NFC: `cp0-tool tags read` (reads a tag's UID, and dumps NTAG/Ultralight pages). The cap has **no Crypto1 engine**, so it reads a tag's UID but can't read a key-protected MIFARE Classic card's data sectors or recover its keys (and libnfc tools like mfoc/nfc-list don't see this cap -- it's on SPI). So for a key-protected fob, say plainly that the current setup reads the UID but can't read its protected data; don't recommend buying another device. Pins are in hardware.md; the radio/ folder has the official apps.
- **Cap LoRa-1262** (SX1262 and GPS). With one on this device and one on a Cardputer ADV, the two can talk over LoRa (see below).
- **MTools UHF RFID Expansion** (mtoolstec; UCM601 module, EPC Gen2 / ISO 18000-6C, 840-960 MHz). UART at 115200 8N1 on a tty (`CP0_UHF_PORT`, default `/dev/ttyS1`), "A0" command protocol. The `uhf` app (nfc folder) does inventory, read/write/lock/kill and a radar view; it ports MTools' own open-source Flipper and Cardputer-ADV drivers. Reads only the user's own tags. **(unverified on device)**
- **MTools CardputerZero Geiger Counter Module** (mtoolstec): a glass GM tube (M4011/J305) on the EXT bus. Each ionising event is one digital pulse on a GPIO line — default count pin EXT pin 5 = G22 / BCM GPIO22, falling edge, pull-up bias (the pin isn't published by MTools; it follows the Kasiin companion app and is overridable via `cp0.setting`). The module makes its own HV from the EXT 5V rail (`ext_5v_out`, off at boot). CPM over a 60 s window x a tube factor (M4011 ~0.0065, J305 ~0.0081 uSv/h per CPM) gives an estimated dose. The `geiger` app (sensors folder) shows CPM / uSv/h with dose banding. **(unverified on device)**

## Cardputer ADV
- ESP32-S3 (not Linux; Arduino, ESP-IDF or UIFlow firmware): 240x135 screen, keyboard, BMI270, ES8311 audio, IR TX, Grove port, and the same 14-pin EXT header for Caps **(docs, details unverified)**.
- **Talking to one from here:**
  - **LoRa:** put a Cap LoRa-1262 on each. They only hear each other when every radio setting matches: frequency, bandwidth, spreading factor, coding rate, sync word, preamble length and the CRC/header mode. This device's official LoRa app uses RadioLib with sync word 0x34 (private network). Read its settings from the source (github.com/CardputerZero/Cap-LoRa-1262) and copy them to the ADV sketch. Use the legal band for the user's region (EU 868 MHz / US 915 MHz); ask if unknown.
  - **Sub-GHz:** a CC1101 Cap here and a sub-GHz Cap on the ADV can exchange packets.
    - Both CC1101s need the same frequency, modulation (2-FSK/GFSK/ASK), data rate, deviation, sync word and packet length mode.
    - The official "SubG Chat" app here is the reference; copy its register settings to the ADV side (github.com/CardputerZero/Cap-CC1101-SubG-Chat).
    - Stay within the licence-free ISM rules for the region (EU 433.05-434.79 / 868 MHz, US 315/915 MHz), at a low duty cycle.
  - **USB:** an ADV plugged into this device shows up as `/dev/ttyACM0` (ESP32-S3 USB serial), so `serial.Serial("/dev/ttyACM0", 115200)` works if the ADV firmware reads and writes serial.
  - **Wi-Fi:** on the same network, use UDP or HTTP between them. The ADV can't join a Tailscale network.
  - **IR:** the two can send each other NEC codes.
- ADV firmware is written and flashed from a computer (Arduino, PlatformIO or UIFlow), not from here. You can write the sketch and explain how to flash it.

## Other
- **PN532Killer v1.1** (NFC-funs; pn532killer.com):
  - **USB connection:** a WCH CH343P USB-serial chip (VID 0x1A86). It appears as `/dev/ttyACM0` (or `/dev/ttyUSB0`) at 115200 8N1. If it doesn't show up as USB serial, hold its Enter key for about 5 s until the red LED flashes.
  - **Protocol:** standard PN532 HSU frames, plus vendor commands:
    - 0xAC sets the work mode: 01 reader, 02 emulator, 03 sniffer. Slots 0-7; types 01 Mifare Classic, 02 NTAG, 03 ISO15693.
    - 0x1C/0x1E read and write the emulator memory, 0x20 reads sniffed data.
  - **Cards (13.56 MHz):** MIFARE Classic, Ultralight/NTAG, ISO15693 read/write/emulate; magic Gen1a/Gen3/Gen4. 125 kHz is EM4100 only, and only with the optional LF antenna.
  - **Sniffing:** captures nonces for MIFARE key recovery (mfkey32v2/mfkey64).
  - **Tools:** the official CLI is github.com/whywilson/pn532-python (`pip install --user -r script/requirements.txt`, then `python3 pn532_cli_main.py`). libnfc (`pn532_uart:/dev/ttyACM0`) and mfoc work for plain reader use (vendor claim).
  - **Rule:** only the user's own cards and readers.
- **USB thumb drive:**
  - `udisksctl mount -b /dev/sda1` mounts it under `/media/$USER/<label>` without sudo. Run `udisksctl unmount -b /dev/sda1` before unplugging.
  - Check `lsblk` first. Never format or write to it without asking.
- **RTL-SDR dongle and monitor-mode Wi-Fi adapters** (for example an Alfa AWUS036ACM): USB, see `os.md`.

## Learning plan
If the `site` skill points to a learning plan, use it when the user asks what to learn or try next.
