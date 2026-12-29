---
title: The Zero
sub: The CardputerZero and the family it belongs to
apps: terminal, status
see: inside-the-zero, cardputer-adv, what-is-linux, microcontrollers
facts:
  Maker: M5Stack, Shenzhen; model C154
  Launched: 2026, crowdfunded
  Module: Raspberry Pi CM0 Lite, 39 × 33 mm
  SoC: RP3A0, 4× Cortex-A53 at 1 GHz
  RAM: 512 MB LPDDR2, ~414 MB to Linux
  Size: 84 × 54 × 23 mm, 95 g
---
The CardputerZero is a complete Linux computer in the footprint of a thick playing card. It has a 1.9-inch colour screen, a 46-key thumb keyboard, a battery, Wi-Fi, Bluetooth, wired Ethernet, three USB ports, a camera and a row of expansion connectors. Its processor is the one inside a Raspberry Pi Zero 2 W, so it runs the same 64-bit Debian, the same kernel and the same tools as a full-size Raspberry Pi, only more slowly.

## The Cardputer line

M5Stack was founded in Shenzhen in 2015 by Jimmy Lai, an engineer who found the development boards of the day hard to use and harder to extend. Its first products were controllers in 5 cm square cases that stack on top of one another, the origin of the name. The range grew into sensor *Units* with a four-pin Grove plug, clip-on boards and finished handhelds, most of them built on Espressif's ESP32 chips; Espressif later took a majority stake in the company. The first Cardputer, from late 2023, was a kit that put a keyboard, a small screen and a battery around the company's Stamp-S3, a thumbnail-sized ESP32-S3 module. A revised v1.1 followed, then the Cardputer ADV in 2025 with a better keyboard controller, an audio codec, a motion sensor and a 14-pin expansion header.

All of those run on a microcontroller. The CardputerZero, crowdfunded on Kickstarter from May 2026, keeps the shape and the keyboard and swaps the microcontroller for a Linux-class processor. The difference is larger than the shared case suggests: one machine runs a single program written for it, the other runs an operating system with users, files, drivers and thousands of packages. A *Lite* model leaves out the camera and some of the sensors, and comes without a card.

## The Compute Module 0

The Raspberry Pi began as a charity's attempt to bring back the experimenting that 1980s home computers had encouraged. Its founders in Cambridge, among them Eben Upton, had watched the skills of computer science applicants fall, and named the first two models A and B after the BBC Micro. The first board went on sale in February 2012 for 35 dollars.

Raspberry Pi sells its processors in two forms: as boards with ports for people, and as *compute modules*, small boards without connectors that other companies build into their own products. The first, in April 2014, put the original Pi's chip on a board shaped like a laptop memory stick. The Compute Module 0 was shown in Shanghai in September 2025 and sold at first only in China. It is 39 by 33 mm, with 132 half-cut holes along its edges that solder flat onto the host board, and it carries the processor, the memory and the wireless chip.

The processor is the RP3A0, a system-in-package: a Broadcom BCM2710A1 chip and 512 MB of LPDDR2 memory stacked in one part. Its four Arm Cortex-A53 cores run at 1 GHz. The memory is shared with the VideoCore IV graphics unit, which keeps 64 MB of it, so Linux sees about 414 MB. The cores are 64-bit but lack the Armv8 AES and SHA instructions, so encryption runs in software. That is why TLS connections on the Zero prefer the ChaCha20 cipher and why it cracks password hashes slowly.

The CardputerZero uses the Lite version of the module, which has no flash storage of its own. The system boots from a microSD card, and that one card holds everything: the boot files, Debian, every app and every capture.

## What kind of computer it is

The Cortex-A53 is the core of the budget phones of the mid-2010s, and the Zero has less memory than most of them. A large compile takes many minutes, and four cores help only when the work splits four ways. Swap goes to compressed memory (zram) rather than to the card, because writing swap to an SD card wears it out.

The trade is a full operating system in a pocket. Drivers for USB radios, monitor-mode Wi-Fi adapters, SDR dongles and serial adapters already exist in the Linux kernel, so most hardware works when plugged in. Standard tools such as `nmap`, `aircrack-ng`, `rtl_433` and `hashcat` run unchanged. The screen, at 320 by 170 pixels, shows a terminal about 40 columns wide and 9 rows tall, which is why the apps on the device draw their own small interfaces instead of relying on the command line.

M5Stack rates the idle draw at 2.5 W. A 1750 mAh cell at 3.7 V stores about 6.5 Wh, so a full charge lasts about two and a half hours at that rate.

## Try it

Open the `terminal` app.

1. Run `cat /proc/device-tree/model`. The firmware names the board: `Raspberry Pi Compute Module 0 Rev 1.0`.
2. Run `nproc`, then `grep Features /proc/cpuinfo | head -1`. Four cores, and a feature list of `fp asimd evtstrm crc32 cpuid`. Hardware AES would add `aes` and `sha1` there.
3. Run `vcgencmd get_mem arm` and `vcgencmd get_mem gpu`. The two halves of the 512 MB, as the firmware divided them at boot. `free -m` shows what Linux has left of its share.
4. Run `lsblk`. One disk, `mmcblk0`, with a small boot partition and a large root partition. There is nothing else to boot from.
5. Open `status` and press `2` for **compute**. Compare the current clock with the 1000 MHz maximum: the kernel lowers it when there is little to do and raises it under load.
