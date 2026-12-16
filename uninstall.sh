#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Shield-1.0.0
# Copyright (c) 2026 James
# Removes Fan Controller and hands every fan back to the BIOS.
# Run with:  sudo ./uninstall.sh      (your settings in /etc/fan-controller are kept)
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Please run with sudo:  sudo ./uninstall.sh" >&2
    exit 1
fi

systemctl disable --now fan-controller 2>/dev/null || true
rm -f /etc/systemd/system/fan-controller.service
systemctl daemon-reload
rm -rf /opt/fan-controller
rm -f /usr/local/bin/fan-controller /usr/share/applications/fan-controller.desktop
echo "Removed. All fans are back on BIOS control."
echo "Your settings are still in /etc/fan-controller. Delete that folder too if you don't need them."
