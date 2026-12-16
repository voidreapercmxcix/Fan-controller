#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Shield-1.0.0
# Copyright (c) 2026 James
# Installs Fan Controller. Run with:  sudo ./install.sh
# It does NOT start the service or touch any fans. That is a separate step.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Please run with sudo:  sudo ./install.sh" >&2
    exit 1
fi

here="$(cd "$(dirname "$0")" && pwd)"

echo "Copying the app to /opt/fan-controller"
rm -rf /opt/fan-controller/fancontrol
install -d /opt/fan-controller
cp -r "$here/fancontrol" /opt/fan-controller/
find /opt/fan-controller -name '__pycache__' -prune -exec rm -rf {} +

echo "Installing the background service"
install -m 644 "$here/packaging/fan-controller.service" /etc/systemd/system/fan-controller.service
systemctl daemon-reload

echo "Adding Fan Controller to the app menu"
install -m 755 /dev/stdin /usr/local/bin/fan-controller <<'EOF'
#!/bin/sh
exec env PYTHONPATH=/opt/fan-controller /usr/bin/python3 -m fancontrol.gui "$@"
EOF
install -m 644 "$here/packaging/fan-controller.desktop" /usr/share/applications/fan-controller.desktop

echo
echo "Installed. Nothing is controlling your fans yet."
if systemctl is-active --quiet coolercontrold; then
    echo
    echo "CoolerControl is still running. Only one fan controller should run at a time."
    echo "To switch it off (it stays installed):  sudo systemctl disable --now coolercontrold"
fi
echo
echo "To start Fan Controller now and at every boot:"
echo "    sudo systemctl enable --now fan-controller"
echo "Then open Fan Controller from the app menu."
