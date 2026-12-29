---
title: Bluetooth Low Energy
sub: Advertising, GATT and addresses that change
apps: nearby, floodwatch
see: bluetooth-classic, trackers, drone-remote-id, wifi-basics
facts:
  Band: 2402–2480 MHz, 40 × 2 MHz channels
  Advertising: channels 37, 38, 39 (2402, 2426, 2480)
  Payload: 31 bytes per advert (legacy)
  PHY: 1 Mbit/s; 2 Mbit/s and long range since 5.0
  Origin: Nokia Wibree 2006; Bluetooth 4.0, 2010
---
Bluetooth Low Energy was designed for devices that have to run for a year on a coin cell: heart-rate straps, thermometers, door locks, watches, tags. It began at Nokia as Wibree, announced in 2006, and joined the Bluetooth specification with version 4.0 in 2010. It shares the name and the band with Classic Bluetooth but is a separate radio protocol. A device that speaks only one cannot talk to a device that speaks only the other; phones and laptops speak both.

Its battery life comes from staying quiet. A BLE device spends nearly all its time asleep, wakes for a millisecond or two to send a few packets, and goes back to sleep.

## Forty channels

BLE splits the band into 40 channels, 2 MHz apart, from 2402 to 2480 MHz. Thirty-seven carry data once two devices are connected. The other three, numbered 37, 38 and 39, are for *advertising*: short broadcasts that anyone may hear. They sit at 2402, 2426 and 2480 MHz, chosen to fall beside and between Wi-Fi channels 1, 6 and 11 rather than under them, so that a busy Wi-Fi network cannot blot out all three at once.

![BLE channels: the three advertising channels sit outside Wi-Fi 1, 6 and 11](ble-channels.png)

## Advertising

A device that wants to be found sends the same advertisement on channels 37, 38 and 39 in quick succession, then waits for its *advertising interval*, anywhere from 20 ms to 10.24 s, plus a random delay of up to 10 ms. The random part keeps two devices with the same interval from colliding forever.

The packet type says what a listener may do next. ADV_IND invites connections and scan requests; ADV_NONCONN_IND is a pure broadcast, typical of beacons; ADV_DIRECT_IND calls one known device. A scanner may answer an advertisement with SCAN_REQ and receive a SCAN_RSP carrying more data, and a central that wants a connection sends CONNECT_IND.

A legacy advertisement holds 31 bytes of payload, packed as small *AD structures*, each a length byte, a type byte and data. Common types are flags, a device name, a list of service UUIDs, and *manufacturer data*, which starts with a 16-bit company identifier assigned by the Bluetooth SIG: 0x004C is Apple, 0x0075 Samsung. Apple's iBeacon, from 2013, and Google's Eddystone, from 2015, are nothing more than agreed layouts for those 31 bytes. Bluetooth 5.0 in 2016 added extended advertising, which moves larger payloads onto the data channels, and a coded long-range mode.

## GATT

After a connection, the two devices hop together across the 37 data channels, meeting at a fixed *connection interval*. What they exchange is organised by the *Generic Attribute Profile*, GATT. A device exposes a table of attributes, each with a 16-bit handle and a type given by a UUID. Attributes are grouped into *services*, and each service holds *characteristics*: single values that can be read, written, or sent as a notification whenever they change.

Standard services have short 16-bit UUIDs assigned by the SIG. The Battery Service is 0x180F, and its Battery Level characteristic, 0x2A19, is one byte holding a percentage. Heart Rate is 0x180D. Vendors define their own services with random 128-bit UUIDs. A surprising number of cheap devices accept reads and writes from anyone who connects, with no pairing at all.

## Addresses and privacy

Every BLE device has a 48-bit address, either *public*, assigned from the maker's IEEE block and fixed for life, or *random*. A fixed address broadcast several times a second is an easy way to follow a person around, so phones and most wearables use *resolvable private addresses*. The device holds an identity resolving key that it shares only with devices it has bonded with. It generates a new address from that key every few minutes, typically every 15, and its bonded partners can check each new address against the key and recognise it. Everyone else sees a stranger.

A new address alone does not make a device anonymous. One that keeps the same name, the same manufacturer data or the same pattern of advertising intervals can still be picked out across address changes.

Phones and recent wearables randomise their addresses by default. Beyond that, a device name that is not a person's name, and Bluetooth switched off when it is not needed, give a scanner less to work with; on an iPhone the switch in Control Centre only disconnects accessories, and Settings turns the radio off. Pairing has its own history. The original LE pairing could be cracked from a recording, as Mike Ryan's tool crackle showed in 2013, and Bluetooth 4.2 in 2014 added *LE Secure Connections*, which uses elliptic-curve Diffie–Hellman like Classic's Secure Simple Pairing. A device that offers numeric comparison is the one to prefer.

## Try it

The Zero's built-in Bluetooth listens for advertisements with no extra hardware.

1. Open `nearby`. Each blip is a device advertising nearby, closer to the centre for a stronger signal. Press `tab` to switch between all devices and named ones only; most phones send no name.
2. Select a device and press `enter`. The card shows the address type, public or random, the vendor taken from the company identifier in its manufacturer data, and any service UUIDs.
3. Note the address of your own phone. Leave `nearby` open for twenty minutes and look again: a phone with private addresses has turned into a new entry under a new address.
4. In a terminal, run `sudo btmon` while `nearby` scans. Each advertising report shows the packet type, such as ADV_IND, the address type and the AD structures decoded one by one. Stop it with `ctrl+c`.
5. Open `floodwatch` and press `space`. It counts new addresses over a rolling ten seconds. An ordinary room stays at CLEAR; a tool flooding the air with fake pairing pop-ups, changing address on every packet, pushes it to ALERT.

A Cardputer ADV running Bruce is a second, independent listener. **BLE**, then **BLE Scan**, lists the advertisers it hears with their addresses. Run it beside `nearby`: a phone with private addresses shows the same random address on both, and both lose it at the same moment when it rotates.
