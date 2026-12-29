#!/usr/bin/env python3
"""wifiadapter.py: the external USB Wi-Fi adapter helpers under a generic name.

Same API as mt7612u.py (which keeps its old name so existing apps don't
change). New code can `import wifiadapter as wa` and call wa.find_iface(),
wa.warm(), wa.Hopper, wa.scan(), wa.restore(), wa.scan_channels(), ...
Run it like mt7612u.py: `wifiadapter.py find|adapters|warm|scan|restore|selftest`.
"""
import sys

import mt7612u as _m
from mt7612u import (  # noqa: F401  re-exported API
    CH_24, CH_5, QUIRKS, SCAN_CHANNELS, SETTING, UNKNOWN_QUIRKS, Hopper, adapters,
    chan_of, channels_for, default_route_iface, driver_of, find_iface, kill_captures,
    list_candidates, monitor_up, parse_iw_scan, parse_phy_info, parse_proc_route,
    pick_adapter, prep_managed, quirks_for, rank_adapters, restore, scan, scan_channels,
    selftest, set_channel, warm)

if __name__ == "__main__":
    raise SystemExit(_m._main(sys.argv))
