---
title: Airband
sub: Pilots and controllers on VHF AM
kit: RTL-SDR Blog V4, dipole arms about 60 cm
apps: spectrum
see: modulation, propagation, ads-b, broadcast-fm
facts:
  Voice: 118–137 MHz, AM
  Navigation: 108–117.95 MHz (VOR, ILS)
  Spacing: 25 kHz; 8.33 kHz in Europe
  Emergency: 121.5 MHz
  Range: 300 km and more to aircraft at altitude
---
Every airliner and most light aircraft talk to the ground by voice on a narrow strip of VHF between 118 and 137 MHz. Below it, from 108 to about 118 MHz, are the navigation beacons: VOR stations that tell a receiver its bearing, and the localizers of instrument landing systems. Above it, the military uses its own UHF band from 225 to 400 MHz, with a guard channel at 243.0 MHz.

## Why AM survived

Airband voice is amplitude modulation, the oldest way of putting speech on a carrier. Almost every other two-way service moved to FM decades ago, and aviation kept AM on purpose.

FM receivers have a capture effect: when two transmitters key up on the same channel, the receiver locks onto the stronger and the weaker vanishes. On a busy frequency that is dangerous. A pilot reading back a clearance could be silently erased by another aircraft calling at the same moment, and neither the pilot nor the controller would know. With AM the two signals add. The controller hears both voices garbled together, often with a whistle from the small difference in their carrier frequencies, and can answer "blocked" and ask for a repeat.

The second reason is inertia. Changing the modulation would mean replacing the radio in every aircraft and every ground station in the world on the same day.

## Channels

The band was carved into channels 200 kHz wide until 1947. The spacing narrowed in steps to 25 kHz by 1972, and in 1990 the top megahertz, 136.000–136.975 MHz, was added, for 760 channels in all. In the United States that is still the plan.

Europe ran out first. It split each 25 kHz channel into three, 8.33 kHz apart. Radios able to use the narrow channels became mandatory above flight level 195 (about 19,500 ft) in 2007, and a European Union rule required every radio to handle them by the end of 2017.

To keep the old channel names meaning what they always meant, an 8.33 kHz channel is identified by a label, not its true frequency. The label 132.005 means 132.000 MHz with narrow spacing; 132.010 is really 132.0083 MHz, and 132.015 is 132.0167 MHz. A radio that is shown 132.005 knows to tune narrow.

> 121.5 MHz is the international emergency frequency. Airliners commonly keep a second radio tuned to it, and until February 2009 the Cospas-Sarsat satellites listened there for crash beacons.

## What is heard

A flight moves through a series of controllers, each on its own frequency: clearance delivery and ground control at the gate, the tower for take-off, departure and approach control around the airport, and en-route centres in between. Each hands the aircraft to the next with a frequency change spoken over the air. Busy airports also broadcast ATIS, a recorded loop of the weather, runway in use and current information letter.

Range is a matter of height. A VHF signal travels roughly in a straight line, so a ground station a few kilometres away may be hidden behind buildings, while an aircraft at 35,000 ft can be heard from more than 300 km. Near an airport both sides of a conversation come through; far from one, only the aircraft do.

Rules differ by country. Listening is legal in the United States. In the United Kingdom, using a receiver to learn the contents of messages meant for someone else is an offence under the Wireless Telegraphy Act 2006, airband included.

## Try it

Set the dipole's long arms to about 60 cm each, held vertically, near a window. Open `spectrum`, then **radio**, then **airband (am)**.

1. The title shows `finding` with a countdown: the app listens across the whole band for 40 seconds and marks every channel it hears on the band map at the bottom.
2. Press `s` to scan. The scanner moves between the found channels and stops on one while someone is talking. The big number is the channel; the title reads `on air`.
3. Listen to two or three exchanges. Pilots end most calls with their callsign; controllers start with it. A loud squeal over two voices is a doubled transmission of the kind AM makes audible.
4. Press `g` for the channel list, busiest first. A channel marked `analog · always on` near an airport is often its ATIS.
5. Press `t` and type `121.5` to sit on the emergency frequency. Most of the time it is silent, apart from the odd test or a pilot who picked the wrong channel.

For the data side of the same aircraft, the **planes** mode listens for the VDL2 messages they send near 136.9 MHz.
