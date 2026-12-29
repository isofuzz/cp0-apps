---
title: Drone radios
sub: Control links, video links and the signals they leave
kit: CC1101 cap (900 MHz), HackRF One (2.4 and 5.8 GHz), a drone and radio of your own
apps: signals, spectrum, droneid
see: drone-remote-id, lora, finding-transmitters, monitor-mode
facts:
  Control: 2.4 GHz; 868 or 915 MHz for long range
  ELRS rates: up to 1000 packets/s (2.4 GHz)
  Analog video: 5.8 GHz, bands of 8 channels
  Raceband: 5658–5917 MHz, 37 MHz apart
  DroneID: decoded 2023 (Bochum and CISPA)
---
A small drone usually carries two radio links. The *control link* brings stick commands up from the pilot's transmitter and sends telemetry back down: battery voltage, signal quality, sometimes a GPS position. The *video link* sends the camera picture down to goggles or a phone. Hobby drones often use separate systems for each, built by different companies; DJI's consumer drones combine both, and add a broadcast of their own.

## The control link

Hobby radio systems moved to the 2.4 GHz band in the mid-2000s. Spektrum, FrSky, FlySky and others each have their own protocol, all variations on the same idea: the transmitter and receiver are bound to each other once, then hop together across the band in a sequence only the pair knows, so that two dozen pilots at one field do not interfere.

For long range, pilots moved to the sub-GHz bands, 868 MHz in Europe and 915 MHz in the Americas, where signals pass trees and buildings better. Team BlackSheep's Crossfire, a proprietary system, made that common, updating up to 150 times a second. *ExpressLRS*, an open-source project, is now the common choice. It runs on Semtech LoRa chips and uses LoRa modulation at most of its rates, so everything in the LoRa chapter applies: a lower packet rate means a higher spreading factor and more range. On 900 MHz it runs at up to 200 packets a second; on 2.4 GHz at up to 500 with LoRa and 1000 with a faster mode called FLRC, which trades range for latency.

Telemetry shares the same channel. Every so many packets the receiver answers instead of listening, at a configurable ratio from 1:2 to 1:128. A transmitter and receiver are paired by a *binding phrase*, which seeds the hop sequence and the link's identity. ExpressLRS does not encrypt; the phrase keeps links apart rather than secret.

## The video link

Analog video is still widely flown for first-person view (FPV). A small transmitter on the drone sends ordinary composite television, frequency-modulated, at around 5.7 to 5.9 GHz. The channels are grouped into named bands of eight: A, B, E, F and R, the last called *Raceband*, which runs from 5658 to 5917 MHz in steps of 37 MHz so that eight pilots can race at once.

Analog persists because it is fast and fails gently. The picture arrives within a few milliseconds, and a weak signal turns to snow and rolling lines rather than freezing. Digital systems, such as DJI's O3 and O4 air units, Walksnail Avatar and HDZero, give a far sharper picture and record clean video, at the cost of some tens of milliseconds of delay in most modes and a picture that stops when the link drops.

DJI's consumer drones use one combined link, sold as OcuSync and later O-series, that carries control, telemetry and video together in 2.4 and 5.8 GHz and switches between them. DJI states that it is encrypted.

## DroneID

DJI drones also send a separate broadcast called DroneID, meant for authorities: it carries the drone's serial number, its position, altitude and speed, its home point and the position of the pilot's phone. DJI sold a receiver for it, AeroScope, to airports and law enforcement, and stopped making it in March 2023. DJI had once said the broadcast was encrypted. In February 2023 Nico Schiller and colleagues at Ruhr University Bochum and the CISPA Helmholtz Center presented at NDSS a decoder built from cheap radio hardware, and showed the data was readable by anyone; their code is public. In the US, Remote ID now does much the same job in the open.

## Detection and the law

Drone detectors combine several senses. RF detectors recognise control and video links by their hopping patterns and bandwidths, and with several antennas can give a bearing. Remote ID and DroneID give identity and the pilot's position outright. Radar sees the airframe but struggles to tell a small drone from a bird, microphones pick up the whine of propellers at short range, and cameras confirm. A home-built receiver can tell that a link is active, roughly what kind, and how strong. Analog video and an open-source control link carry no identity at all.

Taking a drone down is another matter. In the United States jamming any radio is illegal under the Communications Act, and a drone is legally an aircraft, so damaging one is a federal crime. Countermeasures are reserved to authorised federal agencies and, under recent law, some trained state and local police.

For a pilot, protecting the link means an unshared binding phrase, current firmware, a failsafe that lands or returns the drone when the link is lost, and a video channel agreed with anyone flying nearby.

## Try it

Everything here only receives. Use your own drone and radio.

1. Open `droneid` and press `space`. A drone that broadcasts Remote ID over Bluetooth appears within seconds of take-off.
2. Fit the CC1101 cap, open `signals` and choose **frequency analyzer**. Switch on a 900 MHz ExpressLRS or Crossfire transmitter and receiver. The 915 MHz bar (868 in Europe) flickers whenever a hop lands near its frequency, and keeps flickering with the sticks at rest, because the link never stops sending.
3. With a HackRF One plugged in, open `spectrum`, choose **wide scan** and press `b` for **2.4 wifi/bt**. A 2.4 GHz control link shows as narrow dots scattered across the band, unlike the wide fixed blocks of Wi-Fi.
4. Press `b` again for **5 ghz wifi**, which reaches 5850 MHz. An analog video transmitter on a low channel, such as Raceband 1 at 5658 MHz, shows as a solid streak about as wide as a Wi-Fi channel, and stays there until the drone is unplugged.

An RTL-SDR tops out around 1.7 GHz, so it can follow the 900 MHz control link but neither of the higher bands.
