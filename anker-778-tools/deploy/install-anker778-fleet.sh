#!/usr/bin/env bash
# Idempotent fleet installer for Anker 778 (A83A9) fwupd ccgx_dmc quirk,
# HID uaccess rule, and JSON compliance inventory CLI (Fedora / RHEL / Debian / Ubuntu).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run as root (e.g. sudo $0)" >&2
  exit 1
fi

install -d -m 0755 /var/lib/fwupd/quirks.d /etc/udev/rules.d /usr/local/bin
install -m 0644 "${SCRIPT_DIR}/anker-778.quirk" /var/lib/fwupd/quirks.d/anker-778.quirk
install -m 0644 "${SCRIPT_DIR}/70-anker-778-hid.rules" /etc/udev/rules.d/70-anker-778-hid.rules
install -m 0755 "${SCRIPT_DIR}/anker778_inventory.py" /usr/local/bin/anker778-inventory

udevadm control --reload-rules
udevadm trigger --action=change --subsystem-match=hidraw

if systemctl is-active --quiet fwupd 2>/dev/null || systemctl list-unit-files fwupd.service >/dev/null 2>&1; then
  systemctl restart fwupd
fi

echo "Installed Anker 778 fleet quirk, udev rule, and /usr/local/bin/anker778-inventory."
/usr/local/bin/anker778-inventory
