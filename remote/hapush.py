#!/usr/bin/env python3
"""Publish a learned IR code to Home Assistant as an MQTT-discovery button.

When you expose a code in the ir app, this publishes a retained discovery config
to the broker. HA then creates a `button` entity that survives restarts and that
you can rename or use in automations, even after the app closes. Un-exposing
publishes an empty retained payload, which removes it.

Pressing the button in HA does not send IR yet; that needs an always-on bridge
service on the device. Until then there is no availability topic, so HA shows
the button as available rather than offline.

Broker settings come from a JSON file whose path is the IR_MQTT_CONFIG setting
(see cp0.setting). Keys: host, optional mesh_host (tried first), port, username,
password, discovery_prefix. The password is only passed to the MQTT client,
never logged or put on a command line. With no setting, no file or no paho,
available() is False and the ir app only records the choice locally.

Untested on device: the live publish path.
"""
import json
import os

try:
    import paho.mqtt.client as mqtt
except Exception:  # noqa: BLE001
    mqtt = None

def _cfg_path():
    try:
        import cp0
        p = cp0.setting("IR_MQTT_CONFIG")
    except Exception:  # noqa: BLE001
        p = os.environ.get("CP0_IR_MQTT_CONFIG")
    return os.path.expanduser(p) if p else None


MQTT_CFG = _cfg_path()
DEVICE = {"identifiers": ["cardputer_zero"], "name": "CardputerZero", "manufacturer": "M5Stack"}


def _cfg():
    if not MQTT_CFG:
        raise OSError("IR_MQTT_CONFIG is not set")
    with open(MQTT_CFG) as f:
        return json.load(f)


def available():
    """True when publishing is possible: paho is installed and the config file exists."""
    return mqtt is not None and bool(MQTT_CFG) and os.path.exists(MQTT_CFG)


def _publish(topic, payload, retain=True, timeout=6):
    """Connect, publish one retained message, disconnect. Returns True on
    success and never raises."""
    if not available():
        return False
    try:
        cfg = _cfg()
    except (OSError, ValueError):
        return False
    try:
        hosts = [h for h in (cfg.get("mesh_host"), cfg.get("host")) if h]
        port = int(cfg.get("port", 1883))
        cl = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="cardputer-ir")
        cl.username_pw_set(cfg.get("username"), cfg.get("password"))
    except Exception:  # noqa: BLE001  (bad port, non-dict config, old paho API)
        return False
    ok = {"v": False}

    def on_publish(c, u, mid, rc=None, props=None):
        ok["v"] = True

    cl.on_publish = on_publish
    for h in hosts:
        try:
            cl.connect(h, port, keepalive=20)
            cl.loop_start()
            info = cl.publish(topic, payload, qos=1, retain=retain)
            info.wait_for_publish(timeout)
            cl.loop_stop()
            cl.disconnect()
            return bool(info.is_published())
        except Exception:  # noqa: BLE001
            try:
                cl.loop_stop()
            except Exception:  # noqa: BLE001
                pass
            continue
    return False


def config_topic(slug):
    try:
        prefix = _cfg().get("discovery_prefix", "homeassistant")
    except (OSError, ValueError):
        prefix = "homeassistant"
    return "%s/button/cardputer_zero/%s/config" % (prefix, slug)


def publish_button(slug, name):
    """Create/update the HA button for a learned code. Returns True on success."""
    cfg = {
        "name": name,
        "unique_id": "cardputer_zero_%s" % slug,
        "command_topic": "cardputer/ir/%s/press" % slug,
        "device": DEVICE,
    }
    return _publish(config_topic(slug), json.dumps(cfg), retain=True)


def remove_button(slug):
    """Remove the HA button (empty retained payload on its config topic)."""
    return _publish(config_topic(slug), "", retain=True)
