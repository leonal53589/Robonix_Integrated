#!/usr/bin/env bash
set -euo pipefail
PKG="${RBNX_PACKAGE_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
exec bash "$PKG/../../scripts/pkg_lifecycle.sh" start "$PKG" "peer_receiver.main"
