#!/usr/bin/env python3
"""eviltwin headless CLI, following the cp0 JSON convention.

Reuses the UI-free logic in apps/eviltwin/eviltwin.py. This app's only
transmitting step sits behind the on-screen confirm in main.py; the CLI has
no confirm screen to sit behind, so cli.py always forces the sample path
(CP0_FAKE=1) and never writes hostapd.conf/dnsmasq.conf or spawns anything,
even on the device.

    cp0-eviltwin state      # adapters, tool availability, nearby sample ssids
    cp0-eviltwin run        # a full sample session: live clients + a capture
    cp0-eviltwin selftest   # headless assertions on config text, parsing, flow

Only run the real thing against your own devices and your own network.
"""
import argparse
import importlib
import json
import os
import sys

os.environ.setdefault("CP0_HEADLESS", "1")
os.environ["CP0_FAKE"] = "1"

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_SDK = os.path.normpath(os.path.join(_HERE, "..", "sdk", "python"))
if os.path.isdir(_SDK):
    sys.path.insert(0, _SDK)

import eviltwin as E  # noqa: E402


def _selftest():
    """Headless assertions: adapter picking, config text, validation, the
    screen-flow model, and a full sample session lifecycle. Prints
    {ok,passed,total,checks}. Never spawns anything real."""
    checks = []

    def ck(name, cond):
        checks.append({"check": name, "ok": bool(cond)})
        return bool(cond)

    # --- adapters: the built-in uplink plus one external, external preferred
    adapters = E.list_adapters()
    ck("adapters: at least one", len(adapters) >= 1)
    ck("adapters: uplink flagged", any(a["default_route"] for a in adapters))
    ck("adapters: each carries a bands tuple", all("bands" in a for a in adapters))
    pick, is_uplink = E.preferred_adapter(adapters)
    ck("preferred: picks the non-uplink adapter", pick["ifname"] == "wlan1" and not is_uplink)

    # --- band: the sample roster is dual-band (the Alfa), so the band step
    # has something to show; the onboard-only case (CP0_FAKE=noext) must skip it
    ck("band: sample roster supports 5 GHz", E.supports_5ghz(adapters))
    os.environ["CP0_FAKE"] = "noext"
    importlib.reload(E)
    onboard_only = E.list_adapters()
    ck("band: onboard-only radio is 2.4 GHz only", not E.supports_5ghz(onboard_only))
    os.environ["CP0_FAKE"] = "1"
    importlib.reload(E)
    ck("band: channels_for_band 2.4", E.channels_for_band("2.4") == E.CHANNELS_24)
    ck("band: channels_for_band 5", E.channels_for_band("5") == E.CHANNELS_5)

    # --- nearby sample ssids
    nets = E.nearby_networks()
    ck("nearby: non-empty sample", len(nets) >= 1)
    ck("nearby: ssid/sec/chan shape", all({"ssid", "sec", "chan"} <= set(n) for n in nets))

    # --- validation
    ck("valid_ssid: rejects empty", not E.valid_ssid(""))
    ck("valid_ssid: rejects over 32 chars", not E.valid_ssid("x" * 33))
    ck("valid_ssid: accepts a normal name", E.valid_ssid("home-wifi"))
    ck("valid_channel: accepts 6", E.valid_channel("6"))
    ck("valid_channel: rejects 0", not E.valid_channel("0"))
    ck("valid_channel: rejects junk", not E.valid_channel("abc"))

    # --- config text: the fields that matter land in the file, nothing stray
    hc = E.hostapd_conf("test-ssid", "6", "wlan1")
    ck("hostapd.conf: has the ssid", "ssid=test-ssid" in hc)
    ck("hostapd.conf: has the channel", "channel=6" in hc)
    ck("hostapd.conf: open network, no wpa fields", "wpa=" not in hc)
    ck("hostapd.conf: 2.4 GHz band -> hw_mode=g (default)", "hw_mode=g" in hc)
    hc5 = E.hostapd_conf("test-ssid", "44", "wlan1", band="5")
    ck("hostapd.conf: 5 GHz band -> hw_mode=a", "hw_mode=a" in hc5 and "channel=44" in hc5)
    dc = E.dnsmasq_conf("wlan1", "/tmp/eviltwin-selftest.leases")
    ck("dnsmasq.conf: redirects all dns to the portal",
       ("address=/#/%s" % E.AP_IP) in dc)
    ck("dnsmasq.conf: dhcp range present", "dhcp-range=" in dc)

    # --- screen-flow model (shared with main.py's state machine)
    ck("flow: idle+setup_done->confirm", E.next_screen("idle", "setup_done") == "confirm")
    ck("flow: confirm+start->running", E.next_screen("confirm", "start") == "running")
    ck("flow: confirm+cancel->idle", E.next_screen("confirm", "cancel") == "idle")
    ck("flow: running+stop->idle", E.next_screen("running", "stop") == "idle")
    ck("flow: unknown pair unchanged", E.next_screen("confirm", "nope") == "confirm")

    # --- a full sample session lifecycle: confirms nothing real ever starts
    sess = E.Session("sample-net", "6", "wlan1", band="2.4")
    ck("session: fake session has no error", sess.error is None)
    ck("session: carries the band it was given", sess.band == "2.4")
    ck("session: nothing logged before anything happens", sess.log == [])
    sess.poll()
    ck("session: no clients/captures at t=0", sess.clients == [] and sess.captures == [])
    sess.start_t -= 10          # fast-forward the fake clock instead of sleeping
    sess.poll()
    ck("session: fake clients appear once fast-forwarded", len(sess.clients) >= 1)
    ck("session: fake capture appears once fast-forwarded", len(sess.captures) == 1)
    ck("session: capture never carries a raw password",
       all("password" not in cap for cap in sess.captures))
    line = E.capture_line(sess.captures[0])
    ck("capture_line: shows a length, not the secret value", "chars" in line and "alice" in line)
    ck("raw(): always returns a non-empty list", isinstance(sess.raw(), list) and bool(sess.raw()))
    sess.stop()

    passed = sum(1 for c in checks if c["ok"])
    return {"ok": passed == len(checks), "passed": passed,
            "total": len(checks), "checks": checks}


def main():
    p = argparse.ArgumentParser(prog="cp0-eviltwin", description="rogue AP + captive portal (JSON)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state")
    sub.add_parser("run")
    sub.add_parser("selftest")
    a = p.parse_args()

    try:
        if a.cmd == "state":
            adapters = E.list_adapters()
            pick, is_uplink = E.preferred_adapter(adapters)
            d = {"ok": True, "mode": E.mode(), "adapters": adapters,
                 "preferred_adapter": pick["ifname"], "preferred_is_uplink": is_uplink,
                 "nearby": E.nearby_networks(),
                 "tools": {"hostapd": E.have("hostapd"), "dnsmasq": E.have("dnsmasq")}}
        elif a.cmd == "run":
            sess = E.Session("cli-sample", "6", "wlan1", band="2.4")
            sess.start_t -= 10   # fast-forward so the sample roster + capture show up
            sess.poll()
            d = {"ok": True, "mode": E.mode(), "ssid": sess.ssid, "band": sess.band,
                 "clients": sess.clients, "captures": sess.captures, "raw": sess.raw()}
            sess.stop()
        elif a.cmd == "selftest":
            d = _selftest()
        else:  # pragma: no cover
            d = {"ok": False, "error": "unknown command"}
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        sys.exit(1)
    print(json.dumps(d))
    sys.exit(0 if d.get("ok") else 1)


if __name__ == "__main__":
    main()
