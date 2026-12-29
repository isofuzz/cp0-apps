---
title: The WPA2 handshake
sub: From passphrase to session keys in four frames
kit: Alfa AWUS036ACM (monitor mode)
apps: handshake
see: cracking-wpa, deauth-pmf, passwords-hashes
facts:
  PMK: PBKDF2-SHA1, 4096 rounds
  Salt: the network name (SSID)
  Handshake: 4 messages
  Session key: PTK, per connection
  Attack: KRACK (2017)
---
A home Wi-Fi password is not sent to the access point when a device joins. WPA2-Personal, the security on most home networks since the mid-2000s, turns the shared passphrase into keys through a fixed procedure, and the two sides then prove to each other that they got the same keys without either one transmitting the passphrase or the keys themselves.

## From passphrase to master key

The first step stretches the passphrase into a 256-bit *pairwise master key*, the PMK. The function is PBKDF2 with HMAC-SHA1, run 4096 times over the passphrase, using the network name, the SSID, as salt. The 4096 repetitions are deliberate: they make each guess slow to compute, which matters later when someone tries billions of guesses.

Because the SSID is the salt, the same passphrase produces a different PMK on a network called `linksys` than on one called `home-wifi`. This is why attackers keep precomputed tables only for the most common network names, and why an unusual SSID forces a guesser to start from scratch.

## The four-way handshake

The PMK is a long-term secret; it is never used directly to encrypt traffic. Instead, each time a device connects, the two sides run a *four-way handshake* to agree on a fresh per-session key, the *pairwise transient key* or PTK.

![The four messages that turn the master key into a session key](wpa2-handshake-4way.png)

1. The access point sends a random number, the *ANonce*.
2. The client picks its own random number, the *SNonce*, and now has everything it needs. It mixes the PMK, both random numbers and both MAC addresses to compute the PTK, and sends back its SNonce with a *message integrity code*, a MIC, a short tag that proves it holds the right PMK.
3. The access point computes the same PTK, checks the MIC, and replies with the *group temporal key*, the GTK, the shared key used for broadcasts to every device on the network.
4. The client acknowledges, and encrypted traffic begins.

The MIC carries the proof. It is computed from the PTK, which depends on the PMK, which depends on the passphrase, so a correct MIC proves both sides know the passphrase without the passphrase ever crossing the air. The random numbers mean the session key is different every time, even for the same passphrase.

## Where it leaks

The handshake is strong against someone watching it live, but it is not secret. All four messages travel as EAPOL frames, sent before encryption starts, so anyone in monitor mode can record them. Together they hold the two random numbers, both MAC addresses and the MIC. Everything needed to test a guessed passphrase offline is in that recording, which is the subject of the next chapter.

> In 2017 Mathy Vanhoef published KRACK, the key reinstallation attack. By replaying the third handshake message, an attacker could force a client to reinstall a key it was already using and reset the counter that is supposed to make each encrypted packet unique. That let some traffic be decrypted or forged without ever knowing the passphrase. It was patched in the clients and access points rather than in the standard.

## Defences

Nothing in the handshake can be hidden from a listener, so the defences sit on either side of it. The passphrase decides how long an offline guess takes, and a long random one puts a captured handshake out of reach. WPA3 replaces this exchange with SAE, which gives a listener nothing to test at all.

Businesses avoid the shared passphrase entirely. WPA2-Enterprise and WPA3-Enterprise use 802.1X: each person or device logs in to an authentication server, ideally with a certificate under EAP-TLS, and the PMK comes out of that login, different for every user and every session. There is no single network password to capture and crack. Against KRACK the fix was an update: clients and access points patched from late 2017 refuse to reinstall a key that is already in use, and a device that has had no update since then is still exposed.

## Try it

`handshake` walks through capturing a handshake and cracking it on one guided screen. It needs the Alfa in monitor mode. Run it only against a network you own, ideally a test network with a password chosen for the purpose.

1. Open `handshake` and press `space` to scan. The **networks** screen lists nearby access points with channel, signal and how many clients are connected.
2. Press `enter` on your own network. The **confirm** screen states exactly what happens next before anything transmits. Leave deauth off for now.
3. Press `space` to capture, then reconnect a device to that network (toggle its Wi-Fi off and on). When the four-way handshake lands, the screen reports it captured, and names the saved file.
4. Press `v` to see the raw tool output behind the capture.

The next chapter cracks what was captured here. Stop at the captured handshake for now.
