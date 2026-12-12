#!/usr/bin/env bash
set -euo pipefail
PKG="${RBNX_PACKAGE_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
exec bash "$PKG/../../scripts/pkg_lifecycle.sh" build "$PKG" "peer_receiver_mcp"
