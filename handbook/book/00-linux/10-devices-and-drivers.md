---
title: Devices and drivers
sub: /dev, /sys, kernel modules, udev and the device tree
apps: terminal, usbcheck, devices
see: usb, i2c, how-sdr-works, privileges
facts:
  Device node: a file in /dev, char (c) or block (b)
  sysfs: /sys, the kernel's device model as files
  Modules: lsmod, modinfo, modprobe
  Rules: /etc/udev/rules.d/*.rules
  Pi overlays: dtoverlay= in /boot/firmware/config.txt
  GPIO: /dev/gpiochipN through libgpiod
---
Unix programs reach hardware through files. A serial port, an SD card, an I²C bus and the random number generator all appear as entries under `/dev`, and a program opens, reads and writes them with the same calls it uses on a text file. Behind each entry sits a driver in the kernel that turns those reads and writes into register accesses on a real chip. Most hardware trouble on a Linux machine, and a fair share of its attack surface, lives in the space between the file and the driver.

## Device files

`ls -l` marks a device with a `c` or a `b` where an ordinary file has a dash. A *character device* moves a stream of bytes, like a serial port or a keyboard. A *block device* holds fixed-size blocks that can be read in any order, like a disk or a memory card. Where a file shows its size, a device shows two numbers: the *major* picks the driver and the *minor* picks the unit.

```
$ ls -l /dev/mmcblk0
brw-rw---- 1 root disk 179, 0 ...
$ ls -l /dev/ttyS0
crw-rw---- 1 root dialout 4, 64 ...
```

Major 179 is the MMC driver behind the SD card. The group decides access: whoever is in `dialout` can talk to the serial port, and whoever is in `disk` can read and rewrite the raw card, which makes `disk` membership as good as root. Modern kernels create these nodes themselves in a memory filesystem called devtmpfs; udev, described below, then fixes their owners and adds friendly symlinks.

`/sys` is the other half. Since Linux 2.6 the kernel has exported its model of every device there, as directories of small text files, one per attribute. Reading the SoC temperature is one `cat`, in thousandths of a degree:

```
$ cat /sys/class/thermal/\
thermal_zone0/temp
49388
```

## Kernel modules

A driver is either built into the kernel or shipped as a *module*, a `.ko` file under `/lib/modules/`, loaded when needed. `lsmod` lists what is loaded and `modinfo` describes a module, including the device IDs it claims. When a device appears, the kernel announces a *modalias* string built from its IDs; udev hands it to `modprobe`, which loads every module whose alias matches.

The match sometimes picks the wrong driver. The RTL2832U chip in cheap SDR dongles was designed for DVB-T television, and the kernel's TV driver, `dvb_usb_rtl28xxu`, claims it on sight. The SDR library needs the raw USB interface, finds it taken, and gives up:

```
$ rtl_test
Found 1 device(s):
  0:  Realtek, RTL2838UHIDIR, ...
usb_claim_interface error -6
Failed to open rtlsdr device #0.
```

`sudo modprobe -r dvb_usb_rtl28xxu` unloads it until the next plug-in. A file in `/etc/modprobe.d/` makes the change permanent:

```
# /etc/modprobe.d/rtl-sdr.conf
blacklist dvb_usb_rtl28xxu
```

`blacklist` only stops loading by alias; an explicit `modprobe` still works. The line `install dvb_usb_rtl28xxu /bin/false` blocks it outright. Hardening guides use the same mechanism against drivers for buses a machine never uses, because a module runs with full kernel privilege, and a bug in an obscure USB driver can be reached by anyone able to plug something in. Setting the sysctl `kernel.modules_disabled=1` after boot refuses all further loading until the next restart.

## udev rules

Greg Kroah-Hartman wrote udev in 2003 to replace devfs, which named devices inside the kernel, had races nobody could fix, and was finally removed in Linux 2.6.18 in 2006. udev receives the kernel's events for every device that appears or leaves and applies rules from `/usr/lib/udev/rules.d/` and `/etc/udev/rules.d/`, in file-name order. A rule is a line of match keys (`==`) followed by assignments (`=`, `+=`). This one hands any RTL-SDR to the `plugdev` group so the SDR tools work without root:

```
SUBSYSTEMS=="usb", \
  ATTRS{idVendor}=="0bda", \
  ATTRS{idProduct}=="2838", \
  MODE="0660", GROUP="plugdev"
```

`udevadm info -a /dev/ttyACM0` prints every attribute available to match on, and `udevadm monitor` shows events live. Rules run as root and can launch programs with `RUN+=`, so a rules directory writable by an ordinary user is a root shell waiting to happen.

## Device tree and GPIO

USB and PCI devices announce themselves. A sensor soldered to an I²C bus does not, so on ARM boards the kernel is handed a *device tree*: a compiled description of the buses and what hangs off them. ARM Linux adopted it from the Open Firmware standard of PowerPC Macs and Sun workstations after Linus Torvalds complained in 2011 about the flood of per-board C files in the ARM tree. On a Raspberry Pi the firmware patches the base tree with *overlays* listed in `config.txt` before the kernel starts:

```
# /boot/firmware/config.txt
dtparam=i2c_arm=on
dtparam=spi=on
dtoverlay=w1-gpio,gpiopin=4
dtoverlay=gpio-ir,gpio_pin=13
```

After a reboot the first two lines give `/dev/i2c-1` and the `spidev` nodes, the third a 1-Wire bus on which a DS18B20 thermometer appears under `/sys/bus/w1/devices/` as `28-` and its serial, and the fourth an infrared receiver as a `/dev/lirc` node.

Single pins are driven from userspace through `/dev/gpiochipN` and the libgpiod tools. The older `/sys/class/gpio` interface has been deprecated since Linux 4.8.

```
$ gpiodetect
gpiochip0 [pinctrl-bcm2835] (54 ...)
gpiochip2 [m5ioe1] (14 lines)
$ gpioget -c 0 17
"17"=inactive
```

`gpioinfo` lists every line with its name, direction and *consumer*, the driver holding it; a held line cannot be grabbed by a script. `gpioset -c 0 17=1` drives a line high and keeps holding it until stopped. Raspberry Pi pins run at 3.3 V and are not 5 V tolerant.

`dmesg -w` follows the kernel's log as a device is plugged in:

```
usb 1-1.2: new high-speed USB
  device number 5 using dwc2
usb 1-1.2: New USB device found,
  idVendor=0bda, idProduct=2838
```

A stick that should be storage but also logs `input:` and `Keyboard` is a keyboard, whatever its label says.

## Try it

Open `terminal`.

1. Run `ls -l /dev/i2c-* /dev/gpiochip*`. Each is a `c` device whose group is `i2c` or `plugdev`, the groups `id` lists for the account.
2. Run `cat /etc/modprobe.d/*.conf`. The DVB television driver is blacklisted so the SDR tools can claim the dongle.
3. Run `gpiodetect`, then `gpioinfo -c 0 | less`. Lines with a `consumer=` are held by kernel drivers.
4. Run `grep dt /boot/firmware/config.txt` and match each overlay to the hardware it switches on, such as `gpio-ir` on pin 13.
5. Run `dmesg -w` and plug in any USB device. Note the `idVendor` and `idProduct`, stop with Ctrl then C, then open `usbcheck`, press `space` to watch and `enter` on the device: the IDs match, and the interface list says whether it also claims to be a keyboard.

As an extension, compare the **ONBOARD** list in `devices` with `ls /sys/bus/i2c/devices`: each chip the board's device tree declares has an entry named for its bus and address.
