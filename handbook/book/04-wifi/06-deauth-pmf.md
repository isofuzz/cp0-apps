---
title: Deauth and PMF
sub: The forged disconnect, and the signature that stops it
kit: Alfa AWUS036ACM (monitor mode)
apps: attackwatch, deauth
see: wpa2-handshake, wpa3, evil-twins
facts:
  Deauth: a management frame
  802.11: frame not authenticated
  Fix: 802.11w PMF, 2009
  WPA3: PMF required
  Not: jamming (that is noise)
---
A *deauthentication frame* is a short management frame that means "you are disconnected now", with a reason code. Access points send them legitimately: to drop an idle client, to rebalance load, to clear a device that has wandered out of range. In classic 802.11 these frames carry no signature. They are not encrypted and not authenticated, because they belong to the management traffic that stays in the clear on every network.

## The forged disconnect

Anyone in monitor mode can build a deauth frame that names the access point as its sender and a client as its target, and send it. The client has no way to tell the forgery from the real thing, so it believes it, drops the connection, and in almost all cases reconnects a moment later on its own.

That reconnection is the point. The deauth is rarely the goal in itself; it is a trigger. Forcing a reconnect makes the client perform a fresh four-way handshake, which an attacker who is listening captures for offline cracking. The same push can be used to knock a device off a real network so it latches onto a fake one, the subject of the next chapter.

A deauth is not jamming. Jamming blasts raw noise to drown a whole band, is illegal everywhere, and takes no account of which network it hits. A deauth is a single valid-looking frame aimed at one device on one network. The Zero's tools only ever send the targeted kind, against networks the operator owns.

## Protected management frames

The weakness was public early. John Bellardo and Stefan Savage of UC San Diego measured forged deauths against real networks at the USENIX Security Symposium in 2003, by which time several attack tools already sent them. The fix is named in the 2009 amendment 802.11w: *protected management frames*, PMF. With PMF switched on, the sensitive management frames, including deauth and disassociation, are signed with the session key agreed in the handshake. A forged deauth from an outsider has no valid signature, so the client rejects it and stays connected. The forgery simply stops working.

WPA3 makes PMF mandatory; a WPA3 network always rejects forged deauths. WPA2 can turn PMF on but historically shipped with it off, which is why the attack still works on many older networks and not on newer ones.

Router settings usually offer PMF as disabled, optional (sometimes "capable") or required. Optional protects only the clients that also support it and leaves older ones open to forged deauths; required protects every client but locks out devices too old to support it. A WPA3 network in transition mode runs PMF as optional so that WPA2 clients can still join, which means its WPA2 clients can still be knocked off. Setting PMF to required, once every device on the network supports it, closes the gap.

## Detecting it

A forged deauth cannot be prevented on a network without PMF, but it is easy to see. Legitimate deauths are rare, one at a time, and come with ordinary reason codes; an attack shows up as a burst of dozens or hundreds within a few seconds, often all claiming the same access point as sender. A monitor-mode listener counting deauth and disassociation frames per second spots the difference at once, and a run of them aimed at one network just before a client reconnects is the signature of a handshake capture in progress.

## Try it

`attackwatch` is the safe, passive half of this. It listens in monitor mode for deauth and disassociation frames and raises an alarm when it sees a flood, the signature of a deauth attack in progress. It never sends a deauth itself.

1. Open `attackwatch` with the Alfa connected. It sits at **CLEAR** when the air is quiet, normal background only.
2. A handful of deauths now and then is ordinary network housekeeping. A sudden burst pushes the level to **ELEVATED**, then **ATTACK**, and `attackwatch` names the network being hit and beeps.
3. Press `m` to mute the alarm; press `?` for the explanation.

A Cardputer ADV running Bruce does the same watching with no adapter, because its own Wi-Fi chip can receive management frames. **WiFi**, then **Jam Detect**, hops channels 1 to 11 about once a second, counts deauthentication and disassociation frames per second on each, and flags any channel above ten a second. Left on a desk, it keeps watch while the Zero's Wi-Fi stays connected.

For the active side, on a test network you own, `deauth` sends a small targeted burst at a single client of that network after an explicit "this is my network" confirm, and `attackwatch` on another device shows the burst arriving. Then switch the test network to WPA3, or to WPA2 with PMF required, and repeat: the client no longer drops, because the forged frame is now rejected. State in one sentence why the second attempt failed.
