#!/usr/bin/env python3
"""Passive probe-request sniffer backend for the CardputerZero.

Devices looking for Wi-Fi send probe-request frames that ask "is <network>
here?" and name networks they remember. probe listens for them in monitor mode
on a USB Wi-Fi adapter and builds a live list of the devices around you and what
each one is searching for.

It is passive: it only hears frames already in the air and never transmits or
connects. The SSIDs a device probes are the networks it has joined before, a
small window into where that device has been.

One caveat the UI repeats: modern phones randomise their MAC address and mostly
send broadcast probes (no name) to protect privacy, so you'll see fewer named
networks than a few years ago. probe flags randomised MACs as (random). What it
does show is real.

Nothing here draws; main.py imports it. Headless (preview, or a desktop) a
sample set of devices and probed SSIDs streams in so every screen renders with
no adapter.
"""
import collections
import os
import subprocess
import sys
import threading
import time

# The shared USB Wi-Fi adapter driver (mt7612u, any common chipset) handles
# monitor mode and the warm-up, shared by every Wi-Fi app. It ships to the device's site-packages with the SDK; add the
# repo SDK dir too so dev and preview on a computer find it.
_SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python")
if os.path.isdir(_SDK) and _SDK not in sys.path:
    sys.path.insert(0, _SDK)
import mt7612u as mt

_DN = subprocess.DEVNULL
HOP_CHANNELS = (1, 6, 11)
# 2.4 GHz only: phones probe on every band they scan and always scan 2.4, so the
# extra dwell per channel hears more devices than adding 5 GHz would.
HOP_5GHZ = False

# shared driver primitives from mt7612u
_sudo = mt._sudo
_kill_captures = mt.kill_captures
find_iface = mt.find_iface

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    HEADLESS = os.environ.get("CP0_HEADLESS") == "1"


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    return HEADLESS and os.environ.get("CP0_REAL") != "1"


def is_random_mac(mac):
    """True if `mac` is a locally-administered (randomised/private) address,
    the privacy MAC a modern phone makes up instead of its real one."""
    try:
        return bool(int(mac[:2], 16) & 0x02)
    except (ValueError, IndexError):
        return False


def _hex_ssid(h):
    if not h or h == "<MISSING>":          # tshark's marker for a nameless probe
        return ""
    try:
        s = bytes.fromhex(h).decode("utf-8", "replace")
        return s if s.strip() else ""
    except ValueError:
        return ""


class Sniffer:
    def __init__(self):
        from shutil import which
        self.iface = find_iface()
        self.fake = not (self.iface and which("tshark"))
        self.devices = {}          # mac -> {ssids:set, rssi, last, rand, probes}
        self.frames = 0
        self._lock = threading.Lock()
        self._stop = False
        self._proc = None
        self.channels = HOP_CHANNELS

    # -------- lifecycle (monitor + cold-RX warm-up come from the shared driver)
    def monitor_up(self):
        if not self.fake:
            mt.monitor_up(self.iface)

    def _warm(self):
        """Confirm RX is really flowing before capturing (and re-kick the
        mt76x2u cold-RX glitch). Shared in mt7612u.warm."""
        return bool(self.fake) or mt.warm(self.iface)

    def start(self):
        self._stop = False
        if self.fake:
            threading.Thread(target=self._fake_loop, daemon=True).start()
            return
        self.channels = mt.scan_channels(self.iface, five=HOP_5GHZ) or HOP_CHANNELS
        self._warm()
        self._proc = subprocess.Popen(
            ["sudo", "-n", "tshark", "-i", self.iface, "-l", "-n",
             "-Y", "wlan.fc.type_subtype==0x04",      # probe REQUEST
             "-T", "fields", "-e", "wlan.sa", "-e", "wlan.ssid",
             "-e", "radiotap.dbm_antsignal"],
            stdout=subprocess.PIPE, stderr=_DN, text=True)
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._hopper, daemon=True).start()

    def _hopper(self):
        ci = 0
        while not self._stop:
            _sudo("iw", "dev", self.iface, "set", "channel",
                  str(self.channels[ci % len(self.channels)]))
            ci += 1
            time.sleep(2.5)

    def _reader(self):
        for line in self._proc.stdout:
            if self._stop:
                break
            p = line.rstrip("\n").split("\t")
            if not p or not p[0]:
                continue
            sa = p[0].lower()
            ssid = _hex_ssid(p[1]) if len(p) > 1 else ""
            rssi = None
            if len(p) > 2 and p[2]:
                try:
                    rssi = max(int(float(x)) for x in p[2].split(",") if x)
                except ValueError:
                    rssi = None
            self._add(sa, ssid, rssi)

    def _add(self, mac, ssid, rssi):
        with self._lock:
            self.frames += 1
            d = self.devices.get(mac)
            if d is None:
                d = {"ssids": set(), "rssi": rssi, "last": time.time(),
                     "rand": is_random_mac(mac), "probes": 0}
                self.devices[mac] = d
            d["probes"] += 1
            d["last"] = time.time()
            if rssi is not None:
                d["rssi"] = rssi
            if ssid:                                # named (directed) probe
                d["ssids"].add(ssid)

    def _fake_loop(self):
        import random
        pool = [
            ("aa:bb:cc:11:22:33", ["HomeNet_5G", "Starbucks WiFi", "CDG_Lounge"]),
            ("3e:91:7a:4d:2c:0f", ["Pixel_2291"]),              # random MAC
            ("f0:18:98:ab:cd:ef", ["TheWilsons", "Hotel-Guest"]),
            ("6a:22:14:88:9e:01", []),                          # broadcast only
            ("b8:27:eb:55:66:77", ["eduroam", "MITnet", "home-iot"]),
        ]
        while not self._stop:
            mac, ssids = random.choice(pool)
            ssid = random.choice(ssids) if ssids and random.random() < 0.7 else ""
            self._add(mac, ssid, random.randint(-80, -40))
            time.sleep(0.25)

    # -------- readout
    def snapshot(self):
        """Devices newest-loudest first: [{mac, rand, rssi, ssids:[...], probes,
        last}]."""
        with self._lock:
            out = []
            for mac, d in self.devices.items():
                out.append({"mac": mac, "rand": d["rand"], "rssi": d["rssi"],
                            "ssids": sorted(d["ssids"]), "probes": d["probes"],
                            "last": d["last"]})
        out.sort(key=lambda x: (-(x["rssi"] or -100), -x["last"]))
        return out

    def source(self):
        """'live', 'sample' (preview), or 'no usb wi-fi' / 'no tshark' (on the
        device, showing sample data instead)."""
        if not self.fake:
            return "live"
        if _fake():
            return "sample"
        return "no usb wi-fi" if not self.iface else "no tshark"

    def stats(self):
        with self._lock:
            ndev = len(self.devices)
            nssid = len({s for d in self.devices.values() for s in d["ssids"]})
            return {"devices": ndev, "networks": nssid, "frames": self.frames,
                    "source": self.source()}

    def stop(self):
        self._stop = True
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        self._proc = None
        if not self.fake:
            _kill_captures()
            # Put the adapter back to NM-managed; monitor_up left it in monitor
            # mode, channel-hopping stopped, which would stall the next scan app.
            try:
                mt.restore(self.iface)
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":          # quick headless self-check (-> fake)
    s = Sniffer()
    s.start()
    time.sleep(1.5)
    print("stats:", s.stats())
    for d in s.snapshot():
        tag = "(random)" if d["rand"] else d["mac"]
        print("  %-18s %4s dBm  looking for: %s" %
              (tag, d["rssi"], ", ".join(d["ssids"]) or "(broadcast only)"))
    s.stop()
