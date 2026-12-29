---
title: LoRa
sub: Chirps, spreading factors and the long-range trade
kit: Meshtastic node with USB (for example a Cardputer ADV with the Cap LoRa-1262)
apps: meshtastic command line
see: mesh-networks, decibels, ism-bands, sub-ghz-remotes
facts:
  Bands: 433, 868 MHz (EU); 902–928 MHz (Americas)
  Modulation: chirp spread spectrum
  Bit rate: about 0.3–22 kbit/s
  Chip: Semtech SX1262, up to +22 dBm
  Sensitivity: about −137 dBm (SF12, 125 kHz)
  Origin: Cycleo, Grenoble; Semtech since 2012
---
LoRa is a way of sending a few bytes a very long way on very little power. A soil probe in a field, a water meter in a basement or a short text from a hillside can cross several kilometres on a radio that draws about a tenth of an amp while it transmits and almost nothing while it waits. The price is speed: at its slowest setting a LoRa link moves fewer than 300 bits per second.

The name is short for long range. The modulation was developed by Cycleo, a small company in Grenoble, France, which the chipmaker Semtech bought in March 2012. Semtech holds the patents, makes most LoRa chips itself and licenses the design to a few others.

## Chirps

A chirp is a tone that sweeps steadily upward in frequency, from the bottom edge of the channel to the top. LoRa builds every symbol from one. A packet opens with a run of plain up-chirps, the preamble, which lets the receiver find the timing. Each data chirp then starts part-way up the band, rises to the top edge, jumps back down and finishes the sweep. The starting point is the value of the symbol.

![LoRa chirps: plain up-chirps, then symbols whose starting point carries the data](lora-chirp.png)

The receiver multiplies each symbol by a falling chirp, which cancels the sweep and leaves a steady tone whose frequency reveals the starting point. All the energy of a long symbol ends up in that one tone, so LoRa can decode signals that sit below the noise, by as much as 20 dB at the slowest setting.

## Spreading factor

The *spreading factor* (SF), from 7 to 12, sets how many bits one chirp carries and so how many starting points there are: two to the power of SF, from 128 at SF7 to 4,096 at SF12. Each step up doubles the length of a chirp. In a 125 kHz channel a symbol lasts 1.024 ms at SF7 and 32.768 ms at SF12. The longer chirp gathers more energy per bit, so each step adds about 2.5 dB of sensitivity and halves the data rate.

The *bandwidth* is the width of the sweep, usually 125, 250 or 500 kHz; narrower is slower and hears weaker signals. The *coding rate*, written 4/5 to 4/8, adds error correction: for every four data bits the radio sends five to eight. Between them the settings run from about 22 kbit/s (SF7, 500 kHz) down to about 290 bit/s (SF12, 125 kHz). Both ends must also share a *sync word*, a value sent after the preamble that marks which network a packet belongs to.

## Airtime and range

Slow symbols make long transmissions. A 20-byte packet takes about 57 ms at SF7 and 125 kHz, and about 1.3 s at SF12, and for that whole time the channel is busy for everyone in range. In Europe the 868.0–868.6 MHz sub-band limits each device to a 1% duty cycle: 36 seconds of transmitting per hour, or about 27 of those SF12 packets. The US 902–928 MHz band has no duty cycle of that kind but limits time on any one channel to 400 ms, which is why the US LoRaWAN plan stops its 125 kHz uplinks at SF10.

Range comes from the *link budget*: transmit power minus the weakest signal the receiver can still decode. The SX1262 transmits at up to +22 dBm, about 160 mW, and at SF12 and 125 kHz decodes down to about −137 dBm. The 159 dB between them would cover thousands of kilometres of empty space. On the ground, hills, buildings, trees and the curve of the Earth use up most of it, and a node on a mast reaches far further than one in a pocket.

LoRa is only the physical layer. *LoRaWAN* is a network protocol built on top of it by the LoRa Alliance, an industry group formed in 2015: battery sensors send short uplinks to whichever gateways hear them, and the gateways pass everything over the internet to a network server. Meshtastic, MeshCore and the Zero's `lora-chat` skip all that and let radios talk directly. `lora-chat` runs at SF12, 125 kHz and 4/5 with the LoRaWAN public sync word. Meshtastic's default preset, LongFast, is SF11 at 250 kHz with its own sync word, 0x2B, so the two do not hear each other even on the same frequency.

## Try it

A Meshtastic node plugged into the Zero by USB, such as a Cardputer ADV with the Cap LoRa-1262 (an SX1262 and a GPS receiver), answers queries from the `meshtastic` command line.

1. Open a terminal on the Zero and read the radio settings:

```
meshtastic --port /dev/ttyACM0 \
  --get lora.modem_preset \
  --get lora.region
```

2. Unless someone changed it, the preset is LONG_FAST: SF11, 250 kHz, 4/5. A 20-byte message at that setting is on the air for about 0.4 s.
3. List what the node has heard:

```
meshtastic --port /dev/ttyACM0 \
  --nodes --show-fields \
  user.shortName,snr,hopsAway,since
```

4. Read the SNR column. Positive values are strong. At SF11 the radio can still decode at about −17.5 dB, so a node near −15 is close to the edge of what LongFast can hear.
5. Add `deviceMetrics.channelUtilization` to the field list. It is the share of time the node found the channel busy: the airtime of everyone in range, added up.

Set the region once before transmitting (`--set lora.region US` in the Americas, `EU_868` in Europe). With no region set the radio stays silent.
