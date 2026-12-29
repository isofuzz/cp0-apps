---
title: iButton
sub: The steel coin that opens an intercom door
kit: iButton probe (DS9092); RW1990 blanks; 1-Wire programmer
see: lf-125khz, rfid, infrared
facts:
  Bus: Dallas 1-Wire
  Chip: DS1990A, 64-bit ROM
  ROM: family + 48-bit serial + CRC
  Clone blank: RW1990
  Security: serial only, like LF prox
---
An iButton is a 1-Wire chip sealed in a round stainless-steel can about the size of a coat button, usually riveted to a plastic fob. Touch it to the two contacts of a reader and it answers with a number. They open apartment-block intercoms across much of Eastern Europe, check off stations on a security guard's patrol round, and run the odd vending or access system. It is not radio at all; it is a contact chip that happens to look like a token.

## One wire and a number

The chip speaks Dallas Semiconductor's *1-Wire* protocol, which does the whole job on a single data line plus ground. The line idles high through a pull-up resistor, and both the reader and the chip signal by briefly pulling it low, so one wire carries power timing, the reader's commands and the chip's replies. When the can touches the reader, its body is the ground return and its lid is the data contact.

The common fob is the DS1990A, and its entire contents are a *64-bit ROM* fixed at the factory. The first byte is a *family code*, 01h for a DS1990A, which tells the reader what kind of device it is. The next 48 bits are a unique serial number. The last byte is a CRC8 checksum over the first seven, so the reader can tell a clean read from a garbled one. That is all: no memory to write, no key, no computation. Like a 125 kHz prox card, the iButton recites a serial number and the intercom decides whether that number is on the list.

## Cloning, and why it needs a dongle

A token whose only secret is a broadcast serial is trivial to copy, and the blank for the job is the *RW1990*, an iButton-shaped chip with a rewritable ROM. It accepts a vendor-specific command sequence and a write command, opcode 0xD5, that burns a new serial into it bit by bit. Read the source fob's ROM, write it to an RW1990, and the clone opens the same door.

> Reading an iButton on the Zero is easy; cloning one is not. Linux has a 1-Wire driver that exposes a touched chip's ROM through the filesystem, but the mainline stack only speaks the standard commands and has no way to issue the RW1990's 0xD5 write or hold the tight timing it needs. That is why a clone needs a small dedicated microcontroller or 1-Wire programmer rather than three wires to the GPIO header.

## Defences

Like a prox card, a DS1990A keeps no secret, so an intercom that checks only the serial can be fooled by a copy. The fix is a fob that computes a reply: the Dallas DS1961S and DS1963S hold a SHA-1 secret and answer a challenge, so reading the ROM does not reproduce the card. Short of replacing fobs, a controller should log which fob opened which door and when, so a serial that appears in two buildings at once stands out, and revoke a lost fob in software rather than trusting the metal. Because iButtons work by contact, reading one in passing is not the risk; a fob borrowed for thirty seconds is, which is an argument for prompt revocation and, where the door matters, a PIN alongside the touch.

## Try it

Reading an iButton needs only the probe's two contacts on a GPIO pin and the kernel's 1-Wire subsystem. Cloning a blank needs a dedicated 1-Wire programmer, because the mainline driver will not issue the RW1990 write.

1. Wire a DS9092 probe to a spare GPIO pin with a 4.7 kΩ pull-up to 3.3 V, enable the 1-Wire overlay in the boot config, for example `dtoverlay=w1-gpio,gpiopin=4`, and reboot.
2. Touch a DS1990A fob that is yours to the probe and read its ROM:

```
cat /sys/bus/w1/devices/*/id
```

3. Check the bytes against the structure above: the first should be 01 for a DS1990A, the last is the CRC over the first seven, and the 48 bits between are the serial the intercom reads.
4. To copy a fob you own, read its ROM, write it to an RW1990 blank with a 1-Wire programmer, then read the blank back and confirm the two ROMs match.

Clone only fobs that are yours. These open doors, and copying someone else's is theft of access, not a hobby.
