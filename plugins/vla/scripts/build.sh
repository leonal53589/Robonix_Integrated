#!/usr/bin/env bash
set -euo pipefail

PKG_ROOT="${RBNX_PACKAGE_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
ROBONIX_ROOT="$(cd "$PKG_ROOT/../.." && pwd)"
SDK_ROOT="$ROBONIX_ROOT/modules/SongLing_Arm"

if [[ -n "${ROBONIX_VLA_PYTHON:-${PIPER_VLA_PYTHON:-}}" ]]; then
    export PATH="$(dirname "${ROBONIX_VLA_PYTHON:-$PIPER_VLA_PYTHON}"):$PATH"
elif [[ -x "$SDK_ROOT/.venv-ctrl/bin/python" ]]; then
    export PATH="$SDK_ROOT/.venv-ctrl/bin:$PATH"
fi

FLAGS=(--mcp)
[[ "${RBNX_BUILD_CLEAN:-}" == "1" ]] && FLAGS+=(--clean)

rbnx codegen -p "$PKG_ROOT" "${FLAGS[@]}"
echo "[vla/build] done."
