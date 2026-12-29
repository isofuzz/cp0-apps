"""Utility meters heard by the RTL-SDR dongle, for the sensors app's "meters" page.

Many US electric, gas and water meters broadcast their register unencrypted in
the 902-928 MHz band for drive-by reading (Itron ERT, Neptune R900). rtl_433
has decoders for them; this module runs it through rtlsdr.Sensors with those
decoders only and keeps one record per meter.

These are other people's meters. Everything here lives in memory only: nothing
is written to disk, logged or synced, and it is all gone when the page closes.

Field names and the type table come from the rtl_433 source (src/devices/):
  ert_scm.c      model "ERT-SCM":  id, ert_type, consumption_data,
                                   physical_tamper, encoder_tamper
  scmplus.c      model "SCMplus":  id, EndpointType ("0xAB"), Consumption, Tamper
  ert_idm.c      model "IDM":      id, ERTType, LastConsumptionCount,
                                   TamperCounters, PowerOutageFlags, ...
                 model "NETIDM":   id, ERTType, LastConsumptionCount,
                                   LastGenerationCount, ...
  neptune_r900.c model "Neptune-R900": id, metertype, consumption, backflow,
                                   leak, leaknow, nouse
The low 4 bits of the ERT type give the commodity (get_meter_type_name() in
ert_idm.c, which follows rtlamr's Compatible-Meters list): 4 5 7 8 electric,
0 1 2 9 12 gas, 3 11 13 water. Anything else is shown as "type N".

Units: none of these decoders knows the unit. SCM consumption is a raw counter
(kWh on some electric meters, 10 Wh on others, cubic feet or hundreds of them
on gas); R900 is "might be 1/10 gallon". So readings are shown as raw counts.
"""
import time

import rtlsdr

# ERT meters hop over the band; 912.6 MHz at 2.4 MS/s covers 911.4-913.8 MHz,
# so each meter is heard when a hop lands inside it. -R limits rtl_433 to the
# meter decoders: 149 SCM, 154 SCM+, 160 IDM, 161 net IDM, 228 Neptune R900.
# -Y autolevel sets the detection threshold from the noise floor instead of
# the fixed -12 dB, which weak indoor signals do not reach.
# Measured on the device 2026-12-21 (indoor dipole): without
# autolevel 1 packet in 180 s; with it 8 packets from 3 gas meters in 150 s
# (SCM and SCM+, snr 10-17 dB). rtl_433 used 20-29% of one core at 2.4 MS/s.
# Sample line the parser was checked against (id shortened):
#   {"time": "2026-12-21 10:48:15", "model": "ERT-SCM", "id": ...114,
#    "physical_tamper": 3, "ert_type": 12, "encoder_tamper": 0,
#    "consumption_data": 487588, "mic": "CRC"}
FREQ_HZ = 912600155
RATE = 2400000
ARGS = ["-f", str(FREQ_HZ), "-s", str(RATE), "-Y", "autolevel",
        "-R", "149", "-R", "154", "-R", "160", "-R", "161", "-R", "228"]
FREQ_LABEL = "912.6 MHz"
MAX_METERS = 300                     # memory bound in a dense neighbourhood

ELECTRIC, GAS, WATER = "electric", "gas", "water"
_KIND = {4: ELECTRIC, 5: ELECTRIC, 7: ELECTRIC, 8: ELECTRIC,
         0: GAS, 1: GAS, 2: GAS, 9: GAS, 12: GAS,
         3: WATER, 11: WATER, 13: WATER}

# model -> (short message name, ERT type field, [(track name or "" for the
#           message name, reading field)], fields worth showing on the detail page)
_MODELS = {
    "ERT-SCM": ("scm", "ert_type", [("", "consumption_data")],
                ("physical_tamper", "encoder_tamper")),
    "SCMplus": ("scm+", "EndpointType", [("", "Consumption")],
                ("Tamper", "ProtocolID")),
    "IDM": ("idm", "ERTType", [("", "LastConsumptionCount")],
            ("TamperCounters", "PowerOutageFlags", "AsynchronousCounters",
             "ConsumptionIntervalCount", "ModuleProgrammingState")),
    "NETIDM": ("net idm", "ERTType", [("net use", "LastConsumptionCount"),
                                      ("net gen", "LastGenerationCount")],
               ("TamperCounters", "ConsumptionIntervalCount",
                "ModuleProgrammingState")),
    "Neptune-R900": ("r900", None, [("", "consumption")],
                     ("metertype", "backflow", "leak", "leaknow", "nouse")),
}
_MODELS["Neptune-R900BCD"] = _MODELS["Neptune-R900"]     # newer rtl_433 only


def _int(v):
    """rtl_433 prints some integers as "0x1E" strings; None if not a number."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    try:
        return int(str(v), 0)
    except (TypeError, ValueError):
        return None


def kind_of(model, ert_type):
    """(kind text, type code) for a packet. Neptune R900 is a water meter
    radio; ERT types go through the table above."""
    if model.startswith("Neptune-R900"):
        return WATER, None
    if ert_type is None:
        return "type ?", None
    code = ert_type & 0x0F
    return _KIND.get(code, "type %d" % code), code


def parse(o):
    """One rtl_433 JSON object -> a dict, or None if it is not a meter packet.

    {id, kind, code (ERT type low nibble or None), msg ("scm", "idm"...),
     readings [(track name, int)], flags [(field, value)]}"""
    spec = _MODELS.get(str(o.get("model", "")))
    if spec is None or "id" not in o:
        return None
    msg, type_field, fields, flag_fields = spec
    kind, code = kind_of(str(o["model"]), _int(o.get(type_field)) if type_field else None)
    readings = []
    for label, field in fields:
        v = _int(o.get(field))
        if v is not None:
            readings.append((label or msg, v))
    if not readings:
        return None
    return {"id": str(o["id"]), "kind": kind, "code": code, "msg": msg,
            "readings": readings,
            "flags": [(f, o[f]) for f in flag_fields if f in o]}


class Meters(rtlsdr.Sensors):
    """rtlsdr.Sensors tuned to the meter band, keeping one record per meter.

        m = Meters(); m.start()
        for d in m.devices():
            d["id"], d["kind"], d["reading"] (latest raw count), d["count"],
            d["first"], d["last"] (unix times), d["msgs"] (message types heard),
            d["tracks"] {name: (first value, latest value)}, d["flags"], d["raw"]

    A meter that sends both SCM and IDM is one record: each message type keeps
    its own first/latest pair, because their counters need not share a unit."""

    def __init__(self, extra=None):
        super().__init__(extra=ARGS if extra is None else extra)
        self.devs = {}                       # drop the base class's 433 samples
        self.packets = 0
        if rtlsdr.FAKE:
            self._fake_fill()

    def _fake_fill(self):
        """Sample meters for the headless preview. Made-up ids and counts."""
        now = time.time()
        for age, n, first, o in (
                (4, 9, 48213, {"model": "ERT-SCM", "id": 40112233, "ert_type": 7,
                               "physical_tamper": 0, "encoder_tamper": 0,
                               "consumption_data": 48217}),
                (31, 3, 912044, {"model": "ERT-SCM", "id": 55667788, "ert_type": 12,
                                 "physical_tamper": 1, "encoder_tamper": 0,
                                 "consumption_data": 912044}),
                (12, 5, 2260118, {"model": "IDM", "id": 17200456, "ERTType": 23,
                                  "TamperCounters": "0x0102030405 06",
                                  "PowerOutageFlags": "0x000000000000",
                                  "ConsumptionIntervalCount": 88,
                                  "LastConsumptionCount": 2260131}),
                (75, 2, 306120, {"model": "Neptune-R900", "id": 1540098877,
                                 "metertype": 3, "backflow": 0, "leak": 0,
                                 "leaknow": 0, "nouse": 1, "consumption": 306120}),
                (140, 1, 7731, {"model": "ERT-SCM", "id": 20304050, "ert_type": 6,
                                "physical_tamper": 0, "encoder_tamper": 0,
                                "consumption_data": 7731})):
            self._ingest(o, now=now - age)
            d = next(iter(self.devs[k] for k in self.devs if k[1] == str(o["id"])))
            d["count"], d["first"] = n, now - age - 60 * n
            d["msgs"] = {m: n for m in d["msgs"]}
            name = next(iter(d["tracks"]))
            d["tracks"][name][0] = first
        self.packets = sum(d["count"] for d in self.devs.values())

    def _ingest(self, o, now=None):
        p = parse(o)
        if p is None:
            return
        now = time.time() if now is None else now
        family = "r900" if p["msg"] == "r900" else "ert"
        key = (family, p["id"], p["code"])
        with self.lock:
            d = self.devs.get(key)
            if d is None:
                if len(self.devs) >= MAX_METERS:        # forget the longest-silent one
                    old = min(self.devs, key=lambda k: self.devs[k]["last"])
                    del self.devs[old]
                d = self.devs[key] = {"key": key, "id": p["id"], "count": 0,
                                      "first": now, "msgs": {}, "tracks": {}}
            d["name"] = d["kind"] = p["kind"]
            d["code"] = p["code"]
            d["count"] += 1
            d["last"] = now
            d["msgs"][p["msg"]] = d["msgs"].get(p["msg"], 0) + 1
            for name, v in p["readings"]:
                t = d["tracks"].setdefault(name, [v, v])
                t[1] = v
            d["reading"] = p["readings"][0][1]
            d["flags"] = p["flags"]
            d["raw"] = o
            self.packets += 1
        if self.on_packet:
            try:
                self.on_packet(o)
            except Exception:  # noqa: BLE001
                pass

    def devices(self):
        with self.lock:
            items = [dict(d, msgs=dict(d["msgs"]),
                          tracks={k: tuple(v) for k, v in d["tracks"].items()})
                     for d in self.devs.values()]
        items.sort(key=lambda d: (d["kind"], d["id"]))
        return items
