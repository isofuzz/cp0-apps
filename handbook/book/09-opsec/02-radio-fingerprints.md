---
title: Radio fingerprints
sub: What a phone in a pocket broadcasts while idle
kit: Alfa AWUS036ACM (monitor mode) for step 1
apps: probes, trackers
see: wifi-frames, ble, trackers, cellular
facts:
  Probe MAC: random since iOS 8 (2014)
  Per network: Android 10 (2019), iOS 14 (2020)
  802.11 seq: 12-bit counter, 0–4095
  Apple advert: 0x004C, 0x10 Nearby Info
  Fast Pair: service UUID 0xFE2C
---
A phone in a pocket with the screen off is still a busy transmitter. It sends Wi-Fi probe requests to look for known networks, Bluetooth Low Energy adverts several times a second for its watch, earbuds and nearby features, and short bursts to the mobile network whenever it registers or checks in. None of it needs the owner to touch anything, and most of it can be received by anyone nearby.

## Wi-Fi probes

A *probe request* is a phone asking which networks are in range. When it asks for a network by name, it reveals that name to the room, and a phone that has saved a hidden network has no choice: a hidden network does not announce itself, so the phone must call its name everywhere it goes. The names of saved networks, collected over a few days, sketch a home, a workplace and the places in between.

The address in the probe used to be the radio's real MAC, fixed for life. Apple began sending a random address in scans with iOS 8 in 2014. Android 10, in 2019, and iOS 14, in 2020, went further and gave each saved network its own random address, so a phone looks different to the café and to the office.

## Beating the random address

A random address alone does not make frames anonymous. In 2016 Mathy Vanhoef and colleagues at KU Leuven and INSA Lyon showed that the *information elements* in a probe request, the list of supported rates, capabilities and vendor extensions, together form a fingerprint that differs from one model and software version to the next. They added a second clue: every frame carries a 12-bit *sequence number* that the radio increments by one, and many devices kept counting straight through a change of address.

![A changing address with a counter that keeps counting gives the device away](radio-fingerprints-seq.png)

With both clues their algorithm followed as many as half of the devices in real recordings for at least twenty minutes. The same paper showed two ways to get the real address back: a fake hotspot with a familiar name that tempts the phone to connect, and Hotspot 2.0 queries, which Linux and Windows sent with the real address. In 2017 a team from MITRE and the US Naval Academy found a flaw in how Wi-Fi chipsets answer certain control frames that exposed the real address on every device they tested, though it needs an active attacker.

## Bluetooth adverts

Bluetooth Low Energy addresses rotate too, typically every fifteen minutes, but the payload often stays recognisable. Apple's Continuity protocol carries the company identifier 0x004C and a type byte. An iPhone broadcasts *Nearby Info* (type 0x10) almost constantly, and the same group showed in 2019 that its flags reveal whether the phone is locked or in use. Their paper also found Continuity frames with predictable counters, the Bluetooth version of the Wi-Fi sequence number. AirPods out of the case send *proximity pairing* adverts (0x07) with the model. In 2019 the firm Hexway found that AirDrop and Wi-Fi password sharing adverts carried the first bytes of a SHA-256 hash of the owner's phone number or email address, enough to narrow the number down with a precomputed table.

Android has its counterpart in Google Fast Pair. Earbuds in pairing mode advertise the service UUID 0xFE2C with a 24-bit model ID that names the exact product. Classic Bluetooth and personal hotspots carry the device name, which on many phones is still the owner's first name followed by the model.

## Cellular

The mobile network is the hardest of the three to overhear. A phone transmits only when the network needs it, and its permanent identity, the IMSI, rarely crosses the air because a temporary one stands in for it. Getting the IMSI takes a fake base station. A passive receiver still sees bursts of energy on the uplink band, which show that a phone is present and busy.

## What a listener builds

In 2013 a company installed a dozen recycling bins in the City of London with Wi-Fi receivers inside, logging the addresses of passing phones to measure foot traffic and repeat visits. The City told it to stop that August.

The countermeasures follow from the leaks. Forget saved networks that are no longer used, hidden ones first. Give the phone and its hotspot a generic name. Turn Wi-Fi and Bluetooth off in the settings rather than the quick panel, since on an iPhone the Control Center switch only disconnects and leaves both radios available for AirDrop and location services. Airplane mode or a shielded pouch stops the rest.

## Try it

Use your own phone, with nobody else's devices close to the Zero.

1. Open `probes` with the Alfa adapter connected. Switch the phone's Wi-Fi off and on in its settings; within a few seconds a loud new device appears, usually marked `(random)`. Press `enter` for its detail: the networks it named, often none.
2. Open `trackers` and press `space` to start a sweep, then `enter` for the list. Your phone, watch and earbuds appear among the passers-by.
3. Press `v` for the raw view. An iPhone shows `mfg 0x004C` followed by bytes that begin with `10`, the Nearby Info type. AirPods with the case open appear as a device of their own, with bytes starting `07`.
4. Lock the phone, wait a round, then wake it, while watching its line. The bytes after `10` change with the screen state, the leak described above.

Turn Bluetooth off in the phone's settings and watch its lines stop updating, then do the same from the quick panel and compare.

A tool can give itself away too. A Cardputer ADV running Bruce answers `info` on its USB serial port with its Wi-Fi MAC address, the factory address it uses on every scan unless changed. **WiFi**, **Config**, **Change MAC** sets another before it is carried anywhere.
