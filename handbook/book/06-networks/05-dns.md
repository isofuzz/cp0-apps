---
title: DNS
sub: The name system, its caches and what it gives away
apps: lookup; dig, tcpdump and Python in a terminal
see: ip-subnets, tcp-udp, discovery, tls
facts:
  Standard: RFC 1034 and 1035, 1987
  Transport: UDP and TCP, port 53
  Root: 13 names, about 2,000 servers
  DoT: TCP port 853, RFC 7858 (2016)
  DoH: HTTPS port 443, RFC 8484 (2018)
---
The Domain Name System turns names into the addresses that IP routes on. Before it existed, every host on the ARPANET kept a copy of one file, HOSTS.TXT, maintained by the Network Information Center at SRI until it grew faster than anyone could keep it correct. Paul Mockapetris at the Information Sciences Institute designed the replacement. It was published as RFC 882 and 883 in November 1983 and revised as RFC 1034 and 1035 in 1987.

## The tree

A name is read from right to left. In `www.example.com.` the final dot is the root, `com` is a top-level domain, `example` is a zone that the `com` servers delegate to example's own name servers, and `www` is a name inside that zone. Each level knows only who answers for the level below it.

The root zone is served by 13 named identities, a.root-servers.net to m.root-servers.net, run by 12 organisations. Each identity is announced from many places at once by anycast, so the 13 names stand for about 2,000 servers worldwide.

## Who answers

Two kinds of server do separate jobs. An *authoritative* server holds a zone and answers only for that zone. A *recursive resolver* answers anything by walking the tree on the client's behalf: it asks a root server about `www.example.com`, is referred to the `com` servers, asks those, is referred to example's servers, and gets the address from them. It returns the answer and keeps a copy. Phones and laptops run only a *stub* resolver, which hands the whole question to one recursive resolver and waits.

A query is normally one UDP datagram, small enough to build by hand with Python's standard library:

```
import socket, struct
q = struct.pack(">6H", 0x1234,
                0x0100, 1, 0, 0, 0)
for w in b"example.com".split(b"."):
    q += bytes([len(w)]) + w
q += b"\0" + struct.pack(">2H", 1, 1)
s = socket.socket(socket.AF_INET,
                  socket.SOCK_DGRAM)
s.sendto(q, ("192.168.1.1", 53))
r = s.recv(512)
ip = ".".join(map(str, r[-4:]))
print(len(q), ip)
```

The first six numbers are the header: an ID, flags asking for recursion, and one question. The name follows as labels, each prefixed by its length, then a zero byte, type 1 (A) and class 1 (Internet), 29 bytes in all. The last four bytes of the reply are an IPv4 address. A resolver accepts the first reply whose ID and port match. In 2008 Dan Kaminsky showed that an attacker could make a resolver look up many random names under one domain and race each query with forged replies until one landed, poisoning the whole domain. The fix, released by many vendors on one day that July, randomised the source port as well.

## Records and caching

Each name holds records of several types:

- A: an IPv4 address; AAAA: an IPv6 address
- CNAME: this name is an alias for another
- MX: the mail servers for a domain
- NS: the servers authoritative for a zone
- TXT: free text, used for mail policy and ownership proofs
- PTR: reverse lookup, from address to name

Every record carries a *time to live* (TTL) in seconds, set by the zone's owner. A resolver may serve its cached copy until the TTL runs out, and the TTL counts down while it waits: a record fetched with a TTL of 300 is handed to the next client with whatever remains. Answers saying that a name does not exist are cached too.

## What DNS gives away

Classic DNS is not encrypted. Every name looked up crosses the local network and the path to the resolver in plain text, and the resolver's operator sees each one with the client's address. Lookups reveal more than the sites visited. The names describe the devices in a home, such as a smart speaker calling its maker, as well as what is read on them. Anyone in the path can also answer first with a false address.

## Defences

Two standards encrypt the hop from client to resolver. DNS over TLS (DoT) has its own port, 853, which makes it easy to recognise and to block. DNS over HTTPS (DoH) sends queries as ordinary HTTPS requests on port 443, and Firefox turned it on by default for users in the United States in February 2020. A VPN carries DNS inside its tunnel to a resolver of its own; with Tailscale running, `/etc/resolv.conf` names 100.100.100.100, a resolver inside the Tailscale client.

Encryption moves the trust rather than removing it. The chosen resolver still sees every name, the destination IP addresses remain visible on the path, and the site's name travels in clear text in the TLS handshake that follows unless both ends support Encrypted Client Hello. A network that blocks DoT often gets plain DNS instead, since many clients fall back silently.

DNSSEC addresses the other problem, forged answers. A signed zone publishes signatures over its records and a chain of keys up to the root, which was signed in July 2010, so a validating resolver can reject an answer that was tampered with. DNSSEC encrypts nothing, and most devices leave validation to their resolver and trust its verdict.

## Try it

1. Open `lookup` and choose **dns**. Type a domain and press `enter`. The result lists its IPv4 (A) and IPv6 (AAAA) addresses. Press `v` for the raw `dig` output; the `SERVER:` line names the resolver that answered.
2. Find the router's address under **my info**, then ask the router directly, twice, a few seconds apart. The TTL is the number before `IN`, and it is lower the second time: the router is serving its cache and counting down.
```
$ dig @192.168.1.1 example.com \
    +noall +answer
example.com. 287 IN A 104.20.23.154
example.com. 287 IN A 172.66.147.243
```
3. Let dig walk the tree itself, from the root to example's own servers (output cut):
```
$ dig +trace example.com
.    518400 IN NS a.root-servers.net.
com. 172800 IN NS a.gtld-servers.net.
example.com. 86400 IN NS
  hera.ns.cloudflare.com.
example.com. 300 IN A 104.20.23.154
```
4. Watch a lookup cross the network in plain text (output wrapped):
```
$ tcpdump -tni wlan0 -c2 port 53 &
$ dig @192.168.1.1 wikipedia.org
IP 192.168.1.37.41234 >
  192.168.1.1.53: 4660+ [1au]
  A? wikipedia.org. ...
IP 192.168.1.1.53 >
  192.168.1.37.41234: 4660 1/0/1
  A 208.80.154.224 ...
```
5. `A?` marks the question, and in the reply `1/0/1` counts one answer record. Anyone on the path between the Zero and the router can read both lines.
