---
title: Counter-surveillance
sub: Checking a room, a car or a bag for planted devices
kit: RTL-SDR Blog V4; Alfa adapter (optional, for findcam)
apps: trackers, findcam, bugsweep, cellwatch
see: trackers, finding-transmitters, wifi-cameras, cellular
facts:
  Method: look, baseline, sweep, compare, look
  Radio-silent: recorders, loggers, devices off
  Car spots: OBD-II port, bumpers, wheel arches
  US v. Jones: GPS on a car is a search (2012)
---
A sweep for planted devices is a search for several different things at once. A Bluetooth tag, a GPS tracker with a mobile modem, a Wi-Fi camera, a radio microphone and a plain recorder each leave different evidence, and no single instrument sees all of them. A careful search combines radio detectors that each cover one family with a physical inspection that covers what radio cannot.

## What each detector sees

- Bluetooth tags such as AirTags, Tiles and SmartTags advertise every few seconds. A scan sees them; the test that matters is whether one keeps turning up while its listener moves. That is the job of `trackers`.
- Wi-Fi cameras beacon, probe and upload. `findcam` flags them by setup network name, by the maker in the MAC address and by a steady upload.
- Radio microphones and analogue video senders transmit continuously or when sound triggers them. `bugsweep` compares a room's spectrum with a baseline taken elsewhere.
- GPS trackers with a mobile modem report their position over LTE-M, NB-IoT or older GSM, in bursts. Many sleep while the vehicle is parked and wake on a motion sensor. Between reports they are silent, so a sweep catches them only by luck, and most uplinks above 1.7 GHz are beyond the dongle.
- A fake base station is surveillance of a different kind, aimed at every phone nearby rather than planted on one person. `cellwatch` looks for its GSM form.

What none of them can see matters as much. A recorder that stores audio to a memory card, a GPS logger collected later, a camera wired to a network cable and any device that is switched off at the time all send nothing to receive. Only eyes and hands find those.

## The physical search

A tracker on a car needs power or a battery and a view of the sky. The common places are the OBD-II diagnostic port under the dashboard, which supplies power to plug-in trackers, and on the outside the bumpers, wheel arches, the frame behind the number plate and any flat steel surface where a magnetic box can cling. Inside, the spare-wheel well and the gaps under the seats are worth a torch and a mirror.

In a room, a camera needs a view and power. Smoke detectors, clocks, USB chargers, power strips and picture frames that face the bed or the desk come first, along with anything recently added. A lens returns a bright glint when a torch is held beside the eye and swept slowly across the room. Many phone cameras show the infrared LEDs of a night-vision camera as a faint purple glow. A thermal camera, where available, shows a running device as warmer than its surroundings.

A bag is searched by touch: linings, seams, the base under a stiffener, and the pockets that are never used.

## Method

The order of work follows the professional sweep. Look first, so that the room is understood before instruments are switched on. Take a radio baseline somewhere trusted, such as outdoors or a hallway, then sweep the target and compare. Repeat at a different time of day, since many devices transmit in bursts. Keep the searcher's own phone in airplane mode or in another room, or it becomes the loudest suspect.

Finding a device is a decision point. Removing it tells whoever placed it that it was found, and its last reported position becomes the place it was removed. Photographing it in place and recording the time, before touching anything, preserves evidence.

> In United States v. Jones, decided in January 2012, police had fitted a GPS tracker to a suspect's Jeep and followed it for 28 days. The Supreme Court held that installing it was a search under the Fourth Amendment.

## Try it

Search only a room, a car or a bag of your own. Put your phone in airplane mode first.

1. Open `bugsweep`, choose the **bugs** preset with `z` and `c`, and press `b` in a hallway or outside for the baseline. Then press `s` in the room. Suspects are listed by frequency and decibels above the baseline.
2. Open `findcam` and press `space` to watch. Walk the room slowly. Anything flagged shows its reason on the right; `enter` gives the full detail, and `l` there opens the locate meter. For cameras that are wired or only record to a card, press `h` on the first screen and follow the search by hand.
3. Open `cellwatch` and press `s`. With the region set to `us`, an empty list is the expected result and any GSM cell is flagged.
4. For a car, leave the Zero inside, open `trackers`, press `space` and drive for fifteen minutes through more than one area. Press `enter` for the list. Your own phone and car electronics will be there; press `m` on each. A device marked FOLLOWING that is not yours deserves a physical search: open it and press `l` for a signal meter that rises on approach.
5. Finish with the inspection above, using a torch on every surface the radio tools could not judge.

A clean result from all four apps means only that nothing transmitted in a way they recognise while they listened.
