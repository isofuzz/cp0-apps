---
title: Wardriving
sub: Mapping the networks of a whole neighbourhood
kit: Wi-Fi adapter, USB GPS receiver
apps: wardrive
see: wardriving-privacy, gnss, finding-transmitters
facts:
  Logged: address, name, security, signal
  Position: GPS via gpsd or NMEA serial
  Radios: Wi-Fi, BLE, 802.15.4
  File: WiGLE CSV, plus GPX and KML
  Database: WiGLE, since 2001
---
*Wardriving* is moving through an area, on foot or in a car, recording every network heard along with where it was heard. An access point beacons its name, channel and security in the clear about ten times a second, and a Bluetooth device advertises itself anywhere from several times a second to once every few seconds, so a receiver that logs each one with a position builds a map of the radios along a whole street. Listening to these broadcasts is passive and legal in most places.

## The name

The word comes from *war dialing*, the 1980s practice of having a modem call every number in a range looking for other modems, itself named after the film WarGames. The security researcher Peter Shipley is usually credited with turning the idea to Wi-Fi around the turn of the 2000s, wiring a GPS to a laptop so the drive logged itself.

The lasting product of the hobby is *WiGLE*, the Wireless Geographic Logging Engine, a public database running since 2001 that stitches together the drives of many contributors. It accepts a simple CSV format that most wardriving tools write, and it holds hundreds of millions of access points along with the places they were heard from.

## What a run records

Each sighting is a row: the device's address, its name if it has one, its security, the channel, the signal strength in dBm, and the time, latitude, longitude, altitude and GPS accuracy at that moment. For Wi-Fi the address is the BSSID and the name is the SSID; a network that hides its name is still logged by address. Bluetooth Low Energy devices are logged by their advertising address and any name they broadcast, and a separate 802.15.4 sniffer adds Zigbee and Thread radios.

The position comes from a GPS receiver, read through `gpsd`, the standard Linux location daemon, or straight from a serial receiver speaking NMEA sentences. Alongside the sightings the logger keeps the route itself, a thinned track point every 5 m or 15 s, so a finished run shows where the receiver went as well as what it heard.

## Placing an access point

A single sighting says only that the network was in range of that spot, which for Wi-Fi can be anywhere within a hundred metres or more. Many sightings narrow it down. *Trilateration* proper works from distances: with three measured distances to three known points, the transmitter sits where the three circles cross. Signal strength is a poor ruler, since walls, bodies and reflections move it by 10 dB or more, so practical tools settle for a weighted average instead.

Every sighting's position is weighted by how loud the network was there, so the estimate is pulled toward the places it was heard best. The Zero's logger converts each reading from decibels to a linear amplitude before weighting, which means a reading 20 dB stronger counts ten times as much. It also keeps the single position where the signal peaked. Driving past from several sides gives a much better fix than a straight line down one street, because the sightings then surround the transmitter instead of all lying to one side of it.

## Try it

`wardrive` uses every radio present at once: each Wi-Fi adapter (an external one scans 2.4 and 5 GHz quickly; the onboard radio scans more slowly so the Zero's own connection stays up), the built-in Bluetooth, and an nRF52840 dongle if one is plugged in. It never connects to or transmits at anything it logs.

1. Open `wardrive`. The setup screen lists what was found: the GPS state (waiting for a fix, or 3D with the satellite count), the Wi-Fi adapters, Bluetooth on or off (`b` toggles it).
2. Press `space` to start. `tab` cycles the dashboard, the list and the map. The dashboard's big number is every device heard so far; the green figure under it counts the ones *new*, never logged on any earlier run.
3. Walk a block or two. In the list, `s` changes the sort (signal, newest, name) and `enter` opens a device: its address and maker, security, best signal and how often it was heard, and the place it was strongest.
4. Press `space` and choose **stop and save**. The run's files appear in `~/.local/share/wardrive`: a WiGLE CSV, a GPX route, a KML map for Google Earth and a JSON summary. Past runs are under `r` on the setup screen.

Logging is written to disk as it happens. Pull the power mid-walk, open `wardrive` again, and the setup screen offers the unfinished run; `enter` resumes it. A watchlist also runs during every walk: Flock plate cameras, gunshot sensors and camera setup networks flash the screen red and beep, and further rules (`ssid`, `name` or `mac` prefix, one per line) go in `~/.config/wardrive/watchlist.txt`. Uploading to WiGLE is a separate step, `w` on a saved run, after an API token is stored with `cp0-secret set wigle`.

A Cardputer ADV running Bruce makes a second logger. With a Cap LoRa-1262 fitted for its GPS, **GPS**, then **Wardriving**, then **Scan WiFi Networks**, writes the same WiGLE CSV format to its SD card under `/BruceWardriving`; if no fix arrives, check **Config**, **GPS Pins**. Walk the same route with both and compare the counts. The ADV hears only 2.4 GHz.
