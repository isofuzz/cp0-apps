---
title: Cardputer ADV
sub: The microcontroller sibling and how it works with the Zero
kit: Cardputer ADV running Bruce, USB-C cable
apps: arduino
see: microcontrollers, the-zero, mesh-networks, nrf24
facts:
  Core: Stamp-S3A module, ESP32-S3FN8
  CPU: 2× Xtensa LX7 at 240 MHz
  Memory: 512 KB SRAM, 8 MB flash, no PSRAM
  Screen: ST7789V2, 1.14 in, 240×135
  Radios: 2.4 GHz Wi-Fi 4, Bluetooth 5 LE
  Battery: 1500 mAh (1750 mAh on early units)
---
The Cardputer ADV is the Zero's older sibling: the same card shape, a keyboard, a small colour screen and a 14-pin expansion header, sold since 2025 for about 30 dollars. Inside it is a microcontroller, an Espressif ESP32-S3, and no operating system. Whatever it does, it does because one program written for that chip was copied into its flash.

## The parts

The processor sits on M5Stack's Stamp-S3A, a module about the size of a postage stamp. The ESP32-S3FN8 on it has two Xtensa LX7 cores at 240 MHz, 512 KB of on-chip RAM and 8 MB of flash in the same package; the "N8" in the part number is that flash, and the absence of an "R" means no external PSRAM. Wi-Fi 4 at 2.4 GHz and Bluetooth 5 Low Energy are part of the chip, with a better antenna than earlier Cardputers had.

The keyboard has 56 keys in a 4 by 14 matrix. The first Cardputer scanned its keys from the ESP32's own pins through a 74HC138 decoder; the ADV hands the job to the same TCA8418 controller as the Zero. The 1.14-inch screen uses an ST7789V2 at 240 by 135 pixels. An ES8311 codec drives a MEMS microphone, an NS4150B amplifier with a 1 W speaker, and a 3.5 mm output. A BMI270 motion sensor, a microSD slot and an infrared LED complete the board, but there is no infrared receiver. A Grove port and the EXT header take the same Caps and Units as the Zero, though the header's pins lead to different functions. The base holds magnets and has holes that accept LEGO pins.

## A microcontroller beside Linux

The two machines are strong in opposite places. The ADV starts in well under a second, draws about 120 mA while running, and can last a dozen hours on its battery, against two and a half for the Zero. Nothing else competes for its cores, so a program can switch a pin or answer a radio packet in microseconds with no scheduler in the way. Its Wi-Fi hardware can be told to send and receive raw 802.11 frames directly, which is why a firmware on it can scan, sniff or forge management frames with no extra adapter.

What it lacks is everything an operating system provides. There are no processes, users or file permissions, and 512 KB of RAM leaves no room for a browser, a Python interpreter with libraries, or a packet capture of any size. Adding a function means building a new firmware image on another computer and writing it over the old one. A bug can crash the whole device, which then restarts.

## Firmware

Several complete firmwares exist for the ADV, each turning it into a different device.

- *Bruce* is an open-source security toolkit for ESP32 devices. Its menus cover Wi-Fi, BLE, infrared, sub-GHz and 2.4 GHz radios on add-on boards, RFID readers, BadUSB, GPS wardriving and LoRa chat.
- *Meshtastic* and *MeshCore* make it a LoRa mesh node, with a Cap LoRa-1262 on the EXT header.
- *MicroPython*, and MicroHydra built on it, give a Python prompt and an app menu, useful for reading I2C sensors.
- Arduino, ESP-IDF and M5Stack's UIFlow are the ways to write firmware of one's own.

A boot manager called Launcher can keep several images on the SD card and copy the chosen one into flash, so changing roles takes a minute instead of a computer.

## Working with the Zero

Plugged into a Zero's USB port, the ESP32-S3's built-in USB controller appears as a serial port, `/dev/ttyACM0`, with the Espressif vendor ID `303a`. The Zero can flash it through that port with `esptool`, read its log, or type commands to it. Bruce accepts commands on that port at 115200 baud, and the `meshtastic` and `meshcore` apps on the Zero use a flashed ADV as their radio.

That makes the ADV a radio on a cable. Its own Wi-Fi can watch for deauthentication floods while the Zero's Wi-Fi stays connected. Under Bruce it drives a CC1101 and nRF24 combo cap for sub-GHz work and MouseJack tests on 2.4 GHz keyboards. As a Meshtastic node it is the second station that every LoRa range test needs.

> The ESP32's ROM bootloader cannot be erased, so a bad image never bricks the board. Holding the G0 button while plugging in forces the bootloader.

## Try it

Set USB-SW on the Zero to Host and connect the ADV to its USB-A socket with the ADV switched on.

1. Open `arduino`. The chip at the top of the home screen reads `esp32 (native usb)`. In a terminal, `lsusb` shows the same device with ID `303a:1001`.
2. Choose **more**, then **serial monitor**. Type `info` and press `enter`. Bruce answers with its version, the Espressif SDK version and the Wi-Fi MAC address.
3. Send `free`. It reports the total and free heap in bytes, a few hundred kilobytes, and no PSRAM lines, because the chip has none.
4. Send `i2c`. Bruce scans its I2C buses and lists each address that answers. With nothing plugged in, the answers are the board's own chips, such as the keyboard controller and the motion sensor; a Grove Unit adds its address.
5. Send `help` for the full list of commands. `ir tx NEC 04000000 08000000` fires one NEC code from the infrared LED.

To change firmware, copy a merged image such as `Bruce-m5stack-cardputer.bin` into `~/firmware`, then use **more**, **flash a file**. The confirmation screen names the board before anything is written.
