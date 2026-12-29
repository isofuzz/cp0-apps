---
title: VPNs and tunnels
sub: An encrypted path across an untrusted network
apps: tailscale; ip in a terminal
see: tls, mitm, ip-subnets, dns
facts:
  Job: an encrypted tunnel across an untrusted path
  IPsec: kernel, layer 3, RFC 4301
  OpenVPN: userspace, TLS-based, 2001
  WireGuard: Noise, < 4,000 lines, Linux 5.6
  Overlay: a private network over the public one
---
A *virtual private network* takes traffic meant for one network and carries it across another, wrapping each packet in encryption so the network it crosses cannot read or alter it. It answers two different needs with the same mechanism: reaching a private network from outside it, and hiding all of a device's traffic from whoever runs the local link. On the untrusted path in between, a tunnel is the counter to the on-path attacker of the man-in-the-middle chapter: the middle sees only encrypted packets to the tunnel's far end.

## Tunnels

A tunnel is encapsulation. The real packet, addresses and all, becomes the payload of an outer packet addressed to the tunnel endpoint. The endpoint decrypts it and releases the original onto the private network; replies make the trip back the same way. To the programs at each end the private network looks directly attached; to anyone watching the public path there is only a stream of encrypted packets between two addresses.

Where the tunnel sits decides what it protects. A *full-tunnel* VPN sends everything through it, so the local network sees only the encrypted link. A *split-tunnel* sends only the private network's traffic through it and lets the rest go direct. The choice is a trade between privacy and the cost of routing every byte through one point.

## Three designs

*IPsec* is the oldest of the three in wide use, standardised by the IETF across the late 1990s and rebuilt as RFC 4301 in 2005. It runs in the kernel at layer 3 and is the VPN built into most operating systems and routers. It is capable and interoperable, and its key-exchange half (IKE) and its many options make it heavy to configure and to audit.

*OpenVPN*, from James Yonan in 2001, took the opposite approach: a single user-space program that builds its tunnel over TLS, the same handshake that secures the web. Running in user space over a virtual interface made it easy to deploy and to carry across firewalls, at some cost in speed against a kernel path.

*WireGuard*, by Jason Donenfeld, merged into the Linux kernel in version 5.6 (2020), is the newest and the smallest. Its paper notes it can be implemented in fewer than 4,000 lines, against tens of thousands for the others, which makes it far easier to audit. It fixes its cryptography instead of negotiating it: a 1-RTT handshake built on Trevor Perrin's *Noise* framework, with Curve25519 for key exchange, ChaCha20-Poly1305 for encryption and BLAKE2s for hashing. There are no cipher options to downgrade. A peer is just a public key tied to the addresses it is allowed to use, which Donenfeld calls *cryptokey routing*, and a WireGuard endpoint stays silent to any packet that is not properly authenticated, so a scanner sees nothing.

## Keys, not accounts

WireGuard borrows its key handling from OpenSSH: each peer has a key pair, and two peers exchange public keys by whatever means they like. A whole interface is one short config file:
```
[Interface]
PrivateKey = <this host's key>
Address = 10.0.0.2/24

[Peer]
PublicKey = <far end's key>
Endpoint = vpn.example:51820
AllowedIPs = 10.0.0.0/24
```
`AllowedIPs` is cryptokey routing: the addresses this peer is allowed to send and receive. The protocol takes no position on how keys are distributed, which keeps it small; for many machines that becomes the job an overlay mesh automates.

## Overlay meshes and NAT traversal

An *overlay network* is a private network drawn on top of the public one: every device gets a stable address on the overlay, and the software finds a path to each peer across whatever real networks lie between. Most devices sit behind *NAT*, a router that shares one public address among many private ones and accepts no unsolicited connection, so two such devices cannot simply dial each other.

Systems in the style of Tailscale solve this with a *coordination server* and *NAT traversal*. The coordination server is a directory: it holds each device's public key and the addresses it might be reachable at, and hands every device the list for its peers. It never sees the traffic, which stays end-to-end encrypted under the devices' own keys. To open a direct path, both devices learn their public address and port by asking relay servers (a technique called STUN) and then send packets at each other at the same moment, so each side's NAT sees the other's as a reply to something it already sent. When that fails, the traffic falls back to an encrypted relay, slower but reliable, which carries only ciphertext it cannot read.

## What a VPN does and does not hide

A VPN hides the content and the destinations of traffic from the local network and moves the point of trust to the tunnel's far end, which then sees them instead. It does not make a user anonymous: the VPN operator, or anyone who runs the exit, is in the position the local network was. It also leaks at the edges. A DNS lookup sent outside the tunnel reveals the sites visited even while their traffic is encrypted, which is why a VPN should carry its own DNS. On the Zero the mesh interface is `tailscale0`. To check for the DNS leak, confirm lookups resolve through the tunnel, not the local resolver.

## Try it

The `tailscale` app shows the device's overlay state and connects or disconnects it.

1. Open `tailscale`. It prints the backend state (`up` or `down`), this device's overlay IP, and which peers are online or offline. Press `r` to refresh.
2. In a terminal, run `tailscale status`. Each peer line shows its overlay IP and, once traffic flows, the path:
```
$ tailscale status
100.64.0.5  this-host  ...
100.64.0.9  laptop  ... direct
100.64.0.7  phone  ... relay "fra"
```
3. Run `tailscale ping <peer>` and watch it move off the relay as NAT traversal succeeds:
```
$ tailscale ping laptop
pong ... via DERP(fra) in 41ms
pong ... via 1.2.3.4:41641 in 9ms
```
4. Run `tailscale netcheck`. It reports the device's NAT behaviour and the nearest relays, the same information the coordination server uses to plan a path.
5. Inspect the tunnel itself with `ip -d link show tailscale0`: a point-to-point `tun` interface with a small MTU (1280), the virtual interface every packet is wrapped into. Tailscale carries WireGuard inside it, so each peer the status screen lists is a public key and its allowed addresses, which is cryptokey routing in front of you.
