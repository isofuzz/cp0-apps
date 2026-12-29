---
title: HID attacks
sub: Keystroke injection, BadUSB, and the Zero as a keyboard
kit: USB-C cable and a computer you own
apps: badusb, badbt
see: usb, ble, passwords-hashes
facts:
  HID class: 0x03; boot keyboard report 8 bytes
  Ducky: Hak5 USB Rubber Ducky, 2010
  BadUSB: SRLabs, Black Hat USA 2014
  Defence: allow-lists such as USBGuard
  The Zero: USB-SW on Slave, right USB-C
---
A computer accepts typing from any keyboard plugged into it, without asking. There is a practical reason: a new keyboard cannot be asked to confirm itself, because the answer would have to be typed on it. So operating systems load the HID driver for anything that declares itself a keyboard, and its keystrokes go wherever the focus is, the same as from the keyboard on the desk.

## The boot keyboard

The HID class, for human interface devices, describes its data with a report descriptor, a small table that says what each byte of a report means. To keep BIOS setup screens simple, the specification also defines a fixed boot-protocol keyboard that sends 8-byte reports. The first byte holds eight modifier bits (left and right Ctrl, Shift, Alt and GUI), the second is reserved, and the remaining six list the keys currently held down. A report of all zeros means every key is released. Typing a lowercase a is two reports: one with key code 0x04, then an empty one.

Key codes name positions, not letters. Code 0x04 is the key labelled A on a US keyboard, and the host translates it through whatever layout it has configured. A script written for a US layout and typed into a machine set to German comes out with y and z swapped.

## Rubber Ducky and BadUSB

Hak5 introduced the USB Rubber Ducky in 2010: a microcontroller in a flash-drive case that enumerates as a keyboard and types a stored script. The script language, DuckyScript, is a list of keystrokes and pauses (`STRING` for text, `ENTER`, `GUI r`, `DELAY 500`). A typical script opens the Run dialog and types a command, compressing minutes of work at someone else's keyboard into a few seconds.

In 2014 Karsten Nohl, Sascha Krißler and Jakob Lell of Security Research Labs showed at Black Hat USA that the controller chips inside ordinary flash drives could be reprogrammed over USB. A stock drive with altered firmware could add a keyboard interface, or change files as they were copied. They called it BadUSB. The trouble was that a computer has no way to read what firmware a device runs, and the controllers accepted unsigned updates. Two months later Adam Caudill and Brandon Wilson published working code for a common controller, the Phison 2251-03, at DerbyCon.

The same idea has since been built into cables and adapters with hidden keyboards inside. To the host each is just a composite USB device, the same as a headset with volume buttons.

## Defences

Locking the screen limits what typed commands can do, but a keyboard can still type into a login field. Stronger defences decide which devices may bind a driver at all. On Linux, USBGuard holds a policy that allows or blocks devices by vendor and product ID, serial number and interface class. Windows has Group Policy rules for device installation. IDs can be copied by any device that wants to impersonate another, so an allow-list by ID keeps out casual attacks, not determined ones.

The Zero runs USBGuard with a policy that blocks every device that presents a HID interface and allows everything else. Its own keyboard is not a USB device: it is a TCA8418 controller on the I²C bus, so the lock costs nothing. A blocked device the owner trusts can be added with `usbcheck`.

## The Zero as a keyboard

The Zero's USB controller can be a device as well as a host. A small switch on the left edge, USB-SW, selects which. In the Host position the controller feeds the internal hub. In Slave it is wired straight to the right-hand USB-C port, and the hub, the USB-A socket, the other USB-C port and Ethernet go dark until it is switched back. Wi-Fi and Bluetooth are separate from USB and keep working. Software cannot read the switch position, and a change takes effect after a reboot.

In Slave mode Linux can build a USB device in software through its gadget framework. `badusb` creates a single HID function using the boot keyboard protocol, under the Linux Foundation's vendor ID, 0x1d6b, and product ID 0x0104, the generic ID for a multifunction composite gadget. The target computer sees an ordinary keyboard.

`badbt` does the same over Bluetooth LE. It advertises as a keyboard named cardputer-zero, and the target has to pair with it from its own Bluetooth settings first. That pairing is a consent step the wired route does not have.

## Try it

Only use a computer you own. Typing into someone else's machine is the same as using their keyboard without asking.

1. Set USB-SW to Slave and reboot the Zero. Connect the right-hand USB-C port to the computer, and open a text editor there with the cursor in an empty document.
2. Open `badusb` and press `space`. Choose **say hello** and press `enter`. The preview lists each parsed step; press `v` to read the raw script.
3. Press `space` to reach the confirm screen. Its status line reads `host attached` once the computer has enumerated the keyboard; `waiting for host` points to the switch or the cable. Press `space` to arm and send. The line appears in the editor.
4. On the computer, list USB devices (`lsusb` on Linux, System Information on macOS). A new device with ID 1d6b:0104 is there. macOS may open its Keyboard Setup Assistant to work out the layout; no system asked whether to trust the device.
5. Set USB-SW back to Host and reboot to get the USB ports and Ethernet back.

With `badbt` and a phone or tablet, the same script runs over Bluetooth, but only after the pairing prompt on the target is accepted.
