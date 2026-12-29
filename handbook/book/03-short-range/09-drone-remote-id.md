---
title: Drone Remote ID
sub: The licence plate that drones broadcast
apps: droneid (and codrone, for contrast)
see: drone-radios, ble, ads-b, gnss
facts:
  Rule: FAA 14 CFR Part 89, published Jan 2021
  Operators: required in the US since 16 Sep 2023
  Standard: ASTM F3411 (OpenDroneID)
  Transports: BLE 4 and 5, Wi-Fi beacon, Wi-Fi NAN
  Message: 25 bytes; BLE service UUID 0xFFFA
---
Remote ID is a radio licence plate for drones. A drone that carries it broadcasts, about once a second, who it is, where it is, how high and fast it is flying, and where the person flying it is standing. Anyone nearby with an ordinary phone can read it. The idea is close to ADS-B in manned aviation: an open broadcast that lets others see traffic without asking a central system.

In the United States the rule is Part 89 of the federal aviation regulations, published by the FAA on 15 January 2021 and in force from April that year. Manufacturers had to build compliant drones from September 2022, and operators had to comply from 16 September 2023, with the FAA holding off on enforcement until 16 March 2024. It applies to every drone that must be registered, which means anything over 250 g and anything flown commercially. Small drones under 250 g flown only for fun are exempt.

## Three ways to comply

A *standard Remote ID* drone has the broadcast built in and will not take off if it fails. Older drones can carry a *broadcast module*, a small add-on that reports the take-off point in place of the operator's position and limits the flight to within the operator's sight. The third way is to fly without Remote ID inside an FAA-Recognized Identification Area, typically a model aircraft field.

An earlier draft of the rule would also have required drones to report over the internet. The final rule dropped that, leaving a broadcast only, which a receiver picks up directly with no network involved.

## The message

The message format comes from ASTM F3411, a standard written with the drone industry, and the open-source implementation of it is called OpenDroneID. Europe uses an almost identical standard, ASD-STAN EN 4709-002. Each message is exactly 25 bytes. The first half-byte gives its type:

- 0 Basic ID: the kind of aircraft (multirotor, aeroplane, helicopter and more) and its ID, up to 20 characters.
- 1 Location: latitude and longitude in ten-millionths of a degree, altitude, speed, heading and a timestamp.
- 3 Self-ID: a short free-text note about the flight.
- 4 System: the operator's position and altitude.
- 5 Operator ID: the operator's registration number.
- 15 Message pack: several of the above in one packet.

The FAA requires the drone's ID, its position, altitude and velocity, the control station's position and altitude, an emergency flag and a time mark. The ID is either the drone's serial number, in the ANSI/CTA-2063-A format of a four-character maker code, a length character and the maker's own number, or a session ID that the FAA can link to the owner but the public cannot. Message type 2 provides for authentication, but it is optional, and nothing in a plain broadcast proves that the sender is the drone it claims to be.

## On the air

F3411 allows four carriers, all in licence-free bands. Bluetooth 4 legacy advertising sends one message per advert, cycling through the types. Bluetooth 5 Long Range uses the coded PHY and fits a full message pack into one extended advert. Wi-Fi can carry the same messages in a vendor-specific element of beacon frames, or as Neighbor Awareness Networking frames, at 2.4 or 5 GHz.

On Bluetooth the messages ride as *service data* under the 16-bit UUID 0xFFFA, assigned to ASTM, after an application code of 0x0D and a one-byte counter. Any phone that scans for BLE adverts can read them without extra hardware.

The `codrone` app on the Zero sits at the other end of Bluetooth. It flies a CoDrone Pro over a BLE connection: control values go to one GATT characteristic about twenty times a second, and state and battery come back as notifications on another.

## What it gives away

Remote ID tells anyone within radio range where the pilot is standing, live, and often the operator's registration number. A broadcast module reports the take-off point instead, which is often the pilot's car or front garden. In the US the public can read the broadcast but cannot look up who owns the drone: linking a serial number or registration to a person is reserved for the FAA and law enforcement. Pilots who want less exposure launch away from home, or fly at a recognised field where no broadcast is needed.

The broadcast is also unauthenticated. A phone app or a small radio can announce drones that do not exist, so a Remote ID that cannot be matched to something in the sky deserves suspicion.

## Try it

Receiving Remote ID is legal and the broadcast is public. Watch, and leave operators to fly in peace.

1. Open `droneid` and press `space`. It turns on Bluetooth scanning and shows listening, then no drones heard.
2. Go where drones fly: a park with a model field, a beach, a construction site with a survey drone. Each drone heard appears with its ID and signal strength.
3. Press `enter` on one. The detail fills in as messages arrive: the ID and aircraft type from Basic ID, position, altitude, speed and heading from Location, the registration number from Operator ID, and from System the operator's position (or the take-off point), the operating area and, in the EU, the category and class. Older Bluetooth 4 broadcasters send one type per advert, so the fields arrive a few at a time. `up` and `down` step to the next drone.
4. Press `v` for the raw beacon: each message the drone sent, as 25 bytes of hex, then every decoded field by name. The first byte's high digit is the message type, 0 to 5. The Bluetooth address at the top belongs to the transmitter and is unrelated to the Remote ID.

`droneid` reads the Bluetooth path only. Remote ID sent over Wi-Fi needs a monitor-mode adapter and is not decoded yet.
