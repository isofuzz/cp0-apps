---
title: Bruce
sub: A security multi-tool firmware for ESP32 handhelds
kit: Cardputer ADV running Bruce
apps: nearby, channels, attackwatch
see: esp32, cardputer-adv, deauth-pmf, ble
facts:
  Type: open-source firmware for ESP32 devices
  Licence: AGPL-3.0
  Began: 2024, as a fork of M5Stick-NEMO
  Install: web flasher, M5Burner, esptool
  Runs on: Cardputer, StickC, T-Deck, T-Embed
---
Bruce is a firmware that turns an ESP32 handheld into a radio and hardware toolkit driven from its own screen and keys. It runs on M5Stack's Cardputers, StickC and Core devices, on LILYGO's T-Deck and T-Embed, and on boards made for it. The Cardputer build is one image that also drives the ADV, its keyboard controller and audio codec included.

## Origins

Bruce began in early 2024 as a fork of M5Stick-NEMO, a firmware for the M5StickC that its author, n0xa, had written to learn ESP32 development and named after the fish in *Finding Nemo*. Bruce is the shark in the same film. The project was started by a developer known as pr3y and later moved to a GitHub organisation of its own, BruceDevices. Its credits also name ESP32 Marauder, from which it took features and code. It is released under the GNU Affero General Public License, version 3.

## The menus

The main menu is a row of icons, one per subsystem. On a Cardputer the arrow keys move between them and `enter` opens one.

```
WiFi        scan, AP, sniffer, atks
BLE         scan, iBeacon, spam, HID
RF          CC1101: scan, record
RFID        PN532: read, write
IR          send, TV-B-Gone, read
NRF24       spectrum, MouseJack
GPS         wardriving, tracker
LoRa        chat
Others      BadUSB, iButton, mic
Wire Tools  UART, I2C, SPI, JTAG
```

Each entry is a thin layer over one piece of hardware. **WiFi** uses the ESP32's own radio: ordinary scans, an access point, promiscuous capture to a `.pcap` file, a channel analyzer and **Jam Detect**, plus attack screens that transmit forged management frames. **BLE** uses its Bluetooth radio to scan, to advertise, or to pose as a keyboard. **RF** needs a CC1101 module or cap for sub-GHz work, **RFID** a PN532 reader, **NRF24** an nRF24 module; without them those menus have nothing to drive. **IR** sends through the board's LED and receives only with an added receiver. **Others** includes BadUSB, where the ESP32-S3's USB port presents itself as a keyboard. **Wire Tools** turns spare pins into a serial terminal, an I2C scanner and a JTAG probe. A JavaScript interpreter runs scripts from the SD card.

Every one of these has a chapter in this handbook that explains the radio or bus underneath: the Wi-Fi part for frames, deauthentication and evil twins; BLE for advertising; sub-GHz remotes and nRF24 for the RF menus; the tag chapters for RFID; HID attacks for BadUSB.

## Installing it

The project's web flasher at bruce.computer writes the firmware from a Chromium-based browser through Web Serial. M5Stack's M5Burner tool lists official builds, and M5Launcher can install it over Wi-Fi. Otherwise the release image, one merged file per device, is written at address 0 with `esptool`, which the Zero's `arduino` app does under **flash a file**. Settings live in a `bruce.conf` file. The access point it starts by default is named `BruceNet` with the password `brucenet`, the kind of default worth changing before the device is carried anywhere.

## What it transmits

About half the menus only listen. The rest transmit, and several do so in ways that are illegal against equipment that is not one's own.

Deauthentication frames tell a Wi-Fi client to disconnect; WPA2 does not authenticate them, so anyone can forge one. Protected management frames, required in WPA3 and optional in WPA2, make clients ignore the forgeries, and detectors such as `attackwatch` or Bruce's own **Jam Detect** see the flood. Beacon spam fills the network list with invented names, harmless except as noise and easy to spot from the rate.

BLE spam sends advertisements that imitate the pairing announcements of headphones and phone accessories, each from a new random address, so that nearby phones show pop-ups. Apple's iOS 17.2, in December 2023, stopped the crashes that an early version of the trick caused on iPhones. A detector counts new addresses per second, as `floodwatch` does.

An evil portal is a rogue access point with a captive login page; the defence is the same as for evil twins, saved networks that require WPA2 or WPA3 and suspicion of any page asking for a password. The RF, IR and NRF24 menus also contain jammers. Jamming is illegal almost everywhere, whatever the band.

## Try it

Use the ADV running Bruce near the Zero. Every step here transmits only ordinary, harmless signals.

1. On the ADV open **BLE**, then **iBeacon**. On the Zero open `nearby`; a new device appears close to the centre. Select it and press `enter`. The card gives the vendor as Apple, because the advertisement carries Apple's company identifier, 0x004C. Nothing checks that claim.
2. Stop the beacon. On the ADV open **WiFi**, then **Start WiFi AP**. The screen shows the password. On the Zero open `channels`, press `tab` for the list, and find `BruceNet` with its channel and security.
3. On the ADV choose **Turn Off WiFi**, then open **WiFi**, **Jam Detect**. With the Alfa plugged in, open `attackwatch` on the Zero. Both should report a quiet channel: two different radios measuring the same deauthentication rate.
4. On the ADV open **Config**, **System Config**, **Advanced**, **Network Creds**, **WiFi AP Creds**, and set a new **SSID** and **Password**. **BLE name** on the **Advanced** screen sets the name the ADV advertises.
