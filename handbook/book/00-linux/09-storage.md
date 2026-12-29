---
title: Storage
sub: SD cards, partitions, mounts, and backups before they die
apps: terminal, status
see: boot, files-and-permissions, systemd, flash-chips
facts:
  Medium: NAND flash behind a small controller
  Erase unit: whole blocks of several megabytes
  Boot: FAT partition, read by the firmware
  Root: ext4, journaled, in Linux since 2008
  /tmp: tmpfs in RAM, the default in Debian 13
---
A Raspberry Pi usually keeps its entire system on a microSD card: firmware, kernel, programs, settings and data on one slip of plastic. SD cards are designed for photographs, written once and read many times. An operating system makes thousands of small writes an hour instead, and the card is the part of a Pi most likely to fail.

## Flash and wear

Inside the card is NAND flash and a small controller. Flash is written in *pages* of a few kilobytes but can only be erased in whole *erase blocks* of several megabytes, and a page must be erased before it is written again. Each erase also wears the cells a little; depending on the type of flash they survive from several hundred to a few thousand cycles.

![Changing one page means copying the rest of its block](storage-erase-block.png)

The controller hides this behind a *flash translation layer*, which maps each sector Linux sees to a physical page and spreads writes across the chip. Changed data goes to a fresh page, and sooner or later the controller must gather the still-valid pages from a half-stale block, copy them elsewhere and erase the block. A 4 KB write can cost the card many times that internally. This is *write amplification*, and small, frequent, synced writes make it worst: logs flushed every few seconds, swap, and databases. Cheap cards have the simplest controllers and suffer most. A power cut in the middle of the controller's housekeeping can damage its mapping tables as well as the file being written.

The usual remedies are settings. The mount option `noatime` stops the filesystem recording when each file was last read. ext4's `commit=60` gathers metadata into one write a minute instead of every five seconds, at the price of up to a minute of work lost in a power cut. Swap goes to compressed RAM (see the chapter on processes), and the journal is kept small or in RAM (see the chapter on systemd). ext4 even counts what has been written to it since it was created:

```
$ cat /sys/fs/ext4/mmcblk0p2/\
lifetime_write_kbytes
60205423
```

About 57 GB, on a card that holds 60.

## Partitions and mounts

A card is divided into *partitions*. `lsblk` shows the layout:

```
$ lsblk -o NAME,SIZE,FSTYPE
NAME         SIZE FSTYPE
mmcblk0     59.5G
|-mmcblk0p1  256M vfat
`-mmcblk0p2 59.2G ext4
zram0        207M swap
```

`mmcblk0` is the whole card, the first device on the MMC bus, and `p1` and `p2` are its partitions; on a PC the same disk would be `sda` or `nvme0n1`. The first partition is FAT, because FAT is what the boot firmware can read. It is mounted at `/boot/firmware` and holds the boot files described in the chapter on boot. The second is ext4, the standard Linux filesystem, declared stable in December 2008. ext4 keeps a *journal* of pending metadata changes, so after a power cut it replays the journal at the next mount instead of scanning the whole disk.

What is mounted where at boot is set in `/etc/fstab`, one line per filesystem with six fields. The root line, split one field per line here:

```
PARTUUID=67683073-02
/
ext4
noatime,commit=60,errors=remount-ro
0
1
```

The fields are the device, the mount point, the type, the options, a legacy backup flag and the order of the boot-time check. `PARTUUID` names the partition by the disk's ID and its number rather than by `/dev/` name, which can change when another disk is plugged in. `errors=remount-ro` switches the filesystem to read-only on the first sign of corruption, to stop the damage spreading.

Mount options are also a security tool. `nosuid` makes the kernel ignore setuid bits, `nodev` ignores device nodes, and `noexec` refuses to run programs, which suits `/tmp`, data partitions and anything plugged in from outside. An unknown USB stick is best mounted with all three, and read-only:

```
$ sudo mount -o ro,nosuid,nodev,\
noexec /dev/sda1 /mnt
```

Not every filesystem lives on the card. A *tmpfs* is kept entirely in RAM and is empty after every boot. `/run` is one, and Debian 13 made `/tmp` a tmpfs by default, which spares the card a stream of short-lived files. `df -h` shows the space on each mounted filesystem:

```
$ df -h / /tmp
Filesystem  Size  Used Avail Use%
/dev/root    59G   27G   32G  46%
tmpfs        32M     0   32M   0%
```

`du -xh ~ | sort -h | tail` then lists the largest directories in the home folder, with `-x` keeping it on one filesystem.

## Backups and health

SD cards rarely report their own health, and most fail without warning: suddenly read-only, or gone. Early signs appear in the kernel log as `mmc0` errors or I/O errors, and as a root filesystem that has switched itself to read-only (`findmnt -no OPTIONS /` shows `ro`). Cards sold with a false capacity, which lose data once the real capacity is passed, are exposed by the `f3` tools on another computer, which fill the card and read every byte back.

The defence is a copy somewhere else. `rsync` copies only what changed:

```
$ rsync -aHAX --delete \
    ~/ backup:/srv/zero-home/
```

`-a` keeps permissions, owners, times and links, `-H` hard links, `-A` access lists, and `-X` extended attributes. The last matters more than it looks: file capabilities, such as the one that lets `tcpdump` capture without root, are stored as extended attributes, and a system backup made without `-X`, or not as root, silently drops them. A whole-card image is made with `dd` from another machine, with the card in a reader and nothing mounted:

```
$ sudo dd if=/dev/sdX of=zero.img \
    bs=4M status=progress
```

`dd` writes wherever `of=` points without asking, so `lsblk` comes first. An image also holds every secret on the system: SSH keys, saved Wi-Fi passwords, API tokens. It deserves the same care as the device, and is best stored encrypted.

## Try it

Open the `terminal` app.

1. Run `lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS` and match each partition to its mount point.
2. Run `findmnt -no OPTIONS /` and `findmnt /tmp`. Look for `noatime` on the root and `nosuid,nodev` on `/tmp`.
3. Run `cat /etc/fstab` and read each line as six fields.
4. Run `cat /sys/fs/ext4/mmcblk0p2/lifetime_write_kbytes`, note the number, and read it again tomorrow. The difference is a day of writes to the card.
5. Run `cat /sys/block/mmcblk0/device/date` for the month the card was made, and `sudo dmesg | grep mmc` for any errors.
6. Open the `status` app and press `2`. The **sd** and **boot** bars show how full each partition is.
