#!/usr/bin/env python3
"""lora-chat: direct device-to-device text chat over a LoRa (SX1262) cap.

Two CardputerZeros with a LoRa cap on the same band and channel can talk to
each other without a node or internet. This is the longest-range direct chat
(kilometres with a clear line of sight). The cap's GPS lets you share your
position. To join a mesh network, use the `meshtastic` or `meshcore` app.
Radio and UI logic live in the SDK (chatradio, chatui, directchat).

Keys:  type + Enter send   up/down scroll   Tab menu (channel/settings)   esc quit

Headless preview (the fake radio injects sample traffic):
    tools/cp0-preview apps/lora-chat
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
    directchat.run(cp0.App("lora chat", fps=12), backend="lora",
                   cfg_key="lora-chat", title="lora chat")
