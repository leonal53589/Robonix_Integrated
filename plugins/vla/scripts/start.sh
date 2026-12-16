#!/usr/bin/env bash
set -euo pipefail

PKG_ROOT="${RBNX_PACKAGE_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
ROBONIX_ROOT="$(cd "$PKG_ROOT/../.." && pwd)"
SDK_ROOT="$ROBONIX_ROOT/modules/SongLing_Arm"

PYTHON_BIN="${ROBONIX_VLA_PYTHON:-${PIPER_VLA_PYTHON:-}}"
if [[ -z "$PYTHON_BIN" ]]; then
    if [[ -x "$SDK_ROOT/.venv-ctrl/bin/python" ]]; then
        PYTHON_BIN="$SDK_ROOT/.venv-ctrl/bin/python"
    else
        PYTHON_BIN="$(command -v python3)"
    fi
fi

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

PIPER_SDK_PATH="$SDK_ROOT/piper_sdk"
if [[ ! -d "$PIPER_SDK_PATH" ]]; then
    PIPER_SDK_PATH="$ROBONIX_ROOT/modules/piper_sdk"
fi

OPENPI_CLIENT_SRC="$SDK_ROOT/policies/openpi/packages/openpi-client/src"
if [[ ! -d "$OPENPI_CLIENT_SRC" ]]; then
    OPENPI_CLIENT_SRC="$SDK_ROOT/vla/packages/openpi-client/src"
fi

cd "$PKG_ROOT"
export PYTHONPATH="$ROBONIX_API_PATH:$PKG_ROOT:$PKG_ROOT/rbnx-build/codegen/proto_gen:$PKG_ROOT/rbnx-build/codegen/robonix_mcp_types:$OPENPI_CLIENT_SRC:$PIPER_SDK_PATH:$SDK_ROOT:$SDK_ROOT/data-collecting:${PYTHONPATH:-}"

exec "$PYTHON_BIN" -m vla_skill.driver
