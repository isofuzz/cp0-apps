# meshtastic: deploy notes

Companion UI for a Meshtastic node. The LoRa radio is on the node, not in this
app. It is a thin shell over the shared SDK (`chatradio.MeshtasticRadio` and
`chatui`, through `meshchat`). Launcher folder: `lora`.

## Python dependency
Install it for your user on the device (no sudo needed):
```
python3 -m pip install --user meshtastic
```
The library is imported lazily. If it is missing, the app shows a message
instead of crashing.

## Connection options

The setup port defaults to `auto`, which `chatradio.resolve_mesh` turns into,
first that works: the `MESHTASTIC_PORT` setting, `meshtasticd` on TCP
localhost:4403 (B), a USB board the SDK's `serialdev` table knows (A; a RAK4631
or T-Echo before bare CP210x/CH9102 bridges like a Heltec V3 or T-Beam), then
`/dev/ttyACM0`. Type a tty path, `tcp` or `tcp:host[:port]` in setup to pin it.

A. External node over USB serial. Flash a Cardputer ADV (or a Heltec or RAK
board) as a Meshtastic node and connect it over USB. `chatradio` opens it with
`meshtastic.serial_interface.SerialInterface(devPath=...)`. Region, preset and
channels are configured on the node.

B. Local `meshtasticd` with the Cap LoRa-1262. If `meshtasticd` runs on the
CardputerZero bound to the cap on `/dev/spidev0.1`, it listens on TCP
localhost:4403 and the app connects with
`meshtastic.tcp_interface.TCPInterface(hostname="127.0.0.1")`. No second device
needed. The `lora-chat` app stops `meshtasticd` while it uses the cap, so the
two can't run at the same time.

## Not yet tested on hardware
Serial enumeration, the TCP path to `meshtasticd`, and the exact `meshtastic`
library calls in `chatradio.MeshtasticRadio` have not been run against a real
node yet. The port choice itself is covered by `sdk/tests/test_autodetect.py`.
