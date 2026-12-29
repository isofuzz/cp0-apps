---
title: Zigbee and Thread
sub: IEEE 802.15.4, the radio under the smart home
kit: nRF52840 USB dongle
apps: nrf52840
see: ble, wifi-basics, packet-capture, mesh-networks
facts:
  Standard: IEEE 802.15.4, first published 2003
  Channels: 11–26, 2405–2480 MHz, 5 MHz apart
  Modulation: O-QPSK, 2 Mchip/s spread
  Data rate: 250 kbit/s
  Frame: 127 bytes at most
  Matter 1.0: October 2022
---
Light bulbs, door sensors, smart plugs and thermostats rarely use Wi-Fi. A battery door sensor that had to keep a Wi-Fi connection alive would last weeks; on IEEE 802.15.4 it lasts years. That standard, first published in 2003, describes a slow, short-range, low-power radio and the simplest possible way of taking turns on it. It defines only the two lowest layers. Zigbee, Thread and a few others build their networks on top of it.

## The radio

Most 802.15.4 devices use the 2.4 GHz version, which has sixteen channels numbered 11 to 26. Channel 11 sits at 2405 MHz and each next one is 5 MHz higher, up to 2480 MHz. The numbering starts at 11 because channels 0 to 10 belong to the standard's sub-GHz bands.

![802.15.4 channels against Wi-Fi 1, 6 and 11](zigbee-thread-channels.png)

The modulation is offset QPSK with direct-sequence spreading. Each group of four data bits is sent as one of sixteen fixed patterns of 32 *chips*, short pulses that carry no meaning one by one. At two million chips per second that works out to 250 kbit/s. A receiver that loses a few chips to interference can still tell which of the sixteen patterns was closest, which helps these weak radios survive next to Wi-Fi. Each channel is about 2 MHz wide, and channels 15, 20, 25 and 26 fall between or beyond Wi-Fi channels 1, 6 and 11.

A frame holds at most 127 bytes. Its header names the frame type (beacon, data, acknowledgement or MAC command), a sequence number, a 16-bit network identifier called the PAN ID, and short 16-bit or long 64-bit addresses for sender and receiver. Before sending, a radio listens for a moment and backs off if the channel is busy.

## Zigbee

Zigbee is the older network built on this radio. The Zigbee Alliance formed in 2002 and released its first specification two years later. A Zigbee network has one *coordinator*, usually the hub, which starts the network and picks its channel. Mains-powered devices such as bulbs and plugs act as *routers* and relay traffic for others, so the network grows into a mesh as more of them are added. Battery devices are *end devices*: they sleep most of the time, wake to report, and talk only to a parent router that holds their messages.

The application layer describes devices as *clusters*: an on/off cluster, a level cluster for dimming, a temperature cluster, each with set attributes and commands. This shared library is why a sensor from one maker can work with a hub from another.

All devices in a Zigbee network share one AES-128 network key. A new device receives it from the hub while joining, encrypted with a link key. For years that link key was a default printed in the specification, so anyone recording the channel at the moment a device joined could recover the network key. Zigbee 3.0 added *install codes*, a per-device secret printed on the device or its box, to close that gap. A careful setup uses them where the hub supports them, opens the network for joining only while a device is being paired, and keeps the coordinator's firmware current. Matter avoids the problem differently: each device has its own setup passcode, carried in its QR code, and joining is encrypted from the first message.

## Thread and Matter

Thread, announced in 2014 by a group that included Google's Nest, uses the same radio but carries IPv6. Packets are squeezed to fit the small frames with 6LoWPAN header compression, and every device has its own IPv6 address. There is no fixed coordinator. Up to 32 routers share the work, one of them is elected *leader* to decide which devices may become routers, and if it disappears another takes over. A *border router*, often a smart speaker or TV box, connects the Thread mesh to the home's Wi-Fi and Ethernet.

Matter sits a layer higher. It is an application standard from the Connectivity Standards Alliance, which is what the Zigbee Alliance renamed itself in 2021, and version 1.0 appeared on 4 October 2022. A Matter device can run over Thread, Wi-Fi or Ethernet and uses Bluetooth LE only while it is being set up from a QR code. Its data model of clusters and attributes descends directly from Zigbee's, so a Zigbee bulb and a Matter bulb describe on, off and brightness in much the same terms.

## Try it

The `nrf52840` app turns the dongle into a Zigbee and Thread sniffer. Use only a Zigbee or Thread network that you own.

1. Plug in the dongle and open `nrf52840`. Choose **Zigbee / 802.15.4**. If the dongle runs other firmware, the app offers to flash nRF Sniffer for 802.15.4; tap the dongle's RESET button to put it in its bootloader first, then press `y`.
2. Look up your network's channel in the hub's settings and select it with `left` and `right`.
3. Press `o` to start capturing. The counter climbs and the list shows each frame's type, length and signal strength. Switch a light on and off: each command appears as a data frame followed at once by a short acknowledgement.
4. Press `o` again to stop. The capture is saved as a pcap file in `~/apps/nrf52840/data`. Open it on the Zero with `tshark -r` and the file name. The PAN ID and addresses are readable; the payload above them is encrypted with the network key.
