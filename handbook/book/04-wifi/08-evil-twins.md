---
title: Evil twins
sub: Rogue access points and how a phone picks a network
kit: Alfa AWUS036ACM
apps: clonewatch, pinewatch, eviltwin
see: wifi-frames, deauth-pmf, wpa3
facts:
  Trust: a network is a name (SSID)
  Join by: SSID, not the AP's BSSID
  Karma: answer every probe, ~2005
  MANA: SensePost, 2014
  Catch: a captive portal page
---
A device decides which network it is looking at by name. When a phone joins `home-wifi` once, it remembers the name and will rejoin any access point broadcasting `home-wifi` later, often with no prompt and, for an open network, no password. It does not check that this is the same physical access point as before. A network, to a phone, is a string of text, and any radio can claim that string.

## How a client picks

A device finds a known network in one of two ways: it listens for a beacon carrying the remembered name, or it sends a probe asking for that name and waits for a reply. Either way the decision rests on the SSID, the human name, not on the BSSID, the access point's unique MAC address. An attacker who stands up an access point advertising a trusted SSID becomes, as far as the phone is concerned, that trusted network. This is an *evil twin*, or rogue access point.

The classic refinement is to answer everything. In the *Karma* attack, shown by Dino Dai Zovi and Shane Macaulay around 2005, the rogue access point watches for probe requests and replies "yes, that is me" to whatever name each device asks for, so it impersonates every network any nearby phone remembers at once. The *MANA* toolkit from SensePost in 2014 updated Karma for the era of quieter, randomised probes. Open networks are the easiest prey, since no password is needed to complete the join.

## What the twin does once joined

A device that joins a twin has handed its traffic to the attacker. The usual next step is a *captive portal*, the "sign in to continue" page that real café and hotel networks use. The fake portal asks for a password, an email login, a room number, anything the setting makes plausible, and records whatever is typed. The person signing in sees an ordinary-looking page and a network that works, and has no obvious sign that the access point is not the real one.

Often the twin is paired with a deauth from the previous chapter. The attacker knocks a device off the real network, and when it scans for somewhere to reconnect, the twin is the strongest radio advertising the right name, so the device joins it instead. On a network with protected management frames the deauth fails, which removes the easy push and leaves the twin waiting for a device to wander over on its own.

## Defences

Encryption is the first barrier, because a twin has to complete the same handshake as the real network. A device that saved `home-wifi` as a WPA2 or WPA3 network will not join an open network of that name, and a twin that does advertise WPA2 cannot finish the four-way handshake without the real passphrase: the MIC check fails and the client walks away. Evil twins therefore work best against open networks and captive portals, where there is nothing to prove.

On the client side, that means forgetting open networks after use and turning off automatic joining for them, so a phone does not silently reconnect to anything called `Airport Free WiFi`. A captive portal that asks for an email password, a bank login or anything beyond a room number is a warning sign in itself. Once connected to any shared network, HTTPS, with browsers that refuse to downgrade a site they know, and a VPN keep the traffic unreadable even to the access point carrying it.

Enterprise networks need one more step. With 802.1X the client must check the authentication server's certificate before sending its login; a device set to skip that check will hand its credentials to any twin that asks. Clients configured to trust only the organisation's own certificate, or that use EAP-TLS with no password at all, give a twin nothing.

From the outside, a twin shows itself as a known network name on an access point address never seen with that name before, or as one radio beaconing many unrelated names at once. Those are exactly the two patterns the apps below watch for.

## Try it

Two apps detect this from the outside, passively, and are safe to run anywhere. Both only listen.

1. Open `clonewatch` and press `space` to **watch**. It compares the networks around you with the ones it has seen before, and flags a trusted name that appears on an access point it has never seen use that name, which is what an evil twin looks like from outside.
2. On a flagged entry, press `enter` for the **detail**: the trusted BSSID against the impostor's, side by side.
3. Open `pinewatch` and press `space`. It groups access points by radio and flags any single radio beaconing a crowd of unrelated network names, the signature of a Karma-style box fishing for recognitions.

For the active side, on your own devices only, `eviltwin` stands up a network with a name you choose or clone from nearby, and shows which of your own phones join it and anything their captive portal catches. Standing up a network that imitates someone else's, to catch devices that are not yours, is illegal in most places; keep it to your own hardware.
