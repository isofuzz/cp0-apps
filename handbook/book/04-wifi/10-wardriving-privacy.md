---
title: Wardriving and privacy
sub: What a map of networks says about people, and how to opt out
apps: opsec, probes, wardrive
see: wardriving, wifi-frames, ble
facts:
  Opt-out: append _nomap to the SSID
  _nomap: Google 2011, Apple 2024
  Random MAC: iOS 14, Android 10
  BLE address: rotates, ~15 min
  Hidden SSID: still named by clients
---
A home router almost never moves, and its BSSID is printed into every beacon it sends. Once a wardrive or a phone has placed that address on a map, the address becomes a landmark. This is the principle behind the Wi-Fi positioning that phones use to find themselves indoors: Apple and Google keep databases of billions of access points and their positions, gathered from the phones themselves as they pass, and a phone that hears three known routers can look up where it is without GPS.

## What the map gives away

The same landmark works in reverse. A router placed on a map ties a network name to a building, and network names are often personal: a surname, a flat number, a business. Phones that share their connection broadcast names such as "Anna's iPhone", earbuds and watches often advertise their owner's chosen name over Bluetooth, and the first three bytes of each address give the manufacturer. A single drive down a residential street records which houses have which brands of television, camera, car and phone.

Repeated drives add time. A device seen at the same spot every evening probably lives there. An address that turns up in two different places has moved, which marks it as a travel router, a phone hotspot or a car. In 2024 Erik Rye and Dave Levin of the University of Maryland showed how far this goes: by querying Apple's positioning service they learned the locations of more than two billion BSSIDs over about a year, and followed devices as they moved in and out of Ukraine and Gaza. After their disclosure, Starlink began randomising the BSSIDs of its terminals.

## Opting a network out

The accepted opt-out is a suffix. A network whose name ends in `_nomap`, as in `home-wifi_nomap`, asks location databases to leave it out. Google introduced the convention in 2011 and Apple documented that it honours it in 2024; WiGLE honours it too. It is a request, not a protection: the network is still heard by every receiver in range, and only services that choose to respect the suffix drop it.

Hiding the network name does not help, and it makes the clients worse. A hidden network leaves its SSID out of the beacon, but every device that knows the network has to ask for it by name in a probe request, everywhere it goes, and the name also appears in the association frames when a device joins. A phone configured for a hidden home network is announcing that name in shops and stations all day.

## Defences for a device

Phones now hide their real MAC address in most Wi-Fi traffic. Android 10 (2019) and iOS 14 (2020) give each saved network its own random address, and probe requests carry random addresses that change between scans. The protection has limits. The per-network address stays the same for that network, so the device is recognisable every time it returns to it. A probe that names a network gives the trail back regardless of the address, and work by Mathy Vanhoef and colleagues in 2016 showed that the other contents of probe requests, the list of supported features and the sequence numbers, are often distinctive enough to follow a device across address changes.

Bluetooth Low Energy has its own version: a device can advertise under a *resolvable private address* that paired devices recognise and everyone else sees change, with the Bluetooth specification recommending a new one about every fifteen minutes. A name or a manufacturer field in the advertisement undoes it in the same way.

The practical habits follow from all this. Forget saved networks that are no longer used, especially hidden ones and open ones, and turn off automatic joining for open networks. Keep per-network random addresses switched on. On Android, the location settings named Wi-Fi scanning and Bluetooth scanning let the phone keep scanning even when Wi-Fi and Bluetooth are switched off; turning them off stops that. On an iPhone, the Wi-Fi button in Control Center only disconnects; switching Wi-Fi off in Settings is what stops it.

## Try it

The `opsec` app audits what the Zero itself gives away, which is the same set of leaks described above.

1. Open `opsec`. The summary lists its checks, each marked ok, info or LEAK. Look at **wifi scan mac** (whether scans use a random address) and **wifi profiles** (whether each saved network has its own random address, keeps the hostname private, and isn't hidden).
2. Press `enter` on a check to read why it matters and what was found; `enter` again offers the fix, after a confirm.
3. Press `t` for travel mode: every saved network gets its own random address and stops sending the hostname, Bluetooth goes quiet and local name announcements stop. `h` puts back exactly what travel mode changed.
4. Open `probes` near a phone you own and watch its entry. Note whether the address is marked `(random)` and whether any network names appear, then forget an old network on the phone and look again.

To see the street-level view, make a short `wardrive` run around your own home and count how many devices in it announce a name that points to a person. Adding `_nomap` to your own network's name is the extension: on the next run `wardrive` leaves it out of the log, the map and any WiGLE upload, as WiGLE itself does.
