---
title: Bluetooth Classic
sub: Hopping piconets, PINs and profiles
apps: nearby, skimmer
see: ble, trackers, uart, wifi-basics
facts:
  Band: 2402–2480 MHz, 79 × 1 MHz channels
  Hopping: 1,600 hops per second
  Data rate: 1 Mbit/s; 2–3 Mbit/s with EDR
  Piconet: 1 central, up to 7 active peripherals
  Origin: Ericsson, 1994; SIG founded 1998
---
Bluetooth began at Ericsson in 1994 as a way to replace the cable between a mobile phone and its accessories. The radio design is credited to Jaap Haartsen, and in 1998 Ericsson, IBM, Intel, Nokia and Toshiba formed the Bluetooth Special Interest Group to turn it into a shared standard. The name was a working title suggested by Jim Kardach of Intel, after Harald Bluetooth, the tenth-century Danish king who united rival tribes. It stuck.

That original system is now formally called BR/EDR, for Basic Rate and Enhanced Data Rate, to tell it apart from Bluetooth Low Energy, which arrived in 2010 and works differently. Most people call it Classic. It still carries most wireless audio, along with many keyboards and serial links.

## Frequency hopping

Classic Bluetooth divides the 2.4 GHz band into 79 channels, each 1 MHz wide, from 2402 to 2480 MHz. Time is cut into slots of 625 µs, and a link jumps to a new channel at every slot: 1,600 hops a second. Both ends follow the same pseudo-random sequence, computed from the address and clock of the device in charge. A burst of interference on one channel costs a slot or two, never the link.

Since version 1.2 in 2003, *adaptive frequency hopping* lets a link note which channels keep failing, usually those under a busy Wi-Fi network, and leave them out of the sequence. The basic modulation is GFSK at 1 Mbit/s. Version 2.0 in 2004 added Enhanced Data Rate, which switches to phase modulation for the payload and reaches 2 or 3 Mbit/s.

## Piconets and discovery

A Classic network is a *piconet*: one *central* device, which sets the clock and the hopping sequence, and up to seven active *peripherals* that follow it.

Finding a device takes an *inquiry*. The searching device calls out on a special short hopping sequence, and any device set to be discoverable answers with its 48-bit address and a 24-bit *Class of Device* that says roughly what it is: phone, computer, audio, peripheral, with a minor class below. A Classic address is usually fixed for the life of the device, and its first three bytes identify the company that made the radio. Most devices stay non-discoverable unless put into pairing mode, so an inquiry mostly finds the ones that forgot to hide.

## Pairing

Pairing creates a shared *link key* that both devices store, so they can reconnect and encrypt later. The original *legacy* scheme derived that key from a PIN, often four digits and often `0000`. In 2005 Yaniv Shaked and Avishai Wool of Tel Aviv University showed that anyone who recorded a pairing could try every PIN offline and find a four-digit one in 0.06 seconds on a desktop computer of the day.

Bluetooth 2.1, in 2007, replaced it with *Secure Simple Pairing*, which uses elliptic-curve Diffie–Hellman so that a recording of the exchange no longer gives the key away. How the two sides check they are talking to each other depends on what they have. *Numeric comparison* shows the same six-digit number on both screens. *Passkey entry* has one side type a number shown on the other. Devices with no screen or keys, such as headphones, use *Just Works*, which encrypts but cannot detect someone sitting in the middle of the exchange.

Most of the defence is habit. A device that stays non-discoverable except while pairing cannot be found by an inquiry, and pairing in a quiet place with the six digits checked on both screens leaves no room for a third party. Old pairings are worth deleting. Bugs in the Bluetooth software itself matter as much as the protocol: in 2017 the BlueBorne flaws, published by Armis, let an attacker in range reach Android, Linux and Windows devices without any pairing, and the only fix was updates. Bluetooth switched off has nothing to attack.

## Profiles

On top of the radio, *profiles* describe how a link is used for one job, so that any headset works with any phone. A2DP carries stereo music, HFP carries phone calls, AVRCP sends play and pause, HID carries keyboards and mice, and SPP emulates a plain serial cable. A device lists the services it offers by 16-bit or 128-bit UUID; an audio sink, for example, advertises 0x110B.

The serial port profile is the one behind cheap modules such as the HC-05 and HC-06, sold for a few dollars to anyone who wants to add wireless to a project. In 2019 researchers from UC San Diego and the University of Illinois published a study of card skimmers recovered from US petrol pumps. The Bluetooth ones were built on such modules, and every one reported the Class of Device for *uncategorized*, which ordinary gadgets almost never use. Paying inside, or tapping a card or phone, avoids the stripe and PIN entry that pump skimmers copy.

## Try it

The Zero's onboard Bluetooth controller handles both Classic and Low Energy.

1. Put a pair of headphones or a speaker you own into pairing mode, then open `nearby`. Classic devices answer the inquiry without a signal strength reading, so they sit on the outer ring of the radar.
2. Select it and press `enter`. The card shows the address with its type and class family, for example public · audio/video, and the service UUIDs below. An entry starting `0000110b` is the audio sink, 0x110B written out in full 128-bit form.
3. Take the headphones out of pairing mode and restart `nearby`. Unless they also advertise over Bluetooth LE, they are gone: a device that is not discoverable ignores an inquiry.
4. Open `skimmer` and press `s`. It listens for 30 seconds and ranks what it heard as ALERT, SUSPECT or CLEAR. Press `enter` on any row to see the evidence: name, address prefix, Class of Device. A hobby HC-05 module, if one is around, trips it the same way a skimmer would.
