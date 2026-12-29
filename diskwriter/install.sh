#!/bin/sh
# imager deps:
#   python3-zstandard  -- decompress .zst images (CachyOS etc.); xz/gzip/bzip2 are stdlib
#   smartmontools      -- SMART drive health (smartctl)
#   hdparm             -- read-speed test
#   f3                 -- fake-flash / true-capacity test (f3probe)
#   nvme-cli           -- health for NVMe drives in a USB enclosure
# The root engine (imagectl.py) needs passwordless sudo, like the other hardware apps.
set -e
python3 -c "import zstandard" 2>/dev/null || sudo apt-get install -y python3-zstandard || \
  pip3 install --user zstandard || echo "note: no zstandard; .zst images won't decompress"
need=""
for b in smartctl hdparm f3probe nvme; do command -v "$b" >/dev/null 2>&1 || need="$need $b"; done
[ -n "$need" ] && sudo apt-get install -y smartmontools hdparm f3 nvme-cli || true
echo "imager: deps ok"
