---
title: CAN bus
sub: How a car's computers share two wires
kit: CANable 2.0 and an OBD-II cable for step 5
apps: terminal
see: logic-levels, uart, logic-analyzers
facts:
  Origin: Bosch, 1983; shown at SAE in 1986
  Speed: up to 1 Mbit/s; 500 kbit/s in many cars
  Wires: CAN_H and CAN_L, 120 Ω at each end
  IDs: 11-bit, or 29-bit extended
  OBD-II: pins 6 and 14; queries to 0x7DF
---
A modern car carries dozens of small computers, called electronic control units: engine, gearbox, brakes, airbags, doors, dashboard. In the early 1980s every signal between them still needed its own wire, and wiring looms were growing heavy and expensive. Bosch began work on a shared bus in 1983 and presented the Controller Area Network at an SAE congress in Detroit in 1986. The first production car to use it was the Mercedes-Benz W140 S-Class of 1991, and ISO standardised it as ISO 11898 in 1993. It now also runs trucks, tractors, lifts and factory machines.

## A differential pair

The bus is two twisted wires, CAN_H and CAN_L. In the recessive state, a logical 1, no node drives the bus and both wires rest near 2.5 V. In the dominant state, a logical 0, a transmitting node pulls CAN_H up to about 3.5 V and CAN_L down to about 1.5 V. Receivers look only at the difference between the two, so interference that reaches both wires equally cancels out. A 120 Ω resistor at each end of the bus absorbs reflections. With the power off, a meter across CAN_H and CAN_L of a healthy bus reads about 60 Ω, the two resistors in parallel.

Each node has a CAN controller, either inside its microcontroller or a separate chip, and a transceiver that turns the controller's logic levels into the differential signal. A transceiver alone cannot take part in a bus.

## Arbitration

CAN messages carry no sender or receiver address. Each has an identifier naming what it contains, such as engine speed or a door switch, and every node hears every message and keeps the ones it needs. Any node may start sending when the bus is idle. If two start at the same moment, each reads the bus back while it sends its identifier, bit by bit. A dominant 0 overrides a recessive 1, so a node that sends a 1 and reads back a 0 has lost; it stops and becomes a receiver. The winner's frame goes on undamaged, and no time is wasted on a collision. The lowest identifier always wins, which makes the identifier a priority as well as a name.

## Frames

A classical data frame with an 11-bit identifier has a fixed shape. Five identical bits in a row are always followed by one inserted bit of the opposite value, called a stuff bit, so that receivers see enough edges to stay in step.

![The fields of a classical CAN data frame](can-bus-frame.png)

After the identifier come control bits, of which the last four give the number of data bytes, then 0 to 8 bytes of data, a 15-bit checksum, and an acknowledge slot. The transmitter sends that slot recessive, and any node that received the frame intact overwrites it with a dominant bit. CAN 2.0B, from 1991, added 29-bit extended identifiers, used by trucks under the J1939 standard. CAN FD, announced by Bosch in 2012, allows 64-byte payloads and a faster data phase.

Nothing in a frame says who sent it, and nothing authenticates it. Any device on the bus can send any identifier.

> In 2015 Charlie Miller and Chris Valasek reached the CAN bus of a Jeep Cherokee through its cellular-connected radio and sent frames that worked the steering, brakes and engine. Fiat Chrysler recalled about 1.4 million vehicles.

## Defences

The frame has no field for a signature, so defences are built around it and on top of it. Many cars place a gateway between the diagnostic socket, the radio and the safety-critical buses, passing only the messages each side needs. AUTOSAR, the software standard shared by much of the car industry, defines Secure Onboard Communication (SecOC): a sender adds a shortened message authentication code and a freshness counter to a frame, and receivers that share its key reject forged or replayed frames. Intrusion detection also works well on CAN, since most messages repeat at a fixed interval; an identifier that suddenly appears twice as often, or a new one, stands out.

## OBD-II and SocketCAN

Every car sold in the United States since the 1996 model year has an OBD-II diagnostic socket under the dashboard, and since 2008 the diagnostics have had to run over CAN. CAN_H is on pin 6 and CAN_L on pin 14. A scan tool broadcasts requests to identifier 0x7DF, and the engine controller answers from 0x7E8. Service 01, parameter 0x0C, returns engine speed as two bytes A and B, where rpm = (256 × A + B) / 4.

Linux treats CAN adapters as network interfaces, named `can0` and up. The framework, SocketCAN, was contributed by Volkswagen Research and merged in Linux 2.6.25 in 2008, and the can-utils package (`candump`, `cansend`, `cangen`) is already on the Zero. The CANable 2.0 is a small open-hardware USB adapter. It ships with slcan firmware, attached with `slcand`, and can be reflashed with candleLight, which Linux drives directly through its `gs_usb` driver.

## Try it

A virtual bus behaves like a real one in software, without arbitration or wires.

1. Open **terminal** and create a virtual interface:

```
sudo modprobe vcan
sudo ip link add vcan0 type vcan
sudo ip link set vcan0 up
```

2. Start a listener in the background with `candump vcan0 &`.
3. Send a frame: `cansend vcan0 7DF#02010C`. candump prints the interface, the identifier `7DF`, the length `[3]` and the bytes `02 01 0C`: an OBD-II request for engine speed, which nothing on this bus will answer.
4. Run `cangen vcan0 -n 20` for twenty random frames, and watch the identifiers and lengths vary. Stop candump with `kill %1`.
5. With a CANable on candleLight firmware and an OBD-II cable on your own car, bring the bus up in listen-only mode, so the adapter never sends or acknowledges, and watch with `candump can0`:

```
sudo ip link set can0 up \
  type can bitrate 500000 \
  listen-only on
```

Sending on a car's bus changes what its computers see. Do it only on a car you own, standing still, and start with the request from step 3, padded with zeros to eight data bytes as most cars expect.
