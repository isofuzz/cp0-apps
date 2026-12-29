---
title: Monitor mode
sub: Hearing every frame in the air, addressed here or not
kit: Alfa AWUS036ACM (MT7612U)
apps: capture
see: wifi-frames, wpa2-handshake, packet-capture
facts:
  Normal mode: managed (station)
  Raw mode: monitor (RFMON)
  Built-in: managed only
  Alfa chip: MT7612U, can monitor
  Hears: one channel at a time
---
A Wi-Fi card in normal use runs in *managed mode*, also called station mode. It associates with one access point and the hardware throws away every frame not addressed to it, so the operating system only ever sees traffic meant for this device. That filtering is what makes a crowded network usable: the card does the sorting before the software wakes up.

## Letting everything through

*Monitor mode*, sometimes written RFMON, switches that filter off. The card hands up every frame it can decode on its channel, no matter who sent it or who it was for, including all the management and control frames that normal mode hides. This is the foundation of every passive Wi-Fi tool. Without it a card sees only its own conversation; with it the card sees the whole room.

Each raw frame arrives wrapped in a *radiotap* header the driver adds, carrying what the hardware knew at the moment of reception: the channel, the signal strength in dBm, the data rate, sometimes the noise floor. The frame itself is unchanged; radiotap is the card's note about how it was heard, and it is where a tool reads the signal number next to each device. David Young designed the format for NetBSD to replace the fixed Prism and AVS headers of older drivers. Every field is optional and flagged in a bitmap at the front, so new fields can be added without breaking old parsers, and each driver fills in only what its hardware knows.

## Why one adapter and not the other

Not every card can do this. Monitor mode needs cooperation from the chip and its driver, and many consumer radios, including the one built into the Zero, simply refuse. The onboard radio uses a Broadcom chip through the `brcmfmac` driver and stays in managed mode. It also carries the Zero's own network connection, so putting it into monitor mode would cut the device off.

The external Alfa AWUS036ACM uses a MediaTek MT7612U chip through the `mt76x2u` driver, which does support monitor mode and frame injection. This is the one radio the Zero drives for raw Wi-Fi work. The tools find it by its driver rather than by name, so they never grab the onboard uplink by mistake.

A card hears one channel at a time. To survey a whole band a tool *channel hops*, retuning the card through 1, 6, 11 and the rest a few times a second, catching a slice of each. Anything transmitted while the card was parked on another channel is missed, which is why a passive capture run gets more complete the longer it is left.

> The MT7612U has a quirk worth knowing. A freshly enabled monitor interface sometimes delivers zero frames even though the air is full of beacons: the mode is set but the receiver is not flowing. The cure is to re-enable the interface and check again until frames appear. The Zero's tools do this warm-up automatically and treat an empty capture as a stuck radio, not an empty sky.

## Try it

`capture` is built around what each adapter can do. It reads the Wi-Fi interfaces and shows, in a row of capability chips, what each one can do. It must be run unsandboxed to reach the radio.

1. Open `capture` with the Alfa plugged in. The onboard `wlan0` shows as scan-only; the Alfa lights up the monitor features (monitor mode, client discovery, handshake and PMKID capture, deauth).
2. The **scan** screen draws the nearby networks as a radar and a ranked list: signal, name, security, channel.
3. With the Alfa in monitor mode, each access point in the list also shows the client devices currently associated with it, which managed-mode scanning cannot see.
4. Press `enter` on a network for its **detail**: the BSSID, channel and the clients talking to it.

Unplug the Alfa and open `capture` again. It now offers scan only, and reports that no monitor-capable adapter is present. That difference is the whole reason the external radio is on the device.

A Cardputer ADV running Bruce shows the other route to the same capability: its ESP32-S3 has a promiscuous mode built into the Wi-Fi chip. **WiFi**, then **Sniffer**, records the frames it hears to a `.pcap` file under `/BrucePCAP` on its SD card, which Wireshark or `tcpdump -r` opens. It covers one 2.4 GHz channel at a time and has no 5 GHz at all.
