#!/bin/sh
# usb app deps: dosfstools (mkfs.vfat), mtools (mcopy, optional), dnsmasq (DHCP for
# the shared-internet mode), nftables (NAT). All usually already present.
set -e
missing=""
for b in mkfs.vfat nft; do command -v "$b" >/dev/null 2>&1 || missing="$missing $b"; done
if [ -n "$missing" ]; then sudo apt-get install -y dosfstools nftables; fi
command -v mcopy >/dev/null 2>&1 || sudo apt-get install -y mtools || true
command -v dnsmasq >/dev/null 2>&1 || echo "note: dnsmasq absent; 'share internet' needs host static IP"
echo "usb: deps ok"
