---
title: IP and subnets
sub: Addresses, prefixes, NAT, DHCP and IPv6
apps: lookup; ip, tcpdump and Python in a terminal
see: arp, layers, dns, vpn
facts:
  IPv4: RFC 791, 1981, 32-bit addresses
  CIDR: RFC 1519, 1993
  Private: 10/8, 172.16/12, 192.168/16
  DHCP: RFC 2131, UDP ports 67 and 68
  IPv6: 128-bit; link-local fe80::/10
---
An IPv4 address is 32 bits, written as four decimal bytes such as 192.168.1.37. Its format was fixed in RFC 791 in September 1981, and it is still the address most traffic on a home network carries. Part of the address names a network and the rest names a host on that network. Where the split falls decides whether a packet goes straight to its destination or to a router.

## Prefixes and masks

The split is written as a prefix length after a slash. In 192.168.1.37/24 the first 24 bits (192.168.1) are the network and the last 8 are the host. The same split as a mask is 255.255.255.0. A /24 holds 256 addresses: .0 names the network, .255 is its broadcast address, and the 254 between are for devices. Each bit added to the prefix halves the block, so a /25 holds 128 and a /30 holds 4. Python's `ipaddress` module does the arithmetic:

```
>>> from ipaddress import *
>>> n = ip_network("192.168.1.0/24")
>>> n.netmask, n.num_addresses
(IPv4Address('255.255.255.0'), 256)
>>> ip_address("192.168.1.37") in n
True
```

A host compares each destination with its own prefix. If the network bits match, the destination is on the same link: the host asks ARP for its MAC and sends the frame directly. If they differ, the frame goes to the *default gateway*, the router. The routing table holds both rules, and `ip route get` shows the choice for one address (lines wrapped):

```
$ ip route
default via 192.168.1.1 dev wlan0
  proto dhcp src 192.168.1.37 ...
192.168.1.0/24 dev wlan0 proto
  kernel scope link ...
$ ip route get 1.1.1.1
1.1.1.1 via 192.168.1.1 dev wlan0
  src 192.168.1.37 uid 1000
```

Until 1993 the split was fixed by the first bits of the address: class A networks were /8, class B /16, class C /24. Classless Inter-Domain Routing (CIDR), RFC 1519, let a prefix end at any bit, which slowed the exhaustion of the class B space.

## Private ranges and NAT

Thirty-two bits give 4,294,967,296 addresses, fewer than the devices now online. RFC 1918, in 1996, set aside three ranges for internal use that are never routed on the internet: 10.0.0.0/8, 172.16.0.0/12 and 192.168.0.0/16. In 2012 a fourth block, 100.64.0.0/10, was reserved for carriers that put many customers behind one address; Tailscale borrows it for its mesh. Python's `ip_address("100.64.0.5").is_private` returns False, since the block is shared rather than private.

Network address translation (NAT) lets a private network share one public address. The router rewrites the source address and port of each outgoing packet to its own, records the pair, and reverses the change for the replies. An unsolicited inbound packet matches no entry and is dropped unless a port is forwarded. IANA allocated its last free blocks of IPv4 space to the regional registries on 3 February 2011.

## DHCP

A device joining a network gets its address from the Dynamic Host Configuration Protocol (DHCP, RFC 2131, 1997), in four messages remembered as DORA. The client, with no address yet, broadcasts a *Discover* from 0.0.0.0 port 68 to 255.255.255.255 port 67. Each server on the link replies with an *Offer*. The client broadcasts a *Request* naming the offer it accepts, and the chosen server confirms with an *Acknowledgement* carrying the lease time, mask, gateway and DNS servers.

Like ARP, DHCP trusts whoever answers first. A rogue server on the same link can hand out leases naming itself as gateway and DNS server, which puts it in the path of every new client without touching ARP. A related attack, starvation, requests leases from thousands of invented MACs until the real server's pool is empty. Managed switches answer both with *DHCP snooping*: only ports marked trusted may send Offers, and the rate of DHCP requests on each port is capped. On a home network the check is manual: exactly one DHCP server should answer, and it should be the router.

DHCP also leaks. Many clients put their hostname in the Discover (option 12), so every device that hears it learns that a laptop named after its owner has joined. Sending a generic hostname, or none, and using a random MAC per network removes both identifiers; the `opsec` app reports whether the Zero's saved networks send theirs.

## IPv6

IPv6 uses 128-bit addresses written as eight groups of hex, with one run of zero groups shortened to `::`. Subnets are almost always /64. Every IPv6 interface also has a *link-local* address in fe80::/10, usable only on its own link. Routers announce the network prefix in Router Advertisements, and hosts build global addresses from it without asking a server (SLAAC, RFC 4862). Early systems built the host half from the MAC address, which let a device be followed between networks; current ones do not. A forged advertisement redirects traffic the way a rogue DHCP server does, and the switch feature that blocks it is called RA Guard.

## Try it

1. Open `lookup` and choose **my info**. It lists the Zero's IP, its gateway, its DNS servers and the ports it listens on. With Tailscale running, the DNS server is 100.100.100.100, Tailscale's own resolver.
2. In a terminal, list the addresses. `wlan0` holds a private IPv4 address with its prefix and an `fe80::` link-local address (wrapped here); with Tailscale running, `tailscale0` holds a 100.x address with a /32 prefix, a network of one:
```
$ ip -br addr
wlan0  UP  192.168.1.37/24
  fe80::1c4b:9e2f:7a10:5d3e/64
```
3. Run `ip route` and `ip route get` for an address on the local network and one outside it. Only the second goes `via` the router.
4. Run `tcpdump -n -v -i wlan0 port 67 or port 68`, then switch a phone's Wi-Fi off and on. The phone's broadcasts appear: a Discover and a Request, or only a Request if it remembers its last lease. The Offer and Acknowledgement are often sent straight to the phone and never reach the Zero. With `-v`, look for a `Hostname` option in the phone's messages.

To check for a second DHCP server, run `sudo nmap --script broadcast-dhcp-discover`. It asks for an offer without taking a lease and lists every server that answers.
