---
title: SPI
sub: The fast bus behind radios, screens and flash memory
kit: CC1101 cap or LoRa-1262 cap
apps: devices, terminal
see: i2c, flash-chips, sub-ghz-remotes
facts:
  Wires: SCK, COPI, CIPO, one CS per chip
  Modes: 0–3, clock polarity and phase
  Speed: no fixed limit; 1–50 MHz typical
  Origin: Motorola, 1980s
  On the Zero: /dev/spidev0.1 and 0.2
---
SPI, the serial peripheral interface, is the bus for chips that need more speed than I²C can give or that move data in bulk: flash memory, SD cards, displays, analogue-to-digital converters and radio transceivers. Motorola introduced it on its microcontrollers in the 1980s. It was never formally standardised, so every datasheet describes its own variant, and nearly all of them agree.

## Four wires, no addresses

The controller drives a clock, SCK. Data leaves the controller on one line, called MOSI in older datasheets and COPI (controller out, peripheral in) in newer ones, and returns on another, MISO or CIPO. Each peripheral also has its own chip-select line, CS, which is active low: a chip ignores the bus completely unless its CS is pulled low. Selecting a chip is the addressing.

The lines are push-pull, driven hard in both directions, so SPI needs no pull-ups and runs far faster than I²C. There is also no acknowledge. The controller has no way to tell whether a chip is listening except by what comes back, and an empty socket reads as a steady stream of 0xFF or 0x00.

SPI is full duplex. Each clock pulse moves one bit out and one bit in, as if the controller's shift register and the peripheral's were joined in a ring. To read anything, the controller has to send something, usually filler bytes. Some chips put the return direction to use during commands: while the controller sends a CC1101 its command byte, the radio sends back a status byte with its current state, so every transaction also reports what the chip is doing.

## Clock modes

Two settings describe the clock. CPOL is the level the clock rests at between transfers; CPHA says whether data is sampled on the first edge of each clock pulse or the second. The four combinations are numbered 0 to 3:

```
mode CPOL CPHA  rests  samples on
 0    0    0    low    rising edge
 1    0    1    low    falling edge
 2    1    0    high   falling edge
 3    1    1    high   rising edge
```

Mode 0 is the most common, and many chips accept 0 or 3. A wrong mode usually gives data shifted by one bit or garbage. Chips with different modes can share a bus, because the controller sets the mode for each transfer. The CC1101 radio and the ST25R3916 NFC reader sit on the same cap for the Zero, and the first uses mode 0 while the second uses mode 1.

## Why radios and screens use it

A screen of 320 × 170 pixels at two bytes a pixel holds 108,800 bytes. Over I²C at 400 kHz, with nine clock cycles per byte, one frame would take about two and a half seconds. Over SPI at 40 MHz it takes about 22 ms. Small colour display controllers such as the ST7789 accept pixels over SPI for this reason.

Radio chips need the speed less than the simplicity. A transceiver like the CC1101 or the Semtech SX1262 is a set of registers and a packet buffer, and SPI fills the buffer, sets the frequency and reads the signal strength with a few bytes each. Extra wires beside the bus carry what SPI cannot: interrupt lines that signal a received packet (GDO0 on the CC1101, DIO1 on the SX1262), and on the SX1262 a BUSY line that stays high while the chip processes a command and must be low before the next one is sent.

## The EXT header

The Zero's caps sit on SPI bus 0: SCK, MOSI and MISO on GPIO11, 10 and 9. Linux names each combination of bus and chip select as a device file, so the hardware chip select CS1 on GPIO7 gives `/dev/spidev0.1`. A boot overlay adds a second select on GPIO22, which appears as `/dev/spidev0.2` and is used by the NFC chip on the CC1101 and NFC cap. The LoRa-1262 cap uses CS1 for its SX1262 and wants GPIO22 for BUSY, so the Zero boots in either an NFC mode or a LoRa mode, switched with `cp0-cap-mode`.

Caps designed for the ESP32-based Cardputer ADV sometimes wire a chip select to a pin the Zero does not have. A chip select can also be made in software, by toggling any free GPIO low around each transfer. That is how the Zero reaches both radios on the third-party Hydra cap: its nRF24 is selected on GPIO22 and its CC1101 on GPIO14.

## Try it

Swap caps only with the Zero powered off.

1. Fit the CC1101 cap or the LoRa-1262 cap and boot. Open **terminal** and run `ls /dev/spidev*`. `spidev0.1` is always there; `spidev0.2` appears when the Zero is in NFC mode.
2. Run `pinctrl get 7-11,22`. GPIO9, 10 and 11 show the alternate functions SPI0_MISO, SPI0_MOSI and SPI0_SCLK. GPIO7 shows as an ordinary output held `hi`: the kernel drives chip select as a plain GPIO, pulled low only for the length of a transfer.
3. Open `devices` and scroll to the caps section. With the M5 CC1101 cap fitted, the CC1101 is listed as present only after it answers a read of its VERSION register with 0x14, the value every healthy CC1101 returns. An empty square means no answer, which over SPI looks the same as a missing chip.
4. With the LoRa cap fitted, the caps line notes that meshtasticd is using it. Only one program can drive a chip at a time, so `devices` skips the CC1101 probe while the LoRa daemon holds the bus.

Press `p` in `devices` to wake the NFC cap's chip and check that it answers over `spidev0.2`.
