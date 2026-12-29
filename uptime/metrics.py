#!/usr/bin/env python3
"""Per-host CPU, RAM and disk for the pulse host view.

The rest of pulse needs no secret. Utilisation comes from Prometheus, queried
through Grafana's datasource proxy with a read-only (Viewer) service-account
token, so one token covers every host and node_exporter ports stay private.

Settings (env CP0_NAME, or NAME=value in ~/.config/cp0/settings):
  PULSE_METRICS_URL     Grafana base URL, e.g. https://grafana.example.lan
  PULSE_METRICS_DS      uid of the Prometheus datasource in Grafana
  PULSE_METRICS_HOSTS   which pulse hosts have node_exporter data, as
                        `label=instance` (or just `label` when they match)
Token: `cp0-secret set GRAFANA_TOKEN`, or a file named by PULSE_GRAFANA_TOKEN_FILE.

Certificates are not verified, since a private Grafana often uses an internal CA.

host_stats(label) returns {cpu, mem_used, mem_total, disk_used, disk_total,
disk_pct, load, uptime} in MB and GB, {"_need_token": True} when there is no
token, or None when the host has no metrics.
"""
import json
import os
import ssl
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

try:
    import cp0
    HEADLESS = bool(cp0.HEADLESS)
except Exception:  # noqa: BLE001
    cp0 = None
    HEADLESS = True


def setting(name):
    if cp0 is not None and hasattr(cp0, "setting"):
        return cp0.setting(name)
    return os.environ.get("CP0_" + name) or None


BASE = (setting("PULSE_METRICS_URL") or "").rstrip("/")
DS_UID = setting("PULSE_METRICS_DS") or ""
PROXY = "%s/api/datasources/proxy/uid/%s/api/v1/query" % (BASE, DS_UID)
TOKEN_FILE = setting("PULSE_GRAFANA_TOKEN_FILE")
TOKEN_PATH = os.path.expanduser(TOKEN_FILE) if TOKEN_FILE else None

# pulse host label -> Prometheus `instance` label. Hosts left out show
# up/down only.
HOST_INSTANCE = {}
for _item in (setting("PULSE_METRICS_HOSTS") or "").split(","):
    _label, _, _inst = _item.strip().partition("=")
    if _label.strip():
        HOST_INSTANCE[_label.strip()] = _inst.strip() or _label.strip()


def _fake():
    if os.environ.get("CP0_FAKE") == "1":
        return True
    if HEADLESS and os.environ.get("CP0_REAL") != "1":
        return True
    return False


FAKE = _fake()


def have_token():
    return bool(_secret()) or bool(TOKEN_PATH and os.path.exists(TOKEN_PATH))


def _secret():
    if cp0 is not None and hasattr(cp0, "secret"):
        return cp0.secret("GRAFANA_TOKEN")
    return None


def _ctx():
    # The Grafana token goes over this, so the certificate is checked (private CA:
    # system store or TLS_CA_FILE; see cp0.tls_context).
    return cp0.tls_context(BASE or "https://") if cp0 else ssl.create_default_context()


def _token():
    # Kept in memory and only sent as a header; never printed or put on argv.
    tok = _secret()
    if tok:
        return tok
    with open(TOKEN_PATH) as f:
        return f.read().strip()


def _query(expr, token, ctx):
    """Instant PromQL query through the Grafana proxy. First sample as a float, or None."""
    url = PROXY + "?" + urllib.parse.urlencode({"query": expr})
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=6, context=ctx) as r:
            d = json.load(r)
    except Exception:  # noqa: BLE001
        return None
    res = (((d or {}).get("data") or {}).get("result")) or []
    if not res:
        return None
    try:
        return float(res[0]["value"][1])
    except (KeyError, IndexError, ValueError, TypeError):
        return None


# node_exporter series; {i} is the instance. Disk is the root filesystem.
_QUERIES = {
    "mem_total": 'node_memory_MemTotal_bytes{{instance="{i}"}}',
    "mem_avail": 'node_memory_MemAvailable_bytes{{instance="{i}"}}',
    "disk_size": 'node_filesystem_size_bytes{{instance="{i}",mountpoint="/"}}',
    "disk_avail": 'node_filesystem_avail_bytes{{instance="{i}",mountpoint="/"}}',
    "cpu": '100 - (avg(rate(node_cpu_seconds_total{{instance="{i}",mode="idle"}}[5m])) * 100)',
    "load": 'node_load1{{instance="{i}"}}',
    "uptime": 'time() - node_boot_time_seconds{{instance="{i}"}}',
}


def host_stats(label):
    if FAKE:
        return _fake_stats(label)
    instance = HOST_INSTANCE.get(label)
    if not instance or not BASE or not DS_UID:
        return None
    if not have_token():
        return {"_need_token": True}
    try:
        token, ctx = _token(), _ctx()
    except OSError:
        return {"_need_token": True}
    keys = list(_QUERIES)
    with ThreadPoolExecutor(max_workers=len(keys)) as ex:
        vals = dict(zip(keys, ex.map(
            lambda k: _query(_QUERIES[k].format(i=instance), token, ctx), keys)))
    return _shape(vals)


def _shape(v):
    mem_total = v.get("mem_total")
    mem_avail = v.get("mem_avail")
    disk_size = v.get("disk_size")
    disk_avail = v.get("disk_avail")
    if mem_total is None and disk_size is None and v.get("cpu") is None:
        return None            # listed, but Prometheus returned nothing
    out = {"cpu": None, "mem_used": None, "mem_total": None,
           "disk_used": None, "disk_total": None, "disk_pct": None,
           "load": None, "uptime": None}
    if v.get("cpu") is not None:
        out["cpu"] = max(0.0, min(100.0, round(v["cpu"], 1)))
    if mem_total:
        used = mem_total - (mem_avail or 0)
        out["mem_total"] = int(mem_total / 1048576)          # MB
        out["mem_used"] = int(max(0, used) / 1048576)
    if disk_size:
        used = disk_size - (disk_avail or 0)
        out["disk_total"] = round(disk_size / 1e9, 1)        # GB
        out["disk_used"] = round(max(0, used) / 1e9, 1)
        out["disk_pct"] = int(max(0, used) * 100 / disk_size)
    if v.get("load") is not None:
        out["load"] = round(v["load"], 2)
    if v.get("uptime") is not None:
        out["uptime"] = max(0.0, v["uptime"])
    return out


def _fake_stats(label):
    samples = {
        "server": {"cpu": 12.4, "mem_used": 2960, "mem_total": 7976,
                   "disk_used": 118.3, "disk_total": 251.0, "disk_pct": 47,
                   "load": 0.73, "uptime": 1894320.0},
        "vps": {"cpu": 4.1, "mem_used": 612, "mem_total": 1966,
                "disk_used": 16.8, "disk_total": 50.9, "disk_pct": 33,
                "load": 0.09, "uptime": 5306400.0},
    }
    return samples.get(label)
