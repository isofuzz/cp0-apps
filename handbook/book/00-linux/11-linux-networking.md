---
title: Linux networking
sub: Interfaces, routes, Wi-Fi, DNS and the host firewall
apps: terminal, status
see: ip-subnets, arp, dns, vpn
facts:
  Show: ip -br addr, ip route, ip neigh
  Manager: NetworkManager, driven with nmcli
  Wi-Fi auth: wpa_supplicant; iw talks to the driver
  DNS: /etc/resolv.conf, rewritten by its owner
  Firewall: nftables, in Linux since 3.13 (2014)
  Listeners: ss -tlnp
---
The kernel holds a Linux machine's whole network state: the interfaces, the addresses on them, a routing table, a cache of neighbours' hardware addresses and the firewall rules every packet passes. Programs above it only read and change that state. Learning the handful of tools that show it turns most network faults, and most questions about what a machine exposes, into something that can be looked up.

## Interfaces and routes

Each network attachment is an *interface* with a name. `lo` is the loopback, the machine talking to itself. `eth0` and `wlan0` are the traditional names for the first wired and wireless cards. Since 2013 systemd has offered *predictable* names such as `enp3s0` and `wlp2s0`, derived from where the card sits on the bus, because probe order could swap `eth0` and `eth1` between boots; Raspberry Pi images keep the classic names. Virtual interfaces sit alongside the real ones. `tailscale0` is a TUN device, an interface whose packets are handed to a program instead of a wire.

The `ip` command from iproute2 replaced the older `ifconfig`, `route` and `arp`:

```
$ ip -br addr
lo         UNKNOWN 127.0.0.1/8
eth0       DOWN
wlan0      UP      192.168.1.41/24
tailscale0 UNKNOWN 100.64.0.5/32
$ ip route
default via 192.168.1.1 dev wlan0
192.168.1.0/24 dev wlan0 scope link
```

The routing table is read from the most specific match outward: the local /24 goes straight out of `wlan0`, and everything else goes to the gateway at `.1`. `ip route get 9.9.9.9` asks the kernel which route a given destination would take. `ip neigh` prints the neighbour cache, the IP-to-MAC table that ARP fills; a gateway whose MAC address changes without a new router is what ARP spoofing looks like from the victim's side.

## The managers

Something has to set those addresses and routes. On most desktops, and on Raspberry Pi OS since Bookworm in 2023, it is NetworkManager. It keeps one *connection profile* per network in `/etc/NetworkManager/system-connections/`, readable only by root because Wi-Fi passwords sit there in plain text, and `nmcli` drives it:

```
$ nmcli -t -f DEVICE,TYPE,STATE dev
wlan0:wifi:connected
tailscale0:tun:connected (externally)
eth0:ethernet:unavailable
$ nmcli dev wifi list
$ nmcli --ask dev wifi connect lab
```

`--ask` prompts for the password, which keeps it out of the shell history and out of the process list where any user can read command lines.

NetworkManager does not speak WPA itself. It tells *wpa_supplicant*, Jouni Malinen's daemon, which network to join, and wpa_supplicant runs the authentication and the four-way handshake with the access point. Below both sits the kernel driver, which `iw` addresses directly over the nl80211 interface:

```
$ iw dev wlan0 link
Connected to a4:2b:b0:5c:18:e2
        SSID: lab
        freq: 2437.0
        signal: -58 dBm
        tx bitrate: 65.0 MBit/s
$ iw reg get
global
country US: DFS-FCC
```

The regulatory domain decides which channels and transmit powers the radio allows.

Names are resolved through `/etc/resolv.conf`, where the C library finds its `nameserver` lines. The file has many would-be owners: NetworkManager writes the servers DHCP offered, systemd-resolved points it at its own stub on 127.0.0.53, and a VPN with its own DNS replaces it outright, usually signing its work:

```
$ head -2 /etc/resolv.conf
# resolv.conf(5) file generated
  by tailscale
```

Whoever writes that file sees every name the machine looks up. A rogue DHCP server on a café network that hands out its own resolver can steer a client to fake sites, which is why the DNS and VPN chapters treat resolver choice as a security setting.

## The host firewall

Netfilter is the packet filter in the kernel. Its first rule language, iptables, arrived with Linux 2.4 in 2001; nftables, merged in Linux 3.13 in 2014, replaced it and has been Debian's default since Debian 10. The `iptables` command on a current Debian is usually `iptables-nft`, a translator that writes nftables rules. A minimal ruleset for a portable machine drops every new inbound connection except SSH arriving over a mesh VPN:

```
# /etc/nftables.conf
flush ruleset
define mesh = "tailscale0"
table inet filter {
 chain input {
  type filter hook input priority 0;
  policy drop;
  iif lo accept
  ct state established,related accept
  ct state invalid drop
  iifname $mesh tcp dport 22 accept
  meta l4proto icmp accept
  meta l4proto ipv6-icmp accept
  udp sport 67 udp dport 68 accept
 }
}
```

The `ct state` line is what makes a default drop usable: replies to the machine's own connections are let back in, so browsing and updates work while nothing new gets in. ICMPv6 must stay open because IPv6 finds its neighbours with it, and the last rule admits DHCP offers. `flush ruleset` also removes tables other programs installed, such as a VPN's own rules, until they restart.

A mistake over SSH can lock the operator out, so the careful order is to check the syntax, schedule an undo, apply, and cancel the undo once a new login still works:

```
$ sudo nft -c -f /etc/nftables.conf
$ sudo systemd-run \
    --on-active=2m nft flush ruleset
$ sudo nft -f /etc/nftables.conf
```

A firewall only matters for something that listens. `ss` lists sockets; `-t` TCP, `-l` listening, `-n` numeric, `-p` the owning process:

```
$ sudo ss -tlnp
State  Local Address:Port
LISTEN 0.0.0.0:22
  users:(("sshd",pid=612,...))
LISTEN 100.64.0.5%tailscale0:41053
LISTEN [::]:22
```

`0.0.0.0` and `[::]` mean every interface; `%tailscale0` means one interface only. Here the SSH daemon listens everywhere and the firewall, not the daemon, keeps the local network out.

## Try it

Open `terminal`.

1. Run `ip -br addr`. Find the Wi-Fi address on `wlan0` and the mesh address on `tailscale0`.
2. Run `ip route get 9.9.9.9`, then `ip route show table 52`. Internet traffic leaves through the gateway on `wlan0`; Tailscale keeps its mesh routes in a separate table, number 52, consulted by a policy rule (`ip rule`).
3. Run `iw dev wlan0 link` and note the signal in dBm. Walk away from the access point and run it again.
4. Run `head -3 /etc/resolv.conf` to see which program owns name resolution.
5. Run `sudo ss -tlnp`, then `sudo iptables -S INPUT`. The last rule drops every new connection that earlier rules did not accept, which is why the `0.0.0.0:22` listener cannot be reached from the local network.
6. Open `status` and press `3` for the network page: SSID, signal, address and Tailscale state, read from the same kernel tables.
