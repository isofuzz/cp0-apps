---
title: Infrared remotes
sub: 38 kHz light and the codes a TV remote sends
apps: remote, ir-chat
kit: built-in IR; M5 Unit IR (optional, stronger)
see: sub-ghz-remotes, modulation, ble
facts:
  Carrier: ~38 kHz (RC-5 36, Sony 40)
  Protocols: NEC, RC-5/6, Sony SIRC
  NEC frame: 32 bits, 9 + 4.5 ms lead
  Tool: ir-ctl on the LIRC layer
  Range: a few metres, line of sight
---
A television remote is radio's quieter neighbour: it sends no radio at all, only invisible light. A diode flashes near-infrared at around 940 nm and a sensor in the set watches for it. The trick that makes it work in a bright room is the *carrier*. The light is not simply switched on and off; it is flickered at about 38 kHz, and the receiver only listens for flicker at that rate. Sunlight and lamps are steady, so they are ignored, and the remote's pulses stand out against them.

## The NEC protocol

Several remote protocols share the band, and the most common is *NEC*. A press begins with a *leader*: the carrier on for 9 milliseconds, then off for 4.5, which tells the receiver a frame is starting and lets it set its gain. Then come 32 bits. Each bit is a short burst of carrier followed by a gap, and the gap length carries the value: a short gap is a 0, a long gap is a 1.

![An NEC frame: a 9 and 4.5 ms leader, then bits set by gap length](infrared-nec.png)

The 32 bits are four bytes: an 8-bit *address* that picks the device, then the same address inverted, then an 8-bit *command* for the button, then the command inverted. The inverted copies are a check: the receiver adds each byte to its inverse and should get all ones, or it throws the frame away. Holding a button down sends a short repeat code rather than the whole frame again.

## RC-5, RC-6 and Sony

Philips went a different way with *RC-5*, which uses a 36 kHz carrier and 14 bits encoded in Manchester, where each bit is a mid-point transition rather than a gap length. One of its bits is a *toggle* that flips each time the button is released and pressed, so the set can tell a held button from two separate presses. RC-6 is the later, faster Philips protocol. Sony's *SIRC* uses a 40 kHz carrier and codes its 12, 15 or 20 bits by the length of each mark, and it expects the frame sent three times. The carrier frequency and the way a bit is drawn are what separate the families; a receiver tuned for one does poorly with another.

On Linux these all run through the kernel's *rc-core* and LIRC layer, and the tool is `ir-ctl`. It can replay a captured raw pulse train or, given a protocol and a scancode, let the kernel's encoders build the waveform. The Zero has a built-in emitter on GPIO12 and receiver on GPIO13; that emitter is weak, good only at close range. The optional M5 Unit IR on the Grove port has a stronger 940 nm diode and a 38 kHz receiver, reaching farther, but it needs a boot overlay and a reboot and takes over the Grove UART while it is enabled.

## Replay and its limits

An IR code is fixed and sent in the clear, so a receiver nearby learns it and a blaster sends it back; a universal remote is exactly that, and a TV-B-Gone that walks every TV power code is the same trick at scale. For a television this hardly matters, but some IR-controlled locks, gates and set-top boxes trust a code no better than a garage remote trusts a fixed one. The defences are physical and procedural: IR is line of sight and short range, so interception needs someone in the room, and anything that matters should use a rolling code or move to an RF link that authenticates. A remote also leaks sideways, since a sniffer in the room learns which devices a person controls and when.

## Try it

Open `remote`. The home screen lists the built-in universal remotes first, then any you have learned, and the top right shows which emitter will send.

1. Make a custom remote with `n`, open it, and press `l` to learn a button. Point a real remote at the receiver below the screen and press a button; the capture is stored.
2. Open the remote and press `enter` on that button to send it back at the device it came from. The key flashes and the speaker clicks.
3. On a stored button, press `v` for the raw view. A learned button shows the `ir-ctl` replay command and a preview of its pulse timings; a universal button shows the scancode lines it sends.
4. Try the built-in **TV** remote. Its power button sends every stored brand's power code in turn, so one press often works on whatever set is in the room.

A Cardputer ADV running Bruce makes a handy test remote. Its **IR** menu, **Custom IR**, sends a code from an `.ir` file on its SD card through its LED; hold it a few centimetres from the Zero's receiver while `remote` is learning, and the capture appears like any other. The ADV has no receiver of its own, so Bruce's **IR Read** needs an M5 Unit IR on the Grove port, chosen under **Config**, **Ir RX Pin**.

For a different use of the same hardware, `ir-chat` sends short text between two Zeros pointed at each other over the built-in IR, line of sight, a few metres apart. Point IR only at equipment that is yours.
