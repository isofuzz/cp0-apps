---
title: Packet capture
sub: Promiscuous mode, BPF filters and pcap files
apps: traffic; tcpdump and tshark in a terminal
see: layers, discovery, monitor-mode, mitm
facts:
  Library: libpcap, from tcpdump (LBL)
  Filters: BPF, McCanne and Jacobson, 1993
  Files: .pcap (starts a1b2c3d4), .pcapng
  Readers: tshark, Wireshark, termshark
  Needs: CAP_NET_RAW, or root
---
A packet capture records frames as they crossed an interface, each with a timestamp. A program's log says what it meant to send; a capture shows what was actually sent. On Linux a capture program opens a packet socket, which receives a copy of each frame at the interface before the IP layer and the firewall have handled it.

## What one machine can see

A network card normally discards frames addressed to other MACs. In *promiscuous mode* it passes everything up, which on the shared coaxial Ethernet of the 1980s and the hubs that followed showed the whole network. A switch learns which MAC sits behind which port and sends unicast frames only there. A capture on a switched network shows the machine's own traffic plus broadcast, multicast, and the odd frame for an address the switch has not learned yet, which it floods to every port.

Seeing more needs help from the network: a mirror port that copies another port's traffic (Cisco calls it SPAN), an inline tap, or an attack that puts the capturing machine in the path, such as ARP spoofing. Wi-Fi in client mode behaves like a switch. The access point delivers only the station's own frames plus broadcast and multicast, and every station's unicast traffic is encrypted with keys of its own. Monitor mode, covered in the Wi-Fi part, removes the first limit but not the second.

## libpcap and BPF

tcpdump was written at Lawrence Berkeley Laboratory in the late 1980s. Its capture code was later split out as libpcap, the library under nearly every capture tool since, Wireshark and nmap included.

Copying every packet to a program and discarding most of them there is slow, so the filtering happens in the kernel. Steven McCanne and Van Jacobson presented the BSD Packet Filter at the USENIX conference in January 1993: a tiny virtual machine with an accumulator, an index register and instructions to load bytes from a packet, compare them and jump. A filter such as `udp port 53` is compiled into this code and run on every packet, and only matches are copied out. `tcpdump -d` prints the compiled program:

```
(000) ldh   [12]
(001) jeq   #0x86dd  jt 2   jf 8
  …
(008) jeq   #0x800   jt 9   jf 19
(009) ldb   [23]
(010) jeq   #0x11    jt 11  jf 19
  …
(018) ret   #262144
(019) ret   #0
```

Byte 12 of the frame is the EtherType: 0x86DD for IPv6, 0x800 for IPv4. Byte 23 is the IPv4 protocol field, and 0x11 is 17, UDP. Later lines compare both ports with 0x35, which is 53. A match returns 262,144, the number of bytes to keep; a miss returns 0, and the packet is never copied. Linux adopted the design; its extended successor, eBPF, now does far more than filter packets.

tcpdump joins the words after its options into one filter, read left to right:

```
$ tcpdump -nn -i wlan0 \
    udp and dst port 53 \
    and not host 192.168.1.1
```

- `-nn`: print numbers, no name or port lookups
- `udp`: UDP over IPv4 or IPv6
- `dst port 53`: destination port only
- `not host 192.168.1.1`: neither end is the router
- `and`, `or`, `not`, parentheses: combine terms

This one prints DNS queries that bypass the router, such as an app with a resolver of its own. A filter with brackets or `&`, such as `'tcp[tcpflags] & tcp-syn != 0'`, needs quotes to keep the shell out of it.

## Files and readers

`tcpdump -w` saves a *pcap* file: a 24-byte header that opens with the signature 0xa1b2c3d4, then each packet behind a 16-byte record of timestamp and lengths. The newer pcapng format, Wireshark's default, adds interface details and comments. Both open in Wireshark, in its terminal form tshark, and in termshark, which draws a packet list and a detail tree in a terminal.

Wireshark began as Ethereal, which Gerald Combs released in July 1998, and took its present name in 2006. tshark has its own *display filter* language, applied after capture, which selects packets by decoded field rather than by byte offset: `dns`, `tcp.flags.syn == 1`, `ip.addr == 192.168.1.1`.

## Defences

Encryption is the defence that holds when everything else fails. A capture of TLS, SSH or VPN traffic shows addresses, sizes and timing but not content, which is why a sniffer on a modern network learns mostly who talks to whom and when. WPA2 and WPA3 protect the radio hop as well, though anyone who knows the passphrase of a WPA2-Personal network can decrypt the traffic of stations whose handshake was captured.

Switches limit what one port sees but can be pushed. A flood of frames from thousands of invented MACs fills a cheap switch's address table, and some switches then fall back to flooding every frame to every port, like a hub. Port security on managed switches caps the number of MACs per port and shuts the port when the cap is exceeded.

A passive sniffer sends nothing and is close to impossible to detect from elsewhere on the network. nmap's `sniffer-detect` script relies on a quirk of some systems in promiscuous mode, which answer ARP sent to a wrong MAC, and finds only careless sniffers. On the capturing machine itself, Linux records `entered promiscuous mode` in the kernel log. Capturing other people's traffic without permission can break wiretap laws as well as computer-misuse laws.

## Try it

`tcpdump` and Wireshark's capture helper `dumpcap` have the capture capabilities set on the Zero, so neither needs `sudo`. Capture only on a network you own or may test.

1. Open `traffic` and press `space`. It runs tcpdump on the interface that carries the default route and shows the top talkers by bytes, the protocol mix and a packets-per-second line. Most of the bytes belong to the Zero and the router: this is the switched-network limit.
2. Press `v` for the raw lines behind the screen, one per packet, in tcpdump's brief numeric form.
3. In a terminal, run `tcpdump -d udp port 53` and compare the program with the one above.
4. Save 200 packets while loading something: `tcpdump -i wlan0 -c200 -w ~/tmp/c.pcap`.
5. Read them back through a display filter. Each opening shows as a SYN and its SYN-ACK (lines wrapped and cut):
```
$ tshark -r ~/tmp/c.pcap \
    -Y tcp.flags.syn==1
  7 0.91 192.168.1.37 → 104.20.23.154
    TCP 74 36570 → 443 [SYN] ...
  8 0.93 104.20.23.154 → 192.168.1.37
    TCP 74 443 → 36570 [SYN, ACK] ...
```

`tshark -r ~/tmp/c.pcap -V -c 1` unfolds every layer of the first packet, from the frame to the payload. Remove the file with `rm` afterwards.
