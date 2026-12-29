# meshcore: deploy notes

Companion UI for a MeshCore node over USB serial. It is a thin shell over the
shared SDK (`chatradio.MeshCoreRadio` and `chatui`, through `meshchat`).
Launcher folder: `lora`.

## Python dependency
Install it for your user on the device (no sudo needed):
```
python3 -m pip install --user meshcore
```
The library is imported lazily. If it is missing, the app shows a message
instead of crashing.

## Node
Flash a Cardputer ADV (or a Heltec or RAK board) with MeshCore Companion
firmware, move the Cap LoRa-1262 to it and connect it over USB. The port
defaults to `auto`: the `MESHCORE_PORT` setting, else a USB board the SDK's
`serialdev` table knows (ESP32-S3, RAK4631, XIAO nRF52840, CP210x/CH9102
bridges), else `/dev/ttyACM0`. Setup takes a tty path to pin it, or
`tcp:host:port` for a Wi-Fi companion node (meshcore's `create_tcp`, port 5000
by default). Rooms and channels are configured on the node.

## Not yet tested on hardware
Serial enumeration and the exact `meshcore` library calls in
`chatradio.MeshCoreRadio` have not been run against a real node yet.
