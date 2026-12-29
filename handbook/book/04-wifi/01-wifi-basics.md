---
title: Wi-Fi basics
sub: Generations, bands, channels and taking turns on the air
apps: channels
see: ism-bands, wifi-frames, monitor-mode
facts:
  Bands: 2.4 GHz, 5 GHz, 6 GHz
  Widths: 20, 40, 80, 160, 320 MHz
  First: 802.11, 1997, 2 Mbit/s
  Clear 2.4: channels 1, 6, 11
  Access: CSMA/CA, listen before talk
---
The first version of 802.11, published by the IEEE in 1997, moved 2 Mbit/s over 2.4 GHz and was too slow and too expensive to matter. Everything since has been an amendment to that document, a new letter bolted onto the standard, keeping the frame formats that came before so a new router still talks to an old phone.

## The letters and the numbers

The useful line starts with 802.11b in 1999, which reached 11 Mbit/s and got Wi-Fi into homes. 802.11a arrived the same year on the quieter 5 GHz band at 54 Mbit/s, and 802.11g in 2003 brought that speed back down to 2.4 GHz. 802.11n in 2009 added multiple antennas sending parallel streams, and 802.11ac in 2013 pushed wide channels on 5 GHz into the hundreds of megabits.

The names got hard to read, so in 2018 the Wi-Fi Alliance started numbering generations. 802.11n became Wi-Fi 4, 802.11ac became Wi-Fi 5, and 802.11ax became Wi-Fi 6. The 2020 extension of Wi-Fi 6 onto a new band is Wi-Fi 6E, and 802.11be, certified in 2024, is Wi-Fi 7. A router's box shows the number; its radios still answer to the letters.

## Three bands

2.4 GHz travels furthest and bends around walls best, which is also why it is crowded: microwave ovens, Bluetooth and old cordless phones all sit in it. 5 GHz has far more room and carries more data but fades faster through a building. 6 GHz, opened to Wi-Fi 6E and Wi-Fi 7, is the newest and emptiest, available only to recent equipment.

A channel is a slice of a band. On 2.4 GHz the channels are numbered 1 to 13 (14 in Japan for one old mode) and spaced 5 MHz apart, but a normal channel is about 20 MHz wide. The slices overlap. Channel 2 bleeds into 1 and 3. Only channels 1, 6 and 11 are far enough apart to avoid each other, which is why nearly every 2.4 GHz network in the world lands on one of those three. The higher bands have enough space to make channels genuinely separate, and to glue several together into the 40, 80, 160 and 320 MHz channels that carry the fastest links.

![On 2.4 GHz only channels 1, 6 and 11 avoid overlapping](wifi-basics-channels.png)

## Taking turns

Only one device on a channel can transmit at a time; two at once garble each other. Wired Ethernet detects such a collision by listening to its own cable while sending. A radio cannot, since its own transmission drowns out everything else. Wi-Fi instead tries to avoid collisions in the first place, a scheme called *CSMA/CA*, carrier sense multiple access with collision avoidance.

A device that wants to transmit first listens. If the channel is busy it waits, and when it goes quiet the device waits a further random slice of time before starting, so that two devices that were both holding back do not leap in together. On a busy channel most of the airtime goes to this waiting and backing off, which is the real reason a network with many devices slows down even when none of them is moving much data.

## Try it

`channels` scans with the onboard adapter, so it needs no external radio. It uses an ordinary network scan, the same thing a phone does when it shows nearby Wi-Fi, so it transmits nothing unusual.

1. Open `channels`. It opens on the **chart** screen: one bar per channel, the bar's height the number of access points found there.
2. The busiest channels on 2.4 GHz are almost always 1, 6 and 11. The app marks the band's least crowded channel; note which one.
3. Press `b` to switch to 5 GHz. The channels spread out and the bars thin, because there is more room up there.
4. Press `tab` for the **list** of every network, then `enter` on one for its **detail**: the channel, the signal in dBm, and the security type.

Leave it on the 2.4 GHz chart for a minute in a flat or a street. The three tall bars on 1, 6 and 11 are the whole neighbourhood crowding onto the only channels that fit.

On a Cardputer ADV running Bruce, **WiFi**, then **Channel Analyzer**, hops through the 2.4 GHz channels and estimates how much airtime each one is using from the frames it overhears, rather than counting access points. One access point with a client streaming video can fill a channel that five idle networks barely touch.
