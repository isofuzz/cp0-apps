#!/usr/bin/env python3
"""meshcore: companion UI for a MeshCore node on the CardputerZero.

Talks to a MeshCore node over USB serial with the `meshcore` library and joins
the node's network. Channels are its rooms and Contacts is the node's contact
list (Enter on a contact opens a DM). Configuration is stored on the node. For
direct device-to-device chat with a cap and no node, use `lora-chat` or
`subghz-chat`.

Keys:  type + Enter send   up/down scroll   Tab menu (channels/contacts/settings)
       esc quit

Headless preview (fake mesh data on every screen):
    tools/cp0-preview apps/meshcore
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
    meshchat.run(cp0.App("meshcore", fps=12), mode="meshcore",
                 cfg_key="meshcore", title="meshcore")
