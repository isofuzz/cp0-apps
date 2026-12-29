---
title: USB
sub: Hosts, devices, descriptors and the hub inside the Zero
kit: a flash drive, a USB keyboard or webcam
apps: usbcheck, terminal
see: hid-attacks, microcontrollers, the-zero
facts:
  USB 1.0: January 1996; 1.5 and 12 Mbit/s
  USB 2.0: April 2000; 480 Mbit/s
  USB 3.0: 2008; 5 Gbit/s on extra wires
  Devices: up to 127 per host controller
  The Zero: one USB 2.0 link, internal hub
---
The Universal Serial Bus replaced a drawer of connectors: serial and parallel ports, keyboard and mouse sockets, game ports. Seven companies, Compaq, DEC, IBM, Intel, Microsoft, NEC and Nortel, began the work in the mid-1990s, and version 1.0 was published in January 1996. The design is strictly lopsided. A host controller schedules every transfer, and a device speaks only when the host asks it to.

## Enumeration

A device announces itself electrically before it says anything. A full-speed device pulls its D+ line up through a resistor, a low-speed device pulls D−, and the hub reports the change to the host. The host resets the port and talks to the new device at address 0, on endpoint 0, the control channel every device must have. It asks for the device descriptor, assigns an address from 1 to 127, reads the rest of the descriptors, and selects a configuration. The operating system then looks for a driver for each part of the device. The whole exchange, called enumeration, takes a fraction of a second.

## Descriptors and classes

The device descriptor carries a vendor ID, assigned by the USB Implementers Forum, a product ID chosen by the vendor, and optional strings for the maker, product and serial number. Below it, a configuration holds one or more interfaces, and each interface holds endpoints, the one-way channels that data actually flows through.

Each interface declares a class, a number that tells the host which generic driver can run it. That is why a keyboard needs no driver disc.

- 0x03, HID: keyboards, mice, game pads, and the buttons on a headset.
- 0x08, mass storage: flash drives, card readers, disks.
- 0x02 and 0x0A, communications: CDC-ACM serial ports, which Linux names `/dev/ttyACM0`, used by many microcontroller boards and by the PN532Killer.
- 0x0E, video: UVC webcams, USB microscopes, thermal cameras.
- 0x01 audio, 0x09 hub, and 0xFF vendor-specific, which needs its own driver. The Alfa Wi-Fi adapter and the RTL-SDR are 0xFF.

A device may present several interfaces at once, a composite device: a webcam with a microphone has video and audio interfaces, and nothing in the protocol stops a flash drive from also presenting a keyboard.

Endpoints come in four transfer types. Control is for setup. Bulk moves large amounts, checked and resent on error, with no promise about timing; storage uses it. Interrupt endpoints, used by keyboards and mice, are not interrupts at all: the host polls them at a fixed interval. Isochronous endpoints get reserved bandwidth and no retries, which suits audio and video, where a late sample is worthless.

## Speeds and the Zero's hub

USB 1.x defined low speed at 1.5 Mbit/s and full speed at 12 Mbit/s. USB 2.0, in April 2000, added high speed at 480 Mbit/s, and USB 3.0 in 2008 added SuperSpeed at 5 Gbit/s over a second set of wires in the cable. A high-speed device starts out at full speed and upgrades after a short electrical handshake called the chirp. Every device behind a hub shares the hub's one link upstream.

The Zero's processor has a single USB controller, a Synopsys DesignWare core that Linux drives as `dwc2`. On the Zero it feeds an internal four-port hub from Genesys Logic, and the USB-A socket, the peripheral USB-C port and the built-in Ethernet adapter all hang off that hub. Everything therefore shares one 480 Mbit/s link, including the USB-A socket, which has a USB 3.0 shape but USB 2.0 wiring. A logic analyzer streaming 24 MB/s takes about 40 percent of it. Power is the other limit. A Wi-Fi adapter and a software radio together can draw more current than the Zero's ports supply, and a powered hub is the usual answer.

The same controller can also act as a device instead of a host. A physical switch on the Zero selects which, and the next chapter uses it.

## Try it

1. Open **terminal** and run `lsusb -t`. The tree has the root hub on `dwc2` at 480M, the internal `hub/4p` below it, and one device on port 1: `Class=Vendor Specific Class, Driver=r8152`, the built-in Ethernet adapter.
2. Plug a flash drive into the USB-A socket and run it again. A new line shows `Class=Mass Storage, Driver=usb-storage`, with the speed the drive negotiated.
3. Open `usbcheck` and press `space` to start watching. Each device appears with a judgment. Select the flash drive and press `enter`: the detail screen shows vendor, the `vid:pid` pair, and `interfaces: storage`.
4. Plug in a USB keyboard. `usbcheck` lists it as `blocked`. The Zero runs usbguard with a policy that refuses any device with a HID interface; the next chapter explains why.
5. Press `v` for the raw device list. Compare the IDs with `lsusb`, which prints the same pairs with names from its own database.

For the full set of descriptors of one device, run `sudo lsusb -v -d` followed by its `vid:pid`.

Plug a Cardputer ADV into the USB-A socket and run `lsusb -v -d 303a:1001`. The ESP32-S3's built-in USB block lists interfaces for a CDC-ACM serial port, which becomes `/dev/ttyACM0`, and a vendor-specific interface that carries JTAG debugging for the chip. One cable gives both a console and a debugger.
