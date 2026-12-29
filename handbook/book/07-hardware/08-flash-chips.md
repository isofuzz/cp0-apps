---
title: Flash chips
sub: Reading a device's firmware straight off its board
kit: Tigard (FT2232H), SOIC-8 clip, USB microscope
apps: tigard
see: spi, uart, jtag-swd
facts:
  Family: 25-series SPI NOR (W25Q, MX25L…)
  ID command: 0x9F returns the JEDEC ID
  Package: SOIC-8, 1.27 mm pitch
  Erased: 0xFF; writes only clear bits
  Tools: flashrom, binwalk
---
A router, an IP camera or a smart plug keeps its firmware on a separate chip beside the processor: usually a serial NOR flash in an eight-pin package with a part number in the 25 series, such as a Winbond W25Q64 or a Macronix MX25L12835F. In W25Q64 the 64 is the size in megabits, so the chip holds 8 MB. The processor reads its first instructions from this chip at every power-up. Everything the device knows lives on it: the bootloader, the kernel, the root filesystem, a configuration area with the Wi-Fi password, and often the calibration tables for the radio.

## The 25-series command set

These chips speak SPI with a small set of commands that most makers have copied from one another. Command 0x9F returns the JEDEC ID: a manufacturer byte (0xEF for Winbond, 0xC2 for Macronix) followed by two bytes for memory type and capacity. Command 0x03 followed by a 3-byte address starts a read, and the chip keeps returning consecutive bytes for as long as the clock runs, so the whole chip can be read with a single command.

Writing is more involved. The controller sends write-enable (0x06), then page program (0x02) with up to 256 bytes. Programming can only change 1 bits to 0. Returning bits to 1 needs an erase, which works on whole 4 KB sectors (0x20) or 64 KB blocks (0xD8). An erased chip reads 0xFF everywhere, so long runs of FF in a dump are empty space. Faster variants move data over two or four lines at once, but they still answer the plain single-line commands.

```
     +---------+
 CS 1|o        |8 VCC
 DO 2|         |7 HOLD
 WP 3|         |6 CLK
GND 4|         |5 DI
     +---------+
```

The pinout above is shared by nearly every 25-series part in SOIC-8, the common package with legs 1.27 mm apart. Pin 1 is marked by a dot or a bevel on the case.

## Reading in circuit

A SOIC-8 test clip grips all eight legs of the chip on the board, with no soldering. It is the quickest way in and the least reliable. The programmer usually powers the chip through its VCC pin, and that pin is joined to the supply rail of the whole board. The processor wakes up, partly or fully, and starts reading the flash on its own, fighting the programmer for the bus. Symptoms are a chip that is not detected, or two reads that differ.

The usual remedies are to hold the processor in reset (many boards have a reset pad or button that can be held), to slow the SPI clock, or in the end to lift the VCC pin or remove the chip. A dump is trusted only when two separate reads give the same bytes. Voltage matters too: parts for 1.8 V systems, such as the W25Q64FW, can be damaged by 3.3 V, so the part number should be checked under magnification before the clip goes on.

> flashrom grew out of a tool for rewriting PC BIOS chips from a running Linux system, written for the LinuxBIOS project, now coreboot. It now handles hundreds of chips and many programmers, including FT2232H boards such as the Tigard.

## Looking inside

A raw dump is a single binary file. binwalk, written by Craig Heffner, scans it for known signatures. A legacy U-Boot image header begins with the four bytes 27 05 19 56; a SquashFS filesystem begins with the letters hsqs. Typical router firmware shows a recognisable layout: U-Boot at offset 0, a small block of U-Boot environment variables, a compressed Linux kernel, a read-only SquashFS root filesystem, a writable JFFS2 or UBIFS area for settings, and on many Qualcomm Atheros boards a final partition called ART with the radio calibration data. `binwalk -e` extracts what it recognises, and `strings` turns up passwords, URLs and keys.

## Protecting the firmware

A dump is only as revealing as the designer allows. Many microcontrollers and SoCs can encrypt the external flash with a key held inside the chip: on an ESP32, flash encryption uses a key burned into eFuses, and a dump reads as noise. Secure boot makes the processor check a signature on each stage before running it, so a modified image written back to the chip will not start. Secrets that differ per device, such as keys and default passwords, belong in a secure element or the chip's protected storage rather than in a shared firmware image, where one dump would expose every unit. For the owner of a device, comparing the hash of a dump with the vendor's published image is one way to check that nobody has altered it.

## Try it

Only read chips in devices you own. The `tigard` app only reads; it never writes or erases a chip.

1. Find the flash chip next to the processor and read its marking with the USB microscope. Look up whether it is a 3.3 V or 1.8 V part.
2. With the board unpowered, set the Tigard's mode switch to JTAG/SPI and its voltage switch to match the chip. Connect the clip to the SPI header; it is laid out like the chip, so header pin 1 goes to chip pin 1. Clip on with pin 1 on the dot.
3. Open `tigard` and choose **spi flash**. flashrom identifies the chip and the app shows maker, name and size. Choose **dump, read twice + verify**.
4. When it finishes, the result screen reads `verified: yes, both reads match` with a SHA-256 hash. If the reads differ, reseat the clip and try again, or slow the clock by setting `TIGARD_SPI_DIVISOR=8` in `~/.config/cp0/settings`.
5. Press `enter` to look inside. The list shows binwalk's findings and the most interesting strings. Match them against the layout above: bootloader at 0, then kernel, then filesystem.

Saved dumps stay under **dumps**, each with a text file holding its size and hash, for extraction later on a larger machine.
