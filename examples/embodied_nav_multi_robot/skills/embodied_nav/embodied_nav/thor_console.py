# SPDX-License-Identifier: MulanPSL-2.0
"""Async HTTP client wrapping Thor's local LightNav console server (127.0.0.1:8090)."""

from __future__ import annotations

import asyncio
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

DEFAULT_CONSOLE_URL = "http://127.0.0.1:8090"
DEFAULT_TOKEN_DIR = Path("/home/iml1/nav/LightNav_Embodied_20261205/results/console")
TERMINAL_PHASES = {"READY", "BLOCKED", "ERROR", "OFF", "VIEWING"}
ACTIVE_PHASES = {"NAVIGATING", "CANCELLING", "WAITING_INPUTS"}


@dataclass
class TelemetryMetrics:
    """Extracted pose and progress fields from Thor /api/status."""

    pose_x: float
    pose_y: float
    pose_yaw: float
    speed_mps: float
    front_obstacle_x_m: float
    travel_m: float


def resolve_token_path(console_url: str, token_path: str | Path | None = None) -> Path:
    """Resolve the session token path matching Thor robotctl.py conventions."""
    if token_path:
        return Path(token_path)
    env_token = os.environ.get("LIGHTNAV_TOKEN_PATH", "").strip()
    if env_token:
        return Path(env_token)
    port = urlparse(console_url).port or 8090
    return DEFAULT_TOKEN_DIR / f"session_{port}.token"


def extract_pose(status_data: dict[str, Any], *, prefer_odom: bool = False) -> tuple[float, float, float]:
    """Extract (x, y, yaw) from live odom or terminal result.last_pose."""
    telemetry = status_data.get("telemetry") or {}
    odom = telemetry.get("odom") or {}
    result = status_data.get("result") or {}

    if prefer_odom and isinstance(odom, dict) and {"x", "y", "yaw"}.issubset(odom):
        return float(odom["x"]), float(odom["y"]), float(odom["yaw"])

    last_pose = result.get("last_pose")
    if isinstance(last_pose, (list, tuple)) and len(last_pose) >= 3:
        return float(last_pose[0]), float(last_pose[1]), float(last_pose[2])

    if isinstance(odom, dict) and {"x", "y", "yaw"}.issubset(odom):
        return float(odom["x"]), float(odom["y"]), float(odom["yaw"])
    return 0.0, 0.0, 0.0


def extract_telemetry_metrics(status_data: dict[str, Any], *, live: bool = False) -> TelemetryMetrics:
    """Extract current kinematic and obstacle metrics from Thor /api/status."""
    pose_x, pose_y, pose_yaw = extract_pose(status_data, prefer_odom=live)
    telemetry = status_data.get("telemetry") or {}
    odom = telemetry.get("odom") or {}
    result = status_data.get("result") or {}

    raw_v = odom.get("v", 0.0)
    speed_mps = abs(float(raw_v)) if raw_v is not None else 0.0

    front_obs = -1.0
    if not live and result.get("front_obstacle_x_m") is not None:
        front_obs = float(result["front_obstacle_x_m"])
    else:
        bridge = telemetry.get("bridge") or {}
        path_check = bridge.get("path_check") or {}
        if path_check.get("safe_path_length_m") is not None:
            front_obs = float(path_check["safe_path_length_m"])

    travel_m = 0.0
    if not live and result.get("travel_m") is not None:
        travel_m = float(result["travel_m"])

    return TelemetryMetrics(
        pose_x=pose_x,
        pose_y=pose_y,
        pose_yaw=pose_yaw,
        speed_mps=speed_mps,
        front_obstacle_x_m=front_obs,
        travel_m=travel_m,
    )


def summarize_status(status_data: dict[str, Any]) -> dict[str, Any]:
    """Build a compact JSON-serializable summary of Thor /api/status."""
    result = status_data.get("result") or {}
    telemetry = status_data.get("telemetry") or {}
    odom = telemetry.get("odom") or {}
    return {
        "console_reachable": True,
        "phase": status_data.get("phase"),
        "mode": status_data.get("mode"),
        "allow_motion": status_data.get("allow_motion"),
        "task": status_data.get("task"),
        "error": status_data.get("error"),
        "task_readiness": status_data.get("task_readiness"),
        "odom": {
            key: odom.get(key)
            for key in ("frame", "x", "y", "yaw", "v", "w")
            if key in odom
        },
        "result": {
            key: result.get(key)
            for key in (
                "stop_reason",
                "model_stop_success",
                "settled",
                "travel_m",
                "last_pose",
                "front_obstacle_x_m",
                "elapsed_s",
            )
            if key in result
        },
    }


def step_distance_m(x0: float, y0: float, x1: float, y1: float) -> float:
    """Compute planar step distance between two odom poses."""
    return math.hypot(x1 - x0, y1 - y0)


class ThorConsoleClient:
    """Async HTTP client for LightNav robotctl console API."""

    def __init__(
        self,
        console_url: str = DEFAULT_CONSOLE_URL,
        token_path: str | Path | None = None,
        *,
        poll_interval_s: float = 0.5,
        request_timeout_s: float = 10.0,
    ) -> None:
        self.console_url = console_url.rstrip("/")
        self.token_path = resolve_token_path(self.console_url, token_path)
        self.poll_interval_s = poll_interval_s
        self.request_timeout_s = request_timeout_s

    def _read_token(self) -> str:
        if not self.token_path.exists():
            raise RuntimeError(f"LightNav session token file not found: {self.token_path}")
        token = self.token_path.read_text(encoding="utf-8").strip()
        if not token:
            raise RuntimeError(f"LightNav session token file is empty: {self.token_path}")
        return token

    async def get_status(self) -> dict[str, Any]:
        """Fetch GET /api/status from Thor console without mutating state."""
        async with httpx.AsyncClient(
            timeout=self.request_timeout_s, trust_env=False
        ) as client:
            resp = await client.get(f"{self.console_url}/api/status")
            resp.raise_for_status()
            return resp.json()

    async def _post_authed(self, route: str, body: dict[str, Any]) -> dict[str, Any]:
        token = self._read_token()
        headers = {
            "Content-Type": "application/json",
            "X-LightNav-Token": token,
        }
        async with httpx.AsyncClient(
            timeout=self.request_timeout_s, trust_env=False
        ) as client:
            resp = await client.post(
                f"{self.console_url}{route}",
                json=body,
                headers=headers,
            )
            if resp.status_code >= 400:
                detail = resp.text.strip()
                raise RuntimeError(f"HTTP {resp.status_code} from {route}: {detail}")
            return resp.json()

    async def send_instruct(self, instruction: str) -> dict[str, Any]:
        """Dispatch POST /api/instruct with the console session token."""
        return await self._post_authed("/api/instruct", {"instruction": instruction})

    async def send_stop(self) -> dict[str, Any]:
        """Dispatch POST /api/stop to halt active chassis navigation immediately."""
        return await self._post_authed("/api/stop", {})

    async def wait_until_inputs_ready(
        self,
        initial: dict[str, Any],
        *,
        max_wait_s: float = 5.0,
    ) -> dict[str, Any]:
        """Briefly wait for transient sensor jitter when console phase is already READY."""
        current = initial
        deadline = time.monotonic() + max_wait_s
        while time.monotonic() < deadline:
            phase = str(current.get("phase") or "")
            readiness = current.get("task_readiness") or {}
            if phase != "READY" or readiness.get("ready", False):
                return current
            await asyncio.sleep(0.15)
            current = await self.get_status()
        return current

    async def dispatch_live_instruction(self, instruction: str) -> dict[str, Any]:
        """Verify console readiness (waiting past transient jitter) and dispatch POST /api/instruct."""
        initial = await self.wait_until_inputs_ready(await self.get_status(), max_wait_s=5.0)
        phase = str(initial.get("phase") or "")
        readiness = initial.get("task_readiness") or {}
        if phase != "READY" or not readiness.get("ready", False):
            reason = readiness.get("reason") or initial.get("error") or f"phase={phase}"
            raise RuntimeError(f"Thor LightNav console not ready ({reason})")

        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                return await self.send_instruct(instruction)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if "HTTP 409" in str(exc) and attempt < 2:
                    await asyncio.sleep(0.25)
                    latest_status = await self.wait_until_inputs_ready(
                        await self.get_status(), max_wait_s=2.0
                    )
                    if str(latest_status.get("phase") or "") == "READY":
                        continue
                break
        raise RuntimeError(str(last_exc or "failed to dispatch instruction"))
