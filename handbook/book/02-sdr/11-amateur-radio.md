---
title: Amateur radio
sub: Bands, licences, repeaters and APRS
kit: RTL-SDR Blog V4; a few metres of wire for HF
apps: spectrum, map, hamexam
see: propagation, antennas, mesh-networks, weather-satellites
facts:
  US licences: Technician, General, Amateur Extra
  Exams: 35 questions (50 for Extra), 74% to pass
  2 m band: 144–148 MHz in the Americas
  APRS: 144.390 MHz in North America
  Morse test: dropped in the US in 2007
---
The amateur service is the one part of the spectrum set aside for people experimenting with radio for its own sake. Licensed amateurs may build and modify their own transmitters, use bands from long wave to microwaves, and talk to anyone else licensed anywhere in the world. In return they may not be paid, may not broadcast to the public and, in most countries, may not encrypt: the rule is that any listener should be able to understand what is sent.

## Bands and licences

Amateur bands are named by wavelength. The 20 m band, at 14 MHz, and the 40 m band, at 7 MHz, are shortwave (HF): their signals bounce between the ionosphere and the ground and cross oceans with modest power. The 2 m band at 144–148 MHz and the 70 cm band at 420–450 MHz travel by line of sight and serve local contacts, handheld radios and repeaters.

In the United States the licence comes in three classes, Technician, General and Amateur Extra, each earned by a multiple-choice exam run by volunteer examiners. The question pools are public. Technician gives full use of the VHF and UHF bands and a little of HF; the higher classes open the rest. The Morse code requirement was removed in February 2007. Every station identifies with its callsign at least every ten minutes during a contact and at the end.

In the United States, listening needs no licence. Any of these bands can be heard with a receiver, and many amateurs start that way.

## Repeaters

A handheld on 2 m reaches a few kilometres on its own. A repeater, usually on a hill or tower, receives on one frequency and retransmits on another at the same moment, stretching that range to tens of kilometres. On 2 m the two frequencies are normally 600 kHz apart; on 70 cm, 5 MHz. Most repeaters open only for a transmission that carries a low sub-audible tone, so stray signals on the input do not key them up. Contacts without a repeater use simplex channels, with 146.520 MHz the national FM calling frequency in the United States.

## APRS

The Automatic Packet Reporting System began as Bob Bruninga's program for plotting the positions of US Navy ships on an Apple II in 1982; he gave it its name in 1992. Bruninga, callsign WB4APR, kept developing it until his death in 2022. APRS stations send short packets of position, weather or text on one shared channel, 144.390 MHz in North America and 144.800 MHz in Europe.

Each packet is an AX.25 frame sent at 1200 bits per second as two audio tones, 1200 and 2200 Hz, on ordinary FM, the tones of the old Bell 202 telephone modem. Digipeaters on high sites repeat packets they hear, and internet gateways copy them to a worldwide network. A car with a tracker, a home weather station and a hilltop relay all appear as icons on a map. The International Space Station carries a digipeater on 145.825 MHz.

> Joe Taylor, K1JT, who shared the 1993 Nobel Prize in Physics for the discovery of a binary pulsar, also writes software for weak signals. FT8, released in 2017 with Steve Franke, K9AN, sends a callsign, a grid square and a signal report in 15-second slots, 50 Hz wide, and decodes signals well below the audible noise.

## Try it

Extend the dipole's long arms to about 50 cm each, vertical. Open `spectrum`, then **radio**, then **ham 2m (fm)**.

1. The scanner spends 40 seconds finding active channels across 144–148 MHz and marks them on the band map. Repeater outputs cluster between 145 and 148 MHz.
2. Press `s` to scan. It stops on a channel while someone talks. Listen for the callsigns; a repeater also identifies itself, often in Morse.
3. Press `g` for the channels found, busiest first, and `n` to name one once its callsign is known.
4. Open `map` and press `a` for the APRS layer. Stations heard on 144.390 MHz are drawn at the positions they report, with callsigns. `enter` lists them and opens a station's last packet. The planes layer and APRS take turns, since both use the dongle.
5. Open `hamexam`, choose **US Technician**, then **Study by section**. Answer with `1` to `4`; the answer shows after each pick.

With a 5 to 10 m wire clamped to one arm of the dipole base, `spectrum` **world (ft8)** decodes FT8 stations from other continents on 40 m at night and 20 m by day.
