---
title: ADS-B
sub: Aircraft announcing themselves on 1090 MHz
kit: RTL-SDR Blog V4, short dipole arms (about 7 cm)
apps: spectrum, map
see: airband, gnss, how-sdr-works
facts:
  Frequency: 1090 MHz; 978 MHz UAT in the US
  Modulation: pulse position, 1 Mbit/s
  Frame: 8 µs preamble + 56 or 112 bits
  Address: 24-bit ICAO, one per airframe
  Mandate: US controlled airspace, 1 Jan 2020
---
Air traffic radar has two halves. Primary radar bounces energy off whatever is in the sky. Secondary radar asks a question. A ground station sends an interrogation on 1030 MHz, and a transponder in the aircraft answers on 1090 MHz with a four-digit code (the squawk) or its altitude. ADS-B, Automatic Dependent Surveillance–Broadcast, removes the question. The aircraft reads its own position from GPS and broadcasts it on 1090 MHz about twice a second, to anyone listening.

## Mode S

ADS-B rides on Mode S, the selective transponder system developed at MIT Lincoln Laboratory in the 1970s. Older transponders answered every radar that asked, and replies from nearby aircraft overlapped. Mode S gives each airframe a permanent 24-bit address, assigned through its country of registration, so a radar can call one aircraft by name. Over sixteen million addresses are possible, and an aircraft keeps its address for as long as it keeps its registration.

An unsolicited Mode S transmission is called a *squitter*. The long version, 112 bits, is the extended squitter that carries ADS-B.

## Pulses on 1090

The modulation is pulse position. Each bit lasts one microsecond and contains one half-microsecond pulse: in the first half for a 1, in the second half for a 0. A frame opens with a fixed preamble of four pulses spread over 8 µs, which a receiver hunts for in the noise. A full extended squitter is over in 120 µs.

`rtl_adsb` samples at 2 million samples a second, exactly twice per bit, and compares the two halves. Frames that pass are printed as hexadecimal between `*` and `;`.

![The fields of a 112-bit extended squitter](ads-b-frame.png)

The first five bits are the downlink format; 17 marks ADS-B from a transponder. Then come three capability bits and the 24-bit address. The 56-bit ME field carries the message, and its first five bits are a type code: 1 to 4 for the callsign, 9 to 18 for an airborne position with barometric altitude, 19 for velocity. The last 24 bits are a CRC checksum; decoders such as `dump1090` also use it to repair a single wrong bit.

```
*8D4840D6202CC371C32CE0576098;
 8D      DF 17, capability 5
 4840D6  ICAO address
 20...   type code 4: callsign
```

That frame is a standard textbook example; its callsign field spells KLM1023 in six-bit characters.

## Compact position

A latitude and longitude to a few metres would need more than 40 bits, more than the message can spare alongside altitude and status. ADS-B uses Compact Position Reporting instead. Each position message carries 17 bits of latitude and 17 of longitude, giving only the position within a grid cell. The aircraft alternates between two grids of slightly different size, called even and odd. A receiver that holds one of each, received a few seconds apart, can solve for the cell and recover the full position. With one frame and a known reference within 180 nautical miles, such as the receiver's own location, it can decode each new frame on its own.

## Trust and privacy

Nothing in ADS-B is encrypted or signed. Anyone can read it, which is why flight-tracking websites exist, and anyone with a transmitter could forge it. Andrei Costin and Aurélien Francillon described the problem at Black Hat in 2012, using a lab setup costing under 2,000 dollars.

Forgery is caught by cross-checking rather than cryptography. Networks of ground receivers time each frame's arrival at several sites and compute where it really came from, a method called multilateration; a report that disagrees with that, or a track that jumps or moves impossibly fast, is suspect. Primary radar, where it exists, sees the physical aircraft whatever the transponder claims.

A permanent address is also a privacy leak: any receiver can follow one aircraft for years. In the United States the FAA offers two remedies. Under LADD, Limiting Aircraft Data Displayed, an operator can ask that its aircraft be left out of the data the FAA shares with tracking services. The Privacy ICAO Address programme issues a temporary address that the public registry does not link to the owner, which can be changed at most once every 20 days. Neither hides the transmission itself; a receiver on the ground still hears every frame.

In the United States, ADS-B Out has been required since 1 January 2020 in most controlled airspace. Aircraft that stay below 18,000 ft may use the 978 MHz Universal Access Transceiver instead, and ground stations on 978 send weather and traffic back up to them.

## Try it

Fit the short dipole arms, pulled out about 7 cm each, and place the Zero at a window with sky in the direction of the nearest airport or airway. Open `spectrum`, then **planes**.

1. Press `b` and choose **1090 only · ads-b**, so the dongle stays on one band.
2. Rows appear as aircraft are heard: callsign or address, altitude and, with a GPS fix, distance. The title counts aircraft.
3. Press `enter` on a row. The detail shows the ICAO address in hexadecimal, the altitude, the squawk if heard, and how many frames arrived.
4. Watch an aircraft without a callsign. Callsign frames are sent less often than positions, so the name usually fills in after several seconds.

In a terminal, `rtl_adsb` prints raw frames. Frames starting `8D` are 112-bit ADS-B from transponders; shorter ones starting `5D` are 56-bit all-call replies. On the `map` app, `p` turns on an aircraft layer that plots the same planes around the Zero's GPS position.
