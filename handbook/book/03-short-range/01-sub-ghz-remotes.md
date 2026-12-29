---
title: Sub-GHz remotes
sub: Garage doors, gates, doorbells and the codes they send
kit: CC1101 cap
apps: signals (an RTL-SDR adds the decode and scope screens)
see: modulation, ism-bands, rtl-433
facts:
  Bands: 315 MHz, 433.92 MHz (Americas, Asia); 433.92, 868 MHz (Europe)
  Modulation: OOK, sometimes 2-FSK
  Bit rate: about 1–5 kbit/s
  Range: 20–100 m, more with line of sight
  Code: fixed (12–24 bits) or rolling (66 bits)
---
A garage remote is one of the simplest digital radios in common use. Pressing the button powers a small oscillator, usually at 315 or 433.92 MHz, and a cheap encoder chip switches that carrier on and off in a fixed pattern. The receiver in the opener listens for the pattern, compares it with the codes it has learned, and closes a relay if one matches. The whole exchange takes about a tenth of a second.

## On-off keying

The modulation is called on-off keying, or OOK: the carrier is either present or absent. Data is carried in the length of the pulses and the gaps between them. A widely copied scheme from the PT2262 encoder sends each bit as a pair of pulses, with a short pulse followed by a long gap meaning 0 and a long pulse followed by a short gap meaning 1. A long silence before the first bit marks the start of a frame, and the frame is repeated as long as the button is held.

![OOK: the carrier switches on and off; the pulse widths carry the bits](ook.png)

OOK is cheap to build and easy to receive, which is why it survived for decades. It is also easy to interfere with, since any burst of energy on the same frequency looks like a pulse. Devices that need more reliability, such as weather stations and tyre pressure sensors, often use frequency-shift keying instead, where the carrier moves between two nearby frequencies to signal 0 and 1.

## Fixed codes

The first generation of remotes sent the same code on every press. On older gate openers the code was set with a row of eight to twelve DIP switches inside the remote and a matching row in the receiver. The PT2262 allows 3^12 combinations, a little over 531,000; the EV1527, common in doorbells and alarm sensors, burns a 20-bit serial number into each chip at the factory and adds four bits for the buttons.

A fixed code has no secret beyond the code itself. Anyone who records the burst and plays it back is indistinguishable from the remote. The same weakness makes fixed codes convenient for home automation, where a hub such as Home Assistant learns a doorbell or a door sensor simply by listening to it.

## Rolling codes

Rolling codes, also called hopping codes, were introduced to stop replay. The best-known design is KeeLoq, sold by Microchip in its HCS-series encoders from the mid-1990s and used for years by car makers and garage companies. Each press sends 66 bits: a 28-bit serial number, the button bits, and a 32-bit block encrypted with a key shared between the remote and the receiver. Inside the encrypted block is a counter that goes up by one on every press.

The receiver decrypts the block and accepts it only if the counter is ahead of the last one it saw, by no more than a set window. A recorded code has already been used, so playing it back does nothing. The window exists because buttons get pressed out of range: a remote pressed twenty times in a pocket is still accepted on the twenty-first.

> In 2015 Samy Kamkar showed a device called RollJam that defeats this check. It jams the receiver while recording the first press, then jams and records the second press while replaying the first. The owner's door opens normally, and the attacker is left holding an unused code.

KeeLoq itself has been broken in the laboratory. Researchers at Ruhr University Bochum recovered manufacturer keys in 2008 by measuring the power use of the chip while it encrypted. Newer systems use longer counters, AES and, on many cars, a two-way exchange in which the car sends a challenge that the key must answer.

## What a receiver hears

The 433 MHz band is busy. A few minutes with a receiver in a residential area usually picks up outdoor thermometers reporting every 30 to 60 seconds, tyre pressure sensors from passing cars, and the occasional doorbell or gate. Each of these has its own pulse pattern, and tools such as rtl_433 identify several hundred models from timing alone.

## Try it

Start `signals` with the CC1101 cap fitted. The first screen is the menu; open **frequency analyzer**.

1. Hold the button on a remote you own, such as a garage opener, a doorbell button or a cheap RF light switch, about half a metre from the Zero. One of the four bands lights up and its peak tick jumps.
2. Press `enter` on that band to capture. Press the remote again. The capture screen draws the burst as a waveform: tall blocks where the carrier was on, flat line where it was off.
3. Press `v` to see the raw pulse timings. Count the short and long pulses in one frame and compare the result with the PT2262 description above. Holding the button longer gives more repeats of the same frame.
4. Save it with `enter`. Capture the same button a second time and compare the two. A fixed-code remote produces identical timings; a rolling-code remote changes in the first half of the frame, just after the preamble, where the encrypted block is sent, while the serial number at the end stays the same.

With an RTL-SDR plugged in as well, the **decode** screen names many devices outright. Leave it running on 433.92 MHz for ten minutes and note how many different sensors in the area report in.

On a Cardputer ADV running Bruce with a CC1101 module, **RF**, then **Scan/copy**, listens across the common frequencies, reports the one it finds and decodes the burst: protocol, bit count and key, with a flag when the code is an encrypted rolling one. Captures are saved in the Flipper `.sub` format, so either kind of tool can open them.

Replay transmits. Use it only on equipment you own, and keep in mind that replaying a rolling code can push the receiver's counter out of step with the real remote.
