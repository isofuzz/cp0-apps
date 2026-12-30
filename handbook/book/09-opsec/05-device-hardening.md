---
title: Device hardening
sub: Keeping a pocket computer from becoming a beacon
apps: opsec; ss in a terminal
see: privileges, scanning, discovery, hid-attacks
facts:
  opsec checks: 11, on the air and in the hand
  Open ports: ss -tlnp
  SSH: keys only, PasswordAuthentication no
  Card: personal folders encrypted, system files not
  Undo file: ~/.local/share/opsec/state.json
---
A pocket computer joins strange networks, carries several radios and holds keys and tokens for other systems. A tool meant for spotting surveillance is a poor one if it announces itself by name in every café and answers connections from anyone on the same Wi-Fi. The Zero is a small Debian Linux machine running from a microSD card, so what applies to it applies to most single-board computers, travel routers and handheld hacking tools.

## What it answers

A program that *listens* on a network port accepts connections from whoever can reach it. `ss -tlnp` lists the TCP listeners and the program behind each. An address of `127.0.0.1` means the machine itself only; `0.0.0.0` or `*` means every interface, and so every network the device joins.

Each listener is a door an attacker on the same network will find with a port scan. Security toolkits are frequent offenders: some install a web console that runs as root, listens on all interfaces and asks for no password. The defence has two layers. Stop what is not needed, then run a host firewall that drops new inbound connections from the physical interfaces while still allowing replies to the device's own traffic. On the Zero that firewall is a service called `cp0-firewall`; it leaves the Tailscale mesh open, so remote access works through an encrypted tunnel instead of the local network.

SSH, the remote shell, deserves its own line in the configuration. With `PasswordAuthentication no` in `/etc/ssh/sshd_config`, only holders of an authorised key can log in. Bots try common passwords on every SSH port they find on the internet, and against a key-only server they get nowhere. The Mirai botnet, found in August 2016, was built this way: it logged into cameras and routers over Telnet with a table of more than 60 factory-default usernames and passwords, and that October its traffic swamped the DNS provider Dyn.

## What it announces

Several ordinary services broadcast the device's name without being asked.

- Bluetooth set to *discoverable* is listed by every phone that scans, and its name, if it says `cardputer-zero`, tells everyone what it is.
- *mDNS*, run on Linux by avahi, announces `hostname.local` and the device's services to every network it joins.
- DHCP clients send the hostname to the router when they ask for an address, and most routers show it in their client list.
- A saved hidden Wi-Fi network makes the device call that network's name everywhere it goes, as a phone does.
- A Meshtastic node transmits its name, and a position if one is set, over LoRa to receivers kilometres away.

NetworkManager randomises the MAC address used for scans by default. Once connected, a profile can use `stable`, a random address that stays fixed for each network, so the device is not the same radio in every place it joins.

## What the card gives up

A card taken out of a small computer can be read on any other Linux machine. On a plain filesystem that means every file: SSH keys, API tokens, Wi-Fi passwords. Full-disk encryption with LUKS closes that, at the cost of a passphrase at every boot. The Zero takes a middle road. `doodad-lock` encrypts the personal folders with a passphrase, and leaves the system readable so it can start by itself. Two things follow. Wi-Fi passwords and the mesh login are still legible on the card, so a lost device should be removed from the mesh at once. And the folders are only sealed while the device is off: once the passphrase has been typed the key stays in memory, even behind a locked screen.

A readable system is also a writable one. In 2009 Joanna Rutkowska described the *evil maid* attack: someone with a few minutes alone with an encrypted laptop replaces its unencrypted boot code with a version that records the passphrase, and collects it on a second visit. Phones and modern laptops answer this with a chain of signatures that starts in the chip. Where that is missing, the fallback is to fingerprint the startup files while they are trusted and compare them later. It catches a careless edit. It cannot catch an attacker who also replaces the program that does the comparing.

The USB port is another way in. A cable or stick that claims to be a keyboard can type commands within a second of being plugged in. The Zero runs usbguard, which blocks new keyboard-type devices until they are approved in `usbcheck`.

Updates close holes that are already public, which are the ones attackers try first. On a device with patched drivers, a kernel upgrade can also break hardware, so a backup comes before the upgrade rather than after.

## Try it

`opsec` audits what the Zero itself gives away and offers fixes. Nothing changes without a confirmation.

1. Open `opsec`. The title shows a score such as `2 leaks` or `clean`; below it are the checks, worst first, each marked `ok`, `info`, `CHECK` or `LEAK`.
2. Move to **listening** and press `enter`. The page lists each socket open to the local network and whether `cp0-firewall` is active. Compare it with `ss -tlnp` in a terminal.
3. Open **wifi profiles**. Each saved network is listed with its problems: a real MAC, a hidden name, or a hostname sent over DHCP.
4. Back on the summary, press `t` for travel mode. The confirmation lists every change: Bluetooth hidden and not pairable with a generic name, avahi off, each profile given its own random MAC and told to keep the hostname to itself. Press `y`, then `r` to audit again.
5. Press `h` and `y` for home mode, which puts back exactly what travel mode changed.
6. Open **boot files** and press `enter` to remember them as good. After the next system update, open it again and read which files the update touched.
7. Press `s` for silent mode. The confirmation lists the transmitters it will stop, and the network drops with them. Press `s` again to bring them back.

Profile changes take effect at the next connection; only silent mode drops the current one.
