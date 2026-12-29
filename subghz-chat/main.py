#!/usr/bin/env python3
"""subghz-chat: direct device-to-device text chat over a CC1101 cap.

Two CardputerZeros with a CC1101 cap on the same band (315/433/868/915 MHz) and
channel can talk to each other without a node or internet. Range is shorter
than LoRa, but it works on more bands. For a mesh network use `meshtastic` or
`meshcore`; for line-of-sight IR use `ir-chat`. Radio and UI logic live in the SDK.

Keys:  type + Enter send   up/down scroll   Tab menu (channel/settings)   esc quit

Headless preview (the fake radio injects sample traffic):
    tools/cp0-preview apps/subghz-chat
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)

import cp0
import directchat

if __name__ == "__main__":
    directchat.run(cp0.App("subghz chat", fps=12), backend="subghz",
                   cfg_key="subghz-chat", title="subghz chat")
