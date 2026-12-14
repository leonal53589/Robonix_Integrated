#!/usr/bin/env bash
set -euo pipefail

PKG_ROOT="${RBNX_PACKAGE_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
ROBONIX_ROOT="$(cd "$PKG_ROOT/../.." && pwd)"

PYTHON_BIN="${ROBONIX_PEER_PYTHON:-$(command -v python3)}"

ROBONIX_API_PATH="${ROBONIX_API_PATH:-}"
if [[ -z "$ROBONIX_API_PATH" ]]; then
    if command -v rbnx >/dev/null 2>&1; then
        ROBONIX_API_PATH="$(rbnx path robonix-api 2>/dev/null || true)"
    fi
    if [[ -z "$ROBONIX_API_PATH" && -d "$ROBONIX_ROOT/pylib/robonix-api" ]]; then
        ROBONIX_API_PATH="$ROBONIX_ROOT/pylib/robonix-api"
    elif [[ -z "$ROBONIX_API_PATH" ]]; then
        ROBONIX_API_PATH="$ROBONIX_ROOT/crates/robonix-py"
    fi
fi

cd "$PKG_ROOT"
export PYTHONPATH="$ROBONIX_API_PATH:$PKG_ROOT:$PKG_ROOT/rbnx-build/codegen/proto_gen:$PKG_ROOT/rbnx-build/codegen/robonix_mcp_types:${PYTHONPATH:-}"

exec "$PYTHON_BIN" -m peer_comm.driver
