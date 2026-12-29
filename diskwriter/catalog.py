"""catalog: live, un-pinned image sources for the imager app.

Nothing here hardcodes a version. Every source resolves to a concrete download
URL + checksum at the moment you write, by asking each project's own source of
truth:

  * rpi      -- the exact OS catalog the official Raspberry Pi Imager uses
               (downloads.raspberrypi.org/os_list_imagingutility_v4.json):
               hundreds of ARM/Pi images (Raspberry Pi OS, Ubuntu LTS, DietPi,
               LibreELEC, RetroPie, Kali, Home Assistant...), each already
               carrying its download URL + sha256, kept current upstream.
  * cachyos  -- the CachyOS mirror's nginx index; picks the newest dated ISO.
  * tool:*   -- FOSS rescue / utility images, resolved from their GitHub
               'latest release' (asset + sha256 come straight from the API).
  * custom   -- paste any .img / .iso / .xz / .gz / .bz2 / .zst URL.

Each entry has a stable id ("rpi:<slug>", "cachyos:latest", "tool:<key>",
"custom:<url>") so the UI and the agent CLI name the same thing. resolve(id)
returns {name, url, sha256, compressed_name, size, arch} -- or raises.

Detection/resolution needs no root (just the network); writing does (cp0disk).
"""
import hashlib
import json
import os
import re
import time
import urllib.request

# a normal-looking UA: the Pi CDN 403s obvious bots.
UA = "Mozilla/5.0 (X11; Linux aarch64) cp0-imager"
CACHE_DIR = os.path.expanduser("~/.cache/cp0-imager")
RPI_OS_LIST = "https://downloads.raspberrypi.org/os_list_imagingutility_v4.json"
CACHYOS_DIR = "https://mirror.cachyos.org/ISO/desktop/"
TTL = 6 * 3600                      # re-fetch the big catalogs at most this often
# formats cp0disk can stream straight to disk (single-stream, not an archive):
SUPPORTED = (".img", ".iso", ".raw", ".xz", ".txz", ".lzma", ".gz", ".tgz", ".bz2", ".zst")

# FOSS rescue / utility images beyond a plain distro -- data-driven, add a line.
# Each resolves from its GitHub 'latest release'; the sha256 is the asset digest.
TOOLS = {
    "rescuezilla": {
        "label": "Rescuezilla", "arch": "x86_64",
        "desc": "Back up & clone drives (Clonezilla with a GUI). Live x86-64.",
        "repo": "rescuezilla/rescuezilla",
        "asset": r"-64bit\..*\.iso$", "prefer": r"resolute"},
    "shredos": {
        "label": "ShredOS", "arch": "x86_64",
        "desc": "Securely wipe a disk (nwipe / DBAN successor). Live x86-64.",
        "repo": "PartialVolume/shredos.x86_64",
        "asset": r"_x86-64_v[0-9.]+_[0-9]+\.img$"},
}


# --------------------------------------------------------------- http + cache
def _get(url, timeout=40):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _get_json(url, timeout=40):
    return json.loads(_get(url, timeout).decode("utf-8", "replace"))


def _head_size(url, timeout=20):
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return int(r.headers.get("Content-Length") or 0)
    except Exception:  # noqa: BLE001
        return 0


def _fresh(path, ttl):
    try:
        return (time.time() - os.path.getmtime(path)) < ttl
    except OSError:
        return False


def _cache_write(name, obj):
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(os.path.join(CACHE_DIR, name), "w") as f:
        json.dump(obj, f)


def _cache_read(name):
    with open(os.path.join(CACHE_DIR, name)) as f:
        return json.load(f)


def _slugify(s):
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")
    return s or "image"


# ------------------------------------------------------------------- rpi list
def _rpi_entry(it, cat):
    url = it.get("url", "")
    return {
        "name": it.get("name", "?"),
        "desc": (it.get("description") or "").strip(),
        "url": url,
        "sha256": it.get("image_download_sha256") or None,
        "size": it.get("image_download_size") or it.get("extract_size") or 0,
        "arch": "arm",
        "cat": cat,
        "compressed_name": os.path.basename(url.split("?")[0]),
    }


def _rpi_leaves(force=False):
    """Flat list of writable Pi/ARM images, cached. Walks the catalog tree,
    following nested subitems and subitems_url, skipping archive-only (.zip)
    entries cp0disk can't stream."""
    cache = "rpi_flat.json"
    path = os.path.join(CACHE_DIR, cache)
    if not force and _fresh(path, TTL):
        try:
            return _cache_read(cache)
        except Exception:  # noqa: BLE001
            pass
    root = _get_json(RPI_OS_LIST)
    leaves, seen = [], {}

    def add(it, cat):
        url = it.get("url", "")
        if not url.lower().split("?")[0].endswith(SUPPORTED):
            return                                   # e.g. .zip -> can't stream
        e = _rpi_entry(it, cat)
        slug = _slugify(e["name"])
        if slug in seen:                             # keep ids unique + stable
            slug = "%s-%s" % (slug, hashlib.sha1(url.encode()).hexdigest()[:6])
        seen[slug] = True
        e["slug"] = slug
        leaves.append(e)

    def walk(items, cat):
        for it in items or []:
            if it.get("url"):
                add(it, cat)
            subs = it.get("subitems")
            suburl = it.get("subitems_url")
            if subs:
                walk(subs, it.get("name") or cat)
            elif suburl:
                try:
                    walk(_get_json(suburl).get("os_list", []), it.get("name") or cat)
                except Exception:  # noqa: BLE001
                    pass

    walk(root.get("os_list", []), "")
    _cache_write(cache, leaves)
    return leaves


# ------------------------------------------------------------------- cachyos
def _cachyos_latest():
    html = _get(CACHYOS_DIR).decode("utf-8", "replace")
    dirs = sorted(set(re.findall(r'href="(\d{6})/"', html)))
    if not dirs:
        raise RuntimeError("no dated ISO folder found on the CachyOS mirror")
    d = dirs[-1]
    iso = "cachyos-desktop-linux-%s.iso" % d
    url = "%s%s/%s" % (CACHYOS_DIR, d, iso)
    sha = None
    try:
        raw = _get(url + ".sha256").decode("utf-8", "replace")
        m = re.search(r"[0-9a-fA-F]{64}", raw)
        sha = m.group(0) if m else None
    except Exception:  # noqa: BLE001
        pass
    return {"name": "CachyOS Desktop %s" % d, "url": url, "sha256": sha,
            "compressed_name": iso, "size": _head_size(url), "arch": "x86_64",
            "desc": "Arch-based performance desktop. Boots on an x86-64 PC."}


# ------------------------------------------------------------------- github
def _github_resolve(spec):
    rel = _get_json("https://api.github.com/repos/%s/releases/latest" % spec["repo"])
    rx = re.compile(spec["asset"])
    matches = [a for a in rel.get("assets", []) if rx.search(a.get("name", ""))]
    if not matches:
        raise RuntimeError("no release asset matched %s" % spec["repo"])
    chosen = None
    if spec.get("prefer"):
        pr = re.compile(spec["prefer"])
        chosen = next((a for a in matches if pr.search(a["name"])), None)
    if chosen is None:
        chosen = max(matches, key=lambda a: a.get("size", 0))
    digest = chosen.get("digest") or ""
    sha = digest.split(":", 1)[1] if digest.startswith("sha256:") else None
    return {"name": ("%s %s" % (spec["label"], rel.get("tag_name", ""))).strip(),
            "url": chosen["browser_download_url"], "sha256": sha,
            "compressed_name": chosen["name"], "size": chosen.get("size", 0),
            "arch": spec["arch"], "desc": spec["desc"]}


# --------------------------------------------------------------- public API
def sources():
    """The top-level pickers, for the UI home and the agent."""
    return [
        {"id": "rpi", "kind": "rpi", "arch": "arm",
         "label": "Raspberry Pi & ARM",
         "about": "The official Raspberry Pi Imager catalog: Raspberry Pi OS, "
                  "Ubuntu LTS, DietPi, LibreELEC, RetroPie, Kali and more. "
                  "Searchable. These boot on a Pi / ARM board."},
        {"id": "cachyos", "kind": "cachyos", "arch": "x86_64",
         "label": "CachyOS (PC)",
         "about": "CachyOS, an Arch-based performance desktop. Newest ISO off "
                  "the mirror. Boots on an x86-64 PC."},
        {"id": "tools", "kind": "tools", "arch": "x86_64",
         "label": "Rescue & tools (PC)",
         "about": "FOSS utility images: clone/back up a drive, securely wipe a "
                  "disk. Resolved from their latest GitHub release."},
        {"id": "custom", "kind": "custom", "arch": "?",
         "label": "Custom URL",
         "about": "Paste any image URL (.img / .iso / .xz / .gz / .bz2 / .zst). "
                  "Optionally give its sha256 to verify."},
    ]


def browse(source_id, query=""):
    """Entries under a source: [{id, name, desc, arch, size}]. Network per call
    (cached). query filters (all whitespace-separated tokens must appear)."""
    if source_id == "rpi":
        out = [{"id": "rpi:" + e["slug"], "name": e["name"], "desc": e["desc"],
                "arch": e["arch"], "size": e["size"], "cat": e.get("cat", "")}
               for e in _rpi_leaves()]
    elif source_id == "cachyos":
        out = [{"id": "cachyos:latest", "name": "CachyOS Desktop (newest)",
                "desc": "Arch-based performance desktop, x86-64 PC.",
                "arch": "x86_64", "size": 0}]
    elif source_id == "tools":
        out = [{"id": "tool:" + k, "name": v["label"], "desc": v["desc"],
                "arch": v["arch"], "size": 0} for k, v in TOOLS.items()]
    else:
        out = []
    return _filter(out, query)


def _filter(entries, query):
    toks = (query or "").lower().split()
    if not toks:
        return entries
    def hit(e):
        hay = ("%s %s %s" % (e.get("name", ""), e.get("desc", ""),
                             e.get("cat", ""))).lower()
        return all(t in hay for t in toks)
    return [e for e in entries if hit(e)]


def search(query, limit=120):
    """Search across every catalog source (mostly the big Pi/ARM list)."""
    out = []
    for sid in ("rpi", "tools", "cachyos"):
        try:
            out += browse(sid, query)
        except Exception:  # noqa: BLE001
            pass
    return out[:limit]


def resolve(entry_id):
    """A concrete, writable image: {name, url, sha256, compressed_name, size,
    arch}. Fetches live; raises on anything it can't pin down."""
    if ":" not in entry_id:
        raise ValueError("bad entry id: %r" % entry_id)
    kind, rest = entry_id.split(":", 1)
    if kind == "rpi":
        for e in _rpi_leaves():
            if e["slug"] == rest:
                if not e.get("url"):
                    raise RuntimeError("no download url for %s" % rest)
                return {"name": e["name"], "url": e["url"], "sha256": e["sha256"],
                        "compressed_name": e["compressed_name"], "size": e["size"],
                        "arch": e["arch"]}
        raise KeyError("no such image: %s" % entry_id)
    if kind == "cachyos":
        return _cachyos_latest()
    if kind == "tool":
        if rest not in TOOLS:
            raise KeyError("no such tool: %s" % rest)
        return _github_resolve(TOOLS[rest])
    if kind == "custom":
        url = rest
        if not url.startswith(("http://", "https://")):
            raise ValueError("custom url must be http(s)")
        return {"name": os.path.basename(url.split("?")[0]) or "custom image",
                "url": url, "sha256": None,
                "compressed_name": os.path.basename(url.split("?")[0]),
                "size": _head_size(url), "arch": "?"}
    raise ValueError("unknown source: %s" % kind)


def human_size(n):
    n = int(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%d %s" % (n, unit)) if unit in ("B", "KB") else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return "%.1f TB" % n
