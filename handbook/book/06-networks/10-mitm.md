---
title: Man in the middle
sub: Sitting in the traffic path, and what TLS denies you there
kit: a device you own to test against
apps: mitm; lanwatch to watch for it
see: arp, tls, dns, vpn
facts:
  Method: ARP spoofing (RFC 826 has no auth)
  Tool: bettercap
  Sees: destinations, DNS, plain HTTP
  TLS hides: page contents, not destinations
  Defence: HTTPS, VPN, DAI, static ARP
---
An on-path attacker, long called a *man in the middle*, is a machine that both ends of a conversation treat as the other end. The target sends its traffic to the attacker believing it is the router; the router sends the target's replies to the attacker believing it is the target. The attacker forwards each packet so nothing appears broken, and reads or changes whatever passes. On a local network this is cheap to arrange, because the protocol that steers local traffic was never built to be trusted.

## ARP spoofing in practice

Devices on a LAN find each other by MAC address, and they learn which MAC answers to an IP through ARP, covered in its own chapter. An ARP reply carries no proof of who sent it, so a reply is believed because it arrived. An attacker sends the target a stream of replies saying the router's IP is at the attacker's MAC, and sends the router replies saying the target's IP is at the attacker's MAC. Both caches update, and both sides route through the attacker, who enables IP forwarding so the packets continue to their real destination.

The classic tool was arpspoof, from Dug Song's dsniff suite in the late 1990s. On an authorised network it is two forged streams, target and gateway, plus forwarding turned on:
```
# echo 1 > /proc/sys/net/\
    ipv4/ip_forward
# arpspoof -t 192.168.1.54 \
    192.168.1.1
```
The `mitm` app drives `bettercap` instead, which discovers the hosts, spoofs one target or the whole segment, and sniffs it in one process. Because the spoof rewrites the target's cache, it also has to restore it on the way out, or the target loses its connection.

## What TLS denies the middle

From the middle, anything in plain text is readable and alterable. A DNS lookup sent in the clear shows every name the target resolves. A plain HTTP request shows the full URL, the headers and the body. For a device still speaking HTTP, the middle sees everything.

TLS changes the picture. The content of an HTTPS page is encrypted and authenticated, so the attacker in the middle cannot read the body or change a byte without breaking the connection. What stays visible is the destination: the server's IP in every packet, and the site's name in the TLS *Server Name Indication* and in the DNS lookup that preceded it, both usually in plain text. The middle learns that the target visited a bank, not what it did there.

An attacker can try to strip the encryption away. *sslstrip*, shown by Moxie Marlinspike at Black Hat in 2009, rewrote links and redirects from https to http as they passed, hoping the target never noticed the missing padlock. The defence against it is a single HTTP header.

## HSTS

*HTTP Strict Transport Security*, published as RFC 6797 in 2012, lets a site tell the browser to use https for that domain and nothing else, for a stated time. Once the header is seen, the browser rewrites every later http link to https itself, before any packet leaves, so there is nothing for sslstrip to downgrade. The gap is the first visit, before the header is cached. Browsers close it with a *preload list*, a set of domains compiled into the browser that are https-only from the start.

## Defences

ARP spoofing is loud in the one place that matters. A managed switch running *Dynamic ARP Inspection* checks each ARP reply against the DHCP lease table and drops the ones that lie. A host can pin the router's MAC with a static ARP entry, so a forged reply is ignored. On an untrusted network, a VPN wraps every packet in an outer tunnel, and the attacker in the middle sees only encrypted traffic to the VPN server, destinations and all.

Detection is often enough. During a spoof the router's IP answers from a new MAC, and one MAC answers for several IPs. `ip neigh` shows the live cache:
```
$ ip neigh
192.168.1.1 ... aa:bb:cc REACHABLE
192.168.1.54 ... aa:bb:cc STALE
```
The gateway and the test device sharing one MAC is the spoof in plain sight. The `lanwatch` app watches for exactly that.

## Try it

For `mitm` to work the app must be the one in the launcher's unsandboxed list, so its `bettercap` can reach the network. Use a spare phone or tablet you own as the target, on your own network.

1. Open `mitm` and press `space`. It scans the network and lists the devices it found, with the gateway marked.
2. Move to your test device with the arrows and press `enter`. The confirm screen names exactly what is about to happen: relay that device to the gateway and watch its traffic. This is the only step that transmits.
3. Press `space` to start. The running screen counts hosts, requests and any credentials, and shows a plain-language feed of what the device is doing.
4. Make the test device load a plain http page and an https one. The http page shows as a full request; the https page shows only the hostname. That difference is TLS working.
5. Press `esc`. The app turns the spoof off and hands the device's traffic back before the screen closes. Confirm the device still has a connection.

To see it from the defender's side, run `lanwatch` on another session while the spoof is active: the gateway's MAC changes, and lanwatch raises an alert.
