---
title: Wi-Fi cameras
sub: Finding cameras by maker, by upload, and by the street
kit: Alfa (+ GPS for the ALPR list)
apps: findcam
see: wifi-frames, trackers, ble
facts:
  Clue 1: setup network name
  Clue 2: maker, from the MAC (OUI)
  Clue 3: steady upstream, like video
  ALPR: plate-reader cameras
  Flock: solar, LTE, street cameras
---
A Wi-Fi camera is hard to hide on the air. It has to connect to something, it beacons or probes like any other device, and it uploads a video stream whose shape is unlike ordinary browsing. Three separate clues give it away, and none of them requires joining its network or seeing its picture.

## Three tells

The first is the name. A camera that has not been set up yet, or that fell back to its own access point, broadcasts a setup network, often the model or brand followed by a few digits. The name alone frequently says what it is.

The second is the maker, read from the MAC address. The first three bytes of any MAC are the *organizationally unique identifier*, the OUI, a block the IEEE assigns to one manufacturer. A device whose OUI belongs to a known camera vendor is probably a camera, whatever name it advertises. The IEEE publishes the OUI registry, so the lookup is just a table.

The third is the traffic shape. A phone or laptop sends a little and receives a lot in bursts. A camera uploading a live stream sends a steady, substantial flow the other way, hour after hour. A device that uploads like that, without a person touching it, stands out even when its name and maker give nothing away.

## Cameras that watch the street

*ALPR* stands for automatic licence-plate recognition: cameras that read and log the plate of every passing car. The technique was invented in 1976 at Britain's Police Scientific Development Branch, and it first led to an arrest, over a stolen car, in 1981. The best known in the United States are made by Flock Safety, small solar-powered units bolted to poles that photograph plates and upload them over a cellular link to a searchable database. Because they run on their own battery and radio, they announce themselves differently from a home camera: through Flock-style probe requests on Wi-Fi, and through the Bluetooth signatures of their battery packs and of the company's Raven acoustic gunshot sensors.

Many of these cameras are also mapped by hand into OpenStreetMap, so a device that knows its own position can list the known ones nearby without hearing anything at all.

## Limits and other checks

A radio sweep only finds cameras that use a radio. A camera wired to the network by Ethernet, one that records to a memory card and uploads nothing, or one that sends its pictures over a cellular modem is silent on Wi-Fi. A camera on a network the receiver cannot see the clients of may show only as an ordinary device. A quiet sweep lowers the odds of a hidden Wi-Fi camera; it does not rule one out.

Physical checks cover some of the gap. A camera lens reflects light straight back toward its source, so a torch held beside the eye and swept slowly across a dark room makes a lens show as a small bright point. Smoke detectors, clocks, chargers and air fresheners that face the bed or the shower are the usual hiding places. On a network the reader controls, the router's list of connected devices is the most direct check of all: a camera has to join something to send its pictures anywhere.

For camera owners the same tells are exposure. A setup network left broadcasting, a default password, or a camera on the same network as everything else all make it easier to find and to reach. Plate readers offer no such controls to the people they photograph; the public maps of where they stand are the main counterweight.

## Try it

`findcam` gathers all of these. The onboard radio always checks for camera setup networks and camera makers; the Alfa, if plugged in, adds the upload-shape and Flock-probe checks; Bluetooth adds the Flock hardware; and a GPS fix enables the mapped-ALPR list. Everything on the air is listen-only.

1. Open `findcam` and press `space` to **watch**. It rates the room CLEAR, SUSPECT or ALERT and lists flagged devices worst first, each with the reason on the right.
2. Press `enter` on a device for the full **detail**: every reason it was flagged, its vendor, signal, upload shape and, if a network was joined, open ports.
3. Press `l` on a flagged device for **locate** mode: a large signal meter that reads warmer as the Zero nears the device and colder as it moves away, with the beep rising in pitch.
4. Press `k` for the **known** list of mapped ALPR cameras near you, sorted by distance, drawn from the offline OpenStreetMap list and your GPS fix.

Carry it down a street with the known list open, or around a room in locate mode. A clean result is worth little as proof: it means only that nothing announced itself while you listened.
