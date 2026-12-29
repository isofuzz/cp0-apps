---
title: AIS
sub: Ships reporting who and where they are
kit: RTL-SDR Blog V4, dipole arms about 44 cm, vertical
apps: spectrum
see: ads-b, propagation, antennas
facts:
  Channels: 161.975 and 162.025 MHz
  Modulation: GMSK, 9600 bit/s
  Access: SOTDMA, 2250 slots a minute
  Power: Class A 12.5 W; Class B 2–5 W
  Identity: 9-digit MMSI
---
The Automatic Identification System is the maritime counterpart of ADS-B. A ship's transponder takes its position from GPS and its heading from the ship's compass, and broadcasts them several times a minute on marine VHF, together with its identity, speed and course. Nearby ships show the reports on their chart displays, and harbour authorities use them to run traffic. Since amendments to the SOLAS convention in 2002, every ship of 300 gross tonnage or more on international voyages, and every passenger ship, has had to carry one.

## Two channels near 162 MHz

AIS uses two channels at the top of the marine VHF band, 161.975 and 162.025 MHz, made by splitting the old voice channels 87 and 88. A transponder alternates between them, so a receiver that hears both catches every report at least once even if one channel is blocked.

The modulation is GMSK, a smoothed form of frequency-shift keying, at 9600 bits per second. Each report is an HDLC frame of the kind used by amateur packet radio, with a start flag, the message, a checksum and an end flag. A standard position report is 168 bits of message and fits in one time slot.

## Slots without a master

Hundreds of ships may share the channels in a busy strait, with no base station giving orders. AIS solves this with self-organising time-division multiple access, or SOTDMA. Each minute on each channel is divided into 2250 slots of 26.67 ms. A transponder that switches on listens for a full minute to learn which slots are taken, then picks free ones for its own reports. Every transmission also announces which slot that station will use next and for how many more frames it intends to keep it, so the others plan around it.

When the channel fills up, a station reuses the slots of the ships farthest away. The effect is that the radio cell shrinks around each ship in crowded water, and nearby vessels, the ones that matter for collision avoidance, are always heard.

Reporting rate follows speed. A Class A ship under way reports every 2 to 10 seconds, faster when turning, and every 3 minutes at anchor. Most Class B sets for small craft transmit with less power and listen before talking instead of reserving slots, so they give way when the channel is busy.

## What a ship says

Each vessel is identified by a 9-digit MMSI, the same number used by its radio for digital distress calls. The first three digits are a country code: 366 to 369 are United States numbers, 232 to 235 British ones.

Position reports (message types 1, 2 and 3) carry latitude and longitude to a ten-thousandth of a minute, speed, course, heading, rate of turn and a navigational status such as `moored` or `fishing`. About every six minutes a Class A ship also sends type 5, the static and voyage data: name, callsign, ship type, length and beam, draught, destination and expected arrival. Those last fields are typed in by the crew, and destinations appear in every spelling a person might use.

Receivers pass the messages on as NMEA sentences starting `!AIVDM`, with the binary payload packed six bits to a printable character.

> AIS was designed for line of sight from a ship's mast, about 20 nautical miles. In 2006 the experimental TacSat-2 satellite showed that AIS could also be received from orbit, and satellite AIS now tracks ships across open ocean.

## False reports and silence

Like ADS-B, AIS has no authentication. Any transmitter on the two channels can announce a ship that does not exist, or put a real one somewhere else. The defence is comparison: port authorities and navies check AIS against radar and satellite imagery, and track analysis flags vessels that move faster than they can, jump between reports or appear on land.

The reverse problem is silence. IMO guidelines let a master switch AIS off when broadcasting would endanger the ship, for example in waters with pirates, and a private yacht's reports reveal its owner's movements to anyone with a receiver. Ships that do not want to be followed go quiet, and analysts treat the gaps in a track as information too.

## Try it

AIS needs water in view. Inland, an empty list is the correct result. Take the Zero to a harbour, a coast, a large lake or a river with commercial traffic, and set the dipole arms to about 44 cm each, held vertically and as high as possible.

1. Open `spectrum`, then **ships**. `rtl_ais` listens on both channels at once.
2. Vessels appear as they report. Each row shows the name, or the MMSI until the name arrives, then the vessel type and speed in knots. With a GPS fix the list adds distance and direction, closest first.
3. Note how long a new vessel stays a bare number. The name comes only with a type 5 message, so it can take several minutes.
4. Press `enter` on a vessel for everything decoded about it. Compare its stated destination and navigational status with what it is visibly doing.

Coast stations and navigation buoys appear too, marked as such. In a terminal, `rtl_ais -n` prints the raw sentences; the letter after the fourth comma, `A` or `B`, says which of the two channels carried each report.
