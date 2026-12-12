#!/usr/bin/env bash
# SPDX-License-Identifier: MulanPSL-2.0
# Single-command Laptop launcher: runs peer_receiver Skill + Multi-Robot Web Supervisor UI.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
REPO_ROOT="$(cd "$ROOT/../.." && pwd)"

PY_BIN="$REPO_ROOT/.venv/bin/python"
if [[ ! -x "$PY_BIN" ]]; then
    PY_BIN="$(command -v python3)"
fi

export ROBONIX_ATLAS="${ROBONIX_ATLAS:-100.107.12.25:50051}"
if [[ -z "${ROBONIX_ADVERTISE_HOST:-}" ]]; then
    ROBONIX_ADVERTISE_HOST="$(tailscale ip -4 2>/dev/null | head -n1 || hostname -I | awk '{print $1}')"
fi
export ROBONIX_ADVERTISE_HOST

exec "$PY_BIN" -u "$ROOT/web/server.py" \
    --host "${WEB_HOST:-0.0.0.0}" \
    --port "${WEB_PORT:-8099}" \
    --atlas "$ROBONIX_ATLAS" \
    --advertise-host "$ROBONIX_ADVERTISE_HOST" \
    "$@"
