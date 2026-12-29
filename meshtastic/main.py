#!/usr/bin/env python3
"""meshtastic: companion UI for a Meshtastic node on the CardputerZero.

Talks to a Meshtastic node with the official `meshtastic` library: meshtasticd
on this Zero (TCP localhost:4403) if it runs, else a node found on USB serial
(for example a Cardputer ADV flashed as the M5 "Mesh Kit"), and joins
the node's LoRa mesh. Channels are its group channels and Contacts is the
node list (Enter on a node opens a DM). Region, preset and channels are set on
the node. For direct device-to-device chat with a cap and no node, use
`lora-chat` or `subghz-chat`.

Keys:  type + Enter send   up/down scroll   Tab menu (channels/contacts/settings)
       esc quit

Headless preview (fake mesh data on every screen):
    tools/cp0-preview apps/meshtastic
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

import cp0
import meshchat

if __name__ == "__main__":
    meshchat.run(cp0.App("meshtastic", fps=12), mode="meshtastic",
                 cfg_key="meshtastic", title="meshtastic")
