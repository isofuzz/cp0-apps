#!/usr/bin/env python3
"""ir-chat: direct device-to-device text chat over the built-in IR transceiver.

Point two CardputerZeros at each other (line of sight, a few metres) and type.
Messages go out as a simple frame of IR pulses through `ir-ctl` (/dev/lirc0 TX,
/dev/lirc1 RX). It needs no cap or node, and the range is short. Radio and UI
logic live in the SDK (chatradio, chatui, directchat); the IR byte/pulse codec
is chatradio.IrRadio.

Keys:  type + Enter send   up/down scroll   Tab menu (channel/settings)   esc quit

Headless preview (the fake radio injects sample traffic):
    tools/cp0-preview apps/ir-chat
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
    directchat.run(cp0.App("ir chat", fps=12), backend="ir",
                   cfg_key="ir-chat", title="ir chat")
