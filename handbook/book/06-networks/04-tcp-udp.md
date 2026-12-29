---
title: TCP and UDP
sub: Ports, handshakes, flags and the stateless datagram
apps: lookup; ss, ncat and tcpdump in a terminal
see: ip-subnets, scanning, packet-capture, tls
facts:
  TCP: RFC 793 (1981), now RFC 9293 (2022)
  UDP: RFC 768, 1980, 8-byte header
  Ports: 0–65535; 0–1023 well-known
  Handshake: SYN, SYN+ACK, ACK
  Ephemeral: Linux, 32768–60999
---
IP delivers a packet to a machine. TCP and UDP deliver it to a program on that machine, and TCP adds the guarantee most programs want: every byte arrives once, in order, or the connection reports that it failed. Both descend from the design Vint Cerf and Bob Kahn published in May 1974, a single protocol that was split in the late 1970s: IP took addressing and routing, TCP kept reliability, and UDP was added for programs that would rather do without it.

## Ports

Both protocols name programs by *port*, a 16-bit number from 0 to 65,535. A connection is identified by four values: both addresses and both ports. A server listens on a fixed port so that clients know where to find it. The client's end uses an *ephemeral* port chosen by its operating system, between 32768 and 60999 on Linux.

IANA keeps the registry. Ports 0 to 1023 are the well-known or system ports, 1024 to 49151 are registered to particular services, and the rest are left for dynamic use. On Linux, listening on a port below 1024 needs root or a specific capability. A few that come up in every scan:

- 22 SSH, 23 Telnet, 21 FTP
- 25 SMTP, mail between servers
- 53 DNS, over UDP and TCP
- 67 and 68 DHCP, 123 NTP (UDP)
- 80 HTTP, 443 HTTPS
- 445 SMB file sharing, 3389 RDP

## The handshake

Before data flows, TCP opens a connection with three segments. The client sends a SYN carrying its initial sequence number. The server answers with SYN and ACK set: its own sequence number, and the client's number plus one as acknowledgement. The client acknowledges in turn, and both sides now know the other is reachable and where its byte count starts.

![The three-way handshake](tcp-udp-handshake.png)

Sequence numbers count bytes, and each acknowledgement names the next byte expected. A lost segment shows up as an acknowledgement that stops advancing, and the sender retransmits.

Initial sequence numbers must be hard to guess. Early systems drew them from a simple counter, and in February 1985 Robert T. Morris, then at Bell Labs, showed that this let an attacker forge a whole connection from a trusted address without ever seeing the replies. Kevin Mitnick used the technique against Tsutomu Shimomura's machines on 25 December 1994. Modern stacks derive the number from a secret hash and a clock.

## Flags and states

A TCP header is at least 20 bytes and carries flag bits: SYN to open, ACK to acknowledge, FIN to close one direction, RST to abort, PSH to hand data to the application at once, URG for urgent data,. tcpdump prints them in brackets: `[S]`, `[S.]` for SYN-ACK, `[.]` for a bare ACK, `[P.]`, `[F.]`, `[R]`.

RFC 793 defines eleven connection states. A server socket waits in LISTEN; a working connection is ESTABLISHED. Closing takes a FIN from each side, each acknowledged. The side that closed first then waits in TIME-WAIT, 60 seconds on Linux, so that stray segments from the old connection expire before the same four values can be reused. A SYN sent to a port where nothing listens gets an RST back, a reply port scanners depend on. `ncat` shows the difference from the client's side:

```
$ ncat -zv 192.168.1.1 80
...
Ncat: Connected to 192.168.1.1:80.
$ ncat -zv 192.168.1.1 81
...
Ncat: Connection refused.
```

## UDP

UDP, written up by Jon Postel as RFC 768 in August 1980, adds an 8-byte header to IP: source port, destination port, length and checksum. There is no connection, no ordering and no retransmission. A datagram arrives or it does not, and the application decides what to do. DNS, DHCP and NTP use UDP because repeating a lost query is cheaper than setting up a connection, and voice and video use it because a late packet is worthless anyway. QUIC, the transport under HTTP/3 (RFC 9000, 2021), runs over UDP and builds its own reliability and encryption on top.

With no handshake, the source address of a UDP packet is never confirmed. A small query sent with a forged source address makes a server deliver a much larger reply to whoever owns that address. Reflection attacks on DNS, NTP and SSDP servers have used exactly this. The defences sit in the network: ingress filtering (BCP 38) drops packets whose source address could not have come from where they entered, and public servers cap how fast they answer any one address.

## Try it

1. List the TCP sockets and their states (queue and peer columns cut): the SSH server waits in LISTEN, open connections are ESTAB, recently closed ones sit in TIME-WAIT.
```
$ ss -tan
State     ... Local Address:Port
LISTEN    ... 0.0.0.0:22
ESTAB     ... 192.168.1.37:36570
TIME-WAIT ... 192.168.1.37:41064
```
2. Open `lookup`, choose **my info**, and compare its list of listening ports. A port bound to `0.0.0.0` or `[::]` accepts connections on every interface; one bound to `127.0.0.1` accepts them only from the machine itself.
3. Capture a connection being opened. Start a short capture in the background, then fetch a page header:
```
$ tcpdump -ni wlan0 -c3 port 443 &
$ sleep 1
$ curl -sI https://example.com
```
4. Unless other HTTPS traffic got in first, the three captured lines are the handshake (wrapped here). The Zero's port is above 32767, the server's is 443:
```
IP 192.168.1.37.36570 >
  104.20.23.154.443: Flags [S]
IP 104.20.23.154.443 >
  192.168.1.37.36570: Flags [S.]
IP 192.168.1.37.36570 >
  104.20.23.154.443: Flags [.]
```
5. Run `ss -uan`. UDP sockets show mostly as UNCONN: there is no connection to have a state.

Capture again with `-c20` and look for the `[F.]` segments at the end, one from each side.
