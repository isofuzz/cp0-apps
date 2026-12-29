---
title: Local discovery
sub: mDNS, SSDP, NetBIOS and what a quiet listener hears
apps: traffic, lanwatch, opsec; tcpdump and nbtscan in a terminal
see: dns, arp, packet-capture, passwords-hashes
facts:
  mDNS: 224.0.0.251 / ff02::fb, UDP 5353
  DNS-SD: RFC 6763, 2013
  SSDP: 239.255.255.250, UDP 1900
  LLMNR: 224.0.0.252, UDP 5355
  NetBIOS: UDP 137, RFC 1001 and 1002 (1987)
---
A printer that appears on a laptop without anyone typing its address has found the laptop, or been found, by a discovery protocol. Most home networks carry several. They share a design: questions go to a multicast or broadcast address, every device on the network hears them, and the answers usually go to everyone as well.

## Multicast DNS

Multicast DNS lets devices answer for their own names with no server at all. A query for `printer.local` goes to the group 224.0.0.251 (ff02::fb on IPv6) on UDP port 5353, and the device that owns the name replies, normally to the whole group so that every listener can cache the answer. The `.local` suffix marks a name resolved this way, never sent to an ordinary DNS server. Before using a name, a device probes for it three times, 250 ms apart, and claims it only if nobody objects.

Apple shipped it in 2002 in Mac OS X 10.2 as Rendezvous, renamed Bonjour in 2005 after a trademark dispute. Stuart Cheshire and Marc Krochmal published it as RFC 6762 in 2013. On Linux the usual implementation is Avahi.

## Service discovery

DNS-based Service Discovery (DNS-SD, RFC 6763) lists services with ordinary DNS records. A PTR query for `_ipp._tcp.local` asks every printer that speaks IPP to name itself. Each one answers with an instance name, an SRV record giving its host and port, and a TXT record of key=value details. Finding AirPlay speakers or Chromecasts is the same query with another service type.

The TXT details are generous. Printers report their model and the largest paper they take. A Chromecast reports a model and a friendly name, which is often the room it stands in.

## SSDP and UPnP

Microsoft's equivalent is the Simple Service Discovery Protocol, part of Universal Plug and Play (UPnP). A device looking for others sends an M-SEARCH request, written like HTTP but carried in UDP, to 239.255.255.250 port 1900. Devices reply with a LOCATION header pointing at an XML description of themselves, and multicast NOTIFY messages as they come and go. SSDP went to the IETF as a draft in 1999 and never became an RFC, yet most smart televisions and media servers speak it.

UPnP also lets any program on the LAN ask the router, without a password, to forward a port from the internet to itself.

## NetBIOS and LLMNR

Windows has two older name protocols. The NetBIOS Name Service, defined in RFC 1001 and 1002 in 1987, answers on UDP port 137; asked directly, a machine returns its name table, with its computer name and workgroup. Link-Local Multicast Name Resolution (LLMNR, RFC 4795, 2007) is a multicast lookup much like mDNS, on 224.0.0.252, port 5355. Windows falls back to them when DNS cannot resolve a name, a mistyped file share for instance.

Nothing authenticates the answers. Any host can reply "that is me", and a Windows machine that believes it will try to log in, sending a NetNTLM response that can be attacked offline. Laurent Gaffié released Responder, the standard tool for this, in 2012. The `hashcatch` app drives it, and the chapter on passwords and hashes covers what it collects.

## What a listener hears

A device that joins a network and sends nothing still receives every multicast and broadcast packet, because the access point relays them to all stations. Over a few minutes a silent listener collects device names, models and services, and leaves no trace on the devices it hears. A host firewall stops programs answering these packets, but a capture taps the interface below the firewall and still sees them.

## Defences

A laptop on hotel or café Wi-Fi tells the room more than its owner expects: a hostname, often with a first name in it, through DHCP and mDNS; any file sharing, screen sharing or AirPlay receiver it has switched on; and on Windows, NetBIOS and LLMNR queries for the shares it usually reaches at the office. A generic hostname and sharing turned off remove most of this. Windows marks a network as Public when asked, which turns off network discovery and file sharing on it. On Linux, stopping Avahi silences mDNS; the `opsec` app's travel mode does that, together with a random MAC and no DHCP hostname.

On a Windows network, the poisoning attack goes away with the protocols. LLMNR is disabled by the group policy "Turn off multicast name resolution", and NetBIOS by "Disable NetBIOS over TCP/IP" in each adapter's settings. Requiring SMB signing stops captured logins from being relayed to other servers, and long passwords keep captured responses from being cracked. A poisoner can also be caught in the act: query a name that cannot exist, and any answer means something on the network is answering everything. Switching UPnP off on the router closes the port-forwarding route.

## Try it

1. Open `traffic` and press `space`. Within a minute the protocols column usually lists `mdns`, `ssdp` or `arp` next to the Zero's own traffic: the shared chatter. Select a talker and press `enter` to see which protocols it used.
2. In a terminal, listen to mDNS. tcpdump decodes it as DNS: a question for a service type, then a device answering with its instance name (output wrapped and cut):
```
$ tcpdump -tni wlan0 udp port 5353
IP 192.168.1.50.5353 >
  224.0.0.251.5353: 0 PTR (QM)?
  _googlecast._tcp.local. (40)
IP 192.168.1.60.5353 >
  224.0.0.251.5353: 0*- [0q]
  1/0/3 PTR Living-Room-TV-...
```
3. Print SSDP payloads as text with `-A`. The LOCATION URL leads to the device's own description file, and the SERVER line names its software:
```
$ tcpdump -tni wlan0 -A -c1 \
    udp port 1900
...
NOTIFY * HTTP/1.1
HOST: 239.255.255.250:1900
LOCATION: http://192.168.1.60:
  8008/ssdp/device-desc.xml
NTS: ssdp:alive
SERVER: Linux/3.8.13 UPnP/1.0 ...
```
4. Run `nbtscan 192.168.1.0/24` with the local network's range. This one is active: it asks each address for its NetBIOS name, and Windows machines, NAS boxes and some printers answer.
5. Open `lanwatch` and press `space`. Match the names from steps 2–4 to its list of IPs and vendors.

The Zero can be a beacon too. Open `opsec` and read the **mdns** check: it reports whether Avahi is announcing the Zero by name.
