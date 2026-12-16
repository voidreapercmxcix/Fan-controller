#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Shield-1.0.0
# Copyright (c) 2026 James
# Try the app safely: no sudo, no installing, and no fan is ever changed.
# The service runs in dry-run mode and shows what it *would* do.
set -euo pipefail
cd "$(dirname "$0")"

dir="${XDG_RUNTIME_DIR:-/tmp}/fan-controller-test"
mkdir -p "$dir"
[[ -f "$dir/config.json" ]] || echo '{"log": {"enabled": false}}' > "$dir/config.json"

python3 -m fancontrol.daemon --dry-run --config "$dir/config.json" \
    --socket "$dir/control.sock" --state-dir "$dir/state" > "$dir/service.log" 2>&1 &
service=$!
trap 'kill $service 2>/dev/null' EXIT
sleep 1
python3 -m fancontrol.gui --socket "$dir/control.sock"
