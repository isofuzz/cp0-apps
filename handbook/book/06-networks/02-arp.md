---
title: ARP
sub: How an IP address finds a MAC, and why anyone can answer
apps: lanwatch; ip, tcpdump and scapy in a terminal
see: layers, ip-subnets, mitm, discovery
facts:
  Standard: RFC 826, David Plummer, Nov 1982
  EtherType: 0x0806
  Size: 28 bytes (IPv4 over Ethernet)
  Cache: Linux, reachable 15–45 s, then stale
  IPv6: Neighbor Discovery instead (RFC 4861)
---
Programs address each other by IP, but an Ethernet or Wi-Fi card delivers frames only to MAC addresses. Before the Zero can send a packet to the router at 192.168.1.1, it has to learn which MAC answers to that number. The Address Resolution Protocol, ARP, settles it with one broadcast question and one direct answer.

## Who-has and is-at

An ARP request is a frame sent to the broadcast address ff:ff:ff:ff:ff:ff with EtherType 0x0806. It carries the sender's MAC and IP and the target IP, with the target MAC left as zeros. Scapy shows the fields once the packet is built (nothing is sent):

```
>>> ARP(pdst="192.168.1.1").show2()
###[ ARP ]###
  hwtype    = Ethernet (10Mb)
  ptype     = IPv4
  hwlen     = 6
  plen      = 4
  op        = who-has
  hwsrc     = b8:27:eb:44:55:66
  psrc      = 192.168.1.37
  hwdst     = 00:00:00:00:00:00
  pdst      = 192.168.1.1
```

Every device on the segment receives the request. Only the one holding the target address replies, straight to the asker, with its own MAC in the sender field. For IPv4 over Ethernet the packet is 28 bytes, padded out to the minimum frame size.

David Plummer wrote ARP up as RFC 826 in November 1982. The `hwtype` and `ptype` fields make it general, able to resolve any kind of address on any kind of network, but in practice it serves IPv4 alone. IPv6 replaced it with Neighbor Discovery, which sends ICMPv6 messages to multicast groups rather than to everyone.

## The cache

Asking before every packet would double the traffic, so each host keeps the answers in an ARP cache, which Linux calls the neighbour table and lists with `ip neigh`. An entry is REACHABLE while recently confirmed, for a randomised 15 to 45 seconds by default, then STALE. A stale entry is still used, and the kernel checks it again with a direct probe once traffic flows. An address that never answers is marked FAILED.

The cache also learns from packets it never asked for. The receive procedure in RFC 826 updates an existing entry from any ARP packet whose sender IP is already in the table, before checking whether the packet is a request or a reply. A *gratuitous ARP*, which a host sends about itself unprompted, relies on this: failover pairs use one to move a shared IP from a dead server to its standby, and every cache on the segment updates at once.

## No authentication

Nothing in an ARP packet proves who sent it. A reply is believed because it arrived. Any host on the segment can send replies saying the router's IP is at its own MAC, repeat them every few seconds so the claim never expires, and the caches of other devices will point at it. Their internet traffic then goes to that host, which passes it on to the real router so nothing appears broken. This is *ARP spoofing*, or cache poisoning, packaged in free tools since arpspoof in Dug Song's dsniff suite. The chapter on man-in-the-middle attacks follows it further.

## Defences

Managed switches can check every ARP packet against the table of leases they record by watching DHCP (DHCP snooping) and drop those that do not match; Cisco calls this Dynamic ARP Inspection. Access points with client isolation stop Wi-Fi stations from sending frames to each other at all. Neither is common on home equipment.

A single host can pin the router's MAC with a permanent entry, which incoming ARP cannot overwrite:

```
ip neigh replace 192.168.1.1 \
  lladdr a4:2b:b0:11:22:33 \
  dev wlan0 nud permanent
```

The entry must be updated by hand if the router changes, and it protects only the host that sets it; the router's own cache can still be poisoned about that host. Detection works everywhere. Spoofing shows as the router's IP suddenly answering from a different MAC, or one MAC answering for several IPs, the pattern that arpwatch, from the Berkeley group that wrote tcpdump, has long watched for. Encryption limits the damage when detection fails: traffic carried in TLS, SSH or a VPN passes through a spoofer unread.

## Try it

`lanwatch` watches for exactly those two signs. It sends only ordinary ARP requests and never spoofs anything. Run it on a network you own, at a time you know it is clean, because the first scan becomes the trusted baseline.

1. Open `lanwatch` and press `space`. After the first scan the level reads CLEAR, with the devices listed by IP and vendor. The router's MAC is now saved as trusted.
2. Press `v` for the raw scan: `arp-scan` output, one line for each device that answered a who-has.
3. In a terminal, read the kernel's own cache. The router's line should carry the MAC lanwatch trusted:
```
$ ip neigh
192.168.1.1 dev wlan0 lladdr
  a4:2b:b0:11:22:33 REACHABLE
192.168.1.20 dev wlan0 lladdr
  00:11:32:aa:bb:cc STALE
192.168.1.91 dev wlan0 FAILED
```
4. Watch requests and replies (lines wrapped):
```
$ tcpdump -tn -c2 -i wlan0 arp
ARP, Request who-has 192.168.1.1
  tell 192.168.1.37, length 28
ARP, Reply 192.168.1.1 is-at
  a4:2b:b0:11:22:33, length 28
```
5. Leave lanwatch watching; it scans every 30 seconds. Join a phone to the Wi-Fi and it appears as NEW. Open it with `enter` and press `k` to mark it known.

If the level ever reads ALERT, open the flagged row: lanwatch shows the trusted and the current MAC for the router side by side. A replaced router gives the same picture, and `t` trusts its new MAC.
