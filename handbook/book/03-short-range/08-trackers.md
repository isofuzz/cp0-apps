---
title: Trackers
sub: AirTags, Tiles, SmartTags and the phones that find them
kit: a Bluetooth tag of your own (AirTag, Tile, SmartTag)
apps: trackers
see: ble, gnss, bluetooth-classic, wardriving
facts:
  Find My: offline finding since 2019; AirTag 2021
  Apple advert: company 0x004C, type 0x12
  Tile: service UUID 0xFEED
  SmartTag: service UUID 0xFD5A
  Key rotation: once a day when separated (AirTag)
  Alerts: Apple–Google DULT, May 2024
---
A Bluetooth tracker is a small BLE beacon with a coin cell that lasts about a year. It has no GPS and no connection to the internet. What makes it useful is everyone else's phone: any phone in a finding network that hears the tag reports its own position for it, and the owner sees the tag on a map. The networks differ in size, which decides how often a tag is heard.

Tile, founded in 2012, built its network from the phones of people running its app. In 2019 Apple turned its own devices into a finding network, called Find My, with *offline finding* in iOS 13, and in April 2021 released the AirTag, a tag built for it. Samsung's Galaxy SmartTag, launched in January 2021, reports through Galaxy phones and the SmartThings Find service.

## How Find My stays private

Apple's design is the best studied, after researchers at TU Darmstadt took it apart in 2021. When an AirTag is set up, the owner's devices and the tag share an elliptic-curve key pair on the NIST P-224 curve and a secret. From these, both sides can derive an endless series of rotating key pairs without talking to each other.

The tag advertises its current public key. Its BLE address is the first six bytes of the key, and the rest rides in the manufacturer data after Apple's company identifier, 0x004C, and a type byte of 0x12 that marks Find My. A passing iPhone that hears it encrypts its own GPS position with that public key and uploads the result, filed under a hash of the key. Only the owner, who can work out the matching private keys, can decrypt the reports. Apple keeps the reports but cannot read them, and the owner never learns which phone found the tag.

The tag behaves differently near its owner. While it is in touch with the owner's phone it advertises only part of its key. After about 15 minutes apart it counts as *separated* and broadcasts the full key so that strangers' phones can report it. A separated AirTag changes its key, and with it its address, only once a day. That lets other devices notice a tag that keeps turning up.

## Unwanted tracking

A tag the size of a coin can be slipped into a bag or under a car seat, and AirTag stalking cases were reported within months of the launch. Apple answered with alerts on iPhones about unknown AirTags travelling with their owner, and an AirTag that has been away from its owner for a while plays a sound when it is moved. At first each system protected only its own users.

Apple and Google then wrote a joint specification, Detecting Unwanted Location Trackers, and on 13 May 2024 both turned on cross-platform alerts, in iOS 17.5 and on Android 6.0 and later. A phone that sees an unknown tag in separated mode moving with it over time shows an alert, whichever company's network the tag belongs to. The work continues at the IETF, and Chipolo, eufy, Motorola and Pebblebee committed to supporting it.

## What a scanner can see

Most trackers identify themselves in their adverts. Find My tags, including third-party ones, carry the 0x12 type under Apple's identifier. Tile tags list the service UUID 0xFEED, and SmartTags use 0xFD5A. A tag that is not recognised can still give itself away by behaving like a follower: heard round after round, at a steady signal, while its listener moves.

That is the test the `trackers` app applies. It records when each BLE device first appeared, in how many rounds it was heard and how strong it was. About once a minute it notes which Wi-Fi networks are around, and the GPS position if the LoRa cap has a fix, to tell whether the Zero has moved. A device present for five minutes, or four if it is a known tracker type, in at least 60% of the rounds, with a steady signal, while the Zero moved, is marked FOLLOWING.

Tags also change their address, some every quarter of an hour, and home-made ones can do it every minute. Each new address looks like a stranger who has only just arrived. When a tag goes quiet and exactly one new tag of the same type appears in its place at a similar strength, the app treats the two as one and carries the history over. With two candidates it joins neither, because a wrong guess would turn a passer-by into a follower.

## Checking for a tracker

iPhones raise an alert by themselves. Android phones from version 6.0 raise the same cross-platform alert, and their unknown-tracker settings also offer a manual scan. Apple's Tracker Detect app for Android and AirGuard, from the TU Darmstadt group, scan on demand. An alert usually offers to make the tag play its sound, which is the fastest way to find it.

A found AirTag stops reporting once its CR2032 cell is out: press the steel back and turn it anticlockwise. Tile, SmartTag and most others also run on a coin cell. Holding an AirTag to an NFC-capable phone shows its serial number, which the police can trace through Apple, so it is best recorded before the battery comes out.

In a car, a tag is usually somewhere reachable in a minute: under the seats, in door pockets, the boot and the spare-wheel well, behind the bumpers, in the wheel arches and near the diagnostic port under the dashboard. Bluetooth tags show up to a scanner. Dedicated GPS trackers with their own mobile modem do not advertise over Bluetooth at all and need a physical search or a detector that hears their cellular bursts.

## Try it

Use a tag you own. Searching for other people's belongings is not what this is for.

1. Put your tag in a bag with the Zero, open `trackers` and press `space` to start a sweep.
2. Walk for ten minutes, through more than one street or building. Press `enter` for the list. Your phone, watch and earbuds will show too; select each and press `m` to mark them as yours.
3. Open the tag's row. The detail screen names the type, for example AirTag / Find My, how long it has been seen, the share of rounds and whether you moved while it was there.
4. Press `v` for the raw view. Under `mfg 0x004C` the data starts with `12`, the Find My type. With the owner's phone far away the block is long, carrying the rest of the key; with the phone beside it, it is short. Each payload is shown in full, wrapped over several lines; a SmartTag's appears as `svc fd5a`, Service Data under 0xFD5A.

A sweep can also listen for car tyre-pressure sensors with the RTL-SDR plugged in: press `t` during a sweep, and the same car turning up in different places is flagged the same way.
