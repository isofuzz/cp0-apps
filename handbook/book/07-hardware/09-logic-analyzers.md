---
title: Logic analyzers
sub: Recording many digital lines at once, and decoding them
kit: Bitmagic Basic (FX2LP), a board that prints over serial
apps: logic, tigard
see: uart, i2c, spi
facts:
  Bitmagic: 8 channels, up to 24 MS/s
  Chip: Cypress FX2LP, firmware fx2lafw
  Sampling: 4–10 samples per shortest pulse
  Software: sigrok, sigrok-cli, PulseView
  Captures: .sr session files
---
A multimeter shows one voltage. An oscilloscope shows how a voltage changes over time, in detail, on one to four channels. A logic analyzer records many lines at once and reduces each to 0 or 1, on a shared time base. It cannot show a slow edge or ringing, but it can hold millions of samples across eight or more channels and pass them to software that turns edges into bytes.

## Sample rate

An analyzer checks every input at a fixed rate and records whether each is above or below a threshold. Anything that happens between two samples is lost. To see a clock at all needs at least two samples per cycle, and to place edges with any confidence needs four or more. Below that the record shows a different, slower signal that was never on the wire.

![A clock sampled 8 times per cycle, and 1.3 times per cycle](logic-analyzers-sampling.png)

Typical buses set the rate needed. A UART at 115200 baud has bits 8.68 µs long, so 1 million samples per second (1 MS/s) gives eight or nine samples a bit, enough to decode. I²C at 100 kHz is just as easy. SPI is harder: the Tigard clocks a flash chip at 15 MHz by default, and the Bitmagic's 24 MS/s gives fewer than two samples per cycle. To watch that traffic the clock has to be slowed first.

Capture length is the other limit. The Bitmagic is built on Cypress's FX2LP, a USB microcontroller with only a few kilobytes of buffer, so it streams every sample to the host as it is taken. Eight channels at 24 MS/s is 24 MB/s, a large share of the Zero's one USB 2.0 link. If the host falls behind, the capture stops. The `logic` app keeps a capture in memory and caps it at 4 million samples: about 0.17 s at 24 MS/s, or 4 s at 1 MS/s.

## Triggers

Recording blindly wastes that memory on silence. A trigger holds off the recording until a condition is met, typically a rising or falling edge on one channel. A UART line idles high, so its first start bit is a falling edge; an SPI transfer begins when chip select falls. Larger analyzers trigger on patterns across several channels or on a decoded byte, and keep a buffer from before the trigger. The `logic` app triggers on one edge of one channel.

## Decoders

A screen of square waves from a busy bus is hard to read by eye. A protocol decoder walks the edges the way a receiver would and labels what it finds: start bits, bytes, addresses, acknowledges, errors. The open-source sigrok project, begun in 2010 by Uwe Hermann and Bert Vermeulen, has more than a hundred decoders written in Python, and they stack: an I²C decoder can feed one for 24-series EEPROMs, which shows reads as memory addresses, and an SPI decoder can feed one for flash chips. sigrok also supplies `sigrok-cli` for the command line and PulseView for the desktop, and its session files, `.sr`, move between them.

The FX2LP keeps no program of its own. On every plug-in the host uploads firmware into its RAM, and sigrok wrote its own for the purpose, fx2lafw, so most of the cheap FX2-based analyzers sold under many names work with open software.

## Try it

A microcontroller board that prints over serial makes a good first target; any 3.3 V UART will do.

1. Plug the Bitmagic into the Zero and open `logic`. The `bitmagic` chip on the home screen fills in when the analyzer and its firmware are found.
2. Connect the analyzer's ground to the board's ground and channel D0 to the board's TX pin. On the home screen, set **rate** to 1 MHz and **length** to 1M samples with `left` and `right`, and **trigger** to d0 falling.
3. Choose **capture**. The app waits for the first start bit, records, and opens the waveform. The bottom line measures the selected channel: edges, frequency, duty cycle, shortest pulse and a baud estimate. Zoom with `i` and `o`; `e` jumps to the next edge.
4. Press `enter` to decode, choose **uart (d0)**, then the **auto** baud that the app guessed from the shortest pulse. The decoded text is listed line by line.
5. Set **rate** to 250 kHz and capture again. At about two samples per bit the decode starts to fail, as described above.

With the Bitmagic stacked on the Tigard's logic-analyzer header, set **pins** to the matching Tigard profile and turn on **watch** in `tigard` with `w`: each probe and scan is recorded and opens here.
