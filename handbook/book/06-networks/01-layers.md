---
title: Layers and frames
sub: OSI, TCP/IP and the Ethernet II frame
apps: tcpdump in a terminal
see: arp, ip-subnets, packet-capture, wifi-frames
facts:
  OSI model: ISO 7498, 1984, seven layers
  TCP/IP: RFC 1122, 1989, four layers
  Ethernet: Xerox PARC, 1973, 2.94 Mbit/s
  Frame: 64–1518 bytes (no VLAN tag)
  MAC: 48 bits, first 24 are the OUI
  EtherType: 0x0800 IPv4, 0x0806 ARP
---
Data sent across a network is wrapped several times before it leaves the machine. A web request goes to TCP, which adds a header with port numbers. TCP passes the result to IP, which adds source and destination addresses. IP passes that to the network card, which adds a frame header with hardware addresses and a checksum at the end. The receiver unwraps the layers in reverse order. The nesting is called *encapsulation*, and the layers it produces are the usual way of saying where in a network something happens.

```
[Eth][IP][TCP][ HTTP data ][FCS]
```

Scapy, a Python library for building packets, writes encapsulation as division. This session runs without root, since nothing is sent:

```
$ python3
>>> from scapy.all import *
>>> e=Ether(dst="ff:ff:ff:ff:ff:ff")
>>> p = e/IP(dst="1.1.1.1")/TCP()
>>> len(raw(p))
54
>>> raw(p)[12:14].hex()
'0800'
```

The 54 bytes are a 14-byte Ethernet header, a 20-byte IP header and a 20-byte TCP header with no data. Bytes 12 and 13 hold the EtherType, 0x0800, which marks the payload as IPv4.

## Two models

Two layer models are in common use. The OSI reference model, published by ISO as standard 7498 in 1984, has seven layers: physical, data link, network, transport, session, presentation and application. It was meant for a full protocol suite that the Internet protocols displaced. The TCP/IP model, written down in RFC 1122 in 1989, has four: link, internet, transport and application.

The OSI numbers outlived the OSI protocols. A switch, which forwards frames by hardware address inside one network, is a layer 2 device. A router, which forwards packets by IP address between networks, works at layer 3. TCP and UDP ports are layer 4, and a "layer 7" firewall reads the application data itself. Layers 5 and 6 have no clean counterpart on the Internet.

## Ethernet

Ethernet was designed at Xerox PARC. Robert Metcalfe described it in a memo dated 22 May 1973, and he and David Boggs had it running that November at 2.94 Mbit/s over a shared coaxial cable. The name refers to the luminiferous aether, the medium nineteenth-century physicists believed carried light. DEC, Intel and Xerox published a 10 Mbit/s specification in 1980, and its second version, Ethernet II, defined the frame that operating systems still pass to their network stacks today.

![The Ethernet II frame, not to scale](layers-frame.png)

A frame opens with a preamble: seven bytes of alternating ones and zeros that let the receiver lock onto the bit timing, then a start-of-frame byte. Next come the destination address and the source address, six bytes each, and a two-byte *EtherType* naming what the payload is: 0x0800 for IPv4, 0x0806 for ARP, 0x86DD for IPv6. The payload runs from 46 to 1,500 bytes, padded if shorter. Last is the frame check sequence, a CRC-32 over everything from the destination address on. A receiver whose own CRC disagrees drops the frame without telling anyone.

IEEE 802.3 frames put a length in the same two bytes; values up to 1,500 are read as a length and values from 0x0600 (1,536) up as a type. The card strips the preamble and the checksum, so software sees a 14-byte header and the payload.

## MAC addresses

The six-byte hardware address is the *MAC address*, written as hex pairs such as b8:27:eb:44:55:66. The first three bytes are an *Organizationally Unique Identifier* (OUI), bought from the IEEE Registration Authority; the manufacturer numbers the other three. B8:27:EB was registered to the Raspberry Pi Foundation, so a scanner can name the maker of a device from one reply.

Two bits of the first byte have special meanings. The lowest marks a group address, received by every interface that has joined the group. The broadcast address ff:ff:ff:ff:ff:ff, all ones, reaches every device on the segment; IPv4 multicast maps onto addresses starting 01:00:5e, IPv6 multicast onto 33:33. The next bit marks a *locally administered* address, set by software rather than at the factory. Phones and laptops now choose a random one for each Wi-Fi network so the address cannot follow them between networks. Such an address has 2, 6, A or E as its second hex digit and no OUI behind it.

Wi-Fi sends a different frame over the air, with up to four addresses and its own header. In normal client mode, Linux converts received data frames to the Ethernet II layout before passing them up, so a capture on a Wi-Fi interface reads like a capture on a cable.

## Try it

Open a terminal on the Zero. `tcpdump` has the capture capability set on this device and runs without `sudo`.

1. List the interfaces and their MAC addresses. `eth0` is the 100 Mbit USB Ethernet adapter, `wlan0` the onboard Wi-Fi:
```
$ ip -br link
lo     UNKNOWN 00:00:00:00:00:00 ...
eth0   DOWN    00:e0:4c:68:01:2a ...
wlan0  UP      6a:1f:3c:8e:21:07 ...
```
2. Read the second hex digit of each address. In this sample `wlan0` starts 6a: random, chosen for this network. `eth0` starts 00, a factory address.
3. Look up a factory prefix in the vendor list that ships with arp-scan (the first six hex digits, no colons). No output means the prefix is not listed:
```
$ grep -i ^B827EB \
    /usr/share/arp-scan/ieee-oui.txt
B827EB  Raspberry Pi Foundation
```
4. Print frame headers with `-e`. Long lines are wrapped here:
```
$ tcpdump -ten -c5 -i wlan0
b8:27:eb:44:55:66 >
  a4:2b:b0:11:22:33,
  ethertype IPv4 (0x0800),
  length 74: 192.168.1.37.52344
  > 1.1.1.1.443: Flags [S], ...
```
5. In a longer run (`-c 100`), look for frames addressed to `ff:ff:ff:ff:ff:ff` (usually ARP), `01:00:5e:…` and `33:33:…`: the broadcast and multicast frames every device receives. `tcpdump -L -i wlan0` confirms that the Wi-Fi interface offers only `EN10MB (Ethernet)` frames.
