---
title: The boot chain
sub: From the graphics chip's ROM to the first process
apps: terminal
see: what-is-linux, systemd, storage, uart
facts:
  First chip: VideoCore GPU, from on-chip ROM
  Files: bootcode.bin, start.elf, .dtb, kernel8.img
  Settings: config.txt (firmware), cmdline.txt (kernel)
  Partition: FAT, mounted at /boot/firmware
  Pi 4 and 5: bootloader in EEPROM, signed boot
---
A Raspberry Pi starts in an unusual order. On a PC the main processor wakes first and runs the firmware. On a Pi the main Arm cores are held switched off while the VideoCore, the graphics processor, starts on its own, finds the files it needs on the SD card, sets up the hardware and loads Linux. Only then does it let the Arm cores run. The sequence is driven by a few files on a FAT partition that any computer can read, which makes a Pi easy to rescue.

## The GPU goes first

The chain below applies to every model before the Pi 4, including the Zero 2 W and the RP3A0 module in the Zero.

![The GPU loads each stage, then releases the Arm cores](boot-chain.png)

1. A boot ROM inside the chip runs on the VideoCore. It checks one-time-programmable (OTP) memory to see which boot sources are enabled, then looks on the SD card for `bootcode.bin`.
2. `bootcode.bin` starts the RAM and loads `start.elf`, the GPU's closed-source firmware, along with `fixup.dat`, which tells it how memory is split between the GPU and Linux.
3. `start.elf` reads `config.txt`, loads the device tree for the board, applies overlays, reads `cmdline.txt`, places the kernel in memory and releases the Arm cores.

The firmware does not stop when Linux starts. It keeps running on the VideoCore, handling clocks, temperature and power, and Linux talks to it through a mailbox. `vcgencmd` is the command-line end of that mailbox:

```
$ vcgencmd measure_temp
temp=47.2'C
$ vcgencmd get_throttled
throttled=0x0
```

A nonzero `throttled` value means the firmware has seen low voltage or heat and slowed the processor, which is the first thing to check on a Pi that behaves erratically.

The Pi 4 moved the second stage into an EEPROM chip on the board, so `bootcode.bin` is no longer used and the bootloader can boot from USB or the network. The Pi 5 goes further and loads the kernel without `start.elf`. On the Pi 4 and Pi 5 the bootloader can also be locked, by writing a hash of the owner's public key into OTP memory, so that it runs only signed boot images. Earlier models have no such check: whoever holds the card decides what boots.

## config.txt and the device tree

`config.txt` is read by the firmware, not by Linux. Each line sets one option:

```
# /boot/firmware/config.txt
arm_64bit=1
enable_uart=1
dtparam=i2c_arm=on
dtparam=spi=on
dtoverlay=gpio-ir,gpio_pin=13
```

On a PC the kernel discovers most hardware by asking buses like PCI what is connected. The peripherals inside a system-on-chip cannot be asked, so they are described in a *device tree*: a compiled file (`.dtb`) listing each controller, its address, its interrupts and the pins it uses. The format comes from Open Firmware, the boot standard of Sun workstations and PowerPC Macs, and Arm Linux adopted it around 2011 to replace thousands of lines of board-specific C code.

An *overlay* is a patch applied to the tree at boot. `dtoverlay=gpio-ir,gpio_pin=13` adds an infrared receiver on GPIO 13, and when the kernel reads the tree it loads the matching driver. `dtparam=` switches on parts of the base tree, such as the I²C and SPI controllers. The tree the kernel actually received can be read back from `/proc/device-tree`:

```
$ cat /proc/device-tree/model
Raspberry Pi Compute Module 0 Rev 1.0
```

## Kernel to systemd

`cmdline.txt` is a single line of parameters handed to the kernel:

```
$ tr ' ' '\n' < \
    /boot/firmware/cmdline.txt
console=tty1
root=PARTUUID=67683073-02
rootfstype=ext4
fsck.repair=yes
rootwait
psi=1
quiet
```

`root=` names the partition that holds the root filesystem, `rootwait` makes the kernel wait for the SD card to appear, and `fsck.repair=yes` lets the filesystem check fix errors without asking. The kernel starts its drivers, mounts the root partition read-only, and runs `/sbin/init`, which on Debian is systemd, as PID 1. A PC distribution usually loads a small initial RAM disk, the *initramfs*, first, carrying the drivers needed to find the root disk; a Pi kernel can skip it if those drivers are built in.

A PC follows the same outline with different parts. UEFI firmware on the main processor reads an EFI system partition, runs a bootloader such as GRUB, and that loads the kernel and initramfs. With Secure Boot on, each stage checks the signature of the next.

## When it won't boot

The most common cause is a bad line just added to `config.txt` or `cmdline.txt`. Because the boot partition is FAT, the card can be put in any laptop and the line removed. Keeping a copy such as `config.txt.bak` before each edit makes this a one-minute fix.

The green activity LED reports firmware errors as patterns of flashes; seven short flashes, for example, means the kernel image was not found. If the kernel starts but the system does not, a serial console shows why: with `enable_uart=1` in `config.txt` and `console=serial0,115200` in `cmdline.txt`, the kernel prints every message to the UART pins, readable with a USB serial adapter (see the chapter on UART). Adding `systemd.unit=rescue.target` to `cmdline.txt` stops start-up in a minimal single-user mode for repairs, after asking for the root password.

> Adding `init=/bin/sh` to `cmdline.txt` gives a root shell with no password at all. Anyone who can take out the card can do the same, or simply read every file on it. On a Pi without signed boot, physical custody of the card is the security boundary, and only full-disk encryption changes that.

## Try it

Open the `terminal` app. Nothing here changes the boot files.

1. Run `ls /boot/firmware`. Find `bootcode.bin`, `start.elf`, `config.txt`, `cmdline.txt`, the board's `.dtb` and the `overlays` directory.
2. Run `grep -v '^#' /boot/firmware/config.txt` to see the active settings without comments. Match each `dtoverlay=` line to a piece of hardware.
3. Run `cat /proc/cmdline`. It is what the kernel actually received, which can differ from `cmdline.txt` if the firmware added parameters.
4. Run `vcgencmd get_throttled` and `vcgencmd measure_temp` to ask the firmware, still running on the GPU, how the power and heat look.
5. Run `systemd-analyze` to see how long the kernel and the rest of start-up took, then `systemd-analyze blame | head` for the slowest units.
