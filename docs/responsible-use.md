# Responsible use of the active apps

Some of these apps are offensive security tools: they transmit, inject, spoof,
or crack. They exist for one reason, to show an attack from the inside so
you can detect it and defend against it. Every one of them ships paired with a
defensive app that shows the other side. None of them jams: indiscriminate
broadcast flooding is out of scope on purpose.

This is the policy the apps follow, and the bar any new active app has to meet.

## The rules the apps enforce

- **Authorised use only.** Run an active app on equipment you own or have
  written permission to test. Pointing one at networks, devices, or people you
  are not authorised to test is illegal in most places and is not what these
  tools are for. The exact wording lives in one place, `cp0.AUTHORIZED_USE`.
- **A deliberate gate before anything is sent.** Before the step that reaches
  out and touches another device, an active app stops and asks. Use
  `App.authorize(action, pair)` from the SDK: it states what is about to happen,
  names the defensive twin, and defaults to *cancel*, so a stray Enter does
  nothing.
- **Safe with no hardware.** With no radio (a desktop, `cp0-app test`, or the
  preview) every screen still renders from sample data and nothing is ever
  transmitted. The no-transmit guard lives in each app's driver, gated on
  `cp0.HEADLESS`, not in the UI, so previews stay honest.
- **The help page carries the lesson.** Every active app's `?` page explains how
  the attack works, names the defence, and includes the authorised-use line.

## Offensive app → defensive twin

Run the pair to see both sides of the same attack.

| active app | what it does | detect / defend with |
|---|---|---|
| deauth | sends 802.11 deauth frames | attackwatch (hears the flood); WPA3/PMF stops it |
| handshake | captures a WPA handshake, optional deauth | attackwatch; WPA3/PMF |
| eviltwin | rogue AP + captive portal | clonewatch, pinewatch |
| mitm | ARP-spoof a LAN device | lanwatch |
| hashcatch | LLMNR/NBT-NS/mDNS poisoning | lanwatch |
| revshell | catches a reverse shell | lanwatch, traffic (spot the callback) |
| tunnel | reverse SSH tunnel out | lanwatch, traffic (spot the tunnel) |
| badusb | wired USB HID injection | usbcheck |
| badbt | Bluetooth-LE HID injection | floodwatch, usbcheck |
| nrf24 | 2.4 GHz nRF24 MouseJack keystroke injection | usbcheck |
| nrf52840 | nRF52840 dongle: inject, sniff, Zigbee | usbcheck |
| tags | read / crack / clone / emulate tags | skimmer |
| signals | sub-GHz capture and replay | bugsweep; rolling code beats replay |
| capture | Wi-Fi recon + handshake/PMKID capture | attackwatch; WPA3/PMF |
| uhfrfid | UHF RFID read / write / clone / kill | check the factory TID, not just the EPC |
| passrecover | offline hash/file password cracking | a long, random passphrase |
| kali | launcher into the CLI security tools (retired from the home screen, code kept) | the device's detector/monitor apps |

The defensive apps (attackwatch, clonewatch, floodwatch, lanwatch, usbcheck, skimmer,
bugsweep, cellwatch, nearby, findcam, trackers, opsec) and the passive
monitors (pinewatch, traffic, motion, webscan) have no gate: they only listen or
audit your own gear, and several of them are the twin something above points to.

## Adding a new active app

1. Put the authorised-use line in the `?` help, from `cp0.AUTHORIZED_USE`.
2. Call `app.authorize("what is about to happen", pair="its defensive twin")`
   right before the first transmit / inject / active step. Honour the return
   value; do nothing on cancel.
3. Keep the real action behind the driver's `cp0.HEADLESS` guard so previews and
   `cp0-app test` never transmit.
4. Name the defensive twin in the help text, and add the pair to the table
   above. If no twin exists yet, that is a sign the defensive app is worth
   building too.
