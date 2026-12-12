#!/usr/bin/env bash
# SPDX-License-Identifier: MulanPSL-2.0
# Boot full Robonix stack (Atlas + Soma + Executor + embodied_nav skill) on Thor.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
export PATH="$HOME/.cargo/bin:$HOME/.local/bin:$PATH"

if [[ -z "${ROBONIX_ADVERTISE_HOST:-}" ]]; then
    ROBONIX_ADVERTISE_HOST="$(tailscale ip -4 2>/dev/null | head -n1 || hostname -I | awk '{print $1}')"
fi
export ROBONIX_ADVERTISE_HOST
export ROBONIX_PROVIDER_BIND_HOST="${ROBONIX_PROVIDER_BIND_HOST:-0.0.0.0}"
export ROBONIX_EXECUTOR_LISTEN="${ROBONIX_EXECUTOR_LISTEN:-${ROBONIX_ADVERTISE_HOST}:50061}"

echo "[thor-deploy] ROBONIX_ADVERTISE_HOST=$ROBONIX_ADVERTISE_HOST"
echo "[thor-deploy] ROBONIX_PROVIDER_BIND_HOST=$ROBONIX_PROVIDER_BIND_HOST"
echo "[thor-deploy] ROBONIX_EXECUTOR_LISTEN=$ROBONIX_EXECUTOR_LISTEN"

cd "$DIR"
exec rbnx boot -v -f "$DIR/robonix_manifest.yaml"
