---
title: Microcontrollers
sub: Small computers on one chip, and how code gets into them
kit: an ESP32, RP2040 or Arduino board with USB
apps: arduino
see: usb, uart, jtag-swd
facts:
  ATmega328P: 8-bit AVR, 32 KB flash, 2 KB RAM
  ESP32: 2× Xtensa LX6, 240 MHz, Wi-Fi, 2016
  RP2040: 2× Cortex-M0+, 133 MHz, 264 KB RAM
  Formats: .bin (ESP32), .uf2, .hex (AVR)
  Bootloaders: ROM serial, UF2 drive, DFU
---
The Zero's processor runs Linux from 512 MB of memory beside it and boots from an SD card. Most of the electronics around it run on something far smaller. A microcontroller is a whole computer on one chip: processor, program memory in flash, a few kilobytes to a few hundred kilobytes of RAM, timers, and hardware for UART, I²C and SPI. It has no memory-management unit and usually no operating system beyond a small scheduler. It starts running its program within milliseconds of power-up, keeps precise timing because nothing else competes for the processor, and can sleep on microamps. The Cardputer ADV is built around one, an ESP32-S3; so is the nRF52840 dongle.

## Three families

The AVR architecture was designed by two students at the Norwegian Institute of Technology, Alf-Egil Bogen and Vegard Wollan, and Atmel brought it to market in the mid-1990s. Its best-known member is the ATmega328P of the Arduino Uno: an 8-bit core at 16 MHz with 32 KB of flash and 2 KB of RAM. Microchip bought Atmel in 2016 and still makes the part.

Espressif's ESP32 appeared in 2016 and put Wi-Fi and Bluetooth on the same chip as two Xtensa LX6 cores at up to 240 MHz. The program sits in an external SPI flash chip and runs through a cache. Later members changed the cores: the S3 has newer Xtensa cores and native USB, and the C3 and C6 use RISC-V.

The RP2040, Raspberry Pi's first chip of its own, arrived in January 2021 with two Arm Cortex-M0+ cores at 133 MHz and 264 KB of RAM. It has no flash on the chip; the program lives in an external QSPI flash. Its unusual feature is PIO, eight small state machines that can be programmed to speak a protocol on any pin without the main cores.

## Getting code in

A microcontroller needs a way to receive a program that cannot itself be erased, and most keep one in mask ROM, fixed when the chip is made. A bad program can then always be replaced.

- ESP32: holding GPIO0 low during reset starts the ROM serial bootloader, and `esptool` speaks its protocol over the UART. Development boards wire the DTR and RTS lines of their USB-serial chip to GPIO0 and reset, so `esptool` can enter the bootloader without a button.
- RP2040: holding the BOOTSEL button at power-up starts the ROM bootloader, which appears on the host as a small USB drive. Copying a UF2 file to it writes the program and restarts the chip.
- Arduino AVR boards have no ROM bootloader. A small one, Optiboot on the Uno, sits at the top of flash and listens on the serial port for a moment after each reset; opening the port toggles DTR, which resets the board.

UF2 is a file format Microsoft designed for its MakeCode editor. The file is a series of 512-byte blocks, each carrying 256 bytes of program and its own target address, so the bootloader can write blocks in whatever order the host's file system sends them. Bootloaders for nRF52 and SAMD boards use the same trick, entered with a double tap of the reset button. Boards with native USB can also be sent into their bootloader by opening the serial port at 1200 baud and closing it again. USB also has a standard class for the job, Device Firmware Upgrade, used by the ROM bootloaders of STM32 parts among others; `dfu-util` speaks it.

A ROM bootloader that accepts any program is a convenience on the bench and a weakness in the field, since anyone holding the board can replace its firmware. Production designs close it: on the ESP32, secure boot and flash encryption, set once in eFuses, make the chip refuse unsigned firmware and keep the flash contents unreadable from outside.

## Building elsewhere

Compiling for these chips needs a toolchain and libraries that run to gigabytes for the ESP32. Doing it on the Zero would be slow and would write a great deal to its SD card. The `arduino` app sends the sketch to a build host elsewhere on the network and receives the finished file: a merged `.bin` written at offset 0 for ESP32 boards, a `.uf2` for RP2040, nRF52 and SAMD boards, a `.hex` for AVR. Only the flashing happens on the Zero.

## Try it

Set USB-SW to Host before starting.

1. Plug the board into the USB-A socket and open `arduino`. The chip at the top of the home screen names the detected board, or reads `no board plugged in`. From **terminal**, `cp0-fw detect` prints the same detection.
2. Choose **+ new idea** and describe a small program, for example: blink the LED once a second and print a counter over serial. An agent writes the sketch, sends it to the build host, flashes the board and reports what came back on serial.
3. Watch the board during the flash. An ESP32 resets into its ROM bootloader through DTR and RTS. An RP2040 disappears from USB and returns for a moment as a drive, ID 2e8a:0003, before restarting with the new program.
4. Open **more**, then **serial monitor**. The board's output scrolls; `tab` cycles the baud rate. A counter that restarts from zero shows a board that is resetting.

If the automatic reset fails, **about** under **more** gives the manual route: double-tap reset, or hold BOOT while plugging the board in.

The Cardputer ADV is itself an ESP32-S3 board. Plugged in, `cp0-fw info` asks the ROM bootloader for the chip, its MAC address and its flash, and the `summary` field reads `ESP32-S3, 8MB`. Flashing it replaces whatever firmware it was running.
