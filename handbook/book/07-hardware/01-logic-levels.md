---
title: Logic levels
sub: What counts as a one, and why 5 V kills a Pi pin
apps: terminal
see: the-zero, uart, i2c
facts:
  TTL input: 0 below 0.8 V, 1 above 2.0 V
  Pi input: 0 below 0.9 V, 1 above 1.6 V
  Pi pins: 3.3 V, not 5 V tolerant
  Pi pulls: 50–65 kΩ, set per pin
  Pi drive: 2–16 mA a pin, 50 mA in total
---
A digital signal is a voltage that two chips have agreed to read as a number. Every logic family publishes two thresholds for its inputs: a voltage below which the input reads 0, and a higher one above which it reads 1. Between them lies a band where the result is not guaranteed. A clean signal crosses that band quickly and never rests in it.

## TTL and CMOS

The oldest convention still in daily use comes from transistor-transistor logic, the 7400-series chips that filled circuit boards in the 1970s. TTL runs from 5 V. Its inputs read anything under 0.8 V as 0 and anything over 2.0 V as 1, and its outputs promise at least 2.4 V for a 1 and at most 0.4 V for a 0. The 0.4 V of slack on each side is the noise margin, the amount of interference a wire can pick up before a 1 is mistaken for a 0.

CMOS logic, built from pairs of complementary MOSFETs, draws almost no current while it is not switching, and it took over as chips grew denser. Classic 5 V CMOS set its thresholds as fractions of the supply, roughly 30 and 70 percent. As supplies fell to 3.3 V, then 1.8 V and lower, the thresholds fell with them. The processor in the Zero runs its pins at 3.3 V and reads anything above 1.6 V as a 1.

So a 3.3 V output can drive a 5 V TTL input with room to spare: 3.3 V is well above 2.0 V. The trouble is the other direction.

![Input thresholds of 5 V TTL and of a Raspberry Pi pin](logic-levels-thresholds.png)

## Why 5 V kills a pin

Inside nearly every input pin sit two protection diodes, one to ground and one to the chip's own supply rail. They exist to clip short static discharges. When a 5 V signal reaches a 3.3 V pin, the upper diode conducts, and current flows from the 5 V source through the pin and into the 3.3 V rail with nothing to limit it. The result, depending on how much current the source can supply, ranges from a warm chip to a dead pin or a dead processor. Raspberry Pi's documentation states it plainly: the GPIO pins are not 5 V tolerant.

The usual fixes are a resistor divider for a slow signal going one way, or a level shifter, a small chip or transistor circuit that translates between two voltages. The Tigard, a tool for this kind of work, has a switch that sets its pins to 1.8, 3.3 or 5 V, or to whatever voltage the target board supplies.

## Pull-ups and open drain

An input connected to nothing does not read 0. It floats, collecting charge from nearby traces and fingers, and reads whatever it drifts to. A pull-up resistor, a few kilohms to a few tens of kilohms to the supply, gives the line a defined idle level that any real output can overpower. The Zero's processor has a pull-up and a pull-down on every GPIO, 50 to 65 kΩ, switched on or off by a register.

A push-pull output drives the line both ways, with one transistor to the supply for a 1 and another to ground for a 0. An open-drain output keeps only the lower transistor. It can pull the line to 0 or let go, and a pull-up resistor supplies the 1. Two open-drain outputs on one wire cannot fight: if either pulls low, the wire is low. This arrangement, called wired-AND, lets a dozen chips share the two wires of an I²C bus, or a single interrupt line.

## The Zero's pins

The Zero is built around a Raspberry Pi CM0, which uses the same RP3A0 package as the Pi Zero 2 W. Its GPIO lines are numbered GPIO0 to GPIO27, after Broadcom's naming, and each can be a plain input, a plain output, or one of several alternate functions chosen by a register. GPIO2 and 3 are the I²C bus that reaches the onboard chips and the Grove port. GPIO9, 10 and 11 are the SPI bus to the EXT header where caps sit. GPIO14 and 15 are a UART, and GPIO12 and 13 drive the infrared LED and read the infrared receiver.

Linux shows the state of every pin with `pinctrl`: the function (`ip` input, `op` output, `a0` to `a5` alternate), the level read back, and the function's name. Where a pull setting would appear it prints `--`. On this generation of Broadcom chip the pull configuration can be written but not read back.

## Try it

`pinctrl get` only reads. Leave `pinctrl set` alone: it writes straight to the pin registers, underneath any driver that owns the pin.

1. Open **terminal** and run `pinctrl get 2-4,12-15`. GPIO2 and 3 show `a0` with the names SDA1 and SCL1, and both read `hi`: I²C lines idle high because of their pull-ups.
2. GPIO14 and 15 show `a5`, TXD1 and RXD1, also `hi`. A UART line idles high too, for a different reason covered in the next chapter.
3. GPIO4 shows `op` and `lo`. It is an output that switches the Grove port between UART and I²C. Run `cat /sys/class/leds/grove_fun/brightness` and compare: the same pin, exposed to Linux as an LED because it is a single on-off output.
4. Run `pinctrl poll 13`, point a TV remote at the Zero's infrared window and press a button. GPIO13 is the receiver's output. It idles high and is pulled low while the receiver hears a burst of infrared, so each press prints a run of `lo` and `hi` lines. Stop with `ctrl+c`.
