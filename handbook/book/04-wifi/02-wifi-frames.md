---
title: Wi-Fi frames
sub: Beacons, probes, and the addresses in the header
kit: Alfa AWUS036ACM (monitor mode)
apps: probes
see: monitor-mode, wifi-basics, trackers
facts:
  Frame kinds: management, control, data
  Beacon: about every 100 ms
  Addresses: up to 4 MACs per frame
  Encrypted: only the data payload
---
Everything a Wi-Fi radio sends is a *frame*, a short block of bytes with a fixed header on the front. There are three kinds. Management frames set up and tear down the connection. Control frames keep the air orderly. Data frames carry the actual traffic, the web pages and video. On a password-protected network only the data frames are encrypted. The management and control frames travel in the clear on every network, including WPA2 and WPA3, and that openness is what most Wi-Fi tools listen to.

## The ones that are always readable

An access point announces itself with a *beacon*, a management frame it sends about ten times a second (every 100 ms, measured as 1024 microseconds times a count the standard calls a time unit). The beacon carries the network name, the channel, the supported speeds and the security type. This is how a phone fills its list of nearby networks without connecting to any of them.

A device looking for a network sends a *probe request*, which can either ask for one network by name or ask the open question "is anyone here". Access points reply with a probe response, much like a beacon aimed at one device. Joining then takes two more management exchanges, *authentication* and *association*, which on a modern network are a formality before the real security handshake begins.

## MAC addresses in the header

Every network device has a *MAC address*, a six-byte number such as `a0:63:91:1c:4d:02` that names its radio. The first three bytes are the manufacturer's, assigned by the IEEE, so the address alone often reveals who made the device. The scheme comes from Xerox's early Ethernet, where Xerox itself handed out the manufacturer blocks before the IEEE took the registry over.

A Wi-Fi header carries up to four MAC addresses, more than the two a wired frame needs, because a frame on Wi-Fi usually passes through the access point on its way between two devices. In the common case three are used: the receiver, the sender, and the access point's own address, which doubles as the network's identifier, the *BSSID*. A frame travelling from a laptop to a website names the laptop as sender, the access point as receiver, and the access point again as BSSID.

![A data frame's three common addresses and what each one means](wifi-frames-header.png)

## The trail in a probe

Because probe requests can name a network, a phone searching for a remembered network broadcasts that name to the whole room. A list of the networks a device probes for is a rough history of where it has been: a home network, an employer, a named coffee shop, an airport.

This leak was obvious enough that phone makers closed most of it. Current versions of iOS and Android send a made-up, random MAC address in their probes instead of the real one, and lean on the quiet "is anyone here" probe rather than naming networks, so a device is harder to track from frame to frame and harder to tie to the networks it knows. The trail is thinner than it was a few years ago, but it has not vanished.

## Try it

`probes` listens for probe requests and shows, for each device nearby, the networks it is searching for. It needs the Alfa adapter in monitor mode; with none plugged in it streams a sample so the screens still render. It only listens, and transmits nothing.

1. Open `probes` with the Alfa connected. After a few seconds the **list** fills with nearby devices, loudest first.
2. A device shown as `(random)` is using a randomised MAC, the privacy measure above. Many modern phones will look like this.
3. Press `enter` on a device to open its **detail**: the named networks that device has asked for.
4. Most entries will be short or empty, because the quiet broadcast probe carries no name. An older device, or one with a specific network saved, may still spill a list.

Press `?` for the privacy note. The point of the exercise is to see how much the random MAC and the nameless probe have hidden, by seeing how little now shows.
