#!/usr/bin/env bash
# SPDX-License-Identifier: MulanPSL-2.0
# Cleanly shut down the managed Thor Robonix deployment.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
export PATH="$HOME/.cargo/bin:$HOME/.local/bin:$PATH"

cd "$DIR"
exec rbnx shutdown -f "$DIR/robonix_manifest.yaml"
