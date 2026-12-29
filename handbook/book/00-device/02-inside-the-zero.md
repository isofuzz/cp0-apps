---
title: Inside the Zero
sub: Every chip on the board and the bus that reaches it
apps: terminal, devices, status
see: the-zero, i2c, spi, usb
facts:
  Screen: ST7789V3, 320×170, SPI up to 60 MHz
  Keyboard: 46 keys, TCA8418 scanner at 0x34
  Battery: 3.7 V, 1750 mAh, BQ27220 gauge
  Wireless: CYW43439, 2.4 GHz Wi-Fi 4, BT 5.2
  USB hub: Genesys GL852G, 4 ports, USB 2.0
  Expansion: EXT 14-pin, Grove 4-pin
---
A processor on its own does nothing visible. Every other part of the Zero reaches it through one of a handful of buses, the shared wires and protocols over which chips exchange data, and the bus a part uses follows from how fast it must be and how many pins it can spare.

![Which bus from the processor reaches which part](inside-the-zero-buses.png)

## Power and the card

The battery is a 3.7 V lithium cell of 1750 mAh with a temperature sensor beside it. It charges from the right-hand USB-C port, which M5Stack recommends feeding with 5 V at 2 A. A BQ27220 fuel gauge from Texas Instruments measures the current flowing in and out through a small sense resistor and adds it up over time, a method called coulomb counting. It reports charge, voltage, current and temperature over I2C, and Linux shows them under `/sys/class/power_supply/bq27220-0`.

The 5 V supplies to the Grove port and the EXT header are switched, and both start off. An M5IOE1, M5Stack's own input-output expander at I2C address 0x4F, holds those switches along with the screen's reset and backlight and the reset line shared by the keyboard controller and the USB hub. The system itself lives on the microSD card, reached over the processor's SD interface.

## Screen and keyboard

The display is a 1.9-inch panel driven by an ST7789V3 controller with its own frame memory. The processor sends 16-bit pixels over SPI, a four-wire bus with a clock, a line each way and a chip-select, plus a data/command pin that tells the controller whether a byte is a pixel or an instruction. One full frame of 320 by 170 pixels is 870,400 bits, just under 15 ms at the 60 MHz the device tree allows. A tearing-effect line from the panel marks each refresh, so a new frame does not land half on one and half on the next.

The 46 keys sit where row wires cross column wires. A key matrix controller drives one row at a time and reads which columns follow it; a pressed key joins its row to its column. The TCA8418 does this scanning itself, for up to 8 rows by 10 columns, filters out contact bounce and queues up to ten key events in a small buffer. It then pulls an interrupt line low. The Linux driver reads the queue over I2C, turns each row and column into a key code from a table in the device tree, and reports it through the input subsystem as `/dev/input/event*`, the same path a USB keyboard takes. The keyboard is not a USB device, so a rule that blocks USB keyboards leaves it working.

## The I2C chips

Most of the slow parts share I2C1, a two-wire bus that Philips designed in 1982 to link the chips inside a television, on which each chip answers to a 7-bit address. Besides the keyboard (0x34), the gauge (0x55) and the expander, it carries the ES8389 audio codec (0x10), an Epson RX8130CE real-time clock (0x32, seen as `/dev/rtc0`) and a Bosch BMI270 motion sensor (0x68). The codec takes only its settings over I2C; the sound itself runs over I2S, a separate serial bus for audio samples, to an AW8737A amplifier and a 1 W speaker, the MEMS microphone and a four-pole 3.5 mm jack.

The BMI270 holds a three-axis accelerometer and gyroscope. The BMM150 magnetometer sits behind it, on the BMI270's own auxiliary bus, so the processor never addresses it directly. Linux presents both through its industrial-I/O subsystem, as it does the expander, rather than as plain I2C devices.

Two parts skip I2C for their data. The Sony IMX219 camera, 3280 by 2464 pixels, sends images over the CSI camera interface to the image processor in the VideoCore, with its own small I2C bus for settings. The infrared LED and receiver sit on plain GPIO pins 12 and 13. One kernel driver switches the LED at 38 kHz in software; the receiver module strips the carrier itself, and the other driver timestamps each edge. They appear as `/dev/lirc0` and `/dev/lirc1`.

## USB and the edges

The processor has one USB 2.0 controller. In normal use it feeds a Genesys GL852G hub, whose four ports go to the USB-A socket, the left USB-C socket, two pins on the EXT header and an SR9900A chip that provides the 100 Mbit Ethernet port. Every port is therefore USB 2.0, whatever its connector looks like. A slide switch on the left side can instead connect the processor straight to the right-hand USB-C port, making the Zero a USB device for another computer; the hub and Ethernet go dark until the switch returns.

Wi-Fi and Bluetooth come from a CYW43439, the same chip as on the Raspberry Pi Pico W, attached over SDIO, a form of the SD-card bus. It works only at 2.4 GHz.

The EXT header has 14 pins at 2.54 mm: 5 V in and out, ground, I2C1, SPI0 with its second chip-select, a UART, GPIO22 and the two USB pins, which can also become GPIO 23 and 26. The Grove port has four pins whose two signals are either the UART or I2C1, chosen by GPIO 4, so an I2C sensor plugged into it is invisible until the port is switched.

## Try it

Open the `terminal` app.

1. Run `lsusb -t`. The root is the `dwc2` controller, the four-port hub hangs from it, and the Ethernet chip (`r8152` driver) is one of the hub's children, all at `480M`.
2. Run `i2cdetect -l`, then `grep . /sys/bus/i2c/devices/*/name`. Bus 1 carries the codec, clock, keyboard, expander, gauge and motion sensor under their driver names; bus 10 carries the camera.
3. Run `grep . /sys/bus/iio/devices/*/name`. The magnetometer, missing from step 2, appears here beside the BMI270.
4. Run `ls /dev/spidev* /dev/lirc* /dev/rtc0 /dev/fb0`. The screen holds SPI chip-select 0 through its driver, so only the cap's select lines are open to programs.
5. Open `status` and press `1`. The power page shows watts, milliamps and volts, read from the gauge every three seconds.
6. Open `devices`. Its **ONBOARD** group is the list from step 2 with names; **CAPS** shows which SPI nodes exist.
