#!/usr/bin/env bash
# SPDX-License-Identifier: MulanPSL-2.0
# Shared build/start helper for embodied_nav_multi_robot skill packages.
set -euo pipefail

MODE="${1:?usage: pkg_lifecycle.sh <build|start> <pkg_dir> <arg>}"
PKG="${2:?missing package directory}"
ARG="${3:?missing module/verify argument}"
REPO_ROOT="$(cd "$PKG/../../../.." && pwd)"

find_uv() {
    local candidate
    for candidate in \
        "$(command -v uv 2>/dev/null || true)" \
        "$HOME/.local/bin/uv" \
        "$HOME/.cargo/bin/uv" \
        /usr/local/bin/uv
    do
        if [[ -n "$candidate" && -x "$candidate" ]]; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

build_pkg() {
    : "${UV_INDEX_URL:=https://pypi.tuna.tsinghua.edu.cn/simple}"
    : "${PIP_INDEX_URL:=https://pypi.tuna.tsinghua.edu.cn/simple}"
    export UV_INDEX_URL PIP_INDEX_URL
    export PATH="$HOME/.cargo/bin:$HOME/.local/bin:$PATH"

    cd "$PKG"
    local build_dir="$PKG/rbnx-build"
    local venv_dir="$build_dir/venv"

    if [[ "${RBNX_BUILD_CLEAN:-}" == "1" ]]; then
        rm -rf "$build_dir"
    fi
    mkdir -p "$build_dir/data"

    local uv_bin
    uv_bin="$(find_uv)" || {
        echo "[build] error: 'uv' not found in PATH or ~/.local/bin or ~/.cargo/bin" >&2
        exit 1
    }
    if [[ ! -d "$venv_dir" ]]; then
        "$uv_bin" venv "$venv_dir"
    fi

    VIRTUAL_ENV="$venv_dir" "$uv_bin" sync --active --no-managed-python

    RBNX_CODEGEN_PYTHON="$venv_dir/bin/python" \
        PATH="$venv_dir/bin:$PATH" \
        rbnx codegen -p "$PKG" --mcp

    local codegen_py="$build_dir/codegen/proto_gen:$build_dir/codegen/robonix_mcp_types"
    PYTHONPATH="$codegen_py:$PKG:${PYTHONPATH:-}" "$venv_dir/bin/python" -c "
import $ARG
from robonix_api import ATLAS, Skill
print('[build] verified imports for $ARG and robonix_api OK')
"
}

start_pkg() {
    cd "$PKG"
    local py_bin="${RBNX_PYTHON:-}"
    if [[ -z "$py_bin" ]]; then
        if [[ -x "$PKG/rbnx-build/venv/bin/python" ]]; then
            py_bin="$PKG/rbnx-build/venv/bin/python"
        elif [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
            py_bin="$REPO_ROOT/.venv/bin/python"
        else
            py_bin="$(command -v python3)"
        fi
    fi

    local api_path="$REPO_ROOT/pylib/robonix-api"

    local codegen_proto="$PKG/rbnx-build/codegen/proto_gen"
    local codegen_mcp="$PKG/rbnx-build/codegen/robonix_mcp_types"
    export PYTHONPATH="$codegen_proto:$codegen_mcp:$api_path:$PKG:${PYTHONPATH:-}"
    exec "$py_bin" -u -m "$ARG"
}

case "$MODE" in
    build) build_pkg ;;
    start) start_pkg ;;
    *)
        echo "[pkg_lifecycle] unknown mode '$MODE' (expected build|start)" >&2
        exit 1
        ;;
esac
