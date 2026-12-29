#!/usr/bin/env python3
"""BLE HID keyboard for the CardputerZero: present the device over Bluetooth
Low Energy as a standard HID-over-GATT (HOGP) keyboard, so a paired computer,
phone or tablet treats it as a wireless keyboard and we can send keystrokes.

This is the backend for the `badbt` app, the wireless sibling of `badusb`
(a USB gadget, which needs the USB-SW switch on Slave). The Zero's own
controller (Cypress CYW43439, HCI version 5.2) works as an LE peripheral,
which is what this uses: no extra hardware.

Pure BlueZ over D-Bus (dbus-python + GLib), no raw L2CAP sockets, no SDP
hacks, no third-party libs. Standard GATT-server boilerplate (Application /
Service / Characteristic / Descriptor), an LE Advertisement, and a
Just-Works pairing Agent, plus the three HOGP services a host expects:

  * Device Information (0x180A) - PnP ID, so the host classifies us
  * Battery (0x180F)           - a battery level, which HID hosts poll
  * Human Interface Device (0x1812):
      HID Information (0x2A4A), Report Map (0x2A4B, the 8-byte boot-keyboard
      descriptor), HID Control Point (0x2A4C), Protocol Mode (0x2A4E), and a
      Report (0x2A4D, notify) carrying each 8-byte input report.

The report format is IDENTICAL to the old USB boot-keyboard report (1 modifier
byte, 1 reserved, 6 keycodes), so badbt.py's parser and steps_to_reports()
feed this unchanged.

Flow: start() registers the GATT app + advertisement and returns immediately;
the GLib main loop runs in a background thread. A host then discovers us,
pairs (Just Works), and subscribes to the Report characteristic (StartNotify)
- that subscription is the real "ready to type" signal, exposed as
is_ready(). send_report(bytes8) pushes one report as a notification.

Only use this against computers you own or are authorised to test.

Standalone test (on the device):
    python3 blehid.py                 # advertise; pair from your own machine;
                                      # once connected+subscribed it types a
                                      # short test line, then idles.
    python3 blehid.py --check         # register + advertise for 20s, print
                                      # state, tear down. No typing. For
                                      # verifying the GATT/advert path only.
"""
import sys
import time
import threading

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib

BLUEZ = "org.bluez"
ADAPTER_IFACE = "org.bluez.Adapter1"
DEVICE_IFACE = "org.bluez.Device1"
GATT_MANAGER_IFACE = "org.bluez.GattManager1"
LE_ADVERT_MANAGER_IFACE = "org.bluez.LEAdvertisingManager1"
LE_ADVERT_IFACE = "org.bluez.LEAdvertisement1"
AGENT_MANAGER_IFACE = "org.bluez.AgentManager1"
AGENT_IFACE = "org.bluez.Agent1"
GATT_SERVICE_IFACE = "org.bluez.GattService1"
GATT_CHRC_IFACE = "org.bluez.GattCharacteristic1"
GATT_DESC_IFACE = "org.bluez.GattDescriptor1"
DBUS_OM_IFACE = "org.freedesktop.dbus.ObjectManager".replace("dbus", "DBus")
DBUS_PROP_IFACE = "org.freedesktop.DBus.Properties"

AGENT_PATH = "/cp0/badbt/agent"
APP_PATH = "/cp0/badbt"

# The standard USB HID boot-keyboard report descriptor (8-byte report: 1
# modifier byte, 1 reserved, 6 keycodes). Same bytes HOGP uses as the Report
# Map, and the same report the parser builds.
BOOT_KEYBOARD_REPORT_DESC = bytes([
    0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x05, 0x07,
    0x19, 0xE0, 0x29, 0xE7, 0x15, 0x00, 0x25, 0x01,
    0x75, 0x01, 0x95, 0x08, 0x81, 0x02, 0x95, 0x01,
    0x75, 0x08, 0x81, 0x01, 0x95, 0x05, 0x75, 0x01,
    0x05, 0x08, 0x19, 0x01, 0x29, 0x05, 0x91, 0x02,
    0x95, 0x01, 0x75, 0x03, 0x91, 0x01, 0x95, 0x06,
    0x75, 0x08, 0x15, 0x00, 0x25, 0x65, 0x05, 0x07,
    0x19, 0x00, 0x29, 0x65, 0x81, 0x00, 0xC0,
])

APPEARANCE_KEYBOARD = 0x03C1


# ---------------------------------------------------------------- D-Bus errors
class InvalidArgsException(dbus.exceptions.DBusException):
    _dbus_error_name = "org.freedesktop.DBus.Error.InvalidArgs"


class NotSupportedException(dbus.exceptions.DBusException):
    _dbus_error_name = "org.bluez.Error.NotSupported"


class FailedException(dbus.exceptions.DBusException):
    _dbus_error_name = "org.bluez.Error.Failed"


# ---------------------------------------------------------------- GATT base
class Application(dbus.service.Object):
    def __init__(self, bus):
        self.path = APP_PATH
        self.services = []
        dbus.service.Object.__init__(self, bus, self.path)

    def get_path(self):
        return dbus.ObjectPath(self.path)

    def add_service(self, service):
        self.services.append(service)

    @dbus.service.method(DBUS_OM_IFACE, out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self):
        response = {}
        for service in self.services:
            response[service.get_path()] = service.get_properties()
            for chrc in service.characteristics:
                response[chrc.get_path()] = chrc.get_properties()
                for desc in chrc.descriptors:
                    response[desc.get_path()] = desc.get_properties()
        return response


class Service(dbus.service.Object):
    PATH_BASE = APP_PATH + "/service"

    def __init__(self, bus, index, uuid, primary):
        self.path = self.PATH_BASE + str(index)
        self.uuid = uuid
        self.primary = primary
        self.characteristics = []
        dbus.service.Object.__init__(self, bus, self.path)

    def get_properties(self):
        return {GATT_SERVICE_IFACE: {
            "UUID": self.uuid,
            "Primary": self.primary,
            "Characteristics": dbus.Array(
                [c.get_path() for c in self.characteristics], signature="o"),
        }}

    def get_path(self):
        return dbus.ObjectPath(self.path)

    def add_characteristic(self, chrc):
        self.characteristics.append(chrc)

    @dbus.service.method(DBUS_PROP_IFACE, in_signature="s", out_signature="a{sv}")
    def GetAll(self, interface):
        if interface != GATT_SERVICE_IFACE:
            raise InvalidArgsException()
        return self.get_properties()[GATT_SERVICE_IFACE]


class Characteristic(dbus.service.Object):
    def __init__(self, bus, index, uuid, flags, service):
        self.path = service.path + "/char" + str(index)
        self.uuid = uuid
        self.service = service
        self.flags = flags
        self.descriptors = []
        self.notifying = False
        self.value = dbus.Array([], signature="y")
        dbus.service.Object.__init__(self, bus, self.path)

    def get_properties(self):
        return {GATT_CHRC_IFACE: {
            "Service": self.service.get_path(),
            "UUID": self.uuid,
            "Flags": self.flags,
            "Descriptors": dbus.Array(
                [d.get_path() for d in self.descriptors], signature="o"),
        }}

    def get_path(self):
        return dbus.ObjectPath(self.path)

    def add_descriptor(self, desc):
        self.descriptors.append(desc)

    @dbus.service.method(DBUS_PROP_IFACE, in_signature="s", out_signature="a{sv}")
    def GetAll(self, interface):
        if interface != GATT_CHRC_IFACE:
            raise InvalidArgsException()
        return self.get_properties()[GATT_CHRC_IFACE]

    @dbus.service.signal(DBUS_PROP_IFACE, signature="sa{sv}as")
    def PropertiesChanged(self, interface, changed, invalidated):
        pass

    @dbus.service.method(GATT_CHRC_IFACE, in_signature="a{sv}", out_signature="ay")
    def ReadValue(self, options):
        return self.value

    @dbus.service.method(GATT_CHRC_IFACE, in_signature="aya{sv}")
    def WriteValue(self, value, options):
        self.value = value

    @dbus.service.method(GATT_CHRC_IFACE)
    def StartNotify(self):
        self.notifying = True

    @dbus.service.method(GATT_CHRC_IFACE)
    def StopNotify(self):
        self.notifying = False


class Descriptor(dbus.service.Object):
    def __init__(self, bus, index, uuid, flags, chrc):
        self.path = chrc.path + "/desc" + str(index)
        self.uuid = uuid
        self.flags = flags
        self.chrc = chrc
        self.value = dbus.Array([], signature="y")
        dbus.service.Object.__init__(self, bus, self.path)

    def get_properties(self):
        return {GATT_DESC_IFACE: {
            "Characteristic": self.chrc.get_path(),
            "UUID": self.uuid,
            "Flags": self.flags,
        }}

    def get_path(self):
        return dbus.ObjectPath(self.path)

    @dbus.service.method(DBUS_PROP_IFACE, in_signature="s", out_signature="a{sv}")
    def GetAll(self, interface):
        if interface != GATT_DESC_IFACE:
            raise InvalidArgsException()
        return self.get_properties()[GATT_DESC_IFACE]

    @dbus.service.method(GATT_DESC_IFACE, in_signature="a{sv}", out_signature="ay")
    def ReadValue(self, options):
        return self.value

    @dbus.service.method(GATT_DESC_IFACE, in_signature="aya{sv}")
    def WriteValue(self, value, options):
        self.value = value


def _ay(data):
    return dbus.Array([dbus.Byte(b) for b in data], signature="y")


# ---------------------------------------------------------------- HID chars
class ReportMapChrc(Characteristic):
    UUID = "00002a4b-0000-1000-8000-00805f9b34fb"

    def __init__(self, bus, index, service):
        super().__init__(bus, index, self.UUID, ["read"], service)
        self.value = _ay(BOOT_KEYBOARD_REPORT_DESC)


class HIDInfoChrc(Characteristic):
    UUID = "00002a4a-0000-1000-8000-00805f9b34fb"

    def __init__(self, bus, index, service):
        super().__init__(bus, index, self.UUID, ["read"], service)
        # bcdHID 0x0111, countryCode 0, flags 0x03 (RemoteWake|NormallyConnectable)
        self.value = _ay([0x11, 0x01, 0x00, 0x03])


class HIDControlPointChrc(Characteristic):
    UUID = "00002a4c-0000-1000-8000-00805f9b34fb"

    def __init__(self, bus, index, service):
        super().__init__(bus, index, self.UUID, ["write-without-response"], service)


class ProtocolModeChrc(Characteristic):
    UUID = "00002a4e-0000-1000-8000-00805f9b34fb"

    def __init__(self, bus, index, service):
        super().__init__(bus, index, self.UUID,
                         ["read", "write-without-response"], service)
        self.value = _ay([0x01])          # report protocol


class ReportReferenceDesc(Descriptor):
    UUID = "00002908-0000-1000-8000-00805f9b34fb"

    def __init__(self, bus, index, chrc):
        super().__init__(bus, index, self.UUID, ["read"], chrc)
        self.value = _ay([0x00, 0x01])    # report id 0, input report


class InputReportChrc(Characteristic):
    UUID = "00002a4d-0000-1000-8000-00805f9b34fb"

    def __init__(self, bus, index, service, on_subscribe=None):
        super().__init__(bus, index, self.UUID,
                         ["read", "notify"], service)
        self.value = _ay(bytes(8))
        self.add_descriptor(ReportReferenceDesc(bus, 0, self))
        self._on_subscribe = on_subscribe

    def StartNotify(self):
        self.notifying = True
        if self._on_subscribe:
            self._on_subscribe(True)

    StartNotify = dbus.service.method(GATT_CHRC_IFACE)(StartNotify)

    def StopNotify(self):
        self.notifying = False
        if self._on_subscribe:
            self._on_subscribe(False)

    StopNotify = dbus.service.method(GATT_CHRC_IFACE)(StopNotify)

    def send(self, report8):
        """Push one 8-byte report to the subscribed host as a notification."""
        self.value = _ay(report8)
        if self.notifying:
            self.PropertiesChanged(GATT_CHRC_IFACE, {"Value": self.value}, [])


class BatteryLevelChrc(Characteristic):
    UUID = "00002a19-0000-1000-8000-00805f9b34fb"

    def __init__(self, bus, index, service):
        super().__init__(bus, index, self.UUID, ["read", "notify"], service)
        self.value = _ay([100])


class PnPIDChrc(Characteristic):
    UUID = "00002a50-0000-1000-8000-00805f9b34fb"

    def __init__(self, bus, index, service):
        super().__init__(bus, index, self.UUID, ["read"], service)
        # vendor id source 0x02 (USB-IF), vendor 0x1D6B (Linux Foundation),
        # product 0x0104, version 0x0100 - little-endian
        self.value = _ay([0x02, 0x6B, 0x1D, 0x04, 0x01, 0x00, 0x01])


# ---------------------------------------------------------------- services
class DeviceInfoService(Service):
    UUID = "0000180a-0000-1000-8000-00805f9b34fb"

    def __init__(self, bus, index):
        super().__init__(bus, index, self.UUID, True)
        self.add_characteristic(PnPIDChrc(bus, 0, self))


class BatteryService(Service):
    UUID = "0000180f-0000-1000-8000-00805f9b34fb"

    def __init__(self, bus, index):
        super().__init__(bus, index, self.UUID, True)
        self.add_characteristic(BatteryLevelChrc(bus, 0, self))


class HIDService(Service):
    UUID = "00001812-0000-1000-8000-00805f9b34fb"

    def __init__(self, bus, index, on_subscribe=None):
        super().__init__(bus, index, self.UUID, True)
        self.add_characteristic(HIDInfoChrc(bus, 0, self))
        self.add_characteristic(ReportMapChrc(bus, 1, self))
        self.add_characteristic(HIDControlPointChrc(bus, 2, self))
        self.add_characteristic(ProtocolModeChrc(bus, 3, self))
        self.input_report = InputReportChrc(bus, 4, self, on_subscribe=on_subscribe)
        self.add_characteristic(self.input_report)


# ---------------------------------------------------------------- advertisement
class Advertisement(dbus.service.Object):
    PATH = APP_PATH + "/advertisement"

    def __init__(self, bus, local_name):
        self.bus = bus
        self.local_name = local_name
        dbus.service.Object.__init__(self, bus, self.PATH)

    def get_path(self):
        return dbus.ObjectPath(self.PATH)

    def get_properties(self):
        return {LE_ADVERT_IFACE: {
            "Type": "peripheral",
            "ServiceUUIDs": dbus.Array([HIDService.UUID], signature="s"),
            "LocalName": dbus.String(self.local_name),
            "Appearance": dbus.UInt16(APPEARANCE_KEYBOARD),
            "Discoverable": dbus.Boolean(True),
            "IncludeTxPower": dbus.Boolean(True),
        }}

    @dbus.service.method(DBUS_PROP_IFACE, in_signature="s", out_signature="a{sv}")
    def GetAll(self, interface):
        if interface != LE_ADVERT_IFACE:
            raise InvalidArgsException()
        return self.get_properties()[LE_ADVERT_IFACE]

    @dbus.service.method(LE_ADVERT_IFACE, in_signature="", out_signature="")
    def Release(self):
        pass


# ---------------------------------------------------------------- agent
class Agent(dbus.service.Object):
    """Just-Works pairing agent: auto-accepts, needs no input/display."""

    def __init__(self, bus):
        dbus.service.Object.__init__(self, bus, AGENT_PATH)

    @dbus.service.method(AGENT_IFACE, in_signature="", out_signature="")
    def Release(self):
        pass

    @dbus.service.method(AGENT_IFACE, in_signature="os", out_signature="")
    def AuthorizeService(self, device, uuid):
        return

    @dbus.service.method(AGENT_IFACE, in_signature="o", out_signature="s")
    def RequestPinCode(self, device):
        return "0000"

    @dbus.service.method(AGENT_IFACE, in_signature="o", out_signature="u")
    def RequestPasskey(self, device):
        return dbus.UInt32(0)

    @dbus.service.method(AGENT_IFACE, in_signature="ouq", out_signature="")
    def DisplayPasskey(self, device, passkey, entered):
        return

    @dbus.service.method(AGENT_IFACE, in_signature="os", out_signature="")
    def DisplayPinCode(self, device, pincode):
        return

    @dbus.service.method(AGENT_IFACE, in_signature="ou", out_signature="")
    def RequestConfirmation(self, device, passkey):
        return

    @dbus.service.method(AGENT_IFACE, in_signature="o", out_signature="")
    def RequestAuthorization(self, device):
        return

    @dbus.service.method(AGENT_IFACE, in_signature="", out_signature="")
    def Cancel(self):
        pass


# ---------------------------------------------------------------- keyboard
def find_adapter(bus):
    remote = dbus.Interface(bus.get_object(BLUEZ, "/"),
                            "org.freedesktop.DBus.ObjectManager")
    for path, ifaces in remote.GetManagedObjects().items():
        if GATT_MANAGER_IFACE in ifaces and LE_ADVERT_MANAGER_IFACE in ifaces:
            return path
    return None


class BLEKeyboard:
    """Bluetooth LE HID keyboard. start() in the background, is_ready() once a
    host has paired and subscribed, send_report() to type, stop() to tear down.
    """

    def __init__(self, name="cardputer-zero"):
        self.name = name
        self._ready = threading.Event()
        self._subscribed = False
        self._loop = None
        self._thread = None
        self._bus = None
        self._adapter_path = None
        self._app = None
        self._advert = None
        self._agent = None
        self._gatt_mgr = None
        self._advert_mgr = None
        self._started = threading.Event()
        self._advertising = False
        self._error = None

    # -- called from the GLib thread when a host subscribes/unsubscribes
    def _on_subscribe(self, subscribed):
        self._subscribed = subscribed
        if subscribed:
            self._ready.set()
        else:
            self._ready.clear()

    def is_ready(self):
        return self._ready.is_set()

    def is_advertising(self):
        return self._advertising

    def wait_ready(self, timeout):
        return self._ready.wait(timeout)

    def _setup(self):
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        self._bus = dbus.SystemBus()
        self._adapter_path = find_adapter(self._bus)
        if not self._adapter_path:
            raise FailedException("no BLE adapter with GATT + advertising support")

        adapter_obj = self._bus.get_object(BLUEZ, self._adapter_path)
        props = dbus.Interface(adapter_obj, DBUS_PROP_IFACE)
        props.Set(ADAPTER_IFACE, "Powered", dbus.Boolean(True))
        props.Set(ADAPTER_IFACE, "Pairable", dbus.Boolean(True))
        try:
            props.Set(ADAPTER_IFACE, "Alias", dbus.String(self.name))
        except dbus.exceptions.DBusException:
            pass

        # pairing agent (Just Works)
        self._agent = Agent(self._bus)
        agent_mgr = dbus.Interface(self._bus.get_object(BLUEZ, "/org/bluez"),
                                   AGENT_MANAGER_IFACE)
        agent_mgr.RegisterAgent(AGENT_PATH, "NoInputNoOutput")
        try:
            agent_mgr.RequestDefaultAgent(AGENT_PATH)
        except dbus.exceptions.DBusException:
            pass

        # GATT application
        self._app = Application(self._bus)
        self._app.add_service(DeviceInfoService(self._bus, 0))
        self._app.add_service(BatteryService(self._bus, 1))
        self._hid = HIDService(self._bus, 2, on_subscribe=self._on_subscribe)
        self._app.add_service(self._hid)

        self._gatt_mgr = dbus.Interface(adapter_obj, GATT_MANAGER_IFACE)
        self._advert_mgr = dbus.Interface(adapter_obj, LE_ADVERT_MANAGER_IFACE)
        self._advert = Advertisement(self._bus, self.name)

        reg = {"app": False, "adv": False}

        def app_ok():
            reg["app"] = True

        def app_err(e):
            self._error = "GATT register failed: %s" % e
            self._loop.quit()

        def adv_ok():
            reg["adv"] = True
            self._started.set()

        def adv_err(e):
            self._error = "advertise failed: %s" % e
            self._loop.quit()

        self._gatt_mgr.RegisterApplication(
            self._app.get_path(), {},
            reply_handler=app_ok, error_handler=app_err)
        self._advert_mgr.RegisterAdvertisement(
            self._advert.get_path(), {},
            reply_handler=adv_ok, error_handler=adv_err)

    def _run(self):
        try:
            self._setup()
        except Exception as e:  # noqa: BLE001
            self._error = str(e)
            self._started.set()
            return
        self._loop = GLib.MainLoop()
        self._loop.run()

    def start(self, timeout=10):
        """Register and begin advertising. Returns True once advertising, or
        raises if registration failed within `timeout` seconds."""
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        if not self._started.wait(timeout):
            raise FailedException("BLE start timed out")
        if self._error:
            raise FailedException(self._error)
        self._advertising = True
        return True

    def send_report(self, report8):
        """Queue one 8-byte report to the subscribed host. Thread-safe: the
        actual D-Bus signal is emitted on the GLib thread."""
        if not self._subscribed:
            return False
        GLib.idle_add(lambda: self._hid.input_report.send(bytes(report8)) or False)
        return True

    def stop(self):
        def _teardown():
            try:
                self._advert_mgr.UnregisterAdvertisement(self._advert.get_path())
            except Exception:  # noqa: BLE001
                pass
            try:
                self._gatt_mgr.UnregisterApplication(self._app.get_path())
            except Exception:  # noqa: BLE001
                pass
            if self._loop:
                self._loop.quit()
            return False
        if self._loop and self._loop.is_running():
            GLib.idle_add(_teardown)
            if self._thread:
                self._thread.join(timeout=5)
        self._ready.clear()
        self._subscribed = False
        self._advertising = False


# ---------------------------------------------------------------- CLI test
def _main():
    check_only = "--check" in sys.argv
    kb = BLEKeyboard()
    print("starting BLE HID keyboard '%s'..." % kb.name)
    try:
        kb.start()
    except Exception as e:  # noqa: BLE001
        print("FAILED to start: %s" % e)
        return 1
    print("advertising as a BLE keyboard (appearance=keyboard, service=0x1812).")
    print("adapter:", kb._adapter_path)

    if check_only:
        print("--check: holding advertisement 20s, not typing. "
              "Scan from another device; you should see '%s' as a keyboard." % kb.name)
        for i in range(20, 0, -1):
            print("  %2ds  ready(subscribed)=%s" % (i, kb.is_ready()), end="\r")
            time.sleep(1)
        print("\ncheck done, tearing down.")
        kb.stop()
        return 0

    print("pair from your OWN computer/phone now. Waiting for it to connect "
          "and subscribe (up to 120s)...")
    if not kb.wait_ready(120):
        print("no host subscribed in time; tearing down.")
        kb.stop()
        return 1
    print("host subscribed! typing a short test line in 2s...")
    time.sleep(2)
    # type "hi" using the same 8-byte boot report the parser produces
    #   h = 0x0B, i = 0x0C ; release = all zero
    for kc in (0x0B, 0x0C):
        kb.send_report(bytes([0, 0, kc, 0, 0, 0, 0, 0]))
        time.sleep(0.02)
        kb.send_report(bytes(8))
        time.sleep(0.05)
    print("sent 'hi'. idling 10s so you can confirm, then tearing down.")
    time.sleep(10)
    kb.stop()
    return 0


if __name__ == "__main__":
    sys.exit(_main())
