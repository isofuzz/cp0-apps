"""cp0build: shared client for compiling code on a build host, not on the
414 MB device. Native (rust / c++) server binaries for the code app go here;
the flasher's Arduino path still lives in apps/flasher/builder.py (a later pass
can fold it in).

Host-agnostic and config-driven, so it's fine to open-source: set
`build_native_url` (cp0 setting) or CP0_BUILD_NATIVE_URL to a service that takes
{lang, target, name, files} and returns a binary. Until a native cross-compile
service is configured, native() returns a clear error and callers fall back to
python (which runs on the device directly).
"""
import base64
import os

import cp0


def native_url():
    return os.environ.get("CP0_BUILD_NATIVE_URL") or cp0.setting("build_native_url") or ""


def configured():
    return bool(native_url())


def native(lang, files, target="aarch64-linux", name=None, timeout=180):
    """Compile `files` ({relpath: text}) of `lang` (rust|c++|cpp) for `target`
    on the build host. Returns {ok, binary: bytes|None, log, error}."""
    if not configured():
        return {"ok": False, "binary": None, "log": "",
                "error": "no native build host set (build_native_url). Python runs on the device "
                         "today; rust/c++ need a configured cross-compile service."}
    import requests
    try:
        r = requests.post(native_url(), timeout=(5, timeout), json={
            "lang": lang, "target": target, "name": name or "app", "files": files})
        r.raise_for_status()
        d = r.json()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "binary": None, "log": "", "error": "build host: %s" % e}
    if not isinstance(d, dict):
        return {"ok": False, "binary": None, "log": "", "error": "build host: unexpected reply"}
    if not d.get("ok"):
        return {"ok": False, "binary": None, "log": d.get("log", ""), "error": d.get("error", "build failed")}
    b = d.get("binary_b64") or d.get("binary")
    try:
        binary = base64.b64decode(b, validate=True) if isinstance(b, str) else None
    except ValueError:
        binary = None
    if not binary:
        return {"ok": False, "binary": None, "log": d.get("log", ""),
                "error": "build host said ok but sent no usable binary"}
    return {"ok": True, "binary": binary, "log": d.get("log", ""), "error": None}
