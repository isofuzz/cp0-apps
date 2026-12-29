---
title: Mesh networks
sub: Meshtastic, MeshCore and messages that hop
kit: Meshtastic or MeshCore node with USB (for example a Cardputer ADV with the Cap LoRa-1262)
apps: meshtastic, meshcore
see: lora, ism-bands, wifi-basics
facts:
  Meshtastic: managed flooding, since 2020
  MeshCore: repeaters; flood once, then direct path
  Hop limit: 3 by default, 7 at most (Meshtastic)
  Channels: 8 per node, AES-128 or AES-256 key
  US default: LongFast, 906.875 MHz
---
A LoRa radio on its own reaches as far as its link budget allows and no further. A mesh network extends that by letting radios pass messages on for each other, so a text typed in a valley can reach a phone over the next ridge by way of a node on a roof in between. No tower or operator is involved. The two open projects most often met on LoRa, Meshtastic and MeshCore, answer the same question in opposite ways: who should repeat a message, and when.

Both run on cheap boards, an ESP32 or nRF52 with an SX1262, usually paired with a phone or computer that provides the keyboard and screen.

## Meshtastic

Kevin Hester started Meshtastic in early 2020 for hikers and paragliders beyond phone coverage. It uses *managed flooding*. Every node that hears a packet is a candidate to send it on. Each packet carries a hop limit, 3 by default and never more than 7, which drops by one at every relay; at zero the packet stops.

Meshtastic staggers the relays: before relaying, a node waits for a short window that depends on how well it heard the packet. A weak signal means a short wait, so the node furthest from the sender tends to go first. Nodes that then hear that relay stay quiet, since the message has already moved on. Each packet has a 32-bit identifier, and a node never repeats one it has already sent.

Since firmware 2.6, direct messages also learn a route. The first one floods; nodes remember which neighbour relayed it, and later messages to the same node go only through that neighbour, falling back to flooding if the route goes quiet.

## Channels and keys

A Meshtastic node holds up to eight *channels*, numbered 0 to 7. Channel 0 is the primary and carries the node's own broadcasts. Each channel has a name and a pre-shared key, 16 or 32 bytes, with AES encrypting the message body. The default channel uses a one-byte key, written `AQ==`, which is published in the source code. Anyone with a Meshtastic radio can read the default channel, and that openness is what lets strangers' nodes form one mesh.

The routing header stays in clear text so relays can work without the key: sender, destination, packet number and hop count are visible to any listener. The channel name also decides the frequency. Left at its default, the radio hashes the primary channel's name to pick a slot, which for LongFast in the US lands on 906.875 MHz.

Every node regularly announces itself on the primary channel: a long and short name, the hardware model, its role, and on recent firmware a public key used to encrypt direct messages to it. If position sharing is on, it also sends its location, and it reports telemetry such as battery level and how busy it finds the channel.

## Keeping a node private

On the default channel, every message and every position report can be read by anyone with a Meshtastic radio. A private group needs its own channel with a random key, made with `--ch-set psk random` and shared only with its members, usually as the QR code or URL the apps generate. The header still shows which node IDs talk, and when.

Position is the bigger leak. A node left on its defaults can report where it sleeps every night. Each channel has a *position precision* setting from 0 to 32 bits: 32 sends the exact fix, 0 sends nothing, and 13 bits blurs it to a square about 2.9 km across. A fixed node can be given a false or rounded fixed position, and a long name should not be a real name. MeshCore sends a position in its advert only if one is set, and a companion advertises only when its owner chooses to.

## MeshCore

MeshCore takes the other approach. Ordinary *companion* nodes, the ones people carry, never relay at all. Only fixed *repeaters*, placed on purpose on hills and rooftops, pass traffic on, and *room servers* hold messages for later like a small bulletin board.

The first message to an unknown destination floods through the repeaters, and each one adds a one-byte tag of its own identity to a path field in the packet. The reply brings that path back, and from then on messages travel along it directly instead of flooding. If a stored path stops working, the sender floods again. Every node's identity is an Ed25519 key pair. Its *advert* carries the public key, a timestamp and a signature, plus a name, a node type and optionally a position.

The two designs spend airtime differently. Flooding needs no planning and survives nodes coming and going, but every message costs airtime on every node in range, which grows with the crowd. Routed paths keep a busy network quiet at the cost of depending on repeaters staying where they are.

## Try it

The Zero runs the companion side; the node is plugged into it by USB.

1. Open `meshtastic`. It looks for the node on `/dev/ttyACM0`; if the node sits elsewhere, press `tab`, choose **settings** and change **serial port**.
2. Press `tab` and open **channels**. The list is the node's enabled channels; a node fresh from the factory shows only the primary.
3. Press `tab` again and open **contacts**. Every entry is a node whose announcement reached this radio, directly or relayed.
4. In a terminal, trace the route to one of them: `meshtastic --port /dev/ttyACM0 --traceroute '!xxxxxxxx'` with that node's ID. The answer lists each relay on the way out and back with the SNR of every hop. Traceroute sends real packets, so use it sparingly on a shared mesh.

To blur the position your own node sends on the primary channel to about 3 km, set the channel option `module_settings.position_precision` to 13 with `--ch-index 0 --ch-set` on the same command line.

To compare, flash the node with MeshCore companion firmware and open `meshcore` instead. Its **contacts** list fills only as signed adverts arrive, and the repeaters in it are the fixed points every routed path runs through.
