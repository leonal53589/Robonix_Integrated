#!/usr/bin/env bash
# SPDX-License-Identifier: MulanPSL-2.0
# Single-command Thor launcher: optionally ensures LightNav :8090 console is up, then boots Robonix.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
ROBOTCTL="${LIGHTNAV_ROBOTCTL:-/home/iml1/nav/LightNav_Embodied_20261205/Embodied_Navigation/deploy/thor/robotctl.py}"
CONSOLE_PORT="${LIGHTNAV_CONSOLE_PORT:-8090}"
WITH_CONSOLE=1

if [[ "${1:-}" == "--no-console" ]]; then
    WITH_CONSOLE=0
fi

CONSOLE_PID=""
cleanup() {
    bash "$DIR/stop.sh" >/dev/null 2>&1 || true
    if [[ -n "$CONSOLE_PID" ]] && kill -0 "$CONSOLE_PID" 2>/dev/null; then
        python3 "$ROBOTCTL" --port "$CONSOLE_PORT" shutdown >/dev/null 2>&1 || true
        kill "$CONSOLE_PID" 2>/dev/null || true
    fi
}
trap cleanup EXIT INT TERM

if [[ "$WITH_CONSOLE" -eq 1 ]] && [[ -f "$ROBOTCTL" ]]; then
    if curl -sf "http://127.0.0.1:${CONSOLE_PORT}/api/status" >/dev/null 2>&1; then
        echo "[thor-all] LightNav console already listening on :${CONSOLE_PORT}"
    else
        echo "[thor-all] starting LightNav console on 127.0.0.1:${CONSOLE_PORT} (--allow-motion)"
        python3 -u "$ROBOTCTL" --port "$CONSOLE_PORT" serve --allow-motion > /tmp/lightnav_console_${CONSOLE_PORT}.log 2>&1 &
        CONSOLE_PID=$!
        for _ in $(seq 1 20); do
            if curl -sf "http://127.0.0.1:${CONSOLE_PORT}/api/status" >/dev/null 2>&1; then
                break
            fi
            sleep 0.25
        done
    fi
fi

bash "$DIR/boot.sh" &
BOOT_PID=$!
wait "$BOOT_PID"
