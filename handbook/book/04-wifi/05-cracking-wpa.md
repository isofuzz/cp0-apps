---
title: Cracking WPA
sub: Guessing the handshake offline, and what resists it
kit: Alfa to capture; a GPU PC to crack fast
apps: handshake
see: wpa2-handshake, passwords-hashes, deauth-pmf
facts:
  Attack: offline dictionary
  List: rockyou.txt, ~14M words
  Hashcat mode: 22000 (WPA)
  PMKID: Jens Steube, Aug 2018
  Defence: a long random passphrase
---
A captured WPA2 handshake holds no password, but it holds a *message integrity code* that was computed from the password. That is enough. An attacker who has the handshake can sit offline, with no further contact with the network, and test one guessed passphrase after another: run each guess through the same PBKDF2 and handshake maths, compute the MIC it would produce, and compare it with the captured one. A match is the password. This is an *offline dictionary attack*, and it is the main weakness of a WPA2 home network.

## The wordlist

Guesses come from a list. The most famous is `rockyou.txt`, roughly fourteen million passwords that spilled from a 2009 breach of a company called RockYou, sorted so the common ones come first. A handshake whose password is a dictionary word, a name, a date or a short predictable string falls to a list like this, often in seconds.

The standard tool is `hashcat`. It reads the captured handshake in a format called mode 22000, which was designed to hold either a four-way handshake or the PMKID described below, and grinds the wordlist against it. Older guides use mode 2500; 22000 replaced it.

## PMKID, without a client

Capturing a handshake normally means waiting for a device to join, or nudging one off so it reconnects. In August 2018 Jens Steube, the author of hashcat, found a shortcut while studying the then-new WPA3. On many routers a single frame early in the connection, the first message of the handshake, carries a value called the *PMKID*, computed from the PMK and both MAC addresses. That one value can be tested offline exactly like a handshake, and it can be requested straight from the access point with no client present at all. A clientless capture against a vulnerable router takes seconds.

## Why the Zero captures but a PC cracks

The 4096 PBKDF2 rounds that protect the PMK make every guess expensive, and that cost is the whole fight. The Zero's four slow CPU cores manage only a few thousand guesses a second, enough to find a password near the top of `rockyou.txt` as a demonstration, hopeless against anything more. A desktop graphics card runs the same maths across thousands of small cores at once and reaches hundreds of thousands to a few million guesses a second. The sensible division of labour is to capture in the field on the Zero, where the radio is, and crack later on a machine with a GPU, where the speed is.

Even a GPU is finite. Twelve random lowercase letters is nearly 10^17 combinations; at a million guesses a second, grinding through all of them would take thousands of years, and adding digits and capitals pushes it far past any attacker's patience. That gap is the defence.

## Defences

The passphrase comes first: length and unpredictability, in that order. A passphrase that is not a word, a name, a date or a keyboard pattern never appears in a wordlist, so the dictionary attack has nothing to try. At sixteen or more random characters, or five or six unrelated words chosen by dice or a generator, even a fast GPU runs out of attacker patience long before it reaches the answer. The default passphrase printed on a router's label is usually random and long enough; the ones people choose to replace it with often are not.

A unique network name helps a little. Because the SSID is the salt, precomputed tables exist only for common names such as `linksys` or `NETGEAR`, and a distinctive name forces every guess to be computed from scratch. A capture is also only good for the passphrase in use when it was taken, so changing the passphrase after a suspected capture makes the old recording worthless.

The structural fixes remove the offline attack altogether. WPA3-Personal's SAE handshake gives a listener nothing to test, so a capture of it cannot be cracked at home. On networks with many users, 802.1X with per-user certificates (EAP-TLS) means there is no shared passphrase to steal in the first place.

## Try it

This continues the capture from the previous chapter, on your own test network. Cracking a network you do not own or have permission to test is a serious crime in most places; a throwaway network with a password you chose keeps the exercise honest.

1. In `handshake`, with a handshake captured, press `enter` to **crack**. It runs hashcat in mode 22000 against `rockyou.txt` and shows progress, speed and the result.
2. Give the test network a weak password such as `password123` first. It sits near the top of `rockyou.txt` and falls in seconds, with the password shown large.
3. Note the guess rate on screen. That number, a few thousand a second, is the Zero's honest ceiling.
4. Now set the test network to a sixteen-character random password, capture a fresh handshake, and crack again. Watch it run to the end of the list and report nothing found.

That second failure is the real lesson. The attack works perfectly; the long random password simply is not in the book.
